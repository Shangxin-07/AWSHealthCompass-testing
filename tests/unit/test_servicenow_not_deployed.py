"""ServiceNow config endpoints when the CompassServiceNow stack isn't deployed."""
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

BODY = {"instanceUrl": "https://example.service-now.com", "clientId": "c", "clientSecret": "s",
        "username": "u", "password": "p"}


def _load(monkeypatch, secret_arn):
    for k, v in {"AWS_DEFAULT_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "t", "AWS_SECRET_ACCESS_KEY": "t"}.items():
        monkeypatch.setenv(k, v)
    if secret_arn:
        monkeypatch.setenv("SERVICENOW_SECRET_ARN", secret_arn)
    else:
        monkeypatch.delenv("SERVICENOW_SECRET_ARN", raising=False)
    spec = importlib.util.spec_from_file_location("snow_h_t", os.path.join(ROOT, "lambdas/api/servicenow_handlers.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.fixture()
def aws():
    with moto.mock_aws():
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName="compass-config", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}])
        yield


def test_test_and_save_explain_missing_stack(monkeypatch, aws):
    m = _load(monkeypatch, "")
    m._validate_snow_connection = lambda *a: pytest.fail("must not contact ServiceNow")
    out = m.handle_servicenow_test({"body": json.dumps(BODY)}, None)
    body = json.loads(out["body"])
    assert out["statusCode"] == 200 and body["valid"] is False
    assert "deploy_servicenow=true" in body["errors"][0]

    out = m.handle_servicenow_save({"body": json.dumps(BODY)}, None)
    assert out["statusCode"] == 409
    err = json.loads(out["body"])["error"]
    assert err["code"] == "SNOW_NOT_DEPLOYED" and "deploy_servicenow=true" in err["message"]


def test_test_still_validates_when_deployed(monkeypatch, aws):
    m = _load(monkeypatch, "arn:aws:secretsmanager:us-east-1:111111111111:secret:compass/servicenow-credentials-x")
    m._validate_snow_connection = lambda *a: {"valid": True, "display_name": "Integration"}
    body = json.loads(m.handle_servicenow_test({"body": json.dumps(BODY)}, None)["body"])
    assert body["valid"] is True and body["displayName"] == "Integration"
