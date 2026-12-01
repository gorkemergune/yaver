"""Campus: the team's website (nexacampus.tech), read only - is it up, what changed in its
repository, the application period, the team page, how many applications came in. All of
it is code (app.campus.site); applicants' names never reach a tool result (counts only)."""

from pydantic import BaseModel

from app.agent.context import ToolContext
from app.agent.tools import ToolResult, tool
from app.campus import site
from app.config import get_settings


class CampusStatusArgs(BaseModel):
    pass


@tool(
    "campus_status",
    "The team's website now: is it up, commits of the last 24 hours, open pull requests, the "
    "last CI / deploy, the application period (deadline, results day), the team page (cards "
    "not filled in, people not shown) and how many fellowship / internship applications came "
    "in (counts only; names are sent to the user as notifications, never to you).",
    CampusStatusArgs,
)
async def campus_status(args: CampusStatusArgs, ctx: ToolContext) -> ToolResult:
    result = await site.status(ctx.session, get_settings(), ctx.now)
    data = result.as_dict()
    data["note"] = (
        "tell what matters (site down, failed CI, days left, counts); you do not know the "
        "applicants' names: say they arrive as notifications"
    )
    return data
