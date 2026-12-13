"""Flag-gated API integration for the concierge channel flows (thin, DB-backed).

The pure decision logic is covered by ``tests/test_concierge_flows.py``. These
tests only prove the two wiring points: the flag is off by default (today's
behaviour) and, when on, the two ``ask_concierge`` copies return the fixed
flow-guard reply before any provider call while the scope gate still wins.
"""
from __future__ import annotations

import pytest

from app.config import get_settings
from app.services.guardrails import SCOPE_REFUSAL

SESSION_URL = "/api/v1/assistant/session"
CHAT_URL = "/api/v1/assistant/chat"


def test_concierge_flows_are_enabled_by_default():
    from app.config import Settings

    assert Settings(_env_file=None).concierge_flows_enabled is True


@pytest.fixture(autouse=True)
def _settings_cache():
    """``get_settings`` is lru_cached: never leak a flag across tests."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def flows_off(monkeypatch):
    monkeypatch.setenv("CONCIERGE_FLOWS_ENABLED", "false")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def flows_on(monkeypatch):
    monkeypatch.setenv("CONCIERGE_FLOWS_ENABLED", "true")
    get_settings.cache_clear()
    yield
    monkeypatch.delenv("CONCIERGE_FLOWS_ENABLED", raising=False)
    get_settings.cache_clear()


async def _new_session(client) -> str:
    response = await client.post(SESSION_URL)
    assert response.status_code == 200, response.text
    return response.json()["session_id"]


@pytest.mark.asyncio
async def test_flag_off_keeps_todays_provider_path(client, monkeypatch, flows_off):
    from app.services import assistant_service

    async def fake_generate(messages, *, settings):
        return "Chicken Biryani is 420 PKR.", "fake-model"

    monkeypatch.setattr(assistant_service, "generate_llm_reply", fake_generate)

    session_id = await _new_session(client)
    response = await client.post(
        CHAT_URL,
        json={"message": "I want delivery", "session_id": session_id},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["reply"] == "Chicken Biryani is 420 PKR."
    assert body["model"] != "flow-guard"


@pytest.mark.asyncio
async def test_flag_on_flow_turn_returns_flow_guard_before_any_provider(
    client, monkeypatch, flows_on
):
    from app.services import assistant_service

    async def must_not_call(messages, *, settings):
        raise AssertionError("flow turns must not call the LLM provider")

    monkeypatch.setattr(assistant_service, "generate_llm_reply", must_not_call)

    session_id = await _new_session(client)
    response = await client.post(
        CHAT_URL,
        json={"message": "I want delivery", "session_id": session_id},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["model"] == "flow-guard"
    assert "Which branch" in body["reply"]


@pytest.mark.asyncio
async def test_flag_on_off_topic_still_returns_scope_guard(client, monkeypatch, flows_on):
    from app.services import assistant_service

    async def must_not_call(messages, *, settings):
        raise AssertionError("off-topic turns must not call the LLM provider")

    monkeypatch.setattr(assistant_service, "generate_llm_reply", must_not_call)

    session_id = await _new_session(client)
    response = await client.post(
        CHAT_URL,
        json={"message": "who is the CEO of Meta?", "session_id": session_id},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["reply"] == SCOPE_REFUSAL
    assert body["model"] == "scope-guard"


@pytest.mark.asyncio
async def test_recommendation_works_inside_locked_delivery_flow(client, monkeypatch, flows_on):
    from app.services import assistant_service

    provider_calls = []

    async def fake_generate(messages, *, settings):
        provider_calls.append(messages)
        return (
            "Chicken Biryani is listed on the menu. Which item would you like?",
            "fake-model",
        )

    monkeypatch.setattr(assistant_service, "generate_llm_reply", fake_generate)
    session_id = await _new_session(client)

    for message in ("I want delivery", "PECHS"):
        response = await client.post(
            CHAT_URL,
            json={"message": message, "session_id": session_id},
        )
        assert response.status_code == 200, response.text
        if message == "PECHS":
            assert response.json()["model"] == "flow-guard"
            assert response.json()["reply"] == "What would you like to order?"

    recommendation = await client.post(
        CHAT_URL,
        json={"message": "recommend something", "session_id": session_id},
    )
    assert recommendation.status_code == 200, recommendation.text
    assert recommendation.json()["reply"].startswith("Chicken Biryani")
    assert "Do not treat the suggestion as their selection." in provider_calls[0][0]["content"]

    chosen_item = await client.post(
        CHAT_URL,
        json={"message": "Chicken Biryani", "session_id": session_id},
    )
    assert chosen_item.status_code == 200, chosen_item.text
    assert chosen_item.json()["model"] == "flow-guard"
    assert chosen_item.json()["reply"] == "How many of each item?"
    assert len(provider_calls) == 1


@pytest.mark.asyncio
async def test_llm_recommendation_cannot_claim_order_completion(client, monkeypatch, flows_on):
    from app.services import assistant_service

    async def fake_generate(messages, *, settings):
        return "Your order is confirmed.", "fake-model"

    monkeypatch.setattr(assistant_service, "generate_llm_reply", fake_generate)
    session_id = await _new_session(client)
    for message in ("I want delivery", "PECHS"):
        await client.post(
            CHAT_URL,
            json={"message": message, "session_id": session_id},
        )

    response = await client.post(
        CHAT_URL,
        json={"message": "recommend something", "session_id": session_id},
    )
    assert response.status_code == 200, response.text
    assert response.json()["model"] == "flow-guard"
    assert "can't submit orders" in response.json()["reply"]
