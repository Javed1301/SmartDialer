import React, { useState } from 'react';
import { Play, Pause, Zap } from 'lucide-react';
import type {
  AgentItem,
  AgentPresenceResponse,
  ApprovalStats,
  CallListResponse,
  Campaign,
  DialerRunResponse,
  DialerStatusResponse,
  ProviderHealthResponse,
  ReadinessResponse,
  UserRole,
} from '../types/api';
import { MetricCard, StatusBadge } from '../components/ui';

export const SystemOverviewPage: React.FC<{
  readiness: ReadinessResponse | null;
  dialerStatus: DialerStatusResponse | null;
  approvalStats: ApprovalStats | null;
}> = ({ readiness, dialerStatus, approvalStats }) => (
  <div className="space-y-5">
    <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
      <MetricCard
        label="API & Database"
        value={readiness ? <StatusBadge label={readiness.database === 'ok' ? 'READY' : 'ERROR'} /> : '--'}
        sub={`Overall: ${readiness?.status ?? '--'}`}
      />
      <MetricCard
        label="Redis 7"
        value={readiness ? <StatusBadge label={readiness.redis === 'ok' ? 'READY' : 'DEGRADED'} /> : '--'}
        sub="Presence, Rate-Limit & Cache"
      />
      <MetricCard
        label="Active In-Flight Calls"
        value={dialerStatus?.active_calls ?? 0}
        sub={`Active campaigns: ${dialerStatus?.active_campaigns ?? 0}`}
      />
      <MetricCard
        label="Reconciliation Queue"
        value={dialerStatus?.reconciliation_calls ?? 0}
        sub="Ambiguous / Escalated"
      />
    </div>

    <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
      <MetricCard
        label="Available / Total Agents"
        value={`${dialerStatus?.available_agents ?? 0} / ${dialerStatus?.total_agents ?? 0}`}
        sub="Authoritative DB snapshot"
      />
      <MetricCard
        label="Recovery Daemon"
        value={<StatusBadge label={readiness?.recovery_service_running || dialerStatus?.recovery_service_running ? 'ACTIVE' : 'EXTERNAL'} />}
        sub="Runs in worker container"
      />
      <MetricCard
        label="Autonomous AI Ratio"
        value={approvalStats ? `${(approvalStats.autonomous_ratio * 100).toFixed(0)}%` : '--'}
        sub={
          approvalStats
            ? `Auto: ${approvalStats.auto_triaged_investigations} | HITL: ${approvalStats.escalated_investigations}`
            : undefined
        }
      />
      <MetricCard
        label="Pending Human Approvals"
        value={approvalStats?.pending_count ?? 0}
        sub={approvalStats ? `Approved: ${approvalStats.approved_count} | Rejected: ${approvalStats.rejected_count}` : undefined}
      />
    </div>
  </div>
);

