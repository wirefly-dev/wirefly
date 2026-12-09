// Who is signed in (GET /api/auth/status), and the calls of the sign-in screen and of Settings › Account.
import { api, signedOut } from '../api';

export interface AuthStatus {
  /** sign-in asked at all (WIREFLY_AUTH=off, or Wirefly embedded: false) */
  enabled: boolean;
  /** no account yet: the first one is created with the setup code */
  setup: boolean;
  signed_in: boolean;
  user: string | null;
  /** the desktop app's window: this computer needs no sign-in */
  local: boolean;
  /** a first password, given by someone else, to change before anything else */
  must_change: boolean;
  /** admin: everything; dashboard: the dashboard, widgets included; view: the dashboard, read only */
  role: Role | null;
}

export type Role = 'admin' | 'dashboard' | 'view';

export const ROLES: { id: Role; label: string; hint: string }[] = [
  { id: 'admin', label: 'Admin', hint: 'Everything: flows, dashboard, Studio, settings, accounts' },
  { id: 'dashboard', label: 'Dashboard', hint: 'The dashboard only; its buttons, switches and sliders work' },
  { id: 'view', label: 'Read only', hint: 'The dashboard only, to look at' },
];

export interface LoginResult {
  done: boolean;
  user?: string;
  ticket?: string;
  methods?: ('totp' | 'recovery' | 'passkey')[];
}

export interface SessionInfo {
  id: string;
  created: number;
  last_seen: number;
  agent: string;
  address: string;
  remember: boolean;
  current: boolean;
}

export interface PasskeyInfo {
  id: string;
  name: string;
  rp_id: string;
  created: number;
  last_used: number | null;
}

export interface TokenInfo {
  id: string;
  name: string;
  created: number;
  expires: number | null;
  last_used: number | null;
}

export interface AccountInfo {
  name: string;
  role: Role;
  must_change: boolean;
  totp: boolean;
  recovery_left: number;
  passkeys: PasskeyInfo[];
  sessions: SessionInfo[];
  tokens: TokenInfo[];
}

export interface UserInfo {
  name: string;
  role: Role;
  created: number;
  two_factor: string[];
  must_change: boolean;
  last_seen: number | null;
}

class Auth {
  status = $state<AuthStatus | null>(null);
  /** the session ended while the app was open: the sign-in screen shows over it (edits stay in memory) */
  expired = $state(false);

  constructor() {
    signedOut.handler = (setup) => {
      if (this.status?.signed_in) this.expired = true;
      if (this.status) this.status = { ...this.status, signed_in: false, setup };
    };
  }

  /** may use the whole app (and not only the dashboard) */
  get admin(): boolean {
    return (this.status?.role ?? 'admin') === 'admin';
  }

  /** the dashboard's widgets act on the flows for this account (not read only) */
  get canAct(): boolean {
    return this.status?.role !== 'view';
  }

  async load(): Promise<AuthStatus> {
    this.status = await api.get<AuthStatus>('/api/auth/status');
    return this.status;
  }

  async signOut() {
    await api.post('/api/auth/logout');
    location.reload();
  }
}

export const auth = new Auth();

export const authApi = {
  setup: (code: string, name: string, password: string) => api.post<LoginResult>('/api/auth/setup', { code, name, password }),
  login: (name: string, password: string, remember: boolean) => api.post<LoginResult>('/api/auth/login', { name, password, remember }),
  code: (ticket: string, code: string) => api.post<LoginResult>('/api/auth/login/code', { ticket, code }),
  passkeyOptions: (ticket: string | null, remember: boolean) =>
    api.post<{ ticket: string; options: Record<string, unknown> }>('/api/auth/passkey/options', { ticket, remember }),
  passkeyLogin: (ticket: string, credential: Record<string, unknown>) => api.post<LoginResult>('/api/auth/passkey/login', { ticket, credential }),

  account: () => api.get<AccountInfo>('/api/account'),
  password: (current: string, next: string) => api.put<{ ok: boolean }>('/api/account/password', { current, new: next }),
  totpStart: () => api.post<{ secret: string; uri: string }>('/api/account/totp/start'),
  totpConfirm: (code: string) => api.post<{ recovery_codes: string[] }>('/api/account/totp/confirm', { code }),
  totpOff: (password: string) => api.post<{ ok: boolean }>('/api/account/totp/off', { password }),
  recoveryCodes: (password: string) => api.post<{ recovery_codes: string[] }>('/api/account/recovery-codes', { password }),
  passkeyRegisterOptions: () => api.post<Record<string, unknown>>('/api/account/passkeys/options'),
  passkeyAdd: (name: string, credential: Record<string, unknown>) => api.post<PasskeyInfo>('/api/account/passkeys', { name, credential }),
  passkeyRemove: (id: string) => api.del<{ ok: boolean }>(`/api/account/passkeys/${encodeURIComponent(id)}`),
  sessionEnd: (id: string) => api.del<{ ok: boolean }>(`/api/account/sessions/${encodeURIComponent(id)}`),
  sessionsOthersEnd: () => api.post<{ ended: number }>('/api/account/sessions/others/end'),
  tokenAdd: (name: string, expires: string) => api.post<TokenInfo & { token: string }>('/api/account/tokens', { name, expires }),
  tokenRemove: (id: string) => api.del<{ ok: boolean }>(`/api/account/tokens/${encodeURIComponent(id)}`),

  users: () => api.get<UserInfo[]>('/api/users'),
  userAdd: (name: string, password: string, role: Role) => api.post<{ name: string }>('/api/users', { name, password, role }),
  userRole: (name: string, role: Role) => api.put<{ ok: boolean }>(`/api/users/${encodeURIComponent(name)}/role`, { role }),
  userRemove: (name: string) => api.del<{ ok: boolean }>(`/api/users/${encodeURIComponent(name)}`),
  userReset2fa: (name: string) => api.post<{ ok: boolean }>(`/api/users/${encodeURIComponent(name)}/reset-2fa`),
};
