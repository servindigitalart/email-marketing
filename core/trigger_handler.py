"""
Auto-enrollment trigger system.
Called whenever a new contact is created or a tag is added.
Finds active sequences with matching triggers and enrolls the contact.
"""
from core.database import get_supabase
from datetime import datetime, timezone, timedelta
import structlog

logger = structlog.get_logger()


async def handle_new_contact(contact_id: str, clinic_id: str, source: str):
    """
    Called after every new contact is created.
    Maps source → trigger_types and enrolls in matching active sequences.

    Trigger mapping:
      source='chatbot'   → new_chatbot_lead + new_lead
      source='directory' → new_directory_lead + new_lead
      source='manual'    → no auto-enroll
      source='import'    → no auto-enroll
    """
    if source in ("manual", "import", "bulk_import"):
        return

    trigger_types = ["new_lead"]
    if source == "chatbot":
        trigger_types.append("new_chatbot_lead")
    elif source == "directory":
        trigger_types.append("new_directory_lead")

    supabase = get_supabase()

    sequences = (
        supabase.from_("email_sequences")
        .select("id, trigger_type")
        .eq("clinic_id", clinic_id)
        .eq("status", "active")
        .in_("trigger_type", trigger_types)
        .execute()
    )

    for sequence in sequences.data or []:
        try:
            await _enroll_contact(supabase, contact_id, sequence["id"])
        except Exception as e:
            logger.error(
                "auto_enroll_failed",
                contact_id=contact_id,
                sequence_id=sequence["id"],
                error=str(e),
            )


async def handle_tag_added(contact_id: str, clinic_id: str, tag: str):
    """
    Called when a tag is added to a contact.
    Finds sequences with trigger_type='tag_added' and matching trigger_filters.tag.
    """
    supabase = get_supabase()

    sequences = (
        supabase.from_("email_sequences")
        .select("id, trigger_filters")
        .eq("clinic_id", clinic_id)
        .eq("status", "active")
        .eq("trigger_type", "tag_added")
        .execute()
    )

    for seq in sequences.data or []:
        config = seq.get("trigger_filters") or {}
        if config.get("tag") == tag:
            try:
                await _enroll_contact(supabase, contact_id, seq["id"])
            except Exception as e:
                logger.error(
                    "tag_enroll_failed",
                    contact_id=contact_id,
                    sequence_id=seq["id"],
                    tag=tag,
                    error=str(e),
                )


async def _enroll_contact(supabase, contact_id: str, sequence_id: str):
    """
    Enroll a contact in a sequence (idempotent — skip if already enrolled).
    Sets next_send_at based on step 1 delay (usually 0 = now).
    """
    # Idempotency check
    existing = (
        supabase.from_("email_sequence_enrollments")
        .select("id")
        .eq("sequence_id", sequence_id)
        .eq("contact_id", contact_id)
        .execute()
    )
    if existing.data:
        return  # Already enrolled

    # Get step 1 to compute next_send_at
    step1 = (
        supabase.from_("email_sequence_steps")
        .select("delay_days, delay_hours")
        .eq("sequence_id", sequence_id)
        .eq("step_number", 1)
        .execute()
    )
    delay_days = step1.data[0].get("delay_days", 0) if step1.data else 0
    delay_hours = step1.data[0].get("delay_hours", 0) if step1.data else 0

    next_send_at = (
        datetime.now(timezone.utc) + timedelta(days=delay_days, hours=delay_hours)
    ).isoformat()

    supabase.from_("email_sequence_enrollments").insert({
        "sequence_id": sequence_id,
        "contact_id": contact_id,
        "current_step": 1,
        "status": "active",
        "next_send_at": next_send_at,
    }).execute()

    logger.info(
        "contact_auto_enrolled",
        contact_id=contact_id,
        sequence_id=sequence_id,
        next_send_at=next_send_at,
    )
