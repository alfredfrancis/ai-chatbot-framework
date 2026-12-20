import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, Navigate, NavLink, Outlet, useLocation, useOutletContext } from "react-router-dom";
import { api, atLeast, dayName, dollars, effortName, type ModelEntry, type MyUsage, type ProviderEntry, type Settings } from "../api";
import { Toggle } from "../components/Toggle";
import { IconBack } from "../components/icons";
import { PageHeader, Topbar, useApp } from "../App";
import { AskBudgetDialog } from "../components/BudgetNote";

type SandboxStatus = { kind: string; isolated: boolean; state: string; name?: string; image?: string };
type AcpToken = { hint: string; created_at: string; last_used_at: string | null };
type AcpTokenState = { token: AcpToken | null; endpoint: string; value?: string };

const when = (iso: string) => new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

/** The optional access token that lets other apps use this agent over the Agent Client Protocol. */
function ExternalApps() {
  const [state, setState] = useState<AcpTokenState | null>(null);
  const [value, setValue] = useState("");
  const [copied, setCopied] = useState(false);
  useEffect(() => { api.get<AcpTokenState>("/acp/token").then(setState).catch(() => {}); }, []);
  if (!state) return null;
  const url = `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}${state.endpoint}`;
  const create = async () => {
    if (state.token && !confirm("Replace the access token? Apps using the current one are disconnected.")) return;
    const r = await api.post<AcpTokenState>("/acp/token");
    setState(r);
    setValue(r.value ?? "");
    setCopied(false);
  };
  const revoke = async () => {
    if (!confirm("Turn off access for other apps? Apps using the token are disconnected.")) return;
    setState(await api.del<AcpTokenState>("/acp/token"));
    setValue("");
  };
  const copy = async () => { await navigator.clipboard?.writeText(value).catch(() => {}); setCopied(true); };
  return (
    <section className="stack" aria-label="Access token">
      <div className="card">
        <div className="field">
          <label htmlFor="acp-url">ACP address</label>
          <input id="acp-url" className="input mono" readOnly value={url} onFocus={(e) => e.target.select()} />
          <span className="hint">Apps send the token as <code>Authorization: Bearer …</code>. Apps that start an agent as a program can run <code>python -m acf.acp_bridge --url {url}</code> with the token in <code>ACF_ACP_TOKEN</code>.</span>
        </div>
        {value && (
          <div className="field">
            <label htmlFor="acp-token">New access token</label>
            <div className="row-flex">
              <input id="acp-token" className="input mono" readOnly value={value} onFocus={(e) => e.target.select()} />
              <button type="button" className="btn" onClick={copy}>{copied ? "Copied" : "Copy"}</button>
            </div>
            <span className="hint" role="status">Copy it now. It won't be shown again.</span>
          </div>
        )}
        <div className="row-flex between wrap">
          <span className="hint" data-testid="acp-token-status">
            {state.token
              ? `Token ending in ${state.token.hint} · created ${when(state.token.created_at)} · ${state.token.last_used_at ? `last used ${when(state.token.last_used_at)}` : "not used yet"}`
              : "No token. Other apps can't connect."}
          </span>
          <span className="row-flex">
            {state.token && <button type="button" className="btn danger sm" onClick={revoke}>Revoke token</button>}
            <button type="button" className={`btn${state.token ? " sm" : ""}`} onClick={create}>{state.token ? "Replace token" : "Create access token"}</button>
          </span>
        </div>
      </div>
    </section>
  );
}

