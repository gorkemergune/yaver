"""The live health watch: every night (HEALTH_CHECK_TIME) a backup when the newest is due,
a copy of it to BACKUP_COPY_DIR (e.g. a OneDrive folder), then the checks:

- backup_age   the newest backup is younger than BACKUP_ALERT_HOURS (26)
- restore      once a week (HEALTH_RESTORE_WEEKDAY): the newest backup restored into a
               scratch database, its schema revision read, the scratch database dropped
- disk         free space where the backups live (HEALTH_DISK_MIN_GB)
- failures     the share of failed requests of the last 24 hours (employee tasks)
- backup_copy  the copy is there (only with BACKUP_COPY_DIR)

Each run is saved (`health_checks`); a problem of the latest run is a red line at the
top of the morning briefing and a warning on the Raporlar tab. No model is used.

    python -m app.jobs.health          one run now (prints the results)
"""

import asyncio
import datetime as dt
import gzip
import logging
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import func, make_url, pool, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import Settings, get_settings
from app.db.models import EmployeeTask, HealthCheck, JobRun
from app.db.models.enums import EmployeeTaskStatus
from app.db.session import CONNECT_ARGS, get_sessionmaker
from app.services import backup

logger = logging.getLogger(__name__)
JOB_ID = "health"
SCRATCH_DB = "yaver_restore_check"
FRESH_HOURS = 36  # the briefing shows problems of a run this recent
MIN_TASKS = 5  # fewer requests than this in a day: no failure rate


@dataclass(frozen=True, slots=True)
class Result:
    check: str
    ok: bool
    detail: str


def _gb(n: int) -> str:
    return f"{n / 1024**3:.1f} GB"


def check_backup_age(settings: Settings, now: dt.datetime) -> Result:
    newest = next(iter(backup.backups(settings.backup_dir)), None)
    taken = backup.backup_time(newest) if newest else None
    if newest is None or taken is None:
        return Result("backup_age", False, "Hiç yedek yok")
    hours = (now - taken).total_seconds() / 3600
    if hours >= settings.backup_alert_hours:
        return Result("backup_age", False, f"Son yedek {hours:.0f} saat önce ({newest.name})")
    return Result("backup_age", True, f"Son yedek {hours:.0f} saat önce ({newest.name})")


def check_disk(settings: Settings) -> Result:
    target = settings.backup_dir if settings.backup_dir.exists() else Path("/")
    usage = shutil.disk_usage(target)
    free_gb = usage.free / 1024**3
    detail = f"Boş alan {_gb(usage.free)} / {_gb(usage.total)}"
    return Result("disk", free_gb >= settings.health_disk_min_gb, detail)


async def check_failures(session: AsyncSession, now: dt.datetime, settings: Settings) -> Result:
    since = now - dt.timedelta(hours=24)
    rows = dict(
        (
            await session.execute(
                select(EmployeeTask.status, func.count())
                .where(EmployeeTask.created_at >= since)
                .group_by(EmployeeTask.status)
            )
        ).all()
    )
    total = sum(rows.values())
    failed = rows.get(EmployeeTaskStatus.FAILED, 0)
    if total < MIN_TASKS:
        return Result("failures", True, f"Son 24 saatte {total} istek ({failed} başarısız)")
    rate = failed / total
    detail = f"Son 24 saatte {failed}/{total} istek başarısız (%{rate * 100:.0f})"
    return Result("failures", rate < settings.health_failure_rate, detail)


def copy_backup(settings: Settings) -> Result | None:
    """The newest backup into BACKUP_COPY_DIR (OneDrive...), the copies pruned like the
    originals. None without the setting."""
    target_dir = settings.backup_copy_dir
    if target_dir is None:
        return None
    newest = next(iter(backup.backups(settings.backup_dir)), None)
    if newest is None:
        return Result("backup_copy", False, "Kopyalanacak yedek yok")
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / newest.name
        if not target.exists() or target.stat().st_size != newest.stat().st_size:
            partial = target.with_name(target.name + ".part")
            shutil.copyfile(newest, partial)
            partial.replace(target)
        backup.prune(target_dir, settings.backup_keep)
    except OSError as exc:
        return Result("backup_copy", False, f"Kopya yazılamadı: {exc.__class__.__name__}")
    return Result("backup_copy", True, f"Kopya: {newest.name}")


