import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type ReactNode } from "react";
import { BrowserRouter, Link, Navigate, NavLink, Outlet, Route, Routes, useLocation, useNavigate, useParams } from "react-router-dom";
import { acp } from "./acp";
import { useNewVersion } from "./newVersion";
import { api, ApiError, atLeast, type AppNotification, type AppSummary, type Budget, type ChatSummary, type Project, type User } from "./api";
import { Dialog } from "./components/Dialog";
import {
  AppIcon, IconApp, IconBell, IconChat, IconChevron, IconClock, IconDrawer, IconGear, IconLogout, IconMenu, IconMore, IconPeople, IconPlug, IconPlus, IconProject, IconSearch, IconSpark, Keys, Lockup,
} from "./components/icons";
import AppPage from "./pages/AppView";
import AppsPage, { CREATE_APP_PROMPT } from "./pages/Apps";
import { AdminLogPage, BudgetsPage, PeoplePage, SigninPage, UsagePage } from "./pages/Admin";
import AuthPage, { ChangePasswordPage } from "./pages/Auth";
import InvitePage from "./pages/Invite";
import ChatPage from "./pages/Chat";
import ConnectionsPage from "./pages/Connections";
import FilesPage from "./pages/Files";
import OAuthCallback from "./pages/OAuthCallback";
import ProjectPage from "./pages/Project";
import ProjectsPage from "./pages/Projects";
import { AccountPage, ComputerPage, ExternalAppsPage, ModelsPage, SettingsHome, SettingsLayout, UsageBudgetPage } from "./pages/Settings";
import SkillsPage from "./pages/Skills";
import TasksPage from "./pages/Tasks";

type Counts = { files: number; skills: number; tasks: number; connections: number };
type AppCtx = {
  user: User; chats: ChatSummary[]; apps: AppSummary[]; projects: Project[]; counts: Counts; refresh: () => void; openNav: () => void; openCommands: () => void;
  /** The user's monthly budget (null until known); refresh() reads it again. */
  budget: Budget | null;
  notifications: AppNotification[];
  unreadNotifications: number;
  signOut: () => void;
};
const Ctx = createContext<AppCtx | null>(null);
export const useApp = () => useContext(Ctx)!;

const GO = [
  { key: "c", to: "/", label: "Chats", icon: <IconChat /> },
  { key: "p", to: "/projects", label: "Projects", icon: <IconProject /> },
  { key: "f", to: "/files", label: "Files", icon: <IconDrawer /> },
  { key: "s", to: "/skills", label: "Skills", icon: <IconSpark /> },
  { key: "t", to: "/tasks", label: "Tasks", icon: <IconClock /> },
  { key: "k", to: "/connections", label: "Connections", icon: <IconPlug /> },
  { key: ",", to: "/settings", label: "Settings", icon: <IconGear /> },
];
/** Admins and owners also go to the workspace's settings (G then A). */
const ADMIN_GO = { key: "a", to: "/settings/workspace/people", label: "Admin", icon: <IconPeople /> };

