"""Audit page: GET /api/audit?limit=&cursor=&since=YYYY-MM-DD&until=YYYY-MM-DD

Newest first, a page at a time. The first read copies what config items
already record (approvals, revocations, archives, settings changes) into
the trail, so it doesn't start empty. See resolve_core.audit.
"""
from __future__ import annotations

import logging
import os
import re
from decimal import Decimal

from botocore.exceptions import ClientError

try:
    from lambdas.api import dashboard_handlers as dh  # pragma: no cover
except ImportError:  # Lambda runtime layout
    import dashboard_handlers as dh

from resolve_core import audit

logger = logging.getLogger(__name__)

_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_CURSOR = re.compile(r"\d{4}-\d{2}-\d{2}[0-9T:.+Z-]{0,30}#[0-9a-f]{1,32}")
_MAX_LIMIT = 200


def _table():
    name = os.environ.get("AUDIT_TABLE", "")
    return dh._dynamodb.Table(name) if name else None


def _plain(v):
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, (list, set, tuple)):
        return [_plain(x) for x in v]
    return v


def _view(it: dict) -> dict:
    return {"id": it.get("sk", ""), "at": it.get("at", ""), "actor": it.get("actor", ""),
            "action": it.get("action", ""), "target": it.get("target", ""),
            "source": it.get("source", ""), "details": _plain(it.get("details") or {})}


def handle_audit_list(event, context):
    params = event.get("queryStringParameters") or {}
    try:
        limit = int(params.get("limit") or 50)
    except ValueError:
        return dh._error(400, "INVALID_PARAM", "limit must be a number.")
    limit = max(1, min(limit, _MAX_LIMIT))
    since, until, cursor = params.get("since") or None, params.get("until") or None, params.get("cursor") or None
    for name, value in (("since", since), ("until", until)):
        if value and not _DATE.fullmatch(value):
            return dh._error(400, "INVALID_PARAM", f"{name} must be a date (YYYY-MM-DD).")
    if cursor and not _CURSOR.fullmatch(cursor):
        return dh._error(400, "INVALID_PARAM", "cursor is not valid.")
    table = _table()
    if table is None:
        return dh._error(500, "SYS_CONFIG_ERROR", "Audit table not configured.")
    try:
        audit.seed_once(table, dh._config_table(), dh._now_iso())
    except ClientError:
        logger.exception("Audit seed failed")   # still show what's there
    try:
        items, nxt = audit.query(table, limit=limit, cursor=cursor, since=since, until=until)
    except ClientError:
        logger.exception("Failed to read the audit trail")
        return dh._error(500, "SYS_INTERNAL_ERROR", "Failed to read the audit trail.")
    return dh._success(200, {"entries": [_view(i) for i in items], "nextCursor": nxt})