/** Change the account's password. The server signs out every other browser and device. */
function Password() {
  const [open, setOpen] = useState(false);
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [repeat, setRepeat] = useState("");
  const [error, setError] = useState("");
  const [done, setDone] = useState(false);
  const [saving, setSaving] = useState(false);
  const toggle = () => {
    setOpen(!open);
    setCurrent(""); setNext(""); setRepeat(""); setError(""); setDone(false);
  };
  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (next !== repeat) return setError("The new passwords don't match");
    setError("");
    setSaving(true);
    try {
      await api.post("/auth/password", { current_password: current, new_password: next });
      toggle();
      setDone(true);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  };
  return (
    <div className="lrow">
      <div className="grow">
        <div className="title">Password</div>
        <div className="meta" role="status">{done ? "Password changed. Other devices are signed out." : "Changing it signs you out everywhere else."}</div>
      </div>
      <div className="side">
        <button type="button" className={`btn sm${open ? " on" : ""}`} aria-expanded={open} onClick={toggle}>Change password</button>
      </div>
      {open && (
        <form className="row-panel" onSubmit={save} aria-label="Change password">
          <div className="field">
            <label htmlFor="password-current">Current password</label>
            <input id="password-current" className="input" type="password" required autoComplete="current-password"
              value={current} onChange={(e) => setCurrent(e.target.value)} />
          </div>
          <div className="field">
            <label htmlFor="password-new">New password</label>
            <input id="password-new" className="input" type="password" required minLength={8} maxLength={200} autoComplete="new-password"
              aria-describedby="password-new-hint" value={next} onChange={(e) => setNext(e.target.value)} />
            <span className="hint" id="password-new-hint">At least 8 characters.</span>
          </div>
          <div className="field">
            <label htmlFor="password-repeat">Repeat new password</label>
            <input id="password-repeat" className="input" type="password" required minLength={8} maxLength={200} autoComplete="new-password"
              value={repeat} onChange={(e) => setRepeat(e.target.value)} />
          </div>
          {error && <div className="banner" role="alert">{error}</div>}
          <div className="row-flex wrap">
            <button className="btn sm" type="submit" disabled={saving}>Save new password</button>
            <button type="button" className="btn ghost sm" onClick={toggle}>Cancel</button>
          </div>
        </form>
      )}
    </div>
  );
}

const tokens = (n: number) => (n >= 1_000_000 ? `${+(n / 1_000_000).toFixed(2)}M` : `${Math.round(n / 1000)}K`);
const trim = (u: string) => u.trim().replace(/\/+$/, "");
type Update = (r: Settings) => void;

/** Saved feedback that fades, and errors that stay. */
function useStatus() {
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");
  const run = async (fn: () => Promise<void>, done = "Saved") => {
    setError("");
    try {
      await fn();
      setMsg(done);
      setTimeout(() => setMsg(""), 2000);
    } catch (err) {
      setError((err as Error).message);
    }
  };
  return { msg, error, run };
}

/** The model and effort new chats start on. Saved as soon as they change, like the switches below. */
function Defaults({ s, onSaved }: { s: Settings; onSaved: Update }) {
  const { msg, error, run } = useStatus();
  // What the selects show: the latest choice, so a second change before the first is saved builds on it.
  const [choice, setChoice] = useState({ model: s.model, effort: s.effort });
  const queue = useRef(Promise.resolve());
  const current = s.models.find((m) => m.key === (choice.model || s.defaults.model));
  const efforts = current?.efforts ?? [];
  const save = (model: string, effort: string) => {
    const next = s.models.find((m) => m.key === (model || s.defaults.model));
    const sent = { model, effort: next?.efforts.includes(effort) ? effort : "" };
    setChoice(sent);
    // One save at a time, in order, so an earlier one can't land last and undo a later one.
    queue.current = queue.current.then(() => run(async () => onSaved(await api.put<Settings>("/settings", sent))));
  };
  const serverDefault = s.models.find((m) => m.key === s.defaults.model)?.name ?? s.defaults.model;
  return (
    <section className="stack" aria-labelledby="models-title">
      <div>
        <div className="row-flex between">
          <h2 id="models-title">New chats</h2>
          <span className="hint status-ok" role="status">{msg}</span>
        </div>
        <p className="lead">New chats start on these. You can switch model and effort in any chat, next to the message box.</p>
      </div>
      <div className="card">
        <div className="grid-2">
          <div className="field">
            <label htmlFor="default-model">Default model</label>
            <select id="default-model" className="input" value={choice.model} onChange={(e) => save(e.target.value, choice.effort)}>
              <option value="">{serverDefault} (server default)</option>
              {s.models.filter((m) => m.enabled && m.kind === "chat" && m.key !== s.defaults.model).map((m) => <option key={m.key} value={m.key}>{m.name}</option>)}
            </select>
          </div>
          <div className="field">
            <label htmlFor="default-effort">Default effort</label>
            <select id="default-effort" className="input" value={efforts.includes(choice.effort) ? choice.effort : ""} disabled={!efforts.length}
              onChange={(e) => save(choice.model, e.target.value)}>
              <option value="">{efforts.length ? `${effortName(current?.effort || "medium")} (model's default)` : "Not available for this model"}</option>
              {efforts.map((x) => <option key={x} value={x}>{effortName(x)}</option>)}
            </select>
            <span className="hint">More effort thinks longer: better answers to hard questions, but slower and costlier.</span>
          </div>
        </div>
        {error && <div className="banner" role="alert">{error}</div>}
      </div>
    </section>
  );
}

