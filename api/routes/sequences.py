from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from typing import Optional
from datetime import datetime, timezone, timedelta
from core.database import get_supabase
from core.config import settings
from core.template_engine import TemplateEngine
from agents.sequence_agent import SequenceAgent
from agents.content_agent import ContentAgent
import structlog

router = APIRouter(prefix="/sequences", tags=["sequences"])
logger = structlog.get_logger()

template_engine = TemplateEngine()


class SequenceCreate(BaseModel):
    clinic_id: str
    name: Optional[str] = None
    trigger_type: str
    trigger_filters: Optional[dict] = None
    sequence_goal: str = "convert lead to booked appointment"
    tone: str = "friendly"
    cta_url: str = ""
    auto_generate: bool = True


class SequenceUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    trigger_filters: Optional[dict] = None
    status: Optional[str] = None


class StepCreate(BaseModel):
    step_number: int
    subject: str
    delay_days: int = 0
    delay_hours: int = 0
    send_time_hour: int = 9
    headline: str
    body_paragraphs: list[str]
    cta_text: str
    cta_subtext: Optional[str] = None
    ps_line: Optional[str] = None


class StepUpdate(BaseModel):
    subject: Optional[str] = None
    delay_days: Optional[int] = None
    delay_hours: Optional[int] = None
    send_time_hour: Optional[int] = None
    condition: Optional[dict] = None


class EnrollBody(BaseModel):
    contact_id: str


@router.get("")
async def list_sequences(clinic_id: str = None, status: str = None):
    """List sequences with step count and active enrollment count."""
    sb = get_supabase()
    query = (
        sb.from_("email_sequences")
        .select("*, email_sequence_steps(id), email_sequence_enrollments(id, status)")
        .order("created_at", desc=True)
    )
    if clinic_id:
        query = query.eq("clinic_id", clinic_id)
    if status:
        query = query.eq("status", status)

    result = query.execute()
    sequences = []
    for seq in result.data or []:
        steps = seq.pop("email_sequence_steps", []) or []
        enrollments = seq.pop("email_sequence_enrollments", []) or []
        seq["step_count"] = len(steps)
        seq["active_enrollments"] = sum(1 for e in enrollments if e.get("status") == "active")
        sequences.append(seq)

    return sequences


