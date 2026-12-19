"""Prometheus metrics registry for SmartDialer operational and AI observability."""
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

# Use a dedicated registry so repeated create_app() calls in tests never duplicate collectors
METRICS_REGISTRY = CollectorRegistry(auto_describe=True)

DIALER_CYCLES_TOTAL = Counter(
    "smartdialer_dialer_cycles_total",
    "Total dialer cycles executed",
    ["decision"],
    registry=METRICS_REGISTRY,
)

CALLS_ALLOCATED_TOTAL = Counter(
    "smartdialer_calls_allocated_total",
    "Total calls atomically allocated to outbox",
    ["campaign_id"],
    registry=METRICS_REGISTRY,
)

OUTBOX_DISPATCH_TOTAL = Counter(
    "smartdialer_outbox_dispatch_total",
    "Total outbox dispatch attempts by final status",
    ["status", "provider"],
    registry=METRICS_REGISTRY,
)

OUTBOX_DISPATCH_LATENCY_SECONDS = Histogram(
    "smartdialer_outbox_dispatch_latency_seconds",
    "Outbox provider dispatch latency in seconds",
    ["provider"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
    registry=METRICS_REGISTRY,
)

WEBHOOK_EVENTS_TOTAL = Counter(
    "smartdialer_webhook_events_total",
    "Total inbound provider webhooks processed",
    ["provider", "outcome"],
    registry=METRICS_REGISTRY,
)

RECOVERY_SWEEPS_TOTAL = Counter(
    "smartdialer_recovery_sweeps_total",
    "Total recovery daemon sweeps completed",
    ["status"],
    registry=METRICS_REGISTRY,
)

SCHEDULER_TICKS_TOTAL = Counter(
    "smartdialer_scheduler_ticks_total",
    "Total campaign scheduler cycle executions",
    ["status"],
    registry=METRICS_REGISTRY,
)

WORKER_UP = Gauge(
    "smartdialer_worker_up",
    "Whether a SmartDialer background worker loop is running (1=up, 0=down)",
    ["worker"],
    registry=METRICS_REGISTRY,
)

REDIS_HITS_TOTAL = Counter(
    "smartdialer_redis_hits_total",
    "Total Redis cache/presence hits",
    ["namespace"],
    registry=METRICS_REGISTRY,
)

REDIS_MISSES_TOTAL = Counter(
    "smartdialer_redis_misses_total",
    "Total Redis cache/presence misses",
    ["namespace"],
    registry=METRICS_REGISTRY,
)

REDIS_ERRORS_TOTAL = Counter(
    "smartdialer_redis_errors_total",
    "Total Redis operation errors (gracefully degraded)",
    ["operation"],
    registry=METRICS_REGISTRY,
)

RATE_LIMIT_REJECTED_TOTAL = Counter(
    "smartdialer_rate_limit_rejected_total",
    "Total requests rejected by Redis rate limiter (HTTP 429)",
    ["route"],
    registry=METRICS_REGISTRY,
)

ML_PREDICTIONS_TOTAL = Counter(
    "smartdialer_ml_predictions_total",
    "Total ML answer-probability evaluations by effective source",
    ["source"],
    registry=METRICS_REGISTRY,
)

ML_DRIFT_ACTIVE = Gauge(
    "smartdialer_ml_drift_active",
    "Whether ML drift monitor has tripped EWMA fallback (1=drifted, 0=healthy)",
    registry=METRICS_REGISTRY,
)

ML_INFERENCE_LATENCY_SECONDS = Histogram(
    "smartdialer_ml_inference_latency_seconds",
    "ML answer-probability inference latency in seconds",
    buckets=(0.0005, 0.001, 0.005, 0.01, 0.025, 0.05, 0.1),
    registry=METRICS_REGISTRY,
)

AGENT_RUNS_TOTAL = Counter(
    "smartdialer_agent_runs_total",
    "Total LangGraph investigation runs by mode and disposition",
    ["mode", "disposition"],
    registry=METRICS_REGISTRY,
)

AGENT_GUARDRAIL_BLOCKS_TOTAL = Counter(
    "smartdialer_agent_guardrail_blocks_total",
    "Total guardrail violations caught and sanitized in agent outputs",
    registry=METRICS_REGISTRY,
)

AGENT_LATENCY_SECONDS = Histogram(
    "smartdialer_agent_latency_seconds",
    "LangGraph investigation end-to-end latency in seconds",
    buckets=(0.01, 0.05, 0.1, 0.5, 1.0, 2.5, 5.0, 10.0, 20.0),
    registry=METRICS_REGISTRY,
)


def render_metrics() -> tuple[bytes, str]:
    """Serialize all SmartDialer Prometheus metrics."""
    return generate_latest(METRICS_REGISTRY), CONTENT_TYPE_LATEST
