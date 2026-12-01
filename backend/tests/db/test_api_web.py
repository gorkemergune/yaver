"""HTTP API used by the web app: streaming chat, plans, attendance, team, history, undo."""

import io
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.coordinator import Coordinator
from app.agent.team import get_team
from app.api.chat import get_coordinator, get_session_factory
from app.config import Settings, get_settings
from app.db.models import Conversation, Message, RecurringBlock
from app.db.session import get_session
from app.main import create_app
from tests.agent_fakes import ScriptedLLM, call, example_team, say
from tests.db.test_ads import team_in_office
from tests.db.test_agent_scenarios import week_setup_script


@pytest.fixture
def llm() -> ScriptedLLM:
    return ScriptedLLM()


@pytest.fixture
async def client(
    session: AsyncSession, llm: ScriptedLLM, tmp_path: Path
) -> AsyncIterator[httpx2.AsyncClient]:
    app = create_app()
    # no login here, whatever APP_PASSWORD the environment has (tests/db/test_auth.py has it)
    app.dependency_overrides[get_settings] = lambda: Settings(
        upload_dir=tmp_path, app_password=None
    )

    async def _session() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = _session
    app.dependency_overrides[get_session_factory] = lambda: async_sessionmaker(
        session.bind, expire_on_commit=False
    )
    app.dependency_overrides[get_coordinator] = lambda: Coordinator(
        llm, example_team(), Settings(_env_file=None, upload_dir=tmp_path)
    )
    app.dependency_overrides[get_team] = example_team
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


async def stream(client: httpx2.AsyncClient, message: str, **extra: Any) -> list[dict[str, Any]]:
    response = await client.post("/api/chat/stream", json={"message": message, **extra})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    return [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]


async def test_stream_reports_progress_then_done(
    client: httpx2.AsyncClient, llm: ScriptedLLM, session: AsyncSession
) -> None:
    llm.scripts = week_setup_script().scripts

    events = await stream(client, "Pazartesi 9-11 Linear Algebra ... salı perşembe 19-20 spor")

    kinds = [event["type"] for event in events]
    assert kinds[0] == "turn"
    assert kinds[-1] == "done"
    assert [e["agent_id"] for e in events if e["type"] == "delegate"] == ["academic", "discipline"]
    tools = [e for e in events if e["type"] == "tool" and e["agent_id"] == "academic"]
    assert [t["tool"] for t in tools] == ["add_recurring_block", "add_recurring_block"]
    assert all(t["mutates"] and t["error"] is None for t in tools)
    replies = [e for e in events if e["type"] == "agent_reply"]
    assert [r["name"] for r in replies] == ["Scholar", "Coach"]
    # only the speaker (coordinator) streams text
    text = "".join(e["delta"] for e in events if e["type"] == "text")
    assert {e["agent_id"] for e in events if e["type"] == "text"} == {"yaver"}
    assert text.strip() == "Scholar derslerini, Coach sporu ekledi."
    done = events[-1]
    assert done["change_set_id"]
    assert {c["entity"] for c in done["changes"]} == {"courses", "recurring_blocks"}
    blocks = [c["data"] for c in done["changes"] if c["entity"] == "recurring_blocks"]
    assert blocks[0] == {
        "title": "Linear Algebra",
        "kind": "class",
        "weekday": 0,
        "start_time": "09:00:00",
        "end_time": "11:00:00",
    }
    assert await session.scalar(select(func.count()).select_from(RecurringBlock)) == 4


async def test_stream_error_saves_nothing(
    client: httpx2.AsyncClient, llm: ScriptedLLM, session: AsyncSession
) -> None:
    llm.add("yaver", call("delegate", agent_id="academic", instruction="x"))  # academic unscripted

    events = await stream(client, "x")

    assert events[-1] == {"type": "error", "code": "internal"}
    assert await session.scalar(select(func.count()).select_from(Message)) == 0


