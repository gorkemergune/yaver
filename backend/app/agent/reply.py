"""Clean-ups on the coordinator's final answer that a prompt alone doesn't guarantee."""

import re

from app.core.time_resolver import normalize

_SENTENCE = re.compile(r"[^.!?…]+(?:[.!?…]+|$)\s*")
_WORD = re.compile(r"\w+")
# "Karen:" / "Karen olarak sormak istiyorum:" in front of a question: a speaker label,
# not part of what is asked.
_LABEL = re.compile(r"^[^:?\n]{1,40}:\s+")
_COVERED = 0.9  # share of a question's words already asked before -> it is a repeat
_MIN_WORDS = 3  # shorter questions are dropped only when they repeat word for word


def _words(sentence: str) -> list[str]:
    # Words of 3+ letters, plus anything with a digit (course codes, dates, hours).
    return [
        w
        for w in _WORD.findall(normalize(sentence))
        if len(w) >= 3 or any(ch.isdigit() for ch in w)
    ]


def _is_repeat(question: str, asked: list[list[str]]) -> bool:
    words = _words(_LABEL.sub("", question.strip()))
    if not words:
        return False
    if any(words == earlier for earlier in asked):
        return True
    if len(words) < _MIN_WORDS:
        return False
    seen = {w for earlier in asked for w in earlier}
    if any(ch.isdigit() for w in words if w not in seen for ch in w):
        return False  # another course code / date / hour: a different question
    covered = sum(1 for w in words if w in seen) / len(words)
    return covered >= _COVERED


def dedupe_questions(text: str) -> str:
    """Drops a question sentence that repeats one already asked earlier in the answer
    (the same yaver question passed on twice, e.g. once in the yaver's line and once in a
    closing sentence). Everything else is kept as written."""
    asked: list[list[str]] = []
    lines = []
    for line in text.split("\n"):
        kept = []
        for sentence in _SENTENCE.findall(line):
            if sentence.rstrip().endswith("?"):
                if _is_repeat(sentence, asked):
                    continue
                asked.append(_words(_LABEL.sub("", sentence.strip())))
            kept.append(sentence)
        cleaned = "".join(kept).rstrip()
        if cleaned or not line.strip():
            lines.append(cleaned if line.strip() else line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


MAX_SOURCES = 5


def sources_footer(reply: str, sources: list[dict[str, str]]) -> str:
    """'Kaynaklar' for an answer built on web search results that names none of them
    (neither a URL nor a site): the user always sees where a fact came from. Empty when
    the answer already cites, or there were no results."""
    if not sources:
        return ""
    lowered = reply.lower()
    for source in sources:
        if source.get("url", "") in reply or (
            source.get("site") and source["site"].lower() in lowered
        ):
            return ""
    seen: dict[str, dict[str, str]] = {}
    for source in sources:
        seen.setdefault(source["url"], source)
    lines = [
        f"- {s.get('title') or s.get('site') or s['url']} ({s.get('site', '')}): {s['url']}"
        for s in list(seen.values())[:MAX_SOURCES]
    ]
    return "\n\nKaynaklar:\n" + "\n".join(lines)


_CITED_SITE = re.compile(r"\(((?:[\w-]+\.)+[a-z]{2,})\)")
_KEY = re.compile(r"\b(?:\w*\d\w*|[A-ZÇĞİÖŞÜ][\wçğıöşü]{2,})")
_COMMON = frozenset({"bu", "bir", "icin", "ile", "olarak", "yeni", "post", "kaynaklar"})


def _keys(text: str) -> set[str]:
    """Names and numbers of a line: what a snippet must contain to back it."""
    return {normalize(k) for k in _KEY.findall(text)} - _COMMON


def fix_citations(reply: str, sources: list[dict[str, str]]) -> tuple[str, int]:
    """A line that cites a site whose snippets have none of its names / numbers, while
    another site's do (live: Creator's Xiaomi idea came from an Instagram snippet but was
    cited as donanimhaber.com): the citation moves to that site. (reply, lines fixed)."""
    texts: dict[str, str] = {}
    for source in sources:
        site = source.get("site", "").lower()
        if site:
            texts[site] = (
                texts.get(site, "")
                + " "
                + normalize(f"{source.get('title', '')} {source.get('snippet', '')}")
            )
    if len(texts) < 2:
        return reply, 0
    fixed = 0
    lines = reply.split("\n")
    for i, line in enumerate(lines):
        cited = [s for s in _CITED_SITE.findall(line) if s.lower() in texts]
        if len(cited) != 1:
            continue
        site = cited[0].lower()
        keys = {k for k in _keys(_CITED_SITE.sub(" ", line)) if len(k) >= 3}
        if len(keys) < 2:
            continue
        if any(k in texts[site] for k in keys):
            continue
        hits = {other: sum(k in text for k in keys) for other, text in texts.items()}
        best = max(hits, key=lambda other: hits[other])
        if best != site and hits[best] >= 2:
            lines[i] = line.replace(f"({cited[0]})", f"({best})")
            fixed += 1
    return "\n".join(lines), fixed
