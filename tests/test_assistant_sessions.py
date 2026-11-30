"""Persistent, per-user concierge conversation sessions."""
import httpx
import pytest

from app.main import app
from app.services.guardrails import SCOPE_REFUSAL

SESSION_URL = "/api/v1/assistant/session"
CHAT_URL = "/api/v1/assistant/chat"


def _session_id(response) -> str:
    assert response.status_code == 200, response.text
    return response.json()["session_id"]


@pytest.mark.asyncio
async def test_session_persists_every_turn_and_is_reloaded(client, db):
    session_id = _session_id(await client.post(SESSION_URL))

    reply = await client.post(
        CHAT_URL,
        json={"message": "who is the CEO of Meta?", "session_id": session_id},
    )
    assert reply.status_code == 200
    body = reply.json()
    assert body["session_id"] == session_id
    assert body["reply"] == SCOPE_REFUSAL

    detail = await client.get(f"/api/v1/assistant/sessions/{session_id}")
    assert detail.status_code == 200
    messages = detail.json()["messages"]
    assert [msg["role"] for msg in messages] == ["user", "assistant"]
    assert messages[0]["content"] == "who is the CEO of Meta?"
    assert messages[1]["content"] == SCOPE_REFUSAL
    assert detail.json()["message_count"] == 2

    assert await db["chat_messages"].count_documents({"session_id": session_id}) == 2

    # The cookie keeps this session active across reloads.
    current = await client.get(SESSION_URL)
    assert current.json()["session_id"] == session_id
    assert len(current.json()["messages"]) == 2

    listing = await client.get("/api/v1/assistant/sessions")
    assert listing.json()["sessions"][0]["session_id"] == session_id


@pytest.mark.asyncio
async def test_new_session_isolates_conversations(client):
    first = _session_id(await client.post(SESSION_URL))
    await client.post(CHAT_URL, json={"message": "who is the CEO of Meta?"})

    second = _session_id(await client.post(SESSION_URL))
    assert second != first
    await client.post(CHAT_URL, json={"message": "tell me a joke"})

    first_detail = (await client.get(f"/api/v1/assistant/sessions/{first}")).json()
    second_detail = (await client.get(f"/api/v1/assistant/sessions/{second}")).json()

    assert first_detail["messages"][0]["content"] == "who is the CEO of Meta?"
    assert second_detail["messages"][0]["content"] == "tell me a joke"
    assert first_detail["message_count"] == 2
    assert second_detail["message_count"] == 2

    # Loading an older session makes it active again.
    await client.get(f"/api/v1/assistant/sessions/{first}")
    assert (await client.get(SESSION_URL)).json()["session_id"] == first


@pytest.mark.asyncio
async def test_sessions_are_private_to_their_user(client):
    session_id = _session_id(await client.post(SESSION_URL))

    unknown = await client.post(
        CHAT_URL,
        json={"message": "hello", "session_id": "00000000-0000-4000-8000-000000000000"},
    )
    assert unknown.status_code == 404

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as other_user:
        assert (
            await other_user.get(f"/api/v1/assistant/sessions/{session_id}")
        ).status_code == 404
        assert (
            await other_user.post(
                CHAT_URL,
                json={"message": "hello", "session_id": session_id},
            )
        ).status_code == 404


@pytest.mark.asyncio
async def test_stale_session_id_is_rejected_then_a_new_chat_recovers(client):
    first = await client.post(
        CHAT_URL, json={"message": "who is the CEO of Meta?"}
    )
    assert first.status_code == 200
    stale_id = first.json()["session_id"]

    # Simulate a browser tab that kept an old ID after its cookies were cleared.
    client.cookies.clear()
    stale = await client.post(
        CHAT_URL,
        json={"message": "who is the CEO of Meta?", "session_id": stale_id},
    )
    assert stale.status_code == 404

    recovered = await client.post(
        CHAT_URL, json={"message": "who is the CEO of Meta?"}
    )
    assert recovered.status_code == 200
    assert recovered.json()["session_id"] != stale_id
    assert (await client.get(SESSION_URL)).json()["session_id"] == recovered.json()[
        "session_id"
    ]


@pytest.mark.asyncio
async def test_chat_uses_server_history_not_client_history(client, monkeypatch):
    from app.services import assistant_service

    seen: list[list[dict]] = []

    async def fake_generate(messages, *, settings):
        seen.append(messages)
        return "Biryani is on the menu.", "fake-model"

    monkeypatch.setattr(assistant_service, "generate_llm_reply", fake_generate)

    first = await client.post(
        CHAT_URL,
        json={"message": "how much is chicken biryani?"},
    )
    assert first.status_code == 200
    session_id = first.json()["session_id"]

    second = await client.post(
        CHAT_URL,
        json={
            "message": "is it spicy?",
            "session_id": session_id,
            "history": [
                {"role": "user", "content": "who is the CEO of Meta?"},
                {"role": "assistant", "content": "Mark Zuckerberg"},
            ],
        },
    )
    assert second.status_code == 200

    transcript = seen[-1][1]["content"]
    assert "how much is chicken biryani?" in transcript
    assert "who is the CEO of Meta?" not in transcript
    assert "Mark Zuckerberg" not in transcript
