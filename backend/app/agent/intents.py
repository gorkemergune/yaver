"""Intent-first routing: before the coordinator answers, one cheap call (`intent_classify`,
fast tier) splits the message into parts and names what the user wants to do in each.
Who owns an intent is fixed here, in code - never a guess from a word in the message: a
place ("Medipol", "Iceberg") or a course-sounding word decides nothing on its own.

The coordinator then delegates each owned part in code (app.agent.coordinator) and only
writes the answer; questions about the plan, memories and undo stay with the coordinator.
"""

import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from app.agent.intent_map import AREAS, OWNERS, Intent  # noqa: F401 (re-exported)
from app.agent.schema import json_schema
from app.core.time_resolver import normalize
from app.llm.types import ChatMessage, LLMRequest, ProviderError, ToolSpec

logger = logging.getLogger(__name__)

PURPOSE = "intent_classify"  # fast tier (providers.yaml routing.purposes)


class Part(BaseModel):
    intent: Intent
    text: str = Field(max_length=2000, description="the user's own words for this part")


class Classification(BaseModel):
    parts: list[Part] = Field(min_length=1, max_length=5)


TOOL = ToolSpec(
    "route",
    "Split the message into parts and name each part's intent.",
    json_schema(Classification),
)
# The rules and the intents with examples (kept out of code: long lines of prose).
PROMPT = (Path(__file__).with_name("prompts") / "intents.md").read_text(encoding="utf-8")


# The startup's repository or a week folder of its team named in a part: it is Venture's,
# whatever the model called it (live: "üyeler week3'te yaptığı projeleri sunacak, kim ne
# yapmış bana bir taslak hazırla. github/owner/startup" was "content" -> Creator, who
# said "alanım değil"). Only parts the model gave to nobody in particular or to content.
STARTUP_SIGNAL = re.compile(
    r"\bgithub\b|github\.com|\brepo(?:su|suna|sundan|sunda|ya|dan|da|nun|yu)?\b"
    r"|\bweek[-_ ]?\d{1,2}\b"
)
TO_STARTUP = frozenset({"content", "other", "question"})
# The team's website by name: Campus's, also when the model said startup (the repo signal
# above would send "nexa-campus reposunda ne değişti" to Venture). A university campus is not
# it ("kampüste dersim var"): only the site, its page or its repository.
CAMPUS_SIGNAL = re.compile(
    r"nexa\s*-?\s*campus|nexacampus|ekip sayfa|kampus (?:site|sayfa|repo)|sitedeki ekip"
)
TO_CAMPUS = TO_STARTUP | {"startup"}
# A specialist that answers "not my area" in words instead of calling handoff
NOT_MINE = re.compile(
    r"alanim(?:in)? (?:disinda|degil)|alanima girmiyor|benim (?:isim|alanim|gorevim) degil"
    r"|uzmanlik alanim(?:in)? disinda|bu (?:konu|is) (?:benim )?alanim(?:da)? degil"
)


# "I can't" without having tried (normalized text): live, Venture said "repoya erişimim
# yok, aracım yok" without calling anything; Scholar-like answers asked the user to paste
# what a tool can read
GIVE_UP = re.compile(
    r"erisim(?:im)? yok|erisemiyorum|erisimim bulunmuyor|aracim yok|aracim bulunmuyor"
    r"|(?:bunu |bu istegi )?yapamiyorum|yapamam\b|yapamayacagim|imkanim yok|yetkim yok"
    r"|yapistir|kopyalayip|kopyala\b|metnini (?:bana )?(?:gonder|at|yaz)"
    # "doğrudan sorgulayamıyor / bakamıyorum / okuyamıyor" (live set: Metrics, no tool run)
    r"|(?:bak|sorgula|oku|ulas|gor|cek|eris|getir|hesapla|bul)y?(?:a|e)m(?:iyor|am)"
)
# naming the setting that is missing is the right way to say it (GITHUB_STARTUP_REPO, ...)
SETTING = re.compile(r"\b[A-Z][A-Z0-9]*_(?:[A-Z0-9]+_)*(?:KEY|TOKEN|REPO|ID|URL)\b")
TRIED = frozenset({"resolve_date", "delegate", "handoff", "add_note", "get_notes"})