async def check_restore(settings: Settings) -> Result:
    """The newest backup into a scratch database; its alembic revision must be readable."""
    newest = next(iter(backup.backups(settings.backup_dir)), None)
    if newest is None:
        return Result("restore", False, "Denenecek yedek yok")
    url = make_url(settings.database_url)
    admin = create_async_engine(
        url.set(database="postgres"),
        isolation_level="AUTOCOMMIT",
        poolclass=pool.NullPool,
        connect_args=CONNECT_ARGS,
    )
    try:
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}"'))
            await conn.execute(text(f'CREATE DATABASE "{SCRATCH_DB}"'))
        scratch = url.set(database=SCRATCH_DB)
        engine = create_async_engine(scratch, poolclass=pool.NullPool, connect_args=CONNECT_ARGS)
        try:
            async with engine.begin() as conn:
                await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        finally:
            await engine.dispose()
        await _psql_restore(newest, settings, SCRATCH_DB)
        engine = create_async_engine(scratch, poolclass=pool.NullPool, connect_args=CONNECT_ARGS)
        try:
            async with engine.connect() as conn:
                revision = await conn.scalar(text("SELECT version_num FROM alembic_version"))
                tables = await conn.scalar(
                    text("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
                )
        finally:
            await engine.dispose()
    except Exception as exc:  # whatever fails, the answer is "the backup did not restore"
        logger.warning("Restore check failed: %s", exc.__class__.__name__)
        return Result("restore", False, f"{newest.name} açılamadı ({exc.__class__.__name__})")
    finally:
        try:
            async with admin.connect() as conn:
                await conn.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}"'))
        except Exception:
            logger.warning("Scratch database %s not dropped", SCRATCH_DB)
        await admin.dispose()
    if not revision:
        return Result("restore", False, f"{newest.name}: şema sürümü yok")
    return Result("restore", True, f"{newest.name} açıldı ({tables} tablo, şema {revision})")


async def _psql_restore(path: Path, settings: Settings, database: str) -> None:
    url = make_url(settings.database_url)
    env = {**os.environ, "PGPASSWORD": url.password or ""}
    process = await asyncio.create_subprocess_exec(
        "psql",
        "-h",
        url.host or "localhost",
        "-p",
        str(url.port or 5432),
        "-U",
        url.username or "postgres",
        "-d",
        database,
        "-v",
        "ON_ERROR_STOP=1",
        "-q",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    assert process.stdin is not None
    assert process.stderr is not None
    stderr_read = asyncio.create_task(process.stderr.read())
    with gzip.open(path, "rb") as dump:
        while chunk := await asyncio.to_thread(dump.read, 1 << 16):
            process.stdin.write(chunk)
            await process.stdin.drain()
    process.stdin.close()
    errors = await stderr_read
    if await process.wait() != 0:
        raise backup.BackupError(errors.decode(errors="replace").strip()[:300] or "psql failed")


async def run_checks(
    session: AsyncSession, settings: Settings, now: dt.datetime, *, restore: bool
) -> list[Result]:
    """A backup when due, its copy, then every check; saved as one run."""
    max_age = dt.timedelta(hours=settings.backup_max_age_hours)
    if backup.needs_backup(settings.backup_dir, now, max_age):
        try:
            await backup.run_backup(settings, now)
        except (OSError, backup.BackupError) as exc:
            logger.warning("Nightly backup failed: %s", exc)
    results = [check_backup_age(settings, now)]
    copied = copy_backup(settings)
    if copied is not None:
        results.append(copied)
    results.append(check_disk(settings))
    results.append(await check_failures(session, now, settings))
    if restore:
        results.append(await check_restore(settings))
    for result in results:
        session.add(HealthCheck(run_at=now, check=result.check, ok=result.ok, detail=result.detail))
    await session.flush()
    bad = [r.check for r in results if not r.ok]
    logger.info("Health watch: %s", f"problems: {', '.join(bad)}" if bad else "all fine")
    return results


async def run_health(
    *,
    now: dt.datetime | None = None,
    settings: Settings | None = None,
    sessionmaker: async_sessionmaker[AsyncSession] | None = None,
    force: bool = False,
) -> list[Result] | None:
    """The nightly job (once a local day); None when it already ran today."""
    settings = settings or get_settings()
    now = now or dt.datetime.now(dt.UTC)
    today = now.astimezone(settings.tz).date()
    sessionmaker = sessionmaker or get_sessionmaker()
    async with sessionmaker() as session:
        done = await session.scalar(
            select(JobRun.id).where(JobRun.job_id == JOB_ID, JobRun.run_on == today)
        )
        if done is not None and not force:
            return None
        restore = today.weekday() == settings.health_restore_weekday or force
        results = await run_checks(session, settings, now, restore=restore)
        if done is None:
            session.add(JobRun(job_id=JOB_ID, run_on=today, status="sent"))
        await session.commit()
    return results


async def latest(session: AsyncSession, now: dt.datetime) -> list[HealthCheck]:
    """The checks of the latest run, if it is recent (FRESH_HOURS)."""
    last = await session.scalar(select(func.max(HealthCheck.run_at)))
    if last is None or now - last > dt.timedelta(hours=FRESH_HOURS):
        return []
    rows = await session.scalars(
        select(HealthCheck).where(HealthCheck.run_at == last).order_by(HealthCheck.id)
    )
    return list(rows.all())


async def problems(session: AsyncSession, now: dt.datetime) -> list[str]:
    """Red lines for the briefing: 'Sağlık: Son yedek 30 saat önce'."""
    return [f"Sağlık: {c.detail}" for c in await latest(session, now) if not c.ok]


def as_dict(check: HealthCheck) -> dict[str, Any]:
    return {
        "check": check.check,
        "ok": check.ok,
        "detail": check.detail,
        "run_at": check.run_at.isoformat(),
    }


async def _main() -> None:
    results = await run_health(force=True)
    for result in results or []:
        print(f"{'✓' if result.ok else '✗'} {result.check}: {result.detail}")


if __name__ == "__main__":
    asyncio.run(_main())
