export type Role = "member" | "admin" | "owner";
export type User = { id: number; email: string; name: string; role: Role; must_change_password: boolean };
/** Roles from lowest to highest: each may do what the ones before it can. */
export const ROLES: Role[] = ["member", "admin", "owner"];
export const atLeast = (role: Role, min: Role) => ROLES.indexOf(role) >= ROLES.indexOf(min);
/** An account as admins see it: metadata only, never chats or files. */
export type Person = {
  id: number; email: string; name: string; role: Role; status: "active" | "deactivated";
  created_at: string; last_active_at: string | null; must_change_password: boolean;
  /** Their own monthly budget in micro-dollars; null = the company's default. */
  budget_micros: number | null;
  /** In the People list: what they spent this month, and may spend (null while budgets are off). */
  spent_micros?: number; allowance_micros?: number | null;
};
/** Where the signed-in user stands against their monthly budget (GET /budget/me); amounts in micro-dollars. */
export type Budget = {
  state: "off" | "ok" | "warn" | "blocked";
  spent_micros: number; allowance_micros: number | null; percent: number; company_capped: boolean;
  month: string | null; resets_on: string | null; message: string;
};
/** The company's budget settings (GET /admin/budgets); amounts in micro-dollars. */
export type BudgetSettings = {
  default_budget_micros: number | null; company_cap_micros: number | null; allow_user_keys: boolean;
  auto_approve_micros: number | null;
  company_spent_micros: number; timezone: string; month: string; resets_on: string; max_micros: number;
};
export type BudgetRequest = {
  id: number; user_id: number; user_name: string; user_email: string; user_role: Role;
  month: string; amount_micros: number; reason: string;
  status: "pending" | "approved" | "declined"; auto_approved: boolean;
  decided_by: string | null; decided_at: string | null; decision_note: string; created_at: string;
  spent_micros?: number; allowance_micros?: number | null;
};
export type AppNotification = {
  id: number; kind: string; title: string; body: string; link: string; read_at: string | null; created_at: string;
};
export type UsageModelRow = {
  model: string; provider: string; id: string; cost_micros: number; calls: number;
  input_tokens: number; output_tokens: number; cache_read_tokens: number; cache_write_tokens: number;
  unpriced_calls?: number; unpriced?: boolean;
};
export type MyUsage = {
  month: string; month_start: string; month_end: string; total_micros: number; calls: number;
  by_source: Record<string, number>; by_model: Record<string, number>; models: UsageModelRow[];
};
export type UsagePersonRow = {
  user_id: number; name: string; email: string; role: Role; status: string;
  cost_micros: number; calls: number; input_tokens: number; output_tokens: number;
  cache_read_tokens: number; cache_write_tokens: number;
};
export type AdminUsage = {
  month: string; month_start: string; month_end: string; timezone: string;
  total_micros: number; calls: number; unpriced_calls: number; unpriced_models: string[];
  by_person: UsagePersonRow[]; by_model: UsageModelRow[]; by_source: Record<string, number>;
  trend: { month: string; cost_micros: number; calls: number }[];
};
export type PriceRates = {
  input_micros: number; output_micros: number; cache_read_micros: number; cache_write_micros: number;
};
export type ModelPriceRow = {
  model: string; provider: string; id: string; name: string; in_catalogue: boolean;
  custom: boolean; unpriced: boolean;
  input_micros: number | null; output_micros: number | null;
  cache_read_micros: number | null; cache_write_micros: number | null;
  default: PriceRates | null; fallback: PriceRates | null;
  updated_at: string | null; updated_by: string | null;
};
export type AdminEvent = {
  id: number; at: string; action: string;
  actor_id: number | null; actor: string | null; actor_name: string | null;
  target_user_id: number | null; target: string | null; target_name: string | null;
  details: Record<string, unknown>;
};
/** A pending invite as admins see it (never its link: that is shown once, when it is made). */
export type Invite = {
  id: number; email: string; role: "member" | "admin"; created_at: string; expires_at: string;
  emailed_at: string | null; invited_by: string | null;
};
/** How people join: "open" (anyone), "domains" (addresses at allowed_domains), "closed" (invites only). */
export type SignupMode = "open" | "domains" | "closed";
export type SsoPublic = { enabled: boolean; name: string; only: boolean };
export type SsoAdmin = { enabled: boolean; issuer: string; client_id: string; has_secret: boolean; name: string; sso_only: boolean };
export type SigninSettings = { signup: SignupMode; allowed_domains: string[]; email: boolean; allow_signup: boolean; sso: SsoAdmin };
export type Page<K extends string, T> = Record<K, T[]> & { total: number; offset: number; limit: number; budgets_on?: boolean };
export type FileEntry = { name: string; path: string; type: "dir" | "file"; size?: number; items?: number };
export type Artifact = { path: string; name: string; kind: "uploaded" | "produced"; size: number; modified_at: string };
/** `description` tells the agent when to use the skill; `summary` is the line people read. */
export type Skill = { name: string; description: string; summary: string; path: string; files: number; builtin: boolean };
export type ChatSummary = { id: number; title: string; task_id: number | null; project_id: number | null; updated_at: string };
/** Ongoing work with its own instructions and, optionally, a folder in the workspace ("" = none). */
export type Project = {
  id: number;
  name: string;
  description: string;
  instructions: string;
  folder: string;
  chats: number;
  tasks: number;
  updated_at: string;
};
/** `icon`: a glyph name from app.json (components/icons.tsx, AppIcon); "" = the default grid. */
export type AppSummary = { id: string; title: string; description: string; icon: string; error: string | null };
export type AppDetail = AppSummary & { source: string; chat_id: number | null; running: boolean };
export type Task = {
  id: number;
  name: string;
  prompt: string;
  schedule: string; // cron; "" for a one-off task
  run_at: string | null; // one-off: when it runs (UTC)
  timezone: string;
  enabled: boolean;
  next_run_at: string | null;
  last_run_at: string | null;
  last_status: string;
  last_chat_id: number | null;
  project_id: number | null; // its runs are chats in this project
  model: string; // "provider:model" its runs use; "" = the user's default
};
export type McpServer = {
  name: string;
  transport: "stdio" | "http";
  target: string;
  state: "connected" | "needs_auth" | "error" | "disabled" | "unknown";
  error: string | null;
  tools: { name: string; description: string }[];
  signed_in: boolean;
};
export type McpPreset = {
  id: string;
  name: string;
  description: string;
  url: string;
  added: boolean;
  /** Set when the app takes an optional API key; the key is sent in this header. */
  token_header: string;
  token_label: string;
  /** A logo the app bundles, /connections/<icon>.svg; "" = the name's first letter. */
  icon: string;
};
/** A model in the user's list: from the server's list, or one they added. */
export type ModelEntry = {
  key: string; // "provider:model id"
  provider: string;
  id: string;
  name: string;
  efforts: string[];
  effort: string; // its default effort ("" = none)
  context_window: number; // the server's token window (0 = the model's own)
  max_context_window: number; // the most a user may set (0 = no limit)
  window: number; // the window in use: the user's, else the server's (0 = the model's own)
  custom: boolean;
  enabled: boolean;
  has_key: boolean;
  /** "decision": answers the agent's typed questions (the `decide` tool); never a chat model. */
  kind: "chat" | "decision";
};
/** The user's key and address for one provider. */
export type ProviderEntry = { id: string; name: string; base_url: string; has_api_key: boolean; server: boolean };
export type Settings = {
  model: string; // the default model ("" = the server's)
  effort: string; // the default effort ("" = each model's own)
  custom_models: boolean;
  allowed_providers: string[];
  providers: ProviderEntry[];
  models: ModelEntry[];
  defaults: { model: string; provider: string; base_url: string; has_api_key: boolean };
  /** False: the company pays for AI here and has turned people's own keys off. */
  user_keys: boolean;
};
/** A file size people can read: 812 B, 4.2 KB, 1.3 MB. */
/** Effort levels in plain words: how long the model thinks (the same names the server gives the chat's picker). */
const EFFORT_NAMES: Record<string, string> = { minimal: "Fastest", low: "Quick", medium: "Balanced", high: "Thorough", xhigh: "Extra thorough", max: "Deepest" };
export const effortName = (e: string) => EFFORT_NAMES[e] ?? (e ? e[0].toUpperCase() + e.slice(1) : e);
export const formatSize = (n?: number) =>
  n == null ? "" : n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`;
/** Micro-dollars as money: $12.50, $0.01; an amount that isn't whole cents keeps its digits ($0.0153). */
export function dollars(micros: number) {
  const cents = micros % 10_000 === 0;
  return `$${(micros / 1_000_000).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: cents ? 2 : 6 })}`;
}
/** Dollars a person typed ("12.50", "$1,000") as micro-dollars: null for nothing, NaN for anything else. */
export function toMicros(text: string): number | null {
  const t = text.trim().replace(/^\$/, "").replace(/,/g, "");
  if (!t) return null;
  return /^\d+(\.\d{0,6})?$/.test(t) ? Math.round(Number(t) * 1_000_000) : NaN;
}
/** Micro-dollars as a value for a dollars field ("12.50", "0.0335"; "" for null). */
export const toDollars = (micros: number | null) => (micros == null ? "" : dollars(micros).slice(1).replace(/,/g, ""));
/** "January 1", from an ISO day such as 2027-01-01 (no shift through the browser's timezone). */
export const dayName = (iso: string) =>
  new Date(`${iso}T00:00:00Z`).toLocaleDateString("en-US", { month: "long", day: "numeric", timeZone: "UTC" });
/** URL of a workspace file: opened in the browser, or downloaded. */
export const rawUrl = (path: string, download = false) => `/api/files/raw?path=${encodeURIComponent(path)}${download ? "&download=true" : ""}`;

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(`/api${path}`, {
    method,
    credentials: "same-origin",
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const data = await res.json();
      detail = typeof data.detail === "string" ? data.detail : (data.detail?.[0]?.msg ?? detail);
    } catch {
      /* not json */
    }
    throw new ApiError(res.status, detail);
  }
  return res.json() as Promise<T>;
}

export const api = {
  get: <T>(p: string) => request<T>("GET", p),
  post: <T>(p: string, b: unknown = {}) => request<T>("POST", p, b),
  put: <T>(p: string, b: unknown) => request<T>("PUT", p, b),
  patch: <T>(p: string, b: unknown) => request<T>("PATCH", p, b),
  del: <T>(p: string, b?: unknown) => request<T>("DELETE", p, b),
};

export type HomeApp = {
  server: string;
  name: string;
  kinds: ("messages" | "calendar")[];
  state: "connected" | "needs_auth" | "error" | "disabled" | "unknown";
  error: string | null;
};
export type HomeState = {
  status: "idle" | "running" | "ok" | "error" | "blocked";
  checked_at: string | null;
  stale: boolean;
  error: string;
  apps: HomeApp[];
};
export type HomeMessage = {
  id: number;
  kind: "message";
  key: string;
  thread: string;
  server: string;
  status: "open" | "sending" | "sent" | "failed";
  chat_id: number | null;
  sort_at: string | null;
  app: string;
  sender: string;
  reply_to: string;
  subject: string;
  text: string;
  received_at: string;
  draft: string;
  basis: string;
  gaps: string[];
};
export type HomeEvent = {
  id: number;
  kind: "event";
  key: string;
  server: string;
  status: string;
  chat_id: number | null;
  sort_at: string | null;
  app: string;
  title: string;
  starts_at: string;
  ends_at: string;
  location: string;
  attendees: string[];
  description: string;
  link: string;
  tomorrow: boolean;
};
export type HomeAgentItem = {
  key: string;
  kind: "task" | "auth" | "learned" | "budget" | "idea";
  title: string;
  meta: string;
  at: string | null;
  action_label: string;
  link: string;
  status: string;
  dismissible: boolean;
  item_id: number | null;
  chat_id: number | null;
  message_id: number | null;
  server: string | null;
};
export type Home = {
  state: HomeState;
  messages: HomeMessage[];
  events: HomeEvent[];
  agent: HomeAgentItem[];
  connected: { messages: boolean; calendar: boolean } | null;
};

export const homeApi = {
  get: (tz: string) => api.get<Home>(`/home?${new URLSearchParams({ tz })}`),
  refresh: (timezone: string) => api.post<{ state: HomeState }>("/home/refresh", { timezone }),
  send: (id: number, text: string) => api.post<{ chat_id: number; status: string }>(`/home/items/${id}/send`, { text }),
  skip: (id: number) => api.patch<{ ok: boolean }>(`/home/items/${id}`, { status: "skipped" }),
  prepare: (id: number) => api.post<{ chat_id: number }>(`/home/items/${id}/prepare`),
  setup: (id: number) => api.post<{ chat_id: number }>(`/home/items/${id}/setup`),
  dismiss: (key: string) => api.post<{ ok: boolean }>("/home/dismiss", { key }),
};

export async function uploadFile(path: string, file: File, field: Record<string, string> = {}) {
  const body = new FormData();
  body.append("file", file);
  for (const [k, v] of Object.entries(field)) body.append(k, v);
  const res = await fetch(`/api${path}`, { method: "POST", body, credentials: "same-origin" });
  if (!res.ok) throw new ApiError(res.status, (await res.json().catch(() => ({}))).detail ?? "Upload failed");
  return res.json();
}
