import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";
import { Link, NavLink } from "react-router-dom";
import { api, ApiError, dayName, dollars, ROLES, toDollars, toMicros, type AdminEvent, type BudgetSettings, type Invite, type Page, type Person, type Role, type SigninSettings } from "../api";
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
function MoneyInput({ id, value, onChange, placeholder }: { id: string; value: string; onChange: (v: string) => void; placeholder: string }) {
  return (
    <span className="money">
      <span className="unit" aria-hidden="true">$</span>
      <input id={id} className="input" inputMode="decimal" autoComplete="off" maxLength={20} value={value} placeholder={placeholder}
        onChange={(e) => onChange(e.target.value)} />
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
              {typeof budgetValue === "string" ? budgetValue : "Leave empty to use the company's default."}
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
    if (to.default_budget_micros == null) return "Turned budgets off";
    const cap = money(to.company_cap_micros);
    return `Set budgets: ${money(to.default_budget_micros)} per person${cap ? `, ${cap} for the company` : ""}${to.allow_user_keys ? ", own keys allowed" : ""}`;
  },
  deactivated: () => "Deactivated the account",
  reactivated: () => "Reactivated the account",
  password_reset: () => "Reset the password",
  signed_out: () => "Signed out everywhere",
  deleted: () => "Deleted the account",
  invite_created: (d) => `Invited as ${article(d.role as Role)} ${(ROLE_NAME[d.role as Role] ?? d.role).toLowerCase()}`,
  invite_revoked: (d) => (d.reason ? "Replaced the invite with a new one" : "Revoked the invite"),
  invite_accepted: () => "Joined with an invite",
  signup_domains_changed: (d) => (d.to ? `Limited sign-ups to ${d.to}` : "Opened sign-ups to any email address"),
};

