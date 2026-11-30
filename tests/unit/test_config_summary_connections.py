"""GET /api/config/summary returns the non-secret connection fields Edit Connections pre-fills."""
import importlib.util
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lambdas/shared/python"))
sys.path.insert(0, os.path.join(ROOT, "lambdas/api"))
moto = pytest.importorskip("moto")
import boto3  # noqa: E402

SECRET_ARN = "arn:aws:secretsmanager:us-east-1:111111111111:secret:compass/servicenow-credentials-AbCdEf"


@pytest.fixture()
def dh(monkeypatch):
    for k, v in {"AWS_DEFAULT_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "t", "AWS_SECRET_ACCESS_KEY": "t"}.items():
        monkeypatch.setenv(k, v)
    with moto.mock_aws():
        r = boto3.resource("dynamodb", region_name="us-east-1")
        for name, keys in (("compass-config", ("pk",)), ("compass-campaigns", ("campaignId",)),
                           ("compass-resources", ("campaignId", "trackingKey"))):
            ks = [{"AttributeName": keys[0], "KeyType": "HASH"}] + \
                 ([{"AttributeName": keys[1], "KeyType": "RANGE"}] if len(keys) > 1 else [])
            r.create_table(TableName=name, BillingMode="PAY_PER_REQUEST", KeySchema=ks,
                           AttributeDefinitions=[{"AttributeName": k, "AttributeType": "S"} for k in keys])
        cfg = r.Table("compass-config")
        cfg.put_item(Item={"pk": "SNOW_CONNECTION", "instance_url": "https://x.service-now.com", "client_id": "cid-1",
                           "username": "aws_health_integration", "validated": True, "validated_user": "AWS Health Integration",
                           "secret_arn": SECRET_ARN, "record_type": "incident"})
        cfg.put_item(Item={"pk": "JIRA_CONNECTION", "jira_base_url": "https://x.atlassian.net", "jira_email": "bot@example.org",
                           "validated": True, "validated_user": "Bot", "jira_secret_arn": "arn:jira-secret"})
        spec = importlib.util.spec_from_file_location("dashboard_handlers", os.path.join(ROOT, "lambdas/api/dashboard_handlers.py"))
        m = importlib.util.module_from_spec(spec)
        sys.modules["dashboard_handlers"] = m
        spec.loader.exec_module(m)
        yield m
        sys.modules.pop("dashboard_handlers", None)


def test_summary_includes_prefill_fields_but_no_secrets(dh):
    out = dh.handle_config_summary({}, None)
    assert out["statusCode"] == 200
    b = json.loads(out["body"])
    assert b["servicenow"]["clientId"] == "cid-1"
    assert b["servicenow"]["username"] == "aws_health_integration"
    assert b["servicenow"]["validatedUser"] == "AWS Health Integration"
    assert b["servicenow"]["credentialsConfigured"] is True
    assert b["jira"]["email"] == "bot@example.org" and b["jira"]["validatedUser"] == "Bot"
    assert "secret" not in out["body"].lower().replace("credentialsconfigured", "")
