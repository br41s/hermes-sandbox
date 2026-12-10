"""The fork's dashboard routes live on ``hermes_cli.fork_ext.web.router``.

They were moved out of upstream's ``web_server.py`` so upstream merges stop
conflicting. These tests pin what the move must not change: the routes are
still served by the dashboard app, ahead of the SPA catch-all.
"""

from starlette.testclient import TestClient

from hermes_cli import web_server

FORK_ROUTES = {
    ("/health", "GET"),
    ("/api/delegate", "POST"),
    ("/api/bl/rental/provision", "POST"),
}


def _route_index():
    index = {}
    for i, route in enumerate(web_server.app.routes):
        for method in getattr(route, "methods", None) or ():
            index.setdefault((route.path, method), i)
    return index


def test_fork_routes_mounted_before_any_catch_all():
    index = _route_index()
    missing = FORK_ROUTES - index.keys()
    assert not missing, f"fork routes not mounted on the app: {missing}"
    catch_all = [
        i for i, r in enumerate(web_server.app.routes)
        if "{full_path" in getattr(r, "path", "")
    ]
    last_fork = max(index[key] for key in FORK_ROUTES)
    assert all(last_fork < i for i in catch_all)


def test_health_is_ok():
    with TestClient(web_server.app) as client:
        resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