async def test_history_and_undo(client: httpx2.AsyncClient, llm: ScriptedLLM) -> None:
    llm.scripts = week_setup_script().scripts
    done = (await stream(client, "kurulum"))[-1]
    conversation_id = done["conversation_id"]

    history = (await client.get(f"/api/conversations/{conversation_id}/messages")).json()
    latest = (await client.get("/api/conversations/latest")).json()

    assert latest == {"conversation_id": conversation_id}
    assert [(m["role"], m["agent_id"]) for m in history["messages"]] == [
        ("user", None),
        ("assistant", "academic"),
        ("assistant", "discipline"),
        ("assistant", "yaver"),
    ]
    change_set = history["change_sets"][done["change_set_id"]]
    assert change_set["undone"] is False
    assert len(change_set["changes"]) == 6  # 2 courses + 4 blocks

    undo = await client.post(f"/api/changes/{done['change_set_id']}/undo")
    again = await client.post(f"/api/changes/{done['change_set_id']}/undo")
    after = (await client.get(f"/api/conversations/{conversation_id}/messages")).json()

    assert undo.json()["reverted"] == 6
    assert again.status_code == 404
    assert after["change_sets"][done["change_set_id"]]["undone"] is True
    assert (await client.get("/api/conversations/999/messages")).status_code == 404


async def test_plan_attendance_and_team(client: httpx2.AsyncClient, llm: ScriptedLLM) -> None:
    llm.scripts = week_setup_script().scripts
    await stream(client, "kurulum")

    day = (await client.get("/api/plan/day", params={"date": "2026-11-23"})).json()
    week = (await client.get("/api/plan/week", params={"date": "2026-11-25"})).json()
    default_day = (await client.get("/api/plan/day")).json()
    courses = (await client.get("/api/attendance")).json()["courses"]
    team = (await client.get("/api/team")).json()

    assert [item["title"] for item in day["items"]] == ["Linear Algebra"]
    assert day["weekday"] == "Pazartesi"
    assert week["week_start"] == "2026-11-23"
    assert [len(d["items"]) for d in week["days"]] == [1, 1, 1, 1, 0, 0, 0]
    assert default_day["date"] == default_day["today"]
    assert {c["course"] for c in courses} == {"EE211", "Linear Algebra"}
    assert team["coordinator"]["name"] == "Yaver"
    assert [(a["name"], a["color"]) for a in team["agents"]] == [
        ("Scholar", "#4cbcff"),
        ("Chrono", "#ffa070"),
        ("Coach", "#ece35e"),
        ("Mentor", "#4fe0c8"),
        ("Venture", "#ffb547"),
        ("Metrics", "#ff7eb0"),
        ("Creator", "#d29bff"),
        ("Buddy", "#86e886"),
        ("Campus", "#38d9c0"),
    ]


async def test_plain_chat_endpoint_still_works(
    client: httpx2.AsyncClient, llm: ScriptedLLM
) -> None:
    llm.add("yaver", say("Merhaba!"))

    body = (await client.post("/api/chat", json={"message": "selam"})).json()

    assert body["reply"] == "Merhaba!"
    assert body["changes"] == []


async def test_team_activity(client: httpx2.AsyncClient, llm: ScriptedLLM) -> None:
    llm.scripts = week_setup_script().scripts
    await stream(client, "kurulum")

    activity = (await client.get("/api/team/activity", params={"per_agent": 2})).json()["activity"]

    assert set(activity) == {"yaver", *(agent.id for agent in example_team().agents)}
    assert len(activity["academic"]) == 2  # limited, newest first
    assert activity["academic"][0]["entity"] == "recurring_blocks"
    assert activity["academic"][0]["data"]["title"] == "EE211 Lab"
    assert activity["discipline"][0]["data"]["title"] == "Spor"
    assert activity["agenda"] == []


async def test_onboarding_status_and_mode(client: httpx2.AsyncClient, llm: ScriptedLLM) -> None:
    before = (await client.get("/api/onboarding/status")).json()

    llm.add("onboarding", say("Merhaba! Adın ne?"))
    events = await stream(client, "Kuruluma başlayalım", mode="onboarding")
    during = (await client.get("/api/onboarding/status")).json()
    team = (await client.get("/api/team")).json()

    assert before == {"needed": True, "open_conversation_id": None}
    assert events[-1]["speaker"] == "onboarding"
    # still nothing set up: the card stays, and the open setup conversation is reported
    assert during == {"needed": True, "open_conversation_id": events[-1]["conversation_id"]}
    assert team["onboarding"]["name"] == "Yaver"


