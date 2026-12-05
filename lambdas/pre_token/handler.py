"""Cognito pre-token-generation trigger: Entra app roles -> Compass groups.

Federated (SAML) users get their Compass group from the Entra role claim on
every sign-in and token refresh, so Entra stays the source of truth: a role
removed in Entra is gone from Compass at the next refresh (within an hour).

    Compass.Admin  -> Admins
    Compass.Viewer -> Viewers

A federated user with neither role is refused (Entra "assignment required"
should stop them first), and so is one whose token carries no email/UPN:
Compass identifies people by it (dashboard header, API audit fields), and
without it the account would show up as an opaque Cognito ID. Password (native Cognito) users are left untouched:
their groups come from Cognito group membership as before.
"""
import json
import logging
import os
import re

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

ROLE_ATTR = "custom:entra_roles"
ROLE_GROUPS = {"compass.admin": "Admins", "compass.viewer": "Viewers"}


def parse_roles(raw) -> list:
    """Cognito stores a multi-valued SAML attribute as "[a, b]" or "a,b"."""
    if not raw:
        return []
    return [r for r in re.split(r"[\[\],\s]+", str(raw)) if r]


def groups_for(roles) -> list:
    groups = {ROLE_GROUPS[r.lower()] for r in roles if r.lower() in ROLE_GROUPS}
    # Admins first: it's the higher-privilege group the dashboard checks.
    return sorted(groups, key=lambda g: g != "Admins")


def _is_federated(attrs: dict) -> bool:
    return bool(attrs.get("identities"))


def _provider(attrs: dict) -> str:
    try:
        return json.loads(attrs["identities"])[0].get("providerName", "")
    except (ValueError, KeyError, IndexError, TypeError):
        return ""


def lambda_handler(event, _context):
    attrs = event.get("request", {}).get("userAttributes", {}) or {}
    if not _is_federated(attrs):
        return event
    if "@" not in (attrs.get("email") or ""):
        logger.warning("Federated sign-in refused: no email/UPN claim user=%s provider=%s",
                       event.get("userName"), _provider(attrs))
        raise Exception("Your Entra ID sign-in didn't include an email address or UPN. "
                        "Ask the identity team to check the Compass app's claims.")
    roles = parse_roles(attrs.get(ROLE_ATTR))
    groups = groups_for(roles)
    provider = _provider(attrs)
    if not groups:
        logger.warning("Federated sign-in refused: no Compass role user=%s provider=%s roles=%s",
                       event.get("userName"), provider, roles)
        raise Exception("You don't have a Compass role. Ask for Compass Admin or Compass Viewer in Entra ID.")
    event.setdefault("response", {})["claimsOverrideDetails"] = {
        "groupOverrideDetails": {"groupsToOverride": groups},
        "claimsToSuppress": [ROLE_ATTR],
    }
    logger.info("Federated sign-in user=%s provider=%s groups=%s trigger=%s",
                event.get("userName"), provider, groups, event.get("triggerSource"))
    return event