/** One model: on or off in the chat's model picker; its options hold the token window. */
function ModelRow({ m, s, onSaved }: { m: ModelEntry; s: Settings; onSaved: Update }) {
  const [open, setOpen] = useState(false);
  const [window, setWindow] = useState(m.window && m.window !== m.context_window ? String(m.window) : "");
  const { error, run } = useStatus();
  const isDefault = m.key === (s.model || s.defaults.model);
  const decision = m.kind === "decision";
  const toggle = (enabled: boolean) => run(async () => onSaved(await api.patch<Settings>("/settings/models", { key: m.key, enabled })));
  const saveWindow = (e: FormEvent) => {
    e.preventDefault();
    run(async () => {
      onSaved(await api.patch<Settings>("/settings/models", { key: m.key, context_window: Number(window) || 0 }));
      setOpen(false);
    });
  };
  const remove = () => run(async () => onSaved(await api.del<Settings>(`/settings/models?key=${encodeURIComponent(m.key)}`)));
  return (
    <div className="lrow model-row" data-testid="model-row">
      <div className="grow">
        <div className="title row-flex wrap">
          {m.name}
          {isDefault && <span className="badge plain">Default</span>}
          {decision && <span className="badge plain">Decision model</span>}
          {m.custom && <span className="badge plain">Added by you</span>}
        </div>
        {decision ? (
          <div className="meta">
            {m.name !== m.id && <><span className="mono">{m.id}</span> · </>}
            Answers your agent's yes-or-no, pick-one and rating questions with probabilities
          </div>
        ) : (m.name !== m.id || m.window > 0) && (
          <div className="meta">
            {m.name !== m.id && <span className="mono">{m.id}</span>}
            {m.name !== m.id && m.window > 0 && " · "}
            {m.window > 0 && `${tokens(m.window)} token window`}
          </div>
        )}
      </div>
      <div className="side">
        {decision ? (
          m.custom && <button type="button" className="btn ghost sm" aria-label={`Remove ${m.name}`} onClick={remove}>Remove</button>
        ) : (
          <button type="button" className={`btn ghost sm${open ? " on" : ""}`} aria-expanded={open} aria-label={`Options for ${m.name}`} onClick={() => setOpen(!open)}>Options</button>
        )}
        <Toggle label={`Use ${m.name}`} checked={m.enabled} onChange={toggle} />
      </div>
      {open && !decision && (
        <form className="row-panel" onSubmit={saveWindow} aria-label={`${m.name} options`}>
          <div className="field">
            <label htmlFor={`window-${m.key}`}>Token window</label>
            <input id={`window-${m.key}`} className="input mono" inputMode="numeric" value={window}
              onChange={(e) => setWindow(e.target.value.replace(/[^0-9]/g, ""))}
              placeholder={m.context_window ? String(m.context_window) : "The model's own"} />
            <span className="hint">
              How much of the conversation the model keeps in view. Older messages are summarised when a chat fills 80% of it.
              {m.max_context_window ? ` At most ${m.max_context_window.toLocaleString("en-US")} tokens.` : ""}
            </span>
          </div>
          <div className="row-flex wrap">
            <button className="btn sm" type="submit">Save token window</button>
            {m.custom && <button type="button" className="btn danger sm" disabled={isDefault} onClick={remove}>Remove model</button>}
          </div>
        </form>
      )}
      {error && <div className="banner full-basis" role="alert">{error}</div>}
    </div>
  );
}

/** Per provider: where to get a key, the address placeholder, and an example model id. */
const PROVIDER_HELP: Record<string, { key: string; url: string; model: string }> = {
  openai: { key: "", url: "http://localhost:11434/v1", model: "Another model id, e.g. llama3.1:8b" },
  kado: { key: "Get a Managed Free key at kado.so.", url: "https://api.kado.so/v1", model: "Another model id, e.g. kado-overflow" },
  xai: { key: "Get a Grok API key at console.x.ai.", url: "https://api.x.ai/v1", model: "Another model id, e.g. grok-4.6" },
  openrouter: { key: "For OpenRouter's decision models. Get a key at openrouter.ai.", url: "https://openrouter.ai/api/v1", model: "A decision model id, e.g. typesafe/jev-latest" },
  typesafe: { key: "For Jev, TypeSafe's decision model. Get a key at typesafe.ai.", url: "https://api.typesafe.ai", model: "A decision model id, e.g. jev-latest" },
  azure: { key: "For Microsoft-Decision on Azure AI Foundry: the key of your Foundry resource.", url: "https://<resource>.services.ai.azure.com", model: "Your decision model's deployment name" },
};

