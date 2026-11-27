"""The nightly health watch: a backup when due + its copy, the newest backup's age, free
disk, failed requests, the weekly restore test (into a scratch database, dropped); a
problem is a red line at the top of the briefing and a warning on the Raporlar tab."""

import datetime as dt
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.models import EmployeeTask, HealthCheck
from app.db.models.enums import EmployeeTaskStatus, TaskOrigin
from app.jobs import health
from app.jobs.runner import briefing_alerts
from tests.db.test_ads import team_in_office

NOW = dt.datetime(2026, 11, 29, 1, 30, tzinfo=dt.UTC)  # Sunday 04:30 in Istanbul


def settings_in(tmp_path: Path, database_url: str, **extra: object) -> Settings:
    values: dict[str, object] = {
        "database_url": database_url,
        "backup_dir": tmp_path / "backups",
        **extra,
    }
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


def old_backup(directory: Path, at: dt.datetime) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"yaver-{at:%Y%m%d-%H%M%S}.sql.gz"
    path.write_bytes(b"x" * 300)
    return path


def test_backup_age(tmp_path: Path) -> None:
    settings = settings_in(tmp_path, "postgresql+asyncpg://u@h/db")
    assert health.check_backup_age(settings, NOW) == health.Result(
        "backup_age", False, "Hiç yedek yok"
    )
    old_backup(settings.backup_dir, NOW - dt.timedelta(hours=30))
    stale = health.check_backup_age(settings, NOW)
    assert not stale.ok
    assert stale.detail.startswith("Son yedek 30 saat önce")
    old_backup(settings.backup_dir, NOW - dt.timedelta(hours=3))
    assert health.check_backup_age(settings, NOW).ok


def test_disk_and_copy(tmp_path: Path) -> None:
    settings = settings_in(
        tmp_path, "postgresql+asyncpg://u@h/db", backup_copy_dir=tmp_path / "onedrive"
    )
    assert health.check_disk(settings).ok
    full = settings_in(tmp_path, "postgresql+asyncpg://u@h/db", health_disk_min_gb=10**9)
    assert not health.check_disk(full).ok
    assert health.copy_backup(settings_in(tmp_path, "x://")) is None  # no copy dir: no check
    missing = health.copy_backup(settings)
    assert missing is not None
    assert not missing.ok
    newest = old_backup(settings.backup_dir, NOW)
    copied = health.copy_backup(settings)
    assert copied == health.Result("backup_copy", True, f"Kopya: {newest.name}")
    assert (tmp_path / "onedrive" / newest.name).read_bytes() == newest.read_bytes()


async def test_failure_rate(session: AsyncSession, tmp_path: Path, database_url: str) -> None:
    await team_in_office(session)
    settings = settings_in(tmp_path, database_url)
    for i in range(6):
        session.add(
            EmployeeTask(
                employee_id="agenda", source=TaskOrigin.USER, instruction=f"iş {i}",
                status=EmployeeTaskStatus.FAILED if i < 2 else EmployeeTaskStatus.DONE,
                started_at=NOW, created_at=NOW - dt.timedelta(hours=1),
            )
        )  # fmt: skip
    await session.flush()
    result = await health.check_failures(session, NOW, settings)
    assert result == health.Result("failures", False, "Son 24 saatte 2/6 istek başarısız (%33)")


async def test_a_nightly_run_backs_up_restores_and_reports(
    session: AsyncSession, tmp_path: Path, database_url: str
) -> None:
    settings = settings_in(tmp_path, database_url, backup_copy_dir=tmp_path / "copy")
    maker = async_sessionmaker(session.bind, expire_on_commit=False)

    results = await health.run_health(now=NOW, settings=settings, sessionmaker=maker)

    assert results is not None
    by_check = {r.check: r for r in results}
    assert set(by_check) == {"backup_age", "backup_copy", "disk", "failures", "restore"}
    assert all(r.ok for r in results), results  # Sunday: the restore test ran too
    assert "açıldı" in by_check["restore"].detail
    assert await health.run_health(now=NOW, settings=settings, sessionmaker=maker) is None
    async with session.bind.connect() as conn:  # type: ignore[union-attr]
        scratch = await conn.scalar(
            text("SELECT count(*) FROM pg_database WHERE datname = :n"), {"n": health.SCRATCH_DB}
        )
    assert scratch == 0  # dropped

    assert await briefing_alerts(session, NOW + dt.timedelta(hours=4), settings) == []


async def test_a_problem_is_red_in_the_briefing_until_it_is_old(session: AsyncSession) -> None:
    session.add(HealthCheck(run_at=NOW, check="backup_age", ok=False, detail="Hiç yedek yok"))
    session.add(HealthCheck(run_at=NOW, check="disk", ok=True, detail="Boş alan 900 GB"))
    await session.flush()
    later = NOW + dt.timedelta(hours=5)
    assert await health.problems(session, later) == ["Sağlık: Hiç yedek yok"]
    assert await health.problems(session, NOW + dt.timedelta(hours=40)) == []  # stale run
    rows = (await session.scalars(select(HealthCheck))).all()
    assert len(rows) == 2


@pytest.mark.parametrize("weekday", [0, 6])
async def test_restore_runs_once_a_week(
    session: AsyncSession,
    tmp_path: Path,
    database_url: str,
    weekday: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = settings_in(tmp_path, database_url, health_restore_weekday=weekday)
    old_backup(settings.backup_dir, NOW - dt.timedelta(hours=1))  # fresh: no new dump
    ran: list[bool] = []

    async def fake_restore(_: Settings) -> health.Result:
        ran.append(True)
        return health.Result("restore", True, "ok")

    monkeypatch.setattr(health, "check_restore", fake_restore)
    maker = async_sessionmaker(session.bind, expire_on_commit=False)
    await health.run_health(now=NOW, settings=settings, sessionmaker=maker)
    assert ran == ([True] if weekday == 6 else [])  # NOW is a Sunday
