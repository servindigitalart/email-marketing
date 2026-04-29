"""
Celery task: aggregate_daily_analytics
Runs daily at 3 am UTC (configured in core/celery_app.py).

What it does
------------
1. For every campaign with status='sent', count email_sends events and
   recompute open_rate / click_rate, writing back to email_campaigns.

2. For every sequence, recount total_enrolled / total_completed /
   total_unsubscribed from email_sequence_enrollments and write back
   to email_sequences.
"""

from core.celery_app import celery_app
from core.database import get_supabase
import structlog

logger = structlog.get_logger()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _safe_rate(numerator: int, denominator: int) -> float:
    if not denominator:
        return 0.0
    return round(numerator / denominator, 4)


# ---------------------------------------------------------------------------
# Main task
# ---------------------------------------------------------------------------

@celery_app.task(name="aggregate_daily_analytics")
def aggregate_daily_analytics():
    """Aggregate daily metrics into email_campaigns and email_sequences."""
    logger.info("aggregating_daily_analytics_start")

    sb = get_supabase()
    campaigns_updated = 0
    sequences_updated = 0

    # -----------------------------------------------------------------------
    # 1. Update campaign aggregates
    # -----------------------------------------------------------------------
    # Fetch all sent campaigns
    camp_result = (
        sb.from_("email_campaigns")
        .select("id,total_recipients")
        .in_("status", ["sent", "sending"])
        .execute()
    )
    campaigns = camp_result.data or []

    for camp in campaigns:
        campaign_id = camp["id"]
        total_recipients = camp.get("total_recipients") or 0

        # Count statuses from email_sends for this campaign
        sends_result = (
            sb.from_("email_sends")
            .select("status")
            .eq("campaign_id", campaign_id)
            .execute()
        )
        sends = sends_result.data or []

        delivered = sum(1 for s in sends if s["status"] in ("delivered", "opened", "clicked"))
        opened = sum(1 for s in sends if s["status"] in ("opened", "clicked"))
        clicked = sum(1 for s in sends if s["status"] == "clicked")
        bounced = sum(1 for s in sends if s["status"] == "bounced")
        unsubscribed = sum(1 for s in sends if s["status"] == "unsubscribed")

        # Use total_recipients (set at send time) as denominator, fallback to len(sends)
        denom = total_recipients or len(sends)

        update_data = {
            "total_delivered": delivered,
            "total_opened": opened,
            "total_clicked": clicked,
            "total_bounced": bounced,
            "total_unsubscribed": unsubscribed,
            "open_rate": _safe_rate(opened, denom),
            "click_rate": _safe_rate(clicked, denom),
        }

        sb.from_("email_campaigns").update(update_data).eq("id", campaign_id).execute()
        campaigns_updated += 1

    logger.info("campaigns_analytics_updated", count=campaigns_updated)

    # -----------------------------------------------------------------------
    # 2. Update sequence aggregates
    # -----------------------------------------------------------------------
    seq_result = (
        sb.from_("email_sequences")
        .select("id")
        .in_("status", ["active", "paused", "archived"])
        .execute()
    )
    sequences = seq_result.data or []

    for seq in sequences:
        sequence_id = seq["id"]

        # Count enrollment statuses
        enroll_result = (
            sb.from_("email_sequence_enrollments")
            .select("status")
            .eq("sequence_id", sequence_id)
            .execute()
        )
        enrollments = enroll_result.data or []

        total_enrolled = len(enrollments)
        total_completed = sum(1 for e in enrollments if e["status"] == "completed")
        total_unsubscribed = sum(1 for e in enrollments if e["status"] == "unsubscribed")

        update_data = {
            "total_enrolled": total_enrolled,
            "total_completed": total_completed,
            "total_unsubscribed": total_unsubscribed,
        }

        sb.from_("email_sequences").update(update_data).eq("id", sequence_id).execute()
        sequences_updated += 1

    logger.info(
        "aggregating_daily_analytics_done",
        campaigns_updated=campaigns_updated,
        sequences_updated=sequences_updated,
    )
    return {"campaigns_updated": campaigns_updated, "sequences_updated": sequences_updated}
