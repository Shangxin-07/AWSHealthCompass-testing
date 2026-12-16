"""Email notifications: weekly digest, deadline alerts, settings and recipients (moto)."""
import importlib.util
import json
import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lambdas/shared/python"))
sys.path.insert(0, os.path.join(ROOT, "lambdas/api"))
moto = pytest.importorskip("moto")
import boto3  # noqa: E402

from resolve_core import notifications as nt  # noqa: E402

NOW = datetime(2026, 12, 14, 0, 30, tzinfo=timezone.utc)
A, B, GONE = "111111111111", "222222222222", "999999999999"
ADMIN = {"authorizer": {"userId": "admin@example.org", "groups": "Admins"}}
OPS = "ops-team@example.org"


def iso(days=0, hours=0):
    return (NOW + timedelta(days=days, hours=hours)).isoformat().replace("+00:00", "Z")


@pytest.fixture()
def aws(monkeypatch):
    for k, v in {"AWS_DEFAULT_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "t", "AWS_SECRET_ACCESS_KEY": "t",
                 "STATS_TABLE": "compass-campaign-stats"}.items():
        monkeypatch.setenv(k, v)
    with moto.mock_aws():
        r = boto3.resource("dynamodb", region_name="us-east-1")
        s = lambda n: {"AttributeName": n, "AttributeType": "S"}
        for name, keys in (("compass-config", ("pk",)), ("compass-campaigns", ("campaignId",)),
                           ("compass-resources", ("campaignId", "trackingKey")),
                           ("compass-campaign-stats", ("campaignId", "accountId"))):
            ks = [{"AttributeName": keys[0], "KeyType": "HASH"}] + \
                 ([{"AttributeName": keys[1], "KeyType": "RANGE"}] if len(keys) > 1 else [])
            r.create_table(TableName=name, BillingMode="PAY_PER_REQUEST", KeySchema=ks,
                           AttributeDefinitions=[s(k) for k in keys])
        topic = boto3.client("sns", region_name="us-east-1").create_topic(Name="compass-notifications")["TopicArn"]
        yield r, topic


def T(r, name):
    return r.Table(name)


def campaign(r, cid, *, deadline_days, accounts, code="AWS_ACM_RENEWAL_STATE_CHANGE", service="ACM",
             status="ACTIVE", dispatched=True, created=None, alerted=None):
    item = {"campaignId": cid, "service": service, "eventTypeCode": code,
            "eventTypeCategory": "scheduledChange", "status": status, "dispatched": dispatched,
            "startTime": iso(deadline_days, 1) if deadline_days is not None else "",
            "createdAt": created or iso(-30)}
    if alerted:
        item["deadlineAlerts"] = set(alerted)
    T(r, "compass-campaigns").put_item(Item=item)
    for acct, (total, resolved, unticketed) in accounts.items():
        T(r, "compass-campaign-stats").put_item(Item={
            "campaignId": cid, "accountId": acct, "total": total, "resolved": resolved,
            "pending": total - resolved, "t_none": unticketed, "t_none_res": 0})


def snap(r):
    return nt.gather(T(r, "compass-campaigns"), T(r, "compass-campaign-stats"), T(r, "compass-config"), NOW)


# ---------------------------------------------------------------- module

def test_display_name_turns_codes_into_words():
    assert nt.display_name({"service": "ACM", "eventTypeCode": "AWS_ACM_RENEWAL_STATE_CHANGE"}) == "Renewal state change"
    assert nt.display_name({"service": "EC2", "eventTypeCode": "AWS_EC2_INSTANCE_RETIREMENT_SCHEDULED"}) == \
        "Instance retirement scheduled"
    assert nt.display_name({"service": "RDS", "deprecatedVersion": "MySQL 5.7"}) == "RDS MySQL 5.7"


