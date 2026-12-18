import React, { useState } from 'react';
import { X, Cpu, MemoryStick, HardDrive, KeyRound, Wand2, Copy, Check } from 'lucide-react';
import { api } from '../api/client';
import type { JobItem, OsTemplate, PlatformLimits, VmItem } from '../types';
import { generateStrongPassword, PASSWORD_POLICY_HINT, validateStrongPassword } from '../utils/password';
import { copyToClipboard } from '../utils/clipboard';

interface Props {
  templates: OsTemplate[];
  limits: PlatformLimits;
  onCreated: (vm: VmItem, job: JobItem) => void;
  onClose: () => void;
}

export const CreateVmModal: React.FC<Props> = ({ templates, limits, onCreated, onClose }) => {
  const [name, setName] = useState('');
  const [osCode, setOsCode] = useState(templates[0]?.code || 'ubuntu-24.04');
  const [cores, setCores] = useState(Math.min(2, limits.max_cores));
  const [memoryGb, setMemoryGb] = useState(Math.min(4, limits.max_memory_gb));
  const [diskGb, setDiskGb] = useState(Math.max(40, limits.min_disk_gb));
  const [rootPassword, setRootPassword] = useState(() => generateStrongPassword());
  const [copied, setCopied] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const pwdErr = validateStrongPassword(rootPassword);
    if (pwdErr) {
      setError(pwdErr);
      return;
    }
    setError(null);
    setSubmitting(true);
    try {
      const res = await api.createVm({
        name: name.trim(),
        os_template_code: osCode,
        cores,
        memory_gb: memoryGb,
        disk_gb: diskGb,
        root_password: rootPassword,
      });
      onCreated(res.vm, res.job);
    } catch (err: any) {
      setError(err.message || '创建虚拟机失败');
    } finally {
      setSubmitting(false);
    }
  };

  const copyPwd = async () => {
    if (await copyToClipboard(rootPassword)) {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-4">
      <div className="w-full max-w-xl bg-slate-900 border border-slate-700 rounded-2xl shadow-2xl overflow-hidden">
        <div className="flex items-center justify-between px-6 py-4 border-b border-slate-800">
          <div>
            <h2 className="text-lg font-semibold text-white">新建云服务器</h2>
            <p className="text-xs text-slate-400 mt-0.5">
              存储池固定 <span className="font-mono text-slate-300">{limits.storage}</span> · 网络固定{' '}
              <span className="font-mono text-slate-300">{limits.bridge}</span> · 自动通过 OpenWrt 映射 SSH 端口
            </p>
          </div>
          <button onClick={onClose} className="p-1.5 rounded-lg text-slate-400 hover:bg-slate-800 hover:text-white">
            <X className="w-5 h-5" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="p-6 space-y-5">
          {error && (
            <div className="p-3 rounded-lg bg-rose-950/70 border border-rose-800 text-rose-200 text-sm">{error}</div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label className="block text-sm font-medium text-slate-300 mb-1.5">主机名称</label>
              <input
                type="text"
                required
                placeholder="例如 dev-server-01"
                value={name}
                onChange={(e) => setName(e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-700 text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-none text-sm"
              />
              <p className="text-xs text-slate-500 mt-1">2~40位字母/数字/连字符</p>
            </div>

            <div>
              <label className="block text-sm font-medium text-slate-300 mb-1.5">操作系统</label>
              <select
                value={osCode}
                onChange={(e) => setOsCode(e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-700 text-white focus:border-indigo-500 focus:outline-none text-sm"
              >
                {templates.map((t) => (
                  <option key={t.code} value={t.code}>
                    {t.name}
                  </option>
                ))}
              </select>
            </div>
          </div>

          {/* CPU */}
          <div>
            <div className="flex justify-between text-sm mb-1.5">
              <span className="flex items-center gap-1.5 text-slate-300">
                <Cpu className="w-4 h-4 text-indigo-400" /> CPU 核心数
              </span>
              <span className="font-mono text-indigo-300 font-semibold">
                {cores} 核 <span className="text-slate-500 font-normal">/ 上限 {limits.max_cores} 核</span>
              </span>
            </div>
            <input
              type="range"
              min={1}
              max={limits.max_cores}
              value={cores}
              onChange={(e) => setCores(Number(e.target.value))}
              className="w-full accent-indigo-500"
            />
            <div className="flex gap-2 mt-1.5">
              {[1, 2, 4, 8].filter((n) => n <= limits.max_cores).map((n) => (
                <button
                  type="button"
                  key={n}
                  onClick={() => setCores(n)}
                  className={`px-2.5 py-0.5 text-xs rounded-md border ${
                    cores === n
                      ? 'bg-indigo-600/30 border-indigo-500 text-indigo-200'
                      : 'bg-slate-950 border-slate-800 text-slate-400 hover:border-slate-700'
                  }`}
                >
                  {n}C
                </button>
              ))}
            </div>
          </div>

          {/* RAM */}
          <div>
            <div className="flex justify-between text-sm mb-1.5">
              <span className="flex items-center gap-1.5 text-slate-300">
                <MemoryStick className="w-4 h-4 text-emerald-400" /> 内存大小
              </span>
              <span className="font-mono text-emerald-300 font-semibold">
                {memoryGb} GB <span className="text-slate-500 font-normal">/ 上限 {limits.max_memory_gb} GB</span>
              </span>
            </div>
            <input
              type="range"
              min={1}
              max={limits.max_memory_gb}
              value={memoryGb}
              onChange={(e) => setMemoryGb(Number(e.target.value))}
              className="w-full accent-emerald-500"
            />
            <div className="flex gap-2 mt-1.5">
              {[2, 4, 8, 16].filter((n) => n <= limits.max_memory_gb).map((n) => (
                <button
                  type="button"
                  key={n}
                  onClick={() => setMemoryGb(n)}
                  className={`px-2.5 py-0.5 text-xs rounded-md border ${
                    memoryGb === n
                      ? 'bg-emerald-600/30 border-emerald-500 text-emerald-200'
                      : 'bg-slate-950 border-slate-800 text-slate-400 hover:border-slate-700'
                  }`}
                >
                  {n}G
                </button>
              ))}
            </div>
          </div>

          {/* Disk */}
          <div>
            <div className="flex justify-between text-sm mb-1.5">
              <span className="flex items-center gap-1.5 text-slate-300">
                <HardDrive className="w-4 h-4 text-amber-400" /> 系统盘容量（{limits.storage}）
              </span>
              <span className="font-mono text-amber-300 font-semibold">
                {diskGb} GB <span className="text-slate-500 font-normal">/ {limits.min_disk_gb}~{limits.max_disk_gb} GB</span>
              </span>
            </div>
            <input
              type="range"
              min={limits.min_disk_gb}
              max={limits.max_disk_gb}
              step={4}
              value={diskGb}
              onChange={(e) => setDiskGb(Number(e.target.value))}
              className="w-full accent-amber-500"
            />
            <div className="flex gap-2 mt-1.5">
              {[32, 50, 100, 200].filter((n) => n >= limits.min_disk_gb && n <= limits.max_disk_gb).map((n) => (
                <button
                  type="button"
                  key={n}
                  onClick={() => setDiskGb(n)}
                  className={`px-2.5 py-0.5 text-xs rounded-md border ${
                    diskGb === n
                      ? 'bg-amber-600/30 border-amber-500 text-amber-200'
                      : 'bg-slate-950 border-slate-800 text-slate-400 hover:border-slate-700'
                  }`}
                >
                  {n}G
                </button>
              ))}
            </div>
          </div>

          {/* Root Password */}
          <div>
            <label className="flex items-center gap-1.5 text-sm font-medium text-slate-300 mb-1.5">
              <KeyRound className="w-4 h-4 text-sky-400" /> 初始 root 密码
            </label>
            <div className="flex gap-2">
              <input
                type="text"
                required
                minLength={8}
                value={rootPassword}
                onChange={(e) => setRootPassword(e.target.value)}
                className="flex-1 px-3 py-2 rounded-lg bg-slate-950 border border-slate-700 text-white font-mono text-sm focus:border-indigo-500 focus:outline-none"
              />
              <button
                type="button"
                onClick={() => setRootPassword(generateStrongPassword())}
                className="px-3 py-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs flex items-center gap-1"
                title="随机生成强密码"
              >
                <Wand2 className="w-3.5 h-3.5" /> 生成
              </button>
              <button
                type="button"
                onClick={copyPwd}
                className="px-3 py-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs flex items-center gap-1"
              >
                {copied ? <Check className="w-3.5 h-3.5 text-emerald-400" /> : <Copy className="w-3.5 h-3.5" />}
                {copied ? '已复制' : '复制'}
              </button>
            </div>
            <p className="text-xs text-slate-500 mt-1">{PASSWORD_POLICY_HINT}（Ubuntu 系统内也将同步开启 PAM 强密码校验）</p>
          </div>

          <div className="flex justify-end gap-3 pt-2 border-t border-slate-800">
            <button
              type="button"
              onClick={onClose}
              className="px-4 py-2 rounded-lg text-sm text-slate-300 hover:bg-slate-800"
            >
              取消
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="px-5 py-2 rounded-lg text-sm font-medium bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 text-white"
            >
              {submitting ? '正在提交创建...' : '立即创建并启动'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
};