@router.post("")
async def create_sequence(data: SequenceCreate):
    """
    Create a sequence. If auto_generate=True, use SequenceAgent to propose
    all steps with full AI-generated copy and branded HTML templates.
    """
    sb = get_supabase()

    # Fetch clinic
    clinic_res = (
        sb.from_("clinics")
        .select("id,name,specialty,city,state,website,logo_url")
        .eq("id", data.clinic_id)
        .execute()
    )
    if not clinic_res.data:
        raise HTTPException(status_code=404, detail="Clinic not found")
    clinic = clinic_res.data[0]

    if not data.auto_generate:
        # Create empty sequence shell
        row = {
            "clinic_id": data.clinic_id,
            "name": data.name or f"{data.trigger_type.replace('_', ' ').title()} Sequence",
            "trigger_type": data.trigger_type,
            "trigger_filters": data.trigger_filters or {},
            "status": "draft",
            "ai_generated": False,
        }
        res = sb.from_("email_sequences").insert(row).execute()
        if not res.data:
            raise HTTPException(status_code=500, detail="Failed to create sequence")
        return res.data[0]

    # ── AI-powered full generation ──────────────────────────────────
    seq_agent = SequenceAgent()
    content_agent = ContentAgent()

    context = {
        "clinic_name": clinic.get("name", ""),
        "specialty": clinic.get("specialty", ""),
        "city": clinic.get("city", ""),
        "trigger_type": data.trigger_type,
        "sequence_goal": data.sequence_goal,
        "services": [],
        "tone": data.tone,
        "cta_url": data.cta_url,
    }

    proposal = await seq_agent.propose_sequence(context)
    logger.info("sequence_proposal_generated",
                name=proposal.get("sequence_name"), steps=len(proposal.get("steps", [])))

    # Insert sequence record
    seq_row = {
        "clinic_id": data.clinic_id,
        "name": data.name or proposal.get("sequence_name", "New Sequence"),
        "description": proposal.get("description", ""),
        "trigger_type": data.trigger_type,
        "trigger_filters": data.trigger_filters or {},
        "status": "draft",
        "ai_generated": True,
    }
    seq_res = sb.from_("email_sequences").insert(seq_row).execute()
    if not seq_res.data:
        raise HTTPException(status_code=500, detail="Failed to create sequence")
    sequence_id = seq_res.data[0]["id"]

    # Build branding once
    branding = template_engine.get_default_branding(clinic)
    unsubscribe_url = f"{settings.email_marketing_url}/unsubscribe/{{{{contact_id}}}}"
    prev_steps: list[dict] = []

    # Generate each step
    created_steps = []
    for step_spec in proposal.get("steps", []):
        try:
            # ContentAgent fills in full body copy based on angle from SequenceAgent
            step_content = await content_agent.generate_sequence_email(
                context=context,
                step_number=step_spec.get("step_number", 1),
                sequence_goal=data.sequence_goal,
                previous_steps=prev_steps,
            )
            # Merge structure from SequenceAgent with copy from ContentAgent
            merged_content = {**step_content, "subject": step_spec.get("subject", step_content.get("subject", ""))}
            prev_steps.append({"subject": merged_content.get("subject", "")})

            html_body, plain_text_body = template_engine.render(
                merged_content, branding,
                cta_url=data.cta_url,
                unsubscribe_url=unsubscribe_url,
            )

            # Insert template
            tmpl_row = {
                "clinic_id": data.clinic_id,
                "name": f"Step {step_spec.get('step_number')} — {proposal.get('sequence_name', '')}",
                "category": "sequence",
                "subject": merged_content.get("subject", ""),
                "preview_text": merged_content.get("preview_text", ""),
                "html_body": html_body,
                "plain_text_body": plain_text_body,
                "status": "draft",
                "ai_generated": True,
            }
            tmpl_res = sb.from_("email_templates").insert(tmpl_row).execute()
            template_id = tmpl_res.data[0]["id"] if tmpl_res.data else None

            # Insert step
            step_row = {
                "sequence_id": sequence_id,
                "step_number": step_spec.get("step_number"),
                "name": step_spec.get("angle", "").replace("_", " ").title(),
                "subject": merged_content.get("subject", ""),
                "preview_text": merged_content.get("preview_text", ""),
                "template_id": template_id,
                "html_body": html_body,
                "plain_text_body": plain_text_body,
                "delay_days": step_spec.get("delay_days", 0),
                "delay_hours": step_spec.get("delay_hours", 0),
                "send_time_hour": step_spec.get("send_time_hour", 9),
            }
            step_res = sb.from_("email_sequence_steps").insert(step_row).execute()
            if step_res.data:
                created_steps.append(step_res.data[0])

        except Exception as e:
            logger.error("step_generation_failed",
                         sequence_id=sequence_id,
                         step=step_spec.get("step_number"), error=str(e))

    # Return full sequence with steps
    sequence = seq_res.data[0]
    sequence["steps"] = created_steps
    sequence["ai_proposal"] = {
        "rationale": proposal.get("rationale", ""),
        "sequence_name": proposal.get("sequence_name", ""),
    }
    logger.info("sequence_created", sequence_id=sequence_id, steps=len(created_steps))
    return sequence


@router.get("/{sequence_id}")
async def get_sequence(sequence_id: str):
    """Full sequence with all steps, each including template subject + preview."""
    sb = get_supabase()
    result = sb.from_("email_sequences").select("*").eq("id", sequence_id).execute()
    if not result.data:
        raise HTTPException(status_code=404, detail="Sequence not found")

    sequence = result.data[0]

    steps = (
        sb.from_("email_sequence_steps")
        .select("*, email_templates(id, subject, preview_text, status)")
        .eq("sequence_id", sequence_id)
        .order("step_number")
        .execute()
    )
    sequence["steps"] = steps.data or []

    enrollments = (
        sb.from_("email_sequence_enrollments")
        .select("id", count="exact")
        .eq("sequence_id", sequence_id)
        .eq("status", "active")
        .execute()
    )
    sequence["active_enrollments"] = enrollments.count or 0

    return sequence