/** The account row at the foot of the sidebar: a menu with Settings, Admin (for admins) and Sign out. */
function AccountMenu({ user, admin, sandbox }: { user: User; admin: boolean; sandbox: string }) {
  const { signOut } = useApp();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const name = user.name || user.email;
  useEffect(() => {
    if (!open) return;
    list.current?.querySelector<HTMLElement>("[role=menuitem]")?.focus();
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    const onDown = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("keydown", onKey);
    document.addEventListener("mousedown", onDown);
    return () => { document.removeEventListener("keydown", onKey); document.removeEventListener("mousedown", onDown); };
  }, [open]);
  const go = (to: string) => { setOpen(false); navigate(to); };
  const move = (e: ReactKeyboardEvent) => {
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    e.preventDefault();
    const items = [...(list.current?.querySelectorAll<HTMLElement>("[role=menuitem]") ?? [])];
    const at = items.indexOf(document.activeElement as HTMLElement);
    items[(at + (e.key === "ArrowDown" ? 1 : items.length - 1)) % items.length]?.focus();
  };
  return (
    <div className="menu account-menu" ref={box}>
      <button type="button" className={`account-btn${open ? " on" : ""}`} aria-label={[name, sandbox && (SANDBOX_LABEL[sandbox] ?? `Sandbox ${sandbox}`), "account menu"].filter(Boolean).join(", ")} aria-haspopup="menu" aria-expanded={open}
        onClick={() => setOpen(!open)}>
        <span className="avatar initial" data-initial={name[0]} aria-hidden="true" />
        <span className="who">
          <span className="name">{name}</span>{" "}
          {sandbox && <span className="status" data-testid="sandbox-status">
            {LIVE.includes(sandbox) && <span className="live-dot" aria-hidden="true" />}{SANDBOX_LABEL[sandbox] ?? `Sandbox ${sandbox}`}
          </span>}
        </span>
        <IconChevron />
      </button>
      {open && (
        <>
          <div className="menu-scrim" aria-hidden="true" onClick={() => setOpen(false)} />
          <div className="menu-pop" role="menu" aria-label="Account" ref={list} onKeyDown={move}>
            <span className="grip" aria-hidden="true" />
            <div className="menu-head"><span className="name">{name}</span><span className="meta">{user.email}</span></div>
            <button type="button" role="menuitem" className="menu-item" onClick={() => go("/settings")}><IconGear />Settings<Keys keys={["G", ","]} /></button>
            {admin && <button type="button" role="menuitem" className="menu-item" onClick={() => go(ADMIN_GO.to)}><IconPeople />Admin<Keys keys={["G", "A"]} /></button>}
            <div className="menu-sep" role="separator" />
            <button type="button" role="menuitem" className="menu-item" onClick={() => { setOpen(false); signOut(); }}><IconLogout />Sign out</button>
          </div>
        </>
      )}
    </div>
  );
}

/** Top bar: breadcrumb on the left, actions on the right, menu button on phones.
 *  `phoneOnly` pages carry their title in a PageHeader instead, so the bar only shows on phones (for the menu button). */
export function Topbar({ crumb, crumbTo, title, children, phoneOnly = false }: {
  crumb?: string; crumbTo?: string; title: string; children?: ReactNode; phoneOnly?: boolean;
}) {
  const { openNav } = useApp();
  return (
    <header className={`topbar${phoneOnly ? " phone-only" : ""}`}>
      <button className="btn ghost icon menu-btn" aria-label="Open menu" onClick={openNav}><IconMenu /></button>
      {crumb && <>{crumbTo ? <Link className="crumb" to={crumbTo}>{crumb}</Link> : <span className="crumb">{crumb}</span>}<span className="crumb">/</span></>}
      <span className="here">{title}</span>
      {children && <span className="actions">{children}</span>}
    </header>
  );
}

/** A page's header: its title and one line on what it is for, with the page's one action on the right. */
export function PageHeader({ title, lead, children, id }: { title: string; lead: ReactNode; children?: ReactNode; id?: string }) {
  return (
    <header className="page-head">
      <div className="text"><h1 id={id}>{title}</h1><p className="lead">{lead}</p></div>
      {children && <div className="actions">{children}</div>}
    </header>
  );
}

const LIVE = ["ready", "running"];
const SANDBOX_LABEL: Record<string, string> = { ready: "Computer ready", running: "Computer ready", missing: "Computer starts on first use", exited: "Computer asleep" };

type Command = { id: string; group: string; label: string; icon: ReactNode; keys?: string[]; run: () => void };

