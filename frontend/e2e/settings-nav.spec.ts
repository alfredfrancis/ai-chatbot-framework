import { expect, test, type Browser, type BrowserContextOptions, type Page } from "./fixtures";
import { accountMenu, nav, openAdmin, settingsPage, shot, signUp } from "./helpers";

async function signInAsOwner(page: Page) {
  await page.goto("/");
  await page.getByLabel("Email").fill("owner@example.com");
  await page.getByLabel("Password").fill("owner password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: /^Good (morning|afternoon|evening), Olivia\.$/ })).toBeVisible();
}

const newPage = async (browser: Browser, options: BrowserContextOptions = {}) => (await browser.newContext(options)).newPage();
const noSideways = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);

test("the account menu holds Settings and Sign out; a member's Settings has no Workspace", async ({ page }) => {
  await signUp(page, "Maya");
  // Admin is no longer in the main menu, for anyone.
  await expect(nav(page).getByRole("link", { name: "Admin" })).toHaveCount(0);
  const toggle = nav(page).getByRole("button", { name: /^Maya, (.+, )?account menu$/ });
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  const menu = await accountMenu(page);
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await expect(menu.getByRole("menuitem")).toHaveText([/^Settings/, "Sign out"]);
  await expect(menu.getByRole("menuitem", { name: /^Settings/ })).toBeFocused();
  await page.keyboard.press("ArrowDown");
  await expect(menu.getByRole("menuitem", { name: "Sign out" })).toBeFocused();
  await shot(page, "settings-account-menu");
  await page.keyboard.press("Escape");
  await expect(menu).toHaveCount(0);

  // G then , opens Settings on Account; Usage and budget is its own page.
  await page.keyboard.press("g");
  await page.keyboard.press(",");
  await expect(page).toHaveURL(/\/settings\/account$/);
  await expect(page.getByRole("heading", { name: "Account", level: 1 })).toBeVisible();
  const side = page.getByRole("navigation", { name: "Settings" });
  await expect(side.getByRole("group")).toHaveCount(2);
  await side.getByRole("link", { name: "Usage and budget" }).click();
  await expect(page.getByRole("heading", { name: "Usage and budget", level: 1 })).toBeVisible();
  await expect(page.getByTestId("your-spend")).toContainText(/\$\d+\.\d+ across \d+ model calls?/);
  await shot(page, "settings-usage");
});

test("admins reach the Workspace from the account menu, and old admin addresses still work", async ({ page }) => {
  await signInAsOwner(page);
  await openAdmin(page);
  await expect(page).toHaveURL(/\/settings\/workspace\/people$/);
  const side = page.getByRole("navigation", { name: "Settings" });
  const workspace = side.getByRole("group", { name: "Workspace" });
  await expect(workspace.getByRole("link")).toHaveText(["People", "Budgets", "Company usage", "Sign-in", "Admin log"]);
  await expect(workspace.getByRole("link", { name: "People" })).toHaveAttribute("aria-current", "page");
  await page.getByLabel("Search people").fill("owner@example.com");
  await expect(page.getByRole("row", { name: "Olivia" })).toContainText("Owner");
  await shot(page, "settings-workspace-people");

  await workspace.getByRole("link", { name: "Company usage" }).click();
  await expect(page.getByRole("heading", { name: "Company usage", level: 1 })).toBeVisible();

  for (const [old, now, title] of [["/admin", "people", "People"], ["/admin/log", "log", "Admin log"], ["/admin/budgets", "budgets", "Budgets"]]) {
    await page.goto(old);
    await expect(page).toHaveURL(new RegExp(`/settings/workspace/${now}$`));
    await expect(page.getByRole("heading", { name: title, level: 1 })).toBeVisible();
  }

  // G then A goes to the Workspace too (from anywhere but a text box).
  await page.goto("/files");
  await expect(page.getByRole("heading", { name: "Files", level: 1 })).toBeVisible();
  await page.keyboard.press("g");
  await page.keyboard.press("a");
  await expect(page).toHaveURL(/\/settings\/workspace\/people$/);
});

test.describe("on a phone", () => {
  test("Settings is a list of its pages, and each page leads back to it", async ({ browser }) => {
    const page = await newPage(browser, { colorScheme: "light", viewport: { width: 390, height: 844 }, deviceScaleFactor: 2 });
    await signInAsOwner(page);
    await page.getByRole("button", { name: "Open menu" }).click();
    const menu = await accountMenu(page);
    await expect(menu.getByRole("menuitem", { name: /^Admin/ })).toBeVisible();
    await shot(page, "settings-account-menu-phone");
    await menu.getByRole("menuitem", { name: /^Settings/ }).click();

    await expect(page).toHaveURL(/\/settings$/);
    await expect(page.getByRole("heading", { name: "Settings", level: 1 })).toBeVisible();
    for (const group of ["You", "Your agent", "Workspace"]) await expect(page.getByRole("region", { name: group, exact: true })).toBeVisible();
    expect(await noSideways(page)).toBe(false);
    await shot(page, "settings-phone-home");

    await settingsPage(page, "Usage and budget");
    await page.getByRole("link", { name: "All settings" }).click();
    await settingsPage(page, "People");
    await page.getByLabel("Search people").fill("owner@example.com");
    await expect(page.getByRole("row", { name: "Olivia" })).toBeVisible();
    expect(await noSideways(page)).toBe(false);
  });
});
