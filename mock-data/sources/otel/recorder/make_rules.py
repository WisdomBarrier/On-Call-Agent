"""Writes Grafana alert rules (provisioning YAML-as-JSON) for the recordings. Run once; output goes to the demo clone."""
import json
import sys
from pathlib import Path

CALLS = "traces_span_metrics_calls_total"
DUR = "traces_span_metrics_duration_milliseconds_bucket"

RULES = [
    {
        "uid": "oncall-svc-error-rate", "title": "ServiceErrorRateHigh", "for": "1m",
        "expr": (f'sum by (service_name) (rate({CALLS}{{span_kind=~"SPAN_KIND_SERVER|SPAN_KIND_CONSUMER",status_code="STATUS_CODE_ERROR"}}[2m]))'
                 f' / sum by (service_name) (rate({CALLS}{{span_kind=~"SPAN_KIND_SERVER|SPAN_KIND_CONSUMER"}}[2m])) * 100'),
        "op": "gt", "threshold": 5, "severity": "critical",
        "summary": "Error rate on {{ $labels.service_name }} is {{ humanize $values.A.Value }}%",
        "description": "Server/consumer span error ratio above 5% over the last 2 minutes.",
    },
    {
        "uid": "oncall-endpoint-error-rate", "title": "EndpointErrorRateHigh", "for": "2m",
        "expr": (f'(sum by (service_name, span_name) (rate({CALLS}{{span_kind="SPAN_KIND_SERVER",status_code="STATUS_CODE_ERROR"}}[2m]))'
                 f' / sum by (service_name, span_name) (rate({CALLS}{{span_kind="SPAN_KIND_SERVER"}}[2m])) * 100)'
                 f' and on (service_name, span_name) sum by (service_name, span_name) (rate({CALLS}{{span_kind="SPAN_KIND_SERVER"}}[2m])) > 0.05'),
        "op": "gt", "threshold": 5, "severity": "warning",
        "summary": "Error rate on {{ $labels.service_name }} {{ $labels.span_name }} is {{ humanize $values.A.Value }}%",
        "description": "Server span error ratio for one endpoint above 5% over 2 minutes (endpoints with more than 0.05 req/s).",
    },
    {
        "uid": "oncall-svc-latency", "title": "ServiceLatencyP95High", "for": "2m",
        "expr": f'histogram_quantile(0.95, sum by (service_name, le) (rate({DUR}{{span_kind="SPAN_KIND_SERVER"}}[2m])))',
        "op": "gt", "threshold": 1000, "severity": "warning",
        "summary": "p95 latency on {{ $labels.service_name }} is {{ humanize $values.A.Value }}ms",
        "description": "p95 server span duration above 1000ms for 2 minutes.",
    },
    {
        "uid": "oncall-frontend-traffic", "title": "FrontendTrafficSpike", "for": "1m",
        "expr": f'sum(rate({CALLS}{{service_name="frontend",span_kind="SPAN_KIND_SERVER"}}[2m]))',
        "op": "gt", "threshold": 25, "severity": "warning",
        "summary": "Frontend request rate is {{ humanize $values.A.Value }} req/s",
        "description": "Frontend server request rate above 25 req/s for 1 minute (baseline is about 13 req/s).",
    },
    {
        "uid": "oncall-kafka-lag", "title": "KafkaConsumerLagHigh", "for": "1m",
        "expr": "max by (group, topic) (kafka_consumer_group_lag_sum_ratio)",
        "op": "gt", "threshold": 15, "severity": "critical",
        "summary": "Consumer group {{ $labels.group }} lag on {{ $labels.topic }} is {{ $values.A.Value }} messages",
        "description": "Kafka consumer group lag above 15 messages for 1 minute (the 'orders' topic gets about 2 messages per minute).",
    },
    {
        "uid": "oncall-kafka-no-members", "title": "KafkaConsumerGroupNoMembers", "for": "1m",
        "expr": "max by (group) (kafka_consumer_group_members)",
        "op": "lt", "threshold": 1, "severity": "critical",
        "summary": "Consumer group {{ $labels.group }} has no active members",
        "description": "No consumer in the group has been connected for 1 minute.",
    },
    {
        "uid": "oncall-container-mem", "title": "ContainerMemoryHigh", "for": "2m",
        "expr": "max by (container_name) (container_memory_percent_ratio)",
        "op": "gt", "threshold": 85, "severity": "warning",
        "summary": "Container {{ $labels.container_name }} memory at {{ humanize $values.A.Value }}% of its limit",
        "description": "Container memory above 85% of its limit for 2 minutes.",
    },
    {
        "uid": "oncall-container-restarted", "title": "ContainerRestarted", "for": "0s",
        "expr": "min by (container_name) (container_uptime_seconds)",
        "op": "lt", "threshold": 180, "severity": "warning",
        "summary": "Container {{ $labels.container_name }} restarted {{ humanize $values.A.Value }}s ago",
        "description": "Container uptime below 3 minutes: it crashed, was restarted, or was redeployed.",
    },
    {
        "uid": "oncall-synthetic-frontend", "title": "FrontendSyntheticCheckFailing", "for": "1m",
        "expr": 'max by (http_url) (httpcheck_status{http_status_class="2xx"})',
        "op": "lt", "threshold": 1, "severity": "critical",
        "summary": "Synthetic HTTP check on {{ $labels.http_url }} is not returning 2xx",
        "description": "The collector's HTTP check against the storefront proxy failed for 1 minute.",
    },
]


def rule(r):
    return {
        "uid": r["uid"], "title": r["title"], "condition": "C",
        "data": [
            {"refId": "A", "relativeTimeRange": {"from": 600, "to": 0}, "datasourceUid": "webstore-metrics",
             "model": {"editorMode": "code", "expr": r["expr"], "instant": True, "range": False,
                       "intervalMs": 1000, "maxDataPoints": 43200, "refId": "A"}},
            {"refId": "C", "datasourceUid": "__expr__",
             "model": {"type": "threshold", "expression": "A", "refId": "C",
                       "datasource": {"type": "__expr__", "uid": "__expr__"},
                       "conditions": [{"evaluator": {"type": r["op"], "params": [r["threshold"]]}}]}},
        ],
        "noDataState": "OK", "execErrState": "Error", "for": r["for"],
        "labels": {"severity": r["severity"], "env": "demo"},
        "annotations": {"summary": r["summary"], "description": r["description"]},
        "isPaused": False,
    }


doc = {"apiVersion": 1, "groups": [{"orgId": 1, "name": "OnCallTriage.30s", "folder": "OnCallTriage",
                                     "interval": "30s", "rules": [rule(r) for r in RULES]}]}
out = Path(sys.argv[1])
out.write_text(json.dumps(doc, indent=2), encoding="utf-8")  # JSON is valid YAML
print("wrote", out)
