"""Projects: chat tools (create / update / close / link, undo), tasks and events under a
project, the Projects tab API and the Sunday meeting's project review."""

import datetime as dt
from typing import Any

import httpx2
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.intent_map import OWNERS
from app.agent.tools import run_tool
from app.agent.tools.projects import parse_link
from app.core.change_log import undo_change_set
from app.db.models import Event, Message, Project, Task
from app.db.models.enums import ProjectArea, ProjectStatus, TaskStatus
from app.jobs.runner import run_job
from app.services.projects import find_projects, name_matches, weekly_review
from tests.agent_fakes import ScriptedLLM, call, example_team
from tests.db.test_agent_tools import IST, NOW, context
from tests.db.test_api_web import client, llm  # noqa: F401 (fixtures)
from tests.db.test_jobs import at, settings  # noqa: F401 (fixtures)


async def tool(ctx: Any, tool_name: str, **arguments: Any) -> dict[str, Any]:
    return await run_tool(tool_name, arguments, ctx)


async def nexa(session: AsyncSession) -> dict[str, Any]:
    ctx = context(session, "yaver")
    result = await tool(
        ctx,
        "add_project",
        name="Nexa Lab",
        area="startup",
        next_due_date="2026-11-30",
        next_due_title="MVP demo",
        links=["https://github.com/acme/nexa"],
    )
    assert "created" in result, result
    return result


def test_links_from_plain_text() -> None:
    assert parse_link("https://github.com/acme/nexa") == {
        "label": "GitHub",
        "url": "https://github.com/acme/nexa",
    }
    assert parse_link("Jüri formu: https://forms.example/x).") == {
        "label": "Jüri formu",
        "url": "https://forms.example/x",
    }
    assert parse_link("drive klasörü") is None


def test_names_match_by_word_prefixes() -> None:
    assert name_matches("nexa", "Nexa Lab")
    assert name_matches("tübitak dudak", "TÜBİTAK 2209-A: dudak okuma / VSR")
    assert name_matches("iceberg", "Iceberg: Property Search mission")
    assert not name_matches("nexa demo", "Nexa Lab")


def test_projects_are_the_coordinators_intent() -> None:
    assert "project" in OWNERS
    assert OWNERS["project"] is None
    team = example_team()
    tools = {t.name for t in team.coordinator.tools}
    assert {"add_project", "update_project", "close_project", "get_projects"} <= tools
    for owner in ("startup", "career", "academic", "agenda"):
        member = team.get(owner)
        assert member is not None
        assert "get_projects" in {t.name for t in member.tools}, owner


async def test_a_project_gets_its_owner_from_its_area(session: AsyncSession) -> None:
    created = await nexa(session)
    project = await session.get(Project, created["created"]["project_id"])
    assert project is not None
    assert project.owner_id == "startup"  # no owner named: the startup area is Venture's
    assert project.area is ProjectArea.STARTUP
    assert project.links == [{"label": "GitHub", "url": "https://github.com/acme/nexa"}]

    research = await tool(
        context(session, "yaver"), "add_project", name="TÜBİTAK 2209-A", area="research"
    )
    assert research["created"]["project_id"]
    named = await tool(
        context(session, "yaver"), "add_project", name="Yaver", area="personal", owner="yaver"
    )
    rows = {p.name: p.owner_id for p in (await session.scalars(select(Project))).all()}
    assert rows["TÜBİTAK 2209-A"] == "academic"
    assert rows["Yaver"] == "yaver", named
    # a specialist adding one in its own chat keeps it
    own = await tool(context(session, "career"), "add_project", name="Iceberg mission")
    assert own["created"]["project_id"]
    assert (await find_projects(session, "iceberg"))[0].owner_id == "career"


async def test_the_same_project_twice_is_refused(session: AsyncSession) -> None:
    await nexa(session)
    again = await tool(context(session, "yaver"), "add_project", name="nexa lab")
    assert again["error"] == "this project exists already"


