"""Health and readiness endpoints must not require a live commerce database."""

from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.main import app


def test_liveness_is_independent_of_external_services():
    client = TestClient(app)
    response = client.get('/health')
    assert response.status_code == 200
    assert response.json() == {'status': 'ok'}


def test_readiness_fails_closed_without_leaking_secrets():
    with patch('app.services.readiness.readiness', new_callable=AsyncMock) as check:
        check.return_value = {'database': False, 'redis': True}
        client = TestClient(app)
        response = client.get('/ready')
    assert response.status_code == 503
    assert response.json() == {'status': 'unavailable', 'dependencies': {'database': False, 'redis': True}}
    assert response.headers['cache-control'] == 'no-store'


def test_readiness_returns_200_only_when_all_dependencies_respond():
    with patch('app.services.readiness.readiness', new_callable=AsyncMock) as check:
        check.return_value = {'database': True, 'redis': True}
        client = TestClient(app)
        response = client.get('/ready')
    assert response.status_code == 200
    assert response.json()['status'] == 'ready'
