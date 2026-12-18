"""CORS allows only the dashboard's origins (router echo + synthesized stack)."""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lambdas/shared/python"))
sys.path.insert(0, os.path.join(ROOT, "lambdas/api"))

PRIMARY, OTHER = "https://healthcompass.example.org", "https://compass.example.org"


def load_handler(monkeypatch, origins):
    for k, v in {"AWS_DEFAULT_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "t", "AWS_SECRET_ACCESS_KEY": "t",
                 "CORS_ALLOW_ORIGIN": origins}.items():
        monkeypatch.setenv(k, v)
    spec = importlib.util.spec_from_file_location("dashboard_handlers", os.path.join(ROOT, "lambdas/api/dashboard_handlers.py"))
    dh = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "dashboard_handlers", dh)
    spec.loader.exec_module(dh)
    spec2 = importlib.util.spec_from_file_location("api_handler_cors_t", os.path.join(ROOT, "lambdas/api/handler.py"))
    h = importlib.util.module_from_spec(spec2)
    spec2.loader.exec_module(h)
    monkeypatch.setitem(h._ROUTES, ("GET", "/api/ping"),
                        lambda e, c: {"statusCode": 200, "headers": {"Access-Control-Allow-Origin": origins}, "body": "{}"})
    return h


def call(h, origin=None, path="/api/ping", groups="Viewers"):
    headers = {"origin": origin} if origin else {}
    return h.lambda_handler({"httpMethod": "GET", "resource": path, "headers": headers,
                             "requestContext": {"authorizer": {"userId": "u", "groups": groups}}}, None)


def test_echoes_listed_origins_only(monkeypatch):
    h = load_handler(monkeypatch, f"{PRIMARY},{OTHER}")
    for origin, want in ((PRIMARY, PRIMARY), (OTHER, OTHER), ("https://evil.example.com", PRIMARY), (None, PRIMARY)):
        out = call(h, origin)
        assert out["headers"]["Access-Control-Allow-Origin"] == want, origin
        assert out["headers"]["Vary"] == "Origin"


def test_applies_to_errors_rbac_and_unknown_routes(monkeypatch):
    h = load_handler(monkeypatch, f"{PRIMARY},{OTHER}")
    assert call(h, OTHER, path="/api/nope")["headers"]["Access-Control-Allow-Origin"] == OTHER          # 501
    denied = call(h, OTHER, groups="")                                                                  # 403
    assert denied["statusCode"] == 403 and denied["headers"]["Access-Control-Allow-Origin"] == OTHER
    monkeypatch.setitem(h._ROUTES, ("GET", "/api/boom"), lambda e, c: 1 / 0)
    boom = call(h, OTHER, path="/api/boom")                                                             # 500
    assert boom["statusCode"] == 500 and boom["headers"]["Access-Control-Allow-Origin"] == OTHER


def test_header_name_case_and_star(monkeypatch):
    h = load_handler(monkeypatch, f"{PRIMARY},{OTHER}")
    out = h.lambda_handler({"httpMethod": "GET", "resource": "/api/ping", "headers": {"Origin": OTHER},
                            "requestContext": {"authorizer": {"userId": "u", "groups": "Viewers"}}}, None)
    assert out["headers"]["Access-Control-Allow-Origin"] == OTHER
    star = load_handler(monkeypatch, "*")
    assert call(star, "https://anything.example")["headers"]["Access-Control-Allow-Origin"] == "*"


# ---------------------------------------------------------------- stack

def synth(context):
    pytest.importorskip("aws_cdk")
    dist = os.path.join(ROOT, "dashboard", "dist")
    created = not os.path.isdir(dist)
    if created:
        os.makedirs(dist)
        open(os.path.join(dist, "index.html"), "w").write("test")
    out = tempfile.mkdtemp()
    try:
        env = {**os.environ, "CDK_OUTDIR": out, "CDK_CONTEXT_JSON": json.dumps(
            {"account": "123456789012", "ops_alert_email": "ci@example.com", **context})}
        subprocess.run([sys.executable, "app.py"], cwd=ROOT, env=env, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300)
        return json.load(open(os.path.join(out, "CompassApi.template.json")))
    finally:
        shutil.rmtree(out, ignore_errors=True)
        if created:
            shutil.rmtree(dist, ignore_errors=True)


def _api_env(t):
    return next(r["Properties"]["Environment"]["Variables"] for r in t["Resources"].values()
                if r["Type"] == "AWS::Lambda::Function" and r["Properties"].get("FunctionName") == "compass-api")


@pytest.fixture(scope="module")
def custom_domain_template():
    return synth({"domain_names": "healthcompass.example.org,compass.example.org",
                  "certificate_arn": "arn:aws:acm:us-east-1:123456789012:certificate/12345678-1234-1234-1234-123456789012"})


def test_stack_defaults_to_dashboard_origins(custom_domain_template):
    t = custom_domain_template
    env = json.dumps(_api_env(t)["CORS_ALLOW_ORIGIN"])
    assert PRIMARY in env and OTHER in env and "*" not in env
    preflight = json.dumps([r for r in t["Resources"].values() if r["Type"] == "AWS::ApiGateway::Method"
                            and r["Properties"].get("HttpMethod") == "OPTIONS"][0])
    assert PRIMARY in preflight and OTHER in preflight and "'*'" not in preflight
    gw = [r["Properties"] for r in t["Resources"].values() if r["Type"] == "AWS::ApiGateway::GatewayResponse"]
    assert gw and all(p["ResponseParameters"]["gatewayresponse.header.Access-Control-Allow-Origin"]
                      == "method.request.header.Origin" for p in gw)
    assert PRIMARY in json.dumps([r for r in t["Resources"].values() if r["Type"] == "AWS::WAFv2::WebACL"])


def test_context_override_still_works():
    t = synth({"cors_allow_origin": "*"})
    assert _api_env(t)["CORS_ALLOW_ORIGIN"] == "*"
    gw = [r["Properties"] for r in t["Resources"].values() if r["Type"] == "AWS::ApiGateway::GatewayResponse"]
    assert all(p["ResponseParameters"]["gatewayresponse.header.Access-Control-Allow-Origin"] == "'*'" for p in gw)
