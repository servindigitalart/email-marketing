from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Optional
from datetime import datetime, timezone
from core.database import get_supabase
from core.config import settings
from core.template_engine import TemplateEngine
from agents.content_agent import ContentAgent
from connectors.resend import ResendClient
import structlog

router = APIRouter(prefix="/campaigns", tags=["campaigns"])
logger = structlog.get_logger()

template_engine = TemplateEngine()
resend_client = ResendClient()


class CampaignCreate(BaseModel):
    clinic_id: str
    name: str
    template_id: Optional[str] = None
    list_id: str
    subject: Optional[str] = None
    from_name: Optional[str] = None
    from_email: Optional[str] = None
    scheduled_at: Optional[str] = None
    # AI generation fields (used if template_id is None)
    campaign_goal: Optional[str] = None
    tone: str = "professional"
    special_offer: Optional[str] = None
    cta_url: str = ""


class ScheduleBody(BaseModel):
    scheduled_at: str


@router.get("")
async def list_campaigns(clinic_id: str = None, status: str = None):
    """List campaigns with optional filtering."""
    sb = get_supabase()
    query = sb.from_("email_campaigns").select("*").order("created_at", desc=True)

    if clinic_id:
        query = query.eq("clinic_id", clinic_id)
    if status:
        query = query.eq("status", status)

    result = query.execute()
    return result.data or []


@router.post("")
async def create_campaign(data: CampaignCreate):
    """
    Create a campaign. If no template_id, generate one with AI.
    """
    sb = get_supabase()

    # Fetch clinic
    clinic_result = (
        sb.from_("clinics")
        .select("id,name,specialty,city,state,website,logo_url")
        .eq("id", data.clinic_id)
        .execute()
    )
    if not clinic_result.data:
        raise HTTPException(status_code=404, detail="Clinic not found")
    clinic = clinic_result.data[0]

    # Verify list exists
    list_result = (
        sb.from_("email_lists")
        .select("id,contact_count")
        .eq("id", data.list_id)
        .execute()
    )
    if not list_result.data:
        raise HTTPException(status_code=404, detail="List not found")

    template_id = data.template_id
    ai_proposed = False

    # If no template_id: generate template automatically
    if not template_id:
        agent = ContentAgent()
        context = {
            "clinic_name": clinic.get("name", ""),
            "specialty": clinic.get("specialty", ""),
            "city": clinic.get("city", ""),
            "campaign_goal": data.campaign_goal or "general outreach",
            "target_audience": "new leads",
            "tone": data.tone,
            "special_offer": data.special_offer,
            "services": [],
        }

        content = await agent.generate_campaign_email(context)
        branding = template_engine.get_default_branding(clinic)
        unsubscribe_url = f"{settings.email_marketing_url}/unsubscribe/{{{{contact_id}}}}"

        html_body, plain_text_body = template_engine.render(
            content, branding, cta_url=data.cta_url, unsubscribe_url=unsubscribe_url
        )

        tmpl_name = await agent.generate_template_name({
            "specialty": clinic.get("specialty"),
            "category": "campaign",
            "campaign_goal": data.campaign_goal,
        })

        template_row = {
            "clinic_id": data.clinic_id,
            "name": tmpl_name,
            "category": "campaign",
            "subject": content.get("subject", ""),
            "preview_text": content.get("preview_text", ""),
            "html_body": html_body,
            "plain_text_body": plain_text_body,
            "status": "draft",
            "generated_by_ai": True,
            "ai_content": content,
        }

        tmpl_result = sb.from_("email_templates").insert(template_row).execute()
        if not tmpl_result.data:
            raise HTTPException(status_code=500, detail="Failed to create template")

        template_id = tmpl_result.data[0]["id"]
        ai_proposed = True
        logger.info("campaign_template_auto_generated", template_id=template_id)

    # Create campaign
    campaign_row = {
        "clinic_id": data.clinic_id,
        "name": data.name,
        "template_id": template_id,
        "list_id": data.list_id,
        "subject": data.subject,
        "from_name": data.from_name or clinic.get("name"),
        "from_email": data.from_email or f"hello@{settings.resend_from_domain}",
        "status": "draft",
        "scheduled_at": data.scheduled_at,
    }

    result = sb.from_("email_campaigns").insert(campaign_row).execute()
    if not result.data:
        raise HTTPException(status_code=500, detail="Failed to create campaign")

    campaign = result.data[0]
    campaign["ai_proposed"] = ai_proposed
    logger.info("campaign_created", campaign_id=campaign["id"])
    return campaign


