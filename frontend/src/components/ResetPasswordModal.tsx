import React, { useState } from 'react';
import { X, KeyRound, Wand2, Copy, Check } from 'lucide-react';
import { api } from '../api/client';
import type { VmItem } from '../types';
import { generateStrongPassword, PASSWORD_POLICY_HINT, validateStrongPassword } from '../utils/password';
import { copyToClipboard } from '../utils/clipboard';

interface Props {
  vm: VmItem;
  onSuccess: (msg: string) => void;
  onClose: () => void;
}

export const ResetPasswordModal: React.FC<Props> = ({ vm, onSuccess, onClose }) => {
  const [newPassword, setNewPassword] = useState(() => generateStrongPassword());
  const [copied, setCopied] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const pwdErr = validateStrongPassword(newPassword);
    if (pwdErr) {
      setError(pwdErr);
      return;
    }
    setError(null);
    setSubmitting(true);
    try {
      const res = await api.resetVmPassword(vm.id, newPassword);
      onSuccess(res.message);
    } catch (err: any) {
      setError(err.message || '重置密码失败');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-4">
      <div className="w-full max-w-md bg-slate-900 border border-slate-700 rounded-2xl shadow-2xl overflow-hidden">
        <div className="flex items-center justify-between px-6 py-4 border-b border-slate-800">
          <h2 className="text-lg font-semibold text-white flex items-center gap-2">
            <KeyRound className="w-5 h-5 text-sky-400" /> 重置 root 密码 · {vm.name}
          </h2>
          <button onClick={onClose} className="p-1.5 rounded-lg text-slate-400 hover:bg-slate-800">
            <X className="w-5 h-5" />
          </button>
        </div>
        <form onSubmit={handleSubmit} className="p-6 space-y-4">
          <p className="text-xs text-slate-400">
            运行中的服务器将通过 QEMU Guest Agent 实时生效，重置后即可直接使用新密码通过 SSH 或 Web 控制台以{' '}
            <span className="font-mono text-slate-200">root</span> 登录。
          </p>
          {error && <div className="p-3 rounded-lg bg-rose-950/70 border border-rose-800 text-rose-200 text-sm">{error}</div>}
          <div>
            <label className="block text-sm text-slate-300 mb-1.5">新 root 强密码</label>
            <div className="flex gap-2">
              <input
                type="text"
                required
                minLength={8}
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
                className="flex-1 px-3 py-2 rounded-lg bg-slate-950 border border-slate-700 text-white font-mono text-sm"
              />
              <button
                type="button"
                onClick={() => setNewPassword(generateStrongPassword())}
                className="px-2.5 py-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs flex items-center gap-1"
              >
                <Wand2 className="w-3.5 h-3.5" /> 随机
              </button>
              <button
                type="button"
                onClick={async () => {
                  if (await copyToClipboard(newPassword)) {
                    setCopied(true);
                    setTimeout(() => setCopied(false), 1500);
                  }
                }}
                className="px-2.5 py-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs flex items-center gap-1"
              >
                {copied ? <Check className="w-3.5 h-3.5 text-emerald-400" /> : <Copy className="w-3.5 h-3.5" />}
              </button>
            </div>
            <p className="text-xs text-slate-500 mt-1">{PASSWORD_POLICY_HINT}</p>
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <button type="button" onClick={onClose} className="px-4 py-2 rounded-lg text-sm text-slate-300 hover:bg-slate-800">
              取消
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="px-4 py-2 rounded-lg text-sm font-medium bg-sky-600 hover:bg-sky-500 text-white disabled:opacity-50"
            >
              {submitting ? '正在重置...' : '确认重置密码'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
};
