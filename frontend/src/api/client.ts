import type { EncryptedSecretEnvelope } from '../utils/secretCrypto';
import type {
  AuditLogItem,
  ConsoleTicket,
  DbInstanceCreatedResponse,
  DbInstanceItem,
  DbSummaryResponse,
  InviteItem,
  JobItem,
  NatMapping,
  OaClientCreated,
  OaClientItem,
  OsTemplate,
  PlatformLimits,
  TokenResponse,
  User,
  UserApiKeyCreatedResponse,
  UserApiKeyItem,
  VmItem,
} from '../types';

const TOKEN_KEY = 'pve_portal_token';

export function getStoredToken(): string | null {
  return localStorage.getItem(TOKEN_KEY);
}

export function setStoredToken(token: string | null) {
  if (token) localStorage.setItem(TOKEN_KEY, token);
  else localStorage.removeItem(TOKEN_KEY);
}

async function req<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = getStoredToken();
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...(init.headers as Record<string, string> | undefined),
  };
  if (token) {
    headers['Authorization'] = `Bearer ${token}`;
  }
  const resp = await fetch(path, { ...init, headers });
  const text = await resp.text();
  let data: any = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { detail: text };
  }
  if (!resp.ok) {
    if (resp.status === 401 && token) {
      setStoredToken(null);
    }
    const detail =
      typeof data?.detail === 'string'
        ? data.detail
        : Array.isArray(data?.detail)
          ? data.detail.map((e: any) => e.msg || JSON.stringify(e)).join('; ')
          : `请求失败 (${resp.status})`;
    throw new Error(detail);
  }
  return data as T;
}

