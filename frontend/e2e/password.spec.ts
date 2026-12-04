import { expect, test, type Page } from "@playwright/test";
import { nav, shot, signUp } from "./helpers";

const greeting = /^Good (morning|afternoon|evening), Maya\.$/;

async function signIn(page: Page, email: string, password: string) {
  await page.goto("/");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
}

test("change your password in Settings", async ({ page, browser }) => {
  const email = await signUp(page);
  // Another browser signed in to the same account; changing the password signs it out.
  const laptop = await browser.newPage();
  await signIn(laptop, email, "correct horse battery");
  await expect(laptop.getByRole("heading", { name: greeting })).toBeVisible();

  await nav(page).getByRole("link", { name: "Settings" }).click();
  const account = page.getByRole("region", { name: "Account" });
  await account.getByRole("button", { name: "Change password" }).click();
  const form = account.getByRole("form", { name: "Change password" });
  await form.getByLabel("Current password").fill("not my password");
  await form.getByLabel("New password", { exact: true }).fill("a brand new secret");
  await form.getByLabel("Repeat new password").fill("a brand new secrt");
  await form.getByRole("button", { name: "Save new password" }).click();
  await expect(form.getByRole("alert")).toHaveText("The new passwords don't match");

  await form.getByLabel("Repeat new password").fill("a brand new secret");
  await form.getByRole("button", { name: "Save new password" }).click();
  await expect(form.getByRole("alert")).toHaveText("Your current password is wrong");
  await shot(page, "12c-change-password");

  await form.getByLabel("Current password").fill("correct horse battery");
  await form.getByRole("button", { name: "Save new password" }).click();
  await expect(account.getByRole("status")).toHaveText("Password changed. Other devices are signed out.");
  await expect(form).toHaveCount(0);
  await shot(page, "12d-password-changed");

  // This browser stays signed in; the other one is signed out.
  await page.reload();
  await expect(page.getByRole("region", { name: "Account" })).toContainText(email);
  await laptop.reload();
  await expect(laptop.getByRole("heading", { name: "Welcome back" })).toBeVisible();
  await laptop.close();

  // The new password is the one that works now.
  await page.getByRole("button", { name: "Sign out" }).click();
  await signIn(page, email, "correct horse battery");
  await expect(page.getByRole("alert")).toHaveText("Wrong email or password");
  await page.getByLabel("Password").fill("a brand new secret");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: greeting })).toBeVisible();
});

test("cancel leaves the password as it was", async ({ page }) => {
  await signUp(page);
  await nav(page).getByRole("link", { name: "Settings" }).click();
  const account = page.getByRole("region", { name: "Account" });
  const toggle = account.getByRole("button", { name: "Change password" });
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await account.getByLabel("Current password").fill("typed by mistake");
  await account.getByRole("button", { name: "Cancel" }).click();
  await expect(account.getByRole("form", { name: "Change password" })).toHaveCount(0);
  await toggle.click();
  await expect(account.getByLabel("Current password")).toHaveValue("");
});

test.describe("on a phone in light mode", () => {
  test.use({ viewport: { width: 390, height: 844 }, colorScheme: "light" });
  test("the password form fits", async ({ page }) => {
    await signUp(page);
    await page.getByRole("button", { name: "Open menu" }).click();
    await nav(page).getByRole("link", { name: "Settings" }).click();
    const account = page.getByRole("region", { name: "Account" });
    await account.getByRole("button", { name: "Change password" }).click();
    await account.getByLabel("Current password").fill("correct horse battery");
    await account.getByRole("button", { name: "Save new password" }).scrollIntoViewIfNeeded();
    await shot(page, "12e-phone-light-change-password");
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
    expect(overflow).toBe(false);
  });
});
