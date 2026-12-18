export interface User {
  id: number;
  username: string;
  employee_id?: string | null;
  email?: string | null;
  display_name?: string | null;
  role: 'user' | 'admin';
  is_active: boolean;
  vm_count: number;
  max_vms?: number;
  db_count?: number;
  db_quota_mb?: number;
  redis_quota_mb?: number;
  max_db_instances?: number;
  created_at: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  user: User;
}

export interface PlatformLimits {
  max_cores: number;
  max_memory_gb: number;
  min_disk_gb: number;
  max_disk_gb: number;
  default_max_vms_per_user?: number;
  storage: string;
  bridge: string;
  wan_ip: string;
  nat_port_min: number;
  nat_port_max: number;
}

export interface OsTemplate {
  id: number;
  code: string;
  name: string;
  pve_vmid: number;
  default_user: string;
  min_disk_gb: number;
  description?: string | null;
  is_active: boolean;
}

export interface NatMapping {
  id: number;
  vm_id: number;
  user_id: number;
  name: string;
  protocol: 'tcp' | 'udp' | 'tcp udp';
  wan_port: number;
  lan_port: number;
  wan_ip: string;
  lan_ip: string;
  is_ssh: boolean;
  uci_section: string;
  created_at: string;
}

export interface VmRuntimeStats {
  pve_status: string;
  cpu_usage: number;
  mem_used_bytes: number;
  mem_max_bytes: number;
  disk_used_bytes?: number | null;
  disk_total_bytes?: number | null;
  uptime_seconds: number;
  netin_bytes: number;
  netout_bytes: number;
}

export interface VmItem {
  id: number;
  vmid: number;
  user_id: number;
  owner_username?: string | null;
  name: string;
  os_template_code: string;
  cores: number;
  memory_mb: number;
  disk_gb: number;
  storage: string;
  bridge: string;
  lan_ip: string;
  mac_address?: string | null;
  wan_ip: string;
  ssh_wan_port?: number | null;
  ssh_command?: string | null;
  has_root_password?: boolean;
  status: string;
  last_error?: string | null;
  created_at: string;
  updated_at: string;
  runtime?: VmRuntimeStats | null;
  nat_mappings: NatMapping[];
}

export interface JobItem {
  id: number;
  vm_id?: number | null;
  user_id?: number | null;
  action: string;
  status: 'pending' | 'running' | 'succeeded' | 'failed';
  progress: number;
  message?: string | null;
  created_at: string;
  finished_at?: string | null;
}

export interface ConsoleTicket {
  ws_ticket: string;
  console_type: 'vnc' | 'term';
  ws_path: string;
  vnc_password?: string | null;
  expires_in: number;
}

export interface InviteItem {
  id: number;
  code: string;
  employee_id?: string | null;
  email?: string | null;
  display_name?: string | null;
  note?: string | null;
  max_uses: number;
  used_count: number;
  is_revoked: boolean;
  expires_at?: string | null;
  used_by_user_id?: number | null;
  used_at?: string | null;
  created_by: string;
  created_at: string;
}

export interface OaClientItem {
  id: number;
  name: string;
  token_prefix: string;
  scope: 'bot_only' | 'full_admin';
  is_active: boolean;
  created_at: string;
  last_used_at?: string | null;
}

export interface OaClientCreated extends OaClientItem {
  bearer_token: string;
  hmac_secret: string;
}

export interface AuditLogItem {
  id: number;
  actor_type: string;
  actor_id: string;
  action: string;
  target_type?: string | null;
  target_id?: string | null;
  detail?: string | null;
  ip_address?: string | null;
  created_at: string;
}

export interface DbInstanceItem {
  id: number;
  user_id: number;
  owner_username?: string | null;
  owner_employee_id?: string | null;
  engine: 'mysql' | 'redis';
  name: string;
  version: string;
  quota_mb: number;
  redis_policy?: 'noeviction' | 'allkeys-lru' | null;
  wan_ip: string;
  wan_port: number;
  lan_ip: string;
  lan_port: number;
  uci_section: string;
  container_name: string;
  username: string;
  has_password?: boolean;
  allow_external: boolean;
  status: string;
  last_error?: string | null;
  used_bytes: number;
  disk_used_bytes: number;
  memory_used_bytes?: number | null;
  connect_command: string;
  lan_connect_command: string;
  created_at: string;
  updated_at: string;
}

export interface DbQuotaSummary {
  total_quota_mb: number;
  total_allocated_mb: number;
  total_remaining_mb: number;
  redis_quota_mb: number;
  redis_allocated_mb: number;
  redis_remaining_mb: number;
  mysql_allocated_mb: number;
  instance_count: number;
  max_instances: number;
  mysql_min_mb: number;
  mysql_step_mb: number;
  redis_min_mb: number;
  redis_step_mb: number;
}

export interface DbSummaryResponse {
  quota: DbQuotaSummary;
  instances: DbInstanceItem[];
  capacity_guide: Record<string, string>;
}

export interface DbInstanceCreatedResponse {
  instance: DbInstanceItem;
  password: string;
  connect_command_with_password: string;
}

export interface UserApiKeyItem {
  id: number;
  user_id: number;
  name: string;
  key_prefix: string;
  is_active: boolean;
  expires_at?: string | null;
  last_used_at?: string | null;
  last_used_ip?: string | null;
  created_at: string;
}

export interface UserApiKeyCreatedResponse {
  key: UserApiKeyItem;
  api_key: string;
  portal_url: string;
}
