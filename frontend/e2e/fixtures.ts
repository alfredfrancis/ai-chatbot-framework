// Every spec imports `test` and `expect` from here, not from @playwright/test, so each test also fails on:
//   - an error in the browser console or an uncaught page error (in any page of the test's context);
//   - a serious or critical accessibility problem axe finds at a `shot()` (helpers.ts), the key moments.
// E2E_CHECKS_REPORT=1 records the findings in test-results/checks.jsonl instead of failing (to survey a change).
import { appendFileSync, mkdirSync } from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { test as base, expect, type Page, type TestInfo } from "@playwright/test";

export * from "@playwright/test";

const REPORT = process.env.E2E_CHECKS_REPORT === "1";
const OUT = new URL("../test-results/", import.meta.url);

/** Console messages that are expected, not bugs: the browser logs every 4xx/5xx response, and specs drive error
 *  states (wrong password, signed out, refused upload) on purpose. A failed request still fails its own test.
 *  ERR_NETWORK_CHANGED: Chromium drops requests in flight when the host's network interfaces change, which
 *  happens whenever Docker starts a sandbox container (a new veth) on the CI runner; the app can't cause it. */
const ALLOWED = [/Failed to load resource: the server responded with a status of \d{3}/, /net::ERR_NETWORK_CHANGED/];

function report(info: TestInfo, kind: string, items: string[]) {
  mkdirSync(OUT, { recursive: true });
  for (const item of items) appendFileSync(new URL("checks.jsonl", OUT), JSON.stringify({ test: info.titlePath.join(" › "), kind, item }) + "\n");
}

const extra = new Map<string, RegExp[]>();

/** What the browser logs while a test has stopped the app on purpose: refused when it talks to the app directly,
 *  an empty or reset response when the round-robin proxy of E2E_REPLICAS (CI) sits in front of it. */
export const SERVER_DOWN = /net::ERR_(CONNECTION_(REFUSED|RESET|CLOSED|ABORTED)|EMPTY_RESPONSE|SOCKET_NOT_CONNECTED)/;

/** For a test that breaks things on purpose (stops the app, goes offline, loads a blocked script): the console
 *  errors it expects. Anything else still fails it. */
export function allowConsoleErrors(...patterns: RegExp[]) {
  const id = base.info().testId;
  extra.set(id, [...(extra.get(id) ?? []), ...patterns]);
}

export const test = base.extend<{ consoleErrors: string[] }>({
  consoleErrors: [
    async ({ context }, use, info) => {
      const errors: string[] = [];
      const allowed = (text: string) => [...ALLOWED, ...(extra.get(info.testId) ?? [])].some((re) => re.test(text));
      context.on("console", (m) => {
        if (m.type() === "error" && !allowed(m.text())) errors.push(`console: ${m.text()} (${m.location().url})`);
      });
      context.on("weberror", (e) => errors.push(`page error: ${e.error().message}`));
      await use(errors);
      extra.delete(info.testId);
      if (!errors.length) return;
      if (REPORT) return report(info, "console", errors);
      expect(errors, "the browser console had errors").toEqual([]);
    },
    { auto: true },
  ],
});

/** An axe node as its selector, plus the measured colours for a contrast problem. */
function describe(n: { target: unknown[]; any: { data?: unknown }[] }) {
  const d = n.any[0]?.data as { fgColor?: string; bgColor?: string; contrastRatio?: number } | undefined;
  const colours = d?.fgColor ? ` (${d.fgColor} on ${d.bgColor}: ${d.contrastRatio}:1)` : "";
  return n.target.join(" ") + colours;
}

/** Serious and critical WCAG 2.2 A/AA problems on the page as it is now. Called by shot(). */
export async function checkA11y(page: Page, where: string) {
  const axe = () => new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]);
  const { violations } = await axe().analyze().catch((e: Error) => {
    // A page from browser.newPage() (phone and light layouts) can't host axe's frame runner: legacy mode can.
    if (/browser\.newContext/.test(e.message)) return axe().setLegacyMode(true).analyze();
    // A page sandboxed without scripts (a workspace file served raw) is the user's content, not the app, and axe
    // can't run in it. Say so in the report rather than pass silently.
    if (/cannot run scripts/.test(e.message)) {
      base.info().annotations.push({ type: "a11y skipped", description: `${where}: the page can't run scripts` });
      return { violations: [] };
    }
    throw e;
  });
  const bad = violations
    .filter((v) => v.impact === "serious" || v.impact === "critical")
    .map((v) => `${v.id} (${v.impact}): ${v.help} — ${v.nodes.slice(0, 3).map(describe).join(", ")}`);
  if (!bad.length) return;
  if (REPORT) return report(base.info(), `a11y ${where}`, bad);
  expect(bad, `accessibility problems at ${where}`).toEqual([]);
}
