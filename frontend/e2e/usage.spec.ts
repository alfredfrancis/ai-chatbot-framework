import { expect, test, type Page } from "@playwright/test";
import { lastAssistant, say, shot, signUp } from "./helpers";

async function signInAsOwner(page: Page) {
  await page.goto("/");
  await page.getByLabel("Email").fill("owner@example.com");
  await page.getByLabel("Password").fill("owner password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: /^Good (morning|afternoon|evening), Olivia\.$/ })).toBeVisible();
}

async function shots(page: Page, name: string) {
  await shot(page, name);
  await page.emulateMedia({ colorScheme: "light" });
  await shot(page, `${name}-light`);
  await page.emulateMedia({ colorScheme: "dark" });
  await page.setViewportSize({ width: 390, height: 844 });
  await shot(page, `${name}-phone`);
  await page.setViewportSize({ width: 1280, height: 800 });
}

test("usage breakdown in Settings and admin usage view with price editing", async ({ browser }) => {
  const email = `tariq-${Date.now()}@example.com`;
  const member = await (await browser.newContext()).newPage();
  const owner = await (await browser.newContext()).newPage();

  // A member chats using a custom unpriced model so it appears in their Settings spend and Admin Usage.
  await signUp(member, email, "Tariq", "member password");
  await member.goto("/settings/models");
  await member.getByPlaceholder("Another model id").first().fill("claude-unpriced-e2e");
  await member.getByRole("button", { name: "Add model" }).first().click();
  await expect(member.getByLabel("Default model")).toContainText("claude-unpriced-e2e");
  await member.getByLabel("Default model").selectOption("anthropic:claude-unpriced-e2e");

  await member.goto("/");
  await say(member, "hello usage");
  await expect(lastAssistant(member)).toContainText("Echo: hello usage");

  // Settings shows the user's own monthly spend breakdown.
  await member.goto("/settings/usage");
  await expect(member.getByTestId("your-spend")).toContainText(/\$\d+\.\d+ across \d+ model calls?/);
  await expect(member.getByTestId("your-spend")).toContainText("anthropic:claude-unpriced-e2e");

  // Members cannot open Admin -> Usage.
  await member.goto("/settings/workspace/usage");
  await expect(member.getByTestId("admin-forbidden")).toBeVisible();

  // Owner views Usage breakdown, six-month trend, unpriced alert, and edits the unpriced model's rates.
  await signInAsOwner(owner);
  await owner.goto("/settings/workspace/usage");
  await expect(owner.getByTestId("unpriced-banner")).toContainText("anthropic:claude-unpriced-e2e");
  await expect(owner.getByTestId("usage-trend")).toBeVisible();
  await expect(owner.getByRole("table", { name: "Usage by person" }).getByRole("row", { name: "Tariq" })).toBeVisible();
  await expect(owner.getByRole("table", { name: "Usage by model" }).getByRole("row", { name: "anthropic:claude-unpriced-e2e" })).toContainText("Unpriced");
  await shots(owner, "103-admin-usage");

  // Edit prices for the unpriced model and verify it clears the unpriced status.
  const priceTable = owner.getByRole("table", { name: "Model prices" });
  await priceTable.getByRole("button", { name: "Edit price for anthropic:claude-unpriced-e2e" }).click();
  const dialog = owner.getByRole("dialog", { name: "Prices for anthropic:claude-unpriced-e2e" });
  await dialog.getByLabel("Input (per 1M tokens)").fill("1");
  await dialog.getByLabel("Output (per 1M tokens)").fill("5");
  await dialog.getByLabel("Cache read (per 1M tokens)").fill("0.10");
  await dialog.getByLabel("Cache write (per 1M tokens)").fill("1.25");
  await dialog.getByRole("button", { name: "Save price" }).click();

  await expect(owner.getByRole("status").filter({ hasText: "Saved prices for anthropic:claude-unpriced-e2e." })).toBeVisible();
  await expect(priceTable.getByRole("row", { name: "Price for anthropic:claude-unpriced-e2e" })).toContainText("Custom");
  await expect(owner.getByRole("table", { name: "Usage by model" }).getByRole("row", { name: "anthropic:claude-unpriced-e2e" })).not.toContainText("Unpriced");
  const unpricedBanner = owner.getByTestId("unpriced-banner");
  if (await unpricedBanner.count()) await expect(unpricedBanner).not.toContainText("anthropic:claude-unpriced-e2e");

  // CSV export succeeds.
  const csvRes = await owner.request.get("/api/admin/usage.csv");
  expect(csvRes.status()).toBe(200);
  expect(await csvRes.text()).toContain("anthropic:claude-unpriced-e2e");
});
