"""ServiceNow ticket field defaults and lookups.

GET  /api/config/servicenow/ticket-defaults
POST /api/config/servicenow/ticket-defaults   (Admins)
GET  /api/config/servicenow/lookup?type=service|user&q=<text>
"""
from __future__ import annotations

import logging

from botocore.exceptions import ClientError

try:
    from lambdas.api import dashboard_handlers as dh  # pragma: no cover
    from lambdas.api import routing_handlers as rh  # pragma: no cover
except ImportError:  # Lambda runtime layout
    import dashboard_handlers as dh
    import routing_handlers as rh

from resolve_core import snow_ticket_defaults as std
from resolve_core.itsm_client import ITSMAPIError

logger = logging.getLogger(__name__)


def _actor(event: dict) -> str:
    auth = (event.get("requestContext") or {}).get("authorizer") or {}
    return str(auth.get("userId") or auth.get("principalId") or "unknown")[:256]


def handle_ticket_defaults_get(event, context):
    try:
        item = dh._config_table().get_item(Key={"pk": std.PK}).get("Item")
    except ClientError:
        logger.exception("Failed to read ServiceNow ticket defaults")
        return dh._error(500, "SYS_INTERNAL_ERROR", "Failed to read ServiceNow ticket fields.")
    return dh._success(200, std.to_view(item))


def handle_ticket_defaults_save(event, context):
    fields, errors = std.validate(dh._parse_body(event))
    if errors:
        return dh._error(400, "INVALID_PARAM", "; ".join(errors))
    item = {"pk": std.PK, **fields, "updated_by": _actor(event), "updated_at": dh._now_iso()}
    try:
        dh._config_table().put_item(Item=item)
    except ClientError:
        logger.exception("Failed to save ServiceNow ticket defaults")
        return dh._error(500, "SYS_INTERNAL_ERROR", "Failed to save ServiceNow ticket fields.")
    logger.info("ServiceNow ticket fields saved — by=%s fields=%s", item["updated_by"], sorted(fields))
    return dh._success(200, std.to_view(item))


def handle_lookup(event, context):
    params = event.get("queryStringParameters") or {}
    kind, text = params.get("type"), params.get("q") or ""
    if kind not in ("service", "user"):
        return dh._error(400, "INVALID_PARAM", "type must be service or user.")
    client = rh._get_snow_client_or_none()
    if client is None:
        return dh._error(409, "CFG_SNOW_NOT_CONFIGURED", "Connect and validate ServiceNow first.")
    try:
        results = client.lookup(kind, text)
    except ITSMAPIError as exc:
        logger.warning("ServiceNow lookup failed — type=%s status=%s", kind, getattr(exc, "status_code", ""))
        return dh._error(502, "SNOW_LOOKUP_FAILED",
                         "ServiceNow lookup failed. Check the integration user can read this table.")
    except Exception:
        logger.exception("ServiceNow lookup failed — type=%s", kind)
        return dh._error(502, "SNOW_LOOKUP_FAILED", "ServiceNow lookup failed.")
    return dh._success(200, {"results": results})
