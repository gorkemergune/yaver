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
