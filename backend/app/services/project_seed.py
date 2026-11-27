"""Adds a list of projects (YAML) to the database, idempotently: a project that exists by
name (open or closed) is not added again; only its empty fields are filled in, nothing the
user changed since is overwritten. One change set, so the whole seed can be undone.

    python -m app.services.project_seed FILE      (or - for stdin)
    python -m app.services.project_seed FILE --dry-run

The file (see examples/projects.example.yaml; personal lists live in data/, gitignored):

    projects:
      - name: Örnek Girişim
        area: startup            # startup | work | research | event | school | personal | other
        owner: startup           # employee id (agents.yaml)
        links:
          - {label: GitHub, env: GITHUB_STARTUP_REPO}   # https://github.com/<the .env value>
          - {label: Depo, github: acme/app}
          - {label: Site, url: https://example.com}
        next_due_in_days: 21     # or next_due_on: 2026-12-20
        next_due_title: Final
        notes: ...
"""

import argparse
import asyncio
import datetime as dt
import sys
import uuid
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.core.change_log import ChangeRecorder
from app.db.models import Project
from app.db.models.enums import ProjectArea
from app.services.projects import same_name

ENV_LINKS = {"GITHUB_STARTUP_REPO": "github_startup_repo"}


class SeedLink(BaseModel):
    label: str
    url: str | None = None
    github: str | None = None  # owner/name
    env: str | None = None  # a setting holding owner/name (GITHUB_STARTUP_REPO)

    @model_validator(mode="after")
    def _one_source(self) -> "SeedLink":
        if sum(x is not None for x in (self.url, self.github, self.env)) != 1:
            raise ValueError("a link takes exactly one of url / github / env")
        if self.env is not None and self.env not in ENV_LINKS:
            raise ValueError(f"env links know {sorted(ENV_LINKS)}")
        return self


class SeedProject(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    area: ProjectArea = ProjectArea.OTHER
    owner: str
    links: list[SeedLink] = Field(default_factory=list)
    next_due_on: dt.date | None = None
    next_due_in_days: int | None = Field(None, ge=0)
    next_due_title: str | None = None
    notes: str | None = None


class SeedFile(BaseModel):
    projects: list[SeedProject]


def resolve_link(link: SeedLink, settings: Settings) -> dict[str, str] | None:
    """{"label", "url"}, or None when the setting it names is not set."""
    if link.url:
        return {"label": link.label, "url": link.url}
    repo = link.github
    if link.env:
        repo = getattr(settings, ENV_LINKS[link.env])
        if not repo:
            return None
    return {"label": link.label, "url": f"https://github.com/{repo}"}


async def seed(
    session: AsyncSession,
    data: SeedFile,
    *,
    today: dt.date,
    settings: Settings,
    team_ids: set[str] | None = None,
) -> list[str]:
    """Report lines ("+ Nexa Lab", "= Yaver (bağlantı eklendi)"); the caller commits."""
    recorder = ChangeRecorder(session, uuid.uuid4())
    recorder.agent_id = "seed"
    existing = list((await session.scalars(select(Project).order_by(Project.id))).all())
    report: list[str] = []
    for item in data.projects:
        if team_ids is not None and item.owner not in team_ids:
            report.append(f"! {item.name}: bilinmeyen çalışan {item.owner!r}, atlandı")
            continue
        links: list[dict[str, Any]] = []
        for link in item.links:
            resolved = resolve_link(link, settings)
            if resolved is None:
                report.append(f"! {item.name}: {link.env} ayarlı değil, '{link.label}' eklenmedi")
            else:
                links.append(resolved)
        due = item.next_due_on
        if due is None and item.next_due_in_days is not None:
            due = today + dt.timedelta(days=item.next_due_in_days)
        found = next((p for p in existing if same_name(p.name, item.name)), None)
        if found is None:
            project = Project(
                name=item.name,
                area=item.area,
                owner_id=item.owner,
                links=links,
                next_due_on=due,
                next_due_title=item.next_due_title if due else None,
                notes=item.notes,
            )
            session.add(project)
            await recorder.created(project)
            existing.append(project)
            report.append(f"+ {item.name} ({item.owner})")
            continue
        before = recorder.before_update(found)
        filled = []
        known = {link.get("url") for link in found.links or []}
        new_links = [link for link in links if link["url"] not in known]
        if new_links:
            found.links = [*(found.links or []), *new_links]
            filled.append("bağlantı")
        if found.next_due_on is None and due is not None:
            found.next_due_on, found.next_due_title = due, item.next_due_title
            filled.append("teslim")
        if not found.notes and item.notes:
            found.notes = item.notes
            filled.append("not")
        if filled:
            await recorder.updated(found, before)
            report.append(f"= {found.name}: {', '.join(filled)} eklendi")
        else:
            report.append(f"= {found.name}: zaten var, değişiklik yok")
    return report


def load(text: str) -> SeedFile:
    return SeedFile.model_validate(yaml.safe_load(text) or {})


async def _main(text: str, dry_run: bool) -> int:
    from app.agent.team import get_team
    from app.db.session import get_sessionmaker

    data = load(text)
    settings = get_settings()
    team = get_team()
    now = dt.datetime.now(dt.UTC)
    async with get_sessionmaker()() as session:
        report = await seed(
            session,
            data,
            today=now.astimezone(settings.tz).date(),
            settings=settings,
            team_ids={m.id for m in (team.coordinator, *team.agents)},
        )
        if dry_run:
            await session.rollback()
        else:
            await session.commit()
    for line in report:
        print(line)
    print("(deneme: hiçbir şey yazılmadı)" if dry_run else f"{len(report)} proje işlendi")
    return 1 if any(line.startswith("!") and "atlandı" in line for line in report) else 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("file", help="YAML file, or - for stdin")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
    raise SystemExit(asyncio.run(_main(text, args.dry_run)))


if __name__ == "__main__":
    main()
