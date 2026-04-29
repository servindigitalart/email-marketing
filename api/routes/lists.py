from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from typing import Optional
from core.database import get_supabase
import structlog

router = APIRouter(prefix="/lists", tags=["lists"])
logger = structlog.get_logger()


class ListCreate(BaseModel):
    clinic_id: str
    name: str
    description: Optional[str] = None


class ListUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None


class ListContactsBody(BaseModel):
    contact_ids: list[str]


@router.get("")
async def list_email_lists(clinic_id: str = None):
    """Returns all lists for clinic with contact_count."""
    sb = get_supabase()
    query = sb.from_("email_lists").select("*").order("created_at", desc=True)

    if clinic_id:
        query = query.eq("clinic_id", clinic_id)

    result = query.execute()
    return result.data or []


@router.post("")
async def create_list(data: ListCreate):
    """Create a new email list."""
    sb = get_supabase()
    payload = data.model_dump()
    payload["contact_count"] = 0

    result = sb.from_("email_lists").insert(payload).execute()
    if not result.data:
        raise HTTPException(status_code=500, detail="Failed to create list")

    logger.info("list_created", list_id=result.data[0]["id"], name=data.name)
    return result.data[0]


@router.get("/{list_id}")
async def get_list(list_id: str):
    """Returns list + first 10 contacts."""
    sb = get_supabase()
    result = sb.from_("email_lists").select("*").eq("id", list_id).execute()

    if not result.data:
        raise HTTPException(status_code=404, detail="List not found")

    list_data = result.data[0]

    # Fetch first 10 contacts in this list
    contacts_result = (
        sb.from_("email_list_memberships")
        .select("contact_id, email_contacts(*)")
        .eq("list_id", list_id)
        .limit(10)
        .execute()
    )
    list_data["contacts"] = [
        row.get("email_contacts", row)
        for row in (contacts_result.data or [])
    ]

    return list_data


@router.put("/{list_id}")
async def update_list(list_id: str, updates: ListUpdate):
    """Update list name, description, or filter_rules."""
    sb = get_supabase()
    data = {k: v for k, v in updates.model_dump().items() if v is not None}
    if not data:
        raise HTTPException(status_code=400, detail="No fields to update")

    result = sb.from_("email_lists").update(data).eq("id", list_id).execute()
    if not result.data:
        raise HTTPException(status_code=404, detail="List not found")

    return result.data[0]


@router.delete("/{list_id}")
async def delete_list(list_id: str):
    """Delete list and its contact memberships."""
    sb = get_supabase()

    # Remove memberships first
    sb.from_("email_list_memberships").delete().eq("list_id", list_id).execute()

    result = sb.from_("email_lists").delete().eq("id", list_id).execute()
    if not result.data:
        raise HTTPException(status_code=404, detail="List not found")

    logger.info("list_deleted", list_id=list_id)
    return {"deleted": True, "list_id": list_id}


@router.post("/{list_id}/contacts")
async def add_contacts_to_list(list_id: str, body: ListContactsBody):
    """Bulk add contacts to a list."""
    sb = get_supabase()

    # Verify list exists
    list_result = sb.from_("email_lists").select("id").eq("id", list_id).execute()
    if not list_result.data:
        raise HTTPException(status_code=404, detail="List not found")

    records = [{"list_id": list_id, "contact_id": cid} for cid in body.contact_ids]

    # Use upsert to avoid duplicate errors
    sb.from_("email_list_memberships").upsert(
        records, on_conflict="list_id,contact_id"
    ).execute()

    # Update contact_count
    count_result = (
        sb.from_("email_list_memberships")
        .select("id", count="exact")
        .eq("list_id", list_id)
        .execute()
    )
    new_count = count_result.count or 0
    sb.from_("email_lists").update({"contact_count": new_count}).eq("id", list_id).execute()

    logger.info("contacts_added_to_list", list_id=list_id, added=len(body.contact_ids), total=new_count)
    return {"added": len(body.contact_ids), "total": new_count}


@router.get("/{list_id}/contacts")
async def get_list_contacts(
    list_id: str,
    limit: int = Query(default=50, le=200),
    offset: int = 0,
):
    """Get contacts in a list with pagination."""
    sb = get_supabase()
    result = (
        sb.from_("email_list_memberships")
        .select("contact_id, email_contacts(*)", count="exact")
        .eq("list_id", list_id)
        .range(offset, offset + limit - 1)
        .execute()
    )

    contacts = [row.get("email_contacts", row) for row in (result.data or [])]
    return {"contacts": contacts, "total": result.count or len(contacts)}


@router.delete("/{list_id}/contacts/{contact_id}")
async def remove_contact_from_list(list_id: str, contact_id: str):
    """Remove a single contact from a list and update count."""
    sb = get_supabase()

    sb.from_("email_list_memberships").delete().eq(
        "list_id", list_id
    ).eq("contact_id", contact_id).execute()

    # Update contact_count
    count_result = (
        sb.from_("email_list_memberships")
        .select("id", count="exact")
        .eq("list_id", list_id)
        .execute()
    )
    new_count = count_result.count or 0
    sb.from_("email_lists").update({"contact_count": new_count}).eq("id", list_id).execute()

    return {"removed": True, "total": new_count}


@router.post("/{list_id}/sync")
async def sync_dynamic_list(list_id: str):
    """
    For dynamic lists: re-evaluate filter_rules against email_contacts.
    filter_rules example: {"source": "chatbot", "tags": ["botox"]}
    """
    sb = get_supabase()

    # Fetch list
    list_result = sb.from_("email_lists").select("*").eq("id", list_id).execute()
    if not list_result.data:
        raise HTTPException(status_code=404, detail="List not found")

    list_data = list_result.data[0]
    if list_data.get("type") != "dynamic":
        raise HTTPException(status_code=400, detail="Only dynamic lists can be synced")

    filter_rules = list_data.get("filter_rules") or {}
    clinic_id = list_data["clinic_id"]

    # Build query to find matching contacts
    query = (
        sb.from_("email_contacts")
        .select("id")
        .eq("clinic_id", clinic_id)
        .eq("status", "subscribed")
    )

    if "source" in filter_rules:
        query = query.eq("source", filter_rules["source"])
    if "tags" in filter_rules and filter_rules["tags"]:
        query = query.contains("tags", filter_rules["tags"])

    matching = query.execute()
    matching_ids = {row["id"] for row in (matching.data or [])}

    # Get current list members
    current = (
        sb.from_("email_list_memberships")
        .select("contact_id")
        .eq("list_id", list_id)
        .execute()
    )
    current_ids = {row["contact_id"] for row in (current.data or [])}

    # Add new matches
    to_add = matching_ids - current_ids
    if to_add:
        records = [{"list_id": list_id, "contact_id": cid} for cid in to_add]
        sb.from_("email_list_memberships").insert(records).execute()

    # Remove non-matches
    to_remove = current_ids - matching_ids
    for cid in to_remove:
        sb.from_("email_list_memberships").delete().eq(
            "list_id", list_id
        ).eq("contact_id", cid).execute()

    # Update count
    new_count = len(matching_ids)
    sb.from_("email_lists").update({"contact_count": new_count}).eq("id", list_id).execute()

    logger.info("dynamic_list_synced", list_id=list_id, added=len(to_add),
                removed=len(to_remove), total=new_count)
    return {"added": len(to_add), "removed": len(to_remove), "total": new_count}
