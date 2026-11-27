"""research_summary: web results (+ materials) -> a summary with [n] on its claims, a
counter-views section, sources from what was cited; saved and linked to a project."""

import json
from typing import Any

import httpx2
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.intent_map import OWNERS
from app.db.models import EmployeeNote, IntegrationCall, ResearchNote
from app.integrations import web_search as search
from app.llm.types import LLMRequest
from app.services.research import NO_COUNTER, Passage, finish, uncited_share
from tests.agent_fakes import ScriptedLLM, call, example_team
from tests.db.test_agent_tools import context
from tests.db.test_projects import tool
from tests.db.test_shift_jobs import FakeSearch

SUMMARY = (
    "## Kısa özet\nYapay zekanın kısıtlanması tartışmalı bir konudur [1]. Kimileri riskleri "
    "öne çıkarır [2][9].\n\n## Lehine\nRiskler büyüktür [1].\n\n## Karşı görüşler\n"
    "Aşırı kural yeniliği yavaşlatır [3].\n\n## Açık sorular\nKim denetleyecek?\n\n"
    "## Kaynaklar\n1. modelin uydurduğu liste"
)


def web(n: int) -> Passage:
    return Passage("web", f"Başlık {n}", f"metin {n}", f"https://site{n}.com/a", f"site{n}.com")


def test_finish_keeps_the_numbers_honest() -> None:
    passages = [web(1), web(2), web(3), Passage("material", "ee211.pdf", "x", pages="s. 4")]
    text, sources = finish(SUMMARY, passages)
    assert "[9]" not in text  # points nowhere: dropped
    assert "modelin uydurduğu" not in text  # the model's own list is replaced
    assert text.endswith(
        "## Kaynaklar\n"
        "1. [Başlık 1](https://site1.com/a) - site1.com\n"
        "2. [Başlık 2](https://site2.com/a) - site2.com\n"
        "3. [Başlık 3](https://site3.com/a) - site3.com"
    )
    assert [s["n"] for s in sources] == [1, 2, 3]  # the material was not cited: not listed

    no_counter, _ = finish("## Kısa özet\nBir şey [1].", passages)
    assert NO_COUNTER in no_counter
    assert (
        uncited_share(
            "## A\nKaynaksız uzunca bir cümle burada duruyor.\n"
            "Bu cümle ise kaynağıyla birlikte duruyor [1]."
        )
        == 0.5
    )


def test_research_is_scholars_intent() -> None:
    assert OWNERS["research"] == "academic"
    team = example_team()
    for owner in ("academic", "startup"):
        member = team.get(owner)
        assert member is not None
        assert "research_summary" in {t.name for t in member.tools}
    academic = team.get("academic")
    assert academic is not None
    assert "web_search" not in {t.name for t in academic.tools}  # course answers stay on notes


async def test_a_summary_for_the_debate_project(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSearch()
    monkeypatch.setattr(search, "get_web_search", lambda: fake)
    await tool(context(session, "yaver"), "add_project", name="Münazara", area="school")

    def written(request: LLMRequest) -> Any:
        passages = request.messages[0].content
        assert "[1] (web: yapay zeka kısıtlanması lehine haberi 1 - site1.com)" in passages
        return call("research_summary", title="YZ kısıtlaması: lehte ve aleyhte", markdown=SUMMARY)

    llm = ScriptedLLM({"academic": [written]})
    ctx = context(session, "academic")
    ctx.llm = llm
    result = await tool(
        ctx,
        "research_summary",
        topic="yapay zeka kısıtlanması",
        queries=["yapay zeka kısıtlanması lehine"],
        project="münazara",
    )

    assert result["research"]["link"] == "[YZ kısıtlaması: lehte ve aleyhte](#/research?id=1)"
    assert result["research"]["project"] == "Münazara"
    # one query given: one for the other side is added
    assert fake.queries == [
        "yapay zeka kısıtlanması lehine",
        "yapay zeka kısıtlanması eleştiriler karşı görüşler",
    ]
    note = (await session.scalars(select(ResearchNote))).one()
    assert note.project_id is not None
    assert "## Karşı görüşler" in note.content_md
    purposes = (await session.scalars(select(IntegrationCall.purpose))).all()
    assert purposes == ["research", "research"]
    assert llm.purposes == ["research_summary"]
    notes = (await session.scalars(select(EmployeeNote.content))).all()
    assert notes == [] or notes[0].startswith("Araştırma özeti:")


async def test_nothing_to_summarize_from(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search, "get_web_search", lambda: None)
    ctx = context(session, "academic")
    ctx.llm = ScriptedLLM()
    result = await tool(ctx, "research_summary", topic="yapay zeka kısıtlanması")
    assert result["error"].startswith("nothing to summarize from: Web arama anahtarı")


async def test_the_page_and_the_project_detail(session: AsyncSession) -> None:
    project = await tool(context(session, "yaver"), "add_project", name="Münazara")
    session.add(
        ResearchNote(
            topic="t",
            title="Başlık",
            content_md="## Kısa özet\nx [1]",
            sources=[{"n": 1}],
            project_id=project["created"]["project_id"],
        )
    )
    await session.commit()
    from app.config import Settings, get_settings
    from app.db.session import get_session
    from app.main import create_app

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: Settings(_env_file=None, app_password=None)

    async def _session() -> Any:
        yield session

    app.dependency_overrides[get_session] = _session
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://t") as http:
        page = (await http.get("/api/research/1")).json()
        assert page["project"] == "Münazara"
        detail = (await http.get(f"/api/projects/{project['created']['project_id']}")).json()
        assert [r["title"] for r in detail["research"]] == ["Başlık"]
        download = await http.get("/api/research/1/download.md")
        assert download.text.startswith("# Başlık\n\n## Kısa özet")
        assert (await http.get("/api/research/9")).status_code == 404
    assert json.dumps(page)  # serializable