def test_days_left_rounds_up_and_goes_negative():
    assert nt.days_left(iso(3, 1), NOW) == 4
    assert nt.days_left(iso(3), NOW) == 3
    assert nt.days_left(iso(-2), NOW) == -2
    assert nt.days_left("", NOW) is None and nt.days_left("garbage", NOW) is None


def test_settings_defaults_validation_and_round_trip(aws):
    r, _ = aws
    cfg = T(r, "compass-config")
    assert nt.load_settings(cfg)["deadlineDays"] == [14, 3]
    assert nt.load_settings(cfg)["digestEnabled"] is True
    bad = [None, {}, {"digestEnabled": True, "deadlineAlertsEnabled": True, "deadlineDays": []},
           {"digestEnabled": True, "deadlineAlertsEnabled": True, "deadlineDays": [181]},
           {"digestEnabled": True, "deadlineAlertsEnabled": True, "deadlineDays": [True]},
           {"digestEnabled": "yes", "deadlineAlertsEnabled": True, "deadlineDays": [3]},
           {"digestEnabled": True, "deadlineAlertsEnabled": True, "deadlineDays": [1, 2, 3, 4, 5, 6]}]
    for b in bad:
        assert nt.validate_settings(b)[1], b
    ok, err = nt.validate_settings({"digestEnabled": False, "deadlineAlertsEnabled": True, "deadlineDays": [3, 30, 3]})
    assert err is None and ok["deadlineDays"] == [30, 3]
    nt.save_settings(cfg, ok, "admin@example.org", iso())
    got = nt.load_settings(cfg)
    assert got["digestEnabled"] is False and got["deadlineDays"] == [30, 3] and got["updatedBy"] == "admin@example.org"


def test_due_alerts_thresholds_once_each_and_skips_ticketed_archived_closed(aws):
    r, _ = aws
    campaign(r, "soon", deadline_days=2, accounts={A: (3, 0, 2)})                      # crosses 14 and 3
    campaign(r, "mid", deadline_days=10, accounts={A: (1, 0, 1)})                      # crosses 14
    campaign(r, "done14", deadline_days=10, accounts={A: (1, 0, 1)}, alerted={"14"})   # already alerted
    campaign(r, "ticketed", deadline_days=2, accounts={A: (4, 0, 0)})                  # all ticketed
    campaign(r, "far", deadline_days=40, accounts={A: (1, 0, 1)})
    campaign(r, "closed", deadline_days=1, accounts={A: (1, 0, 1)}, status="COMPLETED")
    campaign(r, "gone", deadline_days=1, accounts={GONE: (5, 0, 5)})
    T(r, "compass-config").put_item(Item={"pk": f"ACCOUNT_ARCHIVE#{GONE}", "state": "archived",
                                          "archived_at": iso(-1), "archived_by": "auto"})
    rows = nt.due_alerts(snap(r), NOW, [14, 3])
    assert [x["campaignId"] for x in rows] == ["soon", "mid"]
    assert rows[0]["thresholds"] == [14, 3] and rows[1]["thresholds"] == [14]

    assert nt.mark_alerted(T(r, "compass-campaigns"), rows) == 2
    assert nt.due_alerts(snap(r), NOW, [14, 3]) == []
    item = T(r, "compass-campaigns").get_item(Key={"campaignId": "soon"})["Item"]
    assert item["deadlineAlerts"] == {"14", "3"}

    subject, text = nt.build_deadline_alert(rows, NOW, "https://compass.example.org")
    assert subject.startswith("Compass deadline alert: 2 campaign(s)") and len(subject) <= 100
    assert "2 unresolved without a ticket in 1 account(s)" in text
    assert "https://compass.example.org/#/dashboard?sort=deadline" in text


