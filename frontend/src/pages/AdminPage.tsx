import React, { useEffect, useState } from 'react';
import { Users, Ticket, Key, Server, Database, Network, FileText, Plus, Trash2, Copy, Check, RefreshCw, HardDrive, SlidersHorizontal, X } from 'lucide-react';
import { api } from '../api/client';
import type { AuditLogItem, DbInstanceItem, InviteItem, NatMapping, OaClientCreated, OaClientItem, User, VmItem } from '../types';
import { formatBytes, formatSizeMb } from '../utils/password';
import { copyToClipboard } from '../utils/clipboard';
import { SecretPasswordCell } from '../components/SecretPasswordCell';

export const AdminPage: React.FC = () => {
  const [tab, setTab] = useState<'invites' | 'users' | 'oa' | 'vms' | 'dbaas' | 'nats' | 'audit'>('invites');
  const [overview, setOverview] = useState<any>(null);
  const [users, setUsers] = useState<User[]>([]);
  const [invites, setInvites] = useState<InviteItem[]>([]);
  const [oaClients, setOaClients] = useState<OaClientItem[]>([]);
  const [allVms, setAllVms] = useState<VmItem[]>([]);
  const [allDbs, setAllDbs] = useState<DbInstanceItem[]>([]);
  const [backupInfo, setBackupInfo] = useState<any>(null);
  const [backingUp, setBackingUp] = useState(false);
  const [allNats, setAllNats] = useState<NatMapping[]>([]);
  const [openwrtRules, setOpenwrtRules] = useState<any[]>([]);
  const [logs, setLogs] = useState<AuditLogItem[]>([]);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  // User quota edit modal (VM + DB)
  const [quotaUser, setQuotaUser] = useState<User | null>(null);
  const [editMaxVms, setEditMaxVms] = useState(5);
  const [editDbQuotaMb, setEditDbQuotaMb] = useState(5120);
  const [editRedisQuotaMb, setEditRedisQuotaMb] = useState(2048);
  const [editMaxDbs, setEditMaxDbs] = useState(6);
  const [savingQuota, setSavingQuota] = useState(false);

  // Forms
  const [invEmp, setInvEmp] = useState('');
  const [invName, setInvName] = useState('');
  const [invUses, setInvUses] = useState(1);
  const [oaName, setOaName] = useState('');
  const [oaScope, setOaScope] = useState<'bot_only' | 'full_admin'>('bot_only');
  const [newOaCred, setNewOaCred] = useState<OaClientCreated | null>(null);
  const [copiedCode, setCopiedCode] = useState<string | null>(null);
  const [refreshSeq, setRefreshSeq] = useState(0);

  const load = async () => {
    setErr(null);
    try {
      const [ov, us, inv, oac, vms, dbs, bk, nats, ow, al] = await Promise.all([
        api.adminOverview(),
        api.adminUsers(),
        api.adminInvites(),
        api.adminOaClients(),
        api.adminAllVms(),
        api.adminAllDbInstances().catch(() => []),
        api.adminDbBackups().catch(() => null),
        api.adminAllNats(),
        api.adminOpenwrtRedirects(),
        api.adminAuditLogs(),
      ]);
      setOverview(ov);
      setUsers(us);
      setInvites(inv);
      setOaClients(oac);
      setAllVms(vms);
      setAllDbs(dbs);
      setBackupInfo(bk);
      setAllNats(nats);
      setOpenwrtRules(ow);
      setLogs(al);
      setRefreshSeq((n) => n + 1);
    } catch (e: any) {
      setErr(e.message);
    }
  };

  const openQuotaModal = (u: User) => {
    setQuotaUser(u);
    setEditMaxVms(u.max_vms ?? 5);
    setEditDbQuotaMb(u.db_quota_mb ?? 5120);
    setEditRedisQuotaMb(u.redis_quota_mb ?? 2048);
    setEditMaxDbs(u.max_db_instances ?? 6);
  };

  const saveUserQuota = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!quotaUser) return;
    setSavingQuota(true);
    setErr(null);
    try {
      await api.adminUpdateUser(quotaUser.id, {
        max_vms: editMaxVms,
        db_quota_mb: editDbQuotaMb,
        redis_quota_mb: editRedisQuotaMb,
        max_db_instances: editMaxDbs,
      });
      setMsg(`已更新用户 ${quotaUser.username} 的 VM 与 DB 配额`);
      setQuotaUser(null);
      load();
    } catch (e: any) {
      setErr(e.message || '更新配额失败');
    } finally {
      setSavingQuota(false);
    }
  };

  const runBackupNow = async () => {
    setBackingUp(true);
    setErr(null);
    try {
      const res = await api.adminRunDbBackup();
      setBackupInfo(res);
      setMsg(`手动备份完成，快照：${res?.latest?.snapshot || 'OK'}`);
    } catch (e: any) {
      setErr(e.message || '备份执行失败');
    } finally {
      setBackingUp(false);
    }
  };

  useEffect(() => {
    load();
  }, []);

  const copy = async (val: string) => {
    const ok = await copyToClipboard(val);
    if (ok) {
      setCopiedCode(val);
      setTimeout(() => setCopiedCode(null), 1500);
    }
  };

  const createInvite = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const res = await api.adminCreateInvite({
        employee_id: invEmp.trim() || undefined,
        display_name: invName.trim() || undefined,
        max_uses: invUses,
        expires_in_hours: 72,
      });
      setMsg(`已生成邀请码：${res.code}`);
      setInvEmp('');
      setInvName('');
      load();
    } catch (e: any) {
      setErr(e.message);
    }
  };

  const createOaClient = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const res = await api.adminCreateOaClient(oaName.trim(), oaScope);
      setNewOaCred(res);
      setOaName('');
      setOaScope('bot_only');
      load();
    } catch (e: any) {
      setErr(e.message);
    }
  };

  const tabs = [
    { id: 'invites', label: 'OA 邀请码', icon: Ticket },
    { id: 'users', label: '用户管理', icon: Users },
    { id: 'oa', label: 'OA API 密钥', icon: Key },
    { id: 'vms', label: '全部服务器', icon: Server },
    { id: 'dbaas', label: '数据库 & 备份', icon: Database },
    { id: 'nats', label: 'NAT & OpenWrt', icon: Network },
    { id: 'audit', label: '审计日志', icon: FileText },
  ] as const;

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-white">管理员后台</h1>
          <p className="text-sm text-slate-400">管理 OA 对接凭证、注册邀请码、全平台虚拟机与 OpenWrt NAT 规则</p>
        </div>
        <button
          onClick={load}
          className="flex items-center gap-1.5 px-3.5 py-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-sm"
        >
          <RefreshCw className="w-4 h-4" /> 刷新
        </button>
      </div>

      {overview && (
        <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-8 gap-3">
          {[
            ['注册用户', overview.users_count],
            ['托管 VM', overview.vms_count],
            ['运行中 VM', overview.running_vms],
            ['DB 实例', overview.db_instances_count ?? 0],
            ['DB 已分配', formatSizeMb(overview.db_allocated_mb ?? 0)],
            ['托管 NAT', overview.nats_count],
            ['OpenWrt 总规则', overview.openwrt_redirects_count],
            ['OA 客户端', overview.oa_clients],
          ].map(([k, v]) => (
            <div key={String(k)} className="p-3.5 rounded-xl bg-slate-900 border border-slate-800">
              <div className="text-xs text-slate-400">{k}</div>
              <div className="text-xl font-bold text-white mt-1">{v}</div>
            </div>
          ))}
        </div>
      )}

      {msg && <div className="p-3 rounded-lg bg-emerald-950/70 border border-emerald-700 text-emerald-200 text-sm">{msg}</div>}
      {err && <div className="p-3 rounded-lg bg-rose-950/70 border border-rose-800 text-rose-200 text-sm">{err}</div>}

      <div className="flex flex-wrap gap-1.5 border-b border-slate-800 pb-2">
        {tabs.map((t) => {
          const Icon = t.icon;
          return (
            <button
              key={t.id}
              onClick={() => setTab(t.id)}
              className={`flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-sm transition ${
                tab === t.id ? 'bg-indigo-600 text-white font-medium' : 'text-slate-400 hover:bg-slate-800 hover:text-white'
              }`}
            >
              <Icon className="w-4 h-4" /> {t.label}
            </button>
          );
        })}
      </div>

      {/* Invites */}
      {tab === 'invites' && (
        <div className="space-y-4">
          <form onSubmit={createInvite} className="p-4 rounded-xl bg-slate-900 border border-slate-800 flex flex-wrap gap-3 items-end">
            <div>
              <label className="block text-xs text-slate-400 mb-1">绑定工号（可选）</label>
              <input value={invEmp} onChange={(e) => setInvEmp(e.target.value)} placeholder="EMP001" className="px-3 py-1.5 rounded-lg bg-slate-950 border border-slate-700 text-sm text-white" />
            </div>
            <div>
              <label className="block text-xs text-slate-400 mb-1">员工姓名（可选）</label>
              <input value={invName} onChange={(e) => setInvName(e.target.value)} placeholder="张三" className="px-3 py-1.5 rounded-lg bg-slate-950 border border-slate-700 text-sm text-white" />
            </div>
            <div>
              <label className="block text-xs text-slate-400 mb-1">可用次数</label>
              <input type="number" min={1} max={100} value={invUses} onChange={(e) => setInvUses(Number(e.target.value))} className="w-24 px-3 py-1.5 rounded-lg bg-slate-950 border border-slate-700 text-sm text-white" />
            </div>
            <button type="submit" className="flex items-center gap-1 px-4 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-sm">
              <Plus className="w-4 h-4" /> 生成邀请码
            </button>
          </form>

          <div className="bg-slate-900 border border-slate-800 rounded-xl overflow-x-auto">
            <table className="w-full text-sm text-left">
              <thead className="bg-slate-950 text-xs text-slate-400">
                <tr>
                  <th className="px-4 py-2.5">邀请码</th>
                  <th className="px-4 py-2.5">工号 / 姓名</th>
                  <th className="px-4 py-2.5">已用 / 上限</th>
                  <th className="px-4 py-2.5">状态</th>
                  <th className="px-4 py-2.5">来源</th>
                  <th className="px-4 py-2.5 text-right">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800">
                {invites.map((i) => (
                  <tr key={i.id}>
                    <td className="px-4 py-2.5 font-mono text-indigo-300 flex items-center gap-1.5">
                      {i.code}
                      <button onClick={() => copy(i.code)} className="text-slate-400 hover:text-white">
                        {copiedCode === i.code ? <Check className="w-3.5 h-3.5 text-emerald-400" /> : <Copy className="w-3.5 h-3.5" />}
                      </button>
                    </td>
                    <td className="px-4 py-2.5 text-slate-300">{i.employee_id || '-'} / {i.display_name || '-'}</td>
                    <td className="px-4 py-2.5 font-mono">{i.used_count} / {i.max_uses}</td>
                    <td className="px-4 py-2.5">
                      {i.is_revoked ? <span className="text-rose-400">已撤销</span> : i.used_count >= i.max_uses ? <span className="text-slate-500">已用完</span> : <span className="text-emerald-400">有效</span>}
                    </td>
                    <td className="px-4 py-2.5 text-xs text-slate-400">{i.created_by}</td>
                    <td className="px-4 py-2.5 text-right">
                      {!i.is_revoked && (
                        <button
                          onClick={async () => {
                            await api.adminRevokeInvite(i.id);
                            load();
                          }}
                          className="text-xs text-rose-400 hover:text-rose-300"
                        >
                          撤销
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Users */}
      {tab === 'users' && (
        <div className="bg-slate-900 border border-slate-800 rounded-xl overflow-x-auto">
          <table className="w-full text-sm text-left">
            <thead className="bg-slate-950 text-xs text-slate-400">
              <tr>
                <th className="px-4 py-2.5">ID</th>
                <th className="px-4 py-2.5">用户名</th>
                <th className="px-4 py-2.5">工号 / 姓名</th>
                <th className="px-4 py-2.5">角色</th>
                <th className="px-4 py-2.5">VM 数</th>
                <th className="px-4 py-2.5">DB 实例 / 配额</th>
                <th className="px-4 py-2.5">状态</th>
                <th className="px-4 py-2.5 text-right">操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800">
              {users.map((u) => (
                <tr key={u.id}>
                  <td className="px-4 py-2.5 font-mono text-slate-400">{u.id}</td>
                  <td className="px-4 py-2.5 font-medium text-white">{u.username}</td>
                  <td className="px-4 py-2.5 text-slate-300">{u.employee_id || '-'} / {u.display_name || '-'}</td>
                  <td className="px-4 py-2.5">{u.role}</td>
                  <td className="px-4 py-2.5 font-mono">
                    {u.vm_count} / {u.max_vms ?? 5}
                  </td>
                  <td className="px-4 py-2.5 font-mono text-xs text-slate-300">
                    {u.db_count ?? 0} 个（总 {formatSizeMb(u.db_quota_mb ?? 5120)} / Redis {formatSizeMb(u.redis_quota_mb ?? 2048)} / 上限 {u.max_db_instances ?? 6}）
                  </td>
                  <td className="px-4 py-2.5">{u.is_active ? <span className="text-emerald-400">正常</span> : <span className="text-rose-400">禁用</span>}</td>
                  <td className="px-4 py-2.5 text-right space-x-2 whitespace-nowrap">
                    <button onClick={() => openQuotaModal(u)} className="text-xs text-indigo-400 hover:underline">
                      <SlidersHorizontal className="inline w-3 h-3 mr-0.5" />调配额
                    </button>
                    <button
                      onClick={async () => {
                        await api.adminUpdateUser(u.id, { is_active: !u.is_active });
                        load();
                      }}
                      className="text-xs text-sky-400 hover:underline"
                    >
                      {u.is_active ? '禁用' : '启用'}
                    </button>
                    {u.role !== 'admin' && (
                      <button
                        onClick={async () => {
                          if (!confirm(`确定删除用户 ${u.username}（含其全部 VM、DB 与 NAT）吗？`)) return;
                          await api.adminDeleteUser(u.id, true);
                          load();
                        }}
                        className="text-xs text-rose-400 hover:underline"
                      >
                        删除
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* OA API Clients */}
      {tab === 'oa' && (
        <div className="space-y-4">
          <form onSubmit={createOaClient} className="p-4 rounded-xl bg-slate-900 border border-slate-800 flex flex-wrap gap-3 items-end">
            <div>
              <label className="block text-xs text-slate-400 mb-1">新 OA 客户端名称</label>
              <input required value={oaName} onChange={(e) => setOaName(e.target.value)} placeholder="如 hr-oa-prod" className="px-3 py-1.5 rounded-lg bg-slate-950 border border-slate-700 text-sm text-white" />
            </div>
            <div>
              <label className="block text-xs text-slate-400 mb-1">权限范围 (Scope)</label>
              <select
                value={oaScope}
                onChange={(e) => setOaScope(e.target.value as 'bot_only' | 'full_admin')}
                className="px-3 py-1.5 rounded-lg bg-slate-950 border border-slate-700 text-sm text-white"
              >
                <option value="bot_only">bot_only（仅员工自助路径接口，推荐）</option>
                <option value="full_admin">full_admin（含全平台管理接口）</option>
              </select>
            </div>
            <button type="submit" className="flex items-center gap-1 px-4 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-sm">
              <Plus className="w-4 h-4" /> 创建 OA API 凭证
            </button>
          </form>

          {newOaCred && (
            <div className="p-4 rounded-xl bg-amber-950/60 border border-amber-600/70 space-y-2 text-xs">
              <div className="font-semibold text-amber-200">请立即妥善保存以下凭证（关闭后 Bearer Token 不再明文展示）：</div>
              <div className="font-mono text-white break-all">Scope: {newOaCred.scope}</div>
              <div className="font-mono text-white break-all">Bearer Token: {newOaCred.bearer_token}</div>
              <div className="font-mono text-white break-all">HMAC Secret: {newOaCred.hmac_secret}</div>
            </div>
          )}

          <div className="bg-slate-900 border border-slate-800 rounded-xl overflow-x-auto">
            <table className="w-full text-sm text-left">
              <thead className="bg-slate-950 text-xs text-slate-400">
                <tr>
                  <th className="px-4 py-2.5">名称</th>
                  <th className="px-4 py-2.5">Token 前缀</th>
                  <th className="px-4 py-2.5">权限范围</th>
                  <th className="px-4 py-2.5">状态</th>
                  <th className="px-4 py-2.5">最近调用</th>
                  <th className="px-4 py-2.5 text-right">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800">
                {oaClients.map((c) => (
                  <tr key={c.id}>
                    <td className="px-4 py-2.5 font-medium text-white">{c.name}</td>
                    <td className="px-4 py-2.5 font-mono text-slate-300">{c.token_prefix}...</td>
                    <td className="px-4 py-2.5">
                      <span
                        className={`px-2 py-0.5 rounded-full text-xs font-mono ${
                          c.scope === 'full_admin'
                            ? 'bg-amber-500/20 text-amber-300 border border-amber-500/40'
                            : 'bg-indigo-500/20 text-indigo-300 border border-indigo-500/40'
                        }`}
                      >
                        {c.scope || 'bot_only'}
                      </span>
                    </td>
                    <td className="px-4 py-2.5">{c.is_active ? <span className="text-emerald-400">启用</span> : <span className="text-rose-400">禁用</span>}</td>
                    <td className="px-4 py-2.5 text-xs text-slate-400">{c.last_used_at ? new Date(c.last_used_at).toLocaleString() : '从未调用'}</td>
                    <td className="px-4 py-2.5 text-right space-x-3 whitespace-nowrap">
                      <button
                        onClick={async () => {
                          const nextScope = c.scope === 'full_admin' ? 'bot_only' : 'full_admin';
                          if (
                            nextScope === 'full_admin' &&
                            !confirm(`确认将「${c.name}」升级为 full_admin？该凭证将可调用全平台管理接口（建删用户/全员VM）。`)
                          ) {
                            return;
                          }
                          await api.adminUpdateOaClient(c.id, { scope: nextScope });
                          setMsg(`已将 OA 客户端「${c.name}」权限切换为 ${nextScope}`);
                          load();
                        }}
                        className="text-xs text-indigo-400 hover:underline"
                      >
                        切为 {c.scope === 'full_admin' ? 'bot_only' : 'full_admin'}
                      </button>
                      <button onClick={async () => { await api.adminToggleOaClient(c.id); load(); }} className="text-xs text-sky-400">
                        {c.is_active ? '禁用' : '启用'}
                      </button>
                      <button onClick={async () => { if (!confirm('确定删除该 OA 凭证？')) return; await api.adminDeleteOaClient(c.id); load(); }} className="text-xs text-rose-400">
                        <Trash2 className="inline w-3.5 h-3.5" />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* All VMs */}
      {tab === 'vms' && (
        <div className="bg-slate-900 border border-slate-800 rounded-xl overflow-x-auto">
          <table className="w-full text-sm text-left">
            <thead className="bg-slate-950 text-xs text-slate-400">
              <tr>
                <th className="px-4 py-2.5">VMID / 名称</th>
                <th className="px-4 py-2.5">所属用户</th>
                <th className="px-4 py-2.5">规格</th>
                <th className="px-4 py-2.5">内网 IP</th>
                <th className="px-4 py-2.5">SSH 映射</th>
                <th className="px-4 py-2.5">Root 密码</th>
                <th className="px-4 py-2.5">状态</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800">
              {allVms.map((v) => (
                <tr key={v.id}>
                  <td className="px-4 py-2.5 font-medium text-white">{v.vmid} · {v.name}</td>
                  <td className="px-4 py-2.5 text-slate-300">{v.owner_username || v.user_id}</td>
                  <td className="px-4 py-2.5 font-mono text-xs">{v.cores}C / {v.memory_mb / 1024}G / {v.disk_gb}G</td>
                  <td className="px-4 py-2.5 font-mono text-xs">{v.lan_ip}</td>
                  <td className="px-4 py-2.5 font-mono text-xs text-emerald-300">{v.ssh_wan_port ? `${v.wan_ip}:${v.ssh_wan_port}` : '-'}</td>
                  <td className="px-4 py-2.5 whitespace-nowrap">
                    <SecretPasswordCell
                      hasPassword={v.has_root_password}
                      aad={`vm:${v.id}`}
                      fetchEncrypted={(pub) => api.adminGetVmRootPassword(v.id, pub)}
                      refreshKey={refreshSeq}
                      onError={(m) => setErr(m)}
                    />
                  </td>
                  <td className="px-4 py-2.5 text-xs">{v.status}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* All DBs & Backups */}
      {tab === 'dbaas' && (
        <div className="space-y-5">
          {/* Backup Status Panel */}
          <div className="p-5 rounded-xl bg-slate-900 border border-slate-800 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h3 className="text-base font-semibold text-white flex items-center gap-2">
                  <HardDrive className="w-4 h-4 text-indigo-400" /> 部门 MySQL / Redis 自动备份（VM 205 · local-lvm2 物理跨盘）
                </h3>
                <p className="text-xs text-slate-400 mt-0.5">
                  定时计划：{backupInfo?.schedule || '每天 03:00、15:00（保留 7 天）'} · 下次执行：
                  <span className="font-mono text-slate-300">{backupInfo?.next_run || '-'}</span>
                </p>
              </div>
              <button
                onClick={runBackupNow}
                disabled={backingUp}
                className="px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-medium disabled:opacity-50"
              >
                {backingUp ? '正在执行逻辑备份...' : '立即手动备份'}
              </button>
            </div>

            {backupInfo && (
              <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs">
                <div className="p-3 rounded-lg bg-slate-950 border border-slate-800 space-y-1">
                  <div className="text-slate-400">最近一次备份</div>
                  <div className="font-mono text-white">{backupInfo.latest?.snapshot || '暂无'}</div>
                  <div className="text-slate-400">
                    状态：<span className="text-emerald-400">{backupInfo.latest?.status || '-'}</span> · 实例：
                    {backupInfo.latest?.ok_count ?? 0}/{backupInfo.latest?.instance_count ?? 0} · 体积：
                    {formatBytes(backupInfo.latest?.total_bytes ?? 0)}
                  </div>
                </div>
                <div className="p-3 rounded-lg bg-slate-950 border border-slate-800 space-y-1">
                  <div className="text-slate-400">备份盘 (/backup/dbaas · local-lvm2)</div>
                  <div className="font-mono text-white">
                    已用 {formatBytes(backupInfo.backup_disk?.used_bytes ?? 0)} / {formatBytes(backupInfo.backup_disk?.total_bytes ?? 0)}
                  </div>
                  <div className="text-slate-400">
                    SSD 数据盘已用 {formatBytes(backupInfo.data_disk?.used_bytes ?? 0)} / {formatBytes(backupInfo.data_disk?.total_bytes ?? 0)}
                  </div>
                </div>
                <div className="p-3 rounded-lg bg-slate-950 border border-slate-800 space-y-1">
                  <div className="text-slate-400">异机同步模式（/etc/dbaas-backup/remote.env）</div>
                  <div className="font-mono text-amber-300">{backupInfo.remote_mode || 'none'}</div>
                  <div className="text-slate-400 truncate" title={backupInfo.latest?.remote_message}>
                    {backupInfo.latest?.remote_message || '目标服务器就位后编辑 remote.env 即可启用 rsync/SMB/S3 同步'}
                  </div>
                </div>
              </div>
            )}

            {backupInfo?.snapshots?.length > 0 && (
              <div className="overflow-x-auto">
                <table className="w-full text-xs text-left">
                  <thead className="bg-slate-950 text-slate-400">
                    <tr>
                      <th className="px-3 py-2">快照目录</th>
                      <th className="px-3 py-2">状态</th>
                      <th className="px-3 py-2">成功 / 总数</th>
                      <th className="px-3 py-2">总大小</th>
                      <th className="px-3 py-2">异机同步</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800">
                    {backupInfo.snapshots.slice(0, 8).map((s: any) => (
                      <tr key={s.snapshot}>
                        <td className="px-3 py-2 font-mono text-indigo-300">/backup/dbaas/snapshots/{s.snapshot}</td>
                        <td className="px-3 py-2 text-emerald-400">{s.status || 'ok'}</td>
                        <td className="px-3 py-2 font-mono">{s.ok_count ?? '-'} / {s.instance_count ?? '-'}</td>
                        <td className="px-3 py-2 font-mono">{formatBytes(s.total_bytes ?? 0)}</td>
                        <td className="px-3 py-2 text-slate-400">{s.remote_status || '-'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {/* All DB Instances Table */}
          <div className="bg-slate-900 border border-slate-800 rounded-xl overflow-x-auto">
            <div className="px-4 py-3 border-b border-slate-800 text-sm font-medium text-white">
              全员 MySQL / Redis 实例 ({allDbs.length})
            </div>
            <table className="w-full text-sm text-left">
              <thead className="bg-slate-950 text-xs text-slate-400">
                <tr>
                  <th className="px-4 py-2.5">ID / 实例</th>
                  <th className="px-4 py-2.5">所属用户</th>
                  <th className="px-4 py-2.5">OpenWrt 入口</th>
                  <th className="px-4 py-2.5">Root 密码</th>
                  <th className="px-4 py-2.5">实时用量 / 配额</th>
                  <th className="px-4 py-2.5">策略 / 状态</th>
                  <th className="px-4 py-2.5 text-right">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800">
                {allDbs.map((d) => (
                  <tr key={d.id}>
                    <td className="px-4 py-2.5 font-medium text-white">
                      #{d.id} · <span className="uppercase text-xs text-indigo-300">{d.engine}</span> · {d.name}
                    </td>
                    <td className="px-4 py-2.5 text-slate-300">{d.owner_username || d.user_id}</td>
                    <td className="px-4 py-2.5 font-mono text-xs text-emerald-300">{d.wan_ip}:{d.wan_port}</td>
                    <td className="px-4 py-2.5 whitespace-nowrap">
                      <SecretPasswordCell
                        hasPassword={d.has_password}
                        aad={`db:${d.id}`}
                        fetchEncrypted={(pub) => api.adminGetDbInstancePassword(d.id, pub)}
                        refreshKey={refreshSeq}
                        onError={(m) => setErr(m)}
                      />
                    </td>
                    <td className="px-4 py-2.5 font-mono text-xs">
                      {formatBytes(d.used_bytes)} / {formatSizeMb(d.quota_mb)}
                    </td>
                    <td className="px-4 py-2.5 text-xs">
                      <span className={`px-1.5 py-0.5 rounded mr-2 ${d.allow_external ? 'bg-amber-500/20 text-amber-300' : 'bg-emerald-500/15 text-emerald-300'}`}>
                        {d.allow_external ? '外部:开' : '仅内网'}
                      </span>
                      {d.redis_policy ? <span className="font-mono text-slate-400 mr-2">{d.redis_policy}</span> : null}
                      <span className={d.status === 'running' ? 'text-emerald-400' : 'text-slate-400'}>{d.status}</span>
                    </td>
                    <td className="px-4 py-2.5 text-right">
                      <button
                        onClick={async () => {
                          if (!confirm(`确定彻底删除 ${d.owner_username} 的 ${d.engine.toUpperCase()} 实例 ${d.name}？`)) return;
                          await api.adminDeleteDbInstance(d.id);
                          load();
                        }}
                        className="text-xs text-rose-400 hover:underline"
                      >
                        删除
                      </button>
                    </td>
                  </tr>
                ))}
                {allDbs.length === 0 && (
                  <tr>
                    <td colSpan={7} className="px-4 py-8 text-center text-xs text-slate-500">暂无数据库或缓存实例</td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* NAT & OpenWrt live */}
      {tab === 'nats' && (
        <div className="space-y-4">
          <div className="bg-slate-900 border border-slate-800 rounded-xl overflow-x-auto">
            <div className="px-4 py-3 border-b border-slate-800 text-sm font-medium text-white">平台托管 NAT 规则 ({allNats.length})</div>
            <table className="w-full text-sm text-left">
              <thead className="bg-slate-950 text-xs text-slate-400">
                <tr>
                  <th className="px-4 py-2">UCI</th>
                  <th className="px-4 py-2">名称</th>
                  <th className="px-4 py-2">协议</th>
                  <th className="px-4 py-2">外网端口</th>
                  <th className="px-4 py-2">内网目标</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800">
                {allNats.map((n) => (
                  <tr key={n.id}>
                    <td className="px-4 py-2 font-mono text-xs text-slate-400">{n.uci_section}</td>
                    <td className="px-4 py-2 text-white">{n.name}</td>
                    <td className="px-4 py-2 font-mono text-xs uppercase">{n.protocol}</td>
                    <td className="px-4 py-2 font-mono text-xs text-emerald-300">{n.wan_ip}:{n.wan_port}</td>
                    <td className="px-4 py-2 font-mono text-xs">{n.lan_ip}:{n.lan_port}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="bg-slate-900 border border-slate-800 rounded-xl overflow-x-auto">
            <div className="px-4 py-3 border-b border-slate-800 text-sm font-medium text-white">OpenWrt 实时全部 DNAT 规则 ({openwrtRules.length})</div>
            <table className="w-full text-sm text-left">
              <thead className="bg-slate-950 text-xs text-slate-400">
                <tr>
                  <th className="px-4 py-2">Section</th>
                  <th className="px-4 py-2">Name</th>
                  <th className="px-4 py-2">Proto</th>
                  <th className="px-4 py-2">WAN Port</th>
                  <th className="px-4 py-2">Target</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800">
                {openwrtRules.map((r, i) => (
                  <tr key={i}>
                    <td className="px-4 py-2 font-mono text-xs text-slate-400">{r.section}</td>
                    <td className="px-4 py-2 text-slate-200">{r.name}</td>
                    <td className="px-4 py-2 font-mono text-xs">{r.proto}</td>
                    <td className="px-4 py-2 font-mono text-xs text-indigo-300">{r.src_dport}</td>
                    <td className="px-4 py-2 font-mono text-xs">{r.dest_ip}:{r.dest_port}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Audit Logs */}
      {tab === 'audit' && (
        <div className="bg-slate-900 border border-slate-800 rounded-xl overflow-x-auto">
          <table className="w-full text-xs text-left">
            <thead className="bg-slate-950 text-slate-400">
              <tr>
                <th className="px-3 py-2.5">时间</th>
                <th className="px-3 py-2.5">操作者</th>
                <th className="px-3 py-2.5">动作</th>
                <th className="px-3 py-2.5">目标</th>
                <th className="px-3 py-2.5">详情</th>
                <th className="px-3 py-2.5">来源 IP</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800">
              {logs.map((l) => (
                <tr key={l.id}>
                  <td className="px-3 py-2 whitespace-nowrap text-slate-400">{new Date(l.created_at).toLocaleString()}</td>
                  <td className="px-3 py-2 font-mono text-indigo-300">{l.actor_type}:{l.actor_id}</td>
                  <td className="px-3 py-2 font-mono text-white">{l.action}</td>
                  <td className="px-3 py-2 font-mono text-slate-300">{l.target_type || '-'}:{l.target_id || '-'}</td>
                  <td className="px-3 py-2 font-mono text-slate-400 max-w-md truncate">{l.detail || '-'}</td>
                  <td className="px-3 py-2 font-mono text-slate-500">{l.ip_address || '-'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Adjust User DB Quota Modal */}
      {quotaUser && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-4">
          <div className="w-full max-w-sm bg-slate-900 border border-slate-700 rounded-2xl shadow-2xl overflow-hidden">
            <div className="flex items-center justify-between px-5 py-3.5 border-b border-slate-800">
              <h3 className="text-base font-semibold text-white">调整资源配额 · {quotaUser.username}</h3>
              <button onClick={() => setQuotaUser(null)} className="p-1 text-slate-400 hover:text-white"><X className="w-4 h-4" /></button>
            </div>
            <form onSubmit={saveUserQuota} className="p-5 space-y-3.5 text-sm">
              <div>
                <label className="block text-xs text-slate-400 mb-1">个人虚拟机数量上限（默认 5 台）</label>
                <input
                  type="number"
                  min={1}
                  max={50}
                  value={editMaxVms}
                  onChange={(e) => setEditMaxVms(Number(e.target.value))}
                  className="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-700 text-white font-mono"
                />
              </div>
              <div>
                <label className="block text-xs text-slate-400 mb-1">DB 总空间上限（MB，默认 5120 = 5G）</label>
                <input
                  type="number"
                  min={512}
                  max={51200}
                  step={512}
                  value={editDbQuotaMb}
                  onChange={(e) => setEditDbQuotaMb(Number(e.target.value))}
                  className="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-700 text-white font-mono"
                />
              </div>
              <div>
                <label className="block text-xs text-slate-400 mb-1">Redis 专属上限（MB，默认 2048 = 2G）</label>
                <input
                  type="number"
                  min={256}
                  max={20480}
                  step={256}
                  value={editRedisQuotaMb}
                  onChange={(e) => setEditRedisQuotaMb(Number(e.target.value))}
                  className="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-700 text-white font-mono"
                />
              </div>
              <div>
                <label className="block text-xs text-slate-400 mb-1">最大实例数（默认 6）</label>
                <input
                  type="number"
                  min={1}
                  max={30}
                  value={editMaxDbs}
                  onChange={(e) => setEditMaxDbs(Number(e.target.value))}
                  className="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-700 text-white font-mono"
                />
              </div>
              <div className="flex justify-end gap-2 pt-2">
                <button type="button" onClick={() => setQuotaUser(null)} className="px-3.5 py-1.5 rounded-lg text-xs text-slate-300 hover:bg-slate-800">取消</button>
                <button type="submit" disabled={savingQuota} className="px-4 py-1.5 rounded-lg text-xs font-medium bg-indigo-600 hover:bg-indigo-500 text-white disabled:opacity-50">
                  {savingQuota ? '保存中...' : '保存配额'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
};