@router.put("/{sequence_id}")
async def update_sequence(sequence_id: str, updates: SequenceUpdate):
    """Update sequence metadata. Validates templates if activating."""
    sb = get_supabase()

    # Check activation path
    if updates.status == "active":
        _validate_all_templates_active(sb, sequence_id)

    data = {k: v for k, v in updates.model_dump().items() if v is not None}
    if not data:
        raise HTTPException(status_code=400, detail="No fields to update")

    result = sb.from_("email_sequences").update(data).eq("id", sequence_id).execute()
    if not result.data:
        raise HTTPException(status_code=404, detail="Sequence not found")

    return result.data[0]


@router.delete("/{sequence_id}")
async def delete_sequence(sequence_id: str):
    """Delete sequence — only drafts."""
    sb = get_supabase()
    check = sb.from_("email_sequences").select("status").eq("id", sequence_id).execute()
    if not check.data:
        raise HTTPException(status_code=404, detail="Sequence not found")
    if check.data[0]["status"] != "draft":
        raise HTTPException(status_code=400, detail="Only draft sequences can be deleted")

    # Cascade: delete steps (and their templates), then sequence
    steps = sb.from_("email_sequence_steps").select("template_id").eq("sequence_id", sequence_id).execute()
    for step in steps.data or []:
        if step.get("template_id"):
            sb.from_("email_templates").delete().eq("id", step["template_id"]).execute()
    sb.from_("email_sequence_steps").delete().eq("sequence_id", sequence_id).execute()
    sb.from_("email_sequences").delete().eq("id", sequence_id).execute()

    logger.info("sequence_deleted", sequence_id=sequence_id)
    return {"deleted": True, "sequence_id": sequence_id}


@router.post("/{sequence_id}/activate")
async def activate_sequence(sequence_id: str):
    """Activate sequence after validating all step templates are active."""
    sb = get_supabase()
    unapproved = _validate_all_templates_active(sb, sequence_id, raise_on_fail=False)

    if unapproved:
        return {
            "activated": False,
            "unapproved_steps": unapproved,
            "message": "All step templates must be set to 'active' before activating the sequence.",
        }

    result = (
        sb.from_("email_sequences")
        .update({"status": "active"})
        .eq("id", sequence_id)
        .execute()
    )
    if not result.data:
        raise HTTPException(status_code=404, detail="Sequence not found")

    logger.info("sequence_activated", sequence_id=sequence_id)
    return {"activated": True, "unapproved_steps": []}


@router.post("/{sequence_id}/pause")
async def pause_sequence(sequence_id: str):
    """Pause sequence — does NOT cancel existing enrollments."""
    sb = get_supabase()
    result = (
        sb.from_("email_sequences")
        .update({"status": "paused"})
        .eq("id", sequence_id)
        .execute()
    )
    if not result.data:
        raise HTTPException(status_code=404, detail="Sequence not found")

    logger.info("sequence_paused", sequence_id=sequence_id)
    return result.data[0]


@router.get("/{sequence_id}/steps")
async def list_steps(sequence_id: str):
    """List all steps for a sequence."""
    sb = get_supabase()
    result = (
        sb.from_("email_sequence_steps")
        .select("*, email_templates(id, subject, preview_text, status)")
        .eq("sequence_id", sequence_id)
        .order("step_number")
        .execute()
    )
    return result.data or []


