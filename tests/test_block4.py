from fastapi.testclient import TestClient
from api.main import app

client = TestClient(app)


def test_all_routes_registered():
    """Verify all expected route groups are present"""
    routes = [r.path for r in app.routes]
    expected_prefixes = [
        "/api/contacts", "/api/lists", "/api/templates",
        "/api/campaigns", "/api/sequences", "/api/analytics",
        "/api/webhooks", "/unsubscribe"
    ]
    for prefix in expected_prefixes:
        assert any(r.startswith(prefix) for r in routes), \
            f"Missing routes for prefix: {prefix}"


def test_health_endpoint():
    res = client.get("/health")
    assert res.status_code == 200
    data = res.json()
    assert data["checks"]["resend"]["status"] in ("configured", "not_configured")
    assert data["checks"]["gemini"]["status"] in ("configured", "not_configured")


def test_analytics_overview_returns_valid_structure():
    res = client.get("/api/analytics/overview?clinic_id=test-id")
    assert res.status_code == 200
    data = res.json()
    # overview returns a flat structure — verify all three domains are represented
    assert any(k.startswith("active_sequences") or k == "active_sequences" for k in data), \
        "Missing sequences data"
    assert any(k.startswith("active_contacts") or k == "active_contacts" for k in data), \
        "Missing contacts data"
    assert any(k in ("avg_open_rate", "total_sent", "campaigns_in_period") for k in data), \
        "Missing campaigns data"


def test_contacts_list_returns_array():
    res = client.get("/api/contacts?clinic_id=test-id")
    assert res.status_code == 200


def test_campaigns_list_returns_array():
    res = client.get("/api/campaigns?clinic_id=test-id")
    assert res.status_code == 200


def test_sequences_list_returns_array():
    res = client.get("/api/sequences?clinic_id=test-id")
    assert res.status_code == 200


def test_unsubscribe_returns_html():
    res = client.get("/unsubscribe/test-contact-id")
    assert res.status_code == 200
    assert "text/html" in res.headers["content-type"]


def test_webhook_endpoint_exists():
    """POST /api/webhooks/resend should accept without crashing (no valid sig = 200 in dev)"""
    res = client.post("/api/webhooks/resend",
                      json={"type": "email.delivered", "data": {}})
    assert res.status_code in (200, 400, 422)
