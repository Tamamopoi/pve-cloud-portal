import React, { useState } from 'react';
import { Server, Lock, MessageSquare } from 'lucide-react';
import { api, setStoredToken } from '../api/client';
import type { User } from '../types';

interface Props {
  onAuthed: (user: User) => void;
  initialError?: string | null;
}

export const LoginPage: React.FC<Props> = ({ onAuthed, initialError = null }) => {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(initialError);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const res = await api.login(username.trim(), password);
      setStoredToken(res.access_token);
      onAuthed(res.user);
    } catch (err: any) {
      setError(err.message || '登录失败');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center bg-gradient-to-br from-slate-950 via-slate-900 to-indigo-950 p-4">
      <div className="w-full max-w-md bg-slate-900/90 border border-slate-800 rounded-2xl shadow-2xl overflow-hidden">
        <div className="p-6 pb-5 border-b border-slate-800 text-center">
          <div className="w-12 h-12 rounded-xl bg-indigo-600/20 border border-indigo-500/40 flex items-center justify-center mx-auto mb-3">
            <Server className="w-6 h-6 text-indigo-400" />
          </div>
          <h1 className="text-xl font-bold text-white">PVE 自助云主机管理平台</h1>
          <p className="text-xs text-slate-400 mt-1">企业内网服务器自助开通 · Web 控制台 · OpenWrt NAT 映射</p>
        </div>

        <form onSubmit={handleSubmit} className="p-6 space-y-4">
          <div className="p-3.5 rounded-xl bg-indigo-950/40 border border-indigo-800/50 text-indigo-200 text-xs flex gap-2.5 leading-relaxed">
            <MessageSquare className="w-4 h-4 shrink-0 mt-0.5 text-indigo-400" />
            <div>
              <div className="font-medium text-indigo-100 mb-0.5">通过公司 OA 服务号自助开通</div>
              员工在 OA 聊天工具服务号内即可按工号一键自动注册并获取随机初始密码，或直接从服务号免密进入本控制台。
            </div>
          </div>

          {error && (
            <div className="p-3 rounded-lg bg-rose-950/70 border border-rose-800 text-rose-200 text-sm">{error}</div>
          )}

          <div>
            <label className="block text-xs font-medium text-slate-300 mb-1">员工工号 / 用户名</label>
            <input
              type="text"
              required
              autoComplete="username"
              placeholder="输入工号或管理员账号"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              className="w-full px-3 py-2.5 rounded-lg bg-slate-950 border border-slate-700 text-white text-sm focus:border-indigo-500 focus:outline-none"
            />
          </div>

          <div>
            <label className="block text-xs font-medium text-slate-300 mb-1">登录密码</label>
            <input
              type="password"
              required
              autoComplete="current-password"
              placeholder="输入 OA 服务号下发的初始密码或自定义密码"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="w-full px-3 py-2.5 rounded-lg bg-slate-950 border border-slate-700 text-white text-sm focus:border-indigo-500 focus:outline-none"
            />
          </div>

          <button
            type="submit"
            disabled={loading}
            className="w-full py-2.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 text-white font-medium text-sm flex items-center justify-center gap-2 transition"
          >
            <Lock className="w-4 h-4" />
            {loading ? '正在登录...' : '登录控制台'}
          </button>
        </form>
      </div>
    </div>
  );
};