export const CampaignsPage: React.FC<{
  campaigns: Campaign[];
  selectedId: number | null;
  role: UserRole;
  lastRun: DialerRunResponse | null;
  onSelect: (id: number) => void;
  onPauseToggle: (id: number, pause: boolean) => Promise<void>;
  onRunCycle: (id: number, overdial?: number) => Promise<void>;
}> = ({ campaigns, selectedId, role, lastRun, onSelect, onPauseToggle, onRunCycle }) => {
  const [overdial, setOverdial] = useState('');
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const canOperate = role === 'admin' || role === 'supervisor';
  const selected = campaigns.find((c) => c.id === selectedId) ?? campaigns[0] ?? null;

  const exec = async () => {
    if (!selected) return;
    setConfirmOpen(false);
    setBusy(true);
    try {
      const val = overdial.trim() ? Number(overdial) : undefined;
      await onRunCycle(selected.id, val);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-800 bg-slate-900 p-4">
        <div className="flex items-center gap-3">
          <label className="text-xs font-semibold uppercase text-slate-400">Campaign</label>
          <select
            value={selected?.id ?? ''}
            onChange={(e) => onSelect(Number(e.target.value))}
            className="rounded border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-slate-100"
          >
            {campaigns.map((c) => (
              <option key={c.id} value={c.id}>
                [ID {c.id}] {c.name} ({c.dialing_mode} - {c.status})
              </option>
            ))}
          </select>
          {selected ? <StatusBadge label={selected.status} /> : null}
        </div>

        {canOperate && selected ? (
          <div className="flex items-center gap-2">
            <button
              onClick={() => onPauseToggle(selected.id, selected.status === 'ACTIVE')}
              className="inline-flex items-center gap-1.5 rounded border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-semibold hover:bg-slate-700"
            >
              {selected.status === 'ACTIVE' ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
              {selected.status === 'ACTIVE' ? 'Pause' : 'Resume'}
            </button>
          </div>
        ) : null}
      </div>

      {selected ? (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
          <MetricCard label="Dialing Mode" value={selected.dialing_mode} sub={`Provider: ${selected.provider_name ?? 'mock_a'}`} />
          <MetricCard label="Max Concurrent Calls" value={selected.max_concurrent_calls} />
          <MetricCard label="Target Abandon Rate" value={`${(selected.target_abandonment_rate * 100).toFixed(1)}%`} />
        </div>
      ) : null}

      {canOperate && selected ? (
        <div className="rounded-lg border border-slate-800 bg-slate-900 p-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <div className="text-sm font-semibold text-slate-100">Execute 1 Controlled Dialer Cycle</div>
              <div className="text-xs text-slate-400">ML/EWMA Proposal → Non-Bypassable SafetyController → Outbox</div>
            </div>
            <div className="flex items-center gap-2">
              <input
                type="number"
                step="0.1"
                min="1.0"
                max="3.0"
                placeholder="Overdial override"
                value={overdial}
                onChange={(e) => setOverdial(e.target.value)}
                className="w-36 rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100"
              />
              <button
                onClick={() => setConfirmOpen(true)}
                disabled={busy || selected.status !== 'ACTIVE'}
                className="inline-flex items-center gap-1.5 rounded bg-blue-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-blue-500 disabled:opacity-40"
              >
                <Zap className="h-3.5 w-3.5" />
                {busy ? 'Running...' : 'Execute Cycle'}
              </button>
            </div>
          </div>

          {confirmOpen ? (
            <div className="mt-3 flex items-center justify-between rounded border border-amber-500/40 bg-amber-500/10 p-3 text-xs">
              <span className="text-amber-200">
                Confirm 1 dialer cycle for <strong>{selected.name}</strong>? SafetyController remains strictly authoritative.
              </span>
              <div className="flex gap-2">
                <button onClick={() => setConfirmOpen(false)} className="rounded border border-slate-700 px-2.5 py-1">Cancel</button>
                <button onClick={exec} className="rounded bg-rose-600 px-2.5 py-1 font-semibold text-white">Confirm</button>
              </div>
            </div>
          ) : null}

          {lastRun ? (
            <div className="mt-4 space-y-2 rounded border border-slate-800 bg-slate-950 p-3 text-xs">
              <div className="flex items-center justify-between">
                <StatusBadge label={lastRun.decision} />
                <span className="font-mono text-slate-400">
                  Proposed: {lastRun.proposed_calls} | Authorized: {lastRun.authorized_calls} | Allocated: {lastRun.allocated_calls}
                </span>
              </div>
              <div className="font-mono text-slate-300">{lastRun.reason}</div>
              <div className="font-mono text-slate-400">
                Allocated Call IDs: {lastRun.allocated_call_ids.length ? lastRun.allocated_call_ids.join(', ') : 'None'}
              </div>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
};

export const LiveCallsPage: React.FC<{ calls: CallListResponse | null }> = ({ calls }) => (
  <div className="overflow-x-auto rounded-lg border border-slate-800 bg-slate-900">
    <table className="w-full text-left text-xs">
      <thead className="border-b border-slate-800 bg-slate-950/60 text-[11px] uppercase text-slate-400">
        <tr>
          <th className="px-3 py-2.5">Call ID</th>
          <th className="px-3 py-2.5">Status</th>
          <th className="px-3 py-2.5">Borrower (Masked)</th>
          <th className="px-3 py-2.5">Phone (Masked)</th>
          <th className="px-3 py-2.5">Agent</th>
          <th className="px-3 py-2.5">Provider</th>
          <th className="px-3 py-2.5">Failure Reason</th>
        </tr>
      </thead>
      <tbody className="divide-y divide-slate-800/70 font-mono">
        {!calls || calls.items.length === 0 ? (
          <tr>
            <td colSpan={7} className="px-3 py-6 text-center text-slate-400">
              No call records yet. Run a dialer cycle to see live call activity.
            </td>
          </tr>
        ) : (
          calls.items.map((c) => (
            <tr key={c.id} className="hover:bg-slate-800/40">
              <td className="px-3 py-2">#{c.id}</td>
              <td className="px-3 py-2"><StatusBadge label={c.status} /></td>
              <td className="px-3 py-2">{c.borrower_name_masked}</td>
              <td className="px-3 py-2">{c.borrower_phone_masked}</td>
              <td className="px-3 py-2">{c.agent_id ?? '--'}</td>
              <td className="px-3 py-2">{c.provider_name ?? '--'}</td>
              <td className="px-3 py-2 text-slate-400">{c.failure_reason ?? '--'}</td>
            </tr>
          ))
        )}
      </tbody>
    </table>
  </div>
);

export const AgentsPage: React.FC<{
  agents: AgentItem[];
  presence: AgentPresenceResponse | null;
}> = ({ agents, presence }) => {
  const counts = agents.reduce<Record<string, number>>((acc, a) => {
    acc[a.status] = (acc[a.status] || 0) + 1;
    return acc;
  }, {});

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
        <MetricCard label="Available" value={counts.AVAILABLE ?? 0} />
        <MetricCard label="Connected / Reserved" value={(counts.CONNECTED ?? 0) + (counts.RESERVED ?? 0)} />
        <MetricCard label="Dialing / Bridging" value={(counts.DIALING ?? 0) + (counts.BRIDGING ?? 0)} />
        <MetricCard label="Quarantined" value={counts.AGENT_OCCUPANCY_UNKNOWN ?? 0} />
        <MetricCard
          label="Fresh Presence (Redis)"
          value={presence ? presence.fresh_available_agents : '--'}
          sub={presence ? `Source: ${presence.source}` : undefined}
        />
      </div>

      <div className="overflow-x-auto rounded-lg border border-slate-800 bg-slate-900">
        <table className="w-full text-left text-xs">
          <thead className="border-b border-slate-800 bg-slate-950/60 text-[11px] uppercase text-slate-400">
            <tr>
              <th className="px-3 py-2.5">Agent ID</th>
              <th className="px-3 py-2.5">Name</th>
              <th className="px-3 py-2.5">Status</th>
              <th className="px-3 py-2.5">Current Call</th>
              <th className="px-3 py-2.5">Last Heartbeat</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/70 font-mono">
            {agents.map((a) => (
              <tr key={a.id}>
                <td className="px-3 py-2">#{a.id}</td>
                <td className="px-3 py-2 font-sans">{a.name}</td>
                <td className="px-3 py-2"><StatusBadge label={a.status} /></td>
                <td className="px-3 py-2">{a.current_call_id ?? '--'}</td>
                <td className="px-3 py-2 text-slate-400">
                  {a.last_heartbeat_at ? new Date(a.last_heartbeat_at).toLocaleTimeString() : 'Never'}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
};

export const ProvidersPage: React.FC<{ providerHealth: ProviderHealthResponse | null }> = ({ providerHealth }) => {
  const entries = Object.entries(providerHealth?.providers ?? {});
  return (
    <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
      {entries.length === 0 ? (
        <MetricCard label="Providers" value="IDLE" sub="No carrier telemetry yet." />
      ) : (
        entries.map(([name, p]) => (
          <div key={name} className="space-y-3 rounded-lg border border-slate-800 bg-slate-900 p-4">
            <div className="flex items-center justify-between">
              <div className="font-mono text-sm font-bold text-slate-100">{name}</div>
              <div className="flex gap-2">
                <StatusBadge label={p.is_healthy ? 'HEALTHY' : 'DEGRADED'} />
                <StatusBadge label={`CIRCUIT: ${p.circuit_state}`} tone={p.circuit_state === 'CLOSED' ? 'success' : 'danger'} />
              </div>
            </div>
            <div className="grid grid-cols-3 gap-2 font-mono text-xs">
              <MetricCard label="Latency" value={`${p.latency_ms.toFixed(1)} ms`} />
              <MetricCard label="Error Rate" value={`${(p.error_rate * 100).toFixed(1)}%`} />
              <MetricCard label="Timeouts" value={p.timeout_count} />
            </div>
            <p className="text-xs text-slate-400">{p.narrative}</p>
          </div>
        ))
      )}
    </div>
  );
};
