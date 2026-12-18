import React, { useEffect, useState } from 'react';
import { Server, Database, Shield, LogOut, User as UserIcon, KeyRound, X } from 'lucide-react';
import { api, getStoredToken, setStoredToken } from './api/client';
import type { User } from './types';
import { LoginPage } from './pages/LoginPage';
import { DashboardPage } from './pages/DashboardPage';
import { DatabasePage } from './pages/DatabasePage';
import { ApiKeysPage } from './pages/ApiKeysPage';
import { AdminPage } from './pages/AdminPage';
import { PASSWORD_POLICY_HINT, validateStrongPassword } from './utils/password';

export default function App() {
  const [user, setUser] = useState<User | null>(null);
  const [checking, setChecking] = useState(true);
  const [ssoError, setSsoError] = useState<string | null>(null);
  const [page, setPage] = useState<'vms' | 'db' | 'api' | 'admin'>('vms');

  // Change portal password modal
  const [showPwdModal, setShowPwdModal] = useState(false);
  const [oldPwd, setOldPwd] = useState('');
  const [newPwd, setNewPwd] = useState('');
  const [pwdMsg, setPwdMsg] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);
  const [pwdSaving, setPwdSaving] = useState(false);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const ssoTicket = params.get('sso_ticket');

    if (ssoTicket) {
      // Remove ticket from URL immediately
      params.delete('sso_ticket');
      const cleanUrl = window.location.pathname + (params.toString() ? `?${params.toString()}` : '');
      window.history.replaceState({}, '', cleanUrl);

      api
        .ssoExchange(ssoTicket)
        .then((res) => {
          setStoredToken(res.access_token);
          setUser(res.user);
        })
        .catch((err) => {
          setStoredToken(null);
          setSsoError(err.message || 'OA 免密登录票据无效或已过期，请从服务号重新打开');
        })
        .finally(() => setChecking(false));
      return;
    }

    const token = getStoredToken();
    if (!token) {
      setChecking(false);
      return;
    }
    api
      .me()
      .then((u) => setUser(u))
      .catch(() => setStoredToken(null))
      .finally(() => setChecking(false));
  }, []);

  if (checking) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-slate-950 text-slate-400 text-sm">
        正在验证身份...
      </div>
    );
  }

  if (!user) {
    return <LoginPage onAuthed={(u) => setUser(u)} initialError={ssoError} />;
  }

  const logout = () => {
    api.logout().catch(() => {});
    setStoredToken(null);
    setUser(null);
    setPage('vms');
  };

  const handleChangePwd = async (e: React.FormEvent) => {
    e.preventDefault();
    const pwdErr = validateStrongPassword(newPwd);
    if (pwdErr) {
      setPwdMsg({ type: 'err', text: pwdErr });
      return;
    }
    setPwdMsg(null);
    setPwdSaving(true);
    try {
      const res = await api.changePassword(oldPwd, newPwd);
      if (res.access_token) {
        setStoredToken(res.access_token);
      }
      setPwdMsg({ type: 'ok', text: res.message });
      setOldPwd('');
      setNewPwd('');
    } catch (err: any) {
      setPwdMsg({ type: 'err', text: err.message || '修改失败' });
    } finally {
      setPwdSaving(false);
    }
  };

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 flex flex-col">
      {/* Top Navbar */}
      <header className="sticky top-0 z-30 bg-slate-950/90 backdrop-blur border-b border-slate-800">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 h-16 flex items-center justify-between gap-4">
          <div className="flex items-center gap-6">
            <div className="flex items-center gap-2.5 font-bold text-white">
              <div className="w-8 h-8 rounded-lg bg-indigo-600/20 border border-indigo-500/40 flex items-center justify-center">
                <Server className="w-4 h-4 text-indigo-400" />
              </div>
              <span>PVE 云主机平台</span>
            </div>

            <nav className="flex items-center gap-1">
              <button
                onClick={() => setPage('vms')}
                className={`px-3 py-1.5 rounded-lg text-sm flex items-center gap-1.5 transition ${
                  page === 'vms' ? 'bg-slate-800 text-white font-medium' : 'text-slate-400 hover:text-white'
                }`}
              >
                <Server className="w-4 h-4" /> 我的服务器
              </button>
              <button
                onClick={() => setPage('db')}
                className={`px-3 py-1.5 rounded-lg text-sm flex items-center gap-1.5 transition ${
                  page === 'db' ? 'bg-slate-800 text-white font-medium' : 'text-slate-400 hover:text-white'
                }`}
              >
                <Database className="w-4 h-4" /> MySQL / Redis
              </button>
              <button
                onClick={() => setPage('api')}
                className={`px-3 py-1.5 rounded-lg text-sm flex items-center gap-1.5 transition ${
                  page === 'api' ? 'bg-slate-800 text-white font-medium' : 'text-slate-400 hover:text-white'
                }`}
              >
                <KeyRound className="w-4 h-4" /> 个人 API
              </button>
              {user.role === 'admin' && (
                <button
                  onClick={() => setPage('admin')}
                  className={`px-3 py-1.5 rounded-lg text-sm flex items-center gap-1.5 transition ${
                    page === 'admin' ? 'bg-slate-800 text-white font-medium' : 'text-slate-400 hover:text-white'
                  }`}
                >
                  <Shield className="w-4 h-4" /> 管理后台
                </button>
              )}
            </nav>
          </div>

          <div className="flex items-center gap-2.5">
            <div className="flex items-center gap-2 text-xs text-slate-300 bg-slate-900 border border-slate-800 px-3 py-1.5 rounded-lg">
              <UserIcon className="w-3.5 h-3.5 text-indigo-400" />
              <span>{user.display_name || user.username}</span>
              {user.employee_id && (
                <span className="text-slate-500 font-mono">({user.employee_id})</span>
              )}
              {user.role === 'admin' && (
                <span className="px-1.5 py-0.5 rounded bg-indigo-500/20 text-indigo-300 text-[10px]">Admin</span>
              )}
            </div>
            <button
              onClick={() => {
                setPwdMsg(null);
                setShowPwdModal(true);
              }}
              className="flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs text-slate-400 hover:bg-slate-800 hover:text-white"
              title="修改平台登录密码"
            >
              <KeyRound className="w-3.5 h-3.5" /> 改密
            </button>
            <button
              onClick={logout}
              className="flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs text-slate-400 hover:bg-slate-800 hover:text-white"
            >
              <LogOut className="w-3.5 h-3.5" /> 退出
            </button>
          </div>
        </div>
      </header>

      <main className="flex-1 max-w-7xl w-full mx-auto px-4 sm:px-6 py-7">
        {page === 'vms' && <DashboardPage />}
        {page === 'db' && <DatabasePage />}
        {page === 'api' && <ApiKeysPage />}
        {page === 'admin' && user.role === 'admin' && <AdminPage />}
      </main>

      {showPwdModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-4">
          <div className="w-full max-w-sm bg-slate-900 border border-slate-700 rounded-2xl shadow-2xl overflow-hidden">
            <div className="flex items-center justify-between px-5 py-3.5 border-b border-slate-800">
              <h3 className="text-base font-semibold text-white">修改平台登录密码</h3>
              <button onClick={() => setShowPwdModal(false)} className="p-1 text-slate-400 hover:text-white">
                <X className="w-4 h-4" />
              </button>
            </div>
            <form onSubmit={handleChangePwd} className="p-5 space-y-3.5">
              {pwdMsg && (
                <div
                  className={`p-2.5 rounded-lg text-xs border ${
                    pwdMsg.type === 'ok'
                      ? 'bg-emerald-950/70 border-emerald-700 text-emerald-200'
                      : 'bg-rose-950/70 border-rose-800 text-rose-200'
                  }`}
                >
                  {pwdMsg.text}
                </div>
              )}
              <div>
                <label className="block text-xs text-slate-400 mb-1">当前密码</label>
                <input
                  type="password"
                  required
                  value={oldPwd}
                  onChange={(e) => setOldPwd(e.target.value)}
                  className="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-700 text-white text-sm"
                />
              </div>
              <div>
                <label className="block text-xs text-slate-400 mb-1">新强密码</label>
                <input
                  type="password"
                  required
                  minLength={8}
                  value={newPwd}
                  onChange={(e) => setNewPwd(e.target.value)}
                  className="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-700 text-white text-sm"
                />
                <p className="text-[11px] text-slate-500 mt-1">{PASSWORD_POLICY_HINT}</p>
              </div>
              <div className="flex justify-end gap-2 pt-2">
                <button
                  type="button"
                  onClick={() => setShowPwdModal(false)}
                  className="px-3.5 py-1.5 rounded-lg text-xs text-slate-300 hover:bg-slate-800"
                >
                  关闭
                </button>
                <button
                  type="submit"
                  disabled={pwdSaving}
                  className="px-4 py-1.5 rounded-lg text-xs font-medium bg-indigo-600 hover:bg-indigo-500 text-white disabled:opacity-50"
                >
                  {pwdSaving ? '保存中...' : '确认修改'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
