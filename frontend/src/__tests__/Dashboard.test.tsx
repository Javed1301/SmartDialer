import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { api, loadSession, saveSession } from '../api/client';
import { AgentsPage, ProvidersPage } from '../pages/OperationsPages';
import { ApprovalQueuePage, BenchmarksPage, MLInsightsPage } from '../pages/IntelligencePages';

if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class ResizeObserver {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
}

describe('SmartDialer Dashboard Critical Views', () => {
  it('renders AgentAvailability with RESERVED, CONNECTED, and AGENT_OCCUPANCY_UNKNOWN', () => {
    render(
      <AgentsPage
        agents={[
          { id: 1, name: 'A1', status: 'AVAILABLE', campaign_id: 1, current_call_id: null, last_heartbeat_at: null },
          { id: 2, name: 'A2', status: 'CONNECTED', campaign_id: 1, current_call_id: 10, last_heartbeat_at: null },
          { id: 3, name: 'A3', status: 'RESERVED', campaign_id: 1, current_call_id: 11, last_heartbeat_at: null },
          { id: 4, name: 'A4', status: 'AGENT_OCCUPANCY_UNKNOWN', campaign_id: 1, current_call_id: 12, last_heartbeat_at: null },
        ]}
        presence={{ campaign_id: 1, fresh_available_agents: 1, source: 'redis', heartbeat_timeout_seconds: 45 }}
      />,
    );
    expect(screen.getByText('Connected / Reserved')).toBeInTheDocument();
    expect(screen.getByText('AGENT_OCCUPANCY_UNKNOWN')).toBeInTheDocument();
    expect(screen.getByText('Source: redis')).toBeInTheDocument();
  });

  it('renders ProviderHealth using latency_ms (not 0ms bug)', () => {
    render(
      <ProvidersPage
        providerHealth={{
          overall_provider_health: 'HEALTHY',
          circuit_states: { mock_a: 'CLOSED' },
          timestamp: '2026-12-20T00:00:00Z',
          providers: {
            mock_a: {
              provider_name: 'mock_a',
              is_healthy: true,
              circuit_state: 'CLOSED',
              latency_ms: 142.5,
              error_rate: 0.02,
              consecutive_failures: 0,
              timeout_count: 0,
              open_transitions_count: 0,
              narrative: 'Healthy',
              identified_issues: [],
            },
          },
        }}
      />,
    );
    expect(screen.getByText('142.5 ms')).toBeInTheDocument();
  });

  it('renders Benchmarks with accurate negative delta and FAIL on non-zero violations', () => {
    const { rerender } = render(
      <BenchmarksPage
        activeTab="progressive_vs_predictive"
        onSelectTab={vi.fn()}
        benchmarkData={{
          progressive: { agent_utilization: 0.6312 },
          predictive: { agent_utilization: 0.2468 },
          comparison: { utilization_delta: -0.3844, connected_calls_delta: -45 },
        }}
      />,
    );
    expect(screen.getByText('-38.44%')).toBeInTheDocument();
    expect(screen.queryByText('+-38.44%')).not.toBeInTheDocument();

    rerender(
      <BenchmarksPage
        activeTab="scenario_a"
        onSelectTab={vi.fn()}
        benchmarkData={{
          agent_utilization: 0.22,
          call_metrics: { answered: 10, attempted: 50 },
          pacing_metrics: { rejected_proposals: 5, progressive_fallbacks: 1 },
          safety_invariants: { overdial_violations: 2, double_reservations: 0, unassigned_answers: 0, orphan_answered_calls: 0 },
        }}
      />,
    );
    expect(screen.getByText('FAIL')).toBeInTheDocument();
  });

  it('renders MLInsights synthetic disclosure and EWMA_FALLBACK badge', () => {
    render(
      <MLInsightsPage
        status={{
          model_ready: false,
          model_version: 'answer_prob_v1',
          algorithm: 'LogisticRegression',
          is_synthetic_data: true,
          active_source: 'EWMA_FALLBACK',
          load_error: 'MODEL_UNAVAILABLE',
          drift_detected: false,
          drift_reason: null,
          total_predictions: 0,
          ml_predictions_count: 0,
          ewma_fallback_count: 0,
        }}
        metrics={{
          is_synthetic_data: true,
          dataset_note: 'Synthetic dataset note',
          model_version: 'answer_prob_v1',
          algorithm: 'LogisticRegression',
          constant_baseline_brier: 0.23,
          winner_metrics: { roc_auc: 0.7042, brier_score: 0.2033, ece: 0.0169, calibration_bins: [] },
          candidates: {},
        }}
        drift={null}
      />,
    );
    expect(screen.getByText(/SYNTHETIC DATA DISCLOSURE/i)).toBeInTheDocument();
    expect(screen.getByText('EWMA_FALLBACK')).toBeInTheDocument();
  });

  it('hides approval buttons for viewer role in ApprovalQueuePage', () => {
    render(
      <ApprovalQueuePage
        role="viewer"
        stats={{ pending_count: 1, approved_count: 0, rejected_count: 0, auto_triaged_investigations: 4, escalated_investigations: 1, autonomous_ratio: 0.8 }}
        onDecide={vi.fn()}
        approvals={[
          {
            approval_id: 'apr_123',
            investigation_id: 'inv_123',
            campaign_id: 1,
            call_id: 55,
            risk_level: 'HIGH',
            action_type: 'INVESTIGATE_RECONCILIATION',
            proposed_payload_json: '{}',
            rationale: 'Call 55 stuck in SUBMISSION_UNKNOWN',
            status: 'PENDING',
            decided_by: null,
            decision_note: null,
            decided_at: null,
            feedback_score: null,
            created_at: '2026-12-20T00:00:00Z',
          },
        ]}
      />,
    );
    expect(screen.getByText('apr_123')).toBeInTheDocument();
    expect(screen.queryByText('Approve')).not.toBeInTheDocument();
  });

  it('allows supervisor role to Approve in ApprovalQueuePage', async () => {
    const onDecide = vi.fn().mockResolvedValue(undefined);
    render(
      <ApprovalQueuePage
        role="supervisor"
        stats={{ pending_count: 1, approved_count: 0, rejected_count: 0, auto_triaged_investigations: 4, escalated_investigations: 1, autonomous_ratio: 0.8 }}
        onDecide={onDecide}
        approvals={[
          {
            approval_id: 'apr_456',
            investigation_id: 'inv_456',
            campaign_id: 1,
            call_id: 77,
            risk_level: 'HIGH',
            action_type: 'INVESTIGATE_RECONCILIATION',
            proposed_payload_json: '{}',
            rationale: 'Call 77 stuck in SUBMISSION_UNKNOWN',
            status: 'PENDING',
            decided_by: null,
            decision_note: null,
            decided_at: null,
            feedback_score: null,
            created_at: '2026-12-20T00:00:00Z',
          },
        ]}
      />,
    );
    const approveBtn = screen.getByRole('button', { name: /Approve/i });
    expect(approveBtn).toBeInTheDocument();
    fireEvent.click(approveBtn);
    expect(onDecide).toHaveBeenCalledWith('apr_456', true, '');
  });

  it('clears stored session on HTTP 401 from authenticated API client', async () => {
    saveSession({ access_token: 'expired-jwt', username: 'sup', role: 'supervisor' });
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: 'Invalid token' }), { status: 401 }),
    );
    await expect(api.getDialerStatus()).rejects.toThrow('Invalid token');
    expect(loadSession()).toBeNull();
    fetchSpy.mockRestore();
  });
});