@router.get("/{campaign_id}")
async def get_campaign(campaign_id: str):
    """Get full campaign with template preview and recipient count."""
    sb = get_supabase()
    result = (
        sb.from_("email_campaigns")
        .select("*")
        .eq("id", campaign_id)
        .execute()
    )

    if not result.data:
        raise HTTPException(status_code=404, detail="Campaign not found")

    campaign = result.data[0]

    # Fetch template preview
    if campaign.get("template_id"):
        tmpl = (
            sb.from_("email_templates")
            .select("subject,preview_text,html_body,status")
            .eq("id", campaign["template_id"])
            .execute()
        )
        campaign["template"] = tmpl.data[0] if tmpl.data else None

    # Fetch recipient count
    if campaign.get("list_id"):
        count = (
            sb.from_("email_list_contacts")
            .select("id", count="exact")
            .eq("list_id", campaign["list_id"])
            .execute()
        )
        campaign["recipient_count"] = count.count or 0

    return campaign


@router.put("/{campaign_id}")
async def update_campaign(campaign_id: str, updates: dict):
    """Update campaign fields."""
    sb = get_supabase()
    allowed = {"name", "subject", "from_name", "from_email", "template_id", "list_id"}
    data = {k: v for k, v in updates.items() if k in allowed and v is not None}
    if not data:
        raise HTTPException(status_code=400, detail="No valid fields to update")

    result = (
        sb.from_("email_campaigns")
        .update(data)
        .eq("id", campaign_id)
        .execute()
    )
    if not result.data:
        raise HTTPException(status_code=404, detail="Campaign not found")

    return result.data[0]


@router.delete("/{campaign_id}")
async def delete_campaign(campaign_id: str):
    """Delete a draft campaign."""
    sb = get_supabase()
    check = sb.from_("email_campaigns").select("status").eq("id", campaign_id).execute()
    if not check.data:
        raise HTTPException(status_code=404, detail="Campaign not found")

    if check.data[0].get("status") not in ("draft",):
        raise HTTPException(status_code=400, detail="Only draft campaigns can be deleted")

    sb.from_("email_campaigns").delete().eq("id", campaign_id).execute()
    return {"deleted": True, "campaign_id": campaign_id}


@router.post("/{campaign_id}/schedule")
async def schedule_campaign(campaign_id: str, body: ScheduleBody):
    """Schedule a campaign for later sending."""
    sb = get_supabase()
    result = (
        sb.from_("email_campaigns")
        .update({"status": "scheduled", "scheduled_at": body.scheduled_at})
        .eq("id", campaign_id)
        .execute()
    )
    if not result.data:
        raise HTTPException(status_code=404, detail="Campaign not found")

    logger.info("campaign_scheduled", campaign_id=campaign_id, at=body.scheduled_at)
    return result.data[0]


