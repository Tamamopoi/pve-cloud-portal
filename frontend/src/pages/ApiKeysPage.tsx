import React, { useEffect, useState } from 'react';
import { KeyRound, Plus, Trash2, Copy, Check, Download, RefreshCw, Sparkles, ShieldCheck, X } from 'lucide-react';
import { api } from '../api/client';
import type { UserApiKeyCreatedResponse, UserApiKeyItem } from '../types';
import { copyToClipboard } from '../utils/clipboard';

export const ApiKeysPage: React.FC = () => {
  const [keys, setKeys] = useState<UserApiKeyItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [name, setName] = useState('');
  const [days, setDays] = useState<string>('');
  const [creating, setCreating] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [createdKey, setCreatedKey] = useState<UserApiKeyCreatedResponse | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const load = async () => {
    setErr(null);
    try {
      setKeys(await api.listApiKeys());
    } catch (e: any) {
      setErr(e.message || '加载 API Key 列表失败');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    load();
  }, []);

  const copy = async (id: string, val: string) => {
    const ok = await copyToClipboard(val);
    if (ok) {
      setCopiedId(id);
      setTimeout(() => setCopiedId(null), 1500);
    } else {
      setErr('浏览器拦截了自动复制，请手动选中文本复制');
    }
  };

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    setErr(null);
    setCreating(true);
    try {
      const res = await api.createApiKey({
        name: name.trim(),
        expires_in_days: days ? Number(days) : null,
      });
      setCreatedKey(res);
      setName('');
      setDays('');
      load();
    } catch (e: any) {
      setErr(e.message || '创建失败');
    } finally {
      setCreating(false);
    }
  };

  const handleDownloadSkill = async () => {
    setDownloading(true);
    setErr(null);
    try {
      await api.downloadSkillBundle();
      setNotice('已开始下载 pve-cloud-skill.zip，解压至你的 AI 助手 skills 目录即可使用');
    } catch (e: any) {
      setErr(e.message || '下载 Skill 失败');
    } finally {
      setDownloading(false);
    }
  };

  const portalUrl = createdKey?.portal_url || window.location.origin;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-white flex items-center gap-2">
            <KeyRound className="w-6 h-6 text-indigo-400" /> 个人 API 与 AI Skill
          </h1>
          <p className="text-sm text-slate-400 mt-0.5">
            签发个人 API Key 供 AI 助手或脚本操作本人名下的云服务器、OpenWrt NAT 与 MySQL/Redis（也可在 OA 服务号发{' '}
            <code className="px-1.5 py-0.5 rounded bg-slate-800 text-indigo-300">pve api</code> 管理）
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
            onClick={handleDownloadSkill}
            disabled={downloading}
            className="flex items-center gap-1.5 px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-sm font-medium disabled:opacity-50"
          >
            <Download className="w-4 h-4" /> {downloading ? '打包中...' : '下载 AI Skill 包 (.zip)'}
          </button>
        </div>
      </div>

      {/* AI Skill quick guide */}
      <div className="p-4 rounded-xl bg-indigo-950/30 border border-indigo-800/50 text-xs text-slate-300 space-y-2">
        <div className="flex items-center gap-1.5 font-semibold text-indigo-200">
          <Sparkles className="w-4 h-4 text-indigo-400" /> 接入主流 AI harness（客户端）接管自助运维
        </div>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-3 pt-1 leading-relaxed">
          <div className="p-2.5 rounded-lg bg-slate-950/70 border border-slate-800/80">
            <div className="font-medium text-white mb-1">1. 生成个人 API Key</div>
            <div className="text-slate-400">
              在下方输入名称创建，
              <br />
              或私聊 OA 服务号发送 <code className="text-indigo-300">{'pve api 创建 {备注}'}</code>。
            </div>
          </div>
          <div className="p-2.5 rounded-lg bg-slate-950/70 border border-slate-800/80">
            <div className="font-medium text-white mb-1">2. 安装 Skill 并写入配置</div>
            <div className="text-slate-400">
              点击右上角下载 AI Skill 包解压至 AI 的 skills 目录，
              <br />
              将 Key 写入 <code className="text-indigo-300">~/.pve-cloud.env</code>。
            </div>
          </div>
          <div className="p-2.5 rounded-lg bg-slate-950/70 border border-slate-800/80">
            <div className="font-medium text-white mb-1">3. 自然语言管理资源</div>
            <div className="text-slate-400">
              直接对 AI 说「查我的 VM 负载」、「给 1 号机加 8080 NAT」、
              <br />
              「建 1G MySQL 并开办公网访问」。
            </div>
          </div>
        </div>
        <div className="text-slate-400 flex items-center gap-1.5 pt-1">
          <ShieldCheck className="w-3.5 h-3.5 text-emerald-400 shrink-0" />
          安全隔离：个人 API Key 可以管理本人名下 VM / NAT / DB 资源，随时可一键禁用或吊销。
        </div>
      </div>

      {notice && (
        <div className="p-3 rounded-lg bg-emerald-950/70 border border-emerald-700 text-emerald-200 text-sm flex justify-between items-center">
          <span>{notice}</span>
          <button onClick={() => setNotice(null)} className="text-emerald-400 hover:text-white"><X className="w-4 h-4" /></button>
        </div>
      )}
      {err && <div className="p-3 rounded-lg bg-rose-950/70 border border-rose-800 text-rose-200 text-sm">{err}</div>}

      {/* Create Form */}
      <form onSubmit={handleCreate} className="p-4 rounded-xl bg-slate-900 border border-slate-800 flex flex-wrap gap-3 items-end">
        <div className="flex-1 min-w-[200px]">
          <label className="block text-xs text-slate-400 mb-1">新 API Key 名称</label>
          <input
            required
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="例如 my-ai / cursor / laptop"
            className="w-full px-3 py-2 rounded-lg bg-slate-950 border border-slate-700 text-sm text-white"
          />
        </div>
        <div>
          <label className="block text-xs text-slate-400 mb-1">有效期</label>
          <select
            value={days}
            onChange={(e) => setDays(e.target.value)}
            className="px-3 py-2 rounded-lg bg-slate-950 border border-slate-700 text-sm text-white"
          >
            <option value="">永不过期</option>
            <option value="30">30 天</option>
            <option value="90">90 天</option>
            <option value="180">180 天</option>
            <option value="365">365 天</option>
          </select>
        </div>
        <button
          type="submit"
          disabled={creating}
          className="flex items-center gap-1.5 px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-sm font-medium disabled:opacity-50"
        >
          <Plus className="w-4 h-4" /> {creating ? '生成中...' : '创建个人 API Key'}
        </button>
      </form>

      {/* One-time reveal box */}
      {createdKey && (
        <div className="p-4 rounded-xl bg-amber-950/40 border border-amber-600/70 space-y-3 text-xs">
          <div className="flex items-center justify-between">
            <span className="font-semibold text-amber-200">
              密钥「{createdKey.key.name}」已生成 —— 请立即复制保存（关闭后不再显示明文）：
            </span>
            <button onClick={() => setCreatedKey(null)} className="text-amber-300 hover:text-white"><X className="w-4 h-4" /></button>
          </div>
          <div className="flex items-center gap-2 p-2.5 rounded-lg bg-slate-950 border border-slate-800 font-mono text-amber-300">
            <span className="flex-1 break-all select-all">{createdKey.api_key}</span>
            <button
              onClick={() => copy('new-key', createdKey.api_key)}
              className="px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-200 shrink-0 flex items-center gap-1"
            >
              {copiedId === 'new-key' ? <Check className="w-3.5 h-3.5 text-emerald-400" /> : <Copy className="w-3.5 h-3.5" />}
              {copiedId === 'new-key' ? '已复制' : '复制 Key'}
            </button>
          </div>
          <div className="space-y-1">
            <div className="text-slate-300">一键写入 <code className="text-indigo-300">~/.pve-cloud.env</code>（供 AI Skill 自动读取）：</div>
            <div className="flex items-start gap-2 p-2.5 rounded-lg bg-slate-950 border border-slate-800 font-mono text-indigo-300">
              <pre className="flex-1 whitespace-pre-wrap break-all">{`PVE_PORTAL_URL=${portalUrl}\nPVE_PORTAL_API_KEY=${createdKey.api_key}`}</pre>
              <button
                onClick={() => copy('env-block', `PVE_PORTAL_URL=${portalUrl}\nPVE_PORTAL_API_KEY=${createdKey.api_key}\n`)}
                className="px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-200 shrink-0"
              >
                {copiedId === 'env-block' ? '已复制' : '复制配置'}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Keys Table */}
      <div className="bg-slate-900 border border-slate-800 rounded-xl overflow-x-auto">
        <div className="px-4 py-3 border-b border-slate-800 text-sm font-medium text-white flex justify-between">
          <span>我的个人 API 密钥（{keys.length} / 10）</span>
          <span className="text-xs font-mono text-slate-400">API Base: {window.location.origin}/api/v1</span>
        </div>
        {loading ? (
          <div className="p-10 text-center text-sm text-slate-400">加载中...</div>
        ) : (
          <table className="w-full text-sm text-left">
            <thead className="bg-slate-950 text-xs text-slate-400">
              <tr>
                <th className="px-4 py-2.5">ID</th>
                <th className="px-4 py-2.5">名称</th>
                <th className="px-4 py-2.5">密钥前缀</th>
                <th className="px-4 py-2.5">状态</th>
                <th className="px-4 py-2.5">过期时间</th>
                <th className="px-4 py-2.5">最近使用</th>
                <th className="px-4 py-2.5 text-right">操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800">
              {keys.map((k) => (
                <tr key={k.id}>
                  <td className="px-4 py-2.5 font-mono text-slate-400">#{k.id}</td>
                  <td className="px-4 py-2.5 font-medium text-white">{k.name}</td>
                  <td className="px-4 py-2.5 font-mono text-xs text-indigo-300">{k.key_prefix}...</td>
                  <td className="px-4 py-2.5">
                    {k.is_active ? (
                      <span className="px-2 py-0.5 rounded-full text-xs bg-emerald-500/20 text-emerald-300">启用</span>
                    ) : (
                      <span className="px-2 py-0.5 rounded-full text-xs bg-slate-800 text-slate-400">已禁用</span>
                    )}
                  </td>
                  <td className="px-4 py-2.5 text-xs text-slate-400">
                    {k.expires_at ? new Date(k.expires_at).toLocaleDateString() : '永不过期'}
                  </td>
                  <td className="px-4 py-2.5 text-xs text-slate-400">
                    {k.last_used_at ? `${new Date(k.last_used_at).toLocaleString()} (${k.last_used_ip || '-'})` : '从未使用'}
                  </td>
                  <td className="px-4 py-2.5 text-right space-x-3 whitespace-nowrap">
                    <button
                      onClick={async () => {
                        await api.toggleApiKey(k.id);
                        load();
                      }}
                      className="text-xs text-sky-400 hover:underline"
                    >
                      {k.is_active ? '禁用' : '启用'}
                    </button>
                    <button
                      onClick={async () => {
                        if (!confirm(`确定永久删除 API Key「${k.name}」吗？使用该密钥的 AI 或脚本将立即失效。`)) return;
                        await api.deleteApiKey(k.id);
                        load();
                      }}
                      className="text-xs text-rose-400 hover:text-rose-300"
                    >
                      <Trash2 className="inline w-3.5 h-3.5" />
                    </button>
                  </td>
                </tr>
              ))}
              {keys.length === 0 && (
                <tr>
                  <td colSpan={7} className="px-4 py-10 text-center text-xs text-slate-500">
                    暂无个人 API Key，点击上方按钮即可生成一个供 AI 助手或脚本使用。
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
};
