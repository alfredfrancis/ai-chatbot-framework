import { allowConsoleErrors, expect, test, type Page } from "./fixtures";
import { shot, signUp } from "./helpers";

const NEXT = { ok: true, version: "next", build: "/assets/index-next.js" };

/** The window gets focus, which makes the page ask the server which build it serves; waits for the answer. */
async function focus(page: Page) {
  const asked = page.waitForResponse("**/api/health");
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await asked;
}

/** A minute later: the page asks at most once a minute. */
const later = (page: Page) => page.clock.fastForward("01:01");

const banner = (page: Page) => page.getByRole("status").filter({ hasText: "A new version is ready." });

test("a new build shows a banner that reloads the page", async ({ page }) => {
  allowConsoleErrors(/status of 503/); // the failing check below, on purpose
  await page.clock.install();
  await signUp(page);
  const box = page.getByLabel("Message");
  await box.fill("half typed");

  // The same build: nothing to say.
  await focus(page);
  await expect(banner(page)).toHaveCount(0);

  // A check that fails says nothing either.
  await page.route("**/api/health", (r) => r.fulfill({ status: 503, body: "" }));
  await later(page);
  await focus(page);
  await expect(banner(page)).toHaveCount(0);

  // After a deploy the server serves another build: the banner offers a reload and leaves the draft alone.
  await page.unrouteAll();
  await page.route("**/api/health", (r) => r.fulfill({ json: NEXT }));
  await later(page);
  await focus(page);
  await expect(banner(page)).toBeVisible();
  await expect(box).toHaveValue("half typed");
  await shot(page, "110-new-version");

  // Reload loads the build the server serves (here the same one again, so the banner goes).
  await page.unrouteAll();
  await page.getByRole("button", { name: "Reload" }).click();
  await expect(page.getByRole("heading", { name: /^Good (morning|afternoon|evening), Maya\.$/ })).toBeVisible();
  await focus(page);
  await expect(banner(page)).toHaveCount(0);
});

test("the banner reads well on a phone, in light", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
  await page.setViewportSize({ width: 390, height: 844 });
  await signUp(page);
  await page.route("**/api/health", (r) => r.fulfill({ json: NEXT }));
  await focus(page);
  await expect(banner(page)).toBeVisible();
  await expect(page.getByRole("button", { name: "Reload" })).toBeVisible();
  await shot(page, "110b-new-version-phone-light");
});
