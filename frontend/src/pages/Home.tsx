import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { type Attachment, type ConfigOption } from "../acp";
import { api, homeApi, type Home as HomeData, type HomeAgentItem, type HomeApp, type HomeEvent, type HomeMessage } from "../api";
import { Topbar, useApp } from "../App";
import { BudgetNote } from "../components/BudgetNote";
import { IconRefresh, IconX, Keys, Mark, Wave } from "../components/icons";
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

/** "[date]", "[date] and [amount]", "[date], [amount] and [time]". */
function listGaps(gaps: string[]): string {
  const b = gaps.map((g) => `[${g}]`);
  return b.length < 2 ? b.join("") : `${b.slice(0, -1).join(", ")} and ${b[b.length - 1]}`;
}

/** Focus a draft and select its first [gap], so typing replaces it. */
function goToGap(textarea: HTMLTextAreaElement | null) {
  if (!textarea) return;
  const m = new RegExp(GAP_RE.source).exec(textarea.value);
  textarea.focus();
  if (m) textarea.setSelectionRange(m.index, m.index + m[0].length);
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
  return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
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
    if (findGaps(text).length > 0 || !text.trim() || busyId === m.id) return;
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

  // One line per app that couldn't be checked, in the first section it feeds (an app with mail and calendar
  // shows once, under Waiting on you).
  const appErrorsFor = (kind: "messages" | "calendar") =>
    (home?.state.apps ?? []).filter(
      (a) =>
        (a.state === "needs_auth" || a.state === "error") &&
        (kind === "messages" ? a.kinds.includes("messages") : a.kinds.includes("calendar") && !a.kinds.includes("messages")),
    );

  const appErrorLine = (a: HomeApp) => (
    <p key={a.server} className="home-note warn" role="status">
      Couldn't check {a.name}.{" "}
      {a.state === "needs_auth" ? <Link to="/connections">Sign in again.</Link> : "Try again in a minute."}
    </p>
  );

  const openMsgCount = home?.messages.filter((m) => m.status === "open").length ?? 0;
  const noAppsConnected = !!home && home.connected !== null && !home.connected.messages && !home.connected.calendar;
  const loading = home === null || home.connected === null;

  return (
    <>
      <Topbar title="Home" phoneOnly />
      <div className="page home-page" ref={pageRef}>
        <div className="page-inner wide home-inner">
          <header className="home-head">
            <div className="home-title-group">
              <p className="home-date">{formatDateHeading()}</p>
              <h1>{greeting(user.name || "there")}</h1>
            </div>
            <div className="home-status">
              <span className="home-status-text" role="status">
                {isRunning ? (
                  <><Wave label="Working" />Checking your apps…</>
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
              <button type="button" className="btn ghost icon" aria-label="Check now" title="Check now" onClick={checkNow} disabled={!!isRunning}>
                <IconRefresh />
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
            <section className="home-section home-waiting" ref={waitingRef} aria-labelledby="waiting-heading" onKeyDown={onWaitingKeyDown}>
              <h2 className="home-h2" id="waiting-heading">
                Waiting on you
                {openMsgCount > 0 && <span className="n"> · {openMsgCount} {openMsgCount === 1 ? "reply" : "replies"} drafted</span>}
              </h2>

              {appErrorsFor("messages").map(appErrorLine)}

              {loading ? (
                <div className="home-skeleton" aria-hidden="true"><div /><div /></div>
              ) : !home.connected!.messages ? (
                <p className="home-note">
                  Connect your email or chat and your agent will draft replies here. <Link to="/connections">Connect an app</Link>
                </p>
              ) : home.messages.length === 0 ? (
                <p className="home-note">Nothing waiting on you.</p>
              ) : (
                home.messages.map((m) => {
                  const isOpen = m.status === "open" && openId === m.id;
                  const draftVal = drafts[m.id] ?? m.draft;
                  const gaps = findGaps(draftVal);
                  // Closed, the row says what is missing; open, the line under the draft says it instead.
                  const gap = m.status === "open" && !isOpen ? gapLabel(m.gaps, draftVal) : null;
                  const blocked = gaps.length > 0 || !draftVal.trim();
                  const gapsId = `gaps-${m.id}`;
                  const age = formatAge(m.received_at || m.sort_at);
                  const err = itemErrors[`msg:${m.id}`];

                  return (
                    <div key={m.id} className={`home-msg${isOpen ? " open" : ""}`} data-testid={`home-msg-${m.id}`}>
                      <div className="home-msg-row">
                        <button
                          type="button"
                          className="home-msg-toggle"
                          aria-expanded={isOpen}
                          disabled={m.status !== "open"}
                          onClick={() => {
                            if (m.status === "open") setOpenId((cur) => (cur === m.id ? null : m.id));
                          }}
                        >
                          <span className="home-initials" aria-hidden="true">{initials(m.sender)}</span>
                          <span className="grow">
                            <span className="home-cut">
                              <span className="home-sender">{m.sender}</span>
                              <span className="home-faint"> · {m.app}{age ? ` · ${age}` : ""}</span>
                            </span>
                            <span className="home-cut home-subject">{m.subject || m.text.split("\n")[0]}</span>
                          </span>
                          {!(isOpen && gaps.length > 0) && (
                            <span className={`home-state${gap ? " warn" : m.status === "open" ? " ready" : ""}${m.status === "failed" ? " err" : ""}${m.status === "sending" ? " live" : ""}`}>
                              {m.status === "sending" ? <><span className="live-dot" aria-hidden="true" />Sending…</>
                                : m.status === "sent" ? "Sent"
                                : m.status === "failed" ? "Couldn't send"
                                : gap ?? "Draft ready"}
                            </span>
                          )}
                        </button>
                        {(m.status === "sent" || m.status === "failed") && m.chat_id && (
                          <Link className="home-link" to={`/c/${m.chat_id}`}>View chat</Link>
                        )}
                      </div>

                      {isOpen && (
                        <div className="home-msg-body">
                          {m.text && <p className="home-their">{m.text}</p>}
                          <p className="home-faint home-to">To {m.reply_to || m.sender}</p>
                          <div className={`home-draft${gaps.length ? " has-gap" : ""}`}>
                            <label htmlFor={`draft-${m.id}`}><Mark size={16} />Your reply, drafted by your agent</label>
                            <textarea
                              id={`draft-${m.id}`}
                              rows={3}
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
                          {gaps.length > 0 && (
                            <div className="home-gap">
                              <p id={gapsId}>Fill in {listGaps(gaps)} before you send.</p>
                              <button type="button" className="btn ghost sm"
                                onClick={() => goToGap(document.getElementById(`draft-${m.id}`) as HTMLTextAreaElement | null)}>
                                Go to the gap
                              </button>
                            </div>
                          )}
                          {m.basis && <p className="home-faint home-basis">{m.basis}</p>}
                          {err && <div className="banner" role="alert">{err}</div>}
                          <div className="home-msg-actions">
                            <button type="button" className="btn primary" disabled={blocked || busyId === m.id} onClick={() => sendMessage(m)}
                              aria-describedby={gaps.length ? gapsId : undefined}>
                              Send on {m.app}
                              <Keys keys={["⌘", "↵"]} />
                            </button>
                            <button type="button" className="btn" onClick={() => changeWithAgent(m)}>Change with agent</button>
                            <button type="button" className="btn ghost" disabled={busyId === m.id} onClick={() => skipMessage(m)}>Skip</button>
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })
              )}
            </section>

            <div className="home-col-right">
              <section className="home-section" aria-labelledby="today-heading">
                <h2 className="home-h2" id="today-heading">Today</h2>

                {appErrorsFor("calendar").map(appErrorLine)}

                {loading ? (
                  <div className="home-skeleton" aria-hidden="true"><div /><div /></div>
                ) : !home.connected!.calendar ? (
                  <p className="home-note">
                    Connect your calendar to see your day. <Link to="/connections">Connect an app</Link>
                  </p>
                ) : home.events.length === 0 ? (
                  <p className="home-note">Nothing else on your calendar today.</p>
                ) : (
                  home.events.map((ev, idx) => {
                    const isNext = idx === 0;
                    const where = ev.location;
                    return (
                      <div key={ev.id} className={`home-row home-event${isNext ? " next" : ""}`} data-testid={`home-event-${ev.id}`}>
                        <span className="home-time">{formatTime(ev.starts_at)}</span>
                        <div className="grow">
                          <span className="home-cut">{ev.title}</span>
                          {isNext ? (
                            <span className="home-next">
                              <span className="live-dot" aria-hidden="true" />
                              {formatCountdown(ev)}{where ? ` · ${where}` : ""}
                            </span>
                          ) : ev.tomorrow ? (
                            <span className="home-faint">Tomorrow{where ? ` · ${where}` : ""}</span>
                          ) : null}
                        </div>
                        <button
                          type="button"
                          className={isNext ? "btn" : "home-action"}
                          aria-label={isNext ? "Prepare" : `Prepare for ${ev.title}`}
                          disabled={busyId === ev.id}
                          onClick={() => prepareEvent(ev)}
                        >
                          Prepare
                        </button>
                      </div>
                    );
                  })
                )}
              </section>

              {home && home.agent.length > 0 && (
                <section className="home-section" aria-labelledby="agent-heading">
                  <h2 className="home-h2" id="agent-heading">From your agent</h2>
                  {home.agent.map((item) => {
                    const err = itemErrors[item.key];
                    const age = item.at ? formatAge(item.at) : "";
                    const meta = [item.meta, age].filter(Boolean).join(" · ");
                    return (
                      <div key={item.key} className="home-row home-agent" data-testid={`home-agent-${item.kind}`}>
                        <span className={`home-dot${item.status === "failed" || item.status === "blocked" ? " err" : ""}`} aria-hidden="true" />
                        <div className="grow">
                          <span>{item.title}</span>
                          {meta && <span className="home-faint">{meta}</span>}
                          {err && <span className="error-text" role="alert">{err}</span>}
                        </div>
                        <button type="button" className="home-action" onClick={() => actOnAgentItem(item)}>
                          {item.action_label}
                        </button>
                        {item.dismissible && (
                          <button
                            type="button"
                            className="btn ghost icon home-dismiss"
                            aria-label={`Dismiss ${item.title}`}
                            onClick={() => dismissAgentItem(item)}
                          >
                            <IconX />
                          </button>
                        )}
                      </div>
                    );
                  })}
                </section>
              )}
            </div>
          </div>

          {noAppsConnected && (
            <section className="try home-try" aria-labelledby="try-label">
              <h2 className="home-h2" id="try-label">Try one of these</h2>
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