/** A provider: its key (the user's, or the server's), and its models. */
function Provider({ p, s, onSaved, startOpen = false }: { p: ProviderEntry; s: Settings; onSaved: Update; startOpen?: boolean }) {
  const [editing, setEditing] = useState(startOpen);
  const [apiKey, setApiKey] = useState("");
  const [baseUrl, setBaseUrl] = useState(p.base_url);
  const [advanced, setAdvanced] = useState(!!p.base_url);
  const [modelId, setModelId] = useState("");
  const key = useStatus();
  const add = useStatus();
  useEffect(() => setBaseUrl(p.base_url), [p.base_url]);
  const models = s.models.filter((m) => m.provider === p.id);
  const help = PROVIDER_HELP[p.id] ?? { key: "", url: "", model: "" };
  // The server's key only goes to the server's own provider and address.
  const serverKey = s.defaults.has_api_key && p.id === s.defaults.provider && ["", trim(s.defaults.base_url)].includes(trim(baseUrl));
  const ready = p.has_api_key || serverKey;
  const put = (k: string | null) => api.put<Settings>(`/settings/providers/${p.id}`, { base_url: baseUrl, api_key: k });
  const saveKey = (e: FormEvent) => {
    e.preventDefault();
    key.run(async () => { onSaved(await put(apiKey || null)); setApiKey(""); setEditing(false); });
  };
  const addModel = (e: FormEvent) => {
    e.preventDefault();
    add.run(async () => { onSaved(await api.post<Settings>("/settings/models", { provider: p.id, id: modelId.trim() })); setModelId(""); });
  };
  const own = s.user_keys; // false: the company pays, and people's own keys are off (a saved one stays saved, unused)
  const status = !own ? (serverKey ? "Uses your company's key" : p.has_api_key ? "Your saved key is turned off" : "Not available here")
    : p.has_api_key ? "Your key is saved" : serverKey ? "Uses the server's key" : "Needs an API key before its models can answer";
  return (
    <section className="list provider" aria-label={p.name}>
      <div className="lrow provider-head">
        <div className="grow">
          <h3 className="title">{p.name}</h3>
          <div className="meta row-flex wrap">
            {!ready && own && <span className="badge warning">No API key</span>}
            <span>{status}{p.base_url ? ` · ${p.base_url}` : ""}</span>
          </div>
        </div>
        <div className="side">
          {key.msg && <span className="hint status-ok" role="status">{key.msg}</span>}
          {own && <button type="button" className={`btn sm${editing ? " on" : ""}`} aria-expanded={editing} onClick={() => setEditing(!editing)}>
            {p.has_api_key ? "Change key" : serverKey ? "Use my own key" : "Add key"}
          </button>}
        </div>
        {editing && own && (
          <form className="row-panel" onSubmit={saveKey} aria-label={`${p.name} key`}>
            <div className="field">
              <label htmlFor={`key-${p.id}`}>{p.name} API key</label>
              <input id={`key-${p.id}`} className="input" type="password" autoComplete="off" value={apiKey} onChange={(e) => setApiKey(e.target.value)}
                placeholder={p.has_api_key ? "•••••••• (saved)" : serverKey ? "Using the server's key" : "Paste your API key"} />
              <span className="hint">
                {!p.has_api_key && !serverKey && s.defaults.has_api_key && p.id === s.defaults.provider
                  ? "The server's key only works with its own model provider and address. Add your own key for this one."
                  : `${help.key ? `${help.key} ` : ""}Stored encrypted, and only ever sent to this provider.`}
              </span>
            </div>
            {advanced || p.id === "openai" || p.id === "azure" ? (
              <div className="field">
                <label htmlFor={`url-${p.id}`}>{p.name} server address {p.id !== "azure" && <span className="hint">(optional)</span>}</label>
                <input id={`url-${p.id}`} className="input mono" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)}
                  placeholder={help.url || "https://…"} />
                <span className="hint">
                  {p.id === "openai" ? "For any OpenAI-compatible server: Ollama, OpenRouter, vLLM, LiteLLM. " : ""}
                  {p.id === "azure" ? "Your Foundry resource's endpoint." : "Leave empty for the provider's own."}
                </span>
              </div>
            ) : (
              <button type="button" className="btn ghost sm self-start" onClick={() => setAdvanced(true)}>Use a custom server address</button>
            )}
            {key.error && <div className="banner" role="alert">{key.error}</div>}
            <div className="row-flex wrap">
              <button className="btn sm" type="submit" disabled={!apiKey && baseUrl === p.base_url}>Save {p.name} key</button>
              <button type="button" className="btn ghost sm" onClick={() => { setEditing(false); setApiKey(""); setBaseUrl(p.base_url); }}>Cancel</button>
              {p.has_api_key && <button type="button" className="btn danger sm" onClick={() => key.run(async () => onSaved(await put("")), "Key removed")}>Remove saved key</button>}
            </div>
          </form>
        )}
      </div>
      {models.map((m) => <ModelRow key={m.key} m={m} s={s} onSaved={onSaved} />)}
      {s.custom_models && (
        <form className="lrow add-model" onSubmit={addModel} aria-label={`Add a model to ${p.name}`}>
          <label className="sr-only" htmlFor={`new-${p.id}`}>New {p.name} model id</label>
          <input id={`new-${p.id}`} className="input mono" placeholder={help.model || "Another model id"}
            value={modelId} onChange={(e) => setModelId(e.target.value)} />
          <button className="btn sm" type="submit" disabled={!modelId.trim()}>Add model</button>
          {add.error && <div className="banner full-basis" role="alert">{add.error}</div>}
        </form>
      )}
    </section>
  );
}

