"""CompassApi CDK Stack — Amazon API Gateway, API Lambda, scheduled Lambdas, Cognito.

Creates: REST API with API key auth, usage plan, API AWS Lambda (stub),
2 scheduled Lambda functions (stubs), 2 Amazon EventBridge schedule rules,
Amazon CloudWatch log groups, Cognito User Pool with RBAC groups.

All resources deploy to the primary region (-c primary_region, default us-east-1). Depends on CompassCore stack.
"""
import re

import aws_cdk as cdk
from aws_cdk import (
    Duration,
    RemovalPolicy,
    CfnOutput,
    aws_dynamodb as dynamodb,
    aws_sns as sns,
    aws_sns_subscriptions as sns_subs,
    aws_sqs as sqs,
    aws_s3 as s3,
    aws_kms as kms,
    aws_secretsmanager as secretsmanager,
    aws_lambda as lambda_,
    aws_apigateway as apigateway,
    aws_iam as iam,
    aws_logs as logs,
    aws_events as events,
    aws_events_targets as targets,
    aws_ssm as ssm,
    aws_cognito as cognito,
    aws_cloudfront as cloudfront,
    aws_s3_deployment as s3_deployment,
    aws_wafv2 as wafv2,
)
from constructs import Construct

from stacks.waf_rules import build_waf_rules


