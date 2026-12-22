import { useEffect, useState } from "react";
import { acp } from "./acp";

/** The build this page runs: the entry script it loaded (a content-hashed name). Empty on a development server,
 *  whose scripts aren't a build, so it never offers a reload. */
const LOADED = import.meta.env.PROD
  ? document.querySelector<HTMLScriptElement>('script[type="module"][src]')?.getAttribute("src") ?? ""
  : "";
const EVERY = 15 * 60_000;
const AT_MOST = 60_000;

/** True once the server serves another build than this page runs (a deploy happened while the tab was open).
 *  Checked when the window gets focus, the tab becomes visible, the page reconnects to the server and every
 *  15 minutes, at most once a minute. A check that fails says nothing; the next trigger tries again. */
export function useNewVersion(): boolean {
  const [ready, setReady] = useState(false);
  useEffect(() => {
    if (!LOADED || ready) return;
    let last = 0;
    const check = (force = false) => {
      if (!force && Date.now() - last < AT_MOST) return;
      last = Date.now();
      fetch("/api/health", { cache: "no-store" })
        .then((r) => (r.ok ? r.json() : null))
        .then((h: { build?: string } | null) => { if (h?.build && h.build !== LOADED) setReady(true); })
        .catch(() => {});
    };
    const onFocus = () => check();
    const onVisible = () => { if (document.visibilityState === "visible") check(); };
    const off = acp.on((n) => { if (n.method === "_acf/reconnected") check(true); });
    const timer = setInterval(() => check(), EVERY);
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      off();
      clearInterval(timer);
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [ready]);
  return ready;
}
