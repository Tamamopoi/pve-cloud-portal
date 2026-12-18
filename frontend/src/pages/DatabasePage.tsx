import React, { useEffect, useState } from 'react';
import {
  Database,
  Plus,
  RefreshCw,
  Copy,
  Check,
  KeyRound,
  ArrowUpRight,
  Play,
  Square,
  RotateCw,
  Trash2,
  X,
  Wand2,
  Info,
  AlertTriangle,
  ShieldCheck,
  Globe,
  Lock,
} from 'lucide-react';
import { api } from '../api/client';
import type { DbInstanceCreatedResponse, DbInstanceItem, DbSummaryResponse } from '../types';
import { SecretPasswordCell } from '../components/SecretPasswordCell';
import { copyToClipboard } from '../utils/clipboard';
import {
  formatBytes,
  formatSizeMb,
  generateStrongPassword,
  PASSWORD_POLICY_HINT,
  validateStrongPassword,
} from '../utils/password';

const MYSQL_PRESETS = [1024, 1536, 2048, 3072, 4096, 5120];
const REDIS_PRESETS = [256, 512, 768, 1024, 1536, 2048];

function sizeHint(engine: 'mysql' | 'redis', mb: number): string {
  if (engine === 'mysql') {
    const gb = mb / 1024;
    const textMin = Math.round(gb * 15);
    const textMax = Math.round(gb * 30);
    const bizMin = Math.round(gb * 200);
    const bizMax = Math.round(gb * 400);
    return `约 ${textMin}~${textMax} 万行千字文本，或 ${bizMin}~${bizMax} 万行常规业务表（支持随时在线扩容，建议按需从小规格起步）`;
  }
  const factor = mb / 256;
  const textRows = Math.round(factor * 6);
  const cacheRows = Math.round(factor * 80);
  return `约 ${textRows} 万行千字文本，或 ${cacheRows} 万条常规缓存/Session（支持随时在线扩容）`;
}