def png_bytes(size: tuple[int, int] = (64, 48)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (20, 90, 160)).save(out, format="PNG")
    return out.getvalue()


async def upload(client: httpx2.AsyncClient, *files: bytes) -> list[dict[str, Any]]:
    response = await client.post(
        "/api/uploads",
        files=[("files", (f"shot{i}.png", data, "image/png")) for i, data in enumerate(files)],
    )
    assert response.status_code == 200, response.text
    return list(response.json()["attachments"])


async def test_upload_and_fetch_images(client: httpx2.AsyncClient) -> None:
    first, second = await upload(client, png_bytes(), png_bytes((3200, 100)))

    fetched = await client.get(first["url"])
    junk = await client.post(
        "/api/uploads", files=[("files", ("notes.txt", b"hello", "text/plain"))]
    )

    assert first["mime"] == "image/png"
    assert (second["width"], second["height"]) == (1600, 50)  # scaled down
    assert fetched.status_code == 200
    assert fetched.headers["content-type"] == "image/png"
    assert Image.open(io.BytesIO(fetched.content)).size == (64, 48)
    assert junk.status_code == 415
    assert junk.json()["detail"]["code"] == "not_an_image"
    assert (await client.get("/api/uploads/999")).status_code == 404


async def test_chat_with_images(client: httpx2.AsyncClient, llm: ScriptedLLM) -> None:
    (image,) = await upload(client, png_bytes())
    llm.add("image_reader", call("image_contents", kind="other", summary="Bir kedi fotoğrafı"))
    llm.add("yaver", say("Güzel kedi!"))

    empty = await client.post("/api/chat", json={"message": "  "})
    unknown = await client.post("/api/chat", json={"message": "x", "attachment_ids": [999]})
    sent = await client.post("/api/chat", json={"message": "", "attachment_ids": [image["id"]]})
    again = await client.post("/api/chat", json={"message": "x", "attachment_ids": [image["id"]]})
    history = (
        await client.get(f"/api/conversations/{sent.json()['conversation_id']}/messages")
    ).json()

    assert empty.status_code == 422
    assert unknown.status_code == 422
    assert unknown.json()["detail"]["code"] == "bad_attachments"
    assert sent.status_code == 200, sent.text
    assert again.status_code == 422  # an image belongs to one message
    user = history["messages"][0]
    assert user["role"] == "user"
    assert [a["id"] for a in user["attachments"]] == [image["id"]]
    assert "context" not in user  # what the model read stays out of the chat view


async def test_the_main_chat_never_writes_into_an_employees_direct_chat(
    client: httpx2.AsyncClient, llm: ScriptedLLM, session: AsyncSession
) -> None:
    """QA O5: one conversation, one speaker - the main chat refuses a direct chat's id, the
    coordinator itself too; an id the database no longer has starts a new chat."""
    await team_in_office(session)
    direct = Conversation(title="Scholar", employee_id="academic")
    session.add(direct)
    await session.commit()

    plain = await client.post("/api/chat", json={"message": "selam", "conversation_id": direct.id})
    streamed = await client.post(
        "/api/chat/stream", json={"message": "selam", "conversation_id": direct.id}
    )
    with pytest.raises(ValueError, match="not the main chat's"):
        await Coordinator(llm, example_team(), Settings(_env_file=None)).handle(
            session, "selam", conversation_id=direct.id
        )
    await session.rollback()
    written = await session.scalar(select(func.count(Message.id)))
    llm.add("yaver", say("Merhaba!"))
    gone = await client.post("/api/chat", json={"message": "selam", "conversation_id": 987654})

    assert plain.status_code == 422
    assert plain.json()["detail"]["code"] == "not_the_main_chat"
    assert streamed.status_code == 422
    assert written == 0
    assert gone.status_code == 200
    fresh = await session.get(Conversation, gone.json()["conversation_id"])
    assert fresh is not None
    assert fresh.employee_id is None