function Providers({ s, onSaved }: { s: Settings; onSaved: Update }) {
  const [extra, setExtra] = useState<string[]>([]);
  const listed = [...s.providers, ...extra.filter((x) => !s.providers.some((p) => p.id === x))
    .map((x) => ({ id: x, name: x, base_url: "", has_api_key: false, server: false }))];
  const more = s.allowed_providers.filter((x) => x !== "*" && !listed.some((p) => p.id === x));
  return (
    <section className="stack" aria-labelledby="providers-title">
      <div>
        <h2 id="providers-title">Providers</h2>
        <p className="lead">Switch on the models you want to pick from in chats. A provider's models answer once it has an API key.</p>
        {!s.user_keys && <p className="hint" data-testid="own-keys-off">Your company pays for AI here, so your own API keys are turned off.</p>}
      </div>
      {listed.map((p) => <Provider key={p.id} p={p} s={s} onSaved={onSaved} startOpen={extra.includes(p.id)} />)}
      {more.length > 0 && (
        <select className="input self-start auto-w" aria-label="Add a provider" value=""
          onChange={(e) => { if (e.target.value) setExtra((x) => [...x, e.target.value]); }}>
          <option value="">Add a provider…</option>
          {more.map((x) => <option key={x} value={x}>{x}</option>)}
        </select>
      )}
    </section>
  );
}

/** Settings' pages, grouped by who they are for. The Workspace group is for admins and owners. */
type SettingsItem = { to: string; label: string };
const GROUPS: { id: string; label: string; admin?: boolean; items: SettingsItem[] }[] = [
  { id: "you", label: "You", items: [{ to: "account", label: "Account" }, { to: "usage", label: "Usage and budget" }] },
  { id: "agent", label: "Your agent", items: [{ to: "models", label: "Models" }, { to: "computer", label: "Computer" }, { to: "external-apps", label: "External apps" }] },
  {
    id: "workspace", label: "Workspace", admin: true, items: [
      { to: "workspace/people", label: "People" }, { to: "workspace/budgets", label: "Budgets" }, { to: "workspace/usage", label: "Company usage" },
      { to: "workspace/sign-in", label: "Sign-in" }, { to: "workspace/log", label: "Admin log" },
    ],
  },
];
/** Wide enough for the settings menu beside the page; narrower screens get the menu as a page of its own. */
const WIDE = "(min-width: 1101px)";

function useGroups() {
  const { user } = useApp();
  const admin = atLeast(user.role, "admin");
  return GROUPS.filter((g) => !g.admin || admin);
}

