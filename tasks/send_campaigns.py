from core.celery_app import celery_app
from core.database import get_supabase
from core.config import settings
from connectors.resend import ResendClient
import structlog
import asyncio
from datetime import datetime, timezone

logger = structlog.get_logger()


@celery_app.task(name="send_scheduled_campaigns")
def send_scheduled_campaigns():
    """
    Runs every 15 minutes via Celery Beat.
    Finds campaigns where status='scheduled' AND scheduled_at <= NOW().
    Atomically claims each campaign (status → 'sending') before processing
    to prevent double-sends across workers.
    """
    supabase = get_supabase()
    now = datetime.now(timezone.utc).isoformat()

    due = (
        supabase.from_("email_campaigns")
        .select("*")
        .eq("status", "scheduled")
        .lte("scheduled_at", now)
        .execute()
    )

    checked = sent_campaigns = 0

    for campaign in due.data or []:
        checked += 1
        # Atomic claim — only proceeds if status is still 'scheduled'
        claim = (
            supabase.from_("email_campaigns")
            .update({"status": "sending"})
            .eq("id", campaign["id"])
            .eq("status", "scheduled")
            .execute()
        )
        if not claim.data:
            logger.info("campaign_already_claimed", campaign_id=campaign["id"])
            continue

        try:
            _execute_campaign_send(supabase, campaign)
            sent_campaigns += 1
        except Exception as e:
            logger.error("campaign_send_failed",
                         campaign_id=campaign["id"], error=str(e))
            # Revert to scheduled so it can be retried
            supabase.from_("email_campaigns").update(
                {"status": "scheduled"}
            ).eq("id", campaign["id"]).execute()

    logger.info("scheduled_campaigns_checked", checked=checked, triggered=sent_campaigns)
    return {"checked": checked, "sent": sent_campaigns}


def _execute_campaign_send(supabase, campaign: dict):
    """Full campaign send: fetch contacts, send all, update campaign record."""
    # Verify template is still approved (status='active')
    template_res = (
        supabase.from_("email_templates")
        .select("*")
        .eq("id", campaign.get("template_id"))
        .execute()
    )
    if not template_res.data:
        raise ValueError(f"Template {campaign.get('template_id')} not found")

    template = template_res.data[0]
    if template.get("status") != "active":
        raise ValueError(
            f"Template {template['id']} is not active (status={template.get('status')})"
        )

    # Resolve all contact IDs from list_ids (array column)
    contact_ids = _get_list_contact_ids(supabase, campaign.get("list_ids") or [])
    if not contact_ids:
        logger.warning("campaign_no_contacts", campaign_id=campaign["id"])
        supabase.from_("email_campaigns").update({
            "status": "sent",
            "sent_at": datetime.now(timezone.utc).isoformat(),
            "total_recipients": 0,
        }).eq("id", campaign["id"]).execute()
        return

    # Fetch subscribed contacts in batches to avoid URL length limits
    BATCH = 100
    all_contacts = []
    for i in range(0, len(contact_ids), BATCH):
        batch = contact_ids[i:i + BATCH]
        res = (
            supabase.from_("email_contacts")
            .select("id, email, first_name")
            .eq("clinic_id", campaign["clinic_id"])
            .in_("id", batch)
            .eq("status", "subscribed")
            .execute()
        )
        all_contacts.extend(res.data or [])

    resend = ResendClient()
    from_name = campaign.get("from_name") or "Your Clinic"
    from_email = campaign.get("from_email") or f"hello@{settings.resend_from_domain}"
    subject = campaign.get("subject") or template.get("subject", "")
    html_template = template.get("html_body", "")
    plain_template = template.get("plain_text_body", "")
    unsubscribe_base = settings.email_marketing_url

    sent = failed = 0

    for contact in all_contacts:
        first_name = contact.get("first_name") or "there"
        unsubscribe_url = f"{unsubscribe_base}/unsubscribe/{contact['id']}"
        html = (html_template
                .replace("{{first_name}}", first_name)
                .replace("{{contact_id}}", contact["id"])
                .replace("{{unsubscribe_url}}", unsubscribe_url))
        plain = (plain_template
                 .replace("{{first_name}}", first_name)
                 .replace("{{contact_id}}", contact["id"]))

        send_res = supabase.from_("email_sends").insert({
            "campaign_id": campaign["id"],
            "contact_id": contact["id"],
            "to_email": contact["email"],
            "subject": subject,
            "status": "queued",
        }).execute()
        send_id = send_res.data[0]["id"] if send_res.data else None

        try:
            result = asyncio.run(resend.send_email(
                to=contact["email"],
                subject=subject,
                html=html,
                plain_text=plain,
                from_name=from_name,
                from_email=from_email,
                tags=[{"name": "campaign_id", "value": campaign["id"]}],
            ))
            if send_id:
                supabase.from_("email_sends").update({
                    "resend_message_id": result.get("id"),
                    "status": "sent",
                    "sent_at": datetime.now(timezone.utc).isoformat(),
                }).eq("id", send_id).execute()
            sent += 1
        except Exception as e:
            if send_id:
                supabase.from_("email_sends").update({
                    "status": "failed",
                    "error_message": str(e)[:500],
                }).eq("id", send_id).execute()
            failed += 1
            logger.error("send_failed", contact=contact["email"], error=str(e))

    supabase.from_("email_campaigns").update({
        "status": "sent",
        "sent_at": datetime.now(timezone.utc).isoformat(),
        "total_recipients": len(all_contacts),
        "total_delivered": sent,
    }).eq("id", campaign["id"]).execute()

    logger.info("campaign_sent",
                campaign_id=campaign["id"], sent=sent, failed=failed)


def _get_list_contact_ids(supabase, list_ids: list[str]) -> list[str]:
    """Resolve all contact IDs from multiple list memberships."""
    if not list_ids:
        return []
    res = (
        supabase.from_("email_list_memberships")
        .select("contact_id")
        .in_("list_id", list_ids)
        .execute()
    )
    return list({r["contact_id"] for r in res.data or []})