class ApiStack(cdk.Stack):
    def __init__(self, scope: Construct, id: str, *,
                 campaigns_table: dynamodb.Table,
                 resources_table: dynamodb.Table,
                 config_table: dynamodb.Table,
                 stats_table: dynamodb.Table,
                 jira_secret: secretsmanager.Secret,
                 integration_topic: sns.Topic,
                 payload_bucket: s3.Bucket,
                 sns_key: kms.IKey,
                 ingestion_queue: sqs.Queue,
                 jira_fn: lambda_.Function,
                 dashboard_bucket: s3.Bucket,
                 dashboard_distribution: cloudfront.Distribution,
                 dashboard_url: str = None,
                 dashboard_hostnames: list = None,
                 event_generator_fn: lambda_.Function = None,
                 servicenow_secret: secretsmanager.Secret = None,
                 **kwargs) -> None:
        super().__init__(scope, id,
                         description="(uksb-1xprlbuzr3) Compass API Gateway + dashboard hosting + regional WAF",
                         **kwargs)

        # Compass shared layer from SSM — avoids cross-stack CloudFormation Export
        # that blocks layer updates when the layer content changes.
        shared_layer_arn = ssm.StringParameter.value_for_string_parameter(
            self, "/compass/shared-layer-arn",
        )
        shared_layer = lambda_.LayerVersion.from_layer_version_arn(
            self, "SharedLayerRef", shared_layer_arn,
        )

        log_level = self.node.try_get_context("log_level") or "INFO"

        # ---------------------------------------------------------------
        # Sync Lambda
        # ---------------------------------------------------------------
        sync_log_group = logs.LogGroup(
            self, "SyncLogGroup",
            log_group_name="/aws/lambda/compass-sync",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
        )

        self.sync_fn = lambda_.Function(
            self, "SyncLambda",
            function_name="compass-sync",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset("lambdas/sync"),
            layers=[shared_layer],
            timeout=Duration.minutes(5),
            memory_size=256,
            log_group=sync_log_group,
            environment={
                "CAMPAIGNS_TABLE": campaigns_table.table_name,
                "RESOURCES_TABLE": resources_table.table_name,
                "STATS_TABLE": stats_table.table_name,
                "CONFIG_TABLE": config_table.table_name,
                "JIRA_SECRET_ARN": jira_secret.secret_arn,
                "LOG_LEVEL": log_level,
            },
        )

        # IAM — least privilege
        # Query: status-updatedAt-index, to find open campaigns for the stats recount.
        campaigns_table.grant(self.sync_fn, "dynamodb:GetItem", "dynamodb:UpdateItem", "dynamodb:Query")
        stats_table.grant_read_write_data(self.sync_fn)
        # BatchGetItem: the ticket index is built from ticketStatus-index keys
        # + BatchGetItem (lambdas/sync/handler.py::_batch_get_items).
        resources_table.grant(
            self.sync_fn,
            "dynamodb:GetItem", "dynamodb:UpdateItem", "dynamodb:Query", "dynamodb:Scan",
            "dynamodb:BatchGetItem",
        )
        config_table.grant(self.sync_fn, "dynamodb:GetItem", "dynamodb:PutItem")
        jira_secret.grant_read(self.sync_fn)

        # ServiceNow secret — conditional on Beta ServiceNow deployment
        if servicenow_secret:
            servicenow_secret.grant_read(self.sync_fn)
            servicenow_secret.grant_write(self.sync_fn)  # OAuth token-refresh persists refreshed token (PutSecretValue) — mirrors ServiceNow integration Lambda
            self.sync_fn.add_environment("SERVICENOW_SECRET_ARN", servicenow_secret.secret_arn)

        # Schedule — hourly, disableable via CDK context
        sync_enabled = not self.node.try_get_context("disable_sync_schedule")
        events.Rule(
            self, "SyncSchedule",
            rule_name="compass-sync-schedule",
            schedule=events.Schedule.rate(Duration.hours(1)),
            targets=[targets.LambdaFunction(self.sync_fn)],
            enabled=sync_enabled,
        )

        # ---------------------------------------------------------------
        # Audit trail (resolve_core.audit): who changed what, and when.
        # Kept on `cdk destroy` unless -c ephemeral=true, like the data tables.
        # ---------------------------------------------------------------
        self.audit_table = dynamodb.Table(
            self, "AuditTable",
            table_name="compass-audit",
            partition_key=dynamodb.Attribute(name="pk", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="sk", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            point_in_time_recovery=True,
            encryption=dynamodb.TableEncryption.AWS_MANAGED,
            removal_policy=(RemovalPolicy.DESTROY if self.node.try_get_context("ephemeral") == "true"
                            else RemovalPolicy.RETAIN),
        )

        # ---------------------------------------------------------------
        # Reconciliation Lambda
        # ---------------------------------------------------------------
        reconciliation_log_group = logs.LogGroup(
            self, "ReconciliationLogGroup",
            log_group_name="/aws/lambda/compass-reconciliation",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
        )

        self.reconciliation_fn = lambda_.Function(
            self, "ReconciliationLambda",
            function_name="compass-reconciliation",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset("lambdas/reconciliation"),
            layers=[shared_layer],
            timeout=Duration.minutes(15),
            memory_size=512,
            log_group=reconciliation_log_group,
            environment={
                "CAMPAIGNS_TABLE": campaigns_table.table_name,
                "RESOURCES_TABLE": resources_table.table_name,
                "STATS_TABLE": stats_table.table_name,
                "CONFIG_TABLE": config_table.table_name,
                "INTEGRATION_TOPIC_ARN": integration_topic.topic_arn,
                "PAYLOAD_BUCKET": payload_bucket.bucket_name,
                "AUDIT_TABLE": self.audit_table.table_name,
                "LOG_LEVEL": log_level,
            },
        )
        # Records what the daily job archives.
        self.audit_table.grant(self.reconciliation_fn, "dynamodb:PutItem")

        # IAM — DynamoDB: full CRUD on campaigns/resources, restricted on config
        campaigns_table.grant_read_write_data(self.reconciliation_fn)
        resources_table.grant_read_write_data(self.reconciliation_fn)
        stats_table.grant_read_write_data(self.reconciliation_fn)
        config_table.grant(
            self.reconciliation_fn,
            "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Scan",
            # UpdateItem: account names from Organizations (ROUTING#*.account_name).
            "dynamodb:UpdateItem",
        )

        # IAM — self-invoke for time-budget continuations (large orgs).
        # ARN is constructed from the fixed function name rather than
        # grant_invoke(self) to avoid a role <-> function circular dependency.
        self.reconciliation_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["lambda:InvokeFunction"],
            resources=[cdk.Stack.of(self).format_arn(
                service="lambda",
                resource="function",
                resource_name="compass-reconciliation",
                arn_format=cdk.ArnFormat.COLON_RESOURCE_NAME,
            )],
        ))

        # IAM — SNS publish + KMS encrypt for cross-stack encrypted topic
        integration_topic.grant_publish(self.reconciliation_fn)
        sns_key.grant_encrypt_decrypt(self.reconciliation_fn)

        # IAM — S3 PutObject restricted to payloads/* prefix
        self.reconciliation_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:PutObject"],
            resources=[payload_bucket.arn_for_objects("payloads/*")],
        ))

        # IAM — Health API (Resource: "*" required — no resource-level permissions)
        # region condition for defense-in-depth
        # AWS Health Organizational View APIs do not support resource-level ARNs.
        self.reconciliation_fn.add_to_role_policy(iam.PolicyStatement(
            actions=[
                "health:DescribeEventsForOrganization",
                "health:DescribeAffectedAccountsForOrganization",
                "health:DescribeAffectedEntitiesForOrganization",
                "health:DescribeEventDetailsForOrganization",
            ],
            resources=["*"],
            conditions={
                "StringEquals": {
                    "aws:RequestedRegion": "us-east-1",
                },
            },
        ))

        # IAM — Organizations: no resource-level permissions available
        # organizations:ListAccounts does not support resource-level ARN constraints.
        # Transitive requirement of the AWS Health Organizational View API
        # (health:DescribeEventsForOrganization enumerates org accounts to build
        # the org view). Mirrors the api_lambda grant.
        # NOTE: no aws:RequestedRegion condition — Organizations is a global service.
        self.reconciliation_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["organizations:ListAccounts"],
            resources=["*"],
        ))
        # Account owner / description tags for Campaigns > By Account
        # (resolve_core.account_names.sync_account_owners). Account ARNs
        # include the org ID, which isn't known here.
        self.reconciliation_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["organizations:ListTagsForResource"],
            resources=["*"],
        ))

        # Schedule — daily at 02:00 UTC, disableable via CDK context
        reconciliation_enabled = not self.node.try_get_context("disable_reconciliation_schedule")
        events.Rule(
            self, "ReconciliationSchedule",
            rule_name="compass-reconciliation-schedule",
            schedule=events.Schedule.cron(hour="2", minute="0"),
            targets=[targets.LambdaFunction(self.reconciliation_fn)],
            enabled=reconciliation_enabled,
        )

        # ---------------------------------------------------------------
        # Email notifications: weekly digest + approaching-deadline alerts.
        # Own topic (not compass-ops-alerts, which is for alarms only) so
        # people can subscribe to one without the other. The ops address is
        # subscribed; SNS emails it once to confirm before anything arrives.
        # ---------------------------------------------------------------
        dashboard_link = dashboard_url or f"https://{dashboard_distribution.distribution_domain_name}"
        self.notifications_topic = sns.Topic(
            self, "NotificationsTopic",
            topic_name="compass-notifications",
            display_name="Compass",
            enforce_ssl=True,
            master_key=kms.Alias.from_alias_name(self, "NotificationsTopicKeyAlias", "alias/aws/sns"),
        )
        ops_email = self.node.try_get_context("ops_alert_email")
        if ops_email:
            self.notifications_topic.add_subscription(sns_subs.EmailSubscription(ops_email))

        notifications_log_group = logs.LogGroup(
            self, "NotificationsLogGroup",
            log_group_name="/aws/lambda/compass-notifications",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
        )
        self.notifications_fn = lambda_.Function(
            self, "NotificationsLambda",
            function_name="compass-notifications",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset("lambdas/notifications"),
            layers=[shared_layer],
            timeout=Duration.minutes(5),
            memory_size=512,
            log_group=notifications_log_group,
            environment={
                "CAMPAIGNS_TABLE": campaigns_table.table_name,
                "RESOURCES_TABLE": resources_table.table_name,
                "STATS_TABLE": stats_table.table_name,
                "CONFIG_TABLE": config_table.table_name,
                "NOTIFICATIONS_TOPIC_ARN": self.notifications_topic.topic_arn,
                "DASHBOARD_URL": dashboard_link,
                "LOG_LEVEL": log_level,
            },
        )
        # Reads everything; writes only campaigns.deadlineAlerts (UpdateItem).
        campaigns_table.grant(self.notifications_fn, "dynamodb:Scan", "dynamodb:UpdateItem")
        resources_table.grant(self.notifications_fn, "dynamodb:Scan")
        stats_table.grant(self.notifications_fn, "dynamodb:Scan")
        config_table.grant(self.notifications_fn, "dynamodb:GetItem", "dynamodb:Scan")
        self.notifications_topic.grant_publish(self.notifications_fn)

        notifications_enabled = not self.node.try_get_context("disable_notification_schedules")
        events.Rule(
            self, "DigestSchedule",
            rule_name="compass-weekly-digest",
            # Mondays 00:00 UTC = 08:00 Perth
            schedule=events.Schedule.cron(week_day="MON", hour="0", minute="0"),
            targets=[targets.LambdaFunction(self.notifications_fn,
                                            event=events.RuleTargetInput.from_object({"job": "digest"}))],
            enabled=notifications_enabled,
        )
        events.Rule(
            self, "DeadlineAlertSchedule",
            rule_name="compass-deadline-alerts",
            # Daily 00:30 UTC = 08:30 Perth
            schedule=events.Schedule.cron(hour="0", minute="30"),
            targets=[targets.LambdaFunction(self.notifications_fn,
                                            event=events.RuleTargetInput.from_object({"job": "deadlines"}))],
            enabled=notifications_enabled,
        )

        # ---------------------------------------------------------------
        # Telemetry Lambda
        # Daily aggregation of anonymized metrics. Consent-gated.
        # ---------------------------------------------------------------
        telemetry_log_group = logs.LogGroup(
            self, "TelemetryLogGroup",
            log_group_name="/aws/lambda/compass-telemetry",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
        )

        self.telemetry_fn = lambda_.Function(
            self, "TelemetryLambda",
            function_name="compass-telemetry",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset("lambdas/telemetry"),
            timeout=Duration.minutes(5),
            memory_size=256,
            log_group=telemetry_log_group,
            environment={
                "CONFIG_TABLE": config_table.table_name,
                "RESOURCES_TABLE": resources_table.table_name,
                "LOG_LEVEL": log_level,
            },
        )

        # IAM — read ResourcesTable, read+write ConfigTable (for TELEMETRY_LATEST)
        resources_table.grant(self.telemetry_fn, "dynamodb:Scan")
        config_table.grant(
            self.telemetry_fn,
            "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Scan",
        )

        # Schedule — daily at 00:00 UTC
        telemetry_enabled = not self.node.try_get_context("disable_telemetry_schedule")
        events.Rule(
            self, "TelemetrySchedule",
            rule_name="compass-telemetry-schedule",
            schedule=events.Schedule.rate(Duration.days(1)),
            targets=[targets.LambdaFunction(self.telemetry_fn)],
            enabled=telemetry_enabled,
        )

        # ---------------------------------------------------------------
        # API Lambda
        # ---------------------------------------------------------------
        # CORS: the dashboard calls the API cross-origin. Allow exactly the
        # dashboard's origins (each custom hostname, plus CloudFront's own
        # domain), unless -c cors_allow_origin=<origin>[,<origin>...] says
        # otherwise ("*" still works for testing). The router echoes the
        # caller's origin when it's on the list (lambdas/api/handler.py).
        ctx_origins = self.node.try_get_context("cors_allow_origin")
        if ctx_origins:
            cors_origins = [o.strip() for o in str(ctx_origins).split(",") if o.strip()]
        else:
            cors_origins = ([f"https://{h}" for h in (dashboard_hostnames or [])]
                            + [f"https://{dashboard_distribution.distribution_domain_name}"])
        cors_allow_origin = cors_origins[0]          # fixed-value places (WAF block response)
        cors_origin_list = ",".join(cors_origins)

        api_log_group = logs.LogGroup(
            self, "ApiLambdaLogGroup",
            log_group_name="/aws/lambda/compass-api",
            retention=logs.RetentionDays.ONE_MONTH,
            # TODO: Beta — change RemovalPolicy to RETAIN for audit log preservation
            removal_policy=RemovalPolicy.DESTROY,
        )

        self.api_lambda = lambda_.Function(
            self, "ApiLambda",
            function_name="compass-api",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset("lambdas/api"),
            layers=[shared_layer],
            timeout=Duration.seconds(30),
            memory_size=256,
            log_group=api_log_group,
            environment={
                "CAMPAIGNS_TABLE": campaigns_table.table_name,
                "RESOURCES_TABLE": resources_table.table_name,
                "STATS_TABLE": stats_table.table_name,
                "CONFIG_TABLE": config_table.table_name,
                "JIRA_SECRET_ARN": jira_secret.secret_arn,
                "CORS_ALLOW_ORIGIN": cors_origin_list,
                "RECONCILIATION_FUNCTION_NAME": self.reconciliation_fn.function_name,
                "SYNC_FUNCTION_NAME": self.sync_fn.function_name,
                "INTEGRATION_TOPIC_ARN": integration_topic.topic_arn,
                "PAYLOAD_BUCKET": payload_bucket.bucket_name,
                "LOG_LEVEL": log_level,
            },
        )

        # IAM — least privilege
        config_table.grant_read_write_data(self.api_lambda)
        # Email notifications: preview / send the digest, show who's subscribed.
        self.api_lambda.add_environment("NOTIFICATIONS_TOPIC_ARN", self.notifications_topic.topic_arn)
        self.api_lambda.add_environment("DASHBOARD_URL", dashboard_link)
        self.notifications_topic.grant_publish(self.api_lambda)
        # Audit trail: the router records writes; GET /api/audit reads them.
        self.api_lambda.add_environment("AUDIT_TABLE", self.audit_table.table_name)
        self.audit_table.grant(self.api_lambda, "dynamodb:PutItem", "dynamodb:Query")

        # Recipients are managed from the card too (any address, e.g. a group
        # mailbox); the deploy's ops address is shown as set by the deployment.
        self.api_lambda.add_environment("OPS_ALERT_EMAIL", ops_email or "")
        self.api_lambda.add_to_role_policy(iam.PolicyStatement(
            actions=["sns:ListSubscriptionsByTopic", "sns:Subscribe"],
            resources=[self.notifications_topic.topic_arn],
        ))
        self.api_lambda.add_to_role_policy(iam.PolicyStatement(
            actions=["sns:Unsubscribe"],
            resources=[self.notifications_topic.topic_arn, f"{self.notifications_topic.topic_arn}:*"],
        ))
        campaigns_table.grant_read_write_data(self.api_lambda)
        resources_table.grant_read_write_data(self.api_lambda)
        # Read for breakdowns; write for the one-time recount of pre-stats campaigns.
        stats_table.grant_read_write_data(self.api_lambda)
        jira_secret.grant_read(self.api_lambda)
        jira_secret.grant_write(self.api_lambda)
        if servicenow_secret:
            servicenow_secret.grant_read(self.api_lambda)
            servicenow_secret.grant_write(self.api_lambda)
            self.api_lambda.add_environment("SERVICENOW_SECRET_ARN", servicenow_secret.secret_arn)
        payload_bucket.grant_read(self.api_lambda)
        # ONLY GetQueueAttributes — no consume/send
        ingestion_queue.grant(self.api_lambda, "sqs:GetQueueAttributes")
        # System status: depths of the fixed-name Compass queues (incl. DLQs
        # and integration queues in other stacks) and firing alarms.
        self.api_lambda.add_to_role_policy(iam.PolicyStatement(
            actions=["sqs:GetQueueUrl", "sqs:GetQueueAttributes"],
            resources=[cdk.Stack.of(self).format_arn(
                service="sqs", resource="compass-*", arn_format=cdk.ArnFormat.NO_RESOURCE_NAME)],
        ))
        self.api_lambda.add_to_role_policy(iam.PolicyStatement(
            actions=["cloudwatch:DescribeAlarms"],
            resources=["*"],  # DescribeAlarms has no resource-level permissions
        ))
        # Organizations — no resource-level permissions available
        # organizations:ListAccounts does not support resource-level ARN constraints.
        self.api_lambda.add_to_role_policy(iam.PolicyStatement(
            actions=["organizations:ListAccounts"],
            resources=["*"],
        ))
        # API → Reconciliation invoke
        self.reconciliation_fn.grant_invoke(self.api_lambda)
        # API → Sync invoke (on-demand sync trigger)
        self.sync_fn.grant_invoke(self.api_lambda)
        # API → JIRA Integration Topic publish (BUG-S23-017: async ticket creation via SNS)
        integration_topic.grant_publish(self.api_lambda)
        sns_key.grant_encrypt_decrypt(self.api_lambda)
        # S3 PutObject for large payload offload (resolve_core.payload.publish_or_offload)
        self.api_lambda.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:PutObject"],
            resources=[payload_bucket.arn_for_objects("payloads/*")],
        ))

        # API → Event Generator invoke (test event generation)
        if event_generator_fn:
            self.api_lambda.add_environment(
                "EVENT_GENERATOR_FUNCTION_NAME", event_generator_fn.function_name,
            )
            event_generator_fn.grant_invoke(self.api_lambda)

        # ---------------------------------------------------------------
        # API Gateway REST API
        # WAFv2 REGIONAL WebACL is attached to the prod stage below
        # (SQLi/XSS/known-bad-inputs/IP-reputation
        # managed groups + per-IP rate limiting).
        # ---------------------------------------------------------------
        api_access_log_group = logs.LogGroup(
            self, "ApiAccessLogGroup",
            log_group_name="/aws/apigateway/compass-api-access",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
        )

        self.api = apigateway.RestApi(
            self, "CompassApi",
            rest_api_name="compass-api",
            description="Compass + ITSM Integration API (Beta)",
            deploy_options=apigateway.StageOptions(
                stage_name="prod",
                throttling_rate_limit=50,
                throttling_burst_limit=100,
                # ERROR, not INFO — prevents header leaks in execution logs
                logging_level=apigateway.MethodLoggingLevel.ERROR,
                data_trace_enabled=False,
                metrics_enabled=True,
                access_log_destination=apigateway.LogGroupLogDestination(api_access_log_group),
                access_log_format=apigateway.AccessLogFormat.custom(
                    " ".join([
                        apigateway.AccessLogField.context_request_id(),
                        apigateway.AccessLogField.context_identity_source_ip(),
                        apigateway.AccessLogField.context_http_method(),
                        apigateway.AccessLogField.context_resource_path(),
                        apigateway.AccessLogField.context_status(),
                        apigateway.AccessLogField.context_identity_api_key_id(),
                        apigateway.AccessLogField.context_integration_latency(),
                    ])
                ),
            ),
            default_cors_preflight_options=apigateway.CorsOptions(
                allow_origins=cors_origins,
                allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
                allow_headers=["Content-Type", "x-api-key", "Authorization"],
                max_age=Duration.seconds(300),
            ),
            endpoint_types=[apigateway.EndpointType.REGIONAL],
        )

        # Gateway responses with CORS headers on 4XX/5XX
        for response_type in [
            apigateway.ResponseType.DEFAULT_4_XX,
            apigateway.ResponseType.DEFAULT_5_XX,
        ]:
            self.api.add_gateway_response(
                f"GatewayResponse{response_type.response_type}",
                type=response_type,
                # Gateway errors (401 from the authorizer, 429, 5xx) carry no
                # data; echoing the caller's origin lets the dashboard read a
                # 401 on any of its hostnames and refresh the sign-in.
                response_headers={
                    "Access-Control-Allow-Origin": ("'*'" if cors_origins == ["*"]
                                                    else "method.request.header.Origin"),
                    "Vary": "'Origin'",
                    "Access-Control-Allow-Headers": "'Content-Type, x-api-key, Authorization'",
                },
            )

        # API Key + Usage Plan
        self.api_key = apigateway.ApiKey(
            self, "DashboardApiKey",
            api_key_name="compass-dashboard-key",
            description="API key for Compass dashboard",
        )

        usage_plan = self.api.add_usage_plan(
            "CompassUsagePlan",
            name="compass-usage-plan",
            throttle=apigateway.ThrottleSettings(
                rate_limit=50,
                burst_limit=100,
            ),
        )
        usage_plan.add_api_key(self.api_key)
        usage_plan.add_api_stage(stage=self.api.deployment_stage)

        # ---------------------------------------------------------------
        # WAFv2 — REGIONAL WebACL on the API Gateway prod stage
        # L1/Cfn constructs only (no stable L2 for wafv2).
        # Deploy-time knobs (read like cors_allow_origin):
        #   -c waf_rate_limit=<n>   default 2000 per-IP / 300s window
        #   -c waf_mode=block|count default 'block' (enforcing); 'count' forces
        #                           ALL rule actions/override_actions to count.
        # ---------------------------------------------------------------
        waf_mode = self.node.try_get_context("waf_mode") or "block"
        waf_rate_limit = int(self.node.try_get_context("waf_rate_limit") or 2000)

        regional_acl = wafv2.CfnWebACL(
            self, "ApiRegionalWebAcl",
            name="compass-api-regional",
            scope="REGIONAL",
            default_action=wafv2.CfnWebACL.DefaultActionProperty(allow={}),
            visibility_config=wafv2.CfnWebACL.VisibilityConfigProperty(
                cloud_watch_metrics_enabled=True,
                metric_name="CompassApiRegionalAcl",
                sampled_requests_enabled=True,
            ),
            # custom 403 JSON body for the API-edge rate-rule block.
            custom_response_bodies={
                "waf-blocked-json": wafv2.CfnWebACL.CustomResponseBodyProperty(
                    content_type="APPLICATION_JSON",
                    content=(
                        '{"error":{"code":"WAF_BLOCKED",'
                        '"message":"Request blocked by security policy."}}'
                    ),
                ),
            },
            rules=build_waf_rules(
                waf_mode=waf_mode,
                rate_limit=waf_rate_limit,
                cors_allow_origin=cors_allow_origin,
                rate_rule_custom_response_key="waf-blocked-json",
            ),
        )

        # Associate to the prod stage ARN. add_dependency ensures the
        # deployment stage exists before the association is created.
        regional_assoc = wafv2.CfnWebACLAssociation(
            self, "ApiWebAclAssociation",
            resource_arn=(
                f"arn:{self.partition}:apigateway:{self.region}::/restapis/"
                f"{self.api.rest_api_id}/stages/{self.api.deployment_stage.stage_name}"
            ),
            web_acl_arn=regional_acl.attr_arn,
        )
        regional_assoc.node.add_dependency(self.api)

        # WAF logging -> dedicated CloudWatch log group. Name MUST
        # start with 'aws-waf-logs-'. Credential headers redacted so Cognito
        # JWTs / API keys never land in WAF logs.
        api_waf_log_group = logs.LogGroup(
            self, "ApiWafLogGroup",
            log_group_name="aws-waf-logs-compass-api",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
        )

        # CfnLoggingConfiguration does NOT create
        # the CloudWatch Logs resource policy that authorizes WAF's vended-log
        # delivery principal (delivery.logs.amazonaws.com). Without it, log
        # delivery is silently denied. Provision it explicitly,
        # scoped to this account + region (aws:SourceAccount + aws:SourceArn),
        # per AWS's documented WAF->CWL delivery policy.
        api_waf_log_policy = logs.ResourcePolicy(
            self, "ApiWafLogResourcePolicy",
            resource_policy_name="compass-waf-api-log-delivery",
            policy_statements=[
                iam.PolicyStatement(
                    sid="AWSWAFLogDeliveryApi",
                    effect=iam.Effect.ALLOW,
                    principals=[iam.ServicePrincipal("delivery.logs.amazonaws.com")],
                    actions=["logs:CreateLogStream", "logs:PutLogEvents"],
                    # log_group_arn already carries the trailing ':*' (log-stream scope)
                    resources=[api_waf_log_group.log_group_arn],
                    conditions={
                        "StringEquals": {"aws:SourceAccount": self.account},
                        "ArnLike": {
                            "aws:SourceArn": f"arn:{self.partition}:logs:{self.region}:{self.account}:*",
                        },
                    },
                ),
            ],
        )

        # WAF LoggingConfiguration destination requires the log-group ARN
        # WITHOUT the trailing ':*' (CDK log_group_arn appends it, which WAF
        # rejects) — build the clean ARN explicitly.
        api_waf_log_group_arn = (
            f"arn:{self.partition}:logs:{self.region}:{self.account}"
            ":log-group:aws-waf-logs-compass-api"
        )
        api_waf_logging = wafv2.CfnLoggingConfiguration(
            self, "ApiWafLoggingConfig",
            resource_arn=regional_acl.attr_arn,
            log_destination_configs=[api_waf_log_group_arn],
            redacted_fields=[
                wafv2.CfnLoggingConfiguration.FieldToMatchProperty(
                    single_header={"Name": "authorization"}),
                wafv2.CfnLoggingConfiguration.FieldToMatchProperty(
                    single_header={"Name": "x-api-key"}),
            ],
        )
        # F-2: log delivery must be authorized before WAF starts delivering.
        api_waf_logging.node.add_dependency(api_waf_log_policy)
        api_waf_logging.node.add_dependency(api_waf_log_group)

        # Lambda proxy integration
        # FIX: Use a single broad Lambda permission to avoid exceeding the
        # 20KB resource policy limit (32 routes × 2 stages = 64 permissions).
        # Grant API Gateway invoke once with a wildcard source ARN.
        self.api_lambda.add_permission(
            "ApiGatewayInvoke",
            principal=iam.ServicePrincipal("apigateway.amazonaws.com"),
            source_arn=self.api.arn_for_execute_api(),
        )
        # Use AwsIntegration instead of LambdaIntegration to prevent CDK from
        # auto-creating per-method Lambda:Permission resources.
        integration = apigateway.AwsIntegration(
            proxy=True,
            service="lambda",
            path=f"2015-03-31/functions/{self.api_lambda.function_arn}/invocations",
            options=apigateway.IntegrationOptions(
                credentials_role=None,  # Use resource-based policy (the permission above)
            ),
        )

        # ---------------------------------------------------------------
        # Cognito User Pool (Beta Phase 3)
        # AccountRecovery.NONE — no self-service password reset
        # ---------------------------------------------------------------
        self.user_pool = cognito.UserPool(
            self, "CompassUserPool",
            user_pool_name="compass-itsm-users",
            self_sign_up_enabled=False,
            sign_in_aliases=cognito.SignInAliases(email=True),
            # Entra role claim, mapped on each SAML sign-in (only when SSO is on;
            # custom attributes can be added to a pool but never removed).
            custom_attributes=(
                {"entra_roles": cognito.StringAttribute(max_len=2048, mutable=True)}
                if self.node.try_get_context("saml_metadata_url") else None
            ),
            auto_verify=cognito.AutoVerifiedAttrs(email=True),
            password_policy=cognito.PasswordPolicy(
                min_length=12,
                require_uppercase=True,
                require_lowercase=True,
                require_digits=True,
                require_symbols=True,
            ),
            account_recovery=cognito.AccountRecovery.NONE,
            mfa=cognito.Mfa.OPTIONAL,
            # Invitation email: username and temporary password each on their
            # own line with nothing after them. The Cognito default ends the
            # password with a full stop, which gets copied into the password.
            user_invitation=cognito.UserInvitationConfig(
                email_subject="Your Compass dashboard login",
                email_body=(
                    "An administrator has created a Compass dashboard account for you."
                    "<br><br>Username:<br>{username}"
                    "<br><br>Temporary password:<br>{####}"
                    "<br><br>Sign in at "
                    f"{dashboard_url or 'https://' + dashboard_distribution.distribution_domain_name}"
                    "<br>You will be asked to choose a new password: at least 12 "
                    "characters with upper case, lower case, a digit and a symbol."
                ),
            ),
            removal_policy=(
                RemovalPolicy.DESTROY
                if self.node.try_get_context("ephemeral") == "true"
                else RemovalPolicy.RETAIN
            ),
        )

        sso = self._sso_setup(dashboard_hostnames or [], dashboard_distribution, log_level)

        # App Client — SPA flow, no secret
        self.app_client = self.user_pool.add_client(
            "CompassDashboardClient",
            user_pool_client_name="compass-dashboard",
            generate_secret=False,
            auth_flows=cognito.AuthFlow(
                user_password=True,
                user_srp=True,
                custom=False,
            ),
            id_token_validity=Duration.hours(1),
            access_token_validity=Duration.hours(1),
            refresh_token_validity=Duration.days(30),
            prevent_user_existence_errors=True,
            **sso["client_kwargs"],
        )
        if sso["provider"] is not None:
            self.app_client.node.add_dependency(sso["provider"])

        # Email notifications suggest the addresses of people who use Compass.
        self.api_lambda.add_environment("USER_POOL_ID", self.user_pool.user_pool_id)
        self.api_lambda.add_to_role_policy(iam.PolicyStatement(
            actions=["cognito-idp:ListUsers"],
            resources=[self.user_pool.user_pool_arn],
        ))

        # RBAC Groups
        cognito.CfnUserPoolGroup(self, "AdminsGroup",
            user_pool_id=self.user_pool.user_pool_id,
            group_name="Admins",
            description="Full read/write access",
            precedence=1,
        )
        cognito.CfnUserPoolGroup(self, "ViewersGroup",
            user_pool_id=self.user_pool.user_pool_id,
            group_name="Viewers",
            description="Read-only access",
            precedence=10,
        )

        # ---------------------------------------------------------------
        # Lambda Authorizer
        # Dual-auth: Cognito JWT OR API key validated by Lambda.
        # Rollback: deploy with -c auth_mode=api_key_only to revert.
        # ---------------------------------------------------------------
        auth_mode = self.node.try_get_context("auth_mode") or "cognito"

        authorizer = None
        if auth_mode != "api_key_only":
            # The authorizer reads the API key's value at runtime (cached);
            # only the key ID is configured. Previously a deploy-time custom
            # resource (getApiKey) put the value in the function's environment:
            # visible to anyone who can read the function configuration, and
            # prone to API Gateway throttling on a fresh deploy.
            authorizer_log_group = logs.LogGroup(
                self, "AuthorizerLogGroup",
                log_group_name="/aws/lambda/compass-cognito-authorizer",
                retention=logs.RetentionDays.ONE_MONTH,
                removal_policy=RemovalPolicy.DESTROY,
            )

            # C-1: Timeout ≥ 10s for cold start + 5s JWKS fetch headroom
            self.authorizer_fn = lambda_.Function(
                self, "CognitoAuthorizer",
                function_name="compass-cognito-authorizer",
                runtime=lambda_.Runtime.PYTHON_3_12,
                handler="handler.lambda_handler",
                code=lambda_.Code.from_asset("lambdas/authorizer"),
                timeout=Duration.seconds(10),
                memory_size=128,
                log_group=authorizer_log_group,
                environment={
                    "USER_POOL_ID": self.user_pool.user_pool_id,
                    "APP_CLIENT_ID": self.app_client.user_pool_client_id,
                    "API_KEY_ID": self.api_key.key_id,
                    "LOG_LEVEL": log_level,
                },
            )

            self.authorizer_fn.add_to_role_policy(iam.PolicyStatement(
                actions=["apigateway:GET"],
                resources=[f"arn:aws:apigateway:{self.region}::/apikeys/{self.api_key.key_id}"],
            ))

            # C-4: Cache TTL = 300s; group changes propagate within 5 minutes
            # FIX: Use CfnAuthorizer (L1) with empty identity_source so API Gateway
            # always invokes the Lambda regardless of which headers are present.
            # The L2 RequestAuthorizer requires identity_sources which makes APIGW
            # reject requests missing ANY listed header with 401 before invoking Lambda.
            self.authorizer_fn.add_permission(
                "ApiGwAuthorizerInvoke",
                principal=iam.ServicePrincipal("apigateway.amazonaws.com"),
                source_arn=f"arn:aws:execute-api:{self.region}:{self.account}:{self.api.rest_api_id}/authorizers/*",
            )

            cfn_authorizer = apigateway.CfnAuthorizer(
                self, "CompassLambdaAuth",
                rest_api_id=self.api.rest_api_id,
                name="compass-lambda-authorizer",
                type="REQUEST",
                authorizer_uri=f"arn:aws:apigateway:{self.region}:lambda:path/2015-03-31/functions/{self.authorizer_fn.function_arn}/invocations",
                authorizer_result_ttl_in_seconds=0,  # TTL=0 disables caching; no identity_source needed
            )

            authorizer = cfn_authorizer  # Truthy sentinel; actual wiring via CFN override below

        # ---------------------------------------------------------------
        # Route tree (32 methods across 26 resources)
        # Auth: Lambda authorizer (cognito mode) or native API key (api_key_only mode)
        # Rollback — deploy with `cdk deploy -c auth_mode=api_key_only`
        # GET /api/status excluded from authorizer (health check)
        # ---------------------------------------------------------------
        # Build method options based on auth mode
        if authorizer:
            auth_opts = {
                "authorization_type": apigateway.AuthorizationType.CUSTOM,
            }
        else:
            auth_opts = {"api_key_required": True}

        api_root = self.api.root.add_resource("api")

        # /api/campaigns
        campaigns = api_root.add_resource("campaigns")
        campaigns.add_method("GET", integration, **auth_opts)
        campaign_id = campaigns.add_resource("{id}")
        campaign_id.add_method("GET", integration, **auth_opts)
        campaign_id.add_resource("resources").add_method("GET", integration, **auth_opts)
        campaign_id.add_resource("breakdown").add_method("GET", integration, **auth_opts)
        campaign_id.add_resource("create-tickets").add_method("POST", integration, **auth_opts)
        campaign_id.add_resource("group-preview").add_method("GET", integration, **auth_opts)

        # /api/config/jira
        config = api_root.add_resource("config")
        config.add_resource("summary").add_method("GET", integration, **auth_opts)
        jira = config.add_resource("jira")
        jira.add_method("GET", integration, **auth_opts)
        jira.add_method("POST", integration, **auth_opts)
        jira.add_method("DELETE", integration, **auth_opts)
        jira.add_resource("test").add_method("POST", integration, **auth_opts)

        # /api/config/servicenow
        servicenow = config.add_resource("servicenow")
        servicenow.add_method("GET", integration, **auth_opts)
        servicenow.add_method("POST", integration, **auth_opts)
        servicenow.add_method("DELETE", integration, **auth_opts)
        servicenow.add_resource("test").add_method("POST", integration, **auth_opts)
        snow_defaults = servicenow.add_resource("ticket-defaults")
        snow_defaults.add_method("GET", integration, **auth_opts)
        snow_defaults.add_method("POST", integration, **auth_opts)
        servicenow.add_resource("lookup").add_method("GET", integration, **auth_opts)

        # /api/config/routing
        routing = config.add_resource("routing")
        routing.add_method("GET", integration, **auth_opts)
        routing.add_resource("default").add_method("POST", integration, **auth_opts)
        accounts = routing.add_resource("accounts")
        accounts.add_method("POST", integration, **auth_opts)
        accounts.add_resource("{accountId}").add_method("DELETE", integration, **auth_opts)
        imp = routing.add_resource("import")
        imp.add_method("POST", integration, **auth_opts)
        imp.add_resource("confirm").add_method("POST", integration, **auth_opts)
        routing.add_resource("discover").add_method("POST", integration, **auth_opts)
        routing.add_resource("strategy").add_method("POST", integration, **auth_opts)
        routing.add_resource("validate").add_method("POST", integration, **auth_opts)
        tags = routing.add_resource("tags")
        tags.add_method("GET", integration, **auth_opts)
        tags.add_method("POST", integration, **auth_opts)
        tags.add_resource("{tagValue}").add_method("DELETE", integration, **auth_opts)
        routing.add_resource("tag-preview").add_method("GET", integration, **auth_opts)
        routing.add_resource("orphan-status").add_method("GET", integration, **auth_opts)
        routing.add_resource("suggestions").add_method("GET", integration, **auth_opts)

        # /api/config/status + /api/config/activate (BUG-030-01)
        config.add_resource("status").add_method("GET", integration, **auth_opts)
        health_api = config.add_resource("health-api")
        health_api.add_method("GET", integration, **auth_opts)
        health_api.add_method("POST", integration, **auth_opts)
        config.add_resource("activate").add_method("POST", integration, **auth_opts)

        # /api/config/setup-timer (Setup Time Measurement)
        setup_timer = config.add_resource("setup-timer")
        setup_timer.add_method("GET", integration, **auth_opts)
        setup_timer.add_resource("start").add_method("POST", integration, **auth_opts)
        setup_timer.add_resource("complete").add_method("POST", integration, **auth_opts)

        # /api/config/telemetry (Beta Telemetry)
        config.add_resource("telemetry").add_method("GET", integration, **auth_opts)

        # /api/config/cmdb-routing (CMDB-based routing)
        cmdb_routing = config.add_resource("cmdb-routing")
        cmdb_routing.add_method("GET", integration, **auth_opts)
        cmdb_routing.add_method("POST", integration, **auth_opts)

        # /api/config/routing/services (Service-based routing)
        services = routing.add_resource("services")
        services.add_method("GET", integration, **auth_opts)
        services.add_method("POST", integration, **auth_opts)
        services.add_resource("{service}").add_method("DELETE", integration, **auth_opts)

        # /api/config/integrations (Multi-Platform ITSM Routing)
        integrations = config.add_resource("integrations")
        integrations.add_method("GET", integration, **auth_opts)
        integrations.add_method("PUT", integration, **auth_opts)

        # /api/config/platform
        platform = config.add_resource("platform")
        platform.add_method("GET", integration, **auth_opts)
        platform.add_method("PUT", integration, **auth_opts)
        platform.add_method("POST", integration, **auth_opts)

        # /api/config/dispatch
        dispatch = config.add_resource("dispatch")
        dispatch.add_method("GET", integration, **auth_opts)
        dispatch.add_method("POST", integration, **auth_opts)
        rules = dispatch.add_resource("rules")
        rules.add_method("POST", integration, **auth_opts)
        rule_id = rules.add_resource("{ruleId}")
        rule_id.add_method("PUT", integration, **auth_opts)
        rule_id.add_method("DELETE", integration, **auth_opts)

        # /api/status — Health check exempt from Lambda authorizer and API key
        api_root.add_resource("status").add_method("GET", integration, api_key_required=False)

        # /api/reconcile
        reconcile = api_root.add_resource("reconcile")
        reconcile.add_method("POST", integration, **auth_opts)
        reconcile.add_resource("status").add_method("GET", integration, **auth_opts)

        # /api/metrics
        api_root.add_resource("metrics").add_resource("routing-coverage").add_method(
            "GET", integration, **auth_opts,
        )

        # /api/routing/coverage
        routing_api = api_root.add_resource("routing")
        routing_coverage = routing_api.add_resource("coverage")
        routing_coverage.add_method("GET", integration, **auth_opts)
        routing_coverage.add_resource("unroutable").add_method("GET", integration, **auth_opts)
        routing_coverage.add_resource("recheck").add_method("POST", integration, **auth_opts)

        # /api/routing/orphans (Orphan Queue Visibility)
        routing_api.add_resource("orphans").add_method("GET", integration, **auth_opts)

        # /api/sync (on-demand JIRA sync trigger)
        api_root.add_resource("sync").add_method("POST", integration, **auth_opts)

        # /api/generate-events (test event generation)
        api_root.add_resource("generate-events").add_method("POST", integration, **auth_opts)

        # /api/test/route (dry-run routing test)
        api_root.add_resource("system").add_resource("status").add_method("GET", integration, **auth_opts)
        accounts_api = api_root.add_resource("accounts")
        accounts_api.add_method("GET", integration, **auth_opts)
        # Accounts that left the organization: preview / archive / restore
        accounts_api.add_resource("departed").add_method("GET", integration, **auth_opts)
        accounts_api.add_resource("archive").add_method("POST", integration, **auth_opts)
        accounts_api.add_resource("restore").add_method("POST", integration, **auth_opts)

        # /api/notifications (Configuration > Email notifications)
        notifications_api = api_root.add_resource("notifications")
        notifications_api.add_method("GET", integration, **auth_opts)
        notifications_api.add_method("POST", integration, **auth_opts)
        notifications_api.add_resource("preview").add_method("POST", integration, **auth_opts)
        notifications_api.add_resource("send").add_method("POST", integration, **auth_opts)
        # /api/audit (Audit page)
        api_root.add_resource("audit").add_method("GET", integration, **auth_opts)
        recipients_api = notifications_api.add_resource("recipients")
        recipients_api.add_method("POST", integration, **auth_opts)
        recipients_api.add_resource("remove").add_method("POST", integration, **auth_opts)

        # Alert Approvals (whitelist of Health alert types sent to the ITSM)
        alerts = api_root.add_resource("alerts")
        alerts.add_method("GET", integration, **auth_opts)
        for action in ("whitelist", "approve", "revoke", "send"):
            alerts.add_resource(action).add_method("POST", integration, **auth_opts)

        test_resource = api_root.add_resource("test")
        test_resource.add_resource("route").add_method("POST", integration, **auth_opts)
        test_resource.add_resource("resource-status").add_method("POST", integration, **auth_opts)
        test_resource.add_resource("accounts").add_method("GET", integration, **auth_opts)

        # /api/telemetry (Beta P1 Metrics)
        telemetry_api = api_root.add_resource("telemetry")
        telemetry_api.add_resource("session").add_method("POST", integration, **auth_opts)
        telemetry_api.add_resource("event").add_method("POST", integration, **auth_opts)

        # ---------------------------------------------------------------
        # Apply CfnAuthorizer ID to all CUSTOM-auth methods via CFN override.
        # This is necessary because we use L1 CfnAuthorizer (to get empty
        # identity_source) but L2 add_method() for route definitions.
        # ---------------------------------------------------------------
        if authorizer:
            for child in self.node.find_all():
                if isinstance(child, apigateway.CfnMethod):
                    if child.authorization_type == "CUSTOM":
                        child.add_property_override("AuthorizerId", cfn_authorizer.ref)

        # ---------------------------------------------------------------
        # Runtime config.json — deployed to dashboard S3 bucket so the SPA
        # can load Cognito/API values at runtime (no build-time baking).
        # ---------------------------------------------------------------
        s3_deployment.BucketDeployment(
            self, "DashboardConfigDeployment",
            sources=[s3_deployment.Source.json_data("config.json", {
                "userPoolId": self.user_pool.user_pool_id,
                "clientId": self.app_client.user_pool_client_id,
                "apiUrl": self.api.url,
                "region": self.region,
                # Sign in with Entra: shown when ssoProvider is set.
                "cognitoDomain": sso["base_url"] or "",
                "ssoProvider": sso["provider_name"] or "",
                "ssoLabel": sso["label"],
            })],
            destination_bucket=dashboard_bucket,
            cache_control=[s3_deployment.CacheControl.no_cache()],
            distribution=dashboard_distribution,
            distribution_paths=["/config.json"],
            prune=False,  # Shared bucket — CoreStack deploys dashboard assets here
        )

        # ---------------------------------------------------------------
        # CDK Outputs
        # ---------------------------------------------------------------
        CfnOutput(self, "SyncLambdaArn", value=self.sync_fn.function_arn)
        CfnOutput(self, "ReconciliationLambdaArn", value=self.reconciliation_fn.function_arn)
        # Expose key_id only — retrieve value via:
        #   aws apigateway get-api-key --api-key {id} --include-value
        CfnOutput(self, "ApiUrl", value=self.api.url)
        CfnOutput(self, "ApiKeyId", value=self.api_key.key_id)
        CfnOutput(self, "UserPoolId", value=self.user_pool.user_pool_id)

        CfnOutput(self, "UserPoolClientId", value=self.app_client.user_pool_client_id)

    def _sso_setup(self, hostnames, distribution, log_level):
        """Cognito sign-in domain and, optionally, Entra ID (SAML) sign-in.

        -c cognito_domain_prefix=<prefix>  creates <prefix>.auth.<region>.amazoncognito.com;
                                           the IdP posts to https://<domain>/saml2/idpresponse
        -c saml_metadata_url=<url>         Entra App Federation Metadata URL: adds the
                                           SAML provider, OAuth code flow (PKCE) on the
                                           dashboard client and role mapping
        -c saml_provider_name=<name>       default "Entra" (shown in Cognito, usernames
                                           become <name>_<NameID>)
        -c sso_label=<text>                button text, default "Sign in with Entra ID"

        Password sign-in keeps working alongside SSO.
        """
        out = {"client_kwargs": {}, "provider": None, "provider_name": None,
               "base_url": None, "label": self.node.try_get_context("sso_label") or "Sign in with Entra ID"}
        prefix = self.node.try_get_context("cognito_domain_prefix")
        metadata_url = self.node.try_get_context("saml_metadata_url")
        if metadata_url and not prefix:
            raise ValueError("saml_metadata_url needs cognito_domain_prefix")
        if not prefix:
            return out
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", prefix) or any(
                w in prefix for w in ("aws", "amazon", "cognito")):
            raise ValueError("cognito_domain_prefix: lowercase letters, digits and hyphens; "
                             "may not contain aws, amazon or cognito")
        domain = self.user_pool.add_domain(
            "CompassSignInDomain",
            cognito_domain=cognito.CognitoDomainOptions(domain_prefix=prefix),
        )
        out["base_url"] = domain.base_url()
        CfnOutput(self, "CognitoDomain", value=domain.base_url())
        CfnOutput(self, "SamlReplyUrl", value=f"{domain.base_url()}/saml2/idpresponse")
        CfnOutput(self, "SamlEntityId", value=f"urn:amazon:cognito:sp:{self.user_pool.user_pool_id}")
        if not metadata_url:
            return out

        if not re.fullmatch(r"https://[\w.-]+/\S+", metadata_url):
            raise ValueError("saml_metadata_url must be an https URL")
        if not hostnames:
            raise ValueError("saml_metadata_url needs domain_names (the sign-in return addresses)")
        name = self.node.try_get_context("saml_provider_name") or "Entra"
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", name):
            raise ValueError("saml_provider_name: up to 32 letters, digits, _ or -")

        # Entra's default claim names for user.mail, user.displayname and app roles.
        provider = cognito.UserPoolIdentityProviderSaml(
            self, "EntraSamlProvider",
            user_pool=self.user_pool,
            name=name,
            metadata=cognito.UserPoolIdentityProviderSamlMetadata.url(metadata_url),
            attribute_mapping=cognito.AttributeMapping(
                email=cognito.ProviderAttribute.other(
                    "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress"),
                fullname=cognito.ProviderAttribute.other(
                    "http://schemas.microsoft.com/identity/claims/displayname"),
                custom={"custom:entra_roles": cognito.ProviderAttribute.other(
                    "http://schemas.microsoft.com/ws/2008/06/identity/claims/role")},
            ),
            idp_signout=False,
        )

        origins_ = [f"https://{h}" for h in hostnames] + [f"https://{distribution.distribution_domain_name}"]
        out["client_kwargs"] = {
            "o_auth": cognito.OAuthSettings(
                flows=cognito.OAuthFlows(authorization_code_grant=True),
                scopes=[cognito.OAuthScope.OPENID, cognito.OAuthScope.EMAIL, cognito.OAuthScope.PROFILE],
                callback_urls=[f"{o}/auth/callback" for o in origins_],
                logout_urls=[f"{o}/" for o in origins_],
            ),
            "supported_identity_providers": [
                cognito.UserPoolClientIdentityProvider.COGNITO,
                cognito.UserPoolClientIdentityProvider.custom(name),
            ],
        }
        out["provider"], out["provider_name"] = provider, name

        pre_token_fn = lambda_.Function(
            self, "PreTokenGeneration",
            function_name="compass-pre-token-generation",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset("lambdas/pre_token"),
            timeout=Duration.seconds(5),
            memory_size=128,
            log_group=logs.LogGroup(
                self, "PreTokenGenerationLogs",
                log_group_name="/aws/lambda/compass-pre-token-generation",
                retention=logs.RetentionDays.ONE_MONTH,
                removal_policy=RemovalPolicy.DESTROY,
            ),
            environment={"LOG_LEVEL": log_level},
        )
        self.user_pool.add_trigger(cognito.UserPoolOperation.PRE_TOKEN_GENERATION, pre_token_fn)
        return out
