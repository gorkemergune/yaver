"""A sourced research summary: a few web searches (one of them for criticism / the other
side) plus the closest passages of the uploaded materials, numbered; one smart-tier call
writes a Markdown summary from them only, a [n] after every claim, with a "Karşı görüşler"
section. Code keeps the numbers honest: a number that points nowhere is dropped, the
"Kaynaklar" list is built from the passages actually cited, and a summary without its
counter-views section gets one that says the sources had none.
"""

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.schema import json_schema
from app.db.models import MaterialChunk
from app.integrations import web_search as websearch
from app.llm.types import ChatMessage, LLMRequest, ToolSpec

logger = logging.getLogger(__name__)
PURPOSE = "research_summary"  # routing.purposes -> smart
MAX_QUERIES = 3
RESULTS_PER_QUERY = 5
MATERIAL_HITS = 4
PASSAGE_CHARS = 1500
MAX_PASSAGES = 14
COUNTER = "Karşı görüşler"
NO_COUNTER = (
    f"## {COUNTER}\n\nKaynaklarda bu konuya karşı bir görüş ya da eleştiri bulunamadı; "
    "bu bölüm için ayrıca araştırma gerekir."
)


class WrittenSummary(BaseModel):
    title: str = Field(description="short Turkish title")
    markdown: str = Field(description="the summary in Markdown, Turkish, [n] after every claim")


TOOL = ToolSpec("research_summary", "Return the research summary.", json_schema(WrittenSummary))
PROMPT = (
    "You write a sourced research summary in Turkish for a university student, from the "
    "numbered passages given ONLY. Call research_summary once.\n"
    "- Markdown with ## headings: start with '## Kısa özet' (3-4 sentences), then 2-4 "
    "thematic sections, then '## " + COUNTER + "' (criticisms, the other side, limits - "
    "from the passages), then '## Açık sorular' (what the passages leave open).\n"
    "- Every factual sentence ends with its source number(s) in brackets: [2] or [1][4]. "
    "A sentence no passage supports is not written. Never invent numbers, names, dates or "
    "studies; never cite a passage that does not say the claim.\n"
    "- When the topic is a debate ('lehine ve aleyhine'), give both sides fairly, each "
    "argument with its source.\n"
    "- Do not add a sources list; code adds it. 400-800 words."
)


@dataclass(frozen=True, slots=True)
class Passage:
    kind: str  # "web" | "material"
    title: str
    text: str
    url: str = ""
    site: str = ""
    pages: str = ""
    published: str | None = None

    def header(self, n: int) -> str:
        where = self.site or self.pages
        when = f", {self.published}" if self.published else ""
        return f"[{n}] ({self.kind}: {self.title} - {where}{when})"


@dataclass(slots=True)
class Research:
    title: str
    markdown: str
    sources: list[dict[str, Any]]
    model: str
    searches: int = 0
    limited: str | None = None  # the daily limit stopped a search
    passages: list[Passage] = field(default_factory=list)


def default_queries(topic: str) -> list[str]:
    return [topic, f"{topic} eleştiriler karşı görüşler"]


async def gather(
    session: AsyncSession,
    topic: str,
    queries: list[str],
    search: websearch.WebSearch | None,
    *,
    course_id: int | None = None,
) -> tuple[list[Passage], int, str | None]:
    """(passages, searches made, limit note)."""
    passages: list[Passage] = []
    seen: set[str] = set()
    searches = 0
    limited = None
    if search is not None:
        for query in queries[:MAX_QUERIES]:
            try:
                results = await search.search(query, RESULTS_PER_QUERY)
            except websearch.SearchLimitError as exc:
                limited = str(exc)
                break
            except websearch.SearchError as exc:
                logger.warning("research search failed: %s", exc)
                continue
            searches += 1
            for r in results:
                if r.url in seen or not r.snippet.strip():
                    continue
                seen.add(r.url)
                passages.append(
                    Passage(
                        "web", r.title, r.snippet[:PASSAGE_CHARS], r.url, r.site, "", r.published
                    )
                )
    has_materials = await session.scalar(select(func.count()).select_from(MaterialChunk))
    if has_materials:
        from app.rag.store import search as material_search  # the embedder loads lazily

        try:
            hits = await material_search(session, topic, course_id=course_id, limit=MATERIAL_HITS)
        except Exception:  # the local embedding model missing must not stop the summary
            logger.exception("research: materials search failed")
            hits = []
        passages += [
            Passage("material", h.title, h.content[:PASSAGE_CHARS], pages=h.pages) for h in hits
        ]
    return passages[:MAX_PASSAGES], searches, limited


