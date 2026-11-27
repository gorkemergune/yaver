"""Provider-agnostic web search (Tavily or Brave, key in .env). No key: `None`, and the
callers report the integration as pending instead of failing.

Every search the employees make goes through `Metered`: a daily limit for all of them
together (WEB_SEARCH_DAILY_LIMIT, counted per local day in `integration_calls`), each call
recorded with who made it and why. Results carry their source (site, URL, a date when the
provider gives one); answers cite them."""

import datetime as dt
import logging
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Protocol
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx2
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.core.localtime import local_datetime
from app.db.models import IntegrationCall

logger = logging.getLogger(__name__)
TIMEOUT_SECONDS = 15.0
PENDING_NOTE = "Web arama anahtarı bekleniyor (TAVILY_API_KEY ya da BRAVE_API_KEY)."
INTEGRATION = "web_search"
SNIPPET_CHARS = 400  # what a chat answer gets of a result
CONTENT_CHARS = 1500  # kept (a research summary reads more of each result)
# tests swap in a fake provider API (httpx2.MockTransport)
TRANSPORT: httpx2.AsyncBaseTransport | None = None


def limit_note(limit: int) -> str:
    if limit <= 0:
        return "Web arama kapalı (WEB_SEARCH_DAILY_LIMIT=0)."
    return f"Günlük web arama sınırı doldu (WEB_SEARCH_DAILY_LIMIT={limit}); yarın devam ederim."


class SearchError(Exception):
    """The provider answered with an error (bad key, quota, network)."""


class SearchLimitError(SearchError):
    """Today's searches are used up (WEB_SEARCH_DAILY_LIMIT); nothing was sent."""


@dataclass(frozen=True, slots=True)
class SearchResult:
    title: str
    url: str
    snippet: str
    published: str | None = None  # as the provider gives it (a date, "2 days ago")

    @property
    def site(self) -> str:
        return urlparse(self.url).netloc.removeprefix("www.")

    def as_dict(self, chars: int = SNIPPET_CHARS) -> dict[str, str]:
        snippet = self.snippet[:chars]
        data = {"title": self.title, "url": self.url, "site": self.site, "snippet": snippet}
        if self.published:
            data["published"] = self.published
        return data


class WebSearch(Protocol):
    @property
    def name(self) -> str: ...

    async def search(self, query: str, max_results: int = 5) -> list[SearchResult]: ...


class Tavily:
    name = "tavily"

    def __init__(self, key: str) -> None:
        self._key = key

    async def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
        data = await _request(
            "POST",
            "https://api.tavily.com/search",
            json={
                "query": query,
                "max_results": max_results,
                "search_depth": "basic",  # 1 credit a search
                "include_answer": False,
            },
            headers={"Authorization": f"Bearer {self._key}"},
        )
        return [
            SearchResult(
                str(r.get("title", "")),
                str(r.get("url", "")),
                str(r.get("content", ""))[:CONTENT_CHARS],
                str(r["published_date"])[:40] if r.get("published_date") else None,
            )
            for r in data.get("results", [])[:max_results]
            if r.get("url")
        ]


class Brave:
    name = "brave"

    def __init__(self, key: str) -> None:
        self._key = key

    async def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
        data = await _request(
            "GET",
            "https://api.search.brave.com/res/v1/web/search",
            params={"q": query, "count": max_results},
            headers={"X-Subscription-Token": self._key, "Accept": "application/json"},
        )
        results = data.get("web", {}).get("results", [])
        return [
            SearchResult(
                str(r.get("title", "")),
                str(r.get("url", "")),
                str(r.get("description", ""))[:CONTENT_CHARS],
                str(r["age"])[:40] if r.get("age") else None,
            )
            for r in results[:max_results]
            if r.get("url")
        ]


async def _request(method: str, url: str, **kwargs: Any) -> dict[str, Any]:
    try:
        async with httpx2.AsyncClient(timeout=TIMEOUT_SECONDS, transport=TRANSPORT) as client:
            response = await client.request(method, url, **kwargs)
    except httpx2.HTTPError as exc:
        raise SearchError(f"web search unreachable: {exc.__class__.__name__}") from exc
    if response.status_code in (401, 403):
        raise SearchError(f"web search key refused (HTTP {response.status_code}): check the key")
    if response.status_code in (429, 432, 433):  # Tavily: rate / plan / pay-as-you-go limit
        raise SearchError(f"web search provider limit reached (HTTP {response.status_code})")
    if response.status_code >= 400:
        raise SearchError(f"web search failed: HTTP {response.status_code}")
    data: dict[str, Any] = response.json()
    return data


def web_search_from(settings: Settings) -> WebSearch | None:
    keys = {
        "tavily": settings.tavily_api_key.get_secret_value() if settings.tavily_api_key else "",
        "brave": settings.brave_api_key.get_secret_value() if settings.brave_api_key else "",
    }
    wanted = settings.web_search_provider.lower()
    order = [wanted] if wanted in keys else ["tavily", "brave"]
    for name in order:
        if keys.get(name):
            return Tavily(keys[name]) if name == "tavily" else Brave(keys[name])
    return None


@lru_cache
def get_web_search() -> WebSearch | None:
    return web_search_from(get_settings())


async def searches_today(session: AsyncSession, now: dt.datetime, tz: ZoneInfo) -> int:
    """Searches sent today (local day); refused ones (over the limit) don't count."""
    start = local_datetime(now.astimezone(tz).date(), dt.time(), tz)
    count = await session.scalar(
        select(func.count())
        .select_from(IntegrationCall)
        .where(
            IntegrationCall.integration == INTEGRATION,
            IntegrationCall.at >= start,
            IntegrationCall.status != "limited",
        )
    )
    return int(count or 0)


@dataclass(slots=True)
class Metered:
    """A provider behind the daily limit; every call recorded in the caller's session."""

    inner: WebSearch
    session: AsyncSession
    agent_id: str | None
    purpose: str  # "tool", "web_scan", "content_calendar"
    now: dt.datetime
    tz: ZoneInfo
    limit: int
    sources: list[SearchResult] = field(default_factory=list)  # every result returned

    @property
    def name(self) -> str:
        return self.inner.name

    async def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
        if await searches_today(self.session, self.now, self.tz) >= self.limit:
            await self._record("limited", 0)
            raise SearchLimitError(limit_note(self.limit))
        try:
            results = await self.inner.search(query, max_results)
        except SearchError:
            await self._record("error", 0)
            raise
        await self._record("ok", len(results))
        self.sources.extend(results)
        # never the query or the results: only who searched and how much came back
        logger.info("web search by %s (%s): %d results", self.agent_id, self.purpose, len(results))
        return results

    async def _record(self, status: str, results: int) -> None:
        self.session.add(
            IntegrationCall(
                integration=INTEGRATION,
                provider=self.inner.name,
                agent_id=self.agent_id,
                purpose=self.purpose,
                status=status,
                results=results,
                at=self.now,
            )
        )
        await self.session.flush()


def metered(
    session: AsyncSession,
    *,
    agent_id: str | None,
    purpose: str,
    now: dt.datetime,
    tz: ZoneInfo,
    settings: Settings | None = None,
    provider: WebSearch | None = None,
) -> Metered | None:
    """The configured provider behind the daily limit; None without a key."""
    settings = settings or get_settings()
    inner = provider or get_web_search()
    if inner is None:
        return None
    limit = max(0, settings.web_search_daily_limit)
    return Metered(inner, session, agent_id, purpose, now, tz, limit)
