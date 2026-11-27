"""Live trial on the DEV database (real model, real web search - costs money): prints the
replies, every search result the team saw (to check the answer against its sources), URLs
in a reply that were not among the results, the cost and the number of searches.

    docker compose exec api python scripts/live_trial.py "Venture, rakipleri araştır" ...

Never against the live stack.
"""

import asyncio
import datetime as dt
import json
import re
import sys
from decimal import Decimal

from sqlalchemy import func, select

sys.path.insert(0, "/app")

from app.agent.coordinator import Coordinator
from app.agent.team import get_team
from app.config import get_settings
from app.db.models import IntegrationCall
from app.db.session import get_sessionmaker
from app.integrations import web_search as search
from app.llm.router import get_router

SEEN: list[dict[str, str]] = []


class Recording:
    def __init__(self, inner: search.WebSearch) -> None:
        self.inner = inner

    @property
    def name(self) -> str:
        return self.inner.name

    async def search(self, query: str, max_results: int = 5) -> list[search.SearchResult]:
        results = await self.inner.search(query, max_results)
        print(f"\n  [search] {query!r} -> {len(results)}")
        for r in results:
            SEEN.append(r.as_dict())
            print(f"    - {r.title} | {r.url} | {r.published or ''}\n      {r.snippet}")
        return results


async def main(messages: list[str]) -> None:
    settings = get_settings()
    real = search.get_web_search()
    assert real is not None, "no TAVILY_API_KEY in the dev container"
    search.get_web_search = lambda: Recording(real)  # type: ignore[assignment]
    coordinator = Coordinator(get_router(), get_team(), settings)
    sm = get_sessionmaker()
    async with sm() as session:
        before = await session.scalar(select(func.count()).select_from(IntegrationCall))
        total = Decimal(0)
        for text in messages:
            SEEN.clear()
            reply = await coordinator.handle(session, text, now=dt.datetime.now(dt.UTC))
            await session.commit()
            total += reply.cost_usd
            print(f"\n=== > {text}\n{reply.reply}\n")
            print("tools:", [(s["agent_id"], s["tool"], s.get("arguments")) for s in reply.trace])
            urls = set(re.findall(r"https?://[^\s)\]>,]+", reply.reply))
            known = {s["url"].rstrip("/") for s in SEEN}
            invented = [
                u for u in urls if u.rstrip("/.") not in known and u.rstrip("/") not in known
            ]
            print("urls in reply:", len(urls), "not among results:", invented)
            print("cost", reply.cost_usd)
        after = await session.scalar(select(func.count()).select_from(IntegrationCall))
        print(f"\nTOTAL cost ${total:.4f}, tavily calls {after - before}")
        print(json.dumps({"cost": str(total), "tavily": after - before}))


asyncio.run(main(sys.argv[1:]))
