import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";
import { Link, NavLink } from "react-router-dom";
import { api, ApiError, dayName, dollars, ROLES, toDollars, toMicros, type AdminEvent, type AdminUsage, type BudgetRequest, type BudgetSettings, type Invite, type ModelPriceRow, type Page, type Person, type Role, type SigninSettings } from "../api";
import { Dialog } from "../components/Dialog";
import { IconDownload, IconPlus } from "../components/icons";
import { Toggle } from "../components/Toggle";
import { MoreMenu, type MenuItem } from "../components/Menu";
import { PageHeader, Topbar, useApp } from "../App";

const PAGE = 50;
const MAX_MICROS = 10 ** 13; // the server's limit for a budget or the company's cap ($10,000,000)
const ROLE_NAME: Record<Role, string> = { member: "Member", admin: "Admin", owner: "Owner" };
const article = (role: Role) => (role === "admin" || role === "owner" ? "an" : "a");

const fullDate = (iso: string) => new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
/** "5 minutes ago", "yesterday", "3 months ago". */
function ago(iso: string) {
  const s = (new Date(iso).getTime() - Date.now()) / 1000;
  const steps: [Intl.RelativeTimeFormatUnit, number][] = [["minute", 60], ["hour", 3600], ["day", 86400], ["month", 2592000], ["year", 31536000]];
  if (Math.abs(s) < 60) return "Just now";
  let [unit, size] = steps[0];
  for (const step of steps) if (Math.abs(s) >= step[1]) [unit, size] = step;
  const text = rtf.format(Math.round(s / size), unit);
  return text[0].toUpperCase() + text.slice(1);
}

function AdminTabs() {
  const tab = ({ isActive }: { isActive: boolean }) => `btn ghost${isActive ? " on" : ""}`;
  return (
    <nav className="seg admin-tabs" aria-label="Admin">
      <NavLink to="/admin/people" className={tab}>People</NavLink>
      <NavLink to="/admin/budgets" className={tab}>Budgets</NavLink>
      <NavLink to="/admin/usage" className={tab}>Usage</NavLink>
      <NavLink to="/admin/sign-in" className={tab}>Sign-in</NavLink>
      <NavLink to="/admin/log" className={tab}>Admin log</NavLink>
    </nav>
  );
}

/** Shown to someone who isn't an admin: the API answered 403. */
function NotAllowed() {
  return (
    <div className="empty-state" data-testid="admin-forbidden">
      <div>
        <h2>Only admins can open this page</h2>
        <p>Admins manage the people who use AI Chatbot Framework. Ask an admin or an owner if you need to.</p>
      </div>
      <Link className="btn" to="/">Back to chats</Link>
    </div>
  );
}

function Pager({ page, noun, onPage }: { page: { total: number; offset: number; limit: number }; noun: string; onPage: (offset: number) => void }) {
  if (page.total <= page.limit) return null;
  const last = Math.min(page.offset + page.limit, page.total);
  return (
    <nav className="pager" aria-label={`${noun} pages`}>
      <span className="hint">{page.offset + 1}–{last} of {page.total}</span>
      <span className="row-flex">
        <button type="button" className="btn" disabled={page.offset === 0} onClick={() => onPage(Math.max(0, page.offset - page.limit))}>Previous</button>
        <button type="button" className="btn" disabled={last >= page.total} onClick={() => onPage(page.offset + page.limit)}>Next</button>
      </span>
    </nav>
  );
}

function AdminFrame({ title, lead, actions, children }: { title: string; lead: string; actions?: ReactNode; children: ReactNode }) {
  return (
    <>
      <Topbar crumb="Admin" title={title} phoneOnly />
      <div className="page">
        <div className="page-inner wide">
          <PageHeader title={title} lead={lead}>{actions}</PageHeader>
          <AdminTabs />
          {children}
        </div>
      </div>
    </>
  );
}

/** Dollars typed into a budget field: micro-dollars, null for empty, or why it can't be used. */
function amount(text: string, max: number): number | null | string {
  const micros = toMicros(text);
  if (micros !== null && Number.isNaN(micros)) return "Enter an amount in dollars, like 25 or 12.50.";
  if (micros !== null && micros > max) return `Enter at most ${dollars(max)}.`;
  return micros;
}

/** A dollars field: "$" before the number, typed as text so "12.50" stays as written. */
function MoneyInput({ id, value, onChange, placeholder, disabled }: { id: string; value: string; onChange: (v: string) => void; placeholder: string; disabled?: boolean }) {
  return (
    <span className="money">
      <span className="unit" aria-hidden="true">$</span>
      <input id={id} className="input" inputMode="decimal" autoComplete="off" maxLength={20} value={value} placeholder={placeholder}
        disabled={disabled} onChange={(e) => onChange(e.target.value)} />
    </span>
  );
}

type Ask =
  | { kind: "deactivate" | "reset" | "sign-out" | "delete" | "owner" | "budget"; person: Person }
  | { kind: "password"; person: Person; password: string };