function CommandMenu({ commands, onClose }: { commands: Command[]; onClose: () => void }) {
  const [q, setQ] = useState("");
  const [sel, setSel] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const shown = useMemo(() => commands.filter((c) => c.label.toLowerCase().includes(q.trim().toLowerCase())), [commands, q]);
  useEffect(() => { input.current?.focus(); }, []);
  useEffect(() => setSel(0), [q]);
  const run = (c?: Command) => { if (!c) return; onClose(); c.run(); };
  const groups = [...new Set(shown.map((c) => c.group))];
  return (
    <div className="cmd-wrap" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="cmd" role="dialog" aria-label="Command menu">
        <div className="q">
          <IconSearch />
          <input ref={input} value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search commands" placeholder="Search or run a command…"
            role="combobox" aria-expanded="true" aria-controls="cmd-results"
            onKeyDown={(e) => {
              if (e.key === "ArrowDown") { e.preventDefault(); setSel((s) => Math.min(s + 1, shown.length - 1)); }
              else if (e.key === "ArrowUp") { e.preventDefault(); setSel((s) => Math.max(s - 1, 0)); }
              else if (e.key === "Enter") { e.preventDefault(); run(shown[sel]); }
              else if (e.key === "Escape") { e.preventDefault(); onClose(); }
            }} />
          <span className="kbd">Esc</span>
        </div>
        <div className="results" id="cmd-results" role="listbox" aria-label="Commands">
          {shown.length === 0 && <div className="none">Nothing matches “{q}”.</div>}
          {groups.map((g) => (
            <div key={g}>
              <div className="group-label">{g}</div>
              {shown.filter((c) => c.group === g).map((c) => {
                const i = shown.indexOf(c);
                return (
                  <button key={c.id} className="item" role="option" aria-selected={i === sel} onMouseMove={() => setSel(i)} onClick={() => run(c)}>
                    {c.icon}<span className="label">{c.label}</span>{c.keys && <Keys keys={c.keys} />}
                  </button>
                );
              })}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

const typing = (t: EventTarget | null) =>
  t instanceof HTMLElement && (t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName));

const whenShort = (iso: string) => new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });

function Shell({ user, onSignOut }: { user: User; onSignOut: () => void }) {
  const [chats, setChats] = useState<ChatSummary[]>([]);
  const [apps, setApps] = useState<AppSummary[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);
  const [counts, setCounts] = useState<Counts>({ files: 0, skills: 0, tasks: 0, connections: 0 });
  const [sandbox, setSandbox] = useState<string>("");
  const [budget, setBudget] = useState<Budget | null>(null);
  const [notifications, setNotifications] = useState<AppNotification[]>([]);
  const [unreadNotifications, setUnreadNotifications] = useState(0);
  const [notifOpen, setNotifOpen] = useState(false);
  const [navOpen, setNavOpen] = useState(false);
  const [cmdOpen, setCmdOpen] = useState(false);
  const location = useLocation();
  const navigate = useNavigate();
  const admin = atLeast(user.role, "admin");
  const go = useMemo(() => (admin ? [...GO, ADMIN_GO] : GO), [admin]);

  const refresh = useCallback(() => {
    api.get<ChatSummary[]>("/chats").then(setChats).catch(() => {});
    api.get<AppSummary[]>("/apps").then(setApps).catch(() => {});
    api.get<Project[]>("/projects").then(setProjects).catch(() => {});
    api.get<{ state: string }>("/sandbox").then((r) => setSandbox(r.state)).catch(() => {});
    api.get<Budget>("/budget/me").then(setBudget).catch(() => {});
    api.get<{ notifications: AppNotification[]; unread: number }>("/notifications").then((r) => {
      setNotifications(r.notifications);
      setUnreadNotifications(r.unread);
    }).catch(() => {});
    Promise.all([
      api.get<{ entries: unknown[] }>("/files").then((r) => r.entries.length).catch(() => 0),
      api.get<unknown[]>("/skills").then((r) => r.length).catch(() => 0),
      api.get<unknown[]>("/tasks").then((r) => r.length).catch(() => 0),
      api.get<{ config: string }>("/mcp/config").then((r) => {
        try { return Object.keys(JSON.parse(r.config).mcpServers ?? {}).length; } catch { return 0; }
      }).catch(() => 0),
    ]).then(([files, skills, tasks, connections]) => setCounts({ files, skills, tasks, connections }));
  }, []);
  useEffect(refresh, [refresh]);
  useEffect(() => { setNavOpen(false); }, [location.pathname]);

  // Keyboard: ⌘K / Ctrl+K command menu, Esc closes drawer, C new chat, G then a letter to go somewhere.
  // A pending G outlives the listener: it is added again on every navigation (navigate changes with the location),
  // which can land between the two keys.
  const pendingG = useRef(0);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); setCmdOpen((o) => !o); return; }
      if (e.key === "Escape" && navOpen && !cmdOpen && !notifOpen) { e.preventDefault(); setNavOpen(false); return; }
      if (cmdOpen || typing(e.target) || e.metaKey || e.ctrlKey || e.altKey) return;
      const k = e.key.toLowerCase();
      if (pendingG.current && Date.now() - pendingG.current < 1200) {
        pendingG.current = 0;
        const dest = go.find((g) => g.key === k);
        if (dest) { e.preventDefault(); navigate(dest.to); }
        return;
      }
      if (k === "g") { pendingG.current = Date.now(); return; }
      if (k === "c") { e.preventDefault(); navigate("/"); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [cmdOpen, navOpen, notifOpen, navigate, go]);

  const newVersion = useNewVersion();
  // Signing back in starts at home, wherever the person signed out from.
  const signOut = async () => { await api.post("/auth/logout").catch(() => {}); acp.close(); navigate("/", { replace: true }); onSignOut(); };

  const commands: Command[] = [
    { id: "new-chat", group: "Actions", label: "New chat", icon: <IconPlus />, keys: ["C"], run: () => navigate("/") },
    { id: "new-project", group: "Actions", label: "New project", icon: <IconProject />, run: () => navigate("/projects?new=1") },
    { id: "new-task", group: "Actions", label: "New task", icon: <IconClock />, run: () => navigate("/tasks?new=1") },
    { id: "upload-skill", group: "Actions", label: "Upload a skill", icon: <IconSpark />, run: () => navigate("/skills") },
    { id: "sign-out", group: "Actions", label: "Sign out", icon: <IconLogout />, run: signOut },
    ...go.map((g) => ({ id: `go-${g.key}`, group: "Go to", label: g.label, icon: g.icon, keys: ["G", g.key.toUpperCase()], run: () => navigate(g.to) })),
    { id: "create-app", group: "Actions", label: "Create an app", icon: <IconApp />, run: () => navigate("/", { state: { draft: CREATE_APP_PROMPT } }) },
    { id: "all-apps", group: "Your apps", label: "See all apps", icon: <IconApp />, run: () => navigate("/apps") },
    ...apps.map((a) => ({ id: `app-${a.id}`, group: "Your apps", label: a.title, icon: <AppIcon name={a.icon} />, run: () => navigate(`/apps/${a.id}`) })),
    ...projects.map((p) => ({ id: `project-${p.id}`, group: "Projects", label: p.name, icon: <IconProject />, run: () => navigate(`/projects/${p.id}`) })),
    ...chats.slice(0, 8).map((c) => ({ id: `chat-${c.id}`, group: "Recent chats", label: c.title, icon: <IconChat />, run: () => navigate(`/c/${c.id}`) })),
  ];

  // Counts only when there is something to count: a row of zeros reads like errors.
  const nav = (to: string, label: string, icon: ReactNode, count: number) => (
    <NavLink to={to} className={({ isActive }) => `nav${isActive ? " active" : ""}`}>
      {icon}{label}{count > 0 && <span className="right">{count}</span>}
    </NavLink>
  );
  const onChat = location.pathname === "/" || location.pathname.startsWith("/c/");

  const markRead = async (id?: number) => {
    const r = await api.post<{ notifications: AppNotification[]; unread: number }>("/notifications/read", id ? { id } : {}).catch(() => null);
    if (r) { setNotifications(r.notifications); setUnreadNotifications(r.unread); }
  };

  return (
    <Ctx.Provider value={{ user, chats, apps, projects, counts, budget, notifications, unreadNotifications, refresh, openNav: () => setNavOpen(true), openCommands: () => setCmdOpen(true), signOut }}>
      <div className="shell">
        {navOpen && <div className="scrim" onClick={() => setNavOpen(false)} />}
        <nav className={`sidebar${navOpen ? " open" : ""}`} aria-label="Main">
          <Link to="/" className="brand-row" aria-label="AI Chatbot Framework home"><Lockup /></Link>
          <button className="search-btn" aria-label="Search or run a command" aria-keyshortcuts="Meta+K" onClick={() => setCmdOpen(true)}>
            <IconSearch /><span>Search</span><Keys keys={["⌘", "K"]} />
          </button>
          <Link to="/" className="btn new-chat"><IconPlus />New chat<span className="kbd">C</span></Link>
          <NavLink to="/" end className={() => `nav${onChat ? " active" : ""}`}><IconChat />Chats</NavLink>
          {nav("/projects", "Projects", <IconProject />, projects.length)}
          {nav("/files", "Files", <IconDrawer />, counts.files)}
          {nav("/skills", "Skills", <IconSpark />, counts.skills)}
          {nav("/tasks", "Tasks", <IconClock />, counts.tasks)}
          {nav("/connections", "Connections", <IconPlug />, counts.connections)}
          {apps.length > 0 && (
            <div className="apps-nav" role="group" aria-labelledby="apps-nav-label">
              <div className="section-label" id="apps-nav-label">Your apps</div>
              {apps.slice(0, 3).map((a) => (
                <NavLink key={a.id} to={`/apps/${a.id}`} title={a.description || a.title} className={({ isActive }) => `nav${isActive ? " active" : ""}`}>
                  <AppIcon name={a.icon} /><span className="nav-label">{a.title}</span>
                </NavLink>
              ))}
              <NavLink to="/apps" end className={({ isActive }) => `nav${isActive ? " active" : ""}`}>
                <IconMore /><span className="nav-label">See all apps</span><span className="right">{apps.length}</span>
              </NavLink>
            </div>
          )}
          <div className="recents">
            {chats.length > 0 && <div className="section-label">Recent</div>}
            {chats.slice(0, 40).map((c) => (
              <NavLink key={c.id} to={`/c/${c.id}`} title={c.title} className={({ isActive }) => `recent${isActive ? " active" : ""}`}>{c.title}</NavLink>
            ))}
          </div>
          <div className="me">
            <AccountMenu user={user} admin={admin} sandbox={sandbox} />
            <button type="button" className="btn ghost icon notif-btn" aria-label={unreadNotifications ? `Notifications (${unreadNotifications} unread)` : "Notifications"}
              title="Notifications" onClick={() => setNotifOpen(true)}>
              <IconBell />{unreadNotifications > 0 && <span className="notif-count">{unreadNotifications}</span>}
            </button>
          </div>
        </nav>
        <div className="main">
          {newVersion && (
            <div className="update-bar" role="status">
              <span>A new version is ready.</span>
              <button type="button" className="btn" onClick={() => window.location.reload()}>Reload</button>
            </div>
          )}
          <Outlet />
        </div>
        {cmdOpen && <CommandMenu commands={commands} onClose={() => setCmdOpen(false)} />}
        {notifOpen && (
          <Dialog title="Notifications" onClose={() => setNotifOpen(false)} actions={<>
            {unreadNotifications > 0 && <button type="button" className="btn" onClick={() => markRead()}>Mark all read</button>}
            <button type="button" className="btn primary" onClick={() => setNotifOpen(false)} data-autofocus>Done</button>
          </>}>
            {notifications.length === 0 ? (
              <p className="hint">No notifications yet.</p>
            ) : (
              <div className="list">
                {notifications.map((n) => (
                  <button key={n.id} type="button" className={`lrow notif-item${n.read_at ? "" : " unread"}`}
                    onClick={() => { if (!n.read_at) markRead(n.id); setNotifOpen(false); if (n.link) navigate(n.link); }}>
                    {!n.read_at && <span className="notif-dot" aria-hidden="true" />}
                    <span className="grow">
                      <span className="title">{n.title}</span>
                      {n.body && <span className="meta">{n.body}</span>}
                    </span>
                    {n.created_at && <span className="side"><span className="when">{whenShort(n.created_at)}</span></span>}
                  </button>
                ))}
              </div>
            )}
          </Dialog>
        )}
      </div>
    </Ctx.Provider>
  );
}

