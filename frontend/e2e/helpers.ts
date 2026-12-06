import { mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { checkA11y, expect, type Page } from "./fixtures";

let n = 0;
const SHOTS = fileURLToPath(new URL("../../docs/screenshots/e2e/", import.meta.url));
mkdirSync(SHOTS, { recursive: true });

/** Save a screenshot of the current state into docs/screenshots/e2e/<name>.png. */
/** Also checks the page for serious accessibility problems (fixtures.ts), since a shot marks a key moment. */
export async function shot(page: Page, name: string) {
  await page.waitForTimeout(250); // let transitions settle
  // A personal app or chat view reloading its data is dimmed by OpenUI (opacity 0.7, faded): capture it settled.
  await expect(page.getByRole("status", { name: "Loading data" })).toHaveCount(0);
  await page.evaluate(() => Promise.all(document.getAnimations()
    .filter((a) => a.effect?.getTiming().iterations !== Infinity)
    .map((a) => a.finished.catch(() => undefined))));
  await page.screenshot({ path: `${SHOTS}${name}.png` });
  await checkA11y(page, name);
}

export async function signUp(page: Page, name = "Maya") {
  const email = `e2e-${Date.now()}-${n++}@example.com`;
  const config = page.waitForResponse("**/api/auth/config");
  await page.goto("/");
  await config;
  await expect(page.getByRole("heading", { name: /Welcome back|Create your account/ })).toBeVisible();
  const toggle = page.getByRole("button", { name: "New here? Create an account" });
  if (await toggle.isVisible()) await toggle.click();
  await page.getByLabel("Name").fill(name);
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill("correct horse battery");
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: new RegExp(`^Good (morning|afternoon|evening), ${name}\\.$`) })).toBeVisible();
  return email;
}

export async function say(page: Page, text: string) {
  const box = page.getByLabel("Message");
  await box.fill(text);
  await box.press("Enter");
}

export const lastAssistant = (page: Page) => page.getByTestId("assistant-msg").last();
export const nav = (page: Page) => page.getByRole("navigation", { name: "Main" });

/** Open the account menu at the foot of the sidebar (Settings, Admin for admins, Sign out). */
export async function accountMenu(page: Page) {
  await nav(page).getByRole("button", { name: /account menu$/ }).click();
  const menu = page.getByRole("menu", { name: "Account" });
  await expect(menu).toBeVisible();
  return menu;
}

/** Go to Settings from the account menu, then to one of its pages by its name in the Settings menu: beside the
 *  page on wide screens, the Settings page itself on narrower ones. Settings opens on Account. */
export async function openSettings(page: Page, section?: string) {
  await (await accountMenu(page)).getByRole("menuitem", { name: "Settings" }).click();
  if (!section) return expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible();
  await settingsPage(page, section);
}

/** Already in Settings: go to one of its pages. */
export async function settingsPage(page: Page, section: string) {
  const side = page.getByRole("navigation", { name: "Settings" });
  const link = (await side.isVisible()) ? side.getByRole("link", { name: section, exact: true })
    : page.getByRole("link", { name: section, exact: true }).filter({ visible: true });
  await link.click();
  await expect(page.getByRole("heading", { name: section, level: 1 })).toBeVisible();
}

/** Admins and owners: Settings › Workspace › People, from the account menu. */
export async function openAdmin(page: Page) {
  await (await accountMenu(page)).getByRole("menuitem", { name: "Admin" }).click();
  await expect(page.getByRole("heading", { name: "People", level: 1 })).toBeVisible();
}

/** The account menu offers no Admin entry (a member), then closes again. */
export async function expectNoAdmin(page: Page) {
  const menu = await accountMenu(page);
  await expect(menu.getByRole("menuitem", { name: "Settings" })).toBeVisible();
  await expect(menu.getByRole("menuitem", { name: "Admin" })).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(menu).toHaveCount(0);
}

/** Once the agent has finished, open every folded group of steps so each step row shows. */
export async function openSteps(page: Page, scope = page.locator("body")) {
  await expect(scope.getByTestId("steps-summary").first()).toBeVisible(); // a finished group of steps folds
  await expect(page.getByRole("button", { name: "Stop" })).toHaveCount(0);
  const folded = scope.locator('[data-testid="steps-summary"][aria-expanded="false"]');
  while (await folded.count()) await folded.first().click();
}

/** The ports playwright.config.ts starts the app and the fakes on (ACF_PORT, FAKE_LLM_PORT, OAUTH_MCP_PORT). */
export const PORTS = {
  app: Number(process.env.ACF_PORT ?? 8765),
  llm: Number(process.env.FAKE_LLM_PORT ?? 9100),
  oauth: Number(process.env.OAUTH_MCP_PORT ?? 9200),
};

/** The app processes start-acf.sh runs (E2E_REPLICAS of them behind one address, else one), numbered from 1. */
export const APPS = Array.from({ length: Math.max(1, Number(process.env.E2E_REPLICAS ?? 1)) }, (_, i) => i + 1);
const CTL = process.env.E2E_CTL_DIR ?? fileURLToPath(new URL("../test-results/acf-ctl/", import.meta.url));
const appUrl = (n: number) => `http://127.0.0.1:${APPS.length > 1 ? PORTS.app + n : PORTS.app}/api/health`;
const alive = (pid: number) => { try { process.kill(pid, 0); return true; } catch { return false; } };

/** Stop app process `n` and keep it down until startApp(n). SIGTERM is a deploy (running agents get their
 *  shutdown grace to finish); SIGKILL is a crash. */
export async function stopApp(n = 1, signal: NodeJS.Signals = "SIGTERM") {
  writeFileSync(`${CTL}app-${n}.hold`, "");
  const pid = Number(readFileSync(`${CTL}app-${n}.pid`, "utf8"));
  process.kill(pid, signal);
  await expect.poll(() => alive(pid), { timeout: 40_000 }).toBe(false);
}

export async function startApp(n = 1) {
  rmSync(`${CTL}app-${n}.hold`, { force: true });
  await expect.poll(() => fetch(appUrl(n)).then((r) => r.ok, () => false), { timeout: 30_000 }).toBe(true);
}
