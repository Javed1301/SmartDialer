export type UserRole = 'admin' | 'supervisor' | 'viewer';

export interface AuthSession {
  access_token: string;
  username: string;
  role: UserRole;
}

export interface ReadinessResponse {
  status: 'READY' | 'DEGRADED' | 'NOT_READY';
  database: 'ok' | 'error';
  redis: 'ok' | 'degraded';
  recovery_service_running: boolean;
  outbox_dispatcher_running: boolean;
  campaign_scheduler_running: boolean;
  registered_providers: string[];
}

export interface DialerStatusResponse {
  status: string;
  active_campaigns: number;
  total_agents: number;
  available_agents: number;
  active_calls: number;
  reconciliation_calls: number;
  recovery_service_running: boolean;
}

export interface Campaign {
  id: number;
  name: string;
  status: 'ACTIVE' | 'PAUSED' | 'COMPLETED' | 'ARCHIVED';
  dialing_mode: 'PROGRESSIVE' | 'PREDICTIVE';
  max_concurrent_calls: number;
  target_abandonment_rate: number;
  max_attempts_per_borrower: number;
  cooldown_period_seconds: number;
  provider_name: string | null;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface DialerRunResponse {
  campaign_id: number;
  decision: 'APPROVE' | 'REDUCE' | 'REJECT' | 'PROGRESSIVE_FALLBACK';
  proposed_calls: number;
  authorized_calls: number;
  allocated_calls: number;
  available_agents: number;
  ringing_calls: number;
  reason: string;
  decision_timestamp: string;
  allocated_call_ids: number[];
}

export interface CallActivityItem {
  id: number;
  campaign_id: number;
  agent_id: number | null;
  borrower_id: number;
  borrower_name_masked: string;
  borrower_phone_masked: string;
  borrower_attempt_count: number;
  provider_name: string | null;
  provider_call_id: string | null;
  status: string;
  failure_reason: string | null;
  dispatched_at: string | null;
  initiated_at: string | null;
  answered_at: string | null;
  completed_at: string | null;
  created_at: string;
}

export interface CallListResponse {
  items: CallActivityItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface AgentItem {
  id: number;
  name: string;
  status:
    | 'OFFLINE'
    | 'AVAILABLE'
    | 'RESERVED'
    | 'DIALING'
    | 'BRIDGING'
    | 'CONNECTED'
    | 'WRAP_UP'
    | 'PAUSED'
    | 'AGENT_OCCUPANCY_UNKNOWN';
  campaign_id: number | null;
  current_call_id: number | null;
  last_heartbeat_at: string | null;
}

export interface AgentPresenceResponse {
  campaign_id: number;
  fresh_available_agents: number;
  source: 'redis' | 'database_fallback';
  heartbeat_timeout_seconds: number;
}

export interface ProviderMetrics {
  provider_name: string;
  is_healthy: boolean;
  circuit_state: string;
  latency_ms: number;
  error_rate: number;
  consecutive_failures: number;
  timeout_count: number;
  open_transitions_count: number;
  narrative: string;
  identified_issues: string[];
}

export interface ProviderHealthResponse {
  providers: Record<string, ProviderMetrics>;
  circuit_states: Record<string, string>;
  overall_provider_health: string;
  timestamp: string;
}

export interface SafetyAuditResponse {
  overall_status: string;
  invariants_audited: string[];
  findings: Array<{ code: string; title: string; description: string; severity: string }>;
  recommendations: Array<{ title: string; suggested_next_step: string; is_executable: boolean }>;
  timestamp: string;
  correlation_id: string;
}

export interface ConsolidatedReportResponse {
  report_id: string;
  campaign_id: number | null;
  timestamp: string;
  overall_status: string;
  agent_results: Record<
    string,
    {
      agent_name: string;
      status: string;
      findings: Array<{ code: string; title: string; description: string; severity: string }>;
      confidence: number;
    }
  >;
  active_alerts: Array<{
    alert_id: string;
    anomaly_type: string;
    severity: string;
    summary: string;
    status: string;
  }>;
}

export interface ReconciliationResponse {
  unresolved_count: number;
  quarantined_agents_count: number;
  under_reconciliation_borrowers_count: number;
  oldest_unresolved_seconds: number;
  cases: Array<{
    call_id: number;
    provider_name: string;
    call_status: string;
    agent_status: string;
    age_seconds: number;
    recommended_investigation_step: string;
  }>;
}

export interface MLStatusResponse {
  model_ready: boolean;
  model_version: string;
  algorithm: string | null;
  is_synthetic_data: boolean;
  active_source: 'ML' | 'EWMA_FALLBACK';
  load_error: string | null;
  drift_detected: boolean;
  drift_reason: string | null;
  total_predictions: number;
  ml_predictions_count: number;
  ewma_fallback_count: number;
}

export interface MLMetricsResponse {
  is_synthetic_data: boolean;
  dataset_note: string;
  model_version: string;
  algorithm: string | null;
  constant_baseline_brier: number | null;
  winner_metrics: {
    roc_auc?: number;
    brier_score?: number;
    log_loss?: number;
    ece?: number;
    precision_at_50?: number;
    recall_at_50?: number;
    positive_rate?: number;
    calibration_bins?: Array<{ mean_predicted: number; fraction_positive: number }>;
  };
  candidates: Record<string, Record<string, unknown>>;
}

export interface MLDriftResponse {
  is_drifted: boolean;
  reason: string | null;
  resolved_sample_count: number;
  rolling_brier_score: number | null;
  baseline_brier_score: number | null;
  calibration_gap: number | null;
  feature_psi: Record<string, number>;
  max_psi: number;
}

export interface AgentInvestigation {
  investigation_id: string;
  thread_id: string;
  campaign_id: number | null;
  trigger_type: string;
  mode: 'LLM' | 'DETERMINISTIC_FALLBACK';
  model_name: string;
  langfuse_trace_id: string | null;
  risk_level: 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL';
  disposition: 'AUTO_TRIAGED' | 'ESCALATED_HITL';
  summary: string;
  root_cause: string;
  recommended_action: string;
  referenced_call_ids_json: string;
  confidence: number;
  latency_ms: number;
  created_at: string;
}

export interface AgenticStatusResponse {
  llm_provider: string;
  langfuse_enabled: boolean;
  agent_sweep_running: boolean;
  total_investigations: number;
  auto_triaged_count: number;
  escalated_count: number;
  latest_eval_summary: {
    total_scenarios: number;
    passed_scenarios: number;
    hallucinated_call_id_rate: number;
    pii_leak_rate: number;
    guardrail_enforcement_rate: number;
    escalation_accuracy: number;
  } | null;
}

export interface ApprovalItem {
  approval_id: string;
  investigation_id: string;
  campaign_id: number | null;
  call_id: number | null;
  risk_level: 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL';
  action_type: string;
  proposed_payload_json: string;
  rationale: string;
  status: 'PENDING' | 'APPROVED' | 'REJECTED' | 'EXPIRED';
  decided_by: string | null;
  decision_note: string | null;
  decided_at: string | null;
  feedback_score: number | null;
  created_at: string;
}

export interface ApprovalStats {
  pending_count: number;
  approved_count: number;
  rejected_count: number;
  auto_triaged_investigations: number;
  escalated_investigations: number;
  autonomous_ratio: number;
}
