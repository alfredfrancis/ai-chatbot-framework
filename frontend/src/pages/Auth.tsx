import { useEffect, useState, type FormEvent } from "react";
import { api, type SignupMode, type SsoPublic, type User } from "../api";
import { Lockup } from "../components/icons";

export default function AuthPage({ onAuthed }: { onAuthed: (u: User) => void }) {
  const [mode, setMode] = useState<"login" | "signup">("login");
  const [signupAllowed, setSignupAllowed] = useState(true);
  const [domains, setDomains] = useState<string[]>([]);
  const [sso, setSso] = useState<SsoPublic>({ enabled: false, name: "SSO", only: false });
  const [showPasswordLogin, setShowPasswordLogin] = useState(false);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [confirmEmail, setConfirmEmail] = useState("");
  const [error, setError] = useState(() => {
    const p = new URLSearchParams(window.location.search);
    const err = p.get("sso_error") ?? "";
    if (err) window.history.replaceState(null, "", window.location.pathname);
    return err;
  });
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.get<{ signup_allowed: boolean; has_users: boolean; signup: SignupMode; allowed_domains: string[]; sso?: SsoPublic }>("/auth/config").then((c) => {
      setSignupAllowed(c.signup_allowed);
      setDomains(c.signup === "domains" ? c.allowed_domains : []);
      if (c.sso) setSso(c.sso);
      if (!c.has_users) setMode("signup");
    });
  }, []);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      const body = mode === "signup" ? { email, password, name } : { email, password };
      const r = await api.post<{ user?: User; confirm?: { email: string } }>(`/auth/${mode}`, body);
      if (r.confirm) setConfirmEmail(r.confirm.email);
      else if (r.user) onAuthed(r.user);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  if (confirmEmail) {
    return (
      <div className="auth">
        <div className="auth-card">
          <div className="brand-row"><Lockup size={32} /></div>
          <h1>Check your email</h1>
          <p role="status">
            We sent a confirmation link to <strong>{confirmEmail}</strong>. Open it and enter the password you chose to finish creating your account.
          </p>
          <button type="button" className="btn primary lg" onClick={() => { setConfirmEmail(""); setMode("login"); setPassword(""); }}>
            Back to sign in
          </button>
        </div>
      </div>
    );
  }

  const ssoOnly = sso.enabled && sso.only;
  const showForm = !ssoOnly || showPasswordLogin;

  return (
    <div className="auth">
      <form className="auth-card" onSubmit={submit}>
        <div className="brand-row"><Lockup size={32} /></div>
        <h1>{mode === "signup" ? "Create your account" : "Welcome back"}</h1>
        <p>{mode === "signup" ? "Your own agent, with a private computer, your files and your skills." : "Sign in to continue."}</p>
        {sso.enabled && mode === "login" && (
          <a className={`btn ${ssoOnly ? "primary " : ""}lg`} href="/api/auth/sso/start">
            Sign in with {sso.name || "SSO"}
          </a>
        )}
        {sso.enabled && mode === "login" && showForm && !ssoOnly && (
          <div className="auth-sep" aria-hidden="true"><span>or</span></div>
        )}
        {showForm && (
          <>
            {mode === "signup" && (
              <div className="field">
                <label htmlFor="name">Name</label>
                <input id="name" className="input" value={name} onChange={(e) => setName(e.target.value)} autoComplete="name" />
              </div>
            )}
            <div className="field">
              <label htmlFor="email">Email</label>
              <input id="email" className="input" type="email" required value={email}
                onChange={(e) => setEmail(e.target.value)} autoComplete="email" aria-describedby={mode === "signup" && domains.length ? "email-hint" : undefined} />
              {mode === "signup" && domains.length > 0 && (
                <span className="hint" id="email-hint">Use your email address at {domains.join(" or ")}.</span>
              )}
            </div>
            <div className="field">
              <label htmlFor="password">Password</label>
              <input id="password" className="input" type="password" required minLength={8} value={password}
                onChange={(e) => setPassword(e.target.value)}
                autoComplete={mode === "signup" ? "new-password" : "current-password"} />
              {mode === "signup" && <span className="hint">At least 8 characters.</span>}
            </div>
          </>
        )}
        {error && <div className="banner" role="alert">{error}</div>}
        {showForm && (
          <button className="btn primary lg" type="submit" disabled={busy}>
            {mode === "signup" ? "Create account" : "Sign in"}
          </button>
        )}
        {ssoOnly && !showPasswordLogin && (
          <button type="button" className="btn ghost" onClick={() => { setShowPasswordLogin(true); setError(""); }}>
            Owner sign-in with password
          </button>
        )}
        {!ssoOnly && !signupAllowed && <p className="hint">New here? Ask an admin for an invite link.</p>}
        {!ssoOnly && signupAllowed && (
          <button type="button" className="btn ghost" onClick={() => { setMode(mode === "login" ? "signup" : "login"); setError(""); }}>
            {mode === "login" ? "New here? Create an account" : "Already have an account? Sign in"}
          </button>
        )}
      </form>
    </div>
  );
}

/** After an admin reset the password: the person chooses a new one before anything else. */
export function ChangePasswordPage({ user, onDone, onSignOut }: { user: User; onDone: (u: User) => void; onSignOut: () => void }) {
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (password !== again) { setError("The two passwords don't match"); return; }
    setError("");
    setBusy(true);
    try {
      onDone((await api.post<{ user: User }>("/auth/password", { new_password: password })).user);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const signOut = async () => { await api.post("/auth/logout").catch(() => {}); onSignOut(); };

  return (
    <div className="auth">
      <form className="auth-card" onSubmit={submit}>
        <div className="brand-row"><Lockup size={32} /></div>
        <h1>Choose a new password</h1>
        <p>An admin reset the password for {user.email}. Choose a new one to continue.</p>
        <div className="field">
          <label htmlFor="new-password">New password</label>
          <input id="new-password" className="input" type="password" required minLength={8} maxLength={200} value={password}
            onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" />
          <span className="hint">At least 8 characters.</span>
        </div>
        <div className="field">
          <label htmlFor="new-password-again">New password again</label>
          <input id="new-password-again" className="input" type="password" required minLength={8} maxLength={200} value={again}
            onChange={(e) => setAgain(e.target.value)} autoComplete="new-password" />
        </div>
        {error && <div className="banner" role="alert">{error}</div>}
        <button className="btn primary lg" type="submit" disabled={busy}>Save and continue</button>
        <button type="button" className="btn ghost" onClick={signOut}>Sign out</button>
      </form>
    </div>
  );
}