export function BudgetsPage() {
  const [b, setB] = useState<BudgetSettings | null>(null);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState("");
  const [msg, setMsg] = useState("");
  const [perPerson, setPerPerson] = useState("");
  const [cap, setCap] = useState("");
  const [ownKeys, setOwnKeys] = useState(false);
  const show = (x: BudgetSettings) => {
    setB(x);
    setPerPerson(toDollars(x.default_budget_micros));
    setCap(toDollars(x.company_cap_micros));
    setOwnKeys(x.allow_user_keys);
  };
  useEffect(() => {
    api.get<BudgetSettings>("/admin/budgets").then(show)
      .catch((e) => { if (e instanceof ApiError && e.status === 403) setForbidden(true); else setError(e.message); });
  }, []);
  const lead = "What each person may spend on AI in a month, paid by the company.";
  if (forbidden) return <AdminFrame title="Budgets" lead={lead}><NotAllowed /></AdminFrame>;
  if (!b) return <AdminFrame title="Budgets" lead={lead}>{error && <div className="banner" role="alert">{error}</div>}</AdminFrame>;

  const each = amount(perPerson, b.max_micros);
  const all = amount(cap, b.max_micros);
  const on = each !== null;
  const save = async (e: FormEvent) => {
    e.preventDefault();
    setError(""); setMsg("");
    const wrong = [each, all].find((x) => typeof x === "string");
    if (typeof wrong === "string") { setError(wrong); return; }
    try {
      show(await api.put<BudgetSettings>("/admin/budgets", { default_budget_micros: each, company_cap_micros: all, allow_user_keys: ownKeys }));
      setMsg(each === null ? "Budgets are off." : "Budgets saved.");
    } catch (err) {
      setError((err as Error).message);
    }
  };
  return (
    <AdminFrame title="Budgets" lead={lead}>
      <p className="hint" data-testid="company-spend">
        Your company has spent {dollars(b.company_spent_micros)} this month. Months follow its timezone ({b.timezone}); this one resets on {dayName(b.resets_on)}.
      </p>
      <form className="stack budgets" aria-label="Budgets" onSubmit={save}>
        <div className="field">
          <label htmlFor="default-budget">Monthly budget per person</label>
          <MoneyInput id="default-budget" value={perPerson} onChange={setPerPerson} placeholder="No budgets" />
          <span className="hint">
            {on ? "At 80% people see a warning. At 100% new work stops until the month resets. Give someone their own budget on the People page."
              : "Empty: budgets are off, with no limit on what anyone spends."}
          </span>
        </div>
        <div className="field">
          <label htmlFor="company-cap">Company limit per month <span className="hint">(optional)</span></label>
          <MoneyInput id="company-cap" value={cap} onChange={setCap} placeholder="No limit" />
          <span className="hint">When everyone together reaches it, new work stops for everyone until the month resets.</span>
        </div>
        {on && (
          <div className="list">
            <div className="lrow">
              <div className="grow">
                <label className="title" htmlFor="own-keys">People can use their own API keys</label>
                <div className="meta">The company doesn't pay for those calls, so the budget neither counts nor stops them.</div>
              </div>
              <Toggle id="own-keys" checked={ownKeys} onChange={setOwnKeys} label="People can use their own API keys" />
            </div>
          </div>
        )}
        {error && <div className="banner" role="alert">{error}</div>}
        <div className="row-flex wrap">
          <button type="submit" className="btn primary">Save budgets</button>
          <span className="hint" role="status">{msg}</span>
        </div>
      </form>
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

const SIGNUP: Record<SigninSettings["signup"], string> = {
  open: "Anyone who can open AI Chatbot Framework can create an account. List your company's email domains to limit sign-ups to your colleagues.",
  domains: "People with an email address at one of these domains can create an account. Everyone else needs an invite.",
  closed: "Sign-ups are turned off on this server (ACF_ALLOW_SIGNUP=false), so people join by invite only. The domains below apply once sign-ups are on.",
};

/** How people join: sign-up limited to the company's email domains, and whether invites can be emailed. */
export function SigninPage() {
  const [settings, setSettings] = useState<SigninSettings | null>(null);
  const [forbidden, setForbidden] = useState(false);
  const [domain, setDomain] = useState("");
  const [error, setError] = useState("");
  const [msg, setMsg] = useState("");
  useEffect(() => {
    api.get<SigninSettings>("/admin/signin").then(setSettings)
      .catch((e) => { if (e instanceof ApiError && e.status === 403) setForbidden(true); else setError(e.message); });
  }, []);
  const save = async (domains: string[], done: string) => {
    setError("");
    setMsg("");
    try {
      setSettings(await api.put<SigninSettings>("/admin/signin", { allowed_domains: domains }));
      setMsg(done);
      return true;
    } catch (e) {
      setError((e as Error).message);
      return false;
    }
  };
  const add = async (e: FormEvent) => {
    e.preventDefault();
    const d = domain.trim().toLowerCase().replace(/^@/, "");
    if (settings && (await save([...settings.allowed_domains, d], `Added ${d}.`))) setDomain("");
  };
  const lead = "How people join: by an invite from an admin, or by signing up with a company email address.";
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
            <p className="hint" data-testid="signup-mode">{SIGNUP[settings.signup]}</p>
            {settings.allowed_domains.length > 0 && (
              <ul className="domain-list" aria-label="Allowed email domains">
                {settings.allowed_domains.map((d) => (
                  <li key={d}>
                    <span className="mono">@{d}</span>
                    <button type="button" className="btn ghost" aria-label={`Remove ${d}`}
                      onClick={() => save(settings.allowed_domains.filter((x) => x !== d), `Removed ${d}.`)}>Remove</button>
                  </li>
                ))}
              </ul>
            )}
            <form className="field" onSubmit={add}>
              <label htmlFor="new-domain">Add an email domain</label>
              <div className="row-flex">
                <input id="new-domain" className="input domain" placeholder="example.com" value={domain} maxLength={253}
                  onChange={(e) => setDomain(e.target.value)} autoComplete="off" spellCheck={false} aria-describedby="domain-hint" />
                <button type="submit" className="btn" disabled={!domain.trim()}>Add</button>
              </div>
              <span className="hint" id="domain-hint">Exact domains only: example.com doesn't include eu.example.com. Invites work for any address.</span>
            </form>
          </section>
          <section className="card signin" aria-labelledby="invite-emails">
            <h2 id="invite-emails">Invite emails</h2>
            <p className="hint" data-testid="invite-emails">{settings.email
              ? "On. Admins can email an invite link from the server, or copy it instead."
              : "Off. Admins copy each invite link and send it themselves. To email invites, set ACF_SMTP_HOST and ACF_SMTP_FROM on the server."}</p>
          </section>
        </>
      )}
    </AdminFrame>
  );
}
