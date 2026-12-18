import React, { useEffect, useState } from 'react';
import {
  Plus,
  RefreshCw,
  Monitor,
  Terminal,
  Play,
  Square,
  RotateCw,
  KeyRound,
  RotateCcw,
  Network,
  Trash2,
  Copy,
  Check,
  Cpu,
  MemoryStick,
  HardDrive,
  Loader2,
} from 'lucide-react';
import { api } from '../api/client';
import type { JobItem, OsTemplate, PlatformLimits, VmItem } from '../types';
import { ConsoleModal } from '../components/ConsoleModal';
import { CreateVmModal } from '../components/CreateVmModal';
import { ReinstallModal } from '../components/ReinstallModal';
import { ResetPasswordModal } from '../components/ResetPasswordModal';
import { NatManagerModal } from '../components/NatManagerModal';
import { SecretPasswordCell } from '../components/SecretPasswordCell';
import { copyToClipboard } from '../utils/clipboard';

function formatBytes(b: number): string {
  if (!b) return '0 B';
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
  let idx = 0;
  let val = b;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx++;
  }
  return `${val.toFixed(1)} ${units[idx]}`;
}

function formatUptime(sec: number): string {
  if (!sec) return '-';
  const d = Math.floor(sec / 86400);
  const h = Math.floor((sec % 86400) / 3600);
  const m = Math.floor((sec % 3600) / 60);
  if (d > 0) return `${d}天 ${h}小时`;
  if (h > 0) return `${h}小时 ${m}分`;
  return `${m}分钟`;
}

