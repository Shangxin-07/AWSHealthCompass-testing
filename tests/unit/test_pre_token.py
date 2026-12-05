"""Entra role claim -> Compass groups (Cognito pre-token-generation trigger)."""
import importlib.util
import json
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
spec = importlib.util.spec_from_file_location("pre_token", os.path.join(ROOT, "lambdas/pre_token/handler.py"))
pt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pt)

IDENT = json.dumps([{"providerName": "Entra", "providerType": "SAML", "userId": "abc"}])


def _event(attrs):
    return {"userName": "Entra_abc", "triggerSource": "TokenGeneration_HostedAuth",
            "request": {"userAttributes": attrs, "groupConfiguration": {"groupsToOverride": []}},
            "response": {"claimsOverrideDetails": None}}


@pytest.mark.parametrize("raw,groups", [
    ("Compass.Admin", ["Admins"]),
    ("[Compass.Viewer]", ["Viewers"]),
    ("[Compass.Viewer, Compass.Admin]", ["Admins", "Viewers"]),
    ("compass.viewer,Other.Role", ["Viewers"]),
])
def test_roles_map_to_groups(raw, groups):
    out = pt.lambda_handler(_event({"identities": IDENT, "email": "a@curtin.edu.au", "custom:entra_roles": raw}), None)
    d = out["response"]["claimsOverrideDetails"]
    assert d["groupOverrideDetails"]["groupsToOverride"] == groups
    assert "custom:entra_roles" in d["claimsToSuppress"]


@pytest.mark.parametrize("raw", [None, "", "[Other.Role]"])
def test_federated_user_without_role_is_refused(raw):
    attrs = {"identities": IDENT, "email": "a@curtin.edu.au"}
    if raw is not None:
        attrs["custom:entra_roles"] = raw
    with pytest.raises(Exception, match="Compass role"):
        pt.lambda_handler(_event(attrs), None)


def test_password_users_untouched():
    ev = _event({"email": "a@b"})
    out = pt.lambda_handler(ev, None)
    assert out["response"]["claimsOverrideDetails"] is None


@pytest.mark.parametrize("email", [None, "", "not-an-address"])
def test_federated_user_without_email_or_upn_is_refused(email):
    attrs = {"identities": IDENT, "custom:entra_roles": "Compass.Admin"}
    if email is not None:
        attrs["email"] = email
    with pytest.raises(Exception, match="email address or UPN"):
        pt.lambda_handler(_event(attrs), None)


def test_upn_as_email_is_accepted():
    out = pt.lambda_handler(_event({"identities": IDENT, "email": "pa-12345@curtin.edu.au",
                                    "custom:entra_roles": "Compass.Admin"}), None)
    assert out["response"]["claimsOverrideDetails"]["groupOverrideDetails"]["groupsToOverride"] == ["Admins"]
