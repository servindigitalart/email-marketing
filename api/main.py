from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
import structlog
import time
from datetime import datetime, timezone

from core.database import check_connection, get_supabase
from api.routes import (
    contacts, lists, templates,
    campaigns, sequences, analytics, webhooks
)

logger = structlog.get_logger()
START_TIME = time.time()

@asynccontextmanager
async def lifespan(app: FastAPI):
    db_ok = await check_connection()
    logger.info("startup", service="email-marketing", db_connected=db_ok)
    yield
    logger.info("shutdown", service="email-marketing")

app = FastAPI(
    title="email-marketing",
    version="0.1.0",
    description="MEDPLATFORM email marketing engine",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://localhost:3001",
                   "http://localhost:3002", "http://localhost:4321", "*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(contacts.router, prefix="/api")
app.include_router(lists.router, prefix="/api")
app.include_router(templates.router, prefix="/api")
app.include_router(campaigns.router, prefix="/api")
app.include_router(sequences.router, prefix="/api")
app.include_router(analytics.router, prefix="/api")
app.include_router(webhooks.router, prefix="/api")

@app.get("/")
async def health():
    return {
        "status": "ok",
        "service": "email-marketing",
        "version": "0.1.0",
        "uptime_seconds": round(time.time() - START_TIME, 1),
    }

@app.get("/health")
async def health_detail():
    db_ok = await check_connection()
    from core.config import settings
    return {
        "status": "ok" if db_ok else "degraded",
        "checks": {
            "database": {"status": "ok" if db_ok else "error"},
            "resend": {"status": "configured" if settings.resend_api_key else "not_configured"},
            "gemini": {"status": "configured" if settings.gemini_api_key else "not_configured"},
        }
    }

# ── Unsubscribe endpoint (no auth, returns HTML) ─────────────────

@app.get("/unsubscribe/{contact_id}", response_class=HTMLResponse)
async def unsubscribe_page(contact_id: str):
    """
    Public unsubscribe endpoint — clicked from email links.
    No auth required. Returns a simple HTML page.
    """
    try:
        sb = get_supabase()
        now = datetime.now(timezone.utc).isoformat()

        # Mark contact as unsubscribed
        sb.from_("email_contacts").update({
            "status": "unsubscribed",
            "unsubscribed_at": now,
        }).eq("id", contact_id).execute()

        # Cancel active sequence enrollments
        sb.from_("sequence_enrollments").update({
            "status": "cancelled",
        }).eq("contact_id", contact_id).eq("status", "active").execute()

    except Exception:
        pass  # Still show the page even if DB call fails

    return HTMLResponse(content="""
    <html>
    <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
                 max-width: 500px; margin: 80px auto; text-align: center; color: #374151;">
      <h2 style="color: #111827;">You've been unsubscribed</h2>
      <p>You won't receive any more emails from this clinic.</p>
      <p style="color: #9ca3af; font-size: 14px; margin-top: 32px;">
        If this was a mistake, please contact the clinic directly.
      </p>
    </body>
    </html>
    """, status_code=200)
