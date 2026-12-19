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
} from '../types/api';

const BASE_URL = import.meta.env.VITE_API_BASE_URL ?? '';
const SESSION_KEY = 'smartdialer_auth_session';

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export function loadSession(): AuthSession | null {
  try {
    const raw = sessionStorage.getItem(SESSION_KEY);
    return raw ? (JSON.parse(raw) as AuthSession) : null;
  } catch {
    return null;
  }
}

export function saveSession(session: AuthSession | null): void {
  if (!session) {
    sessionStorage.removeItem(SESSION_KEY);
  } else {
    sessionStorage.setItem(SESSION_KEY, JSON.stringify(session));
  }
}

async function request<T>(path: string, init: RequestInit = {}, auth = true): Promise<T> {
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...(init.headers as Record<string, string> | undefined),
  };

  if (auth) {
    const session = loadSession();
    if (session?.access_token) {
      headers.Authorization = `Bearer ${session.access_token}`;
    }
  }

  const resp = await fetch(`${BASE_URL}${path}`, { ...init, headers });
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    try {
      const body = await resp.json();
      detail = body.detail || detail;
    } catch {
      // ignore non-json error bodies
    }
    if (resp.status === 401 && auth) {
      saveSession(null);
    }
    throw new ApiError(resp.status, detail);
  }
  return (await resp.json()) as T;
}

export const api = {
  login: async (username: string, password: string): Promise<AuthSession> => {
    const data = await request<AuthSession>(
      '/api/auth/token',
      { method: 'POST', body: JSON.stringify({ username, password }) },
      false,
    );
    saveSession(data);
    return data;
  },

  getHealthReady: () => request<ReadinessResponse>('/health/ready', {}, false),
  getDialerStatus: () => request<DialerStatusResponse>('/api/dialer/status'),
  listCampaigns: () => request<Campaign[]>('/api/campaigns'),
  createCampaign: (payload: {
    name: string;
    dialing_mode: 'PROGRESSIVE' | 'PREDICTIVE';
    max_concurrent_calls: number;
    target_abandonment_rate: number;
    provider_name: string;
  }) => request<Campaign>('/api/campaigns', { method: 'POST', body: JSON.stringify(payload) }),
  pauseCampaign: (id: number) => request<Campaign>(`/api/campaigns/${id}/pause`, { method: 'POST' }),
  resumeCampaign: (id: number) => request<Campaign>(`/api/campaigns/${id}/resume`, { method: 'POST' }),
  runDialerCycle: (campaign_id: number, overdial_multiplier?: number) =>
    request<DialerRunResponse>('/api/dialer/run', {
      method: 'POST',
      body: JSON.stringify({ campaign_id, overdial_multiplier }),
    }),

  listCalls: (campaign_id?: number, status?: string) => {
    const params = new URLSearchParams({ limit: '50' });
    if (campaign_id) params.set('campaign_id', String(campaign_id));
    if (status) params.set('status', status);
    return request<CallListResponse>(`/api/calls?${params.toString()}`);
  },

  listAgents: (campaign_id?: number) =>
    request<AgentItem[]>(campaign_id ? `/api/agents?campaign_id=${campaign_id}` : '/api/agents'),
  getAgentPresence: (campaign_id: number) =>
    request<AgentPresenceResponse>(`/api/agents/presence/${campaign_id}`),

  getProviderHealth: () => request<ProviderHealthResponse>('/api/supervision/providers'),
  getSafetyAudit: (campaign_id?: number) =>
    request<SafetyAuditResponse>(
      campaign_id ? `/api/supervision/safety-audit?campaign_id=${campaign_id}` : '/api/supervision/safety-audit',
    ),
  getCampaignSupervision: (campaign_id: number) =>
    request<ConsolidatedReportResponse>(`/api/supervision/campaigns/${campaign_id}`),
  getReconciliation: (campaign_id?: number) =>
    request<ReconciliationResponse>(
      campaign_id ? `/api/supervision/reconciliation?campaign_id=${campaign_id}` : '/api/supervision/reconciliation',
    ),

  getMLStatus: (campaign_id?: number) =>
    request<MLStatusResponse>(campaign_id ? `/api/ml/status?campaign_id=${campaign_id}` : '/api/ml/status'),
  getMLMetrics: () => request<MLMetricsResponse>('/api/ml/metrics'),
  getMLDrift: (campaign_id?: number) =>
    request<MLDriftResponse>(campaign_id ? `/api/ml/drift?campaign_id=${campaign_id}` : '/api/ml/drift'),

  getAgenticStatus: () => request<AgenticStatusResponse>('/api/agentic/status'),
  listInvestigations: (campaign_id?: number) =>
    request<AgentInvestigation[]>(
      campaign_id ? `/api/agentic/investigations?campaign_id=${campaign_id}` : '/api/agentic/investigations',
    ),
  triggerInvestigation: (campaign_id?: number) =>
    request<AgentInvestigation>('/api/agentic/investigate', {
      method: 'POST',
      body: JSON.stringify({ campaign_id: campaign_id ?? null }),
    }),

  listApprovals: (status?: string) =>
    request<{ items: ApprovalItem[]; total: number }>(
      status ? `/api/approvals?status=${status}` : '/api/approvals',
    ),
  getApprovalStats: () => request<ApprovalStats>('/api/approvals/stats'),
  approveRequest: (approval_id: string, decision_note: string) =>
    request<ApprovalItem>(`/api/approvals/${approval_id}/approve`, {
      method: 'POST',
      body: JSON.stringify({ decision_note }),
    }),
  rejectRequest: (approval_id: string, decision_note: string) =>
    request<ApprovalItem>(`/api/approvals/${approval_id}/reject`, {
      method: 'POST',
      body: JSON.stringify({ decision_note }),
    }),

  getBenchmark: (id: string) =>
    request<{ benchmark_id: string; is_precomputed_simulation: boolean; disclaimer: string; results: Record<string, unknown> }>(
      `/api/simulation/benchmarks/${id}`,
      {},
      false,
    ),
};
