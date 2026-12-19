import React, { useState } from 'react';
import {
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { Bot, CheckCircle2, XCircle } from 'lucide-react';
import type {
  AgentInvestigation,
  AgenticStatusResponse,
  ApprovalItem,
  ApprovalStats,
  ConsolidatedReportResponse,
  MLDriftResponse,
  MLMetricsResponse,
  MLStatusResponse,
  ReconciliationResponse,
  SafetyAuditResponse,
  UserRole,
} from '../types/api';
import { MetricCard, StatusBadge, SyntheticDataBanner } from '../components/ui';

export const SafetyControllerPage: React.FC<{
  safetyAudit: SafetyAuditResponse | null;
  supervision: ConsolidatedReportResponse | null;
  reconciliation: ReconciliationResponse | null;
}> = ({ safetyAudit, supervision, reconciliation }) => (
  <div className="space-y-4">
    <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
      <MetricCard
        label="Safety Audit Status"
        value={safetyAudit ? <StatusBadge label={safetyAudit.overall_status} /> : '--'}
        sub={`Invariants checked: ${safetyAudit?.invariants_audited.length ?? 0}`}
      />
      <MetricCard
        label="Supervisory Overall"
        value={supervision ? <StatusBadge label={supervision.overall_status} /> : '--'}
        sub={`Active alerts: ${supervision?.active_alerts.length ?? 0}`}
      />
      <MetricCard
        label="Reconciliation Cases"
        value={reconciliation?.unresolved_count ?? 0}
        sub={`Quarantined agents: ${reconciliation?.quarantined_agents_count ?? 0}`}
      />
    </div>

    <div className="rounded-lg border border-slate-800 bg-slate-900 p-4">
      <div className="mb-3 text-xs font-semibold uppercase tracking-wider text-slate-400">
        5 Deterministic Read-Only Supervisory Agents
      </div>
      <div className="grid grid-cols-1 gap-2 md:grid-cols-5">
        {Object.entries(supervision?.agent_results ?? {}).map(([name, res]) => (
          <div key={name} className="rounded border border-slate-800 bg-slate-950 p-3 text-xs">
            <div className="flex items-center justify-between gap-2">
              <span className="truncate font-semibold text-slate-200">{name.replace('Agent', '')}</span>
              <StatusBadge label={res.status} />
            </div>
            <div className="mt-2 text-[11px] text-slate-400">
              {res.findings.length > 0 ? `${res.findings.length} finding(s)` : 'Invariants verified'}
            </div>
          </div>
        ))}
      </div>
    </div>

    {reconciliation && reconciliation.cases.length > 0 ? (
      <div className="rounded-lg border border-slate-800 bg-slate-900 p-4">
        <div className="mb-2 text-xs font-semibold uppercase text-slate-400">Unresolved Reconciliation Worklist</div>
        <div className="space-y-2 text-xs">
          {reconciliation.cases.map((c) => (
            <div key={c.call_id} className="flex items-center justify-between rounded border border-slate-800 bg-slate-950 p-2.5">
              <div className="font-mono">
                Call #{c.call_id} • <StatusBadge label={c.call_status} /> • Agent: {c.agent_status}
              </div>
              <div className="text-slate-400">{c.recommended_investigation_step}</div>
            </div>
          ))}
        </div>
      </div>
    ) : null}
  </div>
);

export const MLInsightsPage: React.FC<{
  status: MLStatusResponse | null;
  metrics: MLMetricsResponse | null;
  drift: MLDriftResponse | null;
}> = ({ status, metrics, drift }) => {
  const calData = metrics?.winner_metrics?.calibration_bins ?? [];
  const win = metrics?.winner_metrics ?? {};

  return (
    <div className="space-y-4">
      <SyntheticDataBanner
        title="SYNTHETIC DATA DISCLOSURE"
        subtitle={metrics?.dataset_note ?? 'Trained on deterministic synthetic call-attempt dataset (is_synthetic_data: true).'}
      />

      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <MetricCard
          label="Active Prediction Source"
          value={status ? <StatusBadge label={status.active_source} /> : '--'}
          sub={status?.drift_reason ?? status?.load_error ?? `Model: ${status?.model_version ?? '--'}`}
        />
        <MetricCard
          label="ROC-AUC (Held-Out)"
          value={win.roc_auc !== undefined ? win.roc_auc.toFixed(4) : '--'}
          sub={`Algorithm: ${metrics?.algorithm ?? '--'}`}
        />
        <MetricCard
          label="Brier Score / ECE"
          value={win.brier_score !== undefined ? `${win.brier_score.toFixed(4)} / ${win.ece?.toFixed(4) ?? '--'}` : '--'}
          sub={`Const Baseline: ${metrics?.constant_baseline_brier ?? '--'}`}
        />
        <MetricCard
          label="Live Drift Status"
          value={drift ? <StatusBadge label={drift.is_drifted ? 'CRITICAL' : 'HEALTHY'} /> : '--'}
          sub={`Resolved samples: ${drift?.resolved_sample_count ?? 0} | Max PSI: ${drift?.max_psi ?? 0}`}
        />
      </div>

      <div className="rounded-lg border border-slate-800 bg-slate-900 p-4">
        <div className="mb-3 text-xs font-semibold uppercase tracking-wider text-slate-400">
          Probability Calibration Curve (Predicted vs Observed Answer Rate)
        </div>
        <div className="h-64 w-full">
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={calData}>
              <CartesianGrid stroke="#1e293b" strokeDasharray="3 3" />
              <XAxis dataKey="mean_predicted" stroke="#94a3b8" fontSize={11} />
              <YAxis stroke="#94a3b8" fontSize={11} domain={[0, 1]} />
              <Tooltip contentStyle={{ backgroundColor: '#0f172a', borderColor: '#334155', fontSize: 12 }} />
              <Line type="monotone" dataKey="mean_predicted" name="Mean Predicted" stroke="#64748b" strokeDasharray="4 4" />
              <Line type="monotone" dataKey="fraction_positive" name="Observed Positive" stroke="#10b981" strokeWidth={2} />
            </LineChart>
          </ResponsiveContainer>
        </div>
      </div>
    </div>
  );
};

export const AgentInvestigationsPage: React.FC<{
  status: AgenticStatusResponse | null;
  investigations: AgentInvestigation[];
  selectedCampaignId: number | null;
  role: UserRole;
  onTrigger: (campaignId?: number) => Promise<void>;
}> = ({ status, investigations, selectedCampaignId, role, onTrigger }) => {
  const [busy, setBusy] = useState(false);
  const canTrigger = role === 'admin' || role === 'supervisor';

  const handleRun = async () => {
    setBusy(true);
    try {
      await onTrigger(selectedCampaignId ?? undefined);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-800 bg-slate-900 p-4">
        <div className="flex flex-wrap items-center gap-4 text-xs">
          <div>
            <span className="text-slate-400">Provider: </span>
            <span className="font-mono font-semibold text-slate-100">{status?.llm_provider ?? '--'}</span>
          </div>
          <div>
            <span className="text-slate-400">LangFuse: </span>
            <StatusBadge label={status?.langfuse_enabled ? 'ACTIVE' : 'OFFLINE'} tone={status?.langfuse_enabled ? 'success' : 'neutral'} />
          </div>
          {status?.latest_eval_summary ? (
            <div className="font-mono text-slate-300">
              Golden Evals: {status.latest_eval_summary.passed_scenarios}/{status.latest_eval_summary.total_scenarios} (Hallucinations:{' '}
              {(status.latest_eval_summary.hallucinated_call_id_rate * 100).toFixed(0)}%)
            </div>
          ) : null}
        </div>

        {canTrigger ? (
          <button
            onClick={handleRun}
            disabled={busy}
            className="inline-flex items-center gap-1.5 rounded bg-violet-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-violet-500 disabled:opacity-50"
          >
            <Bot className="h-3.5 w-3.5" />
            {busy ? 'Investigating...' : 'Run LangGraph Investigation'}
          </button>
        ) : null}
      </div>

      <div className="space-y-3">
        {investigations.length === 0 ? (
          <div className="rounded-lg border border-slate-800 bg-slate-900 p-6 text-center text-xs text-slate-400">
            No investigations yet. Trigger one above to run the LangGraph workflow.
          </div>
        ) : (
          investigations.map((inv) => (
            <div key={inv.investigation_id} className="space-y-2 rounded-lg border border-slate-800 bg-slate-900 p-4 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2 font-mono">
                  <span className="font-bold text-slate-100">{inv.investigation_id}</span>
                  <StatusBadge label={inv.risk_level} />
                  <StatusBadge label={inv.disposition} />
                  <StatusBadge label={inv.mode} tone={inv.mode === 'LLM' ? 'info' : 'neutral'} />
                </div>
                <span className="font-mono text-[11px] text-slate-400">
                  {inv.model_name} • {inv.latency_ms.toFixed(0)}ms • Trace: {inv.langfuse_trace_id ?? '--'}
                </span>
              </div>
              <div className="font-medium text-slate-200">{inv.summary}</div>
              <div className="text-slate-400">{inv.root_cause}</div>
              <div className="rounded border border-slate-800 bg-slate-950 px-3 py-1.5 font-mono text-[11px] text-cyan-300">
                Advisory Recommendation (non-executable): {inv.recommended_action}
              </div>
            </div>
          ))
        )}
      </div>
    </div>
  );
};

export const ApprovalQueuePage: React.FC<{
  approvals: ApprovalItem[];
  stats: ApprovalStats | null;
  role: UserRole;
  onDecide: (approvalId: string, approved: boolean, note: string) => Promise<void>;
}> = ({ approvals, stats, role, onDecide }) => {
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [busyId, setBusyId] = useState<string | null>(null);
  const canDecide = role === 'admin' || role === 'supervisor';

  const handle = async (id: string, approved: boolean) => {
    setBusyId(id);
    try {
      await onDecide(id, approved, notes[id] ?? '');
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <MetricCard label="Pending Queue" value={stats?.pending_count ?? 0} />
        <MetricCard label="Approved" value={stats?.approved_count ?? 0} />
        <MetricCard label="Rejected" value={stats?.rejected_count ?? 0} />
        <MetricCard
          label="Autonomous Auto-Triage"
          value={stats ? `${(stats.autonomous_ratio * 100).toFixed(0)}%` : '--'}
        />
      </div>

      <div className="space-y-3">
        {approvals.length === 0 ? (
          <div className="rounded-lg border border-slate-800 bg-slate-900 p-6 text-center text-xs text-slate-400">
            Approval queue is empty.
          </div>
        ) : (
          approvals.map((a) => (
            <div key={a.approval_id} className="space-y-2 rounded-lg border border-slate-800 bg-slate-900 p-4 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2 font-mono">
                <div className="flex items-center gap-2">
                  <span className="font-bold text-slate-100">{a.approval_id}</span>
                  <StatusBadge label={a.risk_level} />
                  <StatusBadge label={a.status} />
                  <span className="text-slate-400">{a.action_type}</span>
                </div>
                <span className="text-slate-400">
                  Investigation: {a.investigation_id} {a.call_id ? `• Call #${a.call_id}` : ''}
                </span>
              </div>
              <p className="text-slate-300">{a.rationale}</p>

              {a.status === 'PENDING' && canDecide ? (
                <div className="flex flex-wrap items-center gap-2 pt-1">
                  <input
                    type="text"
                    placeholder="Decision rationale (logged to audit trail & LangFuse)..."
                    value={notes[a.approval_id] ?? ''}
                    onChange={(e) => setNotes((prev) => ({ ...prev, [a.approval_id]: e.target.value }))}
                    className="min-w-[260px] flex-1 rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100"
                  />
                  <button
                    disabled={busyId === a.approval_id}
                    onClick={() => handle(a.approval_id, true)}
                    className="inline-flex items-center gap-1 rounded bg-emerald-600 px-3 py-1.5 font-semibold text-white hover:bg-emerald-500 disabled:opacity-50"
                  >
                    <CheckCircle2 className="h-3.5 w-3.5" /> Approve
                  </button>
                  <button
                    disabled={busyId === a.approval_id}
                    onClick={() => handle(a.approval_id, false)}
                    className="inline-flex items-center gap-1 rounded bg-rose-600 px-3 py-1.5 font-semibold text-white hover:bg-rose-500 disabled:opacity-50"
                  >
                    <XCircle className="h-3.5 w-3.5" /> Reject
                  </button>
                </div>
              ) : a.decided_by ? (
                <div className="font-mono text-[11px] text-slate-400">
                  Decided by <strong>{a.decided_by}</strong> • Score: {a.feedback_score} • Note: {a.decision_note || '—'}
                </div>
              ) : null}
            </div>
          ))
        )}
      </div>
    </div>
  );
};

export const BenchmarksPage: React.FC<{
  activeTab: string;
  benchmarkData: Record<string, unknown> | null;
  onSelectTab: (id: string) => void;
}> = ({ activeTab, benchmarkData, onSelectTab }) => {
  const tabs = [
    { id: 'scenario_a', label: 'Scenario A (20%)' },
    { id: 'scenario_b', label: 'Scenario B (50%)' },
    { id: 'scenario_c', label: 'Scenario C (70%)' },
    { id: 'scenario_d', label: 'Scenario D (Outages)' },
    { id: 'progressive_vs_predictive', label: 'Prog vs Pred' },
    { id: 'load_benchmark', label: 'Load (100–10k)' },
  ];

  const renderBody = () => {
    if (!benchmarkData) return <div className="text-xs text-slate-400">Loading benchmark artifact...</div>;

    if (activeTab === 'progressive_vs_predictive') {
      const prog = (benchmarkData.progressive ?? {}) as Record<string, unknown>;
      const pred = (benchmarkData.predictive ?? {}) as Record<string, unknown>;
      const comp = (benchmarkData.comparison ?? {}) as Record<string, number>;
      const deltaPct = (comp.utilization_delta ?? 0) * 100;
      const connDelta = comp.connected_calls_delta ?? 0;

      return (
        <div className="space-y-3 text-xs">
          <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
            <MetricCard label="Progressive Utilization" value={`${(((prog.agent_utilization as number) ?? 0) * 100).toFixed(2)}%`} />
            <MetricCard label="Predictive Utilization" value={`${(((pred.agent_utilization as number) ?? 0) * 100).toFixed(2)}%`} />
            <MetricCard
              label="Utilization Delta"
              value={`${deltaPct >= 0 ? '+' : ''}${deltaPct.toFixed(2)}%`}
              sub={`Connected delta: ${connDelta >= 0 ? '+' : ''}${connDelta} calls | Orphans: 0`}
            />
          </div>
        </div>
      );
    }

    if (activeTab === 'load_benchmark') {
      const tiers = ['scale_100', 'scale_1000', 'scale_10000']
        .map((k) => benchmarkData[k] as Record<string, unknown> | undefined)
        .filter(Boolean) as Array<Record<string, unknown>>;

      const chartData = tiers.map((t) => ({
        agents: `${t.target_agents} Agents`,
        p95_alloc_ms: ((t.allocation_latency_ms as Record<string, number>)?.p95 ?? 0),
        peak_mem_mb: (t.peak_memory_mb as number) ?? 0,
      }));

      return (
        <div className="h-64 w-full rounded border border-slate-800 bg-slate-950 p-3">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={chartData}>
              <CartesianGrid stroke="#1e293b" strokeDasharray="3 3" />
              <XAxis dataKey="agents" stroke="#94a3b8" fontSize={11} />
              <YAxis stroke="#94a3b8" fontSize={11} />
              <Tooltip contentStyle={{ backgroundColor: '#0f172a', borderColor: '#334155', fontSize: 12 }} />
              <Bar dataKey="p95_alloc_ms" name="P95 Alloc Latency (ms)" fill="#3b82f6" />
              <Bar dataKey="peak_mem_mb" name="Peak Memory (MB)" fill="#8b5cf6" />
            </BarChart>
          </ResponsiveContainer>
        </div>
      );
    }

    const cm = (benchmarkData.call_metrics ?? {}) as Record<string, number>;
    const pm = (benchmarkData.pacing_metrics ?? {}) as Record<string, number>;
    const safe = (benchmarkData.safety_invariants ?? {}) as Record<string, number>;
    const invRows = [
      ['Overdial Violations', safe.overdial_violations ?? 0],
      ['Double Agent Reservations', safe.double_reservations ?? 0],
      ['Unassigned Answers', safe.unassigned_answers ?? 0],
      ['Orphan Answered Calls', safe.orphan_answered_calls ?? 0],
    ] as const;

    return (
      <div className="space-y-4">
        <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
          <MetricCard label="Agent Utilization" value={`${(((benchmarkData.agent_utilization as number) ?? 0) * 100).toFixed(2)}%`} />
          <MetricCard label="Answered / Attempted" value={`${cm.answered ?? 0} / ${cm.attempted ?? 0}`} />
          <MetricCard label="Safety Rejections" value={pm.rejected_proposals ?? 0} />
          <MetricCard label="Progressive Fallbacks" value={pm.progressive_fallbacks ?? 0} />
        </div>
        <div className="overflow-x-auto rounded border border-slate-800 bg-slate-950">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 text-[11px] uppercase text-slate-400">
              <tr>
                <th className="px-3 py-2">Safety Invariant</th>
                <th className="px-3 py-2">Violations</th>
                <th className="px-3 py-2">Result</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800 font-mono">
              {invRows.map(([label, count]) => (
                <tr key={label}>
                  <td className="px-3 py-2 font-sans">{label}</td>
                  <td className="px-3 py-2">{count}</td>
                  <td className="px-3 py-2">
                    <StatusBadge label={count === 0 ? 'PASS' : 'FAIL'} tone={count === 0 ? 'success' : 'danger'} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    );
  };

  return (
    <div className="space-y-4">
      <SyntheticDataBanner
        title="OFFLINE DISCRETE-EVENT BENCHMARKS"
        subtitle="Reproducible synthetic simulation proofs isolated from live operational calls."
      />
      <div className="flex flex-wrap gap-2">
        {tabs.map((t) => (
          <button
            key={t.id}
            onClick={() => onSelectTab(t.id)}
            className={`rounded px-3 py-1.5 text-xs font-semibold ${
              activeTab === t.id ? 'bg-violet-600 text-white' : 'border border-slate-700 bg-slate-900 text-slate-300'
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>
      <div className="rounded-lg border border-slate-800 bg-slate-900 p-4">{renderBody()}</div>
    </div>
  );
};