/** Every Settings page: the grouped menu on the left, the page on the right. */
export function SettingsLayout() {
  const groups = useGroups();
  const { pathname } = useLocation();
  const [version, setVersion] = useState("");
  useEffect(() => { api.get<{ version: string }>("/health").then((h) => setVersion(h.version)).catch(() => {}); }, []);
  const here = GROUPS.flatMap((g) => g.items).find((i) => pathname === `/settings/${i.to}`);
  return (
    <>
      <Topbar crumb="Settings" crumbTo="/settings" title={here?.label ?? "Settings"} phoneOnly />
      <div className="page" key={pathname}>
        <div className="settings-layout">
          <nav className="settings-nav" aria-label="Settings">
            <div className="settings-nav-title">Settings</div>
            {groups.map((g) => (
              <div key={g.id} role="group" aria-labelledby={`settings-${g.id}`}>
                <div className="section-label" id={`settings-${g.id}`}>{g.label}</div>
                {g.items.map((i) => (
                  <NavLink key={i.to} to={`/settings/${i.to}`} className={({ isActive }) => `nav${isActive ? " active" : ""}`}>{i.label}</NavLink>
                ))}
              </div>
            ))}
            {version && <p className="hint version" data-testid="app-version">AI Chatbot Framework <span className="ver">{version}</span></p>}
          </nav>
          <div className="settings-main">
            {here && <Link className="settings-back" to="/settings"><IconBack />All settings</Link>}
            <Outlet context={version} />
          </div>
        </div>
      </div>
    </>
  );
}

/** /settings: on wide screens, Account; on phones and tablets, the menu as a list. */
export function SettingsHome() {
  const { user } = useApp();
  const groups = useGroups();
  const version = useOutletContext<string>();
  const [wide] = useState(() => window.matchMedia(WIDE).matches);
  if (wide) return <Navigate to="/settings/account" replace />;
  return (
    <div className="page-inner settings-home">
      <div className="profile">
        <span className="avatar" aria-hidden="true">{(user.name || user.email)[0]}</span>
        <div>
          <h1>Settings</h1>
          <div className="meta">{user.name ? `${user.name} · ${user.email}` : user.email}</div>
        </div>
      </div>
      {groups.map((g) => (
        <section key={g.id} className="stack" aria-labelledby={`home-${g.id}`}>
          <h2 className="subhead" id={`home-${g.id}`}>{g.label}</h2>
          <div className="list">
            {g.items.map((i) => (
              <Link key={i.to} className="lrow" to={`/settings/${i.to}`}>
                <div className="grow"><div className="title">{i.label}</div></div>
                <span className="chevron" aria-hidden="true"><IconBack /></span>
              </Link>
            ))}
          </div>
        </section>
      ))}
      {version && <p className="hint">AI Chatbot Framework {version}</p>}
    </div>
  );
}

/** Who you are here, and how you sign in and out. */
export function AccountPage() {
  const { user, signOut } = useApp();
  return (
    <section className="page-inner" aria-labelledby="account-title">
      <PageHeader id="account-title" title="Account" lead="Who you are here, and how you sign in." />
      <div className="list">
        <div className="lrow">
          <span className="avatar" aria-hidden="true">{(user.name || user.email)[0]}</span>
          <div className="grow">
            <div className="title">{user.name || user.email}</div>
            <div className="meta">{user.email}</div>
          </div>
          <span className="badge plain">{user.role[0].toUpperCase() + user.role.slice(1)}</span>
        </div>
      </div>
      <h2 className="subhead">Signing in</h2>
      <div className="list">
        <Password />
        <div className="lrow">
          <div className="grow">
            <div className="title">Sign out</div>
            <div className="meta">Sign out on this device. Your chats and files stay.</div>
          </div>
          <div className="side"><button type="button" className="btn sm" onClick={signOut}>Sign out</button></div>
        </div>
      </div>
    </section>
  );
}

