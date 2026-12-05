import json

from app.main import app

WATCH = ("watch", "follow-up", "follow_up", "parent_id", "origin_hit")
PAYMENTS = (
    "credit", "checkout", "market", "listing", "creem", "ledger", "shortfall", "price", "webhook",
)


def _paths() -> list[str]:
    # include_router leaves an _IncludedRouter with no path; the routes sit on original_router.
    # This also reaches routes marked include_in_schema=False, which OpenAPI omits.
    out = []
    for route in app.routes:
        inner = getattr(route, "original_router", route)
        out += [r.path for r in getattr(inner, "routes", [route])]
    return out


def _surface() -> str:
    """Every route path and the whole OpenAPI document, as one lower-case string."""
    return json.dumps(_paths() + [app.openapi()]).lower()


def test_the_api_has_no_paper_watch():
    assert [word for word in WATCH if word in _surface()] == []


def test_the_api_has_no_payments_credits_or_market():
    assert [word for word in PAYMENTS if word in _surface()] == []
