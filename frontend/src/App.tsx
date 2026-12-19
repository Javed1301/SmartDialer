import React, { useCallback, useEffect, useState } from 'react';
import {
  Activity,
  Bot,
  BrainCircuit,
  CheckSquare,
  FlaskConical,
  LayoutDashboard,
  LogOut,
  PhoneCall,
  RefreshCw,
  Server,
  Shield,
  Users,
} from 'lucide-react';
import { api, loadSession, saveSession } from './api/client';
import { ErrorBanner, StatusBadge } from './components/ui';
import { LoginScreen } from './pages/LoginScreen';
import {
  AgentsPage,
  CampaignsPage,
  LiveCallsPage,
  ProvidersPage,
  SystemOverviewPage,
} from './pages/OperationsPages';
import {
  AgentInvestigationsPage,
  ApprovalQueuePage,
  BenchmarksPage,
  MLInsightsPage,
  SafetyControllerPage,
} from './pages/IntelligencePages';
import type {
  AgentInvestigation,
  AgentItem,
  AgentPresenceResponse,
  AgenticStatusResponse,
  ApprovalItem,
  ApprovalStats,
  AuthSession,
  CallListResponse,
  Campaign,
  ConsolidatedReportResponse,
  DialerRunResponse,
  DialerStatusResponse,
  MLDriftResponse,
  MLMetricsResponse,
  MLStatusResponse,
  ProviderHealthResponse,
  ReadinessResponse,
  ReconciliationResponse,
  SafetyAuditResponse,
} from './types/api';

type NavKey =
  | 'overview'
  | 'campaigns'
  | 'calls'
  | 'agents'
  | 'providers'
  | 'safety'
  | 'ml'
  | 'agentic'
  | 'approvals'
  | 'benchmarks';

const NAV_ITEMS: Array<{ key: NavKey; label: string; icon: React.ReactNode }> = [
  { key: 'overview', label: 'System Overview', icon: <LayoutDashboard className="h-4 w-4" /> },
  { key: 'campaigns', label: 'Campaigns & Dispatch', icon: <Activity className="h-4 w-4" /> },
  { key: 'calls', label: 'Live Call Activity', icon: <PhoneCall className="h-4 w-4" /> },
  { key: 'agents', label: 'Agent Availability', icon: <Users className="h-4 w-4" /> },
  { key: 'providers', label: 'Provider Health', icon: <Server className="h-4 w-4" /> },
  { key: 'safety', label: 'Safety Controller', icon: <Shield className="h-4 w-4" /> },
  { key: 'ml', label: 'ML Insights', icon: <BrainCircuit className="h-4 w-4" /> },
  { key: 'agentic', label: 'AI Investigations', icon: <Bot className="h-4 w-4" /> },
  { key: 'approvals', label: 'Human Approvals', icon: <CheckSquare className="h-4 w-4" /> },
  { key: 'benchmarks', label: 'Benchmarks', icon: <FlaskConical className="h-4 w-4" /> },
];

