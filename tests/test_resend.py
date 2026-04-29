import pytest
from unittest.mock import AsyncMock, patch
from connectors.resend import ResendClient, ResendError

async def test_send_email_mock_when_no_key():
    """With no API key, send_email returns mock response without calling Resend"""
    client = ResendClient()
    client.api_key = ""  # override
    result = await client.send_email(
        to="test@example.com",
        subject="Test subject",
        html="<p>Hello</p>"
    )
    assert result["status"] == "mock"
    assert "id" in result

async def test_send_email_real_api():
    """With API key configured, sends real email via Resend"""
    import os
    if not os.getenv("RESEND_API_KEY"):
        pytest.skip("RESEND_API_KEY not set")
    client = ResendClient()
    result = await client.send_email(
        to="delivered@resend.dev",
        subject="MEDPLATFORM test",
        html="<h1>Test email from email-marketing service</h1>"
    )
    assert "id" in result
    assert result["id"] != ""

async def test_resend_error_on_bad_key():
    """Invalid API key raises ResendError"""
    client = ResendClient()
    client.api_key = "invalid-key"
    client.headers = {"Authorization": "Bearer invalid-key",
                      "Content-Type": "application/json"}
    with pytest.raises(ResendError) as exc_info:
        await client.send_email(
            to="test@example.com",
            subject="Test",
            html="<p>Test</p>"
        )
    assert exc_info.value.status_code in (401, 403)

async def test_health_endpoint_structure():
    """GET /health returns expected structure"""
    from fastapi.testclient import TestClient
    from api.main import app
    client = TestClient(app)
    res = client.get("/health")
    assert res.status_code == 200
    data = res.json()
    assert "status" in data
    assert "checks" in data
    assert "database" in data["checks"]
    assert "resend" in data["checks"]
    assert "gemini" in data["checks"]