function AdminRedirect() {
  const { page } = useParams();
  return <Navigate to={`/settings/workspace/${page}`} replace />;
}

/** The installed app opened without a network (the service worker serves the page, the API can't answer). */
function Offline({ onRetry }: { onRetry: () => void }) {
  return (
    <div className="auth">
      <div className="auth-card">
        <div className="brand-row"><Lockup size={32} /></div>
        <h1>You're offline</h1>
        <p>Reconnect to the internet, then try again.</p>
        <button className="btn primary lg" type="button" onClick={onRetry}>Try again</button>
      </div>
    </div>
  );
}

export default function App() {
  // undefined: loading; null: signed out; "offline": the server couldn't be reached at all.
  const [user, setUser] = useState<User | null | "offline" | undefined>(undefined);
  // An invite or confirmation link (/invite#token, /confirm#token) shows its own page, signed in or not.
  const [invite, setInvite] = useState(() => window.location.pathname === "/invite" || window.location.pathname === "/confirm");
  const load = useCallback(() => {
    api.get<{ user: User }>("/auth/me").then((r) => setUser(r.user))
      .catch((e) => setUser(e instanceof ApiError ? null : "offline"));
  }, []);
  useEffect(load, [load]);
  if (user === undefined) return null;
  if (user === "offline") return <Offline onRetry={() => { setUser(undefined); load(); }} />;
  if (invite) {
    const joined = (u: User) => { window.history.replaceState(null, "", "/"); setInvite(false); setUser(u); };
    return <InvitePage user={user} onDone={joined} onSignOut={() => setUser(null)} />;
  }
  if (user?.must_change_password) return <ChangePasswordPage user={user} onDone={setUser} onSignOut={() => setUser(null)} />;
  return (
    <BrowserRouter>
      <Routes>
        {user === null ? (
          <Route path="*" element={<AuthPage onAuthed={setUser} />} />
        ) : (
          <>
            <Route path="/oauth/callback" element={<OAuthCallback />} />
            <Route element={<Shell user={user} onSignOut={() => setUser(null)} />}>
              <Route path="/" element={<ChatPage />} />
              <Route path="/c/:id" element={<ChatPage />} />
              <Route path="/apps" element={<AppsPage />} />
              <Route path="/apps/:id" element={<AppPage />} />
              <Route path="/projects" element={<ProjectsPage />} />
              <Route path="/projects/:id" element={<ProjectPage />} />
              <Route path="/files" element={<FilesPage />} />
              <Route path="/skills" element={<SkillsPage />} />
              <Route path="/tasks" element={<TasksPage />} />
              <Route path="/connections" element={<ConnectionsPage />} />
              <Route path="/settings" element={<SettingsLayout />}>
                <Route index element={<SettingsHome />} />
                <Route path="account" element={<AccountPage />} />
                <Route path="usage" element={<UsageBudgetPage />} />
                <Route path="models" element={<ModelsPage />} />
                <Route path="computer" element={<ComputerPage />} />
                <Route path="external-apps" element={<ExternalAppsPage />} />
                <Route path="workspace" element={<Navigate to="/settings/workspace/people" replace />} />
                <Route path="workspace/people" element={<PeoplePage />} />
                <Route path="workspace/budgets" element={<BudgetsPage />} />
                <Route path="workspace/usage" element={<UsagePage />} />
                <Route path="workspace/sign-in" element={<SigninPage />} />
                <Route path="workspace/log" element={<AdminLogPage />} />
              </Route>
              {/* The admin area moved into Settings; old links and bookmarks still land. */}
              <Route path="/admin" element={<Navigate to="/settings/workspace/people" replace />} />
              <Route path="/admin/:page" element={<AdminRedirect />} />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Route>
          </>
        )}
      </Routes>
    </BrowserRouter>
  );
}