export const DatabasePage: React.FC = () => {
  const [data, setData] = useState<DbSummaryResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [refreshSeq, setRefreshSeq] = useState(0);

  // Create modal
  const [showCreate, setShowCreate] = useState(false);
  const [engine, setEngine] = useState<'mysql' | 'redis'>('mysql');
  const [name, setName] = useState('');
  const [quotaMb, setQuotaMb] = useState(1024);
  const [redisPolicy, setRedisPolicy] = useState<'noeviction' | 'allkeys-lru'>('noeviction');
  const [allowExternal, setAllowExternal] = useState(false);
  const [password, setPassword] = useState(() => generateStrongPassword());
  const [creating, setCreating] = useState(false);
  const [createErr, setCreateErr] = useState<string | null>(null);

  // Credential reveal modal (after create / reset password)
  const [credReveal, setCredReveal] = useState<{
    title: string;
    engine: string;
    name: string;
    host: string;
    port: number;
    allowExternal: boolean;
    username: string;
    password: string;
    cli: string;
  } | null>(null);

  // Expand modal
  const [expandTarget, setExpandTarget] = useState<DbInstanceItem | null>(null);
  const [expandQuotaMb, setExpandQuotaMb] = useState(2048);
  const [expanding, setExpanding] = useState(false);
  const [expandErr, setExpandErr] = useState<string | null>(null);

  // Reset password modal
  const [pwdTarget, setPwdTarget] = useState<DbInstanceItem | null>(null);
  const [resetPwd, setResetPwd] = useState(() => generateStrongPassword());
  const [resetting, setResetting] = useState(false);
  const [resetErr, setResetErr] = useState<string | null>(null);

  // Delete modal
  const [delTarget, setDelTarget] = useState<DbInstanceItem | null>(null);
  const [delConfirm, setDelConfirm] = useState('');
  const [deleting, setDeleting] = useState(false);

  const load = async () => {
    setErr(null);
    try {
      const res = await api.dbSummary();
      setData(res);
      setRefreshSeq((n) => n + 1);
    } catch (e: any) {
      setErr(e.message || '加载数据库列表失败');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    load();
  }, []);

  const copyText = async (key: string, val: string) => {
    if (await copyToClipboard(val)) {
      setCopiedKey(key);
      setTimeout(() => setCopiedKey(null), 1500);
    }
  };

  const openCreateModal = (eng: 'mysql' | 'redis') => {
    setEngine(eng);
    setQuotaMb(eng === 'mysql' ? 1024 : 256);
    setName('');
    setRedisPolicy('noeviction');
    setAllowExternal(false);
    setPassword(generateStrongPassword());
    setCreateErr(null);
    setShowCreate(true);
  };

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    const pwdErr = validateStrongPassword(password);
    if (pwdErr) {
      setCreateErr(pwdErr);
      return;
    }
    setCreateErr(null);
    setCreating(true);
    try {
      const res: DbInstanceCreatedResponse = await api.dbCreate({
        engine,
        name: name.trim() || undefined,
        quota_mb: quotaMb,
        password,
        redis_policy: engine === 'redis' ? redisPolicy : undefined,
        allow_external: allowExternal,
      });
      setShowCreate(false);
      setCredReveal({
        title: `${res.instance.engine.toUpperCase()} 实例创建成功`,
        engine: res.instance.engine,
        name: res.instance.name,
        host: res.instance.wan_ip,
        port: res.instance.wan_port,
        allowExternal: res.instance.allow_external,
        username: res.instance.username,
        password: res.password,
        cli: res.connect_command_with_password,
      });
      load();
    } catch (e: any) {
      setCreateErr(e.message || '创建失败');
    } finally {
      setCreating(false);
    }
  };

  const handleToggleExternal = async (inst: DbInstanceItem) => {
    setBusyId(inst.id);
    setErr(null);
    const next = !inst.allow_external;
    try {
      await api.dbSetExternalAccess(inst.id, next);
      setNotice(
        next
          ? `已开启 ${inst.name} 的办公网外部访问（本机与平台虚拟机均可连 ${inst.wan_ip}:${inst.wan_port}）`
          : `已关闭 ${inst.name} 的办公网外部访问（仅平台内虚拟机可连 ${inst.wan_ip}:${inst.wan_port}，连接地址不变）`
      );
      await load();
    } catch (e: any) {
      setErr(e.message || '切换外部访问状态失败');
    } finally {
      setBusyId(null);
    }
  };

  const openExpandModal = (inst: DbInstanceItem) => {
    const step = inst.engine === 'mysql' ? 512 : 256;
    setExpandTarget(inst);
    setExpandQuotaMb(inst.quota_mb + step);
    setExpandErr(null);
  };

  const handleExpand = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!expandTarget) return;
    setExpandErr(null);
    setExpanding(true);
    try {
      await api.dbExpand(expandTarget.id, expandQuotaMb);
      setNotice(`实例 ${expandTarget.name} 已在线扩容至 ${formatSizeMb(expandQuotaMb)}`);
      setExpandTarget(null);
      load();
    } catch (e: any) {
      setExpandErr(e.message || '扩容失败');
    } finally {
      setExpanding(false);
    }
  };

  const openResetPwdModal = (inst: DbInstanceItem) => {
    setPwdTarget(inst);
    setResetPwd(generateStrongPassword());
    setResetErr(null);
  };

  const handleResetPwd = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!pwdTarget) return;
    const pwdErr = validateStrongPassword(resetPwd);
    if (pwdErr) {
      setResetErr(pwdErr);
      return;
    }
    setResetErr(null);
    setResetting(true);
    try {
      const res = await api.dbResetPassword(pwdTarget.id, resetPwd);
      setPwdTarget(null);
      setCredReveal({
        title: `${pwdTarget.engine.toUpperCase()} 密码已实时重置`,
        engine: pwdTarget.engine,
        name: pwdTarget.name,
        host: pwdTarget.wan_ip,
        port: pwdTarget.wan_port,
        allowExternal: pwdTarget.allow_external,
        username: pwdTarget.username,
        password: res.new_password,
        cli: res.connect_command_with_password,
      });
      load();
    } catch (e: any) {
      setResetErr(e.message || '重置失败');
    } finally {
      setResetting(false);
    }
  };

  const handlePower = async (inst: DbInstanceItem, action: 'start' | 'stop' | 'restart') => {
    setBusyId(inst.id);
    setErr(null);
    try {
      await api.dbPower(inst.id, action);
      setNotice(`实例 ${inst.name} 执行 ${action} 成功`);
      await load();
    } catch (e: any) {
      setErr(e.message || '操作失败');
    } finally {
      setBusyId(null);
    }
  };

  const handleDelete = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!delTarget) return;
    if (delConfirm.trim() !== delTarget.name) return;
    setDeleting(true);
    try {
      const res = await api.dbDelete(delTarget.id);
      setNotice(`已删除实例 ${delTarget.name}，释放空间 ${formatSizeMb(res.released_quota_mb)} 并清理 OpenWrt 端口 ${res.removed_wan_port}`);
      setDelTarget(null);
      setDelConfirm('');
      await load();
    } catch (e: any) {
      setErr(e.message || '删除失败');
    } finally {
      setDeleting(false);
    }
  };

  const quota = data?.quota;
  const instances = data?.instances || [];
  const totalPct = quota ? Math.min(100, Math.round((quota.total_allocated_mb / Math.max(1, quota.total_quota_mb)) * 100)) : 0;
  const redisPct = quota ? Math.min(100, Math.round((quota.redis_allocated_mb / Math.max(1, quota.redis_quota_mb)) * 100)) : 0;

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-white flex items-center gap-2">
            <Database className="w-6 h-6 text-indigo-400" /> 部门 MySQL / Redis 自助服务
          </h1>
          <p className="text-sm text-slate-400 mt-0.5">
            独立容器硬隔离 · XFS 内核级空间配额 · 默认仅平台内网可连（随时一键开关办公网访问） · 每日 03:00 / 15:00 自动跨盘备份
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={load}
            className="flex items-center gap-1.5 px-3 py-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-sm"
          >
            <RefreshCw className="w-4 h-4" /> 刷新
          </button>
          <button
            onClick={() => openCreateModal('mysql')}
            className="flex items-center gap-1.5 px-3.5 py-2 rounded-lg bg-sky-600 hover:bg-sky-500 text-white text-sm font-medium"
          >
            <Plus className="w-4 h-4" /> 申请 MySQL
          </button>
          <button
            onClick={() => openCreateModal('redis')}
            className="flex items-center gap-1.5 px-3.5 py-2 rounded-lg bg-rose-600 hover:bg-rose-500 text-white text-sm font-medium"
          >
            <Plus className="w-4 h-4" /> 申请 Redis
          </button>
        </div>
      </div>

      {/* Quota Summary Cards */}
      {quota && (
        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
          <div className="p-4 rounded-xl bg-slate-900 border border-slate-800 space-y-2">
            <div className="flex justify-between text-xs text-slate-400">
              <span>总空间配额（MySQL + Redis 累计）</span>
              <span className="font-mono text-indigo-300">
                已用 {formatSizeMb(quota.total_allocated_mb)} / {formatSizeMb(quota.total_quota_mb)}
              </span>
            </div>
            <div className="h-2 rounded-full bg-slate-800 overflow-hidden">
              <div className="h-full bg-indigo-500 transition-all" style={{ width: `${totalPct}%` }} />
            </div>
            <div className="text-xs text-slate-400 flex justify-between">
              <span>MySQL 已占 {formatSizeMb(quota.mysql_allocated_mb)}</span>
              <span className="text-emerald-400">剩余可用 {formatSizeMb(quota.total_remaining_mb)}</span>
            </div>
          </div>

          <div className="p-4 rounded-xl bg-slate-900 border border-slate-800 space-y-2">
            <div className="flex justify-between text-xs text-slate-400">
              <span>Redis 专属内存上限</span>
              <span className="font-mono text-rose-300">
                已用 {formatSizeMb(quota.redis_allocated_mb)} / {formatSizeMb(quota.redis_quota_mb)}
              </span>
            </div>
            <div className="h-2 rounded-full bg-slate-800 overflow-hidden">
              <div className="h-full bg-rose-500 transition-all" style={{ width: `${redisPct}%` }} />
            </div>
            <div className="text-xs text-slate-400 flex justify-between">
              <span>最小 256M · 128M 步进</span>
              <span className="text-emerald-400">Redis 还可申请 {formatSizeMb(quota.redis_remaining_mb)}</span>
            </div>
          </div>

          <div className="p-4 rounded-xl bg-slate-900 border border-slate-800 space-y-2">
            <div className="flex justify-between text-xs text-slate-400">
              <span>实例数量上限</span>
              <span className="font-mono text-amber-300">
                {quota.instance_count} / {quota.max_instances} 个
              </span>
            </div>
            <div className="h-2 rounded-full bg-slate-800 overflow-hidden">
              <div
                className="h-full bg-amber-500 transition-all"
                style={{ width: `${Math.min(100, Math.round((quota.instance_count / Math.max(1, quota.max_instances)) * 100))}%` }}
              />
            </div>
            <div className="text-xs text-slate-400">支持拆分多个实例 · 删库自动释放配额与端口</div>
          </div>
        </div>
      )}

      {/* Capacity Reference Banner */}
      <div className="p-4 rounded-xl bg-indigo-950/30 border border-indigo-800/50 text-xs text-slate-300 space-y-2">
        <div className="flex items-center gap-1.5 font-semibold text-indigo-200">
          <Info className="w-4 h-4 text-indigo-400" /> 容量体量参考（避免无脑顶上限申请，随时支持在线秒级扩容）
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3 pt-1 text-slate-300/90 leading-relaxed">
          <div className="space-y-0.5">
            <div className="text-sky-300 font-medium">MySQL 8.0</div>
            <div>
              <span className="font-mono text-white">1G</span> ≈ 15~30 万行千字文本 / 200~400 万行常规业务表（推荐）；
            </div>
            <div>
              <span className="font-mono text-white">5G</span> ≈ 百万级千字文本 / 千万级常规表。
            </div>
          </div>
          <div className="space-y-0.5">
            <div className="text-rose-300 font-medium">Redis 7</div>
            <div>
              <span className="font-mono text-white">256M</span> ≈ 6 万行千字文本 / 80 万条常规缓存；（推荐）
            </div>
            <div>
              <span className="font-mono text-white">1G</span> ≈ 25 万行千字文本 / 300 万条缓存。
            </div>
          </div>
        </div>
        <div className="text-slate-400 pt-1 flex items-start gap-1.5 leading-relaxed">
          <ShieldCheck className="w-3.5 h-3.5 text-emerald-400 shrink-0 mt-0.5" />
          <div>
            <div>Tips：所有实例强制使用强密码（≥8 位且含大小写/数字/符号至少 3 种），</div>
            <div>
              也可通过 OA 服务号发送{' '}
              <code className="px-1.5 py-0.5 rounded bg-slate-900 text-indigo-300">pve db</code> 自助管理。
            </div>
          </div>
        </div>
      </div>

      {notice && (
        <div className="p-3 rounded-lg bg-emerald-950/70 border border-emerald-700 text-emerald-200 text-sm flex justify-between items-center">
          <span>{notice}</span>
          <button onClick={() => setNotice(null)} className="text-emerald-400 hover:text-white"><X className="w-4 h-4" /></button>
        </div>
      )}
      {err && <div className="p-3 rounded-lg bg-rose-950/70 border border-rose-800 text-rose-200 text-sm">{err}</div>}

      {/* Instances List */}
      {loading ? (
        <div className="p-12 text-center text-slate-400 text-sm">正在加载实例与实时用量...</div>
      ) : instances.length === 0 ? (
        <div className="p-12 rounded-2xl bg-slate-900/60 border border-dashed border-slate-700 text-center space-y-3">
          <Database className="w-10 h-10 text-slate-600 mx-auto" />
          <div className="text-slate-300 font-medium">您名下暂无 MySQL 或 Redis 实例</div>
          <p className="text-xs text-slate-500">点击上方「申请 MySQL」或「申请 Redis」，3~10 秒即可交付独立实例并自动配置 OpenWrt 端口映射。</p>
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {instances.map((inst) => {
            const quotaBytes = inst.quota_mb * 1024 * 1024;
            const usedPct = Math.min(100, Math.round((inst.used_bytes / Math.max(1, quotaBytes)) * 100));
            const isMysql = inst.engine === 'mysql';
            const isRunning = inst.status === 'running';
            const wanAddr = `${inst.wan_ip}:${inst.wan_port}`;

            return (
              <div key={inst.id} className="p-5 rounded-2xl bg-slate-900 border border-slate-800 flex flex-col gap-4">
                <div className="flex items-start justify-between gap-2">
                  <div className="flex items-center gap-2.5">
                    <span
                      className={`px-2 py-0.5 rounded-md text-xs font-semibold uppercase ${
                        isMysql
                          ? 'bg-sky-500/20 text-sky-300 border border-sky-500/40'
                          : 'bg-rose-500/20 text-rose-300 border border-rose-500/40'
                      }`}
                    >
                      {inst.engine} {inst.version}
                    </span>
                    <span className="font-semibold text-white text-base">{inst.name}</span>
                    <span className="text-xs font-mono text-slate-500">#{inst.id}</span>
                  </div>
                  <div className="flex items-center gap-1.5">
                    {inst.redis_policy && (
                      <span className="px-2 py-0.5 rounded bg-slate-800 text-slate-300 text-[11px] font-mono">
                        {inst.redis_policy}
                      </span>
                    )}
                    <span
                      className={`px-2 py-0.5 rounded-full text-xs font-medium ${
                        isRunning
                          ? 'bg-emerald-500/20 text-emerald-300 border border-emerald-500/40'
                          : 'bg-slate-800 text-slate-400 border border-slate-700'
                      }`}
                    >
                      {isRunning ? '运行中' : inst.status === 'stopped' ? '已停止' : inst.status}
                    </span>
                  </div>
                </div>

                {/* Usage bar */}
                <div className="space-y-1.5">
                  <div className="flex justify-between text-xs text-slate-400">
                    <span>{isMysql ? '实际磁盘占用（XFS 硬配额）' : '实时内存占用（maxmemory 硬限）'}</span>
                    <span className="font-mono text-slate-200">
                      {formatBytes(inst.used_bytes)} / {formatSizeMb(inst.quota_mb)} ({usedPct}%)
                    </span>
                  </div>
                  <div className="h-2 rounded-full bg-slate-800 overflow-hidden">
                    <div
                      className={`h-full transition-all ${usedPct > 85 ? 'bg-rose-500' : isMysql ? 'bg-sky-500' : 'bg-rose-400'}`}
                      style={{ width: `${Math.max(usedPct, inst.used_bytes > 0 ? 2 : 0)}%` }}
                    />
                  </div>
                </div>

                {/* Connection box */}
                <div className="p-3 rounded-xl bg-slate-950 border border-slate-800 space-y-2 text-xs">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-slate-400">统一连接地址：</span>
                    <div className="flex items-center gap-1.5 font-mono text-emerald-300">
                      <span>{wanAddr}</span>
                      <button
                        onClick={() => copyText(`addr-${inst.id}`, wanAddr)}
                        className="text-slate-400 hover:text-white"
                        title="复制地址"
                      >
                        {copiedKey === `addr-${inst.id}` ? <Check className="w-3.5 h-3.5 text-emerald-400" /> : <Copy className="w-3.5 h-3.5" />}
                      </button>
                    </div>
                  </div>
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-slate-400">登录账号：</span>
                    <span className="font-mono text-slate-300">
                      {isMysql ? 'root（独立实例管理员，可自由建库）' : '无用户名（仅需密码认证）'}
                    </span>
                  </div>
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-slate-400">{isMysql ? 'root 密码：' : '访问密码：'}</span>
                    <SecretPasswordCell
                      hasPassword={inst.has_password}
                      aad={`db:${inst.id}`}
                      fetchEncrypted={(pub) => api.getDbInstancePassword(inst.id, pub)}
                      refreshKey={refreshSeq}
                      emptyText="未记录（重置后可查看）"
                      onError={(m) => setErr(m)}
                    />
                  </div>
                  <div className="flex items-center justify-between gap-2 pt-1.5 border-t border-slate-800/80">
                    <div className="flex items-center gap-1.5">
                      {inst.allow_external ? (
                        <Globe className="w-3.5 h-3.5 text-amber-400" />
                      ) : (
                        <Lock className="w-3.5 h-3.5 text-emerald-400" />
                      )}
                      <span className="text-slate-300">允许办公网外部访问</span>
                      <span
                        className={`px-1.5 py-0.5 rounded text-[10px] ${
                          inst.allow_external
                            ? 'bg-amber-500/20 text-amber-300'
                            : 'bg-emerald-500/15 text-emerald-300'
                        }`}
                      >
                        {inst.allow_external ? '已开启（本机+虚拟机可连）' : '已关闭（仅平台内虚拟机可连）'}
                      </span>
                    </div>
                    <button
                      type="button"
                      disabled={busyId === inst.id}
                      onClick={() => handleToggleExternal(inst)}
                      className={`relative inline-flex h-5 w-9 shrink-0 cursor-pointer rounded-full border-2 border-transparent transition-colors disabled:opacity-50 ${
                        inst.allow_external ? 'bg-amber-500' : 'bg-slate-700'
                      }`}
                      title={inst.allow_external ? '点击关闭外部访问（仅保留内部虚拟机访问，地址不变）' : '点击开启办公网外部访问（允许本机直连）'}
                    >
                      <span
                        className={`pointer-events-none inline-block h-4 w-4 transform rounded-full bg-white shadow transition ${
                          inst.allow_external ? 'translate-x-4' : 'translate-x-0'
                        }`}
                      />
                    </button>
                  </div>
                  <div className="flex items-center justify-between gap-2 pt-1.5 border-t border-slate-800/80">
                    <code className="font-mono text-indigo-300 truncate">{inst.connect_command}</code>
                    <button
                      onClick={() => copyText(`cli-${inst.id}`, inst.connect_command)}
                      className="text-slate-400 hover:text-white shrink-0"
                      title="复制连接命令"
                    >
                      {copiedKey === `cli-${inst.id}` ? <Check className="w-3.5 h-3.5 text-emerald-400" /> : <Copy className="w-3.5 h-3.5" />}
                    </button>
                  </div>
                </div>

                {/* Actions */}
                <div className="flex flex-wrap items-center justify-between gap-2 pt-1 border-t border-slate-800">
                  <div className="flex flex-wrap gap-1.5">
                    <button
                      onClick={() => openExpandModal(inst)}
                      className="px-2.5 py-1.5 rounded-lg bg-indigo-600/20 hover:bg-indigo-600/30 border border-indigo-500/30 text-indigo-200 text-xs flex items-center gap-1"
                    >
                      <ArrowUpRight className="w-3.5 h-3.5" /> 在线扩容
                    </button>
                    <button
                      onClick={() => openResetPwdModal(inst)}
                      className="px-2.5 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs flex items-center gap-1"
                    >
                      <KeyRound className="w-3.5 h-3.5" /> 改密
                    </button>
                    {isRunning ? (
                      <>
                        <button
                          disabled={busyId === inst.id}
                          onClick={() => handlePower(inst, 'restart')}
                          className="px-2.5 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs flex items-center gap-1 disabled:opacity-50"
                        >
                          <RotateCw className="w-3.5 h-3.5" /> 重启
                        </button>
                        <button
                          disabled={busyId === inst.id}
                          onClick={() => handlePower(inst, 'stop')}
                          className="px-2.5 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-amber-300 text-xs flex items-center gap-1 disabled:opacity-50"
                        >
                          <Square className="w-3.5 h-3.5" /> 停止
                        </button>
                      </>
                    ) : (
                      <button
                        disabled={busyId === inst.id}
                        onClick={() => handlePower(inst, 'start')}
                        className="px-2.5 py-1.5 rounded-lg bg-emerald-600/20 hover:bg-emerald-600/30 border border-emerald-500/30 text-emerald-300 text-xs flex items-center gap-1 disabled:opacity-50"
                      >
                        <Play className="w-3.5 h-3.5" /> 启动
                      </button>
                    )}
                  </div>
                  <button
                    onClick={() => {
                      setDelTarget(inst);
                      setDelConfirm('');
                    }}
                    className="px-2.5 py-1.5 rounded-lg bg-rose-950/60 hover:bg-rose-900/60 border border-rose-800/60 text-rose-300 text-xs flex items-center gap-1"
                  >
                    <Trash2 className="w-3.5 h-3.5" /> 删除
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Create Modal */}
      {showCreate && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-4">
          <div className="w-full max-w-lg bg-slate-900 border border-slate-700 rounded-2xl shadow-2xl overflow-hidden">
            <div className="flex items-center justify-between px-6 py-4 border-b border-slate-800">
              <h2 className="text-lg font-semibold text-white">申请新 {engine === 'mysql' ? 'MySQL 8.0' : 'Redis 7'} 实例</h2>
              <button onClick={() => setShowCreate(false)} className="p-1 text-slate-400 hover:text-white"><X className="w-5 h-5" /></button>
            </div>
            <form onSubmit={handleCreate} className="p-6 space-y-4">
              {createErr && <div className="p-3 rounded-lg bg-rose-950/70 border border-rose-800 text-rose-200 text-xs">{createErr}</div>}

              <div className="grid grid-cols-2 gap-2">
                {(['mysql', 'redis'] as const).map((eng) => (
                  <button
                    key={eng}
                    type="button"
                    onClick={() => {
                      setEngine(eng);
                      setQuotaMb(eng === 'mysql' ? 1024 : 256);
                    }}
                    className={`py-2 rounded-lg text-sm font-medium border transition ${
                      engine === eng
                        ? eng === 'mysql'
                          ? 'bg-sky-600/25 border-sky-500 text-sky-200'
                          : 'bg-rose-600/25 border-rose-500 text-rose-200'
                        : 'bg-slate-950 border-slate-800 text-slate-400'
                    }`}
                  >
                    {eng === 'mysql' ? 'MySQL 8.0（数据库）' : 'Redis 7（缓存/KV）'}
                  </button>
                ))}
              </div>

              <div>
                <label className="block text-xs text-slate-300 mb-1">实例备注名（可选，留空自动命名）</label>
                <input
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder={engine === 'mysql' ? '如 order-dev' : '如 session-cache'}
                  className="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-700 text-white text-sm"
                />
              </div>

              <div>
                <div className="flex justify-between text-xs mb-1.5">
                  <span className="text-slate-300">申请容量</span>
                  <span className="font-mono text-indigo-300 font-semibold">{formatSizeMb(quotaMb)}</span>
                </div>
                <div className="flex flex-wrap gap-2">
                  {(engine === 'mysql' ? MYSQL_PRESETS : REDIS_PRESETS).map((mb) => {
                    const maxAllowed = quota
                      ? engine === 'redis'
                        ? quota.redis_remaining_mb
                        : quota.total_remaining_mb
                      : 5120;
                    const disabled = mb > maxAllowed;
                    return (
                      <button
                        key={mb}
                        type="button"
                        disabled={disabled}
                        onClick={() => setQuotaMb(mb)}
                        className={`px-3 py-1.5 rounded-lg text-xs font-mono border transition ${
                          quotaMb === mb
                            ? 'bg-indigo-600 border-indigo-500 text-white'
                            : disabled
                              ? 'bg-slate-950 border-slate-800 text-slate-600 cursor-not-allowed'
                              : 'bg-slate-950 border-slate-700 text-slate-300 hover:border-slate-500'
                        }`}
                      >
                        {formatSizeMb(mb)}
                      </button>
                    );
                  })}
                </div>
                <p className="text-[11px] text-indigo-300/90 mt-2 bg-indigo-950/40 border border-indigo-900/60 rounded-lg px-2.5 py-1.5">
                  容量体感：{sizeHint(engine, quotaMb)}
                </p>
              </div>

              {engine === 'redis' && (
                <div>
                  <label className="block text-xs text-slate-300 mb-1.5">内存写满后的处理策略</label>
                  <div className="grid grid-cols-1 gap-2 text-xs">
                    <label className={`p-2.5 rounded-lg border cursor-pointer flex gap-2 ${redisPolicy === 'noeviction' ? 'bg-slate-800/80 border-indigo-500' : 'bg-slate-950 border-slate-800'}`}>
                      <input type="radio" checked={redisPolicy === 'noeviction'} onChange={() => setRedisPolicy('noeviction')} />
                      <div>
                        <div className="font-medium text-white">noeviction（默认 · 写满报错不丢数据）</div>
                        <div className="text-slate-400">保留已有数据，写满时拒绝新写入并返回 OOM，适合任务队列、登录态、重要业务数据，也能及时暴露忘设过期时间的 Bug。</div>
                      </div>
                    </label>
                    <label className={`p-2.5 rounded-lg border cursor-pointer flex gap-2 ${redisPolicy === 'allkeys-lru' ? 'bg-slate-800/80 border-indigo-500' : 'bg-slate-950 border-slate-800'}`}>
                      <input type="radio" checked={redisPolicy === 'allkeys-lru'} onChange={() => setRedisPolicy('allkeys-lru')} />
                      <div>
                        <div className="font-medium text-white">allkeys-lru（纯缓存模式 · 淘汰旧 Key）</div>
                        <div className="text-slate-400">写满时自动淘汰最久未使用的旧 Key，写入不报错，适合纯接口/页面查询缓存。</div>
                      </div>
                    </label>
                  </div>
                </div>
              )}

              <div>
                <label className="block text-xs text-slate-300 mb-1">初始强密码</label>
                <div className="flex gap-2">
                  <input
                    type="text"
                    required
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    className="flex-1 px-3 py-2 rounded-lg bg-slate-950 border border-slate-700 text-white font-mono text-sm"
                  />
                  <button
                    type="button"
                    onClick={() => setPassword(generateStrongPassword())}
                    className="px-3 py-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs flex items-center gap-1"
                  >
                    <Wand2 className="w-3.5 h-3.5" /> 随机
                  </button>
                </div>
                <p className="text-[11px] text-slate-500 mt-1">{PASSWORD_POLICY_HINT}</p>
              </div>

              <label className="flex items-start gap-2.5 p-3 rounded-lg bg-slate-950 border border-slate-800 cursor-pointer text-xs">
                <input
                  type="checkbox"
                  checked={allowExternal}
                  onChange={(e) => setAllowExternal(e.target.checked)}
                  className="mt-0.5 accent-indigo-500"
                />
                <div>
                  <div className="text-slate-200 font-medium">同时允许办公网外部访问（默认关闭）</div>
                  <div className="text-slate-400 mt-0.5">
                    默认仅平台内部虚拟机可通过统一地址访问；如需用办公电脑客户端直连，可勾选或在创建后随时通过卡片开关开启。
                  </div>
                </div>
              </label>

              <div className="flex justify-end gap-2 pt-2 border-t border-slate-800">
                <button type="button" onClick={() => setShowCreate(false)} className="px-4 py-2 rounded-lg text-sm text-slate-300 hover:bg-slate-800">取消</button>
                <button type="submit" disabled={creating} className="px-5 py-2 rounded-lg text-sm font-medium bg-indigo-600 hover:bg-indigo-500 text-white disabled:opacity-50">
                  {creating ? '正在初始化容器与 NAT...' : '立即创建'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Credential Reveal Modal */}
      {credReveal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-4">
          <div className="w-full max-w-lg bg-slate-900 border border-emerald-700/70 rounded-2xl shadow-2xl overflow-hidden">
            <div className="flex items-center justify-between px-6 py-4 border-b border-slate-800 bg-emerald-950/30">
              <h2 className="text-base font-semibold text-emerald-200">{credReveal.title}</h2>
              <button onClick={() => setCredReveal(null)} className="p-1 text-slate-400 hover:text-white"><X className="w-5 h-5" /></button>
            </div>
            <div className="p-6 space-y-3 text-sm">
              <p className="text-xs text-amber-300">请立即妥善保存密码（关闭后不再明文展示，如遗忘可随时点击「改密」在线重置）：</p>
              <div className="p-3.5 rounded-xl bg-slate-950 border border-slate-800 space-y-2 font-mono text-xs">
                <div><span className="text-slate-400">实例名称：</span><span className="text-white">{credReveal.name}</span></div>
                <div><span className="text-slate-400">连接地址：</span><span className="text-emerald-300">{credReveal.host}:{credReveal.port}</span></div>
                <div>
                  <span className="text-slate-400">访问范围：</span>
                  <span className={credReveal.allowExternal ? 'text-amber-300' : 'text-emerald-300'}>
                    {credReveal.allowExternal ? '办公网 + 平台内虚拟机均可访问' : '仅平台内虚拟机可访问（如需本机连请开启卡片上的外部访问开关）'}
                  </span>
                </div>
                {credReveal.username && <div><span className="text-slate-400">用 户 名：</span><span className="text-white">{credReveal.username}</span></div>}
                <div className="flex items-center justify-between gap-2">
                  <div><span className="text-slate-400">密　　码：</span><span className="text-amber-300 select-all">{credReveal.password}</span></div>
                  <button onClick={() => copyText('cred-pwd', credReveal.password)} className="px-2 py-1 rounded bg-slate-800 text-slate-200">
                    {copiedKey === 'cred-pwd' ? '已复制' : '复制密码'}
                  </button>
                </div>
                <div className="pt-2 border-t border-slate-800 flex items-center justify-between gap-2">
                  <span className="text-indigo-300 break-all">{credReveal.cli}</span>
                  <button onClick={() => copyText('cred-cli', credReveal.cli)} className="px-2 py-1 rounded bg-slate-800 text-slate-200 shrink-0">
                    {copiedKey === 'cred-cli' ? '已复制' : '复制命令'}
                  </button>
                </div>
              </div>
              <div className="flex justify-end pt-2">
                <button onClick={() => setCredReveal(null)} className="px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-sm">我已保存</button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Expand Modal */}
      {expandTarget && quota && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-4">
          <div className="w-full max-w-md bg-slate-900 border border-slate-700 rounded-2xl shadow-2xl overflow-hidden">
            <div className="flex items-center justify-between px-5 py-4 border-b border-slate-800">
              <h3 className="text-base font-semibold text-white">在线扩容 · {expandTarget.name}</h3>
              <button onClick={() => setExpandTarget(null)} className="p-1 text-slate-400 hover:text-white"><X className="w-4 h-4" /></button>
            </div>
            <form onSubmit={handleExpand} className="p-5 space-y-4">
              {expandErr && <div className="p-2.5 rounded-lg bg-rose-950/70 border border-rose-800 text-rose-200 text-xs">{expandErr}</div>}
              <div className="text-xs text-slate-400">
                当前配额：<span className="font-mono text-white">{formatSizeMb(expandTarget.quota_mb)}</span> · 剩余可扩：
                <span className="font-mono text-emerald-400">
                  {formatSizeMb(expandTarget.engine === 'redis' ? quota.redis_remaining_mb : quota.total_remaining_mb)}
                </span>
              </div>
              <div className="flex flex-wrap gap-2">
                {(expandTarget.engine === 'mysql' ? MYSQL_PRESETS : REDIS_PRESETS)
                  .filter((mb) => mb > expandTarget.quota_mb)
                  .map((mb) => {
                    const delta = mb - expandTarget.quota_mb;
                    const rem = expandTarget.engine === 'redis' ? quota.redis_remaining_mb : quota.total_remaining_mb;
                    const disabled = delta > rem;
                    return (
                      <button
                        key={mb}
                        type="button"
                        disabled={disabled}
                        onClick={() => setExpandQuotaMb(mb)}
                        className={`px-3 py-1.5 rounded-lg text-xs font-mono border ${
                          expandQuotaMb === mb
                            ? 'bg-indigo-600 border-indigo-500 text-white'
                            : disabled
                              ? 'bg-slate-950 border-slate-800 text-slate-600 cursor-not-allowed'
                              : 'bg-slate-950 border-slate-700 text-slate-300'
                        }`}
                      >
                        {formatSizeMb(mb)}
                      </button>
                    );
                  })}
              </div>
              <div className="flex justify-end gap-2 pt-2">
                <button type="button" onClick={() => setExpandTarget(null)} className="px-3.5 py-1.5 rounded-lg text-xs text-slate-300 hover:bg-slate-800">取消</button>
                <button type="submit" disabled={expanding} className="px-4 py-1.5 rounded-lg text-xs font-medium bg-indigo-600 hover:bg-indigo-500 text-white disabled:opacity-50">
                  {expanding ? '扩容中...' : `确认扩容至 ${formatSizeMb(expandQuotaMb)}`}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Reset Password Modal */}
      {pwdTarget && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-4">
          <div className="w-full max-w-md bg-slate-900 border border-slate-700 rounded-2xl shadow-2xl overflow-hidden">
            <div className="flex items-center justify-between px-5 py-4 border-b border-slate-800">
              <h3 className="text-base font-semibold text-white">重置密码 · {pwdTarget.name}</h3>
              <button onClick={() => setPwdTarget(null)} className="p-1 text-slate-400 hover:text-white"><X className="w-4 h-4" /></button>
            </div>
            <form onSubmit={handleResetPwd} className="p-5 space-y-4">
              {resetErr && <div className="p-2.5 rounded-lg bg-rose-950/70 border border-rose-800 text-rose-200 text-xs">{resetErr}</div>}
              <div>
                <label className="block text-xs text-slate-300 mb-1">新强密码</label>
                <div className="flex gap-2">
                  <input
                    type="text"
                    required
                    value={resetPwd}
                    onChange={(e) => setResetPwd(e.target.value)}
                    className="flex-1 px-3 py-2 rounded-lg bg-slate-950 border border-slate-700 text-white font-mono text-sm"
                  />
                  <button type="button" onClick={() => setResetPwd(generateStrongPassword())} className="px-3 py-2 rounded-lg bg-slate-800 text-slate-200 text-xs">
                    随机
                  </button>
                </div>
                <p className="text-[11px] text-slate-500 mt-1">{PASSWORD_POLICY_HINT}</p>
              </div>
              <div className="flex justify-end gap-2">
                <button type="button" onClick={() => setPwdTarget(null)} className="px-3.5 py-1.5 rounded-lg text-xs text-slate-300 hover:bg-slate-800">取消</button>
                <button type="submit" disabled={resetting} className="px-4 py-1.5 rounded-lg text-xs font-medium bg-sky-600 hover:bg-sky-500 text-white disabled:opacity-50">
                  {resetting ? '重置中...' : '确认实时生效'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Delete Confirm Modal */}
      {delTarget && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-4">
          <div className="w-full max-w-md bg-slate-900 border border-rose-800/70 rounded-2xl shadow-2xl overflow-hidden">
            <div className="flex items-center justify-between px-5 py-4 border-b border-slate-800">
              <h3 className="text-base font-semibold text-rose-300 flex items-center gap-2">
                <AlertTriangle className="w-5 h-5" /> 删除实例 · {delTarget.name}
              </h3>
              <button onClick={() => setDelTarget(null)} className="p-1 text-slate-400 hover:text-white"><X className="w-4 h-4" /></button>
            </div>
            <form onSubmit={handleDelete} className="p-5 space-y-4">
              <p className="text-xs text-slate-300 leading-relaxed">
                将永久销毁该 {delTarget.engine.toUpperCase()} 容器与数据目录，同步移除 OpenWrt 端口映射（{delTarget.wan_port}）并释放{' '}
                <strong>{formatSizeMb(delTarget.quota_mb)}</strong> 配额（近期备份仍保留在备份盘 7 天）。
              </p>
              <div>
                <label className="block text-xs text-slate-400 mb-1">
                  请输入实例名 <span className="font-mono text-rose-300">{delTarget.name}</span> 确认删除
                </label>
                <input
                  value={delConfirm}
                  onChange={(e) => setDelConfirm(e.target.value)}
                  placeholder={delTarget.name}
                  className="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-700 text-white text-sm"
                />
              </div>
              <div className="flex justify-end gap-2">
                <button type="button" onClick={() => setDelTarget(null)} className="px-3.5 py-1.5 rounded-lg text-xs text-slate-300 hover:bg-slate-800">取消</button>
                <button
                  type="submit"
                  disabled={deleting || delConfirm.trim() !== delTarget.name}
                  className="px-4 py-1.5 rounded-lg text-xs font-medium bg-rose-600 hover:bg-rose-500 text-white disabled:opacity-40"
                >
                  {deleting ? '删除中...' : '彻底删除'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
};
