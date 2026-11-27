"""Tools that reach outside services. A missing key is not an error the user must fix right
now: the tool says the integration is pending and the employee notes it in its notebook
(once a day), instead of raising a red dot."""

from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.agent.context import ToolContext
from app.agent.tools import ToolError, ToolResult, tool
from app.config import get_settings
from app.db.models import AdReport
from app.integrations import web_search as search
from app.integrations.meta_ads import ads_status
from app.office.notebook import note_event, write_note


async def _pending(ctx: ToolContext, integration: str, note: str) -> ToolResult:
    written = await write_note(
        ctx.session, ctx.agent_id, note, ctx.now, ctx.tz, recorder=ctx.recorder, once_a_day=True
    )
    if written is not None:
        ctx.notes.append(note_event(written))
    return {
        "status": "integration_pending",
        "integration": integration,
        "message": note,  # in the notebook: tell the user in one sentence, don't ask them
    }


class WebSearchArgs(BaseModel):
    query: str = Field(min_length=2, max_length=200)
    max_results: int = Field(5, ge=1, le=8)


CITE = (
    "answer only from these results and name the source of each fact: the site in "
    "parentheses, e.g. (webrazzi.com); end with 'Kaynaklar:' and the URLs you used"
)


@tool(
    "web_search",
    "Search the web; numbered results with title, site, url, date and snippet. Cite them.",
    WebSearchArgs,
)
async def web_search(args: WebSearchArgs, ctx: ToolContext) -> ToolResult:
    provider = search.metered(
        ctx.session, agent_id=ctx.agent_id, purpose="tool", now=ctx.now, tz=ctx.tz
    )
    if provider is None:
        return await _pending(ctx, "web_search", search.PENDING_NOTE)
    try:
        results = await provider.search(args.query, args.max_results)
    except search.SearchLimitError as exc:
        return {**(await _pending(ctx, "web_search", str(exc))), "status": "limit_reached"}
    except search.SearchError as exc:
        raise ToolError(str(exc)) from exc
    ctx.sources.extend(r.as_dict() for r in results)
    found: list[dict[str, Any]] = [{"n": i, **r.as_dict()} for i, r in enumerate(results, 1)]
    if not found:
        return {"query": args.query, "results": [], "note": "nothing found; say so"}
    return {"query": args.query, "results": found, "cite": CITE}


NO_REPORTS = (
    "Henüz reklam raporu yok: Ads Manager'dan CSV dışa aktarıp ya da tablonun ekran "
    "görüntüsünü sohbete atabilirsin."
)


class AdReportArgs(BaseModel):
    report_id: int | None = Field(None, description="a report number; default: the latest")


@tool(
    "get_ad_report",
    "Meta (Instagram/Facebook) ad reports the user sent as a CSV or screenshot: metrics per "
    "campaign, the change against the previous period and the analysis.",
    AdReportArgs,
)
async def get_ad_report(args: AdReportArgs, ctx: ToolContext) -> ToolResult:
    # app.ads.report builds its analysis tool schema with this package: import it lazily
    from app.ads.report import period_text, report_block

    if args.report_id is not None:
        report = await ctx.session.get(AdReport, args.report_id)
        if report is None:
            raise ToolError(f"no ad report #{args.report_id}")
    else:
        report = await ctx.session.scalar(
            select(AdReport)
            .order_by(AdReport.period_end.desc().nulls_last(), AdReport.id.desc())
            .limit(1)
        )
    if report is None:
        status = ads_status(get_settings())
        return {
            "status": "no_reports",
            "message": NO_REPORTS,
            "account": status.note,
            # live set: "hesap bağlı değil" without the setting; the names are the fix
            "note": "say how to send a report; about the account, name its settings as given",
        }
    others = (
        await ctx.session.scalars(
            select(AdReport).where(AdReport.id != report.id).order_by(AdReport.id.desc()).limit(5)
        )
    ).all()
    return {
        "report_id": report.id,
        "report": await report_block(ctx, report, created=None),
        "other_reports": [
            {"report_id": r.id, "period": period_text(r.period_start, r.period_end)} for r in others
        ],
    }


