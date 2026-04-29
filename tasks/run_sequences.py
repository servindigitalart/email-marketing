from core.celery_app import celery_app
from core.database import get_supabase
from core.config import settings
from connectors.resend import ResendClient
import structlog
from datetime import datetime, timezone, timedelta

logger = structlog.get_logger()


@celery_app.task(name="process_sequence_steps")
def process_sequence_steps():
    """
    Runs every 30 minutes via Celery Beat.

    Finds enrollments where:
    - status = 'active'
    - next_send_at <= NOW()
    - parent sequence.status = 'active'

    Sends the current step email, then advances (or completes) the enrollment.
    Batch limit: 200 per run to avoid timeouts.
    """
    supabase = get_supabase()
    now = datetime.now(timezone.utc).isoformat()

    # Query due enrollments with sequence + contact via joins
    due = (
        supabase.from_("email_sequence_enrollments")
        .select(
            "id, sequence_id, contact_id, current_step, "
            "email_sequences!inner(id, name, clinic_id, status), "
            "email_contacts!inner(email, first_name, status)"
        )
        .eq("status", "active")
        .eq("email_sequences.status", "active")
        .neq("email_contacts.status", "unsubscribed")
        .neq("email_contacts.status", "bounced")
        .lte("next_send_at", now)
        .limit(200)
        .execute()
    )

    sent = skipped = failed = completed = 0

    for enrollment in due.data or []:
        try:
            outcome = _process_enrollment(supabase, enrollment)
            if outcome == "sent":
                sent += 1
            elif outcome == "completed":
                completed += 1
            elif outcome == "skipped":
                skipped += 1
        except Exception as e:
            failed += 1
            logger.error(
                "enrollment_processing_failed",
                enrollment_id=enrollment["id"],
                error=str(e),
            )

    logger.info(
        "sequence_steps_processed",
        sent=sent,
        skipped=skipped,
        failed=failed,
        completed=completed,
    )
    return {"sent": sent, "skipped": skipped, "failed": failed, "completed": completed}


def _process_enrollment(supabase, enrollment: dict) -> str:
    """Process one enrollment step. Returns 'sent', 'completed', or 'skipped'."""
    sequence = enrollment["email_sequences"]
    contact = enrollment["email_contacts"]
    clinic_id = sequence["clinic_id"]

    # Safety: double-check contact status
    if contact.get("status") in ("unsubscribed", "bounced", "complained"):
        return "skipped"

    # Fetch current step + template
    step_res = (
        supabase.from_("email_sequence_steps")
        .select("*, email_templates(subject, html_body, plain_text_body)")
        .eq("sequence_id", enrollment["sequence_id"])
        .eq("step_number", enrollment["current_step"])
        .execute()
    )

    if not step_res.data:
        # No step found — mark enrollment completed
        supabase.from_("email_sequence_enrollments").update({
            "status": "completed",
            "completed_at": datetime.now(timezone.utc).isoformat(),
        }).eq("id", enrollment["id"]).execute()
        return "completed"

    step = step_res.data[0]
    tmpl = step.get("email_templates") or {}

    # Personalize content
    first_name = contact.get("first_name") or "there"
    unsubscribe_url = (
        f"{settings.email_marketing_url}/unsubscribe/{enrollment['contact_id']}"
    )
    html = (tmpl.get("html_body") or step.get("html_body") or "")
    html = html.replace("{{first_name}}", first_name).replace("{{unsubscribe_url}}", unsubscribe_url)
    plain = (tmpl.get("plain_text_body") or step.get("plain_text_body") or "")
    plain = plain.replace("{{first_name}}", first_name).replace("{{unsubscribe_url}}", unsubscribe_url)
    subject = step.get("subject") or tmpl.get("subject", "")

    # Get clinic name for from_name
    clinic_res = (
        supabase.from_("clinics")
        .select("name")
        .eq("id", clinic_id)
        .execute()
    )
    from_name = clinic_res.data[0]["name"] if clinic_res.data else "Your Clinic"

    # Insert pending send record
    send_res = supabase.from_("email_sends").insert({
        "contact_id": enrollment["contact_id"],
        "sequence_enrollment_id": enrollment["id"],
        "to_email": contact["email"],
        "subject": subject,
        "status": "queued",
    }).execute()
    send_id = send_res.data[0]["id"] if send_res.data else None

    # Send via Resend (synchronous in Celery worker)
    resend = ResendClient()
    try:
        import asyncio
        result = asyncio.run(resend.send_email(
            to=contact["email"],
            subject=subject,
            html=html,
            plain_text=plain,
            from_name=from_name,
            from_email=f"hello@{settings.resend_from_domain}",
            tags=[
                {"name": "sequence_id", "value": enrollment["sequence_id"]},
                {"name": "clinic_id", "value": clinic_id},
                {"name": "step_number", "value": str(enrollment["current_step"])},
            ],
        ))
        if send_id:
            supabase.from_("email_sends").update({
                "resend_message_id": result.get("id"),
                "status": "sent",
                "sent_at": datetime.now(timezone.utc).isoformat(),
            }).eq("id", send_id).execute()

        logger.info(
            "sequence_step_sent",
            enrollment_id=enrollment["id"],
            contact_email=contact["email"],
            step_number=enrollment["current_step"],
            sequence_name=sequence.get("name"),
        )
    except Exception as e:
        if send_id:
            supabase.from_("email_sends").update({
                "status": "failed",
                "error_message": str(e)[:500],
            }).eq("id", send_id).execute()
        raise

    # Advance enrollment to next step (or complete)
    next_step_res = (
        supabase.from_("email_sequence_steps")
        .select("delay_days, delay_hours")
        .eq("sequence_id", enrollment["sequence_id"])
        .eq("step_number", enrollment["current_step"] + 1)
        .execute()
    )

    if next_step_res.data:
        ns = next_step_res.data[0]
        next_send_at = (
            datetime.now(timezone.utc)
            + timedelta(days=ns["delay_days"], hours=ns["delay_hours"])
        ).isoformat()
        supabase.from_("email_sequence_enrollments").update({
            "current_step": enrollment["current_step"] + 1,
            "next_send_at": next_send_at,
        }).eq("id", enrollment["id"]).execute()
        return "sent"
    else:
        supabase.from_("email_sequence_enrollments").update({
            "status": "completed",
            "completed_at": datetime.now(timezone.utc).isoformat(),
        }).eq("id", enrollment["id"]).execute()
        return "completed"
