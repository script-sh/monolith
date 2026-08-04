from fastapi.testclient import TestClient

from src.app.bootstrap import create_app


def test_health_endpoint_returns_ok() -> None:
    """Built per test rather than importing the module-level app, which would bind to
    whatever database the environment happens to point at."""
    with TestClient(create_app()) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
