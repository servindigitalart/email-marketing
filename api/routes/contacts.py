from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, EmailStr
from typing import Optional
from datetime import datetime, timezone
from core.database import get_supabase
from core.trigger_handler import handle_new_contact, handle_tag_added
import structlog

router = APIRouter(prefix="/contacts", tags=["contacts"])
logger = structlog.get_logger()


class ContactCreate(BaseModel):
    clinic_id: str
    email: EmailStr
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    phone: Optional[str] = None
    source: str = "manual"
    source_metadata: Optional[dict] = None
    tags: list[str] = []
    custom_fields: Optional[dict] = None


class ContactUpdate(BaseModel):
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    phone: Optional[str] = None
    tags: Optional[list[str]] = None
    custom_fields: Optional[dict] = None
    status: Optional[str] = None


class BulkContactsBody(BaseModel):
    clinic_id: str
    contacts: list[ContactCreate]
    source: str = "bulk_import"


class TagsBody(BaseModel):
    tags: list[str]
    action: str = "add"  # "add" or "remove"


@router.get("")
async def list_contacts(
    clinic_id: str = None,
    status: str = None,
    source: str = None,
    tag: str = None,
    limit: int = Query(default=50, le=200),
    offset: int = 0,
):
    """List contacts with filtering."""
    sb = get_supabase()
    query = sb.from_("email_contacts").select("*", count="exact")

    if clinic_id:
        query = query.eq("clinic_id", clinic_id)
    if status:
        query = query.eq("status", status)
    if source:
        query = query.eq("source", source)
    if tag:
        query = query.contains("tags", [tag])

    query = query.order("created_at", desc=True).range(offset, offset + limit - 1)
    result = query.execute()

    return {"contacts": result.data, "total": result.count or len(result.data)}


@router.post("")
async def create_contact(contact: ContactCreate):
    """Create or upsert a contact (deduped by clinic_id + email)."""
    sb = get_supabase()
    data = contact.model_dump()
    data["email"] = data["email"].lower()

    result = (
        sb.from_("email_contacts")
        .upsert(data, on_conflict="clinic_id,email")
        .execute()
    )

    if not result.data:
        raise HTTPException(status_code=500, detail="Failed to create contact")

    created = result.data[0]
    logger.info("contact_upserted", email=data["email"], clinic_id=data["clinic_id"])

    # Fire trigger: auto-enroll in matching active sequences
    await handle_new_contact(created["id"], data["clinic_id"], data.get("source", "manual"))

    return created


@router.post("/bulk")
async def bulk_create_contacts(body: BulkContactsBody):
    """Bulk upsert up to 500 contacts at once."""
    if len(body.contacts) > 500:
        raise HTTPException(status_code=400, detail="Max 500 contacts per bulk import")

    sb = get_supabase()
    records = []
    for c in body.contacts:
        rec = c.model_dump()
        rec["email"] = rec["email"].lower()
        rec["clinic_id"] = body.clinic_id
        rec["source"] = body.source
        records.append(rec)

    try:
        result = (
            sb.from_("email_contacts")
            .upsert(records, on_conflict="clinic_id,email")
            .execute()
        )
        created_or_updated = len(result.data) if result.data else 0
        logger.info("bulk_contacts_upserted", count=created_or_updated, clinic_id=body.clinic_id)
        return {"created": created_or_updated, "updated": 0, "failed": len(records) - created_or_updated}
    except Exception as e:
        logger.error("bulk_upsert_failed", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/{contact_id}")
async def get_contact(contact_id: str):
    """Get a single contact with enrollment info."""
    sb = get_supabase()
    result = sb.from_("email_contacts").select("*").eq("id", contact_id).execute()

    if not result.data:
        raise HTTPException(status_code=404, detail="Contact not found")

    contact = result.data[0]

    # Fetch active sequence enrollments
    enrollments = (
        sb.from_("email_sequence_enrollments")
        .select("id,sequence_id,status,current_step,enrolled_at")
        .eq("contact_id", contact_id)
        .eq("status", "active")
        .execute()
    )
    contact["active_enrollments"] = enrollments.data or []

    return contact


@router.put("/{contact_id}")
async def update_contact(contact_id: str, updates: ContactUpdate):
    """Partial update of a contact."""
    sb = get_supabase()

    # Only send non-None fields
    data = {k: v for k, v in updates.model_dump().items() if v is not None}
    if not data:
        raise HTTPException(status_code=400, detail="No fields to update")

    result = (
        sb.from_("email_contacts")
        .update(data)
        .eq("id", contact_id)
        .execute()
    )

    if not result.data:
        raise HTTPException(status_code=404, detail="Contact not found")

    return result.data[0]


@router.delete("/{contact_id}")
async def delete_contact(contact_id: str):
    """Hard delete contact and remove from lists / cancel enrollments."""
    sb = get_supabase()

    # Remove from list memberships
    sb.from_("email_list_memberships").delete().eq("contact_id", contact_id).execute()

    # Cancel active enrollments
    sb.from_("email_sequence_enrollments").update(
        {"status": "cancelled"}
    ).eq("contact_id", contact_id).eq("status", "active").execute()

    # Delete the contact
    result = sb.from_("email_contacts").delete().eq("id", contact_id).execute()
    if not result.data:
        raise HTTPException(status_code=404, detail="Contact not found")

    logger.info("contact_deleted", contact_id=contact_id)
    return {"deleted": True, "contact_id": contact_id}


@router.post("/{contact_id}/unsubscribe")
async def unsubscribe_contact(contact_id: str):
    """Unsubscribe a contact (called when they click unsubscribe in email)."""
    sb = get_supabase()
    now = datetime.now(timezone.utc).isoformat()

    result = (
        sb.from_("email_contacts")
        .update({"status": "unsubscribed", "unsubscribed_at": now})
        .eq("id", contact_id)
        .execute()
    )

    # Cancel active enrollments
    sb.from_("email_sequence_enrollments").update(
        {"status": "cancelled"}
    ).eq("contact_id", contact_id).eq("status", "active").execute()

    if not result.data:
        raise HTTPException(status_code=404, detail="Contact not found")

    logger.info("contact_unsubscribed", contact_id=contact_id)
    return {"unsubscribed": True, "contact_id": contact_id}


@router.post("/{contact_id}/tags")
async def manage_tags(contact_id: str, body: TagsBody):
    """Add or remove tags from a contact."""
    sb = get_supabase()

    # Fetch current tags
    result = sb.from_("email_contacts").select("tags").eq("id", contact_id).execute()
    if not result.data:
        raise HTTPException(status_code=404, detail="Contact not found")

    current_tags = result.data[0].get("tags") or []

    if body.action == "add":
        new_tags = list(set(current_tags + body.tags))
        added_tags = [t for t in body.tags if t not in current_tags]
    elif body.action == "remove":
        new_tags = [t for t in current_tags if t not in body.tags]
        added_tags = []
    else:
        raise HTTPException(status_code=400, detail="action must be 'add' or 'remove'")

    sb.from_("email_contacts").update({"tags": new_tags}).eq("id", contact_id).execute()

    # Fire tag triggers for newly added tags
    if added_tags:
        contact_res = sb.from_("email_contacts").select("clinic_id").eq("id", contact_id).execute()
        if contact_res.data:
            clinic_id = contact_res.data[0]["clinic_id"]
            for tag in added_tags:
                await handle_tag_added(contact_id, clinic_id, tag)

    return {"contact_id": contact_id, "tags": new_tags}
