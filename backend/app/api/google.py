"""Google login callback (public: Google sends the browser here; the one-time state is the
key) and, behind the login, the connection status and a sync now."""

import datetime as dt
import html
import logging
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.db.models import OAuthToken
from app.db.session import get_session
from app.integrations.google import auth
from app.integrations.google.api import api_for
from app.integrations.google.calendar import sync_calendar

logger = logging.getLogger(__name__)

callback_router = APIRouter(tags=["google"])  # public, state-checked
router = APIRouter(prefix="/google", tags=["google"])  # behind the login

PAGE = """<!doctype html><html lang="tr"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Yaver · Google</title>
<body style="font-family:system-ui,sans-serif;max-width:32rem;margin:4rem auto;padding:0 1rem;
color:#1e293b"><h1 style="font-size:1.4rem">{title}</h1><p>{text}</p></body></html>"""


def _page(title: str, text: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(PAGE.format(title=html.escape(title), text=html.escape(text)), status)


@callback_router.get("/google/callback", response_class=HTMLResponse)
async def google_callback(
    state: str = Query("", max_length=200),
    code: str = Query("", max_length=2000),
    error: str = Query("", max_length=200),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    if error:  # "access_denied": the user said no on the consent screen
        return _page(
            "Google bağlanmadı", f"Google: {error}. Betiği yeniden çalıştırabilirsin.", 400
        )
    if not state or not code:
        return _page("Google bağlanmadı", "Eksik yanıt (state / code).", 400)
    now = dt.datetime.now(dt.UTC)
    try:
        token, google = await auth.finish_login(session, settings, state, code, now)
        async with api_for(session, settings, now, google) as api:
            account = await api.profile_email()
        other = next(a for a in auth.ACCOUNTS.values() if a != google)
        other_row = await session.get(OAuthToken, other.provider)
        if account and other_row is not None and other_row.account == account:
            # the wrong account picked on Google's page: NEXA's inbox is not the user's own
            await session.delete(await session.get(OAuthToken, google.provider))
            raise auth.GoogleError(
                f"{account} zaten {other.label} olarak bağlı. Google'da diğer hesabı seçip "
                f"{google.login_command} betiğini yeniden çalıştır."
            )
        if account:
            await auth.save_token(session, settings, token, account=account, google=google)
        await session.commit()
    except auth.GoogleError as exc:
        await session.commit()  # the used state stays deleted
        logger.warning("Google login failed: %s", exc)
        return _page("Google bağlanmadı", str(exc), 400)
    logger.info("Google connected (%s)", google.key)
    after = (
        "Yaver takvimi birkaç dakika içinde eşitler."
        if google == auth.PERSONAL
        else "Yeni başvurular birkaç dakika içinde bildirim olarak gelir."
    )
    return _page(
        f"{google.label} bağlandı ✓",
        f"{account or 'Hesap'} bağlandı. Bu sekmeyi kapatabilirsin; {after}",
    )


@router.get("/status")
async def google_status(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    state = await auth.status(session, settings)
    nexa = await auth.status(session, settings, auth.NEXA)
    return {
        "configured": state.configured,
        "connected": state.connected,
        "account": state.account,
        "note": state.note,
        "missing": state.missing,
        "nexa": {"connected": nexa.connected, "account": nexa.account, "note": nexa.note},
    }


@router.post("/sync")
async def google_sync_now(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    report = await sync_calendar(session, settings, dt.datetime.now(dt.UTC))
    await session.commit()
    return report.as_dict()
