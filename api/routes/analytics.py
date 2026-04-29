from fastapi import APIRouter, HTTPException, Query
from datetime import datetime, timezone, timedelta
from core.database import get_supabase
import structlog

router = APIRouter(prefix="/analytics", tags=["analytics"])
logger = structlog.get_logger()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _safe_rate(numerator: int, denominator: int) -> float:
    """Return a 4-decimal rate, 0.0 if denominator is zero."""
    if not denominator:
        return 0.0
    return round(numerator / denominator, 4)


# ---------------------------------------------------------------------------
# Campaign analytics
# ---------------------------------------------------------------------------

@router.get("/campaign/{campaign_id}")
async def campaign_analytics(campaign_id: str):
    """
    Return per-campaign analytics. Uses the pre-aggregated columns on
    email_campaigns plus a live breakdown from email_sends.
    """
    sb = get_supabase()

    camp_result = (
        sb.from_("email_campaigns")
        .select(
            "id,name,subject,status,sent_at,scheduled_at,"
            "total_recipients,total_delivered,total_opened,total_clicked,"
            "total_bounced,total_unsubscribed,open_rate,click_rate"
        )
        .eq("id", campaign_id)
        .execute()
    )
    if not camp_result.data:
        raise HTTPException(status_code=404, detail="Campaign not found")

    campaign = camp_result.data[0]

    # Fetch individual send-level stats
    sends_result = (
        sb.from_("email_sends")
        .select("id,status,resend_message_id,sent_at,delivered_at,opened_at,clicked_at,bounced_at")
        .eq("campaign_id", campaign_id)
        .execute()
    )
    sends = sends_result.data or []

    # Build status breakdown
    status_counts: dict[str, int] = {}
    for s in sends:
        status_counts[s["status"]] = status_counts.get(s["status"], 0) + 1

    # Build daily send timeline (group by date of sent_at)
    daily: dict[str, int] = {}
    for s in sends:
        if s.get("sent_at"):
            day = s["sent_at"][:10]  # YYYY-MM-DD
            daily[day] = daily.get(day, 0) + 1

    return {
        "campaign_id": campaign["id"],
        "name": campaign["name"],
        "subject": campaign["subject"],
        "status": campaign["status"],
        "sent_at": campaign.get("sent_at"),
        "scheduled_at": campaign.get("scheduled_at"),
        # aggregated counters (kept up-to-date by sync_analytics task)
        "total_recipients": campaign["total_recipients"],
        "total_delivered": campaign["total_delivered"],
        "total_opened": campaign["total_opened"],
        "total_clicked": campaign["total_clicked"],
        "total_bounced": campaign["total_bounced"],
        "total_unsubscribed": campaign["total_unsubscribed"],
        "open_rate": float(campaign["open_rate"]),
        "click_rate": float(campaign["click_rate"]),
        # live breakdown
        "send_status_breakdown": status_counts,
        "total_sends": len(sends),
        "daily_sends": [{"date": k, "count": v} for k, v in sorted(daily.items())],
    }


# ---------------------------------------------------------------------------
# Overview analytics (clinic-level)
# ---------------------------------------------------------------------------

@router.get("/overview")
async def analytics_overview(
    clinic_id: str = Query(None, description="Filter to a specific clinic"),
    days: int = Query(30, ge=1, le=365, description="Look-back window in days"),
):
    """
    High-level aggregate across all campaigns and sequences for the given
    clinic (or the whole platform if clinic_id is omitted).
    """
    sb = get_supabase()
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    # --- Campaigns in window ---
    camp_query = (
        sb.from_("email_campaigns")
        .select(
            "id,total_recipients,total_delivered,total_opened,"
            "total_clicked,total_bounced,total_unsubscribed,open_rate,click_rate"
        )
        .gte("created_at", since)
    )
    if clinic_id:
        camp_query = camp_query.eq("clinic_id", clinic_id)

    camp_result = camp_query.execute()
    campaigns = camp_result.data or []

    total_sent = sum(c["total_recipients"] for c in campaigns)
    total_delivered = sum(c["total_delivered"] for c in campaigns)
    total_opened = sum(c["total_opened"] for c in campaigns)
    total_clicked = sum(c["total_clicked"] for c in campaigns)
    total_bounced = sum(c["total_bounced"] for c in campaigns)

    n_camps = len(campaigns)
    avg_open_rate = (
        round(sum(float(c["open_rate"]) for c in campaigns) / n_camps, 4)
        if n_camps else 0.0
    )
    avg_click_rate = (
        round(sum(float(c["click_rate"]) for c in campaigns) / n_camps, 4)
        if n_camps else 0.0
    )

    # --- Active sequences ---
    seq_query = sb.from_("email_sequences").select("id", count="exact").eq("status", "active")
    if clinic_id:
        seq_query = seq_query.eq("clinic_id", clinic_id)
    seq_result = seq_query.execute()
    active_sequences = seq_result.count or 0

    # --- Active contacts ---
    contact_query = sb.from_("email_contacts").select("id", count="exact").eq("status", "active")
    if clinic_id:
        contact_query = contact_query.eq("clinic_id", clinic_id)
    contact_result = contact_query.execute()
    active_contacts = contact_result.count or 0

    # --- Active enrollments ---
    enroll_query = (
        sb.from_("email_sequence_enrollments")
        .select("id", count="exact")
        .eq("status", "active")
    )
    if clinic_id:
        # Join via sequence to filter by clinic
        # Supabase doesn't support multi-hop joins in count, so we fetch sequence IDs first
        clinic_seqs = (
            sb.from_("email_sequences")
            .select("id")
            .eq("clinic_id", clinic_id)
            .execute()
        )
        seq_ids = [s["id"] for s in (clinic_seqs.data or [])]
        if seq_ids:
            enroll_query = enroll_query.in_("sequence_id", seq_ids)
        else:
            seq_ids = None  # no sequences → 0 enrollments

    if clinic_id and not seq_ids:
        active_enrollments = 0
    else:
        enroll_result = enroll_query.execute()
        active_enrollments = enroll_result.count or 0

    return {
        "clinic_id": clinic_id,
        "period_days": days,
        "campaigns_in_period": n_camps,
        # campaign totals
        "total_sent": total_sent,
        "total_delivered": total_delivered,
        "total_opened": total_opened,
        "total_clicked": total_clicked,
        "total_bounced": total_bounced,
        "delivery_rate": _safe_rate(total_delivered, total_sent),
        "avg_open_rate": avg_open_rate,
        "avg_click_rate": avg_click_rate,
        # sequences
        "active_sequences": active_sequences,
        "active_enrollments": active_enrollments,
        # contacts
        "active_contacts": active_contacts,
    }