def test_digest_sections_and_counts(aws):
    r, _ = aws
    T(r, "compass-config").put_item(Item={"pk": "DISPATCH_PRESET", "mode": "custom"})
    campaign(r, "held", deadline_days=5, accounts={A: (2, 0, 2)}, code="AWS_RDS_MAINTENANCE_SCHEDULED",
             service="RDS", status="FILTERED", dispatched=False, created=iso(-2))
    campaign(r, "due", deadline_days=20, accounts={A: (1, 0, 0), B: (2, 2, 0)})
    campaign(r, "clean", deadline_days=3, accounts={A: (2, 2, 0)})
    T(r, "compass-config").put_item(Item={"pk": f"ACCOUNT_ARCHIVE#{GONE}", "state": "archived",
                                          "archived_at": iso(-3), "archived_by": "auto"})
    subject, text, counts = nt.build_digest(snap(r), NOW, "https://compass.example.org", gaps=4)
    assert counts == {"pending": 2, "dueSoon": 2, "dueWithin7": 1, "newCampaigns": 1, "archived": 1, "routingGaps": 4}
    assert subject == "Compass weekly summary: 2 to approve, 2 due soon"
    assert "AWS_RDS_MAINTENANCE_SCHEDULED - 1 held back" in text
    assert "Maintenance scheduled - 2 unresolved in 1 account(s) [held back]" in text
    assert "4 resource(s) sent with no routing target" in text
    assert "1 account(s) archived" in text
    assert "alert-approvals?show=pending" in text


def test_digest_quiet_week():
    subject, text, counts = nt.build_digest({"campaigns": [], "stats": {}, "archived": {}, "archivedIds": set(),
                                             "dispatch": {"mode": "all", "rules": []}}, NOW)
    assert subject == "Compass weekly summary: nothing needs attention"
    assert "Nothing needs attention." in text and counts["pending"] == 0


def test_subject_is_ascii_one_line_and_capped():
    s = nt._subject("Café\nline " + "x" * 200)
    assert s.isascii() and "\n" not in s and len(s) == 100 and s.endswith("...")


def test_routing_gaps_skips_routed_archived_and_held(aws):
    r, _ = aws
    campaign(r, "held", deadline_days=5, accounts={}, status="FILTERED", dispatched=False)
    res = T(r, "compass-resources")
    for i, (cid, acct, via) in enumerate([("c", A, "account"), ("c", A, None), ("c", A, "error"),
                                          ("c", GONE, None), ("held", A, None), ("held", A, "error")]):
        item = {"campaignId": cid, "trackingKey": f"k{i}", "accountId": acct}
        if via:
            item["routedVia"] = via
        res.put_item(Item=item)
    sn = snap(r)
    sn["archivedIds"] = {GONE}
    assert nt.routing_gaps(res, sn) == 3
    assert nt.routing_gaps(None, sn) is None


# ---------------------------------------------------------------- scheduled job