@router.post("/{campaign_id}/send")
async def send_campaign(campaign_id: str):
    """
    Immediately sends a campaign to all subscribed contacts on the list.
    Full send flow with per-contact personalization.
    """
    sb = get_supabase()
    now = datetime.now(timezone.utc).isoformat()

    # 1. Fetch campaign
    camp_result = (
        sb.from_("email_campaigns")
        .select("*")
        .eq("id", campaign_id)
        .execute()
    )
    if not camp_result.data:
        raise HTTPException(status_code=404, detail="Campaign not found")

    campaign = camp_result.data[0]

    if campaign["status"] not in ("draft", "scheduled"):
        raise HTTPException(status_code=400, detail=f"Campaign status is '{campaign['status']}', must be 'draft' or 'scheduled'")

    # 2. Fetch and validate template
    tmpl_result = (
        sb.from_("email_templates")
        .select("*")
        .eq("id", campaign["template_id"])
        .execute()
    )
    if not tmpl_result.data:
        raise HTTPException(status_code=404, detail="Template not found")

    template = tmpl_result.data[0]
    if template["status"] != "approved":
        raise HTTPException(status_code=400, detail="Template must be approved before sending")

    # 3. Fetch all subscribed contacts from list
    contacts_result = (
        sb.from_("email_list_contacts")
        .select("contact_id, email_contacts(id, email, first_name, last_name, status)")
        .eq("list_id", campaign["list_id"])
        .execute()
    )

    contacts = []
    for row in (contacts_result.data or []):
        c = row.get("email_contacts")
        if c and c.get("status") == "subscribed":
            contacts.append(c)

    if not contacts:
        raise HTTPException(status_code=400, detail="No subscribed contacts in this list")

    # 4. Update campaign status to 'sending'
    sb.from_("email_campaigns").update({"status": "sending"}).eq("id", campaign_id).execute()

    # 5. Send to each contact
    subject = campaign.get("subject") or template.get("subject", "")
    from_name = campaign.get("from_name") or settings.resend_from_name
    from_email = campaign.get("from_email") or f"hello@{settings.resend_from_domain}"
    html_template = template.get("html_body", "")
    plain_template = template.get("plain_text_body", "")

    sent_count = 0
    failed_count = 0

    for contact in contacts:
        contact_id = contact["id"]
        first_name = contact.get("first_name") or "there"

        # Personalize
        html = html_template.replace("{{first_name}}", first_name)
        html = html.replace("{{contact_id}}", contact_id)
        plain = plain_template.replace("{{first_name}}", first_name)
        plain = plain.replace("{{contact_id}}", contact_id)

        # Insert email_sends row
        send_row = {
            "campaign_id": campaign_id,
            "contact_id": contact_id,
            "to_email": contact["email"],
            "subject": subject,
            "status": "pending",
        }
        send_result = sb.from_("email_sends").insert(send_row).execute()
        send_id = send_result.data[0]["id"] if send_result.data else None

        try:
            result = await resend_client.send_email(
                to=contact["email"],
                subject=subject,
                html=html,
                plain_text=plain,
                from_name=from_name,
                from_email=from_email,
                tags=[
                    {"name": "campaign_id", "value": campaign_id},
                    {"name": "clinic_id", "value": campaign["clinic_id"]},
                ],
            )

            # Update send row with success
            if send_id:
                sb.from_("email_sends").update({
                    "resend_message_id": result.get("id"),
                    "status": "sent",
                    "sent_at": now,
                }).eq("id", send_id).execute()

            sent_count += 1

        except Exception as e:
            logger.error("send_failed", contact=contact["email"], error=str(e))
            if send_id:
                sb.from_("email_sends").update({
                    "status": "failed",
                    "error_message": str(e)[:500],
                }).eq("id", send_id).execute()
            failed_count += 1

    # 6. Update campaign to sent
    sb.from_("email_campaigns").update({
        "status": "sent",
        "sent_at": now,
        "total_recipients": sent_count + failed_count,
    }).eq("id", campaign_id).execute()

    logger.info("campaign_sent", campaign_id=campaign_id, sent=sent_count, failed=failed_count)
    return {"sent": sent_count, "failed": failed_count, "campaign_id": campaign_id}


@router.post("/{campaign_id}/cancel")
async def cancel_campaign(campaign_id: str):
    """Cancel a scheduled campaign."""
    sb = get_supabase()

    check = sb.from_("email_campaigns").select("status").eq("id", campaign_id).execute()
    if not check.data:
        raise HTTPException(status_code=404, detail="Campaign not found")

    if check.data[0].get("status") != "scheduled":
        raise HTTPException(status_code=400, detail="Only scheduled campaigns can be cancelled")

    result = (
        sb.from_("email_campaigns")
        .update({"status": "cancelled"})
        .eq("id", campaign_id)
        .execute()
    )

    logger.info("campaign_cancelled", campaign_id=campaign_id)
    return result.data[0]
