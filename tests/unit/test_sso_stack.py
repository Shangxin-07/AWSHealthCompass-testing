"""-c saml_metadata_url wires Entra SAML sign-in into Cognito and the dashboard config."""
import json
import subprocess

import pytest

pytest.importorskip("aws_cdk")
from test_custom_domain import CTX, CERT  # noqa: E402
from test_event_capture_modes import _synth  # noqa: E402

META = ("https://login.microsoftonline.com/5a740cd7-5768-4d09-ae13-f706b09fa22c/"
        "federationmetadata/2007-06/federationmetadata.xml?appid=ecf9b01f-f03e-419b-b1b4-3777c3049dff")
SSO = {**CTX, "domain_names": "healthcompass.curtin.edu.au,compass.curtin.edu.au", "certificate_arn": CERT,
       "cognito_domain_prefix": "healthcompass-curtin", "saml_metadata_url": META}


def _of(t, typ, stack="CompassApi"):
    return [r["Properties"] for r in t[stack]["Resources"].values() if r["Type"] == typ]


def test_saml_provider_client_trigger_and_config():
    t, _ = _synth(SSO)
    [idp] = _of(t, "AWS::Cognito::UserPoolIdentityProvider")
    assert idp["ProviderName"] == "Entra" and idp["ProviderType"] == "SAML"
    assert idp["ProviderDetails"]["MetadataURL"] == META
    assert idp["AttributeMapping"]["custom:entra_roles"].endswith("/claims/role")
    assert idp["AttributeMapping"]["email"].endswith("/claims/emailaddress")

    [pool] = _of(t, "AWS::Cognito::UserPool")
    assert any(a["Name"] == "entra_roles" and a["Mutable"] for a in pool["Schema"])
    assert "PreTokenGeneration" in pool["LambdaConfig"]

    [client] = _of(t, "AWS::Cognito::UserPoolClient")
    assert client["AllowedOAuthFlows"] == ["code"]
    assert set(client["AllowedOAuthScopes"]) == {"openid", "email", "profile"}
    cbs = json.dumps(client["CallbackURLs"])
    assert "https://healthcompass.curtin.edu.au/auth/callback" in cbs
    assert "https://compass.curtin.edu.au/auth/callback" in cbs
    assert "COGNITO" in client["SupportedIdentityProviders"] and "Entra" in client["SupportedIdentityProviders"]
    assert "ALLOW_USER_SRP_AUTH" in client["ExplicitAuthFlows"]   # passwords still work



def test_without_saml_no_provider_no_custom_attribute():
    t, _ = _synth({**SSO, "saml_metadata_url": ""})
    assert not _of(t, "AWS::Cognito::UserPoolIdentityProvider")
    [pool] = _of(t, "AWS::Cognito::UserPool")
    assert "Schema" not in pool and "LambdaConfig" not in pool
    assert _of(t, "AWS::Cognito::UserPoolDomain")           # domain alone still created


@pytest.mark.parametrize("drop", ["cognito_domain_prefix", "domain_names"])
def test_saml_needs_domain_and_hostnames(drop):
    ctx = {k: v for k, v in SSO.items() if k != drop and not (drop == "domain_names" and k == "certificate_arn")}
    with pytest.raises(subprocess.CalledProcessError):
        _synth(ctx)