export const DashboardPage: React.FC = () => {
  const [vms, setVms] = useState<VmItem[]>([]);
  const [templates, setTemplates] = useState<OsTemplate[]>([]);
  const [limits, setLimits] = useState<PlatformLimits | null>(null);
  const [loading, setLoading] = useState(true);
  const [toast, setToast] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);
  const [activeJobs, setActiveJobs] = useState<Record<number, JobItem>>({});
  const [copiedId, setCopiedId] = useState<number | null>(null);
  const [busyVm, setBusyVm] = useState<number | null>(null);
  const [refreshSeq, setRefreshSeq] = useState(0);

  // Modals
  const [showCreate, setShowCreate] = useState(false);
  const [consoleTarget, setConsoleTarget] = useState<{ vm: VmItem; mode: 'vnc' | 'term' } | null>(null);
  const [reinstallTarget, setReinstallTarget] = useState<VmItem | null>(null);
  const [resetPwdTarget, setResetPwdTarget] = useState<VmItem | null>(null);
  const [natTarget, setNatTarget] = useState<VmItem | null>(null);

  const notify = (type: 'ok' | 'err', text: string) => {
    setToast({ type, text });
    setTimeout(() => setToast(null), 5000);
  };

  const loadAll = async () => {
    try {
      const [vmList, tplList, lim] = await Promise.all([
        api.listVms(),
        api.listOsTemplates(),
        api.getLimits(),
      ]);
      setVms(vmList);
      setTemplates(tplList);
      setLimits(lim);
      setRefreshSeq((n) => n + 1);
    } catch (err: any) {
      notify('err', err.message || '加载虚拟机列表失败');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadAll();
  }, []);

  // Poll active background jobs
  useEffect(() => {
    const jobIds = Object.keys(activeJobs).map(Number);
    if (jobIds.length === 0) return;
    const timer = setInterval(async () => {
      let changed = false;
      const next = { ...activeJobs };
      for (const jid of jobIds) {
        try {
          const j = await api.getJob(jid);
          next[jid] = j;
          if (j.status === 'succeeded' || j.status === 'failed') {
            changed = true;
            delete next[jid];
            notify(j.status === 'succeeded' ? 'ok' : 'err', j.message || `任务 #${jid} ${j.status}`);
          }
        } catch {}
      }
      setActiveJobs(next);
      if (changed) loadAll();
    }, 2000);
    return () => clearInterval(timer);
  }, [activeJobs]);

  const handlePower = async (vm: VmItem, action: 'start' | 'stop' | 'shutdown' | 'reboot') => {
    setBusyVm(vm.id);
    try {
      await api.powerVm(vm.id, action);
      notify('ok', `已对 ${vm.name} 执行 ${action}`);
      await loadAll();
    } catch (err: any) {
      notify('err', err.message || '电源操作失败');
    } finally {
      setBusyVm(null);
    }
  };

  const handleDelete = async (vm: VmItem) => {
    if (
      !confirm(
        `危险操作：确定彻底删除虚拟机 "${vm.name}" (VMID ${vm.vmid}) 吗？\n其磁盘与关联的 ${vm.nat_mappings.length} 条 OpenWrt NAT 端口映射将被一并删除且不可恢复！`
      )
    )
      return;
    setBusyVm(vm.id);
    try {
      const res = await api.deleteVm(vm.id);
      notify('ok', `已删除 ${vm.name}，并自动清理 ${res.removed_nat_count} 条 OpenWrt NAT 映射`);
      await loadAll();
    } catch (err: any) {
      notify('err', err.message || '删除失败');
    } finally {
      setBusyVm(null);
    }
  };

  const statusBadge = (s: string) => {
    const map: Record<string, string> = {
      running: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30',
      stopped: 'bg-slate-700/40 text-slate-300 border-slate-600/40',
      creating: 'bg-indigo-500/20 text-indigo-300 border-indigo-500/40 animate-pulse',
      reinstalling: 'bg-amber-500/20 text-amber-300 border-amber-500/40 animate-pulse',
      deleting: 'bg-rose-500/20 text-rose-300 border-rose-500/40 animate-pulse',
      error: 'bg-rose-500/20 text-rose-300 border-rose-500/40',
    };
    const labels: Record<string, string> = {
      running: '运行中',
      stopped: '已关机',
      creating: '创建中...',
      reinstalling: '重装中...',
      deleting: '删除中...',
      error: '异常',
    };
    return (
      <span className={`px-2 py-0.5 text-xs rounded-full border font-medium ${map[s] || map.stopped}`}>
        {labels[s] || s}
      </span>
    );
  };

  const activeJobsList = Object.values(activeJobs);

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-white flex items-center gap-2.5">
            我的云服务器
            {limits?.default_max_vms_per_user ? (
              <span className="text-xs font-mono font-normal px-2 py-0.5 rounded-full bg-slate-800 text-slate-300 border border-slate-700">
                已用 {vms.length} / {limits.default_max_vms_per_user} 台
              </span>
            ) : null}
          </h1>
          <p className="text-sm text-slate-400 mt-0.5">
            支持自助创建、重装、Web 控制台、在线重置 root 密码与 OpenWrt NAT 端口映射
          </p>
        </div>
        <div className="flex items-center gap-2.5">
          <button
            onClick={loadAll}
            className="flex items-center gap-1.5 px-3.5 py-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-sm"
          >
            <RefreshCw className="w-4 h-4" /> 刷新
          </button>
          <button
            onClick={() => setShowCreate(true)}
            disabled={!limits}
            className="flex items-center gap-1.5 px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-sm font-medium shadow-lg shadow-indigo-600/20"
          >
            <Plus className="w-4 h-4" /> 新建服务器
          </button>
        </div>
      </div>

      {toast && (
        <div
          className={`p-3.5 rounded-xl border text-sm ${
            toast.type === 'ok'
              ? 'bg-emerald-950/70 border-emerald-700 text-emerald-200'
              : 'bg-rose-950/70 border-rose-800 text-rose-200'
          }`}
        >
          {toast.text}
        </div>
      )}

      {/* Active Jobs Banner */}
      {activeJobsList.length > 0 && (
        <div className="space-y-2">
          {activeJobsList.map((j) => (
            <div
              key={j.id}
              className="p-3.5 rounded-xl bg-indigo-950/40 border border-indigo-700/50 flex items-center justify-between gap-4"
            >
              <div className="flex items-center gap-2.5 text-sm text-indigo-200">
                <Loader2 className="w-4 h-4 animate-spin text-indigo-400" />
                <span>
                  任务 #{j.id}（{j.action}）：{j.message || '执行中...'}
                </span>
              </div>
              <div className="w-36 bg-slate-800 rounded-full h-2 overflow-hidden">
                <div className="bg-indigo-500 h-full transition-all" style={{ width: `${j.progress}%` }} />
              </div>
            </div>
          ))}
        </div>
      )}

      {/* VM Cards */}
      {loading ? (
        <div className="text-center py-16 text-slate-400">正在加载服务器状态...</div>
      ) : vms.length === 0 ? (
        <div className="border border-dashed border-slate-700 rounded-2xl p-12 text-center bg-slate-900/40">
          <p className="text-slate-300 font-medium">还没有属于你的云服务器</p>
          <p className="text-sm text-slate-500 mt-1">
            点击右上角「新建服务器」，最高可选 8 核 / 16G 内存 / 200G 磁盘（自动配置 SSH NAT 映射）
          </p>
          <button
            onClick={() => setShowCreate(true)}
            className="mt-4 inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-sm font-medium"
          >
            <Plus className="w-4 h-4" /> 创建第一台服务器
          </button>
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
          {vms.map((vm) => {
            const isWorking = ['creating', 'reinstalling', 'deleting'].includes(vm.status) || busyVm === vm.id;
            const isRunning = vm.status === 'running';
            return (
              <div
                key={vm.id}
                className="bg-slate-900 border border-slate-800 hover:border-slate-700 rounded-2xl p-5 flex flex-col justify-between gap-4 shadow-lg"
              >
                <div className="space-y-4">
                  {/* Top row */}
                  <div className="flex items-start justify-between gap-3">
                    <div>
                      <div className="flex items-center gap-2.5">
                        <h3 className="text-lg font-semibold text-white">{vm.name}</h3>
                        {statusBadge(vm.status)}
                      </div>
                      <p className="text-xs text-slate-400 font-mono mt-1">
                        VMID {vm.vmid} · {vm.os_template_code} · {vm.storage} · {vm.bridge}
                      </p>
                    </div>
                    {vm.runtime && isRunning && (
                      <div className="text-right text-xs text-slate-400">
                        <div>CPU {(vm.runtime.cpu_usage * 100).toFixed(1)}%</div>
                        <div>运行 {formatUptime(vm.runtime.uptime_seconds)}</div>
                      </div>
                    )}
                  </div>

                  {/* Specs */}
                  <div className="grid grid-cols-3 gap-2.5 text-xs">
                    <div className="p-2.5 rounded-lg bg-slate-950 border border-slate-800/80">
                      <div className="text-slate-500 flex items-center gap-1">
                        <Cpu className="w-3.5 h-3.5 text-indigo-400" /> CPU
                      </div>
                      <div className="text-slate-100 font-semibold mt-0.5">{vm.cores} 核</div>
                    </div>
                    <div className="p-2.5 rounded-lg bg-slate-950 border border-slate-800/80">
                      <div className="text-slate-500 flex items-center gap-1">
                        <MemoryStick className="w-3.5 h-3.5 text-emerald-400" /> 内存
                      </div>
                      <div className="text-slate-100 font-semibold mt-0.5">
                        {vm.memory_mb / 1024} GB
                        {vm.runtime && isRunning && (
                          <span className="text-slate-500 font-normal"> ({formatBytes(vm.runtime.mem_used_bytes)})</span>
                        )}
                      </div>
                    </div>
                    <div className="p-2.5 rounded-lg bg-slate-950 border border-slate-800/80">
                      <div className="text-slate-500 flex items-center gap-1">
                        <HardDrive className="w-3.5 h-3.5 text-amber-400" /> 系统盘
                      </div>
                      <div className="text-slate-100 font-semibold mt-0.5">
                        {vm.disk_gb} GB
                        {vm.runtime && isRunning && vm.runtime.disk_used_bytes != null && vm.runtime.disk_total_bytes ? (
                          <span className="text-slate-500 font-normal">
                            {' '}
                            ({formatBytes(vm.runtime.disk_used_bytes)} /{' '}
                            {Math.round((vm.runtime.disk_used_bytes / vm.runtime.disk_total_bytes) * 100)}%)
                          </span>
                        ) : null}
                      </div>
                    </div>
                  </div>

                  {/* Network & SSH */}
                  <div className="p-3 rounded-xl bg-slate-950 border border-slate-800 space-y-1.5 text-xs">
                    <div className="flex justify-between">
                      <span className="text-slate-500">内网地址 ({vm.bridge})</span>
                      <span className="font-mono text-slate-200">{vm.lan_ip}</span>
                    </div>
                    <div className="flex justify-between items-center gap-2">
                      <span className="text-slate-500">SSH 入口 (OpenWrt NAT)</span>
                      {vm.ssh_command ? (
                        <div className="flex items-center gap-1.5">
                          <code className="text-emerald-300 bg-emerald-950/50 px-2 py-0.5 rounded font-mono">
                            {vm.ssh_command}
                          </code>
                          <button
                            onClick={async () => {
                              if (await copyToClipboard(vm.ssh_command!)) {
                                setCopiedId(vm.id);
                                setTimeout(() => setCopiedId(null), 1500);
                              }
                            }}
                            className="p-1 rounded hover:bg-slate-800 text-slate-400 hover:text-white"
                            title="复制 SSH 命令"
                          >
                            {copiedId === vm.id ? (
                              <Check className="w-3.5 h-3.5 text-emerald-400" />
                            ) : (
                              <Copy className="w-3.5 h-3.5" />
                            )}
                          </button>
                        </div>
                      ) : (
                        <span className="text-slate-500">未映射 SSH</span>
                      )}
                    </div>
                    <div className="flex justify-between items-center gap-2">
                      <span className="text-slate-500">root 密码</span>
                      <SecretPasswordCell
                        hasPassword={vm.has_root_password}
                        aad={`vm:${vm.id}`}
                        fetchEncrypted={(pub) => api.getVmRootPassword(vm.id, pub)}
                        refreshKey={refreshSeq}
                        emptyText="未记录（重置后可查看）"
                        onError={(m) => notify('err', m)}
                      />
                    </div>
                    <div className="flex justify-between">
                      <span className="text-slate-500">已配置 NAT 规则</span>
                      <span className="text-slate-300">{vm.nat_mappings.length} 条</span>
                    </div>
                  </div>

                  {vm.last_error && (
                    <div className="p-2.5 rounded-lg bg-rose-950/60 border border-rose-800/80 text-rose-200 text-xs">
                      最近错误：{vm.last_error}
                    </div>
                  )}
                </div>

                {/* Action buttons */}
                <div className="pt-3 border-t border-slate-800 flex flex-wrap gap-2">
                  <button
                    disabled={!isRunning || isWorking}
                    onClick={() => setConsoleTarget({ vm, mode: 'vnc' })}
                    className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-40 text-white text-xs font-medium"
                  >
                    <Monitor className="w-3.5 h-3.5" /> 控制台
                  </button>
                  <button
                    disabled={!isRunning || isWorking}
                    onClick={() => setConsoleTarget({ vm, mode: 'term' })}
                    className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 disabled:opacity-40 text-slate-200 text-xs"
                  >
                    <Terminal className="w-3.5 h-3.5" /> 终端
                  </button>
                  <button
                    disabled={isWorking}
                    onClick={() => setNatTarget(vm)}
                    className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-emerald-600/20 hover:bg-emerald-600/30 border border-emerald-500/40 text-emerald-200 text-xs"
                  >
                    <Network className="w-3.5 h-3.5" /> NAT 映射 ({vm.nat_mappings.length})
                  </button>
                  <button
                    disabled={isWorking}
                    onClick={() => setResetPwdTarget(vm)}
                    className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs"
                  >
                    <KeyRound className="w-3.5 h-3.5" /> 重置 root 密码
                  </button>
                  <button
                    disabled={isWorking}
                    onClick={() => setReinstallTarget(vm)}
                    className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-amber-600/30 text-amber-200 text-xs"
                  >
                    <RotateCcw className="w-3.5 h-3.5" /> 重装
                  </button>

                  {isRunning ? (
                    <>
                      <button
                        disabled={isWorking}
                        onClick={() => handlePower(vm, 'reboot')}
                        className="flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 text-xs"
                        title="重启"
                      >
                        <RotateCw className="w-3.5 h-3.5" />
                      </button>
                      <button
                        disabled={isWorking}
                        onClick={() => handlePower(vm, 'shutdown')}
                        className="flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 text-xs"
                        title="关机"
                      >
                        <Square className="w-3.5 h-3.5" />
                      </button>
                    </>
                  ) : (
                    <button
                      disabled={isWorking}
                      onClick={() => handlePower(vm, 'start')}
                      className="flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs"
                      title="开机"
                    >
                      <Play className="w-3.5 h-3.5" /> 开机
                    </button>
                  )}

                  <button
                    disabled={isWorking}
                    onClick={() => handleDelete(vm)}
                    className="ml-auto flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-rose-950/70 hover:bg-rose-600 border border-rose-800/60 text-rose-200 hover:text-white text-xs"
                    title="删除虚拟机并清理 NAT 映射"
                  >
                    <Trash2 className="w-3.5 h-3.5" /> 删除
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Modals */}
      {showCreate && limits && (
        <CreateVmModal
          templates={templates}
          limits={limits}
          onCreated={(_vm, job) => {
            setShowCreate(false);
            setActiveJobs((prev) => ({ ...prev, [job.id]: job }));
            notify('ok', '已提交创建任务，正在克隆镜像并配置 OpenWrt SSH 映射...');
            loadAll();
          }}
          onClose={() => setShowCreate(false)}
        />
      )}

      {consoleTarget && (
        <ConsoleModal
          vm={consoleTarget.vm}
          initialMode={consoleTarget.mode}
          onClose={() => setConsoleTarget(null)}
        />
      )}

      {reinstallTarget && (
        <ReinstallModal
          vm={reinstallTarget}
          templates={templates}
          onStarted={(_vm, job) => {
            setReinstallTarget(null);
            setActiveJobs((prev) => ({ ...prev, [job.id]: job }));
            notify('ok', '已提交重装任务，原 IP 与 NAT 映射将被保留');
            loadAll();
          }}
          onClose={() => setReinstallTarget(null)}
        />
      )}

      {resetPwdTarget && (
        <ResetPasswordModal
          vm={resetPwdTarget}
          onSuccess={(msg) => {
            setResetPwdTarget(null);
            notify('ok', msg);
            loadAll();
          }}
          onClose={() => setResetPwdTarget(null)}
        />
      )}

      {natTarget && limits && (
        <NatManagerModal
          vm={natTarget}
          limits={limits}
          onChanged={loadAll}
          onClose={() => setNatTarget(null)}
        />
      )}
    </div>
  );
};
