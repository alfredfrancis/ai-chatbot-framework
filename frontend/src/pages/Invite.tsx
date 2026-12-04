import { useEffect, useState, type FormEvent } from "react";
import { api, ApiError, type User } from "../api";
import { Lockup } from "../components/icons";

type Details = { kind: "invite" | "signup"; email: string; name: string | null; role: "member" | "admin"; expires_at: string; invited_by: string | null };
type State = { kind: "loading" } | { kind: "ready"; invite: Details } | { kind: "refused"; status: number; message: string };

const INVITE_HEADING: Record<number, string> = {
  404: "This invite link isn't valid",
  410: "This invite can't be used",
  429: "Too many tries",
};
const SIGNUP_HEADING: Record<number, string> = {
  404: "This link isn't valid",
  410: "This link can't be used",
  429: "Too many tries",
};

function hashToken() {
  const raw = window.location.hash.slice(1);
  try { return decodeURIComponent(raw); } catch { return raw; }
}

/** /invite#<token> or /confirm#<token>: accepts an invite (new name + password) or confirms a domain sign-up
 *  (with the password chosen at sign-up). The token stays in the fragment so it never reaches server logs. */
export default function InvitePage({ user, onDone, onSignOut }: { user: User | null; onDone: (u: User) => void; onSignOut: () => void }) {
  const isConfirm = window.location.pathname === "/confirm";
  const token = hashToken();
  const [state, setState] = useState<State>({ kind: "loading" });
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const refuse = (e: unknown) =>
    setState({ kind: "refused", status: e instanceof ApiError ? e.status : 0, message: (e as Error).message });
  useEffect(() => {
    if (user) return;
    if (!token) { setState({ kind: "refused", status: 404, message: "The link has no token in it. Open the whole link you were sent." }); return; }
    api.post<Details>("/invites/lookup", { token }).then((invite) => setState({ kind: "ready", invite })).catch(refuse);
  }, [token, user]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      onDone((await api.post<{ user: User }>("/invites/accept", { token, name, password })).user);
    } catch (err) {
      if (err instanceof ApiError && [404, 410, 429].includes(err.status)) refuse(err);
      else setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const signOut = async () => { await api.post("/auth/logout").catch(() => {}); onSignOut(); };
  const home = () => { window.location.assign("/"); };

  let body;
  if (user) {
    body = (
      <>
        <h1>You're signed in</h1>
        <p>You're signed in as {user.email}. To use this link, sign out first.</p>
        <button className="btn primary lg" type="button" onClick={signOut}>Sign out</button>
        <button className="btn ghost" type="button" onClick={home}>Back to your chats</button>
      </>
    );
  } else if (state.kind === "loading") {
    body = <p role="status">{isConfirm ? "Checking your confirmation link…" : "Checking your invite…"}</p>;
  } else if (state.kind === "refused") {
    const headings = isConfirm ? SIGNUP_HEADING : INVITE_HEADING;
    body = (
      <>
        <h1>{headings[state.status] ?? "Something went wrong"}</h1>
        <p role="alert">{state.message}</p>
        <button className="btn primary lg" type="button" onClick={home}>Go to sign in</button>
      </>
    );
  } else if (state.invite.kind === "signup") {
    const { invite } = state;
    return (
      <div className="auth">
        <form className="auth-card" onSubmit={submit}>
          <div className="brand-row"><Lockup size={32} /></div>
          <h1>Confirm your email</h1>
          <p>Enter the password you chose when you signed up to finish creating your account.</p>
          <div className="field">
            <label htmlFor="confirm-email">Email</label>
            <input id="confirm-email" className="input" type="email" value={invite.email} readOnly autoComplete="username" />
          </div>
          <div className="field">
            <label htmlFor="password">Password</label>
            <input id="password" className="input" type="password" required minLength={8} maxLength={200} value={password}
              onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" />
          </div>
          {error && <div className="banner" role="alert">{error}</div>}
          <button className="btn primary lg" type="submit" disabled={busy}>Confirm and create account</button>
        </form>
      </div>
    );
  } else {
    const { invite } = state;
    return (
      <div className="auth">
        <form className="auth-card" onSubmit={submit}>
          <div className="brand-row"><Lockup size={32} /></div>
          <h1>Join AI Chatbot Framework</h1>
          <p>
            {invite.invited_by ? `${invite.invited_by} invited you` : "You're invited"}
            {invite.role === "admin" ? " as an admin" : ""}. Choose your name and a password to finish.
          </p>
          <div className="field">
            <label htmlFor="invite-email">Email</label>
            <input id="invite-email" className="input" type="email" value={invite.email} readOnly autoComplete="username" aria-describedby="invite-email-hint" />
            <span className="hint" id="invite-email-hint">The invite is for this address.</span>
          </div>
          <div className="field">
            <label htmlFor="name">Name</label>
            <input id="name" className="input" value={name} maxLength={200} onChange={(e) => setName(e.target.value)} autoComplete="name" />
          </div>
          <div className="field">
            <label htmlFor="password">Password</label>
            <input id="password" className="input" type="password" required minLength={8} maxLength={200} value={password}
              onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" />
            <span className="hint">At least 8 characters.</span>
          </div>
          {error && <div className="banner" role="alert">{error}</div>}
          <button className="btn primary lg" type="submit" disabled={busy}>Create account</button>
        </form>
      </div>
    );
  }
  return (
    <div className="auth">
      <div className="auth-card">
        <div className="brand-row"><Lockup size={32} /></div>
        {body}
      </div>
    </div>
  );
}