export default function App() {
  const [session, setSession] = useState<AuthSession | null>(() => loadSession());
  const [activeNav, setActiveNav] = useState<NavKey>('overview');
  const [autoPoll, setAutoPoll] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [readiness, setReadiness] = useState<ReadinessResponse | null>(null);
  const [dialerStatus, setDialerStatus] = useState<DialerStatusResponse | null>(null);
  const [campaigns, setCampaigns] = useState<Campaign[]>([]);
  const [selectedCampaignId, setSelectedCampaignId] = useState<number | null>(null);
  const [lastRun, setLastRun] = useState<DialerRunResponse | null>(null);
  const [calls, setCalls] = useState<CallListResponse | null>(null);
  const [agents, setAgents] = useState<AgentItem[]>([]);
  const [presence, setPresence] = useState<AgentPresenceResponse | null>(null);
  const [providerHealth, setProviderHealth] = useState<ProviderHealthResponse | null>(null);
  const [safetyAudit, setSafetyAudit] = useState<SafetyAuditResponse | null>(null);
  const [supervision, setSupervision] = useState<ConsolidatedReportResponse | null>(null);
  const [reconciliation, setReconciliation] = useState<ReconciliationResponse | null>(null);
  const [mlStatus, setMlStatus] = useState<MLStatusResponse | null>(null);
  const [mlMetrics, setMlMetrics] = useState<MLMetricsResponse | null>(null);
  const [mlDrift, setMlDrift] = useState<MLDriftResponse | null>(null);
  const [agenticStatus, setAgenticStatus] = useState<AgenticStatusResponse | null>(null);
  const [investigations, setInvestigations] = useState<AgentInvestigation[]>([]);
  const [approvals, setApprovals] = useState<ApprovalItem[]>([]);
  const [approvalStats, setApprovalStats] = useState<ApprovalStats | null>(null);
  const [benchTab, setBenchTab] = useState('scenario_a');
  const [benchData, setBenchData] = useState<Record<string, unknown> | null>(null);

  const refreshAll = useCallback(async () => {
    if (!session) return;
    try {
      setError(null);
      const [r, ds, camps, prov, sa, mls, mlm, ags, invs, aprs, apStats] = await Promise.all([
        api.getHealthReady(),
        api.getDialerStatus(),
        api.listCampaigns(),
        api.getProviderHealth(),
        api.getSafetyAudit(selectedCampaignId ?? undefined),
        api.getMLStatus(selectedCampaignId ?? undefined),
        api.getMLMetrics(),
        api.getAgenticStatus(),
        api.listInvestigations(selectedCampaignId ?? undefined),
        api.listApprovals(),
        api.getApprovalStats(),
      ]);
      setReadiness(r);
      setDialerStatus(ds);
      setCampaigns(camps);
      setProviderHealth(prov);
      setSafetyAudit(sa);
      setMlStatus(mls);
      setMlMetrics(mlm);
      setAgenticStatus(ags);
      setInvestigations(invs);
      setApprovals(aprs.items);
      setApprovalStats(apStats);

      const campId = selectedCampaignId ?? camps[0]?.id ?? null;
      if (campId !== null && selectedCampaignId === null) {
        setSelectedCampaignId(campId);
      }

      const [callRes, agentList, recon, driftRes] = await Promise.all([
        api.listCalls(campId ?? undefined),
        api.listAgents(campId ?? undefined),
        api.getReconciliation(campId ?? undefined),
        api.getMLDrift(campId ?? undefined),
      ]);
      setCalls(callRes);
      setAgents(agentList);
      setReconciliation(recon);
      setMlDrift(driftRes);

      if (campId !== null) {
        const [pres, sup] = await Promise.all([
          api.getAgentPresence(campId),
          api.getCampaignSupervision(campId),
        ]);
        setPresence(pres);
        setSupervision(sup);
      }
    } catch (err) {
      if (!loadSession()) {
        setSession(null);
        return;
      }
      setError(err instanceof Error ? err.message : 'Failed refreshing telemetry');
    }
  }, [session, selectedCampaignId]);

  useEffect(() => {
    refreshAll();
  }, [refreshAll]);

  useEffect(() => {
    if (!session || !autoPoll) return;
    const timer = setInterval(refreshAll, 5000);
    return () => clearInterval(timer);
  }, [session, autoPoll, refreshAll]);

  useEffect(() => {
    api.getBenchmark(benchTab).then((res) => setBenchData(res.results)).catch(() => setBenchData(null));
  }, [benchTab]);

  if (!session) {
    return <LoginScreen onLogin={(s) => setSession(s)} />;
  }

  return (
    <div className="flex min-h-screen bg-slate-950 text-slate-100">
      <aside className="flex w-60 shrink-0 flex-col border-r border-slate-800 bg-slate-900">
        <div className="border-b border-slate-800 px-4 py-4">
          <div className="font-mono text-sm font-bold text-blue-400">SMARTDIALER</div>
          <div className="text-[11px] text-slate-400">Safety-First AI Operations</div>
        </div>
        <nav className="flex-1 space-y-1 p-2">
          {NAV_ITEMS.map((item) => (
            <button
              key={item.key}
              onClick={() => setActiveNav(item.key)}
              className={`flex w-full items-center gap-2.5 rounded-md px-3 py-2 text-left text-xs font-medium ${
                activeNav === item.key ? 'bg-blue-600 text-white' : 'text-slate-300 hover:bg-slate-800'
              }`}
            >
              {item.icon}
              <span className="flex-1">{item.label}</span>
              {item.key === 'approvals' && (approvalStats?.pending_count ?? 0) > 0 ? (
                <span className="rounded-full bg-rose-600 px-1.5 py-0.5 font-mono text-[10px] text-white">
                  {approvalStats?.pending_count}
                </span>
              ) : null}
            </button>
          ))}
        </nav>
        <div className="border-t border-slate-800 p-3 text-xs">
          <div className="mb-2 flex items-center justify-between">
            <span className="font-mono text-slate-300">{session.username}</span>
            <StatusBadge label={session.role} tone="info" />
          </div>
          <button
            onClick={() => {
              saveSession(null);
              setSession(null);
            }}
            className="flex w-full items-center justify-center gap-1.5 rounded border border-slate-700 py-1.5 text-slate-300 hover:bg-slate-800"
          >
            <LogOut className="h-3.5 w-3.5" /> Sign Out
          </button>
        </div>
      </aside>

      <div className="flex flex-1 flex-col">
        <header className="flex items-center justify-between border-b border-slate-800 bg-slate-900/70 px-6 py-3">
          <div className="flex items-center gap-3">
            <h2 className="text-sm font-bold text-slate-100">
              {NAV_ITEMS.find((n) => n.key === activeNav)?.label}
            </h2>
            {readiness ? <StatusBadge label={readiness.status} /> : null}
          </div>
          <div className="flex items-center gap-3 text-xs">
            <label className="flex cursor-pointer items-center gap-1.5 text-slate-400">
              <input type="checkbox" checked={autoPoll} onChange={(e) => setAutoPoll(e.target.checked)} />
              Auto-poll (5s)
            </label>
            <button
              onClick={refreshAll}
              className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800 px-2.5 py-1 hover:bg-slate-700"
            >
              <RefreshCw className="h-3.5 w-3.5" /> Refresh
            </button>
          </div>
        </header>

        <main className="flex-1 space-y-4 p-6">
          <ErrorBanner message={error} />
          {activeNav === 'overview' && (
            <SystemOverviewPage readiness={readiness} dialerStatus={dialerStatus} approvalStats={approvalStats} />
          )}
          {activeNav === 'campaigns' && (
            <CampaignsPage
              campaigns={campaigns}
              selectedId={selectedCampaignId}
              role={session.role}
              lastRun={lastRun}
              onSelect={(id) => setSelectedCampaignId(id)}
              onPauseToggle={async (id, pause) => {
                if (pause) await api.pauseCampaign(id);
                else await api.resumeCampaign(id);
                await refreshAll();
              }}
              onRunCycle={async (id, overdial) => {
                const res = await api.runDialerCycle(id, overdial);
                setLastRun(res);
                await refreshAll();
              }}
            />
          )}
          {activeNav === 'calls' && <LiveCallsPage calls={calls} />}
          {activeNav === 'agents' && <AgentsPage agents={agents} presence={presence} />}
          {activeNav === 'providers' && <ProvidersPage providerHealth={providerHealth} />}
          {activeNav === 'safety' && (
            <SafetyControllerPage safetyAudit={safetyAudit} supervision={supervision} reconciliation={reconciliation} />
          )}
          {activeNav === 'ml' && <MLInsightsPage status={mlStatus} metrics={mlMetrics} drift={mlDrift} />}
          {activeNav === 'agentic' && (
            <AgentInvestigationsPage
              status={agenticStatus}
              investigations={investigations}
              selectedCampaignId={selectedCampaignId}
              role={session.role}
              onTrigger={async (cid) => {
                await api.triggerInvestigation(cid);
                await refreshAll();
              }}
            />
          )}
          {activeNav === 'approvals' && (
            <ApprovalQueuePage
              approvals={approvals}
              stats={approvalStats}
              role={session.role}
              onDecide={async (id, approved, note) => {
                if (approved) await api.approveRequest(id, note);
                else await api.rejectRequest(id, note);
                await refreshAll();
              }}
            />
          )}
          {activeNav === 'benchmarks' && (
            <BenchmarksPage activeTab={benchTab} benchmarkData={benchData} onSelectTab={setBenchTab} />
          )}
        </main>
      </div>
    </div>
  );
}