# ---------------------------------------------------------------------------
# Sequence analytics
# ---------------------------------------------------------------------------

@router.get("/sequence/{sequence_id}")
async def sequence_analytics(sequence_id: str):
    """
    Return per-sequence analytics with per-step breakdown.
    """
    sb = get_supabase()

    seq_result = (
        sb.from_("email_sequences")
        .select(
            "id,name,trigger_type,status,ai_generated,"
            "total_enrolled,total_completed,total_unsubscribed,"
            "created_at"
        )
        .eq("id", sequence_id)
        .execute()
    )
    if not seq_result.data:
        raise HTTPException(status_code=404, detail="Sequence not found")

    sequence = seq_result.data[0]

    # Enrollment status breakdown
    enroll_result = (
        sb.from_("email_sequence_enrollments")
        .select("status")
        .eq("sequence_id", sequence_id)
        .execute()
    )
    enrollments = enroll_result.data or []

    enroll_by_status: dict[str, int] = {}
    for e in enrollments:
        enroll_by_status[e["status"]] = enroll_by_status.get(e["status"], 0) + 1

    # Per-step send stats
    steps_result = (
        sb.from_("email_sequence_steps")
        .select("id,step_number,name,subject,delay_days")
        .eq("sequence_id", sequence_id)
        .order("step_number")
        .execute()
    )
    steps = steps_result.data or []

    step_stats = []
    for step in steps:
        step_id = step["id"]

        # email_sends rows for this step are tagged via metadata->>'sequence_step_id'
        sends_result = (
            sb.from_("email_sends")
            .select("id,status")
            .eq("metadata->>sequence_step_id", step_id)
            .execute()
        )
        sends_data = sends_result.data or []
        total_step_sends = len(sends_data)

        opened = sum(1 for s in sends_data if s["status"] in ("opened", "clicked"))
        clicked = sum(1 for s in sends_data if s["status"] == "clicked")

        step_stats.append({
            "step_number": step["step_number"],
            "name": step.get("name"),
            "subject": step["subject"],
            "delay_days": step["delay_days"],
            "total_sent": total_step_sends,
            "total_opened": opened,
            "total_clicked": clicked,
            "open_rate": _safe_rate(opened, total_step_sends),
            "click_rate": _safe_rate(clicked, total_step_sends),
        })

    total_enrollments = len(enrollments)

    return {
        "sequence_id": sequence["id"],
        "name": sequence["name"],
        "trigger_type": sequence["trigger_type"],
        "status": sequence["status"],
        "ai_generated": sequence["ai_generated"],
        "created_at": sequence.get("created_at"),
        # aggregated (kept up-to-date by sync_analytics task)
        "total_enrolled": sequence["total_enrolled"],
        "total_completed": sequence["total_completed"],
        "total_unsubscribed": sequence["total_unsubscribed"],
        # live enrollment breakdown
        "total_active": enroll_by_status.get("active", 0),
        "total_paused": enroll_by_status.get("paused", 0),
        "total_failed": enroll_by_status.get("failed", 0),
        "completion_rate": _safe_rate(sequence["total_completed"], total_enrollments),
        # per-step breakdown
        "steps": step_stats,
    }
