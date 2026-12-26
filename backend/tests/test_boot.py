"""Boot-behavior tests: SEED_DEMO gating (demo seeding is opt-in, default OFF),
startup ordering (init_db before the poller), and the /health DB probe.

The app binds its SQLAlchemy engine to DATABASE_URL at import time and the whole
pytest process shares that one app module, so each test here rebinds
engine + SessionLocal to a fresh sqlite file (restored afterwards) and drives
the REAL startup sequence through TestClient — init_db -> opt-in seed_demo ->
poller — which is exactly the boot path being tested.
"""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event


@pytest.fixture
def fresh_boot(monkeypatch, tmp_path):
    """Point the app at a brand-new sqlite DB for one test, then restore.

    init_db() re-reads DATABASE_URL from env (db.py), so the fresh file gets the
    schema; SessionLocal is a single shared sessionmaker, and configure(bind=...)
    rebinds every `from .db import SessionLocal` reference (main, jobs, get_db)
    in place."""
    import app.db as appdb
    from app.main import app

    url = f"sqlite:///{tmp_path}/boot.db"  # tmp_path is absolute -> 4-slash URL
    new_engine = create_engine(url, connect_args={"check_same_thread": False})

    @event.listens_for(new_engine, "connect")
    def _fk_on(dbapi_conn, _):  # same pragma db.py registers on the app engine
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

    old_engine = appdb.engine
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setattr(appdb, "engine", new_engine)
    appdb.SessionLocal.configure(bind=new_engine)
    yield app
    # runs before monkeypatch undo (dependency order), so both restores agree
    appdb.SessionLocal.configure(bind=old_engine)
    new_engine.dispose()


# ---- SEED_DEMO gating ----

def test_fresh_boot_without_seed_demo_is_empty_and_functional(fresh_boot, monkeypatch):
    monkeypatch.delenv("SEED_DEMO", raising=False)  # default OFF
    with TestClient(fresh_boot) as c:
        # no fabricated demo project on a real deployment's first boot…
        assert c.get("/v1/projects").json() == []
        # …and the app is fully functional: projects are created via the API
        r = c.post("/v1/projects", json={"name": "real-deployment"})
        assert r.status_code == 201, r.text
        pid = r.json()["id"]
        assert [p["id"] for p in c.get("/v1/projects").json()] == [pid]
        assert c.get(f"/v1/projects/{pid}").json()["id"] == pid


@pytest.mark.parametrize("value", ["1", "true", "YES"])
def test_fresh_boot_with_seed_demo_seeds_exactly_one_demo_project(fresh_boot, monkeypatch, value):
    monkeypatch.setenv("SEED_DEMO", value)
    with TestClient(fresh_boot) as c:
        projects = c.get("/v1/projects").json()
        assert len(projects) == 1 and "Demo" in projects[0]["name"]


@pytest.mark.parametrize("value", ["0", "false", "no", ""])
def test_seed_demo_falsy_values_stay_off(fresh_boot, monkeypatch, value):
    monkeypatch.setenv("SEED_DEMO", value)
    with TestClient(fresh_boot) as c:
        assert c.get("/v1/projects").json() == []


def test_seed_demo_idempotent_on_existing_db(fresh_boot, monkeypatch):
    """Second boot on the same DB must short-circuit, not duplicate the demo."""
    monkeypatch.setenv("SEED_DEMO", "1")
    with TestClient(fresh_boot):
        pass
    with TestClient(fresh_boot) as c:  # re-run startup against the same DB
        assert len(c.get("/v1/projects").json()) == 1


# ---- /health ----

def test_health_ok_when_db_answered(fresh_boot, monkeypatch):
    monkeypatch.delenv("SEED_DEMO", raising=False)
    with TestClient(fresh_boot) as c:
        r = c.get("/health")
        assert r.status_code == 200
        assert r.json() == {"ok": True, "db": "up"}


def test_health_503_when_db_unreachable(fresh_boot, monkeypatch):
    import app.main as main_mod
    monkeypatch.delenv("SEED_DEMO", raising=False)

    class BrokenSession:
        def execute(self, *a, **k):
            raise RuntimeError("db unreachable")

        def close(self):
            pass

    # main imported SessionLocal by reference: patching only that name keeps the
    # poller (jobs.SessionLocal) and everything else on the real sessionmaker
    monkeypatch.setattr(main_mod, "SessionLocal", lambda: BrokenSession())
    with TestClient(fresh_boot) as c:
        r = c.get("/health")
    assert r.status_code == 503
    body = r.json()
    assert body["ok"] is False and body["db"] == "down"
    # the failure detail is logged server-side, NOT returned: exception strings
    # can carry the DB URL (credentials) and /health is unauthenticated
    assert "detail" not in body
