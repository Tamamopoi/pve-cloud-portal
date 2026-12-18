import React, { useEffect, useState } from 'react';
import { X, Network, Plus, Trash2, Copy, Check, ArrowRight } from 'lucide-react';
import { api } from '../api/client';
import type { NatMapping, PlatformLimits, VmItem } from '../types';
import { copyToClipboard } from '../utils/clipboard';

interface Props {
  vm: VmItem;
  limits: PlatformLimits;
  onChanged: () => void;
  onClose: () => void;
}

export const NatManagerModal: React.FC<Props> = ({ vm, limits, onChanged, onClose }) => {
  const [mappings, setMappings] = useState<NatMapping[]>(vm.nat_mappings || []);
  const [name, setName] = useState('');
  const [protocol, setProtocol] = useState<'tcp' | 'udp' | 'tcp udp'>('tcp');
  const [wanPort, setWanPort] = useState('');
  const [lanPort, setLanPort] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<number | null>(null);

  const refresh = async () => {
    try {
      const list = await api.listVmNats(vm.id);
      setMappings(list);
      onChanged();
    } catch (err: any) {
      setError(err.message);
    }
  };

  useEffect(() => {
    refresh();
  }, [vm.id]);

  const handleAdd = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      await api.createVmNat(vm.id, {
        name: name.trim(),
        protocol,
        wan_port: wanPort.trim() ? Number(wanPort.trim()) : null,
        lan_port: Number(lanPort),
      });
      setName('');
      setWanPort('');
      setLanPort('');
      await refresh();
    } catch (err: any) {
      setError(err.message || '新增映射失败');
    } finally {
      setLoading(false);
    }
  };

  const handleDelete = async (m: NatMapping) => {
    if (!confirm(`确定删除 OpenWrt 映射 "${m.name}" (${m.wan_ip}:${m.wan_port} -> ${m.lan_port}) 吗？`)) return;
    setError(null);
    try {
      await api.deleteVmNat(vm.id, m.id);
      await refresh();
    } catch (err: any) {
      setError(err.message || '删除映射失败');
    }
  };

  const copyAddr = async (m: NatMapping) => {
    const text = m.lan_port === 22 && m.protocol === 'tcp'
      ? `ssh -p ${m.wan_port} root@${m.wan_ip}`
      : `${m.wan_ip}:${m.wan_port}`;
    if (await copyToClipboard(text)) {
      setCopiedId(m.id);
      setTimeout(() => setCopiedId(null), 1500);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-4">
      <div className="w-full max-w-3xl bg-slate-900 border border-slate-700 rounded-2xl shadow-2xl overflow-hidden flex flex-col max-h-[88vh]">
        <div className="flex items-center justify-between px-6 py-4 border-b border-slate-800">
          <div>
            <h2 className="text-lg font-semibold text-white flex items-center gap-2">
              <Network className="w-5 h-5 text-emerald-400" /> OpenWrt NAT 端口映射 · {vm.name}
            </h2>
            <p className="text-xs text-slate-400 mt-0.5">
              外网出口 <span className="font-mono text-slate-200">{limits.wan_ip}</span>（可用端口{' '}
              {limits.nat_port_min}~{limits.nat_port_max}）→ 内网{' '}
              <span className="font-mono text-slate-200">{vm.lan_ip}</span>；删除虚拟机时自动清理全部规则
            </p>
          </div>
          <button onClick={onClose} className="p-1.5 rounded-lg text-slate-400 hover:bg-slate-800">
            <X className="w-5 h-5" />
          </button>
        </div>

        <div className="p-6 overflow-y-auto space-y-5">
          {error && <div className="p-3 rounded-lg bg-rose-950/70 border border-rose-800 text-rose-200 text-sm">{error}</div>}

          {/* Add new mapping */}
          <form onSubmit={handleAdd} className="p-4 rounded-xl bg-slate-950 border border-slate-800 space-y-3">
            <div className="text-xs font-medium text-slate-300">新增端口映射</div>
            <div className="grid grid-cols-2 sm:grid-cols-5 gap-2.5">
              <input
                type="text"
                required
                placeholder="名称 (如 web)"
                value={name}
                onChange={(e) => setName(e.target.value)}
                className="px-3 py-2 rounded-lg bg-slate-900 border border-slate-700 text-white text-sm"
              />
              <select
                value={protocol}
                onChange={(e) => setProtocol(e.target.value as any)}
                className="px-3 py-2 rounded-lg bg-slate-900 border border-slate-700 text-white text-sm"
              >
                <option value="tcp">TCP</option>
                <option value="udp">UDP</option>
                <option value="tcp udp">TCP+UDP</option>
              </select>
              <input
                type="number"
                min={limits.nat_port_min}
                max={limits.nat_port_max}
                placeholder="外网端口(留空自动)"
                value={wanPort}
                onChange={(e) => setWanPort(e.target.value)}
                className="px-3 py-2 rounded-lg bg-slate-900 border border-slate-700 text-white text-sm"
              />
              <input
                type="number"
                required
                min={1}
                max={65535}
                placeholder="内网端口(如 8080)"
                value={lanPort}
                onChange={(e) => setLanPort(e.target.value)}
                className="px-3 py-2 rounded-lg bg-slate-900 border border-slate-700 text-white text-sm"
              />
              <button
                type="submit"
                disabled={loading}
                className="flex items-center justify-center gap-1 px-3 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-sm font-medium disabled:opacity-50"
              >
                <Plus className="w-4 h-4" /> 添加
              </button>
            </div>
          </form>

          {/* List */}
          <div className="border border-slate-800 rounded-xl overflow-hidden">
            <table className="w-full text-sm text-left">
              <thead className="bg-slate-950 text-slate-400 text-xs uppercase">
                <tr>
                  <th className="px-4 py-2.5">规则名</th>
                  <th className="px-4 py-2.5">协议</th>
                  <th className="px-4 py-2.5">映射关系（OpenWrt）</th>
                  <th className="px-4 py-2.5">UCI 标识</th>
                  <th className="px-4 py-2.5 text-right">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800">
                {mappings.length === 0 ? (
                  <tr>
                    <td colSpan={5} className="px-4 py-6 text-center text-slate-500">
                      暂无端口映射
                    </td>
                  </tr>
                ) : (
                  mappings.map((m) => (
                    <tr key={m.id} className="hover:bg-slate-800/40">
                      <td className="px-4 py-3 font-medium text-white">
                        {m.name}
                        {m.is_ssh && (
                          <span className="ml-2 px-1.5 py-0.5 text-[10px] rounded bg-indigo-500/20 text-indigo-300 border border-indigo-500/40">
                            SSH
                          </span>
                        )}
                      </td>
                      <td className="px-4 py-3 font-mono text-xs uppercase text-slate-300">{m.protocol}</td>
                      <td className="px-4 py-3 font-mono text-xs">
                        <span className="text-emerald-300">
                          {m.wan_ip}:{m.wan_port}
                        </span>
                        <ArrowRight className="inline w-3.5 h-3.5 mx-1.5 text-slate-500" />
                        <span className="text-slate-200">
                          {m.lan_ip}:{m.lan_port}
                        </span>
                      </td>
                      <td className="px-4 py-3 font-mono text-xs text-slate-500">{m.uci_section}</td>
                      <td className="px-4 py-3 text-right">
                        <div className="inline-flex items-center gap-1.5">
                          <button
                            onClick={() => copyAddr(m)}
                            className="p-1.5 rounded-md bg-slate-800 hover:bg-slate-700 text-slate-300"
                            title="复制连接地址"
                          >
                            {copiedId === m.id ? (
                              <Check className="w-3.5 h-3.5 text-emerald-400" />
                            ) : (
                              <Copy className="w-3.5 h-3.5" />
                            )}
                          </button>
                          <button
                            onClick={() => handleDelete(m)}
                            className="p-1.5 rounded-md bg-slate-800 hover:bg-rose-600 text-slate-300 hover:text-white"
                            title="删除映射"
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  );
};