def load_job(monkeypatch, topic):
    monkeypatch.setenv("NOTIFICATIONS_TOPIC_ARN", topic)
    monkeypatch.setenv("RESOURCES_TABLE", "compass-resources")
    spec = importlib.util.spec_from_file_location("notifications_job", os.path.join(ROOT, "lambdas/notifications/handler.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sent = []
    monkeypatch.setattr(mod.nt, "publish", lambda _c, arn, subj, text: sent.append((arn, subj, text)) or "m1")
    return mod, sent


def test_job_sends_and_marks_deadline_alerts_once(aws, monkeypatch):
    r, topic = aws
    mod, sent = load_job(monkeypatch, topic)
    campaign(r, "soon", deadline_days=2, accounts={A: (1, 0, 1)})
    assert mod.run_deadlines(NOW) == {"status": "sent", "campaigns": 1, "marked": 1}
    assert mod.run_deadlines(NOW) == {"status": "nothing_due"}
    assert len(sent) == 1 and sent[0][0] == topic


def test_job_does_not_mark_when_publish_fails(aws, monkeypatch):
    r, topic = aws
    mod, _ = load_job(monkeypatch, topic)
    campaign(r, "soon", deadline_days=2, accounts={A: (1, 0, 1)})

    def boom(*_a):
        raise RuntimeError("SNS down")
    monkeypatch.setattr(mod.nt, "publish", boom)
    with pytest.raises(RuntimeError):
        mod.run_deadlines(NOW)
    assert "deadlineAlerts" not in T(r, "compass-campaigns").get_item(Key={"campaignId": "soon"})["Item"]


def test_job_respects_switches_and_unknown_job(aws, monkeypatch):
    r, topic = aws
    mod, sent = load_job(monkeypatch, topic)
    nt.save_settings(T(r, "compass-config"), {"digestEnabled": False, "deadlineAlertsEnabled": False,
                                              "deadlineDays": [3]}, "x", iso())
    assert mod.lambda_handler({"job": "digest"}, None)["status"] == "skipped"
    assert mod.lambda_handler({"job": "deadlines"}, None)["status"] == "skipped"
    assert mod.lambda_handler({"job": "nope"}, None)["reason"] == "unknown_job"
    assert sent == []


def test_job_digest_counts_routing_gaps(aws, monkeypatch):
    r, topic = aws
    mod, sent = load_job(monkeypatch, topic)
    T(r, "compass-resources").put_item(Item={"campaignId": "c", "trackingKey": "k", "accountId": A})
    out = mod.lambda_handler({"job": "digest"}, None)
    assert out["status"] == "sent" and out["routingGaps"] == 1 and len(sent) == 1


# ---------------------------------------------------------------- API

class FakeCognito:
    """Two pages of users (moto's Cognito mock needs an extra package CI doesn't install)."""
    PAGES = [
        [{"Username": "u1", "Enabled": True, "Attributes": [{"Name": "email", "Value": "person.one@example.org"}]},
         {"Username": "u2", "Enabled": False, "Attributes": [{"Name": "email", "Value": "disabled@example.org"}]}],
        [{"Username": "u3", "Enabled": True, "Attributes": [{"Name": "email", "Value": OPS}]},
         {"Username": "u4", "Enabled": True, "Attributes": []}],
    ]

    def list_users(self, UserPoolId, AttributesToGet, Limit, PaginationToken=None):
        i = int(PaginationToken or 0)
        out = {"Users": self.PAGES[i]}
        if i + 1 < len(self.PAGES):
            out["PaginationToken"] = str(i + 1)
        return out


@pytest.fixture()
def api(aws, monkeypatch):
    r, topic = aws
    monkeypatch.setenv("NOTIFICATIONS_TOPIC_ARN", topic)
    monkeypatch.setenv("OPS_ALERT_EMAIL", OPS)
    monkeypatch.setenv("USER_POOL_ID", "us-east-1_test")
    spec = importlib.util.spec_from_file_location("dashboard_handlers", os.path.join(ROOT, "lambdas/api/dashboard_handlers.py"))
    dh = importlib.util.module_from_spec(spec)
    sys.modules["dashboard_handlers"] = dh
    spec.loader.exec_module(dh)
    spec2 = importlib.util.spec_from_file_location("notification_handlers_t",
                                                   os.path.join(ROOT, "lambdas/api/notification_handlers.py"))
    nh = importlib.util.module_from_spec(spec2)
    spec2.loader.exec_module(nh)
    nh.dh = dh
    nh._cognito_client = FakeCognito()
    yield nh, r, topic
    sys.modules.pop("dashboard_handlers", None)


def call(fn, body=None):
    out = fn({"body": json.dumps(body) if body is not None else None, "requestContext": ADMIN}, None)
    return out["statusCode"], json.loads(out["body"])


def confirm_all(topic):
    """moto subscribes email endpoints as pending; mark them confirmed by swapping in real ARNs."""
    from moto.sns.models import sns_backends
    backend = sns_backends["123456789012"]["us-east-1"]
    for sub in backend.subscriptions.values():
        sub.confirmed = True


def test_get_lists_recipients_and_suggestions(api):
    nh, r, topic = api
    st, b = call(nh.handle_notifications_get)
    assert st == 200 and b["subscribers"] == [] and b["deadlineDays"] == [14, 3]
    # deduped, ops first, disabled users and users without an email left out
    assert [s["email"] for s in b["suggestions"]] == [OPS, "person.one@example.org"]
    assert b["suggestions"][0]["source"] == "Deployment ops address"


def test_add_and_remove_recipient(api):
    nh, r, topic = api
    st, b = call(nh.handle_recipient_add, {"email": "Cloud-Team@example.org"})
    assert st == 200 and [s["endpoint"] for s in b["subscribers"]] == ["Cloud-Team@example.org"]
    assert "cloud-team@example.org" not in [s["email"].lower() for s in b["suggestions"]]
    assert call(nh.handle_recipient_add, {"email": "cloud-team@example.org"})[0] == 409
    assert call(nh.handle_recipient_add, {"email": "not an email"})[0] == 400

    if not b["subscribers"][0]["confirmed"]:
        assert call(nh.handle_recipient_remove, {"email": "Cloud-Team@example.org"})[0] == 409
        confirm_all(topic)
    st, b = call(nh.handle_recipient_remove, {"email": "cloud-team@example.org"})
    assert st == 200 and b["subscribers"] == []
    assert call(nh.handle_recipient_remove, {"email": "cloud-team@example.org"})[0] == 404


def test_deploy_address_cannot_be_removed_from_dashboard(api):
    nh, r, topic = api
    boto3.client("sns", region_name="us-east-1").subscribe(TopicArn=topic, Protocol="email", Endpoint=OPS)
    st, b = call(nh.handle_notifications_get)
    assert b["subscribers"][0]["managed"] is True
    assert OPS not in [s["email"] for s in b["suggestions"]]
    st, b = call(nh.handle_recipient_remove, {"email": OPS.upper()})
    assert st == 400 and b["error"]["code"] == "MANAGED_RECIPIENT"


def test_recipient_cap(api, monkeypatch):
    nh, r, topic = api
    monkeypatch.setattr(nh, "_MAX_RECIPIENTS", 1)
    assert call(nh.handle_recipient_add, {"email": "a@example.org"})[0] == 200
    st, b = call(nh.handle_recipient_add, {"email": "b@example.org"})
    assert st == 400 and b["error"]["code"] == "TOO_MANY_RECIPIENTS"


def test_save_preview_and_send(api, monkeypatch):
    nh, r, topic = api
    st, b = call(nh.handle_notifications_save, {"digestEnabled": True, "deadlineAlertsEnabled": True,
                                                "deadlineDays": [7]})
    assert st == 200 and b["deadlineDays"] == [7] and b["updatedBy"] == "admin@example.org"
    assert call(nh.handle_notifications_save, {"digestEnabled": True})[0] == 400

    st, b = call(nh.handle_notifications_preview, {"kind": "deadlines"})
    assert st == 200 and b["subject"] is None
    st, b = call(nh.handle_notifications_preview, {"kind": "digest"})
    assert st == 200 and b["subject"].startswith("Compass weekly summary") and "THIS WEEK" in b["text"]
    assert call(nh.handle_notifications_preview, {"kind": "other"})[0] == 400

    sent = []
    monkeypatch.setattr(nh.nt, "publish", lambda _c, arn, subj, text: sent.append(arn) or "m")
    assert call(nh.handle_notifications_send, {"kind": "deadlines"})[0] == 400
    st, b = call(nh.handle_notifications_send, {"kind": "digest"})
    assert st == 200 and b["sent"] is True and sent == [topic]


def test_routes_registered():
    src = open(os.path.join(ROOT, "lambdas/api/handler.py")).read()
    for route in ('("GET", "/api/notifications")', '("POST", "/api/notifications")',
                  '("POST", "/api/notifications/preview")', '("POST", "/api/notifications/send")',
                  '("POST", "/api/notifications/recipients")', '("POST", "/api/notifications/recipients/remove")'):
        assert route in src