async def test_update_close_and_undo(session: AsyncSession) -> None:
    await nexa(session)
    ctx = context(session, "yaver")
    updated = await tool(
        ctx,
        "update_project",
        project="nexa",
        next_due_date="2026-12-04",
        next_due_title="Jüri sunumu",
        add_links=["Drive: https://drive.example/x"],
        add_note="demo ertelendi",
    )
    assert updated["updated"]["next_due"] == "2026-12-04 Jüri sunumu"
    project = (await find_projects(session, "nexa"))[0]
    assert [link["label"] for link in project.links] == ["GitHub", "Drive"]
    assert project.notes == "23.11: demo ertelendi"

    closing = context(session, "yaver")
    closed = await tool(closing, "close_project", project="nexa")
    assert closed["closed"]["status"] == "done"
    await session.refresh(project)
    assert project.closed_at == NOW

    await undo_change_set(session, closing.change_set_id, NOW)  # "geri al": open again
    await session.refresh(project)
    reopened = await session.get(Project, project.id)
    assert reopened is not None
    assert (reopened.status, reopened.closed_at) == (ProjectStatus.ACTIVE, None)
    assert reopened.next_due_on == dt.date(2026, 12, 4)  # the earlier update stays


async def test_unknown_or_ambiguous_project_is_asked(session: AsyncSession) -> None:
    await nexa(session)
    await tool(context(session, "yaver"), "add_project", name="Nexa web sitesi")
    ctx = context(session, "agenda")
    unknown = await tool(ctx, "add_task", title="Rapor", date="2026-11-24", project="Medipol")
    assert "no project named" in unknown["error"]
    assert set(unknown["projects"]) == {"Nexa Lab", "Nexa web sitesi"}
    both = await tool(ctx, "add_task", title="Rapor", date="2026-11-24", project="nexa")
    assert both["candidates"] == ["Nexa Lab", "Nexa web sitesi"]
    assert (await session.scalars(select(Task))).all() == []


async def test_tasks_and_events_go_under_a_project(session: AsyncSession) -> None:
    created = await nexa(session)
    project_id = created["created"]["project_id"]
    ctx = context(session, "agenda")
    task = await tool(ctx, "add_task", title="Pitch deck", date="2026-11-26", project="Nexa Lab")
    assert task["created"]["project_id"] == project_id
    event = await tool(
        ctx,
        "add_event",
        kind="deadline",
        title="Başvuru formu",
        date="2026-11-27",
        project="nexa",
    )
    assert "created" in event, event
    followup = await tool(ctx, "add_followup", title="Jüri dönüşü", project="nexa")
    assert followup["created"]["project_id"] == project_id

    # an older task put under it afterwards
    plain = await tool(ctx, "add_task", title="Logo", date="2026-11-25")
    linked = await tool(ctx, "link_to_project", project="nexa", task_id=plain["created"]["task_id"])
    assert linked["linked"][0]["title"] == "Logo"

    details = await tool(context(session, "startup"), "get_projects", project="nexa")
    assert [t["title"] for t in details["open_tasks"]] == ["Logo", "Pitch deck"]
    assert details["upcoming_events"][0]["title"] == "Başvuru formu"
    assert details["waiting_followups"][0]["title"] == "Jüri dönüşü"
    # the linked deadline (27th) is sooner than the project's own deliverable (30th)
    assert details["next_due"] == "2026-11-27 Başvuru formu"

    listing = await tool(context(session, "yaver"), "get_projects")
    assert listing["projects"][0]["open_tasks"] == 2
    assert listing["projects"][0]["waiting_followups"] == 1