/** This month: the budget an admin set, and what each model cost. */
export function UsageBudgetPage() {
  const { budget } = useApp();
  const [mine, setMine] = useState<MyUsage | null>(null);
  const [asking, setAsking] = useState(false);
  const [notice, setNotice] = useState("");
  useEffect(() => { api.get<MyUsage>("/usage/me").then(setMine).catch(() => {}); }, []);
  const limited = budget && budget.state !== "off" && budget.allowance_micros != null && budget.resets_on;
  return (
    <div className="page-inner">
      <PageHeader title="Usage and budget" lead="What your agent has cost this month, and how much you can still spend." />
      {limited && (
        <section className="card budget-card" data-testid="your-budget" aria-labelledby="budget-title">
          <h2 id="budget-title" className="subhead">Your budget</h2>
          <div className="budget-figures">
            <strong>{dollars(budget.spent_micros)}</strong>{" "}
            <span>of {dollars(budget.allowance_micros!)} spent this month · Resets on {dayName(budget.resets_on!)}</span>
          </div>
          <div className={`meter${budget.state === "ok" ? "" : " high"}`} role="progressbar" aria-label="Budget used" aria-valuemin={0} aria-valuemax={100}
            aria-valuenow={Math.min(100, Math.round(budget.percent))}>
            <span style={{ width: `${Math.min(100, budget.percent)}%` }} />
          </div>
          <div className="row-flex between wrap">
            <span className="hint status-ok" role="status">{notice}</span>
            {!budget.company_capped && <button type="button" className="btn sm" onClick={() => setAsking(true)}>Ask for more</button>}
          </div>
        </section>
      )}
      {asking && <AskBudgetDialog onClose={() => setAsking(false)} onDone={setNotice} />}
      {mine && (
        <section className="stack" data-testid="your-spend" aria-labelledby="spend-title">
          <div>
            <h2 id="spend-title">This month</h2>
            <p className="lead">{dollars(mine.total_micros)} across {mine.calls} {mine.calls === 1 ? "model call" : "model calls"}</p>
          </div>
          {mine.models.length > 0 && (
            <div className="list">
              {mine.models.map((m) => (
                <div className="lrow" key={m.model}>
                  <div className="grow"><div className="title mono">{m.model}</div><div className="meta">{m.calls} {m.calls === 1 ? "call" : "calls"}</div></div>
                  <span className="side num">{dollars(m.cost_micros)}</span>
                </div>
              ))}
            </div>
          )}
        </section>
      )}
    </div>
  );
}

/** The model and effort new chats start on, and the providers' keys and models. */
export function ModelsPage() {
  const [s, setS] = useState<Settings | null>(null);
  useEffect(() => { api.get<Settings>("/settings").then(setS).catch(() => {}); }, []);
  return (
    <div className="page-inner">
      <PageHeader title="Models" lead="Choose the models your agent thinks with." />
      {!s && <div className="page-skeleton" aria-hidden="true"><span /><span /><span /></div>}
      {s && <Defaults s={s} onSaved={setS} />}
      {s && <Providers s={s} onSaved={setS} />}
    </div>
  );
}

/** The private computer the agent runs commands on. */
export function ComputerPage() {
  const [sandbox, setSandbox] = useState<SandboxStatus | null>(null);
  useEffect(() => { api.get<SandboxStatus>("/sandbox").then(setSandbox).catch(() => {}); }, []);
  const reset = async () => {
    if (!confirm("Restart your agent's computer? Running programs stop. Your files are kept.")) return;
    await api.post("/sandbox/reset");
    setSandbox(await api.get<SandboxStatus>("/sandbox"));
  };
  const state = (x: string) => (x === "running" ? "Running" : x === "missing" ? "Starts on first use" : x === "exited" ? "Asleep while unused, wakes on the next command" : x);
  return (
    <div className="page-inner">
      <PageHeader title="Computer" lead="Your agent runs commands and keeps your files on its own private computer." />
      <div className="list">
        <div className="lrow">
          {(sandbox?.state === "running" || sandbox?.state === "ready") && <span className="live-dot" aria-hidden="true" />}
          <div className="grow">
            <div className="title">{sandbox?.isolated ? "Private container" : "Local folder (development mode)"}</div>
            <div className="meta">
              {sandbox ? (sandbox.isolated ? `${state(sandbox.state)} · ${sandbox.image}` : "Commands run directly on the server. Not isolated.") : "Checking…"}
            </div>
          </div>
          {sandbox?.isolated && <div className="side"><button type="button" className="btn sm" onClick={reset}>Restart</button></div>}
        </div>
      </div>
    </div>
  );
}

export function ExternalAppsPage() {
  return (
    <div className="page-inner">
      <PageHeader title="External apps"
        lead="Use your agent from other apps, such as code editors, that speak the Agent Client Protocol (ACP). Off until you create a token." />
      <ExternalApps />
    </div>
  );
}
