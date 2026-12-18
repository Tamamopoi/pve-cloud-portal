import React, { useState } from 'react';
import { X, RotateCcw, AlertTriangle, Wand2 } from 'lucide-react';
import { api } from '../api/client';
import type { JobItem, OsTemplate, VmItem } from '../types';
import { generateStrongPassword, PASSWORD_POLICY_HINT, validateStrongPassword } from '../utils/password';

interface Props {
  vm: VmItem;
  templates: OsTemplate[];
  onStarted: (vm: VmItem, job: JobItem) => void;
  onClose: () => void;
}

export const ReinstallModal: React.FC<Props> = ({ vm, templates, onStarted, onClose }) => {
  const [osCode, setOsCode] = useState(vm.os_template_code);
  const [rootPassword, setRootPassword] = useState(() => generateStrongPassword());
  const [confirmName, setConfirmName] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const pwdErr = validateStrongPassword(rootPassword);
    if (pwdErr) {
      setError(pwdErr);
      return;
    }
    if (confirmName.trim() !== vm.name) {
      setError(`请输入主机名 "${vm.name}" 以确认重装`);
      return;
    }
    setError(null);
    setSubmitting(true);
    try {
      const res = await api.reinstallVm(vm.id, { os_template_code: osCode, root_password: rootPassword });
      onStarted(res.vm, res.job);
    } catch (err: any) {
      setError(err.message || '重装失败');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-4">
      <div className="w-full max-w-md bg-slate-900 border border-slate-700 rounded-2xl shadow-2xl overflow-hidden">
        <div className="flex items-center justify-between px-6 py-4 border-b border-slate-800">
          <h2 className="text-lg font-semibold text-white flex items-center gap-2">
            <RotateCcw className="w-5 h-5 text-amber-400" /> 重装系统 · {vm.name}
          </h2>
          <button onClick={onClose} className="p-1.5 rounded-lg text-slate-400 hover:bg-slate-800">
            <X className="w-5 h-5" />
          </button>
        </div>
        <form onSubmit={handleSubmit} className="p-6 space-y-4">
          <div className="p-3 rounded-lg bg-amber-950/60 border border-amber-700/70 text-amber-200 text-xs flex gap-2">
            <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5 text-amber-400" />
            <div>
              重装会清空系统盘所有数据，但会<strong>保留原内网 IP（{vm.lan_ip}）、规格与全部 OpenWrt NAT 映射</strong>。
            </div>
          </div>
          {error && <div className="p-3 rounded-lg bg-rose-950/70 border border-rose-800 text-rose-200 text-sm">{error}</div>}
          <div>
            <label className="block text-sm text-slate-300 mb-1">目标操作系统</label>
            <select
              value={osCode}
              onChange={(e) => setOsCode(e.target.value)}
              className="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-700 text-white text-sm"
            >
              {templates.map((t) => (
                <option key={t.code} value={t.code}>
                  {t.name}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-sm text-slate-300 mb-1">新 root 密码</label>
            <div className="flex gap-2">
              <input
                type="text"
                required
                minLength={8}
                value={rootPassword}
                onChange={(e) => setRootPassword(e.target.value)}
                className="flex-1 px-3 py-2 rounded-lg bg-slate-950 border border-slate-700 text-white font-mono text-sm"
              />
              <button
                type="button"
                onClick={() => setRootPassword(generateStrongPassword())}
                className="px-3 py-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs flex items-center gap-1"
              >
                <Wand2 className="w-3.5 h-3.5" /> 随机
              </button>
            </div>
            <p className="text-xs text-slate-500 mt-1">{PASSWORD_POLICY_HINT}</p>
          </div>
          <div>
            <label className="block text-sm text-slate-300 mb-1">
              输入主机名 <span className="font-mono text-amber-300">{vm.name}</span> 确认重装
            </label>
            <input
              type="text"
              required
              value={confirmName}
              onChange={(e) => setConfirmName(e.target.value)}
              placeholder={vm.name}
              className="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-700 text-white text-sm"
            />
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <button type="button" onClick={onClose} className="px-4 py-2 rounded-lg text-sm text-slate-300 hover:bg-slate-800">
              取消
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="px-4 py-2 rounded-lg text-sm font-medium bg-amber-600 hover:bg-amber-500 text-white disabled:opacity-50"
            >
              {submitting ? '正在提交...' : '确认重装系统'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
};