async def test_the_projects_tab(
    client: httpx2.AsyncClient,  # noqa: F811
    session: AsyncSession,
) -> None:
    created = await nexa(session)
    project_id = created["created"]["project_id"]
    ctx = context(session, "agenda")
    today = dt.datetime.now(IST).date()
    await tool(ctx, "add_task", title="Pitch deck", date=today.isoformat(), project="nexa")
    done = await tool(ctx, "add_task", title="Logo", date=today.isoformat(), project="nexa")
    await tool(ctx, "complete_task", task_id=done["created"]["task_id"])
    await tool(context(session, "yaver"), "add_project", name="Münazara", area="school")
    await tool(context(session, "yaver"), "add_project", name="Eski iş", area="work")
    await tool(context(session, "yaver"), "close_project", project="eski", outcome="dropped")
    await session.commit()

    cards = (await client.get("/api/projects")).json()
    names = [p["name"] for p in cards["projects"]]
    assert names == ["Münazara", "Nexa Lab"] or names[0] == "Nexa Lab"
    nexa_card = next(p for p in cards["projects"] if p["name"] == "Nexa Lab")
    assert nexa_card["owner_id"] == "startup"
    assert nexa_card["open_tasks"] == 1
    assert "Eski iş" not in names
    every = (await client.get("/api/projects", params={"closed": "true"})).json()
    assert every["projects"][-1]["name"] == "Eski iş"  # closed ones last

    detail = (await client.get(f"/api/projects/{project_id}")).json()
    assert [t["title"] for t in detail["tasks"]] == ["Pitch deck"]
    assert [t["title"] for t in detail["done_tasks"]] == ["Logo"]
    assert detail["links"][0]["url"] == "https://github.com/acme/nexa"
    assert (await client.get("/api/projects/999")).status_code == 404


async def test_sunday_review_lists_deliverables_and_quiet_projects(session: AsyncSession) -> None:
    await nexa(session)  # due 30 Nov
    ctx = context(session, "yaver")
    await tool(ctx, "add_project", name="Medipol MRgFUS", area="research", owner="career")
    await tool(ctx, "add_project", name="Uzak", area="other", next_due_date="2027-01-20")
    quiet = NOW - dt.timedelta(days=9)
    await session.execute(
        update(Project).where(Project.name == "Medipol MRgFUS").values(updated_at=quiet)
    )
    await session.commit()
    sunday = dt.datetime(2026, 11, 29, 17, 0, tzinfo=dt.UTC)  # 20:00 Istanbul

    review = await weekly_review(session, sunday, IST, {"startup": "Venture", "career": "Mentor"})

    assert review is not None
    text, invited = review
    assert "- 30 Kasım Pazartesi (yarın) · **Nexa Lab**: MVP demo (Venture)" in text
    assert "7 gündür hareket olmayanlar:" in text
    assert "**Medipol MRgFUS** (Mentor) · son hareket 14 Kasım Cumartesi" in text
    assert "Uzak" not in text  # due in two months, and it moved today
    assert invited == ["startup", "career"]


async def test_a_task_counts_as_movement(session: AsyncSession) -> None:
    await nexa(session)
    old = NOW - dt.timedelta(days=10)
    await session.execute(update(Project).values(updated_at=old, next_due_on=None))
    ctx = context(session, "agenda")
    await tool(ctx, "add_task", title="Pitch", date="2026-11-24", project="nexa")
    await session.commit()
    assert await weekly_review(session, NOW, IST, {}) is None  # the task moved it today


async def test_sunday_meeting_message_has_the_project_review(
    session: AsyncSession,
    settings: Any,  # noqa: F811
) -> None:
    await nexa(session)
    await session.commit()
    planner = ScriptedLLM(
        {
            "weekly_planner": [
                call("week_draft", summary="Sakin bir hafta.", tasks=[{"title": "Rapor"}])
            ]
        }
    )
    message_id = await run_job(
        "weekly_plan",
        now=at(29, 20),
        settings=settings,
        sessionmaker=async_sessionmaker(session.bind, expire_on_commit=False),
        team=example_team(),
        llm=planner,
    )
    message = await session.get(Message, message_id)
    assert message is not None
    review_at = message.content.index("**Projeler**")
    assert review_at < message.content.index("Uygun mu?")  # before the closing question
    assert "**Nexa Lab**: MVP demo" in message.content
    assert message.context == "[Haftalık plan taslağı -> öneri #1, henüz kaydedilmedi]"

    # no draft at all: the review alone still goes out
    await session.execute(update(Task).values(status=TaskStatus.DONE))
    empty = ScriptedLLM({"weekly_planner": [call("week_draft", summary="x", tasks=[])]})
    again = await run_job(
        "weekly_plan",
        now=at(29, 20),
        settings=settings,
        sessionmaker=async_sessionmaker(session.bind, expire_on_commit=False),
        team=example_team(),
        llm=empty,
        force=True,
    )
    alone = await session.get(Message, again)
    assert alone is not None
    assert alone.content.startswith("Haftalık toplantı 🗓\n\n**Projeler**")
    assert alone.context is None


