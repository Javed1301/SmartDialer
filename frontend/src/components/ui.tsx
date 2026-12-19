import React from 'react';
import { AlertTriangle, FlaskConical } from 'lucide-react';

type Tone = 'success' | 'warning' | 'danger' | 'info' | 'purple' | 'neutral';

const TONE_MAP: Record<Tone, string> = {
  success: 'bg-emerald-500/15 text-emerald-400 border-emerald-500/30',
  warning: 'bg-amber-500/15 text-amber-400 border-amber-500/30',
  danger: 'bg-rose-500/15 text-rose-400 border-rose-500/30',
  info: 'bg-cyan-500/15 text-cyan-400 border-cyan-500/30',
  purple: 'bg-violet-500/15 text-violet-300 border-violet-500/30',
  neutral: 'bg-slate-700/40 text-slate-300 border-slate-600/40',
};

export function toneForStatus(status: string): Tone {
  const s = status.toUpperCase();
  if (['HEALTHY', 'READY', 'ACTIVE', 'AVAILABLE', 'CLOSED', 'APPROVE', 'APPROVED', 'CONNECTED', 'COMPLETED', 'ML', 'PASS'].includes(s)) {
    return 'success';
  }
  if (['WARNING', 'DEGRADED', 'PAUSED', 'REDUCE', 'HALF_OPEN', 'MEDIUM', 'PENDING', 'EWMA_FALLBACK', 'RINGING', 'DIALING', 'WRAP_UP'].includes(s)) {
    return 'warning';
  }
  if (['CRITICAL', 'ERROR', 'NOT_READY', 'OPEN', 'REJECT', 'REJECTED', 'FAILED', 'AGENT_OCCUPANCY_UNKNOWN', 'SUBMISSION_UNKNOWN', 'RECONCILIATION_ESCALATED'].includes(s)) {
    return 'danger';
  }
  if (['PROGRESSIVE_FALLBACK', 'AUTO_TRIAGED', 'ESCALATED_HITL', 'PREDICTIVE'].includes(s)) {
    return 'purple';
  }
  if (['INITIATED', 'ANSWERED', 'RESERVED', 'BRIDGING', 'PROGRESSIVE'].includes(s)) {
    return 'info';
  }
  return 'neutral';
}

export const StatusBadge: React.FC<{ label: string; tone?: Tone }> = ({ label, tone }) => {
  const cls = TONE_MAP[tone ?? toneForStatus(label)];
  return (
    <span className={`inline-flex items-center rounded border px-2 py-0.5 font-mono text-[11px] font-semibold uppercase ${cls}`}>
      {label}
    </span>
  );
};

export const MetricCard: React.FC<{
  label: string;
  value: React.ReactNode;
  sub?: React.ReactNode;
}> = ({ label, value, sub }) => (
  <div className="rounded-lg border border-slate-800 bg-slate-900/90 p-3.5">
    <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">{label}</div>
    <div className="mt-1 font-mono text-xl font-bold text-slate-100">{value}</div>
    {sub ? <div className="mt-1 font-mono text-[11px] text-slate-400">{sub}</div> : null}
  </div>
);

export const SyntheticDataBanner: React.FC<{ title: string; subtitle: string }> = ({ title, subtitle }) => (
  <div className="flex items-center gap-3 rounded-lg border border-violet-500/30 bg-violet-500/10 px-4 py-2.5 text-xs text-violet-200">
    <FlaskConical className="h-4 w-4 shrink-0 text-violet-300" />
    <div>
      <span className="font-semibold">{title}: </span>
      <span className="text-violet-200/80">{subtitle}</span>
    </div>
  </div>
);

export const ErrorBanner: React.FC<{ message: string | null }> = ({ message }) => {
  if (!message) return null;
  return (
    <div className="flex items-center gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-300">
      <AlertTriangle className="h-4 w-4 shrink-0" />
      <span>{message}</span>
    </div>
  );
};
