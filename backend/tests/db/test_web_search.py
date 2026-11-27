"""Web search for Venture / Creator / Mentor: the real providers' requests against a fake
API (Tavily: Bearer key; Brave), the daily limit (WEB_SEARCH_DAILY_LIMIT) over the chat and
shift jobs, results with their sources, and 'Kaynaklar' when an answer names none."""

import datetime as dt
import json
from typing import Any

import httpx2
import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.reply import sources_footer
from app.config import Settings
from app.db.models import IntegrationCall
from app.integrations import web_search as search
from app.office.shift_jobs import run_shift_job
from app.office.state import Office
from tests.agent_fakes import NOW, ScriptedLLM, call, say
from tests.db.test_agent_tools import context, tool
from tests.db.test_office import coordinator_with
from tests.db.test_shift_jobs import FakeSearch, example_config, notes_of, office  # noqa: F401

TAVILY_ANSWER = {
    "query": "q",
    "results": [
        {
            "title": "Yapay zeka girişimine yatırım",
            "url": "https://webrazzi.com/2026/11/yatirim",
            "content": "Bir girişim 2 milyon dolar yatırım aldı. " * 20,
            "published_date": "2026-11-27",
            "score": 0.9,
        },
        {"title": "Adresi olmayan", "content": "x"},  # no url: dropped
        {"title": "Rakip", "url": "https://www.example.com/rakip", "content": "Rakip ürün."},
    ],
}


class FakeProviderApi:
    """Answers like api.tavily.com / api.search.brave.com; keeps what was sent."""

    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx2.Response(self.status, json={"detail": {"error": "no"}})
        if request.url.host == "api.tavily.com":
            return httpx2.Response(200, json=TAVILY_ANSWER)
        return httpx2.Response(
            200,
            json={
                "web": {
                    "results": [
                        {
                            "title": "Brave sonucu",
                            "url": "https://site.com/a",
                            "description": "Açıklama",
                            "age": "2 days ago",
                        }
                    ]
                }
            },
        )


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> FakeProviderApi:
    fake = FakeProviderApi()
    monkeypatch.setattr(search, "TRANSPORT", httpx2.MockTransport(fake))
    return fake


async def test_tavily_request_and_results(api: FakeProviderApi) -> None:
    tavily = search.web_search_from(Settings(_env_file=None, tavily_api_key=SecretStr("tvly-test")))
    assert tavily is not None

    results = await tavily.search("yapay zeka yatırım", 3)

    [request] = api.requests
    assert str(request.url) == "https://api.tavily.com/search"
    assert request.headers["authorization"] == "Bearer tvly-test"
    body = json.loads(request.content)
    assert body == {
        "query": "yapay zeka yatırım",
        "max_results": 3,
        "search_depth": "basic",
        "include_answer": False,
    }
    assert "api_key" not in body  # the key travels in the header only
    assert [r.url for r in results] == [
        "https://webrazzi.com/2026/11/yatirim",
        "https://www.example.com/rakip",
    ]
    first = results[0].as_dict()
    assert first["site"] == "webrazzi.com"
    assert first["published"] == "2026-11-27"
    assert len(first["snippet"]) == 400


async def test_brave_request_and_results(api: FakeProviderApi) -> None:
    brave = search.web_search_from(Settings(_env_file=None, brave_api_key=SecretStr("b-key")))
    assert brave is not None
    [result] = await brave.search("x", 2)
    [request] = api.requests
    assert request.headers["x-subscription-token"] == "b-key"
    assert request.url.params["q"] == "x"
    assert (result.site, result.published) == ("site.com", "2 days ago")


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (401, "web search key refused (HTTP 401): check the key"),
        (432, "web search provider limit reached (HTTP 432)"),
        (500, "web search failed: HTTP 500"),
    ],
)
async def test_provider_errors_are_named(api: FakeProviderApi, status: int, message: str) -> None:
    api.status = status
    tavily = search.Tavily("tvly-bad")
    with pytest.raises(search.SearchError, match=message.replace("(", r"\(").replace(")", r"\)")):
        await tavily.search("x")


def settings_with(limit: int) -> Settings:
    return Settings(
        _env_file=None, tavily_api_key=SecretStr("tvly-test"), web_search_daily_limit=limit
    )


async def test_the_tool_cites_and_counts(
    session: AsyncSession,
    api: FakeProviderApi,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search, "get_settings", lambda: settings_with(5))
    monkeypatch.setattr(search, "get_web_search", lambda: search.Tavily("tvly-test"))
    ctx = context(session, agent_id="startup")

    result = await tool(ctx, "web_search", query="Nexa rakipleri", max_results=3)

    assert [r["n"] for r in result["results"]] == [1, 2]
    assert result["results"][0]["site"] == "webrazzi.com"
    assert "Kaynaklar" in result["cite"]
    assert [s["url"] for s in ctx.sources] == [r["url"] for r in result["results"]]
    [row] = (await session.scalars(select(IntegrationCall))).all()
    assert (row.provider, row.agent_id, row.purpose, row.status, row.results) == (
        "tavily",
        "startup",
        "tool",
        "ok",
        2,
    )


