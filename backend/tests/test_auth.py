"""Optional static API-key gate (app/auth.py): unset API_KEY → open (dev
default); set → every /v1 route 401s without the key, accepts X-API-Key or
Authorization: Bearer. /health stays open (orchestrator liveness probe).

The key is read per request, so monkeypatch.setenv drives the whole matrix.
"""
import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client():
    import os
    import tempfile
    os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/t.db"
    from app.main import app
    return TestClient(app)


def test_open_when_api_key_unset(client, monkeypatch):
    monkeypatch.delenv("API_KEY", raising=False)
    assert client.get("/v1/projects").status_code == 200
    assert client.post("/v1/projects", json={"name": "open-mode"}).status_code == 201


def test_401_without_key_when_api_key_set(client, monkeypatch):
    monkeypatch.setenv("API_KEY", "s3cr3t-key")
    assert client.get("/v1/projects").status_code == 401
    assert client.post("/v1/projects", json={"name": "x"}).status_code == 401
    assert client.get("/v1/jobs/nope").status_code == 401


def test_401_with_wrong_key(client, monkeypatch):
    monkeypatch.setenv("API_KEY", "s3cr3t-key")
    assert client.get("/v1/projects", headers={"X-API-Key": "wrong"}).status_code == 401


def test_200_with_x_api_key_header(client, monkeypatch):
    monkeypatch.setenv("API_KEY", "s3cr3t-key")
    assert client.get("/v1/projects", headers={"X-API-Key": "s3cr3t-key"}).status_code == 200
    assert client.post("/v1/projects", json={"name": "gated"},
                       headers={"X-API-Key": "s3cr3t-key"}).status_code == 201


def test_200_with_bearer_authorization(client, monkeypatch):
    monkeypatch.setenv("API_KEY", "s3cr3t-key")
    assert client.get("/v1/projects",
                      headers={"Authorization": "Bearer s3cr3t-key"}).status_code == 200


def test_health_stays_open_when_gated(client, monkeypatch):
    """/health is the orchestrator liveness probe — never 401s (compose smoke
    test and deploy/compose.server.yml healthchecks rely on it)."""
    monkeypatch.setenv("API_KEY", "s3cr3t-key")
    assert client.get("/health").status_code == 200


def test_upload_and_demo_routes_gated(client, monkeypatch):
    """The gate covers the whole /v1 surface, including multipart upload and
    the demo-project endpoint."""
    monkeypatch.setenv("API_KEY", "s3cr3t-key")
    r = client.post("/v1/projects/proj_x/seeds",
                    files={"file": ("s.txt", b"hello")})
    assert r.status_code == 401
    assert client.post("/v1/demo-project", json={}).status_code == 401