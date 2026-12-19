import React, { useState } from 'react';
import { ShieldCheck } from 'lucide-react';
import { api } from '../api/client';
import type { AuthSession } from '../types/api';
import { ErrorBanner } from '../components/ui';

export const LoginScreen: React.FC<{ onLogin: (s: AuthSession) => void }> = ({ onLogin }) => {
  const [username, setUsername] = useState('admin');
  const [password, setPassword] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setLoading(true);
    setError(null);
    try {
      const session = await api.login(username, password);
      onLogin(session);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Login failed');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-950 p-4">
      <div className="w-full max-w-md rounded-xl border border-slate-800 bg-slate-900 p-6 shadow-2xl">
        <div className="mb-5 flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-lg bg-blue-600 text-white">
            <ShieldCheck className="h-5 w-5" />
          </div>
          <div>
            <h1 className="text-lg font-bold text-slate-100">SmartDialer Console</h1>
            <p className="text-xs text-slate-400">Operator &amp; AI Supervision Cockpit</p>
          </div>
        </div>

        <form onSubmit={submit} className="space-y-4">
          <ErrorBanner message={error} />
          <div>
            <label className="mb-1 block text-xs font-semibold uppercase text-slate-400">Username</label>
            <input
              type="text"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-blue-500 focus:outline-none"
              required
            />
          </div>
          <div>
            <label className="mb-1 block text-xs font-semibold uppercase text-slate-400">Password</label>
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Configured in .env"
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-blue-500 focus:outline-none"
              required
            />
          </div>
          <button
            type="submit"
            disabled={loading}
            className="w-full rounded-md bg-blue-600 py-2 text-sm font-semibold text-white hover:bg-blue-500 disabled:opacity-50"
          >
            {loading ? 'Signing in...' : 'Sign In'}
          </button>
        </form>

        <div className="mt-4 rounded-md border border-slate-800 bg-slate-950/70 p-3 text-[11px] text-slate-400">
          RBAC roles supported: <span className="font-mono text-slate-200">admin</span>,{' '}
          <span className="font-mono text-slate-200">supervisor</span>, and read-only{' '}
          <span className="font-mono text-slate-200">viewer</span>.
        </div>
      </div>
    </div>
  );
};
