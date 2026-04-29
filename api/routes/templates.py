from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from typing import Optional
from datetime import datetime, timezone
from core.database import get_supabase
from core.config import settings
from core.template_engine import TemplateEngine
from agents.content_agent import ContentAgent
import structlog

router = APIRouter(prefix="/templates", tags=["templates"])
logger = structlog.get_logger()

template_engine = TemplateEngine()


class TemplateCreate(BaseModel):
    clinic_id: str
    name: Optional[str] = None
    category: str = "campaign"
    subject: Optional[str] = None
    preview_text: Optional[str] = None
    cta_url: str
    tone: str = "professional"
    campaign_goal: Optional[str] = None
    target_audience: str = "new leads"
    special_offer: Optional[str] = None
    services: list[str] = []


class TemplateUpdate(BaseModel):
    name: Optional[str] = None
    subject: Optional[str] = None
    preview_text: Optional[str] = None
    html_body: Optional[str] = None
    plain_text_body: Optional[str] = None
    status: Optional[str] = None


class SubjectAlternativesBody(BaseModel):
    current_subject: str
    clinic_id: str


@router.get("")
async def list_templates(
    clinic_id: str = None,
    category: str = None,
    status: str = None,
):
    """List templates with optional filtering."""
    sb = get_supabase()
    query = sb.from_("email_templates").select("*").order("created_at", desc=True)

    if clinic_id:
        query = query.eq("clinic_id", clinic_id)
    if category:
        query = query.eq("category", category)
    if status:
        query = query.eq("status", status)

    result = query.execute()
    return result.data or []


@router.post("")
async def create_template(data: TemplateCreate):
    """
    AI-powered template creation:
    1. Fetch clinic data
    2. Generate copy with ContentAgent
    3. Render branded HTML with TemplateEngine
    4. Save to database
    """
    sb = get_supabase()

    # 1. Fetch clinic
    clinic_result = (
        sb.from_("clinics")
        .select("id,name,specialty,city,state,website,logo_url")
        .eq("id", data.clinic_id)
        .execute()
    )
    if not clinic_result.data:
        raise HTTPException(status_code=404, detail="Clinic not found")

    clinic = clinic_result.data[0]

    # 2. Generate copy with ContentAgent
    agent = ContentAgent()
    context = {
        "clinic_name": clinic.get("name", ""),
        "specialty": clinic.get("specialty", ""),
        "city": clinic.get("city", ""),
        "campaign_goal": data.campaign_goal or "general outreach",
        "target_audience": data.target_audience,
        "tone": data.tone,
        "special_offer": data.special_offer,
        "services": data.services,
    }

    content = await agent.generate_campaign_email(context)
    logger.info("ai_content_generated", clinic_id=data.clinic_id, subject=content.get("subject"))

    # 3. Build branding & render HTML
    branding = template_engine.get_default_branding(clinic)
    unsubscribe_url = f"{settings.email_marketing_url}/unsubscribe/{{{{contact_id}}}}"

    html_body, plain_text_body = template_engine.render(
        content, branding, cta_url=data.cta_url, unsubscribe_url=unsubscribe_url
    )

    # 4. Generate name if not provided
    name = data.name
    if not name:
        name = await agent.generate_template_name({
            "specialty": clinic.get("specialty"),
            "category": data.category,
            "campaign_goal": data.campaign_goal,
        })

    # 5. Insert into database
    template_row = {
        "clinic_id": data.clinic_id,
        "name": name,
        "category": data.category,
        "subject": content.get("subject", data.subject or ""),
        "preview_text": content.get("preview_text", data.preview_text or ""),
        "html_body": html_body,
        "plain_text_body": plain_text_body,
        "status": "draft",
        "generated_by_ai": True,
        "ai_content": content,
    }

    result = sb.from_("email_templates").insert(template_row).execute()
    if not result.data:
        raise HTTPException(status_code=500, detail="Failed to create template")

    logger.info("template_created", template_id=result.data[0]["id"], ai=True)
    return result.data[0]


@router.get("/{template_id}")
async def get_template(template_id: str):
    """Get template including html_body for preview."""
    sb = get_supabase()
    result = sb.from_("email_templates").select("*").eq("id", template_id).execute()

    if not result.data:
        raise HTTPException(status_code=404, detail="Template not found")

    return result.data[0]


@router.put("/{template_id}")
async def update_template(template_id: str, updates: TemplateUpdate):
    """Update template fields. Sets approved_at when status changes to approved."""
    sb = get_supabase()
    data = {k: v for k, v in updates.model_dump().items() if v is not None}
    if not data:
        raise HTTPException(status_code=400, detail="No fields to update")

    # Set approved_at timestamp when approving
    if data.get("status") == "approved":
        data["approved_at"] = datetime.now(timezone.utc).isoformat()

    result = sb.from_("email_templates").update(data).eq("id", template_id).execute()
    if not result.data:
        raise HTTPException(status_code=404, detail="Template not found")

    return result.data[0]


@router.delete("/{template_id}")
async def delete_template(template_id: str):
    """Delete template — only drafts can be deleted."""
    sb = get_supabase()

    # Check status first
    check = sb.from_("email_templates").select("status").eq("id", template_id).execute()
    if not check.data:
        raise HTTPException(status_code=404, detail="Template not found")

    if check.data[0].get("status") != "draft":
        raise HTTPException(status_code=400, detail="Only draft templates can be deleted")

    sb.from_("email_templates").delete().eq("id", template_id).execute()
    logger.info("template_deleted", template_id=template_id)
    return {"deleted": True, "template_id": template_id}


@router.post("/{template_id}/preview")
async def preview_template(template_id: str):
    """Render a preview of the template with sample data."""
    sb = get_supabase()
    result = sb.from_("email_templates").select("*").eq("id", template_id).execute()

    if not result.data:
        raise HTTPException(status_code=404, detail="Template not found")

    tmpl = result.data[0]
    # Replace placeholder contact_id with sample value
    html = (tmpl.get("html_body") or "").replace("{{contact_id}}", "preview-sample-id")

    return {
        "html": html,
        "subject": tmpl.get("subject", ""),
        "preview_text": tmpl.get("preview_text", ""),
    }


@router.post("/{template_id}/approve")
async def approve_template(template_id: str):
    """Approve a template for sending."""
    sb = get_supabase()
    now = datetime.now(timezone.utc).isoformat()

    result = (
        sb.from_("email_templates")
        .update({"status": "approved", "approved_at": now})
        .eq("id", template_id)
        .execute()
    )
    if not result.data:
        raise HTTPException(status_code=404, detail="Template not found")

    return result.data[0]


@router.post("/generate-subject-alternatives")
async def generate_subject_alternatives(body: SubjectAlternativesBody):
    """Generate 3 improved subject line alternatives using AI."""
    sb = get_supabase()

    clinic_result = (
        sb.from_("clinics")
        .select("name,specialty,city")
        .eq("id", body.clinic_id)
        .execute()
    )
    clinic_context = clinic_result.data[0] if clinic_result.data else {}

    agent = ContentAgent()
    alternatives = await agent.improve_subject_line(body.current_subject, {
        "clinic_name": clinic_context.get("name", ""),
        "specialty": clinic_context.get("specialty", ""),
        "city": clinic_context.get("city", ""),
    })

    return {"alternatives": alternatives}