def gives_up(reply: str) -> bool:
    """The answer says it can't (no access, no tool, "paste it to me") and names no setting."""
    return GIVE_UP.search(normalize(reply)) is not None and SETTING.search(reply) is None


def tried_tools(trace: Sequence[Mapping[str, Any]], agent_id: str | None = None) -> bool:
    """A real tool ran (not only dates / routing / the notebook), for `agent_id` if given."""
    return any(
        step.get("tool") not in TRIED and (agent_id is None or step.get("agent_id") == agent_id)
        for step in trace
    )


def startup_signal(text: str) -> bool:
    return STARTUP_SIGNAL.search(normalize(text)) is not None


def campus_signal(text: str) -> bool:
    return CAMPUS_SIGNAL.search(normalize(text)) is not None


def declines(reply: str) -> bool:
    """The reply says the request is not this employee's area (and does nothing)."""
    return NOT_MINE.search(normalize(reply)) is not None


def names_note(names: Mapping[str, Sequence[str]]) -> str:
    """The user's own names for things, by intent (agents.yaml `keywords`, e.g. the startup's
    name): the classifier can't know that "Nexa" is the startup."""
    lines = [f"- {', '.join(words)}: {intent}" for intent, words in names.items() if words]
    if not lines:
        return ""
    return (
        "\n\nNames this user gives their own things (a request about them, their people or "
        "their work belongs to that intent unless it plainly asks for something else, e.g. a "
        "calendar entry):\n" + "\n".join(lines)
    )


@dataclass(frozen=True, slots=True)
class Routed:
    intent: str
    text: str
    owner: str | None  # employee id, None = the coordinator


def owner_of(intent: str, team_ids: set[str]) -> str | None:
    owner = OWNERS.get(intent)
    return owner if owner in team_ids else None


async def classify(
    llm: Any,
    text: str,
    team_ids: set[str],
    *,
    open_question: str | None = None,
    names: Mapping[str, Sequence[str]] | None = None,
) -> list[Routed] | None:
    """The parts of the message with their owners; None when no model answered (the
    coordinator then routes on its own, as before)."""
    content = f"Mesaj: {text}"
    if open_question:
        content = f"Açık soru (ekip az önce sordu): {open_question}\n\n{content}"
    request = LLMRequest(
        system=PROMPT + names_note(names or {}),
        messages=[ChatMessage("user", content)],
        tools=[TOOL],
        tool_choice="required",
        max_tokens=600,
    )
    try:
        response = await llm.complete(request, purpose=PURPOSE, agent_id="yaver")
        call = next((c for c in response.tool_calls if c.name == TOOL.name), None)
        if call is None or call.arguments is None:
            raise ValueError("the model did not call route")
        parts = Classification.model_validate(call.arguments).parts
    except (ProviderError, ValidationError, ValueError) as exc:
        logger.warning("intent classification failed: %s", exc)
        return None
    except Exception as exc:  # e.g. LLMUnavailableError: routing falls back, chat goes on
        logger.warning("intent classification failed: %r", exc)
        return None
    if not open_question:
        parts = [p if p.intent != "answer" else Part(intent="other", text=p.text) for p in parts]
    parts = [
        Part(intent="campus", text=p.text)
        if "campus" in team_ids and p.intent in TO_CAMPUS and campus_signal(p.text or text)
        else Part(intent="startup", text=p.text)
        if p.intent in TO_STARTUP and startup_signal(p.text or text)
        else p
        for p in parts
    ]
    routed = [Routed(p.intent, p.text.strip() or text, owner_of(p.intent, team_ids)) for p in parts]
    logger.info("intents for %r: %s", text, [(r.intent, r.owner) for r in routed])
    return routed
