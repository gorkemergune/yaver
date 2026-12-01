"""Google from the command line (scripts/google-login.ps1 runs these in the api container):

    python -m app.integrations.google.login check     settings present? (exit 1 if not)
    python -m app.integrations.google.login start     a new login: prints the consent URL
    python -m app.integrations.google.login status    connected? (exit 0 yes, 3 no)
    python -m app.integrations.google.login sync      one calendar sync now
    python -m app.integrations.google.login logout    revoke and forget the token
    python -m app.integrations.google.login key       a new GOOGLE_TOKEN_KEY value

`--account nexa`: NEXA's inbox (Gmail read only) instead of the user's own account.

Output is for the person running it; no token, code or mail is ever printed.
"""

import argparse
import asyncio
import datetime as dt
import json

from app.config import get_settings
from app.db.session import get_sessionmaker
from app.integrations.google import auth
from app.integrations.google.calendar import sync_calendar

NOT_CONNECTED = 3


async def _run(command: str, google: auth.GoogleAccount = auth.PERSONAL) -> int:
    settings = get_settings()
    now = dt.datetime.now(dt.UTC)
    if command == "key":
        print(auth.new_key())
        return 0
    missing = auth.missing_settings(settings, google)
    if command == "check":
        if missing:
            print("EKSIK: " + ", ".join(missing))
            return 1
        print(f"tamam (dönüş adresi {settings.google_redirect_uri})")
        return 0
    async with get_sessionmaker()() as session:
        if command == "start":
            url = await auth.start_login(session, settings, now, google)
            await session.commit()
            print(url)
            return 0
        if command == "status":
            state = await auth.status(session, settings, google)
            print(state.note)
            return 0 if state.connected else NOT_CONNECTED
        if command == "sync":
            if google != auth.PERSONAL:
                print("Bu hesabın takvimi eşitlenmez (yalnız Gmail okunur).")
                return 0
            report = await sync_calendar(session, settings, now)
            await session.commit()
            print(json.dumps(report.as_dict(), ensure_ascii=False))
            return 1 if report.error else 0
        if command == "logout":
            done = await auth.logout(session, settings, google)
            await session.commit()
            print(f"{google.label} bağlantısı kaldırıldı." if done else "Zaten bağlı değildi.")
            return 0
    raise SystemExit(f"unknown command {command!r}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Google login / status / sync")
    parser.add_argument("command", choices=["check", "start", "status", "sync", "logout", "key"])
    parser.add_argument("--account", choices=sorted(auth.ACCOUNTS), default=auth.PERSONAL.key)
    args = parser.parse_args()
    try:
        raise SystemExit(asyncio.run(_run(args.command, auth.ACCOUNTS[args.account])))
    except auth.GoogleError as exc:
        print(f"HATA: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
