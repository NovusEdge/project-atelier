from fastapi.testclient import TestClient

from app.main import app


def test_health(database):
    with TestClient(app) as client:
        assert client.get("/api/health").json() == {"status": "ok"}