async def test_undo_of_a_new_project_with_its_task(session: AsyncSession) -> None:
    ctx = context(session, "yaver")
    await tool(ctx, "add_project", name="Hackathon başvurusu", area="event")
    await tool(ctx, "add_task", title="Form", date="2026-11-24", project="hackathon")
    await undo_change_set(session, ctx.change_set_id, NOW)
    assert (await session.scalars(select(Project))).all() == []
    assert (await session.scalars(select(Task))).all() == []
    assert (await session.scalars(select(Event))).all() == []


SEED = """
projects:
  - name: Nexa Lab
    area: startup
    owner: startup
    links:
      - {label: GitHub, env: GITHUB_STARTUP_REPO}
  - name: Münazara
    area: school
    owner: academic
    next_due_in_days: 21
    next_due_title: Münazara
  - name: Yaver
    area: personal
    owner: yaver
    links:
      - {label: GitHub, github: acme/yaver}
"""


async def test_the_seed_is_idempotent(session: AsyncSession) -> None:
    from app.config import Settings
    from app.services.project_seed import load, seed

    data = load(SEED)
    today = dt.date(2026, 11, 28)
    ids = {"yaver", "startup", "academic"}
    unset = Settings(_env_file=None, github_startup_repo=None)
    first = await seed(session, data, today=today, settings=unset, team_ids=ids)
    assert first[0] == "! Nexa Lab: GITHUB_STARTUP_REPO ayarlı değil, 'GitHub' eklenmedi"
    assert "+ Nexa Lab (startup)" in first
    debate = (await find_projects(session, "münazara"))[0]
    assert debate.next_due_on == dt.date(2026, 12, 19)

    # the user changes the deliverable meanwhile; then the repo setting is fixed, run again
    debate.next_due_on = dt.date(2026, 12, 22)
    repo = Settings(_env_file=None, github_startup_repo="acme/nexa")
    second = await seed(session, data, today=today, settings=repo, team_ids=ids)
    assert second == [
        "= Nexa Lab: bağlantı eklendi",
        "= Münazara: zaten var, değişiklik yok",
        "= Yaver: zaten var, değişiklik yok",
    ]
    rows = (await session.scalars(select(Project).order_by(Project.id))).all()
    assert [p.name for p in rows] == ["Nexa Lab", "Münazara", "Yaver"]
    assert rows[0].links == [{"label": "GitHub", "url": "https://github.com/acme/nexa"}]
    assert rows[1].next_due_on == dt.date(2026, 12, 22)  # not overwritten
    assert rows[2].links == [{"label": "GitHub", "url": "https://github.com/acme/yaver"}]

    unknown = load("projects: [{name: X proje, owner: finance}]")
    assert (await seed(session, unknown, today=today, settings=repo, team_ids=ids)) == [
        "! X proje: bilinmeyen çalışan 'finance', atlandı"
    ]


def test_the_example_seed_file_is_valid() -> None:
    from pathlib import Path

    from app.services.project_seed import load

    example = Path(__file__).resolve().parents[3] / "examples" / "projects.example.yaml"
    if not example.exists():
        pytest.skip("examples/ is not in the container")
    assert len(load(example.read_text(encoding="utf-8")).projects) == 4
