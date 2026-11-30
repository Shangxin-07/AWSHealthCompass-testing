"""ServiceNow ticket field defaults (Configuration → ServiceNow ticket fields).

Stored as the SNOW_TICKET_DEFAULTS ConfigTable item and applied to every
incident Compass creates. Choice fields hold ServiceNow's *internal* values
(which at Curtin match the labels, e.g. "Cloud & Hosting"); reference fields
hold sys_ids, with the display name kept alongside for the UI.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

PK = "SNOW_TICKET_DEFAULTS"

# API name -> ServiceNow incident field
CHOICE_FIELDS = {"channel": "contact_type", "category": "category", "subcategory": "subcategory"}
REFERENCE_FIELDS = {"service": "business_service", "caller": "caller_id"}
_SYS_ID = re.compile(r"^[a-f0-9]{32}$")
_CHOICE = re.compile(r"^[\w &()/.,'+-]{1,80}$")
LEVELS = (1, 2, 3)

# Matches what Curtin's existing AWS incidents use; offered as suggestions.
SUGGESTED = {"channel": "Event", "category": "Cloud & Hosting", "subcategory": "AWS"}


def validate(body: Any) -> Tuple[Optional[dict], List[str]]:
    """Request body -> (stored item fields, errors)."""
    if not isinstance(body, dict):
        return None, ["Request body must be a JSON object."]
    errors: List[str] = []
    item: Dict[str, Any] = {}
    for key in CHOICE_FIELDS:
        v = body.get(key)
        if v in (None, ""):
            continue
        if not isinstance(v, str) or not _CHOICE.match(v.strip()):
            errors.append(f"{key} must be up to 80 letters, numbers, spaces or & ( ) / . , ' + -")
        else:
            item[key] = v.strip()
    for key in REFERENCE_FIELDS:
        v = body.get(key)
        if v in (None, ""):
            continue
        if not isinstance(v, dict) or not isinstance(v.get("sysId"), str) or not _SYS_ID.match(v["sysId"]):
            errors.append(f"{key} must be {{sysId: <32 hex>, name}}")
        else:
            item[key] = {"sysId": v["sysId"], "name": str(v.get("name") or "")[:200]}
    for key in ("impact", "urgency"):
        v = body.get(key, 2)
        if v not in LEVELS:
            errors.append(f"{key} must be 1, 2 or 3")
        else:
            item[key] = v
    return (None if errors else item), errors


def to_view(item: Optional[dict]) -> dict:
    item = item or {}
    out = {k: item.get(k, "") for k in CHOICE_FIELDS}
    out.update({k: item.get(k) or None for k in REFERENCE_FIELDS})
    out.update({k: int(item.get(k, 2)) for k in ("impact", "urgency")})
    out.update({"configured": bool(item), "updatedBy": item.get("updated_by"),
                "updatedAt": item.get("updated_at"), "suggested": SUGGESTED})
    return out


def incident_fields(item: Optional[dict]) -> Dict[str, str]:
    """ServiceNow incident fields to set from the stored defaults."""
    if not item:
        return {}
    out = {CHOICE_FIELDS[k]: item[k] for k in CHOICE_FIELDS if item.get(k)}
    for k, field in REFERENCE_FIELDS.items():
        ref = item.get(k)
        if isinstance(ref, dict) and ref.get("sysId"):
            out[field] = ref["sysId"]
    return out


def levels(item: Optional[dict]) -> Tuple[int, int]:
    """(impact, urgency), defaulting to 2/2 (Medium)."""
    item = item or {}
    return int(item.get("impact", 2)), int(item.get("urgency", 2))
