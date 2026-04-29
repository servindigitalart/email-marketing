import pytest


@pytest.mark.asyncio
async def test_template_engine_renders_html():
    """TemplateEngine.render() returns valid HTML with clinic branding."""
    from core.template_engine import TemplateEngine

    engine = TemplateEngine()
    content = {
        "subject": "Book your consultation today",
        "headline": "Clear skin starts here",
        "body_paragraphs": [
            "We help patients achieve their skin goals.",
            "Board-certified dermatologists in Austin.",
        ],
        "cta_text": "Book Free Consultation",
        "cta_subtext": "Takes 30 seconds",
        "ps_line": "Limited spots available this week.",
    }
    branding = {
        "clinic_name": "Austin Dermatology",
        "primary_color": "#8B5CF6",
        "secondary_color": "#f9fafb",
        "clinic_logo_url": None,
        "clinic_tagline": "Dermatology · Austin",
        "clinic_address": "Austin, TX",
    }
    html, plain = engine.render(
        content,
        branding,
        cta_url="https://example.com/book",
        unsubscribe_url="https://example.com/unsubscribe/123",
    )
    assert "<html" in html
    assert "Austin Dermatology" in html
    assert "#8B5CF6" in html
    assert "Clear skin starts here" in html
    assert "Book Free Consultation" in html
    assert "unsubscribe" in html.lower()
    assert len(plain) > 50
    assert "Clear skin starts here" in plain
    assert "https://example.com/book" in plain
    assert "https://example.com/unsubscribe/123" in plain


@pytest.mark.asyncio
async def test_content_agent_generates_campaign_email():
    """ContentAgent generates valid email copy with real Gemini."""
    import os

    if not os.getenv("GEMINI_API_KEY"):
        pytest.skip("GEMINI_API_KEY not set")

    from agents.content_agent import ContentAgent

    agent = ContentAgent()
    result = await agent.generate_campaign_email(
        {
            "clinic_name": "Austin Dermatology Center",
            "specialty": "dermatology",
            "city": "Austin",
            "campaign_goal": "promote free consultation for new patients",
            "target_audience": "new leads",
            "tone": "friendly",
            "special_offer": "Free first consultation",
            "services": ["Botox", "Acne Treatment", "Chemical Peels"],
        }
    )
    assert "subject" in result
    assert "headline" in result
    assert "body_paragraphs" in result
    assert "cta_text" in result
    assert len(result["subject"]) <= 50
    assert len(result["body_paragraphs"]) >= 2


@pytest.mark.asyncio
async def test_default_branding_by_specialty():
    """get_default_branding returns correct color per specialty."""
    from core.template_engine import TemplateEngine

    engine = TemplateEngine()

    derm = engine.get_default_branding(
        {"name": "Test Clinic", "specialty": "dermatology", "city": "Austin", "state": "TX"}
    )
    assert derm["primary_color"] == "#8B5CF6"

    ortho = engine.get_default_branding(
        {"name": "Test Clinic", "specialty": "orthopedics", "city": "Austin", "state": "TX"}
    )
    assert ortho["primary_color"] == "#2563EB"

    dental = engine.get_default_branding(
        {"name": "Test Clinic", "specialty": "dental", "city": "Austin", "state": "TX"}
    )
    assert dental["primary_color"] == "#0891B2"

    med_spa = engine.get_default_branding(
        {"name": "Test Clinic", "specialty": "med_spa", "city": "Austin", "state": "TX"}
    )
    assert med_spa["primary_color"] == "#EC4899"

    generic = engine.get_default_branding(
        {"name": "Test Clinic", "specialty": "unknown", "city": "Austin", "state": "TX"}
    )
    assert generic["primary_color"] == "#007AE6"


@pytest.mark.asyncio
async def test_template_engine_plain_text():
    """TemplateEngine generates proper plain text fallback."""
    from core.template_engine import TemplateEngine

    engine = TemplateEngine()
    content = {
        "subject": "Test",
        "headline": "Welcome",
        "body_paragraphs": ["First paragraph.", "Second paragraph."],
        "cta_text": "Click Here",
    }
    branding = {
        "clinic_name": "Test Clinic",
        "primary_color": "#007AE6",
        "secondary_color": "#f9fafb",
        "clinic_logo_url": None,
        "clinic_tagline": None,
        "clinic_address": None,
    }
    _, plain = engine.render(
        content, branding,
        cta_url="https://example.com",
        unsubscribe_url="https://example.com/unsub",
    )
    assert "Welcome" in plain
    assert "First paragraph." in plain
    assert "Second paragraph." in plain
    assert "Click Here: https://example.com" in plain
    assert "https://example.com/unsub" in plain


@pytest.mark.asyncio
async def test_unsubscribe_endpoint():
    """GET /unsubscribe/{id} returns HTML page (no JSON, no auth)."""
    from fastapi.testclient import TestClient
    from api.main import app

    client = TestClient(app)
    res = client.get("/unsubscribe/test-contact-id-123")
    assert res.status_code == 200
    assert "text/html" in res.headers["content-type"]
    assert "unsubscribed" in res.text.lower()


@pytest.mark.asyncio
async def test_content_agent_validate_content():
    """ContentAgent._validate_content enforces length constraints."""
    from agents.content_agent import ContentAgent

    # Subject too long
    result = ContentAgent._validate_content({
        "subject": "A" * 60,
        "preview_text": "B" * 100,
        "body_paragraphs": ["only one"],
    })
    assert len(result["subject"]) <= 50
    assert len(result["preview_text"]) <= 90
    assert len(result["body_paragraphs"]) >= 2  # padded


@pytest.mark.asyncio
async def test_content_agent_parse_json():
    """ContentAgent._parse_json handles markdown-fenced JSON."""
    from agents.content_agent import ContentAgent

    # Plain JSON
    assert ContentAgent._parse_json('{"key": "value"}') == {"key": "value"}

    # Markdown-fenced JSON
    assert ContentAgent._parse_json('```json\n{"key": "value"}\n```') == {"key": "value"}

    # Array
    assert ContentAgent._parse_json('["a", "b"]') == ["a", "b"]

    # Invalid
    assert ContentAgent._parse_json("not json") is None