export function PeoplePage() {
  const { user: me } = useApp();
  const [q, setQ] = useState("");
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<Page<"users", Person> | null>(null);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState("");
  const [msg, setMsg] = useState("");
  const [ask, setAsk] = useState<Ask | null>(null);
  const [typed, setTyped] = useState("");
  const [copied, setCopied] = useState(false);
  const [inviting, setInviting] = useState(false);
  const [invites, setInvites] = useState<{ invites: Invite[]; email: boolean } | null>(null);

  const load = useCallback(() => {
    const params = new URLSearchParams({ q, offset: String(offset), limit: String(PAGE) });
    api.get<Page<"users", Person>>(`/admin/users?${params}`)
      .then((p) => { setPage(p); setForbidden(false); })
      .catch((e) => { if (e instanceof ApiError && e.status === 403) setForbidden(true); else setError(e.message); });
  }, [q, offset]);
  useEffect(() => { const t = setTimeout(load, q ? 200 : 0); return () => clearTimeout(t); }, [load, q]);
  const loadInvites = useCallback(() => {
    api.get<{ invites: Invite[]; email: boolean }>("/admin/invites").then(setInvites).catch(() => {});
  }, []);
  useEffect(loadInvites, [loadInvites]);

  const act = async (fn: () => Promise<unknown>, done: string) => {
    setError(""); setMsg("");
    try {
      await fn();
      setMsg(done);
      load();
    } catch (e) {
      setError((e as Error).message);
    }
  };
  const close = () => { setAsk(null); setTyped(""); setCopied(false); };
  const name = (p: Person) => p.name || p.email;
  const setRole = (p: Person, role: Role) =>
    act(() => api.put(`/admin/users/${p.id}/role`, { role }), `${name(p)} is now ${article(role)} ${ROLE_NAME[role].toLowerCase()}.`);

  const items = (p: Person): MenuItem[] => {
    const out: MenuItem[] = [];
    if (me.role === "owner") {
      for (const role of [...ROLES].reverse()) {
        if (role === p.role) continue;
        out.push({ label: `Make ${ROLE_NAME[role].toLowerCase()}`, onSelect: () => (role === "owner" ? setAsk({ kind: "owner", person: p }) : setRole(p, role)) });
      }
    }
    const manages = me.role === "owner" || ROLES.indexOf(p.role) < ROLES.indexOf(me.role);
    if (manages) out.push({ label: "Set budget", onSelect: () => { setTyped(toDollars(p.budget_micros)); setAsk({ kind: "budget", person: p }); } });
    if (manages && p.id !== me.id) {
      out.push({ label: "Reset password", onSelect: () => setAsk({ kind: "reset", person: p }) });
      out.push({ label: "Sign out everywhere", onSelect: () => setAsk({ kind: "sign-out", person: p }) });
      out.push(p.status === "active"
        ? { label: "Deactivate", onSelect: () => setAsk({ kind: "deactivate", person: p }) }
        : { label: "Reactivate", onSelect: () => act(() => api.post(`/admin/users/${p.id}/reactivate`), `${name(p)} can sign in again.`) });
      out.push({ label: "Delete", onSelect: () => setAsk({ kind: "delete", person: p }) });
    }
    return out;
  };

  const budgetValue = ask?.kind === "budget" ? amount(typed, MAX_MICROS) : null;
  const confirm = async () => {
    if (!ask) return;
    const p = ask.person;
    if (ask.kind === "owner") { close(); await setRole(p, "owner"); }
    else if (ask.kind === "deactivate") { close(); await act(() => api.post(`/admin/users/${p.id}/deactivate`), `${name(p)} is deactivated and signed out.`); }
    else if (ask.kind === "sign-out") { close(); await act(() => api.post(`/admin/users/${p.id}/sign-out`), `${name(p)} is signed out everywhere.`); }
    else if (ask.kind === "delete") { close(); await act(() => api.del(`/admin/users/${p.id}`, { confirm: typed }), `${name(p)}'s account is deleted.`); }
    else if (ask.kind === "budget") {
      const micros = budgetValue;
      if (typeof micros === "string") return;
      close();
      await act(() => api.put(`/admin/users/${p.id}/budget`, { budget_micros: micros }),
        micros === null ? `${name(p)} has the company's default budget.` : `${name(p)}'s budget is ${dollars(micros)} a month.`);
    }
    else if (ask.kind === "reset") {
      setError(""); setMsg("");
      try {
        const r = await api.post<{ password: string }>(`/admin/users/${p.id}/reset-password`);
        setAsk({ kind: "password", person: p, password: r.password });
        load();
      } catch (e) {
        close();
        setError((e as Error).message);
      }
    }
  };

  if (forbidden) return <AdminFrame title="People" lead="Everyone who can sign in."><NotAllowed /></AdminFrame>;
  const cancel = <button type="button" className="btn" onClick={close} data-autofocus>Cancel</button>;

  const revoke = (i: Invite) =>
    act(async () => { await api.del(`/admin/invites/${i.id}`); loadInvites(); }, `The invite for ${i.email} is revoked.`);
  const inviteButton = <button type="button" className="btn primary" onClick={() => setInviting(true)}><IconPlus />Invite people</button>;

  return (
    <AdminFrame title="People" lead="Everyone who can sign in. Invite people, change what they can do, reset a password, or turn an account off."
      actions={inviteButton}>
      <div className="row-flex between wrap">
        <input className="input search" type="search" aria-label="Search people" placeholder="Search by name or email"
          value={q} maxLength={200} onChange={(e) => { setQ(e.target.value); setOffset(0); }} />
        <span className="row-flex wrap">
          <span className="hint" role="status">{msg}</span>
          {page && <span className="hint" data-testid="people-count">{page.total === 1 ? "1 person" : `${page.total} people`}</span>}
        </span>
      </div>
      {error && <div className="banner" role="alert">{error}</div>}
      {page && (
        <div className="table-wrap">
          <table className="table people">
            <thead>
              <tr><th scope="col">Name</th><th scope="col">Role</th><th scope="col">Status</th><th scope="col">This month</th><th scope="col">Last active</th><th scope="col"><span className="sr-only">Actions</span></th></tr>
            </thead>
            <tbody>
              {page.users.length === 0 && <tr><td colSpan={6} className="empty">{q ? `No one matches “${q}”.` : "No one has an account yet."}</td></tr>}
              {page.users.map((p) => {
                const menu = items(p);
                return (
                  <tr key={p.id} aria-label={name(p)}>
                    <td className="person"><span className="title">{p.name || p.email}{p.id === me.id && <span className="you"> (you)</span>}</span><span className="meta">{p.email}</span></td>
                    <td className="role"><span className={`badge plain${p.role !== "member" ? " strong" : ""}`}>{ROLE_NAME[p.role]}</span></td>
                    <td className="status">
                      {p.status === "active" ? <span className="badge success">Active</span> : <span className="badge warning">Deactivated</span>}
                      {p.must_change_password && p.status === "active" && <span className="badge plain">New password due</span>}
                    </td>
                    <td className="spend" data-testid="spend" title="Spent this month">
                      {dollars(p.spent_micros ?? 0)}{p.allowance_micros != null && <span className="of"> of {dollars(p.allowance_micros)}</span>}<span className="sr-only"> spent this month</span>
                      {p.budget_micros != null && p.allowance_micros != null && <span className="badge plain">Own budget</span>}
                    </td>
                    <td className="when">{p.last_active_at ? <time dateTime={p.last_active_at} title={fullDate(p.last_active_at)}>{ago(p.last_active_at)}</time> : "Never"}</td>
                    <td className="actions">{menu.length > 0 && <MoreMenu label={`Actions for ${name(p)}`} items={menu} />}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {page && <Pager page={page} noun="People" onPage={setOffset} />}
      {invites && invites.invites.length > 0 && <PendingInvites invites={invites.invites} onRevoke={revoke} />}
      {inviting && <InviteDialog canEmail={!!invites?.email} onClose={() => { setInviting(false); loadInvites(); }} />}

      {ask?.kind === "deactivate" && (
        <Dialog alert title={`Deactivate ${name(ask.person)}?`} onClose={close}
          actions={<>{cancel}<button type="button" className="btn danger" onClick={confirm}>Deactivate</button></>}>
          <p>They're signed out at once and can't sign in. What the agent is doing for them stops, and their tasks don't run. Their files are kept, and you can reactivate the account later.</p>
        </Dialog>
      )}
      {ask?.kind === "sign-out" && (
        <Dialog alert title={`Sign ${name(ask.person)} out everywhere?`} onClose={close}
          actions={<>{cancel}<button type="button" className="btn danger" onClick={confirm}>Sign out everywhere</button></>}>
          <p>Every browser they use is signed out, and the access token their other apps use stops working. They can sign in again with their password.</p>
        </Dialog>
      )}
      {ask?.kind === "owner" && (
        <Dialog title={`Make ${name(ask.person)} an owner?`} onClose={close}
          actions={<>{cancel}<button type="button" className="btn primary" onClick={confirm}>Make owner</button></>}>
          <p>Owners manage everyone, you included, and choose who is an admin or an owner.</p>
        </Dialog>
      )}
      {ask?.kind === "reset" && (
        <Dialog alert title={`Reset ${name(ask.person)}'s password?`} onClose={close}
          actions={<>{cancel}<button type="button" className="btn danger" onClick={confirm}>Reset password</button></>}>
          <p>They're signed out, and you get a temporary password to give them. They choose a new one when they sign in with it.</p>
        </Dialog>
      )}
      {ask?.kind === "password" && (
        <Dialog title="Temporary password" onClose={close}
          actions={<button type="button" className="btn primary" onClick={close}>Done</button>}>
          <div className="field">
            <label htmlFor="temp-password">Temporary password for {name(ask.person)}</label>
            <div className="row-flex">
              <input id="temp-password" className="input mono" readOnly value={ask.password} onFocus={(e) => e.target.select()} data-autofocus />
              <button type="button" className="btn" onClick={async () => { await navigator.clipboard?.writeText(ask.password).catch(() => {}); setCopied(true); }}>{copied ? "Copied" : "Copy"}</button>
            </div>
          </div>
          <p>Give it to them in person or by phone. It won't be shown again.</p>
        </Dialog>
      )}
      {ask?.kind === "budget" && (
        <Dialog title={`Monthly budget for ${name(ask.person)}`} onClose={close}
          actions={<>{cancel}<button type="button" className="btn primary" disabled={typeof budgetValue === "string"} onClick={confirm}>Save budget</button></>}>
          <div className="field">
            <label htmlFor="person-budget">Budget per month</label>
            <MoneyInput id="person-budget" value={typed} onChange={setTyped} placeholder="Company default" />
            <span className={typeof budgetValue === "string" ? "hint error" : "hint"} role={typeof budgetValue === "string" ? "alert" : undefined}>
              {typeof budgetValue === "string"
                ? budgetValue
                : page?.budgets_on === false
                  ? "Budgets are off right now, so a personal budget won't take effect until an owner sets a company budget or limit."
                  : "Leave empty to use the company's default."}
            </span>
          </div>
        </Dialog>
      )}
      {ask?.kind === "delete" && (
        <Dialog alert title={`Delete ${name(ask.person)}?`} onClose={close}
          actions={<>{cancel}<button type="button" className="btn danger" disabled={typed.trim().toLowerCase() !== ask.person.email} onClick={confirm}>Delete account</button></>}>
          <p>This removes their account with all their chats, tasks, skills, apps and files. It can't be undone. To keep their files, deactivate the account instead.</p>
          <div className="field">
            <label htmlFor="confirm-delete">Type {ask.person.email} to confirm</label>
            <input id="confirm-delete" className="input" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" maxLength={320} />
          </div>
        </Dialog>
      )}
    </AdminFrame>
  );
}

const money = (v: unknown) => (typeof v === "number" ? dollars(v) : null);
const ACTION: Record<string, (d: Record<string, unknown>) => string> = {
  role_changed: (d) => `Changed role from ${ROLE_NAME[d.from as Role] ?? d.from} to ${ROLE_NAME[d.to as Role] ?? d.to}`,
  budget_changed: (d) => (money(d.to) ? `Set the monthly budget to ${money(d.to)}` : "Set the monthly budget to the company's default"),
  budgets_changed: (d) => {
    const to = (d.to ?? {}) as { default_budget_micros?: number | null; company_cap_micros?: number | null; allow_user_keys?: boolean };
    if (to.default_budget_micros == null && to.company_cap_micros == null) return "Turned budgets off";
    const def = money(to.default_budget_micros);
    const cap = money(to.company_cap_micros);
    const parts = [def ? `${def} per person` : null, cap ? `${cap} for the company` : null, to.allow_user_keys ? "own keys allowed" : null].filter(Boolean);
    return `Set budgets: ${parts.join(", ")}`;
  },
  budget_requested: (d) => `Asked for ${money(d.amount_micros) ?? "more"} budget${d.reason ? ` (${d.reason})` : ""}`,
  budget_approved: (d) => `${d.by === "auto" ? "Auto-approved" : "Approved"} ${money(d.amount_micros) ?? ""} extra budget`,
  budget_declined: (d) => `Declined ${money(d.amount_micros) ?? ""} budget request`,
  price_changed: (d) => `Updated prices for ${String(d.model ?? "a model")}`,
  price_reset: (d) => `Reset prices for ${String(d.model ?? "a model")} to default`,
  deactivated: () => "Deactivated the account",
  reactivated: () => "Reactivated the account",
  password_reset: () => "Reset the password",
  signed_out: () => "Signed out everywhere",
  deleted: () => "Deleted the account",
  invite_created: (d) => `Invited as ${article(d.role as Role)} ${(ROLE_NAME[d.role as Role] ?? d.role).toLowerCase()}`,
  invite_revoked: (d) => (d.reason ? "Replaced the invite with a new one" : "Revoked the invite"),
  invite_accepted: () => "Joined with an invite",
  signup_domains_changed: (d) => (d.to ? `Limited sign-ups to ${d.to}` : "Opened sign-ups to any email address"),
  sso_changed: (d) => (d.enabled ? `Configured SSO (${d.issuer})${d.sso_only ? ", SSO only" : ""}` : "Turned SSO off"),
  sso_joined: () => "Joined with SSO",
  sso_linked: () => "Linked account to SSO",
};

export function BudgetsPage() {
  const { user: me, refresh } = useApp();
  const isOwner = me.role === "owner";
  const [b, setB] = useState<BudgetSettings | null>(null);
  const [requests, setRequests] = useState<BudgetRequest[]>([]);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState("");
  const [msg, setMsg] = useState("");
  const [reqMsg, setReqMsg] = useState("");
  const [perPerson, setPerPerson] = useState("");
  const [cap, setCap] = useState("");
  const [autoApprove, setAutoApprove] = useState("");
  const [ownKeys, setOwnKeys] = useState(false);
  const show = (x: BudgetSettings) => {
    setB(x);
    setPerPerson(toDollars(x.default_budget_micros));
    setCap(toDollars(x.company_cap_micros));
    setAutoApprove(toDollars(x.auto_approve_micros));
    setOwnKeys(x.allow_user_keys);
  };
  const loadRequests = useCallback(() => {
    api.get<{ requests: BudgetRequest[] }>("/admin/budget-requests").then((r) => setRequests(r.requests)).catch(() => {});
  }, []);
  useEffect(() => {
    api.get<BudgetSettings>("/admin/budgets").then((x) => { show(x); loadRequests(); })
      .catch((e) => { if (e instanceof ApiError && e.status === 403) setForbidden(true); else setError(e.message); });
  }, [loadRequests]);
  const lead = "What each person may spend on AI in a month, paid by the company.";
  if (forbidden) return <AdminFrame title="Budgets" lead={lead}><NotAllowed /></AdminFrame>;
  if (!b) return <AdminFrame title="Budgets" lead={lead}>{error && <div className="banner" role="alert">{error}</div>}</AdminFrame>;

  const each = amount(perPerson, b.max_micros);
  const all = amount(cap, b.max_micros);
  const auto = amount(autoApprove, b.max_micros);
  const on = each !== null || all !== null;
  const save = async (e: FormEvent) => {
    e.preventDefault();
    setError(""); setMsg("");
    const wrong = [each, all, auto].find((x) => typeof x === "string");
    if (typeof wrong === "string") { setError(wrong); return; }
    try {
      show(await api.put<BudgetSettings>("/admin/budgets", {
        default_budget_micros: each,
        company_cap_micros: all,
        allow_user_keys: ownKeys,
        auto_approve_micros: auto,
      }));
      setMsg(each === null && all === null ? "Budgets are off." : "Budgets saved.");
    } catch (err) {
      setError((err as Error).message);
    }
  };
  const decide = async (req: BudgetRequest, approve: boolean) => {
    setError(""); setReqMsg("");
    try {
      await api.post(`/admin/budget-requests/${req.id}/${approve ? "approve" : "decline"}`, {});
      setReqMsg(`${approve ? "Approved" : "Declined"} ${req.user_name}'s request for ${dollars(req.amount_micros)}.`);
      loadRequests();
      refresh();
    } catch (err) {
      setError((err as Error).message);
    }
  };
  const pending = requests.filter((r) => r.status === "pending");
  const decided = requests.filter((r) => r.status !== "pending");
  return (
    <AdminFrame title="Budgets" lead={lead}>
      <p className="hint" data-testid="company-spend">
        Your company has spent {dollars(b.company_spent_micros)} this month. Months follow its timezone ({b.timezone}); this one resets on {dayName(b.resets_on)}.
      </p>
      <form className="stack budgets" aria-label="Budgets" onSubmit={save}>
        <div className="field">
          <label htmlFor="default-budget">Monthly budget per person</label>
          <MoneyInput id="default-budget" value={perPerson} onChange={setPerPerson} placeholder="No limit" disabled={!isOwner} />
          <span className="hint">
            {each !== null ? "At 80% people see a warning. At 100% new work stops until the month resets. Give someone their own budget on the People page."
              : all !== null ? "Empty: no default limit per person (only the company limit and any personal budgets apply)."
                : "Empty: budgets are off, with no limit on what anyone spends."}
          </span>
        </div>
        <div className="field">
          <label htmlFor="company-cap">Company limit per month <span className="hint">(optional)</span></label>
          <MoneyInput id="company-cap" value={cap} onChange={setCap} placeholder="No limit" disabled={!isOwner} />
          <span className="hint">When everyone together reaches it, new work stops for everyone until the month resets.</span>
        </div>
        <div className="field">
          <label htmlFor="auto-approve">Auto-approve requests up to <span className="hint">(optional, per person per month)</span></label>
          <MoneyInput id="auto-approve" value={autoApprove} onChange={setAutoApprove} placeholder="Manual approval" disabled={!isOwner} />
          <span className="hint">Requests up to this total per person in a month are approved at once; larger ones wait for an admin.</span>
        </div>
        {on && (
          <div className="list">
            <div className="lrow">
              <div className="grow">
                <label className="title" htmlFor="own-keys">People can use their own API keys</label>
                <div className="meta">The company doesn't pay for those calls, so the budget neither counts nor stops them.</div>
              </div>
              <Toggle id="own-keys" checked={ownKeys} onChange={setOwnKeys} disabled={!isOwner} label="People can use their own API keys" />
            </div>
          </div>
        )}
        {error && <div className="banner" role="alert">{error}</div>}
        <div className="row-flex wrap">
          {isOwner
            ? <button type="submit" className="btn primary">Save budgets</button>
            : <span className="hint">Only an owner can change the company's budget policy.</span>}
          <span className="hint" role="status">{msg}</span>
        </div>
      </form>

      <section className="stack" aria-labelledby="budget-requests-title" style={{ marginTop: 24 }}>
        <div className="row-flex between wrap">
          <h2 id="budget-requests-title">Budget requests</h2>
          <span className="hint" role="status">{reqMsg}</span>
        </div>
        {pending.length === 0 ? (
          <p className="hint">No pending requests.</p>
        ) : (
          <div className="table-wrap">
            <table className="table people" aria-label="Pending budget requests">
              <thead>
                <tr><th scope="col">Person</th><th scope="col">Requested</th><th scope="col">Reason</th><th scope="col">This month</th><th scope="col"><span className="sr-only">Actions</span></th></tr>
              </thead>
              <tbody>
                {pending.map((r) => (
                  <tr key={r.id} aria-label={`Request from ${r.user_name}`}>
                    <td className="person"><span className="title">{r.user_name}</span><span className="meta">{r.user_email}</span></td>
                    <td className="spend">+{dollars(r.amount_micros)}</td>
                    <td>{r.reason || <span className="hint">No reason given</span>}</td>
                    <td className="spend">
                      {dollars(r.spent_micros ?? 0)}{r.allowance_micros != null && <span className="of"> of {dollars(r.allowance_micros)}</span>}
                    </td>
                    <td className="actions">
                      <span className="row-flex">
                        <button type="button" className="btn sm primary" onClick={() => decide(r, true)} aria-label={`Approve ${r.user_name}`}>Approve</button>
                        <button type="button" className="btn sm" onClick={() => decide(r, false)} aria-label={`Decline ${r.user_name}`}>Decline</button>
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {decided.length > 0 && (
          <div className="table-wrap">
            <table className="table people" aria-label="Recent budget decisions">
              <thead>
                <tr><th scope="col">Person</th><th scope="col">Amount</th><th scope="col">Outcome</th><th scope="col">By</th></tr>
              </thead>
              <tbody>
                {decided.map((r) => (
                  <tr key={r.id}>
                    <td className="person"><span className="title">{r.user_name}</span><span className="meta">{r.month}</span></td>
                    <td className="spend">+{dollars(r.amount_micros)}</td>
                    <td className="status">
                      <span className={`badge ${r.status === "approved" ? "success" : "warning"}`}>
                        {r.auto_approved ? "Auto-approved" : r.status === "approved" ? "Approved" : "Declined"}
                      </span>
                    </td>
                    <td className="meta">{r.decided_by ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </AdminFrame>
  );
}

export function AdminLogPage() {
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<Page<"events", AdminEvent> | null>(null);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    api.get<Page<"events", AdminEvent>>(`/admin/events?offset=${offset}&limit=${PAGE}`).then(setPage)
      .catch((e) => { if (e instanceof ApiError && e.status === 403) setForbidden(true); else setError(e.message); });
  }, [offset]);
  const lead = "Every change made to people's accounts and to how they join: who did it, and when.";
  if (forbidden) return <AdminFrame title="Admin log" lead={lead}><NotAllowed /></AdminFrame>;
  const download = <a className="btn" href="/api/admin/events.csv" download><IconDownload />Download CSV</a>;
  return (
    <AdminFrame title="Admin log" lead={lead} actions={page && page.total > 0 ? download : undefined}>
      {error && <div className="banner" role="alert">{error}</div>}
      {page && (
        <div className="table-wrap">
          <table className="table log">
            <thead><tr><th scope="col">When</th><th scope="col">Who</th><th scope="col">What</th><th scope="col">Person</th></tr></thead>
            <tbody>
              {page.events.length === 0 && <tr><td colSpan={4} className="empty">Changes to accounts show up here.</td></tr>}
              {page.events.map((e) => (
                <tr key={e.id}>
                  <td className="when"><time dateTime={e.at}>{fullDate(e.at)}</time></td>
                  <td className="by">{e.actor_name || e.actor || (e.details.by === "server" ? "The server" : "A deleted account")}</td>
                  <td className="what">{(ACTION[e.action] ?? (() => e.action))(e.details)}</td>
                  <td className="person"><span className="title">{e.target_name || e.target}</span>{e.target_name && e.target && <span className="meta">{e.target}</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {page && <Pager page={page} noun="Admin log" onPage={setOffset} />}
    </AdminFrame>
  );
}

const DAYS = [1, 3, 7, 14, 30];
type InviteRole = Invite["role"];
type Made = { invite: Invite; link: string; email: "sent" | "failed" | "off"; email_error: string | null };

/** Make an invite link for one address. The link is shown once, here; with email set up it is also sent. */
function InviteDialog({ canEmail, onClose }: { canEmail: boolean; onClose: () => void }) {
  const { user: me } = useApp();
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<InviteRole>("member");
  const [days, setDays] = useState(7);
  const [send, setSend] = useState(canEmail);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [made, setMade] = useState<Made | null>(null);
  const [copied, setCopied] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      setMade(await api.post<Made>("/admin/invites", { email, role, days, send_email: canEmail && send }));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  if (made) {
    const who = made.invite.email;
    const copy = async () => { await navigator.clipboard?.writeText(made.link).catch(() => {}); setCopied(true); };
    return (
      <Dialog title="Invite ready" onClose={onClose} actions={<button type="button" className="btn primary" onClick={onClose}>Done</button>}>
        <div className="field">
          <label htmlFor="invite-link">Invite link for {who}</label>
          <div className="row-flex">
            <input id="invite-link" className="input mono" readOnly value={made.link} onFocus={(e) => e.target.select()} />
            <button type="button" className="btn" onClick={copy} data-autofocus>{copied ? "Copied" : "Copy link"}</button>
          </div>
        </div>
        {made.email === "sent" && <p role="status">The link is on its way to {who}. You can also copy it and send it yourself.</p>}
        {made.email === "failed" && (
          <div className="banner" role="alert">Couldn't email the link. {made.email_error} The invite is ready: copy the link and send it yourself.</div>
        )}
        {made.email === "off" && <p>Copy the link and send it to {who}.</p>}
        <p>It works once, until {fullDate(made.invite.expires_at)}, and won't be shown again.</p>
      </Dialog>
    );
  }
  return (
    <Dialog title="Invite someone" onClose={onClose} actions={<>
      <button type="button" className="btn" onClick={onClose}>Cancel</button>
      <button type="submit" form="invite-form" className="btn primary" disabled={busy}>{busy ? "Creating invite…" : "Create invite"}</button>
    </>}>
      <form id="invite-form" className="stack" onSubmit={submit}>
        <div className="field">
          <label htmlFor="invite-email">Email</label>
          <input id="invite-email" className="input" type="email" required maxLength={320} value={email} autoComplete="off"
            onChange={(e) => setEmail(e.target.value)} data-autofocus />
          <span className="hint">They sign up with this address and can't change it.</span>
        </div>
        {me.role === "owner" ? (
          <div className="field">
            <label htmlFor="invite-role">Role</label>
            <select id="invite-role" className="input" value={role} onChange={(e) => setRole(e.target.value as InviteRole)}>
              <option value="member">Member</option>
              <option value="admin">Admin</option>
            </select>
          </div>
        ) : <p>They join as a member. Only an owner can invite an admin.</p>}
        <div className="field">
          <label htmlFor="invite-days">Link works for</label>
          <select id="invite-days" className="input" value={days} onChange={(e) => setDays(Number(e.target.value))}>
            {DAYS.map((d) => <option key={d} value={d}>{d === 1 ? "1 day" : `${d} days`}</option>)}
          </select>
        </div>
        {canEmail && (
          <div className="row-flex between">
            <label htmlFor="invite-send">Email the link to them</label>
            <Toggle id="invite-send" label="Email the link to them" checked={send} onChange={setSend} />
          </div>
        )}
        {error && <div className="banner" role="alert">{error}</div>}
      </form>
    </Dialog>
  );
}

function PendingInvites({ invites, onRevoke }: { invites: Invite[]; onRevoke: (i: Invite) => void }) {
  return (
    <section className="stack" aria-labelledby="pending-invites">
      <h2 id="pending-invites">Pending invites</h2>
      <div className="table-wrap">
        <table className="table people">
          <thead>
            <tr><th scope="col">Email</th><th scope="col">Role</th><th scope="col">Expires</th><th scope="col"><span className="sr-only">Actions</span></th></tr>
          </thead>
          <tbody>
            {invites.map((i) => (
              <tr key={i.id} aria-label={i.email}>
                <td className="person"><span className="title">{i.email}</span>{i.invited_by && <span className="meta">Invited by {i.invited_by}</span>}</td>
                <td className="role"><span className={`badge plain${i.role !== "member" ? " strong" : ""}`}>{ROLE_NAME[i.role]}</span></td>
                <td className="when">
                  <time dateTime={i.expires_at} title={fullDate(i.expires_at)}>{ago(i.expires_at)}</time>
                  {i.emailed_at && <span className="badge plain">Emailed</span>}
                </td>
                <td className="actions">
                  <button type="button" className="btn ghost" onClick={() => onRevoke(i)} aria-label={`Revoke the invite for ${i.email}`}>Revoke</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function signupDescription(s: SigninSettings) {
  if (s.sso.sso_only) {
    return "Single sign-on only. Everyone signs in with SSO (owners keep password sign-in as a backup).";
  }
  if (s.signup === "open") {
    return "Anyone who can open AI Chatbot Framework can create an account. List your company's email domains to limit sign-ups to your colleagues.";
  }
  if (s.signup === "domains") {
    return "People with an email address at one of these domains can create an account after confirming it by email. Everyone else needs an invite.";
  }
  if (!s.allow_signup) {
    return "Sign-ups are turned off on this server (ACF_ALLOW_SIGNUP=false), so people join by invite only. The domains below apply once sign-ups are on.";
  }
  return "Domains are listed, but outgoing email isn't set up on this server (ACF_SMTP_HOST and ACF_SMTP_FROM), so sign-ups are closed until email is set up or all domains are removed. People join by invite only.";
}

/** How people join: sign-up limited to the company's email domains, OIDC SSO, and email invites. */
export function SigninPage() {
  const { user: me } = useApp();
  const isOwner = me.role === "owner";
  const [settings, setSettings] = useState<SigninSettings | null>(null);
  const [forbidden, setForbidden] = useState(false);
  const [domain, setDomain] = useState("");
  const [confirmRemove, setConfirmRemove] = useState<string | null>(null);
  const [ssoIssuer, setSsoIssuer] = useState("");
  const [ssoClientId, setSsoClientId] = useState("");
  const [ssoSecret, setSsoSecret] = useState("");
  const [ssoName, setSsoName] = useState("");
  const [ssoOnly, setSsoOnly] = useState(false);
  const [ssoMsg, setSsoMsg] = useState("");
  const [ssoError, setSsoError] = useState("");
  const [error, setError] = useState("");
  const [msg, setMsg] = useState("");
  const show = (s: SigninSettings) => {
    setSettings(s);
    setSsoIssuer(s.sso.issuer);
    setSsoClientId(s.sso.client_id);
    setSsoSecret("");
    setSsoName(s.sso.name);
    setSsoOnly(s.sso.sso_only);
  };
  useEffect(() => {
    api.get<SigninSettings>("/admin/signin").then(show)
      .catch((e) => { if (e instanceof ApiError && e.status === 403) setForbidden(true); else setError(e.message); });
  }, []);
  const add = async (e: FormEvent) => {
    e.preventDefault();
    const d = domain.trim().toLowerCase().replace(/^@/, "");
    setError("");
    setMsg("");
    try {
      show(await api.post<SigninSettings>("/admin/signin/domains", { domain: d }));
      setDomain("");
      setMsg(`Added ${d}.`);
    } catch (err) {
      setError((err as Error).message);
    }
  };
  const doRemove = async (d: string) => {
    setError("");
    setMsg("");
    try {
      show(await api.del<SigninSettings>(`/admin/signin/domains/${encodeURIComponent(d)}`));
      setMsg(`Removed ${d}.`);
    } catch (err) {
      setError((err as Error).message);
    }
  };
  const requestRemove = (d: string) => {
    if (settings && settings.allowed_domains.length === 1 && settings.allow_signup) setConfirmRemove(d);
    else doRemove(d);
  };
  const saveSso = async (e: FormEvent) => {
    e.preventDefault();
    setSsoError(""); setSsoMsg("");
    try {
      const next = await api.put<SigninSettings>("/admin/signin/sso", {
        issuer: ssoIssuer,
        client_id: ssoClientId,
        client_secret: ssoSecret.trim() ? ssoSecret : null,
        name: ssoName,
        sso_only: ssoOnly,
      });
      show(next);
      setSsoMsg("SSO saved.");
    } catch (err) {
      setSsoError((err as Error).message);
    }
  };
  const clearSso = async () => {
    setSsoError(""); setSsoMsg("");
    try {
      show(await api.del<SigninSettings>("/admin/signin/sso"));
      setSsoMsg("SSO turned off.");
    } catch (err) {
      setSsoError((err as Error).message);
    }
  };
  const lead = "How people join: by an invite from an admin, by signing up with a company email address, or through single sign-on.";
  if (forbidden) return <AdminFrame title="Sign-in" lead={lead}><NotAllowed /></AdminFrame>;
  return (
    <AdminFrame title="Sign-in" lead={lead}>
      {error && <div className="banner" role="alert">{error}</div>}
      {settings && (
        <>
          <section className="card signin" aria-labelledby="signup-domains">
            <div className="row-flex between wrap">
              <h2 id="signup-domains">Who can sign up</h2>
              <span className="hint" role="status">{msg}</span>
            </div>
            <p className="hint" data-testid="signup-mode">{signupDescription(settings)}</p>
            {settings.allowed_domains.length > 0 && (
              <ul className="domain-list" aria-label="Allowed email domains">
                {settings.allowed_domains.map((d) => (
                  <li key={d}>
                    <span className="mono">@{d}</span>
                    <button type="button" className="btn ghost" aria-label={`Remove ${d}`}
                      onClick={() => requestRemove(d)}>Remove</button>
                  </li>
                ))}
              </ul>
            )}
            <form className="field" onSubmit={add}>
              <label htmlFor="new-domain">Add an email domain</label>
              <div className="row-flex">
                <input id="new-domain" className="input domain" placeholder="example.com" value={domain} maxLength={253}
                  disabled={!settings.email} onChange={(e) => setDomain(e.target.value)} autoComplete="off" spellCheck={false} aria-describedby="domain-hint" />
                <button type="submit" className="btn" disabled={!settings.email || !domain.trim()}>Add</button>
              </div>
              <span className="hint" id="domain-hint">
                {settings.email
                  ? "Exact domains only: example.com doesn't include eu.example.com. People who sign up confirm their address by email. Invites work for any address."
                  : "Set up outgoing email (ACF_SMTP_HOST and ACF_SMTP_FROM) before adding a domain, so people who sign up can confirm their address."}
              </span>
            </form>
          </section>
          <section className="card signin" aria-labelledby="sso-heading">
            <div className="row-flex between wrap">
              <h2 id="sso-heading">Single sign-on (OIDC)</h2>
              <span className="hint" role="status">{ssoMsg}</span>
            </div>
            <p className="hint">
              Let colleagues sign in with your company identity provider (Okta, Google Workspace, Microsoft Entra). Redirect URI:{" "}
              <code className="mono">{window.location.origin}/api/auth/sso/callback</code>
            </p>
            <form className="stack" onSubmit={saveSso}>
              <div className="field">
                <label htmlFor="sso-name">Provider name <span className="hint">(optional)</span></label>
                <input id="sso-name" className="input" placeholder="Okta" value={ssoName} maxLength={100}
                  disabled={!isOwner} onChange={(e) => setSsoName(e.target.value)} />
              </div>
              <div className="field">
                <label htmlFor="sso-issuer">Issuer URL</label>
                <input id="sso-issuer" className="input" placeholder="https://acme.okta.com" value={ssoIssuer} maxLength={500}
                  disabled={!isOwner} onChange={(e) => setSsoIssuer(e.target.value)} autoComplete="off" spellCheck={false} />
              </div>
              <div className="field">
                <label htmlFor="sso-client-id">Client ID</label>
                <input id="sso-client-id" className="input" value={ssoClientId} maxLength={300}
                  disabled={!isOwner} onChange={(e) => setSsoClientId(e.target.value)} autoComplete="off" spellCheck={false} />
              </div>
              <div className="field">
                <label htmlFor="sso-secret">Client secret <span className="hint">(optional for PKCE)</span></label>
                <input id="sso-secret" className="input" type="password" value={ssoSecret} maxLength={500}
                  placeholder={settings.sso.has_secret ? "Saved (leave empty to keep)" : ""}
                  disabled={!isOwner} onChange={(e) => setSsoSecret(e.target.value)} autoComplete="new-password" />
              </div>
              <div className="list">
                <div className="lrow">
                  <div className="grow">
                    <label className="title" htmlFor="sso-only">Require SSO for everyone</label>
                    <div className="meta">Hides email sign-up and blocks password sign-in for members and admins. Owners keep password sign-in as a backup.</div>
                  </div>
                  <Toggle id="sso-only" checked={ssoOnly} onChange={setSsoOnly} disabled={!isOwner} label="Require SSO for everyone" />
                </div>
              </div>
              {ssoError && <div className="banner" role="alert">{ssoError}</div>}
              <div className="row-flex wrap">
                {isOwner ? (
                  <>
                    <button type="submit" className="btn primary">Save SSO</button>
                    {settings.sso.enabled && <button type="button" className="btn" onClick={clearSso}>Turn off SSO</button>}
                  </>
                ) : (
                  <span className="hint">Only an owner can configure single sign-on.</span>
                )}
              </div>
            </form>
          </section>
          <section className="card signin" aria-labelledby="invite-emails">
            <h2 id="invite-emails">Email</h2>
            <p className="hint" data-testid="invite-emails">{settings.email
              ? "On. Admins can email an invite link from the server, or copy it instead, and domain sign-ups confirm their address by email."
              : "Off. Admins copy each invite link and send it themselves. To email invites and enable domain sign-ups, set ACF_SMTP_HOST and ACF_SMTP_FROM on the server."}</p>
          </section>
        </>
      )}
      {confirmRemove && (
        <Dialog title="Let anyone sign up?" onClose={() => setConfirmRemove(null)} actions={<>
          <button type="button" className="btn" onClick={() => setConfirmRemove(null)} data-autofocus>Cancel</button>
          <button type="button" className="btn danger" onClick={() => { const d = confirmRemove; setConfirmRemove(null); doRemove(d); }}>Remove domain</button>
        </>}>
          <p>
            Removing <strong>@{confirmRemove}</strong> leaves no allowed domains. Anyone who can reach this server will be able to create an account.
          </p>
          <p className="hint">If you want people to join by invite only, set ACF_ALLOW_SIGNUP=false on the server instead.</p>
        </Dialog>
      )}
    </AdminFrame>
  );
}

const MAX_RATE = 10 ** 12;

function monthLabel(ym: string): string {
  const [y, m] = ym.split("-").map(Number);
  if (!y || !m) return ym;
  return new Date(Date.UTC(y, m - 1, 1)).toLocaleDateString(undefined, { year: "numeric", month: "short", timeZone: "UTC" });
}

function tokenSum(n: number): string {
  return n.toLocaleString();
}

function rateField(text: string): number | string {
  const m = toMicros(text);
  if (m === null) return "Enter a rate in dollars (0 or more).";
  if (Number.isNaN(m) || m < 0) return "Enter a non-negative amount in dollars, like 2.50.";
  if (m > MAX_RATE) return `Enter at most ${dollars(MAX_RATE)}.`;
  return m;
}

function EditPriceDialog({
  row,
  onClose,
  onSaved,
}: {
  row: ModelPriceRow;
  onClose: () => void;
  onSaved: (models: ModelPriceRow[], msg: string) => void;
}) {
  const [inp, setInp] = useState(toDollars(row.input_micros));
  const [out, setOut] = useState(toDollars(row.output_micros));
  const [cr, setCr] = useState(toDollars(row.cache_read_micros));
  const [cw, setCw] = useState(toDollars(row.cache_write_micros));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const parsed = [rateField(inp), rateField(out), rateField(cr), rateField(cw)];
    const bad = parsed.find((x) => typeof x === "string");
    if (typeof bad === "string") { setError(bad); return; }
    const [input_micros, output_micros, cache_read_micros, cache_write_micros] = parsed as number[];
    setError("");
    setBusy(true);
    try {
      const res = await api.put<{ models: ModelPriceRow[] }>("/admin/prices", {
        model: row.model, input_micros, output_micros, cache_read_micros, cache_write_micros,
      });
      onSaved(res.models, `Saved prices for ${row.model}.`);
      onClose();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const reset = async () => {
    setError("");
    setBusy(true);
    try {
      const res = await api.del<{ models: ModelPriceRow[] }>(`/admin/prices?model=${encodeURIComponent(row.model)}`);
      onSaved(res.models, `Reset prices for ${row.model} to default.`);
      onClose();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const ph = row.default ?? row.fallback;
  return (
    <Dialog title={`Prices for ${row.model}`} onClose={onClose} actions={<>
      {row.custom && <button type="button" className="btn danger" disabled={busy} onClick={reset}>Reset to default</button>}
      <button type="button" className="btn" onClick={onClose}>Cancel</button>
      <button type="submit" form="price-form" className="btn primary" disabled={busy}>{busy ? "Saving…" : "Save price"}</button>
    </>}>
      <p className="hint">Dollars per million tokens. Applies to new model calls.</p>
      <form id="price-form" className="stack" onSubmit={submit}>
        <div className="field">
          <label htmlFor="rate-in">Input (per 1M tokens)</label>
          <MoneyInput id="rate-in" value={inp} onChange={setInp} placeholder={ph ? toDollars(ph.input_micros) || "0" : "0"} />
        </div>
        <div className="field">
          <label htmlFor="rate-out">Output (per 1M tokens)</label>
          <MoneyInput id="rate-out" value={out} onChange={setOut} placeholder={ph ? toDollars(ph.output_micros) || "0" : "0"} />
        </div>
        <div className="field">
          <label htmlFor="rate-cr">Cache read (per 1M tokens)</label>
          <MoneyInput id="rate-cr" value={cr} onChange={setCr} placeholder={ph ? toDollars(ph.cache_read_micros) || "0" : "0"} />
        </div>
        <div className="field">
          <label htmlFor="rate-cw">Cache write (per 1M tokens)</label>
          <MoneyInput id="rate-cw" value={cw} onChange={setCw} placeholder={ph ? toDollars(ph.cache_write_micros) || "0" : "0"} />
        </div>
        {error && <div className="banner" role="alert">{error}</div>}
      </form>
    </Dialog>
  );
}

/** Company-wide spending by person and model, 6-month trend, CSV export, and model pricing overrides. */
export function UsagePage() {
  const [month, setMonth] = useState("");
  const [report, setReport] = useState<AdminUsage | null>(null);
  const [prices, setPrices] = useState<ModelPriceRow[] | null>(null);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState("");
  const [priceMsg, setPriceMsg] = useState("");
  const [editing, setEditing] = useState<ModelPriceRow | null>(null);

  const load = useCallback((m: string) => {
    const q = m ? `?month=${encodeURIComponent(m)}` : "";
    api.get<AdminUsage>(`/admin/usage${q}`).then((r) => { setReport(r); setMonth(r.month); })
      .catch((e) => { if (e instanceof ApiError && e.status === 403) setForbidden(true); else setError(e.message); });
    api.get<{ models: ModelPriceRow[] }>("/admin/prices").then((p) => setPrices(p.models))
      .catch((e) => { if (e instanceof ApiError && e.status === 403) setForbidden(true); });
  }, []);

  useEffect(() => { load(""); }, [load]);

  const lead = "Monthly spending across people and models, six-month history, and model rates.";
  if (forbidden) return <AdminFrame title="Usage" lead={lead}><NotAllowed /></AdminFrame>;
  const csvHref = report ? `/api/admin/usage.csv?month=${encodeURIComponent(report.month)}` : "/api/admin/usage.csv";
  const maxTrend = Math.max(1, ...(report?.trend.map((t) => t.cost_micros) ?? [1]));

  return (
    <AdminFrame
      title="Usage"
      lead={lead}
      actions={report && (
        <div className="row-flex">
          <label className="sr-only" htmlFor="usage-month">Month</label>
          <select id="usage-month" className="input" style={{ width: "auto" }} value={month} onChange={(e) => load(e.target.value)}>
            {report.trend.map((t) => (
              <option key={t.month} value={t.month}>{monthLabel(t.month)}</option>
            ))}
          </select>
          <a className="btn" href={csvHref} download><IconDownload />Download CSV</a>
        </div>
      )}
    >
      {error && <div className="banner" role="alert">{error}</div>}
      {report && (
        <>
          {report.unpriced_models.length > 0 && (
            <div className="banner" role="status" data-testid="unpriced-banner">
              Unpriced {report.unpriced_models.length === 1 ? "model" : "models"} ({report.unpriced_models.join(", ")}): billed calls use the provider's highest known rates until priced below.
            </div>
          )}

          <p className="hint" data-testid="usage-summary">
            {dollars(report.total_micros)} spent across {report.calls} {report.calls === 1 ? "call" : "calls"} in {monthLabel(report.month)} ({report.timezone}).
          </p>

          <section className="stack" aria-labelledby="trend-title">
            <h2 id="trend-title">Six-month trend</h2>
            <div className="usage-trend" data-testid="usage-trend">
              {report.trend.map((t) => (
                <div className="trend-row" key={t.month}>
                  <span className="trend-label">{monthLabel(t.month)}</span>
                  <div className="trend-track" aria-hidden="true">
                    <div className="trend-fill" style={{ width: `${Math.round((t.cost_micros / maxTrend) * 100)}%` }} />
                  </div>
                  <span className="trend-val">{dollars(t.cost_micros)}</span>
                </div>
              ))}
            </div>
          </section>

          <section className="stack" aria-labelledby="by-person-title">
            <h2 id="by-person-title">By person</h2>
            <div className="table-wrap">
              <table className="table people" aria-label="Usage by person">
                <thead>
                  <tr><th scope="col">Person</th><th scope="col">Calls</th><th scope="col">Tokens (in / out)</th><th scope="col">Cost</th></tr>
                </thead>
                <tbody>
                  {report.by_person.length === 0 && <tr><td colSpan={4} className="empty">No billed usage in {monthLabel(report.month)}.</td></tr>}
                  {report.by_person.map((p) => (
                    <tr key={p.user_id} aria-label={p.name}>
                      <td className="person"><span className="title">{p.name}</span>{p.email && <span className="meta">{p.email}</span>}</td>
                      <td className="when">{p.calls}</td>
                      <td className="when">{tokenSum(p.input_tokens + p.cache_read_tokens + p.cache_write_tokens)} / {tokenSum(p.output_tokens)}</td>
                      <td className="spend">{dollars(p.cost_micros)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <section className="stack" aria-labelledby="by-model-title">
            <h2 id="by-model-title">By model</h2>
            <div className="table-wrap">
              <table className="table people" aria-label="Usage by model">
                <thead>
                  <tr><th scope="col">Model</th><th scope="col">Calls</th><th scope="col">Tokens (in / out)</th><th scope="col">Cost</th></tr>
                </thead>
                <tbody>
                  {report.by_model.length === 0 && <tr><td colSpan={4} className="empty">No billed model calls in {monthLabel(report.month)}.</td></tr>}
                  {report.by_model.map((m) => (
                    <tr key={m.model} aria-label={m.model}>
                      <td className="person">
                        <span className="title mono">{m.model}</span>
                        {m.unpriced && <span className="badge warning">Unpriced</span>}
                      </td>
                      <td className="when">{m.calls}</td>
                      <td className="when">{tokenSum(m.input_tokens + m.cache_read_tokens + m.cache_write_tokens)} / {tokenSum(m.output_tokens)}</td>
                      <td className="spend">{dollars(m.cost_micros)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}

      {prices && (
        <section className="stack" aria-labelledby="prices-title">
          <div className="row-flex between wrap">
            <h2 id="prices-title">Model prices</h2>
            <span className="hint" role="status">{priceMsg}</span>
          </div>
          <p className="hint">Rates per million tokens. Custom prices apply to future model calls.</p>
          <div className="table-wrap">
            <table className="table people" aria-label="Model prices">
              <thead>
                <tr><th scope="col">Model</th><th scope="col">Status</th><th scope="col">Rates (in / out / read / write)</th><th scope="col"><span className="sr-only">Actions</span></th></tr>
              </thead>
              <tbody>
                {prices.map((m) => (
                  <tr key={m.model} aria-label={`Price for ${m.model}`}>
                    <td className="person">
                      <span className="title mono">{m.model}</span>
                      {m.name !== m.id && <span className="meta">{m.name}</span>}
                    </td>
                    <td className="status">
                      {m.unpriced ? <span className="badge warning">Unpriced</span>
                        : m.custom ? <span className="badge strong">Custom</span>
                          : <span className="badge plain">Default</span>}
                    </td>
                    <td className="when">
                      {m.input_micros != null
                        ? `${dollars(m.input_micros)} / ${dollars(m.output_micros!)} / ${dollars(m.cache_read_micros!)} / ${dollars(m.cache_write_micros!)}`
                        : "Not set (uses max provider rates)"}
                    </td>
                    <td className="actions">
                      <button type="button" className="btn sm" onClick={() => setEditing(m)} aria-label={`Edit price for ${m.model}`}>Edit</button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
      {editing && (
        <EditPriceDialog
          row={editing}
          onClose={() => setEditing(null)}
          onSaved={(updated, m) => {
            setPrices(updated);
            setPriceMsg(m);
            load(month);
          }}
        />
      )}
    </AdminFrame>
  );
}
