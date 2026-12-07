import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { type Attachment, type ConfigOption } from "../acp";
import { api, homeApi, type Home as HomeData, type HomeAgentItem, type HomeEvent, type HomeMessage } from "../api";
import { Topbar, useApp } from "../App";
import { BudgetNote } from "../components/BudgetNote";
import { IconX, Keys, Mark } from "../components/icons";
import { Composer, TRY, type Choice } from "./Chat";

const GAP_RE = /\[([A-Za-z][A-Za-z0-9 _-]{1,30})\](?!\()/g;

function findGaps(text: string): string[] {
  const seen: string[] = [];
  for (const m of text.matchAll(GAP_RE)) {
    const name = m[1].trim();
    if (name && !seen.includes(name)) seen.push(name);
  }
  return seen;
}

function gapLabel(initialGaps: string[], draft: string): string | null {
  const live = findGaps(draft);
  if (live.length === 0) return null;
  const g = (live.length === 1 ? live[0] : initialGaps[0] ?? live[0]).toLowerCase();
  if (live.length > 1 || g === "gap" || g === "input" || g === "your input") return "Needs your input";
  if (g.startsWith("your ") || g.startsWith("the ")) return `Needs ${g}`;
  const article = /^[aeiou]/.test(g) ? "an" : "a";
  return `Needs ${article} ${g}`;
}

function greeting(name: string) {
  const h = new Date().getHours();
  const part = h < 5 ? "Good evening" : h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
  return `${part}, ${name}.`;
}

function formatDateHeading() {
  return new Date().toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" });
}

function initials(name: string) {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "?";
  if (parts.length === 1) return parts[0][0].toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

function formatAge(iso: string | null | undefined) {
  if (!iso) return "";
  const ms = Date.now() - new Date(iso).getTime();
  if (!Number.isFinite(ms) || ms < 0) return "just now";
  const mins = Math.floor(ms / 60_000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins} min ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs} hr ago`;
  return `${Math.floor(hrs / 24)} d ago`;
}

function formatTime(iso: string) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function formatCountdown(ev: HomeEvent) {
  if (ev.tomorrow) return `Tomorrow · ${formatTime(ev.starts_at)}`;
  const start = new Date(ev.starts_at).getTime();
  const diffMin = Math.round((start - Date.now()) / 60_000);
  if (diffMin <= 0) return "Now";
  if (diffMin < 60) return `In ${diffMin} min`;
  const hrs = Math.floor(diffMin / 60);
  const rem = diffMin % 60;
  return rem >= 10 ? `In ${hrs} hr ${rem} min` : `In ${hrs} hr`;
}

const choiceOf = (options: ConfigOption[]): Choice => Object.fromEntries(options.map((o) => [o.id, o.currentValue]));
const browserTz = () => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

export default function Home({
  onStart,
  draft = "",
  notice,
}: {
  onStart: (t: string, files: Attachment[], choice: Choice) => void;
  draft?: string;
  notice?: string;
}) {
  const { user, refresh: refreshShell } = useApp();
  const navigate = useNavigate();
  const pageRef = useRef<HTMLDivElement>(null);
  const waitingRef = useRef<HTMLElement>(null);

  // Composer model/effort options
  const [options, setOptions] = useState<ConfigOption[] | undefined>();
  const choice = useRef<Choice>({});
  const fetchOptions = () => {
    const asked = choice.current;
    api.get<{ configOptions: ConfigOption[] }>(`/models?${new URLSearchParams(asked)}`)
      .then((r) => {
        if (choice.current === asked) {
          setOptions(r.configOptions);
          choice.current = choiceOf(r.configOptions);
        }
      })
      .catch(() => {});
  };
  useEffect(() => { fetchOptions(); }, []); // eslint-disable-line
  const pick = (id: string, value: string) => {
    const next = { ...choice.current, [id]: value };
    if (id === "model") delete next.effort;
    choice.current = next;
    setOptions((o) => o?.map((x) => (x.id in next ? { ...x, currentValue: next[x.id] } : x)));
    fetchOptions();
  };

  // Home data state
  const [home, setHome] = useState<HomeData | null>(null);
  const [openId, setOpenId] = useState<number | null>(null);
  const [drafts, setDrafts] = useState<Record<number, string>>({});
  const [busyId, setBusyId] = useState<number | null>(null);
  const [itemErrors, setItemErrors] = useState<Record<string, string>>({});
  const autoTriggered = useRef(false);

  const loadHome = useCallback(async (allowAutoRefresh = false) => {
    const tz = browserTz();
    try {
      const data = await homeApi.get(tz);
      setHome(data);
      setOpenId((prev) => {
        const openMsgs = data.messages.filter((m) => m.status === "open");
        if (prev !== null && openMsgs.some((m) => m.id === prev)) return prev;
        return openMsgs[0]?.id ?? null;
      });
      if (allowAutoRefresh && data.state.stale && !autoTriggered.current) {
        autoTriggered.current = true;
        homeApi.refresh(tz).then((r) => {
          setHome((cur) => (cur ? { ...cur, state: r.state } : cur));
        }).catch(() => {});
      }
    } catch {
      // keep previous home state on transient failure
    }
  }, []);

  useEffect(() => { loadHome(true); }, [loadHome]);

  // Scroll to top when navigated with a prefilled composer draft
  useEffect(() => {
    if (draft && pageRef.current) pageRef.current.scrollTo({ top: 0 });
  }, [draft]);

  const isRunning = home?.state.status === "running";
  const hasSending = !!home?.messages.some((m) => m.status === "sending");

  useEffect(() => {
    if (!isRunning && !hasSending) return;
    const ms = hasSending ? 1500 : 4000;
    const timer = window.setInterval(() => { loadHome(false); }, ms);
    return () => window.clearInterval(timer);
  }, [isRunning, hasSending, loadHome]);

  const checkNow = async () => {
    if (isRunning) return;
    const tz = browserTz();
    try {
      const r = await homeApi.refresh(tz);
      setHome((cur) => (cur ? { ...cur, state: r.state } : cur));
    } catch {
      // ignored
    }
  };

  const sendMessage = async (m: HomeMessage) => {
    const text = drafts[m.id] ?? m.draft;
    if (findGaps(text).length > 0 || busyId === m.id) return;
    setBusyId(m.id);
    setItemErrors((e) => ({ ...e, [`msg:${m.id}`]: "" }));
    try {
      const res = await homeApi.send(m.id, text);
      refreshShell();
      setHome((cur) => {
        if (!cur) return cur;
        const nextMsgs = cur.messages.map((x) => (x.id === m.id ? { ...x, status: "sending" as const, chat_id: res.chat_id, draft: text } : x));
        const nextOpen = nextMsgs.find((x) => x.status === "open" && x.id !== m.id);
        setOpenId(nextOpen?.id ?? null);
        return { ...cur, messages: nextMsgs };
      });
    } catch (err) {
      setItemErrors((e) => ({ ...e, [`msg:${m.id}`]: (err as Error).message }));
    } finally {
      setBusyId(null);
    }
  };

  const skipMessage = async (m: HomeMessage) => {
    setBusyId(m.id);
    try {
      await homeApi.skip(m.id);
      setHome((cur) => {
        if (!cur) return cur;
        const remaining = cur.messages.filter((x) => x.id !== m.id);
        const nextOpen = remaining.find((x) => x.status === "open");
        setOpenId(nextOpen?.id ?? null);
        return { ...cur, messages: remaining };
      });
    } catch (err) {
      setItemErrors((e) => ({ ...e, [`msg:${m.id}`]: (err as Error).message }));
    } finally {
      setBusyId(null);
    }
  };

  const changeWithAgent = (m: HomeMessage) => {
    const text = drafts[m.id] ?? m.draft;
    const composed =
      `Help me rewrite this reply to ${m.sender}${m.subject ? ` (${m.subject})` : ""} on ${m.app}.\n\n` +
      `Their message:\n${m.text}\n\n` +
      `Current draft:\n${text}`;
    navigate("/", { state: { draft: composed } });
  };

  const prepareEvent = async (ev: HomeEvent) => {
    setBusyId(ev.id);
    try {
      const res = await homeApi.prepare(ev.id);
      refreshShell();
      navigate(`/c/${res.chat_id}`);
    } catch {
      setBusyId(null);
    }
  };

  const actOnAgentItem = async (item: HomeAgentItem) => {
    if (item.kind === "learned" && item.chat_id && item.message_id) {
      setItemErrors((e) => ({ ...e, [item.key]: "" }));
      try {
        await api.post(`/chats/${item.chat_id}/learned/${item.message_id}/undo`);
        setHome((cur) => (cur ? { ...cur, agent: cur.agent.filter((x) => x.key !== item.key) } : cur));
      } catch (err) {
        setItemErrors((e) => ({ ...e, [item.key]: (err as Error).message }));
      }
      return;
    }
    if (item.kind === "idea" && item.item_id) {
      try {
        const res = await homeApi.setup(item.item_id);
        refreshShell();
        navigate(`/c/${res.chat_id}`);
      } catch (err) {
        setItemErrors((e) => ({ ...e, [item.key]: (err as Error).message }));
      }
      return;
    }
    if (item.link) navigate(item.link);
  };

  const dismissAgentItem = async (item: HomeAgentItem) => {
    setHome((cur) => (cur ? { ...cur, agent: cur.agent.filter((x) => x.key !== item.key) } : cur));
    try {
      await homeApi.dismiss(item.key);
    } catch {
      loadHome(false);
    }
  };

  const onWaitingKeyDown = (e: KeyboardEvent<HTMLElement>) => {
    const target = e.target as HTMLElement | null;
    if (target && (target.tagName === "TEXTAREA" || target.tagName === "INPUT" || target.tagName === "SELECT")) {
      return;
    }
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    const k = e.key.toLowerCase();
    if (k !== "j" && k !== "k") return;
    const btns = Array.from(waitingRef.current?.querySelectorAll<HTMLButtonElement>(".home-msg-toggle") ?? []);
    if (btns.length === 0) return;
    e.preventDefault();
    const curIdx = btns.indexOf(document.activeElement as HTMLButtonElement);
    const nextIdx =
      k === "j"
        ? (curIdx < 0 ? 0 : Math.min(curIdx + 1, btns.length - 1))
        : (curIdx < 0 ? btns.length - 1 : Math.max(curIdx - 1, 0));
    btns[nextIdx]?.focus();
  };

  const appErrorsFor = (kind: "messages" | "calendar") =>
    (home?.state.apps ?? []).filter(
      (a) => a.kinds.includes(kind) && (a.state === "needs_auth" || a.state === "error"),
    );

  const openMsgCount = home?.messages.filter((m) => m.status === "open").length ?? 0;
  const noAppsConnected = !!home && home.connected !== null && !home.connected.messages && !home.connected.calendar;

  return (
    <>
      <Topbar title="Home" phoneOnly />
      <div className="page home-page" ref={pageRef}>
        <div className="page-inner wide home-inner">
          <header className="home-head">
            <div className="home-title-group">
              <div className="home-date">{formatDateHeading()}</div>
              <div className="home-greeting">
                <Mark size={34} live={!!isRunning} />
                <h1>{greeting(user.name || "there")}</h1>
              </div>
            </div>
            <div className="home-status">
              <span className="home-status-text" role="status">
                {isRunning ? (
                  "Checking your apps…"
                ) : home?.state.status === "blocked" ? (
                  <span className="home-status-warn">Paused: your monthly AI budget is used up.</span>
                ) : home?.state.status === "error" ? (
                  <span className="home-status-err">{home.state.error || "Couldn't check your apps. Try again."}</span>
                ) : home?.state.checked_at ? (
                  `Updated ${formatAge(home.state.checked_at)}`
                ) : (
                  ""
                )}
              </span>
              <button type="button" className="btn sm" onClick={checkNow} disabled={!!isRunning}>
                Check now
              </button>
            </div>
          </header>

          {notice && <p className="notice" role="status">{notice}</p>}

          <div className="home-composer">
            <BudgetNote />
            <Composer
              key={draft}
              initial={draft}
              onSend={(t, f) => onStart(t, f, choice.current)}
              running={false}
              placeholder="Ask anything, or describe a job to do"
              options={options}
              onOption={pick}
            />
          </div>

          <div className="home-cols">
            <section className="home-section" ref={waitingRef} aria-labelledby="waiting-heading" onKeyDown={onWaitingKeyDown}>
              <div className="home-section-head">
                <h2 className="subhead" id="waiting-heading">
                  Waiting on you{openMsgCount > 0 && <span className="n">{openMsgCount}</span>}
                </h2>
              </div>

              {appErrorsFor("messages").map((a) => (
                <p key={a.server} className="home-app-err" role="status">
                  {a.state === "needs_auth" ? (
                    <>Couldn't check {a.name}. <Link to="/connections">Sign in again.</Link></>
                  ) : (
                    <>Couldn't check {a.name}.{a.error ? ` ${a.error}` : ""}</>
                  )}
                </p>
              ))}

              {home === null || home.connected === null ? (
                <div className="list home-skeleton" aria-hidden="true">
                  <div className="home-skel-row" />
                  <div className="home-skel-row" />
                </div>
              ) : !home.connected.messages ? (
                <div className="list home-empty-box">
                  <p>Connect your email or chat and your agent will draft replies here.</p>
                  <Link className="btn sm" to="/connections">Connect an app</Link>
                </div>
              ) : home.messages.length === 0 ? (
                <div className="list home-empty-box">
                  <p>Nothing waiting on you.</p>
                </div>
              ) : (
                <div className="list home-messages">
                  {home.messages.map((m) => {
                    const isOpen = m.status === "open" && openId === m.id;
                    const draftVal = drafts[m.id] ?? m.draft;
                    const gap = m.status === "open" ? gapLabel(m.gaps, draftVal) : null;
                    const hasGap = findGaps(draftVal).length > 0;
                    const age = formatAge(m.received_at || m.sort_at);
                    const err = itemErrors[`msg:${m.id}`];

                    return (
                      <div key={m.id} className={`home-msg${isOpen ? " open" : ""}`} data-testid={`home-msg-${m.id}`}>
                        <div className="lrow home-msg-row">
                          <button
                            type="button"
                            className="home-msg-toggle"
                            aria-expanded={isOpen}
                            disabled={m.status !== "open"}
                            onClick={() => {
                              if (m.status === "open") setOpenId((cur) => (cur === m.id ? null : m.id));
                            }}
                          >
                            <span className="avatar" aria-hidden="true">{initials(m.sender)}</span>
                            <span className="grow">
                              <span className="home-msg-top">
                                <span className="title">{m.sender}</span>
                                <span className="home-msg-meta">{m.app}{age ? ` · ${age}` : ""}</span>
                              </span>
                              <span className="meta home-msg-subject">{m.subject || m.text.split("\n")[0]}</span>
                            </span>
                            <span className="side">
                              {m.status === "sending" && (
                                <span className="badge live"><span className="live-dot" aria-hidden="true" />Sending…</span>
                              )}
                              {m.status === "sent" && <span className="badge success">Sent</span>}
                              {m.status === "failed" && <span className="badge danger">Couldn't send</span>}
                              {m.status === "open" && (
                                gap
                                  ? <span className="badge warning">{gap}</span>
                                  : <span className="badge success">Draft ready</span>
                              )}
                            </span>
                          </button>
                          {(m.status === "sent" || m.status === "failed") && m.chat_id && (
                            <Link className="home-chat-link" to={`/c/${m.chat_id}`}>View chat</Link>
                          )}
                        </div>

                        {isOpen && (
                          <div className="home-msg-body">
                            {m.text && <blockquote className="home-quote">{m.text}</blockquote>}
                            <div className="home-to">To {m.reply_to || m.sender}</div>
                            <div className="field">
                              <label htmlFor={`draft-${m.id}`}>Your reply, drafted by your agent</label>
                              <textarea
                                id={`draft-${m.id}`}
                                className="input home-draft"
                                rows={4}
                                value={draftVal}
                                onChange={(e) => setDrafts((d) => ({ ...d, [m.id]: e.target.value }))}
                                onKeyDown={(e) => {
                                  if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
                                    e.preventDefault();
                                    sendMessage(m);
                                  }
                                }}
                              />
                            </div>
                            {m.basis && <p className="hint home-basis">{m.basis}</p>}
                            {err && <div className="banner" role="alert">{err}</div>}
                            <div className="home-msg-actions">
                              <button
                                type="button"
                                className="btn primary"
                                disabled={hasGap || busyId === m.id}
                                onClick={() => sendMessage(m)}
                              >
                                Send on {m.app}
                                <Keys keys={["⌘", "↵"]} />
                              </button>
                              <button type="button" className="btn" onClick={() => changeWithAgent(m)}>
                                Change with agent
                              </button>
                              <button
                                type="button"
                                className="btn ghost"
                                disabled={busyId === m.id}
                                onClick={() => skipMessage(m)}
                              >
                                Skip
                              </button>
                            </div>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </section>

            <div className="home-col-right">
              <section className="home-section" aria-labelledby="today-heading">
                <div className="home-section-head">
                  <h2 className="subhead" id="today-heading">Today</h2>
                </div>

                {appErrorsFor("calendar").map((a) => (
                  <p key={a.server} className="home-app-err" role="status">
                    {a.state === "needs_auth" ? (
                      <>Couldn't check {a.name}. <Link to="/connections">Sign in again.</Link></>
                    ) : (
                      <>Couldn't check {a.name}.{a.error ? ` ${a.error}` : ""}</>
                    )}
                  </p>
                ))}

                {home === null || home.connected === null ? (
                  <div className="list home-skeleton" aria-hidden="true">
                    <div className="home-skel-row" />
                    <div className="home-skel-row" />
                  </div>
                ) : !home.connected.calendar ? (
                  <div className="list home-empty-box">
                    <p>Connect your calendar to see your day.</p>
                    <Link className="btn sm" to="/connections">Connect an app</Link>
                  </div>
                ) : home.events.length === 0 ? (
                  <div className="list home-empty-box">
                    <p>Nothing else on your calendar today.</p>
                  </div>
                ) : (
                  <div className="list home-events">
                    {home.events.map((ev, idx) => {
                      const isNext = idx === 0;
                      const range = ev.ends_at
                        ? `${formatTime(ev.starts_at)} – ${formatTime(ev.ends_at)}`
                        : formatTime(ev.starts_at);
                      const details = [range, ev.location, ev.attendees.length ? `${ev.attendees.length} attending` : ""]
                        .filter(Boolean)
                        .join(" · ");
                      return (
                        <div key={ev.id} className="lrow home-event-row" data-testid={`home-event-${ev.id}`}>
                          <div className="grow">
                            {isNext && (
                              <span className="home-event-next">
                                <span className="live-dot" aria-hidden="true" />
                                {formatCountdown(ev)}
                              </span>
                            )}
                            {!isNext && ev.tomorrow && (
                              <span className="home-event-tomorrow">Tomorrow</span>
                            )}
                            <span className="title">{ev.title}</span>
                            {details && <span className="meta">{details}</span>}
                          </div>
                          <div className="side">
                            <button
                              type="button"
                              className="btn sm"
                              disabled={busyId === ev.id}
                              onClick={() => prepareEvent(ev)}
                            >
                              Prepare
                            </button>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </section>

              {home && home.agent.length > 0 && (
                <section className="home-section" aria-labelledby="agent-heading">
                  <div className="home-section-head">
                    <h2 className="subhead" id="agent-heading">
                      From your agent<span className="n">{home.agent.length}</span>
                    </h2>
                  </div>
                  <div className="list home-agent">
                    {home.agent.map((item) => {
                      const err = itemErrors[item.key];
                      return (
                        <div key={item.key} className="lrow home-agent-row" data-testid={`home-agent-${item.kind}`}>
                          <div className="grow">
                            <span className="title">{item.title}</span>
                            {item.meta && <span className="meta">{item.meta}</span>}
                            {err && <span className="error-text" role="alert">{err}</span>}
                          </div>
                          <div className="side">
                            <button type="button" className="btn sm" onClick={() => actOnAgentItem(item)}>
                              {item.action_label}
                            </button>
                            {item.dismissible && (
                              <button
                                type="button"
                                className="btn ghost sm icon"
                                aria-label={`Dismiss ${item.title}`}
                                onClick={() => dismissAgentItem(item)}
                              >
                                <IconX />
                              </button>
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </section>
              )}
            </div>
          </div>

          {noAppsConnected && (
            <section className="try home-try" aria-labelledby="try-label">
              <h2 className="subhead" id="try-label">Try one of these</h2>
              <div className="list">
                {TRY.map((t) => (
                  <button key={t.text} type="button" className="try-row" onClick={() => onStart(t.prompt, [], choice.current)}>
                    <span className="text">{t.text}</span>
                    <span className="kind">{t.kind}</span>
                  </button>
                ))}
              </div>
            </section>
          )}
        </div>
      </div>
    </>
  );
}
