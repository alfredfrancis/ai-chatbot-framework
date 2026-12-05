import { expect, test, type Page } from "@playwright/test";
import { lastAssistant, say, shot, signUp } from "./helpers";

/** The main account from start-acf.sh is the server's owner. */
async function signInAsOwner(page: Page) {
  await page.goto("/");
  await page.getByLabel("Email").fill("owner@example.com");
  await page.getByLabel("Password").fill("owner password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: /^Good (morning|afternoon|evening), Olivia\.$/ })).toBeVisible();
}

/** The same moment dark, light, and on a 390px phone. */
async function shots(page: Page, name: string) {
  await shot(page, name);
  await page.emulateMedia({ colorScheme: "light" });
  await shot(page, `${name}-light`);
  await page.emulateMedia({ colorScheme: "dark" });
  await page.setViewportSize({ width: 390, height: 844 });
  await shot(page, `${name}-phone`);
  await page.setViewportSize({ width: 1280, height: 800 });
}

const idle = (page: Page) => expect(page.getByRole("button", { name: "Stop" })).toHaveCount(0);

test("a member is stopped at their budget, warned near it, and carries on once an admin raises it", async ({ browser }) => {
  const owner = await (await browser.newContext()).newPage();
  await signInAsOwner(owner);
  try {
    await owner.goto("/settings/workspace/budgets");
    await expect(owner.getByRole("heading", { name: "Budgets", level: 1 })).toBeVisible();
    await owner.getByLabel("Monthly budget per person").fill("0.01");
    await owner.getByRole("button", { name: "Save budgets" }).click();
    await expect(owner.getByRole("status").filter({ hasText: "Budgets saved." })).toBeVisible();
    // With budgets on, people's own keys are off unless the admin allows them.
    await expect(owner.getByRole("switch", { name: "People can use their own API keys" })).not.toBeChecked();
    await shots(owner, "100-admin-budgets");

    const member = await (await browser.newContext()).newPage();
    const email = await signUp(member, "Noor");
    const note = member.getByTestId("budget-note");
    const blocked = /You've used your \$0\.01 budget for \w+\. It resets on \w+ 1\./;

    // A reply under way always finishes; the member chats until the month's budget is used up.
    await say(member, "hello there");
    await expect(lastAssistant(member)).toContainText("Echo: hello there");
    for (let i = 0; i < 5 && !blocked.test((await note.textContent().catch(() => "")) ?? ""); i++) {
      await idle(member);
      await say(member, `more ${i}`);
      await expect(member.getByText(`Echo: more ${i}`).or(member.locator(".notice", { hasText: blocked }))).toBeVisible();
    }
    await expect(note).toContainText(blocked);
    await expect(note.getByRole("button", { name: "Ask for more" })).toBeEnabled();
    expect(await note.evaluate((el) => parseFloat(getComputedStyle(el).fontSize))).toBeGreaterThanOrEqual(16);

    // Now new work is refused: the message stays, with a note saying why, and no answer.
    const answers = await member.getByTestId("assistant-msg").count();
    await idle(member);
    await say(member, "are you still there?");
    await expect(member.locator(".notice", { hasText: blocked }).last()).toBeVisible();
    await idle(member);
    await expect(member.getByTestId("assistant-msg")).toHaveCount(answers);
    await shots(member, "101-budget-blocked");

    // The admin sees what the member spent and gives them a budget of their own: 90% of it is used.
    const people = await (await owner.request.get(`/api/admin/users?q=${encodeURIComponent(email)}`)).json();
    const spent: number = people.users[0].spent_micros;
    const raised = Math.ceil(spent / 0.9);
    await owner.goto("/settings/workspace/people");
    await owner.getByLabel("Search people").fill(email);
    await expect(owner.getByTestId("people-count")).toHaveText("1 person");
    const row = owner.getByRole("row", { name: "Noor" });
    await expect(row.getByTestId("spend")).toContainText(" of $0.01");
    await owner.getByRole("button", { name: "Actions for Noor" }).click();
    await owner.getByRole("menuitem", { name: "Set budget" }).click();
    await owner.getByLabel("Budget per month").fill((raised / 1_000_000).toFixed(6));
    await owner.getByRole("button", { name: "Save budget" }).click();
    await expect(owner.getByRole("status").filter({ hasText: /Noor's budget is \$0\.0\d+ a month\./ })).toBeVisible();
    await expect(row.getByTestId("spend")).toContainText("Own budget");

    // The member sees the warning, and the agent answers again (which uses the rest of the raised budget).
    await member.reload();
    await expect(note).toContainText(/^You've used (8|9)\d% of your monthly budget\. It resets on \w+ 1\./);
    await expect(note.getByRole("button", { name: "Ask for more" })).toHaveCount(0);
    await shots(member, "102-budget-warning");
    await say(member, "back again");
    await expect(lastAssistant(member)).toContainText("Echo: back again");

    // Settings shows the month's budget, and that own keys are off.
    await member.goto("/settings/usage");
    await expect(member.getByTestId("your-budget")).toContainText(/\$0\.0\d+ of \$0\.0\d+ spent this month · Resets on \w+ 1/);
    await expect(member.getByTestId("your-budget").getByRole("progressbar", { name: "Budget used" })).toBeVisible();
    await member.goto("/settings/models");
    await expect(member.getByTestId("own-keys-off")).toBeVisible();

    // Back in chat, the member is blocked again and asks for more budget; the owner approves via notifications.
    await member.goto("/");
    await expect(note).toContainText(/You've used your \$0\.0\d+ budget for \w+\. It resets on \w+ 1\./);
    await note.getByRole("button", { name: "Ask for more" }).click();
    const askDialog = member.getByRole("dialog", { name: "Ask for more budget" });
    await askDialog.getByLabel("Extra amount for this month").fill("1");
    await askDialog.getByLabel(/Reason/).fill("Finish project");
    await askDialog.getByRole("button", { name: "Send request" }).click();
    await expect(note).toContainText("Request for $1.00 sent to your admins.");

    await owner.reload();
    await owner.getByRole("button", { name: /Notifications/ }).click();
    await owner.getByRole("button", { name: /Noor asked for \$1\.00 more budget/ }).click();
    await expect(owner.getByRole("row", { name: "Request from Noor" })).toBeVisible();
    await owner.getByRole("button", { name: "Approve Noor" }).click();
    await expect(owner.getByRole("status").filter({ hasText: "Approved Noor's request for $1.00." })).toBeVisible();

    await member.reload();
    await expect(member.getByRole("button", { name: /Notifications \(1 unread\)/ })).toBeVisible();
    await say(member, "approved now");
    await expect(lastAssistant(member)).toContainText("Echo: approved now");

    // The admin log has both changes.
    await owner.goto("/settings/workspace/log");
    await expect(owner.getByRole("row").filter({ hasText: "Set budgets: $0.01 per person" })).toBeVisible();
    await expect(owner.getByRole("row").filter({ hasText: /Set the monthly budget to \$0\.0\d+/ })).toBeVisible();

    // A non-owner admin sees the Budgets page read-only.
    await owner.request.put(`/api/admin/users/${people.users[0].id}/role`, { data: { role: "admin" } });
    await member.goto("/settings/workspace/budgets");
    await expect(member.getByText("Only an owner can change the company's budget policy.")).toBeVisible();
    await expect(member.getByRole("button", { name: "Save budgets" })).toHaveCount(0);
  } finally {
    // The server is shared with the other specs: budgets go back off.
    await owner.request.put("/api/admin/budgets", { data: { default_budget_micros: null, company_cap_micros: null, allow_user_keys: false } });
  }
});