@router.post("/{sequence_id}/steps")
async def create_step(sequence_id: str, body: StepCreate):
    """Add a step with AI-generated HTML template."""
    sb = get_supabase()

    # Fetch sequence + clinic
    seq_res = sb.from_("email_sequences").select("clinic_id").eq("id", sequence_id).execute()
    if not seq_res.data:
        raise HTTPException(status_code=404, detail="Sequence not found")
    clinic_id = seq_res.data[0]["clinic_id"]

    clinic_res = (
        sb.from_("clinics")
        .select("id,name,specialty,city,state,logo_url")
        .eq("id", clinic_id)
        .execute()
    )
    clinic = clinic_res.data[0] if clinic_res.data else {}

    # Build & render template
    content = {
        "subject": body.subject,
        "headline": body.headline,
        "body_paragraphs": body.body_paragraphs,
        "cta_text": body.cta_text,
        "cta_subtext": body.cta_subtext,
        "ps_line": body.ps_line,
    }
    branding = template_engine.get_default_branding(clinic)
    unsubscribe_url = f"{settings.email_marketing_url}/unsubscribe/{{{{contact_id}}}}"
    html_body, plain_text_body = template_engine.render(
        content, branding, cta_url="", unsubscribe_url=unsubscribe_url
    )

    tmpl_res = sb.from_("email_templates").insert({
        "clinic_id": clinic_id,
        "name": f"Step {body.step_number} — Sequence {sequence_id[:8]}",
        "category": "sequence",
        "subject": body.subject,
        "html_body": html_body,
        "plain_text_body": plain_text_body,
        "status": "draft",
        "ai_generated": True,
    }).execute()
    template_id = tmpl_res.data[0]["id"] if tmpl_res.data else None

    step_row = {
        "sequence_id": sequence_id,
        "step_number": body.step_number,
        "subject": body.subject,
        "template_id": template_id,
        "html_body": html_body,
        "plain_text_body": plain_text_body,
        "delay_days": body.delay_days,
        "delay_hours": body.delay_hours,
        "send_time_hour": body.send_time_hour,
    }
    result = sb.from_("email_sequence_steps").insert(step_row).execute()
    if not result.data:
        raise HTTPException(status_code=500, detail="Failed to create step")

    return result.data[0]


@router.put("/{sequence_id}/steps/{step_id}")
async def update_step(sequence_id: str, step_id: str, updates: StepUpdate):
    """Update step delays or conditions."""
    sb = get_supabase()
    data = {k: v for k, v in updates.model_dump().items() if v is not None}
    if not data:
        raise HTTPException(status_code=400, detail="No fields to update")

    result = (
        sb.from_("email_sequence_steps")
        .update(data)
        .eq("id", step_id)
        .eq("sequence_id", sequence_id)
        .execute()
    )
    if not result.data:
        raise HTTPException(status_code=404, detail="Step not found")

    return result.data[0]


@router.delete("/{sequence_id}/steps/{step_id}")
async def delete_step(sequence_id: str, step_id: str):
    """Remove step and renumber remaining steps."""
    sb = get_supabase()

    step_res = sb.from_("email_sequence_steps").select("step_number,template_id").eq("id", step_id).execute()
    if not step_res.data:
        raise HTTPException(status_code=404, detail="Step not found")

    deleted_num = step_res.data[0]["step_number"]
    template_id = step_res.data[0].get("template_id")

    sb.from_("email_sequence_steps").delete().eq("id", step_id).execute()
    if template_id:
        sb.from_("email_templates").delete().eq("id", template_id).execute()

    # Renumber remaining steps
    remaining = (
        sb.from_("email_sequence_steps")
        .select("id,step_number")
        .eq("sequence_id", sequence_id)
        .gt("step_number", deleted_num)
        .order("step_number")
        .execute()
    )
    for step in remaining.data or []:
        sb.from_("email_sequence_steps").update(
            {"step_number": step["step_number"] - 1}
        ).eq("id", step["id"]).execute()

    return {"deleted": True, "step_id": step_id}


@router.post("/{sequence_id}/enroll")
async def enroll_contact(sequence_id: str, body: EnrollBody):
    """Manually enroll a contact in a sequence."""
    sb = get_supabase()

    # Check contact exists and is subscribed
    contact_res = (
        sb.from_("email_contacts")
        .select("id,status")
        .eq("id", body.contact_id)
        .execute()
    )
    if not contact_res.data:
        raise HTTPException(status_code=404, detail="Contact not found")
    if contact_res.data[0]["status"] not in ("active", "subscribed"):
        raise HTTPException(status_code=400, detail="Contact is not subscribed")

    # Check not already enrolled
    existing = (
        sb.from_("email_sequence_enrollments")
        .select("id,status")
        .eq("sequence_id", sequence_id)
        .eq("contact_id", body.contact_id)
        .execute()
    )
    if existing.data:
        raise HTTPException(status_code=409, detail="Contact already enrolled in this sequence")

    # Get step 1 delay
    step1 = (
        sb.from_("email_sequence_steps")
        .select("delay_days,delay_hours")
        .eq("sequence_id", sequence_id)
        .eq("step_number", 1)
        .execute()
    )
    delay_days = step1.data[0]["delay_days"] if step1.data else 0
    delay_hours = step1.data[0]["delay_hours"] if step1.data else 0
    next_send_at = (
        datetime.now(timezone.utc) + timedelta(days=delay_days, hours=delay_hours)
    ).isoformat()

    result = sb.from_("email_sequence_enrollments").insert({
        "sequence_id": sequence_id,
        "contact_id": body.contact_id,
        "current_step": 1,
        "status": "active",
        "next_send_at": next_send_at,
    }).execute()

    if not result.data:
        raise HTTPException(status_code=500, detail="Failed to enroll contact")

    logger.info("contact_enrolled_manually",
                sequence_id=sequence_id, contact_id=body.contact_id)
    return result.data[0]


