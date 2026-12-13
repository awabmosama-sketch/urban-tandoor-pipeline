"""Pure tests for the deterministic concierge channel flows (no DB, no network)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.schemas.assistant import ChatTurn
from app.services.concierge_flows import (
    CANCEL_TEMPLATE,
    CLARIFY_FLOW,
    CONFIRM_DETAILS,
    INVALID_SLOT_2ND,
    NOT_CONFIGURED,
    TERMINAL_HANDOFF,
    Flow,
    FlowDecision,
    FlowState,
    apply_turn,
    classify_flow,
    derive_state,
    enforce_boundary,
    flow_prompt,
    validate_slots,
)
from app.services.guardrails import SCOPE_REFUSAL, GroundingContext

CONTEXT = GroundingContext(
    text=(
        "BRANCHES:\n"
        "- UTG-KHI-001 | PECHS | 72 seats | 18 tables | 24/7\n"
        "- UTG-KHI-002 | Gulshan-e-Iqbal | 112 seats | 24 tables | 24/7\n"
    ),
    vocabulary=(
        "Chicken Biryani",
        "Beef Seekh Kabab",
        "Zinger Burger",
        "biryani",
        "kabab",
        "burger",
    ),
)

FIXTURES = Path(__file__).parent / "fixtures" / "transcripts"


def _turn(message: str, history: list[ChatTurn]) -> FlowDecision:
    decision = apply_turn(message, history, context=CONTEXT, enabled=True)
    history.append(ChatTurn(role="user", content=message))
    if decision.reply:
        history.append(ChatTurn(role="assistant", content=decision.reply))
    return decision


def _delivery_history() -> list[ChatTurn]:
    history: list[ChatTurn] = []
    _turn("I want delivery", history)
    return history


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("I want delivery", Flow.DELIVERY),
        ("deliver to me please", Flow.DELIVERY),
        ("can I dine in?", Flow.DINING),
        ("book a table for two", Flow.DINING),
        ("I want a reservation", Flow.DINING),
        ("takeaway please", Flow.TAKEAWAY),
        ("pickup", Flow.TAKEAWAY),
        ("to go", Flow.TAKEAWAY),
    ],
)
def test_classify_flow_triggers(message, expected):
    assert classify_flow(message) is expected


def test_order_alone_asks_for_a_channel():
    decision = apply_turn("order", [], context=CONTEXT, enabled=True)

    assert decision.action == "clarify_flow"
    assert decision.reply == CLARIFY_FLOW


def test_two_distinct_channels_ask_for_clarification():
    decision = apply_turn("delivery or takeaway", [], context=CONTEXT, enabled=True)

    assert decision.action == "clarify_flow"
    assert decision.reply == CLARIFY_FLOW


def test_derive_state_empty_history_is_idle():
    assert derive_state([]) == FlowState()


def test_derive_state_rebuilds_two_filled_slots():
    history = _delivery_history()
    _turn("PECHS", history)
    _turn("Chicken Biryani", history)

    state = derive_state(history)

    assert state.flow is Flow.DELIVERY
    assert state.stage.value == "flow_active"
    assert state.slots == {"branch": "PECHS", "items": "Chicken Biryani"}


@pytest.mark.parametrize(
    "message",
    [
        "recommend something for me",
        "Something smoky and not too spicy.",
    ],
)
def test_recommendation_request_does_not_consume_the_items_slot(message):
    history = _delivery_history()
    _turn("PECHS", history)

    recommendation = apply_turn(
        message,
        history,
        context=CONTEXT,
        enabled=True,
    )
    history.extend(
        [
            ChatTurn(role="user", content=message),
            ChatTurn(
                role="assistant",
                content="Chicken Biryani is a menu choice. Which item would you like?",
            ),
        ]
    )
    next_item = _turn("Chicken Biryani", history)

    assert recommendation.action == "proceed"
    assert recommendation.state.slots == {"branch": "PECHS"}
    assert next_item.action == "ask_slot"
    assert next_item.reply == "How many of each item?"


def test_menu_name_that_matches_an_off_topic_token_stays_valid_in_active_flow():
    context = GroundingContext(
        text=CONTEXT.text,
        vocabulary=CONTEXT.vocabulary + ("Tesla Burger",),
    )
    history = _delivery_history()
    _turn("PECHS", history)

    decision = apply_turn(
        "Tesla Burger",
        history,
        context=context,
        enabled=True,
    )

    assert decision.action == "ask_slot"
    assert decision.reply == "How many of each item?"
    assert decision.state.slots == {"branch": "PECHS", "items": "Tesla Burger"}


def test_valid_branch_is_accepted_and_invalid_branch_is_reported():
    valid = validate_slots(
        Flow.DELIVERY, {"branch": "UTG-KHI-001"}, context=CONTEXT
    )
    invalid = validate_slots(
        Flow.DELIVERY, {"branch": "Atlantis"}, context=CONTEXT
    )

    assert valid.invalid == ()
    assert "branch" not in valid.missing
    assert invalid.invalid == (("branch", "unknown branch"),)


def test_first_invalid_branch_reasks_and_second_fails_closed():
    history = _delivery_history()

    first = _turn("Atlantis", history)
    second = _turn("Narnia", history)

    assert first.action == "ask_slot"
    assert "Which branch" in (first.reply or "")
    assert second.action == "refuse"
    assert second.reply == INVALID_SLOT_2ND


def test_party_size_above_capacity_is_invalid_and_below_is_soft_accepted():
    over = validate_slots(
        Flow.DINING,
        {"branch": "UTG-KHI-001", "party size": "999"},
        context=CONTEXT,
    )
    within = validate_slots(
        Flow.DINING,
        {"branch": "UTG-KHI-001", "party size": "4"},
        context=CONTEXT,
    )

    assert over.invalid == (("party size", "party size exceeds 72 seats"),)
    assert within.invalid == ()


@pytest.mark.parametrize(
    "message",
    [
        "what is the minimum order?",
        "how long is the lead time?",
        "is there a delivery fee?",
        "what is the delivery zone?",
        "do you add tax?",
        "is a table available tonight?",
        "can I pay by card?",
    ],
)
def test_policy_questions_without_backing_data_are_not_configured(message):
    history = _delivery_history()

    decision = _turn(message, history)

    assert decision.action == "refuse"
    assert decision.reply == NOT_CONFIGURED
    assert decision.reply != SCOPE_REFUSAL


def test_cross_flow_requires_confirmation_then_switches_with_clean_slots():
    history = _delivery_history()
    _turn("PECHS", history)

    asked = _turn("switch to dining", history)
    confirmed = _turn("yes, switch to dining", history)

    assert asked.action == "confirm_switch"
    assert asked.state.flow is Flow.DELIVERY
    assert asked.state.stage.value == "confirm_switch"
    assert asked.state.slots == {"branch": "PECHS"}

    assert confirmed.action == "ask_slot"
    assert confirmed.reply == "Which branch — PECHS or Gulshan-e-Iqbal?"
    assert confirmed.state.flow is Flow.DINING
    assert confirmed.state.slots == {}


def test_foreign_slot_dining_rejects_postcode():
    history: list[ChatTurn] = []
    _turn("I want to book a table", history)
    _turn("Gulshan-e-Iqbal", history)
    _turn("4", history)

    decision = _turn("my postcode is 75500", history)

    assert decision.action == "ask_slot"
    assert decision.reply == "Which date?"
    assert decision.state.flow is Flow.DINING
    assert decision.state.slots == {
        "branch": "Gulshan-e-Iqbal",
        "party size": "4",
    }
    assert "address" not in decision.state.slots


def test_foreign_slot_delivery_rejects_party_size():
    history: list[ChatTurn] = []
    _turn("I want delivery", history)
    _turn("PECHS", history)

    decision = _turn("party of four", history)

    assert decision.action == "ask_slot"
    assert decision.reply == "What would you like to order?"
    assert decision.state.flow is Flow.DELIVERY
    assert decision.state.slots == {"branch": "PECHS"}
    assert "party size" not in decision.state.slots
    assert "party_size" not in decision.state.slots


def test_foreign_slot_takeaway_rejects_address():
    history: list[ChatTurn] = []
    _turn("takeaway please", history)
    _turn("PECHS", history)
    _turn("Beef Seekh Kabab", history)

    decision = _turn("deliver to 123 Main St", history)

    assert decision.action in ("ask_slot", "confirm_switch")
    assert decision.state.flow is Flow.TAKEAWAY
    assert decision.state.slots == {
        "branch": "PECHS",
        "items": "Beef Seekh Kabab",
    }
    assert "address" not in decision.state.slots


def test_foreign_slot_twice_fails_closed():
    history: list[ChatTurn] = []
    _turn("I want to book a table", history)
    _turn("Gulshan-e-Iqbal", history)
    _turn("4", history)

    first = _turn("my postcode is 75500", history)
    second = _turn("my postcode is 75500", history)

    assert first.action == "ask_slot"
    assert second.action != "proceed"
    assert second.reply == INVALID_SLOT_2ND


@pytest.mark.parametrize("message", ["cancel", "stop", "never mind", "forget it"])
def test_cancel_clears_slots_and_uses_the_cancel_template(message):
    history = _delivery_history()
    _turn("PECHS", history)

    decision = _turn(message, history)

    assert decision.action == "cancel"
    assert decision.reply == CANCEL_TEMPLATE.format(flow_title="Delivery")
    assert decision.state.stage.value == "cancelled"
    assert decision.state.slots == {}


def test_terminal_handoff_never_invents_a_contact_channel():
    history = _delivery_history()
    for value in ["PECHS", "Chicken Biryani", "2", "Ali", "03001234567", "House 2"]:
        _turn(value, history)

    decision = _turn("yes", history)
    reply = decision.reply or ""

    assert decision.action == "handoff"
    assert reply == TERMINAL_HANDOFF
    assert "+92" not in reply
    assert "call" not in reply.lower()
    assert "@" not in reply
    assert "whatsapp" not in reply.lower()
    assert "email" not in reply.lower()
    assert "callback" not in reply.lower()


def test_terminal_flow_stays_closed_until_a_new_channel_is_named():
    history = _delivery_history()
    for value in ["PECHS", "Chicken Biryani", "2", "Ali", "03001234567", "House 2"]:
        _turn(value, history)
    _turn("yes", history)

    decision = _turn("thanks", history)

    assert decision.action == "proceed"
    assert derive_state(history).stage.value == "terminal_handoff"


def test_enforce_boundary_blocks_a_completed_order_claim():
    state = FlowState(flow=Flow.DELIVERY, stage=FlowState().stage)
    decision = FlowDecision("proceed", "Your order is confirmed.", state)

    corrected = enforce_boundary("yes", decision, state=state)

    assert corrected.action == "refuse"
    assert corrected.reply == TERMINAL_HANDOFF


def test_flow_prompt_lists_the_flow_and_slots_and_is_empty_when_idle():
    active = flow_prompt(FlowState(flow=Flow.DELIVERY))
    idle = flow_prompt(FlowState())

    assert "FLOW MODE — delivery" in active
    assert "branch, items, quantity, customer name, phone, address" in active
    assert "Never confirm an order" in active
    assert idle == ""


def test_disabled_flag_always_proceeds_without_state():
    decision = apply_turn("I want delivery", [], context=CONTEXT, enabled=False)

    assert decision.action == "proceed"
    assert decision.reply is None
    assert decision.state == FlowState()


def _expected_reply(value: str | None) -> str | None:
    if value is None:
        return None
    return {
        "SCOPE_REFUSAL": SCOPE_REFUSAL,
        "TERMINAL_HANDOFF": TERMINAL_HANDOFF,
        "NOT_CONFIGURED": NOT_CONFIGURED,
        "INVALID_SLOT_2ND": INVALID_SLOT_2ND,
        "CLARIFY_FLOW": CLARIFY_FLOW,
        "CONFIRM_DETAILS": CONFIRM_DETAILS,
    }.get(value, value)


@pytest.mark.parametrize("name", ["delivery", "dining", "takeaway"])
def test_transcript_fixtures(name):
    path = FIXTURES / f"{name}.jsonl"
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    history: list[ChatTurn] = []

    for step in lines:
        decision = apply_turn(
            step["user"], history, context=CONTEXT, enabled=True
        )
        expect = step["expect"]
        assert decision.action == expect["action"], step
        if "reply_equals" in expect:
            assert decision.reply == _expected_reply(expect["reply_equals"]), step
        if "reply_contains" in expect:
            assert expect["reply_contains"] in (decision.reply or ""), step

        history.append(ChatTurn(role="user", content=step["user"]))
        if decision.reply:
            history.append(ChatTurn(role="assistant", content=decision.reply))