async def test_the_daily_limit_holds_for_everyone_and_resets_the_next_day(
    session: AsyncSession,
    office: Office,  # noqa: F811 (employees exist: the limit note goes to the notebook)
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeSearch()
    monkeypatch.setattr(search, "get_settings", lambda: settings_with(2))
    monkeypatch.setattr(search, "get_web_search", lambda: fake)

    assert "results" in await tool(context(session, "startup"), "web_search", query="aa")
    assert "results" in await tool(context(session, "content"), "web_search", query="bb")
    third = await tool(context(session, "startup"), "web_search", query="cc")
    fourth = await tool(context(session, "startup"), "web_search", query="dd")
    await session.commit()

    assert fake.queries == ["aa", "bb"]  # nothing sent over the limit
    assert third["status"] == fourth["status"] == "limit_reached"
    assert "WEB_SEARCH_DAILY_LIMIT=2" in third["message"]
    assert await notes_of(session, "startup") == [search.limit_note(2)]  # once a day
    statuses = (await session.scalars(select(IntegrationCall.status))).all()
    assert sorted(statuses) == ["limited", "limited", "ok", "ok"]

    tomorrow = context(session, "startup")
    tomorrow.now = NOW + dt.timedelta(days=1)
    assert "results" in await tool(tomorrow, "web_search", query="ee")
    assert fake.queries[-1] == "ee"


async def test_zero_turns_web_search_off(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSearch()
    monkeypatch.setattr(search, "get_settings", lambda: settings_with(0))
    monkeypatch.setattr(search, "get_web_search", lambda: fake)
    result = await tool(context(session, "content"), "web_search", query="aa")
    assert result["status"] == "limit_reached"
    assert result["message"] == "Web arama kapalı (WEB_SEARCH_DAILY_LIMIT=0)."
    assert fake.queries == []


async def test_shift_scan_writes_sources_and_counts_toward_the_limit(
    session: AsyncSession,
    office: Office,  # noqa: F811
    database_url: str,
) -> None:
    from sqlalchemy.ext.asyncio import async_sessionmaker

    fake = FakeSearch()
    settings = Settings(_env_file=None, database_url=database_url, web_search_daily_limit=1)
    note = await run_shift_job(
        "shift:startup:web_scan",
        now=NOW,
        settings=settings,
        sessionmaker=async_sessionmaker(session.bind, expire_on_commit=False),
        config=example_config(),
        web=fake,
    )
    assert note is not None
    # two topics, a limit of one: the second is not searched, and the note says why
    assert "(site1.com) <https://www.site1.com/a>" in note
    assert "WEB_SEARCH_DAILY_LIMIT=1" in note
    assert len(fake.queries) == 1
    purposes = (await session.scalars(select(IntegrationCall.purpose))).all()
    assert sorted(purposes) == ["web_scan", "web_scan"]  # one ok, one refused


def test_sources_footer() -> None:
    sources = [
        {"title": "Yatırım haberi", "url": "https://webrazzi.com/a", "site": "webrazzi.com"},
        {"title": "Yatırım haberi", "url": "https://webrazzi.com/a", "site": "webrazzi.com"},
        {"title": "", "url": "https://example.com/b", "site": "example.com"},
    ]
    assert sources_footer("Bir girişim yatırım aldı.", []) == ""
    assert sources_footer("Bir girişim yatırım aldı (Webrazzi.com).", sources) == ""
    assert sources_footer("Ayrıntı: https://example.com/b", sources) == ""
    assert sources_footer("Bir girişim yatırım aldı.", sources) == (
        "\n\nKaynaklar:\n"
        "- Yatırım haberi (webrazzi.com): https://webrazzi.com/a\n"
        "- example.com (example.com): https://example.com/b"
    )


async def test_an_answer_without_its_sources_gets_them(
    session: AsyncSession,
    office: Office,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeSearch()
    monkeypatch.setattr(search, "get_web_search", lambda: fake)
    llm = ScriptedLLM()
    llm.add("intent", call("route", parts=[{"intent": "startup", "text": "rakipleri araştır"}]))
    llm.add(
        "startup",
        call("web_search", query="Nexa rakipleri", max_results=2),
        say("İki rakip haberi buldum."),
    )
    llm.add("yaver", say("Venture: iki rakip haberi buldu."))
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    reply = await coordinator_with(llm, office).handle(
        session, "rakipleri araştır", now=NOW, emit=emit
    )

    assert reply.reply.startswith("Venture: iki rakip haberi buldu.\n\nKaynaklar:\n")
    assert "- Nexa rakipleri haberi 1 (site1.com): https://www.site1.com/a" in reply.reply
    assert events[-1]["type"] == "text"
    assert events[-1]["delta"].startswith("\n\nKaynaklar:")  # streamed too


def test_a_fact_cited_with_the_wrong_site_moves_to_the_right_one() -> None:
    """Live (Creator, Nexa Lab post ideas): the Xiaomi news was in the Instagram snippet,
    the answer cited donanimhaber.com."""
    from app.agent.reply import fix_citations

    sources = [
        {
            "site": "instagram.com",
            "title": "Teknolojide Bu Hafta Neler Oldu? | 21 Kasım 2026",
            "snippet": "Anthropic'ten 93,5 milyar dolarlık rekor halka arz! Xiaomi 18 Pro "
            "serisi tanıtıldı! Türkiye satış takvimi açıklandı!",
        },
        {
            "site": "donanimhaber.com",
            "title": "Teknoloji Haberleri 2026",
            "snippet": "Amazon'da robot süpürgelerde indirimlere ek indirim fırsatı başladı!",
        },
    ]
    reply = (
        "1. **Anthropic'in 93,5 milyar dolarlık halka arzı** - yorum postu (instagram.com).\n"
        "5. **Xiaomi 18 Pro serisinin Türkiye satış takvimi** - karşılaştırma (donanimhaber.com).\n"
        "6. **Robot süpürge indirimleri** - Amazon fırsatları (donanimhaber.com)."
    )
    fixed, moved = fix_citations(reply, sources)
    assert moved == 1
    assert "karşılaştırma (instagram.com)." in fixed
    assert "Amazon fırsatları (donanimhaber.com)." in fixed  # right already: kept
    assert fix_citations(fixed, sources) == (fixed, 0)
    assert fix_citations(reply, sources[:1]) == (reply, 0)  # one site: nothing to move to