class ContentCalendarArgs(BaseModel):
    topics: list[str] = Field(
        default_factory=list,
        description="brands / topics to plan for; empty = the ones in your shift plan",
    )


@tool(
    "draft_content_calendar",
    "Next week's social media post drafts (a table in your notebook; nothing is posted).",
    ContentCalendarArgs,
    mutates=True,
)
async def draft_content_calendar(args: ContentCalendarArgs, ctx: ToolContext) -> ToolResult:
    from app.agent.team import load_team_config
    from app.content import calendar

    topics = [t.strip() for t in args.topics if t.strip()]
    if not topics:
        config = load_team_config()
        member = next((a for a in config.agents if a.id == ctx.agent_id), None)
        jobs = [j for j in (member.shift_jobs if member else []) if j.job == "content_calendar"]
        topics = jobs[0].topics if jobs else []
    if ctx.llm is None:
        raise ToolError("no model to draft with")
    result = await calendar.draft_calendar(
        ctx.session,
        ctx.llm,
        employee_id=ctx.agent_id,
        topics=topics,
        now=ctx.now,
        tz=ctx.tz,
        search=search.metered(
            ctx.session,
            agent_id=ctx.agent_id,
            purpose="content_calendar",
            now=ctx.now,
            tz=ctx.tz,
        ),
    )
    if result is None:
        raise ToolError("the calendar could not be drafted now (no model answered)")
    note = await write_note(
        ctx.session, ctx.agent_id, result.text, ctx.now, ctx.tz, recorder=ctx.recorder
    )
    if note is not None:
        ctx.notes.append(note_event(note))
    return {"draft": result.text, "posts": result.posts, "trends": result.trends, "posted": False}


class CheckMailArgs(BaseModel):
    followup: str | None = Field(None, description="the follow-up's title (a word is enough)")
    sender: str | None = Field(None, description="an email, domain or name, without a follow-up")


@tool(
    "check_mail",
    "Gmail, read only: has a reply come from who a follow-up waits for (or a sender)? "
    "Sender, subject, date and a short snippet; the mail itself is not read.",
    CheckMailArgs,
)
async def check_mail(args: CheckMailArgs, ctx: ToolContext) -> ToolResult:
    import datetime as dt

    from app.agent.tools.matching import matches
    from app.db.models import Followup
    from app.integrations.google import auth
    from app.integrations.google.api import api_for
    from app.integrations.google.mail import replies_from

    settings = get_settings()
    state = await auth.status(ctx.session, settings)
    if not state.connected:
        return await _pending(ctx, "google", state.note)
    if args.followup:
        rows = (await ctx.session.scalars(select(Followup))).all()
        found = [f for f in rows if matches(args.followup, f.title)]
        if len(found) != 1:
            raise ToolError("follow-up not found or ambiguous", candidates=[f.title for f in found])
        followup = found[0]
        if not followup.contact:
            raise ToolError(
                "this follow-up has no contact: ask who will answer (an email, a domain or "
                "the company's name) and save it with update_followup contact"
            )
        contact, since = followup.contact, followup.created_at
    elif args.sender and args.sender.strip():
        contact, since = args.sender.strip(), ctx.now - dt.timedelta(days=30)
    else:
        raise ToolError("give a follow-up or a sender")
    try:
        async with api_for(ctx.session, settings, ctx.now) as api:
            replies = await replies_from(api, contact, since)
    except auth.GoogleError as exc:
        raise ToolError(str(exc)) from exc
    return {
        "from": contact,
        "since": since.astimezone(ctx.tz).date().isoformat(),
        "replies": [r.as_dict(ctx.tz) for r in replies],
        "note": "only sender, subject, date and a snippet are known; say there is a reply "
        "(or none yet); for its content the user reads the mail",
    }