export const api = {
  // Platform & Auth
  getLimits: () => req<PlatformLimits>('/api/v1/limits'),
  login: (username: string, password: string) =>
    req<TokenResponse>('/api/v1/auth/login', {
      method: 'POST',
      body: JSON.stringify({ username, password }),
    }),
  ssoExchange: (sso_ticket: string) =>
    req<TokenResponse>('/api/v1/auth/sso-exchange', {
      method: 'POST',
      body: JSON.stringify({ sso_ticket }),
    }),
  register: (payload: {
    invite_code: string;
    username: string;
    password: string;
    email?: string;
    display_name?: string;
  }) =>
    req<TokenResponse>('/api/v1/auth/register', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  me: () => req<User>('/api/v1/auth/me'),
  logout: () => req<{ status: string }>('/api/v1/auth/logout', { method: 'POST' }),
  changePassword: (old_password: string, new_password: string) =>
    req<{ status: string; message: string; access_token?: string }>('/api/v1/auth/change-password', {
      method: 'POST',
      body: JSON.stringify({ old_password, new_password }),
    }),

  // OS & VMs
  listOsTemplates: () => req<OsTemplate[]>('/api/v1/os-templates'),
  listVms: () => req<VmItem[]>('/api/v1/vms'),
  getVm: (vmId: number) => req<VmItem>(`/api/v1/vms/${vmId}`),
  createVm: (payload: {
    name: string;
    os_template_code: string;
    cores: number;
    memory_gb: number;
    disk_gb: number;
    root_password: string;
  }) =>
    req<{ vm: VmItem; job: JobItem }>('/api/v1/vms', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  powerVm: (vmId: number, action: 'start' | 'stop' | 'shutdown' | 'reboot') =>
    req<{ status: string; vm: VmItem }>(`/api/v1/vms/${vmId}/power`, {
      method: 'POST',
      body: JSON.stringify({ action }),
    }),
  reinstallVm: (vmId: number, payload: { os_template_code?: string; root_password: string }) =>
    req<{ vm: VmItem; job: JobItem }>(`/api/v1/vms/${vmId}/reinstall`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  resetVmPassword: (vmId: number, new_password: string) =>
    req<{ status: string; message: string }>(`/api/v1/vms/${vmId}/reset-password`, {
      method: 'POST',
      body: JSON.stringify({ new_password }),
    }),
  getVmRootPassword: (vmId: number, client_public_key: string) =>
    req<EncryptedSecretEnvelope>(`/api/v1/vms/${vmId}/root-password`, {
      method: 'POST',
      body: JSON.stringify({ client_public_key }),
    }),
  deleteVm: (vmId: number) =>
    req<{ status: string; vmid: number; removed_nat_count: number }>(`/api/v1/vms/${vmId}`, {
      method: 'DELETE',
    }),
  getJob: (jobId: number) => req<JobItem>(`/api/v1/jobs/${jobId}`),

  // NAT
  listVmNats: (vmId: number) => req<NatMapping[]>(`/api/v1/vms/${vmId}/nat-mappings`),
  createVmNat: (
    vmId: number,
    payload: { name: string; protocol: 'tcp' | 'udp' | 'tcp udp'; wan_port?: number | null; lan_port: number }
  ) =>
    req<NatMapping>(`/api/v1/vms/${vmId}/nat-mappings`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  updateVmNat: (
    vmId: number,
    mappingId: number,
    payload: { name?: string; protocol?: 'tcp' | 'udp' | 'tcp udp'; wan_port?: number; lan_port?: number }
  ) =>
    req<NatMapping>(`/api/v1/vms/${vmId}/nat-mappings/${mappingId}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  deleteVmNat: (vmId: number, mappingId: number) =>
    req<{ status: string }>(`/api/v1/vms/${vmId}/nat-mappings/${mappingId}`, {
      method: 'DELETE',
    }),

  // Console
  issueConsoleTicket: (vmId: number, consoleType: 'vnc' | 'term') =>
    req<ConsoleTicket>(`/api/v1/vms/${vmId}/console/ticket?console_type=${consoleType}`, {
      method: 'POST',
    }),

  // Department DBaaS (MySQL & Redis)
  dbSummary: () => req<DbSummaryResponse>('/api/v1/db/summary'),
  dbCreate: (payload: {
    engine: 'mysql' | 'redis';
    name?: string;
    quota_mb: number;
    password?: string;
    redis_policy?: 'noeviction' | 'allkeys-lru';
    allow_external?: boolean;
  }) =>
    req<DbInstanceCreatedResponse>('/api/v1/db/instances', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  dbSetExternalAccess: (instId: number, allow_external: boolean) =>
    req<DbInstanceItem>(`/api/v1/db/instances/${instId}/external-access`, {
      method: 'POST',
      body: JSON.stringify({ allow_external }),
    }),
  dbExpand: (instId: number, quota_mb: number) =>
    req<DbInstanceItem>(`/api/v1/db/instances/${instId}/expand`, {
      method: 'POST',
      body: JSON.stringify({ quota_mb }),
    }),
  dbResetPassword: (instId: number, new_password?: string) =>
    req<{ status: string; new_password: string; connect_command_with_password: string; message: string }>(
      `/api/v1/db/instances/${instId}/reset-password`,
      {
        method: 'POST',
        body: JSON.stringify(new_password ? { new_password } : {}),
      }
    ),
  getDbInstancePassword: (instId: number, client_public_key: string) =>
    req<EncryptedSecretEnvelope>(`/api/v1/db/instances/${instId}/password`, {
      method: 'POST',
      body: JSON.stringify({ client_public_key }),
    }),
  dbPower: (instId: number, action: 'start' | 'stop' | 'restart') =>
    req<DbInstanceItem>(`/api/v1/db/instances/${instId}/power`, {
      method: 'POST',
      body: JSON.stringify({ action }),
    }),
  dbDelete: (instId: number) =>
    req<{ status: string; released_quota_mb: number; removed_wan_port: number }>(`/api/v1/db/instances/${instId}`, {
      method: 'DELETE',
    }),

  // Employee Personal API Keys & AI Skill
  listApiKeys: () => req<UserApiKeyItem[]>('/api/v1/api-keys'),
  createApiKey: (payload: { name: string; expires_in_days?: number | null }) =>
    req<UserApiKeyCreatedResponse>('/api/v1/api-keys', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  toggleApiKey: (keyId: number, is_active?: boolean) =>
    req<UserApiKeyItem>(`/api/v1/api-keys/${keyId}/toggle`, {
      method: 'POST',
      body: JSON.stringify(is_active === undefined ? {} : { is_active }),
    }),
  deleteApiKey: (keyId: number) =>
    req<{ status: string; id: number; name: string }>(`/api/v1/api-keys/${keyId}`, {
      method: 'DELETE',
    }),
  downloadSkillBundle: async () => {
    const token = getStoredToken();
    const resp = await fetch('/api/v1/api-keys/skill-bundle', {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!resp.ok) {
      throw new Error(`下载 Skill 包失败 (${resp.status})`);
    }
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'pve-cloud-skill.zip';
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  },

  // Admin
  adminOverview: () => req<any>('/api/v1/admin/overview'),
  adminUsers: () => req<User[]>('/api/v1/admin/users'),
  adminCreateUser: (payload: {
    username: string;
    password: string;
    employee_id?: string;
    email?: string;
    display_name?: string;
    role: 'user' | 'admin';
  }) =>
    req<User>('/api/v1/admin/users', { method: 'POST', body: JSON.stringify(payload) }),
  adminUpdateUser: (
    userId: number,
    payload: {
      is_active?: boolean;
      role?: 'user' | 'admin';
      password?: string;
      max_vms?: number;
      db_quota_mb?: number;
      redis_quota_mb?: number;
      max_db_instances?: number;
    }
  ) => req<User>(`/api/v1/admin/users/${userId}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  adminDeleteUser: (userId: number, force = false) =>
    req<any>(`/api/v1/admin/users/${userId}?force=${force}`, { method: 'DELETE' }),
  adminInvites: () => req<InviteItem[]>('/api/v1/admin/invites'),
  adminCreateInvite: (payload: {
    employee_id?: string;
    email?: string;
    display_name?: string;
    note?: string;
    max_uses: number;
    expires_in_hours: number;
  }) => req<InviteItem>('/api/v1/admin/invites', { method: 'POST', body: JSON.stringify(payload) }),
  adminRevokeInvite: (inviteId: number) =>
    req<any>(`/api/v1/admin/invites/${inviteId}`, { method: 'DELETE' }),
  adminOaClients: () => req<OaClientItem[]>('/api/v1/admin/oa-clients'),
  adminCreateOaClient: (name: string, scope: 'bot_only' | 'full_admin' = 'bot_only') =>
    req<OaClientCreated>('/api/v1/admin/oa-clients', { method: 'POST', body: JSON.stringify({ name, scope }) }),
  adminUpdateOaClient: (clientId: number, payload: { scope?: 'bot_only' | 'full_admin'; is_active?: boolean }) =>
    req<OaClientItem>(`/api/v1/admin/oa-clients/${clientId}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  adminToggleOaClient: (clientId: number) =>
    req<OaClientItem>(`/api/v1/admin/oa-clients/${clientId}/toggle`, { method: 'POST' }),
  adminDeleteOaClient: (clientId: number) =>
    req<any>(`/api/v1/admin/oa-clients/${clientId}`, { method: 'DELETE' }),
  adminAllVms: () => req<VmItem[]>('/api/v1/admin/vms'),
  adminGetVmRootPassword: (vmId: number, client_public_key: string) =>
    req<EncryptedSecretEnvelope>(`/api/v1/admin/vms/${vmId}/root-password`, {
      method: 'POST',
      body: JSON.stringify({ client_public_key }),
    }),
  adminAllNats: () => req<NatMapping[]>('/api/v1/admin/nat-mappings'),
  adminOpenwrtRedirects: () => req<any[]>('/api/v1/admin/openwrt-redirects'),
  adminAllDbInstances: () => req<DbInstanceItem[]>('/api/v1/admin/db-instances'),
  adminGetDbInstancePassword: (instId: number, client_public_key: string) =>
    req<EncryptedSecretEnvelope>(`/api/v1/admin/db-instances/${instId}/password`, {
      method: 'POST',
      body: JSON.stringify({ client_public_key }),
    }),
  adminDeleteDbInstance: (instId: number) =>
    req<any>(`/api/v1/admin/db-instances/${instId}`, { method: 'DELETE' }),
  adminDbBackups: () => req<any>('/api/v1/admin/db-backups'),
  adminRunDbBackup: () => req<any>('/api/v1/admin/db-backups/run', { method: 'POST' }),
  adminAuditLogs: () => req<AuditLogItem[]>('/api/v1/admin/audit-logs?limit=150'),
};