@router.get("/{sequence_id}/enrollments")
async def list_enrollments(
    sequence_id: str,
    status: str = None,
    limit: int = Query(default=50, le=200),
    offset: int = 0,
):
    """List enrollments with contact info and current step."""
    sb = get_supabase()
    query = (
        sb.from_("email_sequence_enrollments")
        .select("*, email_contacts(email, first_name, last_name, status)", count="exact")
        .eq("sequence_id", sequence_id)
        .order("enrolled_at", desc=True)
        .range(offset, offset + limit - 1)
    )
    if status:
        query = query.eq("status", status)

    result = query.execute()
    return {"enrollments": result.data or [], "total": result.count or 0}


@router.post("/{sequence_id}/propose-improvement")
async def propose_improvement(sequence_id: str, body: dict):
    """Fetch step analytics and propose an improved version."""
    step_id = body.get("step_id")
    if not step_id:
        raise HTTPException(status_code=400, detail="step_id required")

    sb = get_supabase()

    # Fetch step
    step_res = (
        sb.from_("email_sequence_steps")
        .select("*")
        .eq("id", step_id)
        .execute()
    )
    if not step_res.data:
        raise HTTPException(status_code=404, detail="Step not found")
    step = step_res.data[0]

    # Gather basic performance from email_sends
    sends = (
        sb.from_("email_sends")
        .select("status", count="exact")
        .eq("sequence_step_id", step_id)
        .execute()
    )
    total = sends.count or 0
    statuses = [s["status"] for s in sends.data or []]
    performance = {
        "sends": total,
        "open_rate": statuses.count("opened") / total if total else 0,
        "click_rate": statuses.count("clicked") / total if total else 0,
    }

    # Fetch clinic context
    seq_res = sb.from_("email_sequences").select("clinic_id").eq("id", sequence_id).execute()
    clinic_id = seq_res.data[0]["clinic_id"] if seq_res.data else None
    clinic_res = (
        sb.from_("clinics").select("name,specialty,city").eq("id", clinic_id).execute()
        if clinic_id else None
    )
    clinic_context = clinic_res.data[0] if (clinic_res and clinic_res.data) else {}

    agent = SequenceAgent()
    improved = await agent.improve_sequence_step(step, performance, {
        "clinic_name": clinic_context.get("name", ""),
        "specialty": clinic_context.get("specialty", ""),
        "city": clinic_context.get("city", ""),
    })

    return {"original_step": step, "improved_step": improved, "performance": performance}


# ── Helpers ──────────────────────────────────────────────────────

def _validate_all_templates_active(sb, sequence_id: str, raise_on_fail: bool = True) -> list:
    """
    Check all steps have active templates.
    Returns list of unapproved step numbers (empty if all OK).
    Raises 400 if raise_on_fail=True and there are unapproved steps.
    """
    steps = (
        sb.from_("email_sequence_steps")
        .select("step_number, template_id, email_templates(id, status)")
        .eq("sequence_id", sequence_id)
        .order("step_number")
        .execute()
    )
    unapproved = []
    for step in steps.data or []:
        tmpl = step.get("email_templates")
        if not tmpl or tmpl.get("status") != "active":
            unapproved.append(step["step_number"])

    if unapproved and raise_on_fail:
        raise HTTPException(
            status_code=400,
            detail=f"Steps {unapproved} have templates that are not yet active. "
                   "Set each template status to 'active' before activating the sequence.",
        )
    return unapproved
