"""-c domain_names / certificate_arn put custom hostnames on the dashboard."""
import json
import subprocess
import sys

import pytest

pytest.importorskip("aws_cdk")
from test_event_capture_modes import ROOT, _synth  # noqa: E402

CERT = "arn:aws:acm:us-east-1:123456789012:certificate/ec5953b1-1ca6-4938-8a19-548a83db896b"
ACL = ("arn:aws:wafv2:us-east-1:123456789012:global/webacl/"
       "FMManagedWebACLV2-cloudfront-prod-standard-block-1795574356011/593dac60-cb1a-4475-9407-89fea2c6382f")
CTX = {"primary_region": "ap-southeast-2", "event_capture": "regional",
       "capture_regions": "ap-southeast-2", "cloudfront_web_acl_arn": ACL}


def _dist(templates):
    [d] = [r for r in templates["CompassCore"]["Resources"].values()
           if r["Type"] == "AWS::CloudFront::Distribution"]
    return d["Properties"]["DistributionConfig"]


def _invite(templates):
    [p] = [r for r in templates["CompassApi"]["Resources"].values() if r["Type"] == "AWS::Cognito::UserPool"]
    return json.dumps(p["Properties"]["AdminCreateUserConfig"]["InviteMessageTemplate"])


def test_custom_hostnames_certificate_and_invite_link():
    t, _ = _synth({**CTX, "domain_names": "HealthCompass.curtin.edu.au, compass.curtin.edu.au",
                   "certificate_arn": CERT})
    d = _dist(t)
    assert d["Aliases"] == ["healthcompass.curtin.edu.au", "compass.curtin.edu.au"]
    assert d["ViewerCertificate"]["AcmCertificateArn"] == CERT
    assert d["ViewerCertificate"]["SslSupportMethod"] == "sni-only"
    assert d["WebACLId"] == ACL        # org (Firewall Manager) ACL kept attached
    assert "https://healthcompass.curtin.edu.au" in _invite(t)
    outs = t["CompassCore"]["Outputs"]
    assert outs["DashboardUrl"]["Value"] == "https://healthcompass.curtin.edu.au"


def test_without_custom_domain_uses_cloudfront_address():
    t, _ = _synth(CTX)
    d = _dist(t)
    assert "Aliases" not in d and "AcmCertificateArn" not in json.dumps(d)
    assert "DomainName" in _invite(t)  # Fn::GetAtt on the distribution


@pytest.mark.parametrize("extra", [
    {"domain_names": "healthcompass.curtin.edu.au"},                       # no certificate
    {"certificate_arn": CERT},                                            # no names
    {"domain_names": "healthcompass.curtin.edu.au",
     "certificate_arn": CERT.replace("us-east-1", "ap-southeast-2")},      # wrong region
    {"domain_names": "not a host", "certificate_arn": CERT},
])
def test_invalid_custom_domain_context_fails_synth(extra):
    with pytest.raises(subprocess.CalledProcessError):
        _synth({**CTX, **extra})


def test_cognito_domain_prefix_creates_sign_in_domain():
    t, _ = _synth({**CTX, "cognito_domain_prefix": "healthcompass-curtin"})
    [d] = [r for r in t["CompassApi"]["Resources"].values() if r["Type"] == "AWS::Cognito::UserPoolDomain"]
    assert d["Properties"]["Domain"] == "healthcompass-curtin"
    assert "SamlReplyUrl" in t["CompassApi"]["Outputs"]
    t, _ = _synth(CTX)
    assert not [r for r in t["CompassApi"]["Resources"].values() if r["Type"] == "AWS::Cognito::UserPoolDomain"]


@pytest.mark.parametrize("bad", ["HealthCompass", "my-aws-login", "-x"])
def test_invalid_cognito_domain_prefix_fails_synth(bad):
    with pytest.raises(subprocess.CalledProcessError):
        _synth({**CTX, "cognito_domain_prefix": bad})
