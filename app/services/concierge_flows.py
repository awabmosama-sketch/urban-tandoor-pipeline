"""Deterministic channel flows for the Urban Tandoor concierge.

This module is intentionally pure: no database, no HTTP client, no settings
import and no I/O. It classifies a guest message into DELIVERY / DINING /
TAKEAWAY, walks a fixed slot order, and returns a decision that tells the
caller whether to answer deterministically or hand the turn to the LLM.

It NEVER submits an order, reservation or payment. It NEVER validates a
delivery zone, postcode, minimum order, lead time, fee, tax or table
inventory, because none of that exists in the repository. Those questions
receive ``NOT_CONFIGURED`` and the flow cannot progress to a real booking.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Literal

from app.schemas.assistant import ChatTurn
from app.services.guardrails import (
    SCOPE_REFUSAL,
    GroundingContext,
    is_in_scope,
    is_reply_in_scope,
    sanitize_message,
)


class Flow(StrEnum):
    """The only three channels the concierge may walk through."""

    DELIVERY = "delivery"
    DINING = "dining"
    TAKEAWAY = "takeaway"


class Stage(StrEnum):
    """Lifecycle stage of the active channel flow."""

    IDLE = "idle"
    FLOW_ACTIVE = "flow_active"
    AWAIT_CONFIRM = "await_confirm"
    CONFIRM_SWITCH = "confirm_switch"
    TERMINAL_HANDOFF = "terminal_handoff"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class FlowState:
    """Channel, stage and collected slot values for one conversation."""

    flow: Flow | None = None
    stage: Stage = Stage.IDLE
    slots: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SlotReport:
    """Summary of which slots are missing, invalid, captured or unspecified."""

    missing: tuple[str, ...]
    invalid: tuple[tuple[str, str], ...]
    captured_only: tuple[str, ...]
    not_configured: tuple[str, ...]


@dataclass(frozen=True)
class FlowDecision:
    """What the caller should do with this turn.

    ``reply`` is a fixed string when ``action`` is not ``proceed``. When it is
    ``proceed``, the caller runs the normal concierge prompt (optionally with
    ``flow_prompt`` appended) and the LLM writes the answer.
    """

    action: Literal[
        "proceed",
        "ask_slot",
        "clarify_flow",
        "confirm_switch",
        "cancel",
        "handoff",
        "refuse",
    ]
    reply: str | None
    state: FlowState


# --- Fixed, verbatim reply strings -----------------------------------------

CLARIFY_FLOW = "Is this for delivery, dining in, or takeaway?"

CONFIRM_SWITCH_TEMPLATE = (
    "You're in the {current} flow. Say 'switch to {target}' to change, "
    "or 'cancel' to stop."
)

SWITCH_ACK_TEMPLATE = (
    "Switching to {target} will clear your {current} details. "
    "Say 'yes, switch to {target}' to continue."
)

CANCEL_TEMPLATE = (
    "{flow_title} cancelled. Ask me about the menu, branches or hours "
    "whenever you're ready."
)

NOT_CONFIGURED = (
    "I don't have that detail on file. This demo concierge can't confirm "
    "minimum orders, delivery fees or lead times."
)

INVALID_SLOT_2ND = (
    "I couldn't use that. Ask me about the menu instead, or say 'cancel'."
)

TERMINAL_HANDOFF = (
    "I've noted those details, but this demo can't submit orders or "
    "reservations. I can only share the menu, branches and hours."
)

CONFIRM_DETAILS = "Shall I note these details? Say 'yes' to confirm."


# --- Slot model -------------------------------------------------------------

_SLOT_ORDER: dict[Flow, tuple[str, ...]] = {
    Flow.DELIVERY: (
        "branch",
        "items",
        "quantity",
        "customer name",
        "phone",
        "address",
    ),
    Flow.DINING: (
        "branch",
        "party size",
        "date",
        "time",
        "customer name",
        "phone",
    ),
    Flow.TAKEAWAY: (
        "branch",
        "items",
        "quantity",
        "pickup time",
        "customer name",
        "phone",
    ),
}

# Slots the flow may collect but must never validate or promise.
_CAPTURED_ONLY = frozenset(
    {"quantity", "customer name", "phone", "address", "pickup time"}
)

_NOT_CONFIGURED_TOPICS: tuple[str, ...] = (
    "minimum order",
    "lead time",
    "cut-off",
    "delivery fee",
    "zone",
    "tax",
    "table availability",
    "payment",
)

_SLOT_QUESTIONS: dict[str, str] = {
    "branch": "Which branch — PECHS or Gulshan-e-Iqbal?",
    "items": "What would you like to order?",
    "quantity": "How many of each item?",
    "customer name": "What name should I note?",
    "phone": "What's the best phone number to note?",
    "address": "What delivery address should I note?",
    "party size": "How many guests will be dining?",
    "date": "Which date?",
    "time": "What time?",
    "pickup time": "What pickup time works for you?",
}


# --- Deterministic message patterns ----------------------------------------

_DELIVERY_RE = re.compile(r"\b(delivery|deliver|deliver to me)\b", re.IGNORECASE)
_DINING_RE = re.compile(
    r"\b(dine[ -]?in|dining|eat in|table for|book a table|reservation)\b",
    re.IGNORECASE,
)
_TAKEAWAY_RE = re.compile(
    r"\b(take[ -]?away|pickup|pick up|to go)\b", re.IGNORECASE
)

_ORDER_ALONE_RE = re.compile(
    r"^\s*(?:i (?:want|would like|need) to )?(?:place an )?order"
    r"(?: please)?[.!]?\s*$",
    re.IGNORECASE,
)

_CANCEL_RE = re.compile(r"\b(cancel|stop|never mind|forget it)\b", re.IGNORECASE)
_YES_RE = re.compile(r"\b(yes|yeah|yep|confirm|sure)\b", re.IGNORECASE)
_NO_RE = re.compile(r"\b(no|nope|not now)\b", re.IGNORECASE)

_NOT_CONFIGURED_RE = re.compile(
    r"\b(minimum order|min order|lead time|cut[- ]?off|delivery fee|"
    r"delivery charge|delivery zone|postcode|zip code|tax|vat|"
    r"table availability|available table|tables? (?:be )?available|"
    r"payment|pay by|card payment|cash on delivery)\b",
    re.IGNORECASE,
)

_ORDER_CONFIRMED_RE = re.compile(
    r"\b(order (?:is|has been) (?:confirmed|placed)|reservation confirmed|"
    r"table is booked|payment (?:received|confirmed))\b",
    re.IGNORECASE,
)
_RECOMMENDATION_RE = re.compile(
    r"\b(recommend(?:ation|ations)?|suggest(?:ion|ions)?|what should i (?:get|order)|"
    r"something|anything|what(?:'s| is) good|best option|"
    r"not too (?:spicy|hot)|mild|smoky)\b",
    re.IGNORECASE,
)

# Slot tokens that belong to a channel the guest is NOT currently in. Seeing
# one mid-flow means cross-flow drift, not a value for the current slot. Only
# distinctive terms are listed: shared slots (branch, items, quantity, name,
# phone) are legitimate in every flow.
_FOREIGN_SLOT_RE: dict[Flow, re.Pattern[str]] = {
    Flow.DELIVERY: re.compile(
        r"\b(party size|party of|pickup time|pickup)\b", re.IGNORECASE
    ),
    Flow.DINING: re.compile(
        r"\b(postcode|zip code|delivery address|pickup time|pickup)\b",
        re.IGNORECASE,
    ),
    Flow.TAKEAWAY: re.compile(
        r"\b(party size|party of|postcode|zip code|delivery address)\b",
        re.IGNORECASE,
    ),
}


def _foreign_slot_term(flow: Flow, message: str) -> str | None:
    """Return the first other-channel slot term in the message, if any.

    It only detects drift; it never captures, validates or submits a slot.
    """
    match = _FOREIGN_SLOT_RE[flow].search(message)
    return match.group(0).lower() if match else None


_BRANCH_LINE_RE = re.compile(
    r"^- ([^|]+?) \| ([^|]+?) \| (\d+) seats \| (\d+) tables \| (.+)$",
    re.MULTILINE,
)

_TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
_PARTY_RE = re.compile(r"\b(\d{1,4})\b")
_WORD_RE = re.compile(r"[a-z]{3,}")


@dataclass(frozen=True)
class _Branch:
    branch_id: str
    name: str
    seats: int
    tables: int
    hours: str


def _branches(context: GroundingContext) -> tuple[_Branch, ...]:
    branches: list[_Branch] = []
    for match in _BRANCH_LINE_RE.finditer(context.text):
        branches.append(
            _Branch(
                branch_id=match.group(1).strip(),
                name=match.group(2).strip(),
                seats=int(match.group(3)),
                tables=int(match.group(4)),
                hours=match.group(5).strip(),
            )
        )
    return tuple(branches)


def _match_branch(value: str, context: GroundingContext) -> _Branch | None:
    text = value.lower()
    for branch in _branches(context):
        if branch.branch_id.lower() in text or branch.name.lower() in text:
            return branch
    return None


def _matches_menu(value: str, vocabulary: Sequence[str]) -> bool:
    text = value.lower()
    for term in vocabulary:
        term = term.strip().lower()
        if len(term) >= 3 and term in text:
            return True
    known = {word for term in vocabulary for word in _WORD_RE.findall(term.lower())}
    return bool(set(_WORD_RE.findall(text)) & known)


def _slot_question(slot: str) -> str:
    return _SLOT_QUESTIONS[slot]


def _flow_matches(message: str) -> set[Flow]:
    matches: set[Flow] = set()
    if _DELIVERY_RE.search(message):
        matches.add(Flow.DELIVERY)
    if _DINING_RE.search(message):
        matches.add(Flow.DINING)
    if _TAKEAWAY_RE.search(message):
        matches.add(Flow.TAKEAWAY)
    return matches


def _single_match(message: str) -> Flow | None:
    matches = _flow_matches(message)
    return next(iter(matches)) if len(matches) == 1 else None


def _cancel_reply(flow: Flow) -> str:
    return CANCEL_TEMPLATE.format(flow_title=flow.value.capitalize())


def _asks_not_configured(message: str) -> bool:
    return bool(_NOT_CONFIGURED_RE.search(message))


def _next_assistant(
    history: Sequence[ChatTurn], index: int
) -> ChatTurn | None:
    for turn in history[index + 1 :]:
        if turn.role == "assistant":
            return turn
    return None


def _reask_count(history: Sequence[ChatTurn], reply: str) -> int:
    """Count consecutive trailing asks of the same slot question."""
    count = 0
    for turn in reversed(history):
        if turn.role == "assistant":
            if sanitize_message(turn.content) != reply:
                break
            count += 1
    return count


def _pending_switch_target(history: Sequence[ChatTurn]) -> Flow | None:
    for turn in reversed(history):
        if turn.role != "user":
            continue
        target = _single_match(sanitize_message(turn.content))
        if target is not None:
            return target
    return None


def _sanitize_state(state: FlowState, context: GroundingContext) -> FlowState:
    """Drop derived slot values that fail validation, and recompute stage."""
    if state.flow is None or not state.slots:
        return state

    order = _SLOT_ORDER[state.flow]
    clean: dict[str, str] = {}
    for slot in order:
        value = state.slots.get(slot)
        if not value:
            break
        if _validate_slot(state.flow, slot, value, clean, context) is not None:
            break
        clean[slot] = value

    if state.stage in (
        Stage.TERMINAL_HANDOFF,
        Stage.CANCELLED,
        Stage.CONFIRM_SWITCH,
    ):
        return replace(state, slots=clean)

    stage = (
        Stage.AWAIT_CONFIRM
        if all(clean.get(slot) for slot in order)
        else Stage.FLOW_ACTIVE
    )
    return replace(state, stage=stage, slots=clean)


def _validate_slot(
    flow: Flow,
    slot: str,
    value: str,
    slots: Mapping[str, str],
    context: GroundingContext,
) -> str | None:
    """Return an error string when a slot is invalid, else ``None``."""
    if slot in _CAPTURED_ONLY:
        return None

    if slot == "branch":
        return None if _match_branch(value, context) is not None else "unknown branch"

    if slot == "items":
        return None if _matches_menu(value, context.vocabulary) else "unknown item"

    if slot == "party size":
        match = _PARTY_RE.search(value)
        if match is None:
            return "party size must be a number"
        party = int(match.group(1))
        if party < 1:
            return "party size must be positive"
        branch = _match_branch(slots.get("branch", ""), context)
        seats = branch.seats if branch is not None else max(
            (b.seats for b in _branches(context)), default=0
        )
        if seats and party > seats:
            return f"party size exceeds {seats} seats"
        return None

    if slot == "time":
        match = _TIME_RE.search(value)
        if match is None:
            return "time must be HH:MM"
        hour = int(match.group(1))
        minute = int(match.group(2))
        branch = _match_branch(slots.get("branch", ""), context)
        hours = branch.hours if branch is not None else "24/7"
        if "24/7" not in hours:
            return "outside branch hours"
        items = slots.get("items", "")
        if "breakfast" in f"{items} {value}".lower():
            total = hour * 60 + minute
            if not 6 * 60 <= total <= 12 * 60:
                return "breakfast is 06:00–12:00"
        return None

    return None


def classify_flow(message: str, state: FlowState | None = None) -> Flow | None:
    """Return one channel when the message names exactly one.

    Returns ``None`` for no match or for multiple distinct channels; callers
    must ask the guest to clarify. It does not start or mutate a flow, and it
    does not answer the message.
    """
    return _single_match(sanitize_message(message))


def derive_state(
    history: Sequence[ChatTurn],
    *,
    context: GroundingContext | None = None,
) -> FlowState:
    """Rebuild flow state by replaying the stored transcript.

    It reads only role/content and applies the same deterministic triggers as
    ``apply_turn``. It does not validate slot values (``apply_turn`` sanitizes
    them with the live context), submit anything, or call a provider.
    """
    vocabulary = context.vocabulary if context is not None else ()
    flow: Flow | None = None
    stage = Stage.IDLE
    slots: list[str] = []
    switch_pending = False

    for index, turn in enumerate(history):
        if turn.role != "user":
            continue
        text = sanitize_message(turn.content)
        if not text:
            continue

        if _CANCEL_RE.search(text):
            if flow is not None:
                stage = Stage.CANCELLED
                slots = []
            continue

        if stage in (Stage.TERMINAL_HANDOFF, Stage.CANCELLED):
            target = _single_match(text)
            if target is not None:
                flow, stage, slots, switch_pending = target, Stage.FLOW_ACTIVE, [], False
            # A finished or cancelled flow stays closed until a channel is named.
            continue

        if flow is not None and _asks_not_configured(text):
            continue
        if flow is not None and not is_reply_in_scope(text, vocabulary):
            continue

        matches = _flow_matches(text)

        if switch_pending:
            target = _single_match(text)
            if (
                target is not None
                and target is not flow
                and _YES_RE.search(text)
            ):
                flow, stage, slots, switch_pending = (
                    target,
                    Stage.FLOW_ACTIVE,
                    [],
                    False,
                )
            elif target is not None and target is not flow and re.search(
                r"\bswitch to\b", text, re.IGNORECASE
            ):
                flow, stage, slots, switch_pending = (
                    target,
                    Stage.FLOW_ACTIVE,
                    [],
                    False,
                )
            continue

        if flow is not None and matches:
            target = _single_match(text)
            if target is not None and target is not flow:
                switch_pending = True
                stage = Stage.CONFIRM_SWITCH
                continue

        if flow is None:
            target = _single_match(text)
            if target is not None:
                flow, stage, slots = target, Stage.FLOW_ACTIVE, []
                continue

        if flow is not None:
            order = _SLOT_ORDER[flow]
            if _YES_RE.search(text) and len(slots) >= len(order):
                stage = Stage.TERMINAL_HANDOFF
                continue
            if len(slots) < len(order):
                if (
                    order[len(slots)] == "items"
                    and _RECOMMENDATION_RE.search(text)
                    and not _matches_menu(text, vocabulary)
                ):
                    continue
                question = _slot_question(order[len(slots)])
                following = _next_assistant(history, index)
                if (
                    following is not None
                    and sanitize_message(following.content) == question
                ):
                    continue
                slots.append(text)
                stage = Stage.FLOW_ACTIVE
            else:
                stage = Stage.AWAIT_CONFIRM

    if flow is None:
        return FlowState()

    order = _SLOT_ORDER[flow]
    slot_map = dict(zip(order, slots, strict=False))
    if stage in (Stage.TERMINAL_HANDOFF, Stage.CANCELLED):
        return FlowState(flow=flow, stage=stage, slots=slot_map)
    if switch_pending:
        return FlowState(flow=flow, stage=Stage.CONFIRM_SWITCH, slots=slot_map)
    return FlowState(
        flow=flow,
        stage=(
            Stage.AWAIT_CONFIRM
            if len(slots) >= len(order)
            else Stage.FLOW_ACTIVE
        ),
        slots=slot_map,
    )


def validate_slots(
    flow: Flow,
    slots: Mapping[str, str],
    *,
    context: GroundingContext,
) -> SlotReport:
    """Validate supplied slots against the live branch/menu snapshot.

    Only branch, item names, party size and time are checked. Quantity, name,
    phone, address and pickup time are always captured only. It does not
    reserve stock, submit an order, or confirm a reservation.
    """
    order = _SLOT_ORDER[flow]
    missing = tuple(slot for slot in order if not slots.get(slot))

    invalid: list[tuple[str, str]] = []
    for slot in order:
        value = slots.get(slot)
        if not value or slot in _CAPTURED_ONLY:
            continue
        prior = {key: val for key, val in slots.items() if key != slot}
        error = _validate_slot(flow, slot, value, prior, context)
        if error is not None:
            invalid.append((slot, error))

    captured = tuple(
        slot for slot in order if slot in _CAPTURED_ONLY and slots.get(slot)
    )
    return SlotReport(
        missing=missing,
        invalid=tuple(invalid),
        captured_only=captured,
        not_configured=_NOT_CONFIGURED_TOPICS,
    )


def enforce_boundary(
    message: str,
    decision: FlowDecision,
    *,
    state: FlowState | None = None,
) -> FlowDecision:
    """Reject a turn or reply that breaks the active channel boundary.

    It rejects a guest message that supplies another channel's slot by re-asking
    the current missing slot, and blocks replies that claim an order,
    reservation or payment was completed. It never captures, submits or
    confirms anything, and never inspects the provider or the network.
    """
    if decision.reply is None:
        return decision

    if _ORDER_CONFIRMED_RE.search(decision.reply):
        return FlowDecision("refuse", TERMINAL_HANDOFF, state or FlowState())

    active = state.flow if state is not None else None
    if active is not None:
        if _foreign_slot_term(active, message) is not None:
            next_slot = next(
                (
                    slot
                    for slot in _SLOT_ORDER[active]
                    if not state.slots.get(slot)
                ),
                None,
            )
            if next_slot is not None:
                return FlowDecision("ask_slot", _slot_question(next_slot), state)
        for flow, order in _SLOT_ORDER.items():
            if flow is active:
                continue
            for slot in order:
                # Only distinctive multi-word slots are checked; single generic
                # words like "time" or "items" appear in normal flow copy.
                if slot in _CAPTURED_ONLY or " " not in slot:
                    continue
                if re.search(rf"\b{re.escape(slot)}\b", decision.reply, re.IGNORECASE):
                    return FlowDecision("refuse", INVALID_SLOT_2ND, state or FlowState())

    return decision


def fail_closed(reason: str) -> FlowDecision:
    """Stop a flow after a repeated invalid answer.

    Returns the fixed second-attempt refusal and drops flow state. It does not
    guess a slot value, retry the provider, or hand off to a human.
    """
    del reason  # kept for diagnostics at call sites; never shown to the guest.
    return FlowDecision("refuse", INVALID_SLOT_2ND, FlowState())


def flow_prompt(state: FlowState) -> str:
    """Return the prompt section appended while a flow is active.

    The text only constrains collection. It cannot submit an order, reservation
    or payment, and it forbids inventing a policy that is not on file.
    """
    if state.flow is None:
        return ""

    flow = state.flow.value
    slots = ", ".join(_SLOT_ORDER[state.flow])
    return (
        f"FLOW MODE — {flow}:\n"
        f"The guest is in the {flow} flow. Collect ONLY these details, in this "
        f"order: {slots}.\n"
        "Ask for exactly ONE missing detail per reply. Never ask for a detail "
        "already given.\n"
        "Never change flow on your own. If the guest names a different channel, "
        "ask them to confirm the switch before changing anything.\n"
        "If the guest says cancel, stop, or never mind, confirm the cancellation "
        "in one sentence.\n"
        "If a detail has no policy in RESTAURANT DATA — minimum order, delivery "
        "fee, lead time, table availability, payment or tax — say it is not "
        "configured on file. Never invent it.\n"
        "Never confirm an order, reservation or payment; this concierge cannot "
        "submit them. A completed flow only records the guest's details for this "
        "demo; it never creates a booking or order.\n"
        "When the guest asks for a recommendation while the item slot is missing, "
        "this specific flow rule overrides the general broad-menu rule above: "
        "recommend only dishes in RESTAURANT DATA, use their listed prices and "
        "descriptions, then ask which item they want. Do not treat the suggestion "
        "as their selection.\n"
        "The 40-word limit still applies."
    )


def apply_turn(
    message: str,
    history: Sequence[ChatTurn],
    *,
    context: GroundingContext,
    enabled: bool,
) -> FlowDecision:
    """Decide one turn of an optional channel flow.

    When ``enabled`` is false it always returns ``proceed`` and changes
    nothing. When enabled it applies the existing scope gate, the deterministic
    triggers, slot validation and the fixed off-flow replies. It does not call
    the LLM, persist state, submit an order, take payment or book a table.
    """
    text = sanitize_message(message)
    if not enabled:
        return FlowDecision("proceed", None, FlowState())

    state = _sanitize_state(derive_state(history, context=context), context)

    # The existing scope gate still runs first: off-topic never reaches a flow.
    if state.flow is None:
        if not is_in_scope(text, context.vocabulary):
            return FlowDecision("refuse", SCOPE_REFUSAL, state)
    elif not is_reply_in_scope(text, context.vocabulary):
        return FlowDecision("refuse", SCOPE_REFUSAL, state)

    # Cross-flow slot contamination: a value that names another channel's slot
    # is never captured. Re-ask the current slot; a second consecutive foreign
    # value fails closed. Cancellation keeps priority over this check.
    if (
        state.flow is not None
        and state.stage is Stage.FLOW_ACTIVE
        and not _CANCEL_RE.search(text)
        and (foreign := _foreign_slot_term(state.flow, text)) is not None
    ):
        next_slot = next(
            (slot for slot in _SLOT_ORDER[state.flow] if not state.slots.get(slot)),
            None,
        )
        if next_slot is not None:
            if _reask_count(history, _slot_question(next_slot)) >= 2:
                return fail_closed(f"foreign slot: {foreign}")
            return enforce_boundary(
                message,
                FlowDecision("ask_slot", _slot_question(next_slot), state),
                state=state,
            )

    if _asks_not_configured(text):
        return FlowDecision("refuse", NOT_CONFIGURED, state)

    if _CANCEL_RE.search(text):
        if state.flow is not None:
            return FlowDecision(
                "cancel",
                _cancel_reply(state.flow),
                FlowState(flow=state.flow, stage=Stage.CANCELLED, slots={}),
            )
        return FlowDecision("proceed", None, state)

    matches = _flow_matches(text)

    # A finished or cancelled flow starts clean when a new channel is named.
    if state.stage in (Stage.TERMINAL_HANDOFF, Stage.CANCELLED):
        if len(matches) == 1:
            flow = next(iter(matches))
            return FlowDecision(
                "ask_slot",
                _slot_question(_SLOT_ORDER[flow][0]),
                FlowState(flow=flow, stage=Stage.FLOW_ACTIVE, slots={}),
            )
        if len(matches) > 1:
            return FlowDecision("clarify_flow", CLARIFY_FLOW, FlowState())
        return FlowDecision("proceed", None, FlowState())

    if state.stage is Stage.CONFIRM_SWITCH and state.flow is not None:
        target = classify_flow(text, state)
        if target is None:
            target = _pending_switch_target(history)
        if (
            target is not None
            and target is not state.flow
            and (_YES_RE.search(text) or re.search(r"\bswitch to\b", text, re.I))
        ):
            return FlowDecision(
                "ask_slot",
                _slot_question(_SLOT_ORDER[target][0]),
                FlowState(flow=target, stage=Stage.FLOW_ACTIVE, slots={}),
            )
        if target is not None and target is not state.flow:
            return FlowDecision(
                "confirm_switch",
                SWITCH_ACK_TEMPLATE.format(
                    current=state.flow.value, target=target.value
                ),
                state,
            )
        return FlowDecision("confirm_switch", CLARIFY_FLOW, state)

    # Cross-flow attempt while a flow is active: never switch silently.
    if state.flow is not None:
        others = {flow for flow in matches if flow is not state.flow}
        if others:
            if len(others) == 1:
                target = next(iter(others))
                return FlowDecision(
                    "confirm_switch",
                    CONFIRM_SWITCH_TEMPLATE.format(
                        current=state.flow.value, target=target.value
                    ),
                    FlowState(
                        flow=state.flow,
                        stage=Stage.CONFIRM_SWITCH,
                        slots=dict(state.slots),
                    ),
                )
            return FlowDecision("clarify_flow", CLARIFY_FLOW, state)

    # No active flow: entry triggers, ambiguity and the bare word "order".
    if state.flow is None:
        if _ORDER_ALONE_RE.match(text):
            return FlowDecision("clarify_flow", CLARIFY_FLOW, state)
        if len(matches) > 1:
            return FlowDecision("clarify_flow", CLARIFY_FLOW, state)
        if len(matches) == 1:
            flow = next(iter(matches))
            entry = FlowState(flow=flow, stage=Stage.FLOW_ACTIVE, slots={})
            return FlowDecision(
                "ask_slot", _slot_question(_SLOT_ORDER[flow][0]), entry
            )
        return FlowDecision("proceed", None, state)

    # Confirmation of a fully collected flow.
    if state.stage is Stage.AWAIT_CONFIRM:
        if _YES_RE.search(text):
            return FlowDecision(
                "handoff",
                TERMINAL_HANDOFF,
                replace(state, stage=Stage.TERMINAL_HANDOFF),
            )
        if _NO_RE.search(text):
            return FlowDecision(
                "cancel",
                _cancel_reply(state.flow),
                FlowState(flow=state.flow, stage=Stage.CANCELLED, slots={}),
            )
        return FlowDecision("ask_slot", CONFIRM_DETAILS, state)

    order = _SLOT_ORDER[state.flow]
    slots = dict(state.slots)
    next_slot = next((slot for slot in order if not slots.get(slot)), None)
    if next_slot is None:
        return FlowDecision(
            "ask_slot",
            CONFIRM_DETAILS,
            replace(state, stage=Stage.AWAIT_CONFIRM),
        )

    if (
        next_slot == "items"
        and _RECOMMENDATION_RE.search(text)
        and not _matches_menu(text, context.vocabulary)
    ):
        return FlowDecision("proceed", None, state)

    error = _validate_slot(state.flow, next_slot, text, slots, context)
    if error is not None:
        if _reask_count(history, _slot_question(next_slot)) >= 2:
            return fail_closed(error)
        return FlowDecision("ask_slot", _slot_question(next_slot), state)

    slots[next_slot] = text
    full = all(slots.get(slot) for slot in order)
    if full:
        decision = FlowDecision(
            "ask_slot",
            CONFIRM_DETAILS,
            FlowState(
                flow=state.flow,
                stage=Stage.AWAIT_CONFIRM,
                slots=slots,
            ),
        )
    else:
        following = next(slot for slot in order if not slots.get(slot))
        decision = FlowDecision(
            "ask_slot",
            _slot_question(following),
            FlowState(flow=state.flow, stage=Stage.FLOW_ACTIVE, slots=slots),
        )

    return enforce_boundary(message, decision, state=state)


__all__ = [
    "CANCEL_TEMPLATE",
    "CLARIFY_FLOW",
    "CONFIRM_DETAILS",
    "CONFIRM_SWITCH_TEMPLATE",
    "Flow",
    "FlowDecision",
    "FlowState",
    "INVALID_SLOT_2ND",
    "NOT_CONFIGURED",
    "SWITCH_ACK_TEMPLATE",
    "TERMINAL_HANDOFF",
    "SlotReport",
    "Stage",
    "apply_turn",
    "classify_flow",
    "derive_state",
    "enforce_boundary",
    "fail_closed",
    "flow_prompt",
    "validate_slots",
]