def finish(markdown: str, passages: list[Passage]) -> tuple[str, list[dict[str, Any]]]:
    """Numbers that point nowhere dropped, the counter-views section ensured, 'Kaynaklar'
    from the passages actually cited."""
    count = len(passages)
    text = re.sub(
        r"\[(\d+)\]", lambda m: m.group(0) if 1 <= int(m.group(1)) <= count else "", markdown
    ).rstrip()
    text = re.sub(r"\n#+\s*Kaynaklar\b.*", "", text, flags=re.S | re.I).rstrip()
    if not re.search(r"^#+\s*Karşı görüşler", text, flags=re.M | re.I):
        text += "\n\n" + NO_COUNTER
    cited = sorted({int(n) for n in re.findall(r"\[(\d+)\]", text)})
    sources: list[dict[str, Any]] = []
    lines = []
    for n in cited:
        p = passages[n - 1]
        if p.kind == "web":
            sources.append({"n": n, "kind": "web", "title": p.title, "url": p.url, "site": p.site})
            lines.append(f"{n}. [{p.title}]({p.url}) - {p.site}")
        else:
            sources.append({"n": n, "kind": "material", "title": p.title, "pages": p.pages})
            lines.append(f"{n}. {p.title}, {p.pages} (yüklü materyal)")
    if lines:
        text += "\n\n## Kaynaklar\n" + "\n".join(lines)
    return text, sources


def uncited_share(markdown: str) -> float:
    """Share of body sentences without a [n] (headings and the open questions aside)."""
    body = re.split(r"^#+\s*Açık sorular", markdown, flags=re.M | re.I)[0]
    sentences = [
        s.strip()
        for line in body.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
        for s in re.split(r"(?<=[.!?])\s+", line)
        if len(s.strip()) > 25
    ]
    if not sentences:
        return 1.0
    return sum(1 for s in sentences if not re.search(r"\[\d+\]", s)) / len(sentences)


async def write_summary(
    llm: Any, topic: str, passages: list[Passage], *, agent_id: str
) -> tuple[WrittenSummary, str] | None:
    numbered = "\n\n".join(f"{p.header(n)}\n{p.text}" for n, p in enumerate(passages, 1))
    response = await llm.complete(
        LLMRequest(
            system=PROMPT,
            messages=[ChatMessage("user", f"Konu: {topic}\n\nPasajlar:\n\n{numbered}")],
            tools=[TOOL],
            tool_choice="required",
            max_tokens=6000,
        ),
        purpose=PURPOSE,
        agent_id=agent_id,
    )
    call = next((c for c in response.tool_calls if c.name == TOOL.name), None)
    try:
        written = WrittenSummary.model_validate(call.arguments if call and call.arguments else {})
    except ValidationError:
        return None
    return written, f"{response.provider}/{response.model}"


async def research(
    session: AsyncSession,
    llm: Any,
    topic: str,
    *,
    queries: list[str] | None = None,
    search: websearch.WebSearch | None,
    agent_id: str,
    course_id: int | None = None,
) -> Research | None:
    """None when there is nothing to summarize from (no key and no materials)."""
    wanted = [q.strip() for q in (queries or []) if q.strip()] or default_queries(topic)
    if not any("eleştiri" in q or "karşı" in q or "aleyh" in q for q in wanted):
        wanted = [*wanted[: MAX_QUERIES - 1], f"{topic} eleştiriler karşı görüşler"]
    passages, searches, limited = await gather(session, topic, wanted, search, course_id=course_id)
    if not passages:
        return None
    written = await write_summary(llm, topic, passages, agent_id=agent_id)
    if written is None:
        return None
    summary, model = written
    text, sources = finish(summary.markdown, passages)
    share = uncited_share(text)
    if share > 0.4:
        logger.warning("research summary: %.0f%% of sentences without a source", share * 100)
    return Research(summary.title.strip()[:300], text, sources, model, searches, limited, passages)
