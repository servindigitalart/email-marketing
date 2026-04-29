import hmac
import hashlib
import base64
from fastapi import APIRouter, Request, HTTPException, Response
from core.database import get_supabase
from core.config import settings
import structlog

router = APIRouter(prefix="/webhooks", tags=["webhooks"])
logger = structlog.get_logger()


def _verify_svix_signature(body: bytes, headers: dict) -> bool:
    """
    Verify Resend webhook signature using svix HMAC-SHA256.
    Returns True if valid or if verification is disabled (dev mode).
    """
    secret = settings.resend_webhook_secret
    if not secret:
        # Dev mode: skip verification
        return True

    svix_id = headers.get("svix-id")
    svix_timestamp = headers.get("svix-timestamp")
    svix_signature = headers.get("svix-signature")

    if not all([svix_id, svix_timestamp, svix_signature]):
        return False

    # Secret comes as "whsec_..." — strip the prefix
    if secret.startswith("whsec_"):
        secret_bytes = base64.b64decode(secret[6:])
    else:
        secret_bytes = secret.encode()

    signed_content = f"{svix_id}.{svix_timestamp}.{body.decode()}".encode()
    expected = base64.b64encode(
        hmac.new(secret_bytes, signed_content, hashlib.sha256).digest()
    ).decode()

    # svix-signature can contain multiple signatures: "v1,sig1 v1,sig2"
    for sig in svix_signature.split(" "):
        if sig.startswith("v1,"):
            if hmac.compare_digest(sig[3:], expected):
                return True

    return False


@router.post("/resend")
async def resend_webhook(request: Request):
    """
    Process Resend webhook events:
    email.delivered, email.opened, email.clicked,
    email.bounced, email.complained
    """
    body = await request.body()

    # Verify signature
    if not _verify_svix_signature(body, dict(request.headers)):
        logger.warning("webhook_signature_invalid")
        raise HTTPException(status_code=401, detail="Invalid signature")

    payload = await request.json()
    event_type = payload.get("type", "unknown")
    event_data = payload.get("data", {})
    resend_email_id = event_data.get("email_id")

    logger.info("resend_webhook_received", event_type=event_type, email_id=resend_email_id)

    if not resend_email_id:
        return Response(status_code=200)

    sb = get_supabase()

    # Find the email_sends row by resend_message_id
    send_result = (
        sb.from_("email_sends")
        .select("id,campaign_id,contact_id,status")
        .eq("resend_message_id", resend_email_id)
        .execute()
    )

    send_row = send_result.data[0] if send_result.data else None
    occurred_at = event_data.get("created_at") or payload.get("created_at")

    # Process event types
    if event_type == "email.delivered" and send_row:
        sb.from_("email_sends").update({
            "status": "delivered",
            "delivered_at": occurred_at,
        }).eq("id", send_row["id"]).execute()

    elif event_type == "email.opened" and send_row:
        # Only update if not already clicked (clicked > opened)
        if send_row.get("status") != "clicked":
            sb.from_("email_sends").update({
                "status": "opened",
                "opened_at": occurred_at,
            }).eq("id", send_row["id"]).execute()

    elif event_type == "email.clicked" and send_row:
        sb.from_("email_sends").update({
            "status": "clicked",
            "clicked_at": occurred_at,
        }).eq("id", send_row["id"]).execute()

    elif event_type == "email.bounced" and send_row:
        sb.from_("email_sends").update({
            "status": "bounced",
            "bounced_at": occurred_at,
        }).eq("id", send_row["id"]).execute()
        # Mark contact as bounced
        if send_row.get("contact_id"):
            sb.from_("email_contacts").update({
                "status": "bounced",
            }).eq("id", send_row["contact_id"]).execute()

    elif event_type == "email.complained" and send_row:
        # Mark contact as complained
        if send_row.get("contact_id"):
            sb.from_("email_contacts").update({
                "status": "complained",
            }).eq("id", send_row["contact_id"]).execute()

    # Insert event log
    try:
        event_row = {
            "event_type": event_type,
            "resend_message_id": resend_email_id,
            "payload": payload,
        }
        if send_row:
            event_row["send_id"] = send_row["id"]
            event_row["campaign_id"] = send_row.get("campaign_id")
            event_row["contact_id"] = send_row.get("contact_id")

        sb.from_("email_events").insert(event_row).execute()
    except Exception as e:
        # Don't fail the webhook if event logging fails
        logger.warning("event_log_insert_failed", error=str(e))

    # Always return 200 (Resend retries on non-200)
    return Response(status_code=200)
