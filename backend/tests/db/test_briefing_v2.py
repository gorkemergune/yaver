"""Morning briefing v2: one message, at most 12 lines, the most important first (alerts,
exams today / tomorrow, classes, agenda, project deliverables, follow-ups, Venture's repo
note, quiet projects); the evening check-in's "Yarın için hazırlık" line."""

import datetime as dt
from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import EmployeeNote, Project
from app.jobs.content import MAX_BRIEFING_LINES, Voice, build_briefing, build_checkin
from tests.agent_fakes import example_team
from tests.db.test_ads import team_in_office
from tests.db.test_agent_tools import IST, context
from tests.db.test_jobs import week  # noqa: F401 (fixture)
from tests.db.test_projects import tool

MONDAY = dt.date(2026, 11, 23)
NOW = dt.datetime(2026, 11, 23, 9, 0, tzinfo=IST)


def voice() -> Voice:
    return Voice(example_team(), sections=True)


async def with_projects(session: AsyncSession) -> None:
    await team_in_office(session)  # notebooks need the employees
    ctx = context(session, "yaver")
    await tool(ctx, "add_project", name="Nexa Lab", area="startup", next_due_date="2026-11-24",
               next_due_title="MVP demo")  # fmt: skip
    await tool(ctx, "add_project", name="Münazara", area="school", next_due_date="2026-11-28",
               next_due_title="Final turu")  # fmt: skip
    await tool(ctx, "add_project", name="Medipol MRgFUS", area="research", owner="career")
    await tool(ctx, "add_project", name="Uzak", area="other", next_due_date="2027-01-10")
    quiet = NOW - dt.timedelta(days=10)
    await session.execute(
        update(Project).where(Project.name == "Medipol MRgFUS").values(updated_at=quiet)
    )
    await tool(context(session, "career"), "add_followup", title="Iceberg staj dönüşü")
    session.add(
        EmployeeNote(
            employee_id="startup",
            source="shift",
            content="Depo: week4 açıldı, 3 üye teslim etti; 1 açık issue (login hatası).",
            created_at=NOW - dt.timedelta(minutes=45),
        )
    )
    await session.commit()


async def test_briefing_order_and_its_lines(week: AsyncSession) -> None:  # noqa: F811
    await with_projects(week)

    text = await build_briefing(
        week, MONDAY, IST, voice(), "Görkem", now=NOW, alerts=["Son yedek 30 saat önce"]
    )

    lines = text.splitlines()
    assert lines[0] == "Günaydın, Görkem! Bugün 23 Kasım Pazartesi."
    assert lines[1] == "- 🔴 Son yedek 30 saat önce"  # the alert first
    assert lines[2] == "- **Scholar** · Dersler: 09:00-11:00 Linear Algebra (B204)"
    assert lines[3] == "- **Chrono** · Ajanda: 14:00 Iceberg toplantısı"
    assert lines[4] == "- **Teslim yarın**: Nexa Lab - MVP demo"
    order = [
        "Sınav: MATH221 Ara Sınav 4 gün sonra",
        "**Bu hafta teslim**: Münazara - Final turu (28 Kasım Cumartesi)",
        "**Açık takipler (1)**: Iceberg staj dönüşü",
        "Spor: 19:00-20:00 Spor",
        "**Görevler**: Rapor yaz",
        "Repo: Depo: week4 açıldı, 3 üye teslim etti",
    ]
    positions = [next(i for i, line in enumerate(lines) if part in line) for part in order]
    assert positions == sorted(positions)
    assert len(lines) <= MAX_BRIEFING_LINES
    assert "Uzak" not in text  # due in January


async def test_a_full_day_is_cut_to_twelve_lines(week: AsyncSession) -> None:  # noqa: F811
    await with_projects(week)
    standup: list[tuple[str, str]] = [(f"Kişi {i}", f"haber {i}") for i in range(5)]
    alerts = [f"Uyarı {i}" for i in range(4)]

    text = await build_briefing(
        week, MONDAY, IST, voice(), "", now=NOW, alerts=alerts, standup=standup,
        unanswered_checkin=True,
    )  # fmt: skip

    lines = text.splitlines()
    assert len(lines) == MAX_BRIEFING_LINES
    assert lines[1:5] == [f"- 🔴 Uyarı {i}" for i in range(4)]  # never cut before the rest
    assert lines[-2].startswith("- … ve ")
    assert "madde daha" in lines[-2]
    assert lines[-1].startswith("Dünkü akşam check-in'ine cevap vermedin")
    assert "haber 0" not in text  # the standup is the first to go


async def test_checkin_prepares_tomorrow(week: AsyncSession) -> None:  # noqa: F811
    ctx = context(week, "academic")
    calls: list[tuple[str, dict[str, Any]]] = [
        ("add_event", {"kind": "quiz", "title": "EE211 Quiz", "date": "2026-11-24",
                       "start_time": "13:00"}),
        ("add_recurring_block", {"kind": "class", "title": "Devreler", "weekdays": ["tuesday"],
                                 "start_time": "10:00", "end_time": "12:00", "location": "A101"}),
    ]  # fmt: skip
    from app.agent.tools import run_tool

    for name, args in calls:
        assert "error" not in await run_tool(name, args, ctx)
    await tool(context(week, "yaver"), "add_project", name="Nexa Lab", next_due_date="2026-11-24",
               next_due_title="MVP demo")  # fmt: skip
    await week.commit()

    text = await build_checkin(week, MONDAY, IST, voice())

    assert text is not None
    assert (
        "- **Yarın için hazırlık**: EE211 Quiz sınavı 13:00; ilk ders 10:00 Devreler (A101); "
        "Nexa Lab teslimi (MVP demo)"
    ) in text
