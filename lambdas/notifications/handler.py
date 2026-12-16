"""Scheduled email notifications (see resolve_core.notifications).

EventBridge invokes this with {"job": "digest"} (Mondays 00:00 UTC, 08:00
Perth) and {"job": "deadlines"} (daily 00:30 UTC). Each job is skipped
when switched off in Configuration > Email notifications.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Dict

import boto3

from resolve_core import notifications as nt

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_dynamodb = boto3.resource("dynamodb")
_sns = boto3.client("sns")
_CAMPAIGNS = os.environ.get("CAMPAIGNS_TABLE", "compass-campaigns")
_STATS = os.environ.get("STATS_TABLE", "")
_CONFIG = os.environ.get("CONFIG_TABLE", "compass-config")
_RESOURCES = os.environ.get("RESOURCES_TABLE", "")
_TOPIC = os.environ.get("NOTIFICATIONS_TOPIC_ARN", "")
_URL = os.environ.get("DASHBOARD_URL", "")


def _tables():
    return (_dynamodb.Table(_CAMPAIGNS), _dynamodb.Table(_STATS) if _STATS else None,
            _dynamodb.Table(_CONFIG), _dynamodb.Table(_RESOURCES) if _RESOURCES else None)


def run_digest(now=None) -> Dict[str, Any]:
    campaigns, stats, config, resources = _tables()
    now = now or nt.now_utc()
    if not nt.load_settings(config)["digestEnabled"]:
        return {"status": "skipped", "reason": "digest_disabled"}
    snap = nt.gather(campaigns, stats, config, now)
    subject, text, counts = nt.build_digest(snap, now, _URL, nt.routing_gaps(resources, snap))
    nt.publish(_sns, _TOPIC, subject, text)
    return {"status": "sent", **counts}


def run_deadlines(now=None) -> Dict[str, Any]:
    campaigns, stats, config, _ = _tables()
    now = now or nt.now_utc()
    settings = nt.load_settings(config)
    if not settings["deadlineAlertsEnabled"]:
        return {"status": "skipped", "reason": "deadline_alerts_disabled"}
    rows = nt.due_alerts(nt.gather(campaigns, stats, config, now), now, settings["deadlineDays"])
    if not rows:
        return {"status": "nothing_due"}
    subject, text = nt.build_deadline_alert(rows, now, _URL)
    nt.publish(_sns, _TOPIC, subject, text)
    # Mark only after the email went out, so a failed send is retried tomorrow.
    return {"status": "sent", "campaigns": len(rows), "marked": nt.mark_alerted(campaigns, rows)}


def lambda_handler(event, context):
    job = (event or {}).get("job")
    if not _TOPIC:
        logger.error("NOTIFICATIONS_TOPIC_ARN not set")
        return {"status": "failed", "reason": "no_topic"}
    if job == "digest":
        result = run_digest()
    elif job == "deadlines":
        result = run_deadlines()
    else:
        return {"status": "failed", "reason": "unknown_job"}
    logger.info("Notifications %s — %s", job, result)
    return result
