"""Shared for every test: outside services' keys from the environment (the dev container
gets .env) never reach a test - tests choose their providers themselves and never call a
real API. Live tests (-m live) keep them."""

import pytest

OUTSIDE_KEYS = (
    "TAVILY_API_KEY",
    "BRAVE_API_KEY",
    "WEB_SEARCH_PROVIDER",
    "GOOGLE_CLIENT_ID",
    "GOOGLE_CLIENT_SECRET",
    "GOOGLE_TOKEN_KEY",
    "NEXA_GOOGLE_CLIENT_ID",
    "NEXA_GOOGLE_CLIENT_SECRET",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "GITHUB_CAMPUS_REPO",
    "CAMPUS_SITE_URL",
)


@pytest.fixture(autouse=True)
def _no_outside_keys(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.node.get_closest_marker("live") is not None:
        return
    for name in OUTSIDE_KEYS:
        monkeypatch.delenv(name, raising=False)
    # settings / the search provider made before this test may hold a real key
    from app.config import get_settings
    from app.integrations import web_search

    get_settings.cache_clear()
    web_search.get_web_search.cache_clear()
    # and nothing reaches the real Telegram, whatever a test's settings say
    import httpx2

    from app.integrations import telegram

    def refuse(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(599, json={"ok": False, "description": "no network in tests"})

    monkeypatch.setattr(telegram, "TRANSPORT", httpx2.MockTransport(refuse))
    from app.campus import site  # the website check: a test sets its own fake site

    monkeypatch.setattr(site, "SITE_TRANSPORT", httpx2.MockTransport(refuse))
