import { readFileSync } from "node:fs";
import { expect, test, type Page } from "./fixtures";
import { nav, PORTS, say, shot, signUp } from "./helpers";

const mailServer = readFileSync(new URL("../../backend/tests/fakes/mail_mcp.py", import.meta.url));
const LLM = `http://127.0.0.1:${PORTS.llm}`;

async function pushHome(script: Record<string, unknown>) {
  const res = await fetch(`${LLM}/_fake/home`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(script),
  });
  expect(res.ok).toBe(true);
}

async function clearHome() {
  await fetch(`${LLM}/_fake/home`, { method: "DELETE" }).catch(() => {});
  await fetch(`${LLM}/_fake/next`, { method: "DELETE" }).catch(() => {});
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

async function connectMail(page: Page) {
  await nav(page).getByRole("link", { name: "Files" }).click();
  await page.getByTestId("upload").setInputFiles({ name: "mail_mcp.py", mimeType: "text/x-python", buffer: mailServer });
  await expect(page.getByRole("button", { name: /mail_mcp\.py/ })).toBeVisible();

  await nav(page).getByRole("link", { name: "Connections" }).click();
  await page.getByRole("button", { name: "Add custom connection" }).click();
  const form = page.getByRole("form", { name: "New connection" });
  await form.getByLabel("Name").fill("mail");
  await form.getByLabel("Command").fill("python3");
  await form.getByLabel("Arguments").fill("mail_mcp.py");
  await form.getByRole("button", { name: "Add connection" }).click();
  await expect(page.getByTestId("server-mail")).toContainText("Connected");
}

test.afterEach(async () => {
  await clearHome();
});

test("home drafts, gap editing, send, keyboard, skip, and prepare", async ({ page }) => {
  await signUp(page);
  await connectMail(page);

  const now = Date.now();
  const startsAt = new Date(now + 25 * 60_000).toISOString();
  const endsAt = new Date(now + 70 * 60_000).toISOString();
  const savePayload = {
    messages: [
      {
        key: "thr-1:msg-1",
        thread: "thr-1",
        server: "mail",
        app: "Mail",
        sender: "Priya Shah",
        reply_to: "Priya Shah, priya@northwind.com",
        subject: "Q4 budget sign-off",
        text: "Can you confirm when you can send the final Q4 numbers?",
        received_at: new Date(now - 5 * 60_000).toISOString(),
        draft: "Hi Priya, I can send the Q4 numbers on [date].",
        basis: "Based on your Q4 notes.",
        gaps: ["date"],
      },
      {
        key: "thr-2:msg-1",
        thread: "thr-2",
        server: "mail",
        app: "Mail",
        sender: "Tom Lee",
        reply_to: "Tom Lee, tom@northwind.com",
        subject: "Launch checklist",
        text: "Are we good to publish the release notes?",
        received_at: new Date(now - 15 * 60_000).toISOString(),
        draft: "Yes, looks ready to go.",
        basis: "Based on your Slack chat on 2 Dec.",
      },
      {
        // Automated mail never waits on a reply: the app leaves it out even if the model saves it.
        key: "thr-3:msg-1",
        thread: "thr-3",
        server: "mail",
        app: "Mail",
        sender: "Google",
        reply_to: "no-reply@accounts.google.com",
        subject: "Security alert",
        text: "A new sign-in on Mac.",
        received_at: new Date(now - 2 * 60_000).toISOString(),
        draft: "Thanks.",
      },
    ],
    events: [
      {
        key: "evt-1",
        server: "mail",
        app: "Calendar",
        title: "Design review",
        starts_at: startsAt,
        ends_at: endsAt,
        location: "Room 3B",
        attendees: ["Priya Shah", "Tom Lee"],
        description: "Walk through the Home page layout.",
        link: "https://meet.example.com/design-review",
      },
    ],
    idea: {
      text: "Check Q4 numbers every Monday morning",
      prompt: "Help me set up a task every Monday at 9:00 to check Q4 numbers.",
    },
  };
  await pushHome({
    steps: [
      'tool: mcp_read {"server": "mail", "tool": "search_threads", "arguments": {}}',
      `tool: save_home ${JSON.stringify(savePayload)}`,
    ],
  });

  await nav(page).getByRole("link", { name: "Chats" }).click();
  await expect(page.getByText("To Priya Shah, priya@northwind.com")).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText("Based on your Q4 notes.")).toBeVisible();
  // The open draft says why Send is off; the row's "Needs a date" tag is for when it is closed.
  const send = page.getByRole("button", { name: /Send on Mail/ });
  await expect(send).toBeDisabled();
  await expect(send).toHaveAccessibleDescription("Fill in [date] before you send.");
  await expect(page.getByText("Fill in [date] before you send.")).toBeVisible();
  await expect(page.getByText("Needs a date")).toHaveCount(0);
  const draftBox = page.getByLabel("Your reply, drafted by your agent");
  expect(await draftBox.evaluate((el) => getComputedStyle(el.parentElement!).borderTopColor))
    .toBe(await page.evaluate(() => { const d = document.createElement("div"); d.style.color = "var(--warning)"; document.body.append(d); const c = getComputedStyle(d).color; d.remove(); return c; }));
  await expect(page.getByText("Design review")).toBeVisible();
  await expect(page.getByText(/In \d+ min/)).toBeVisible();
  await expect(page.getByText("Check Q4 numbers every Monday morning")).toBeVisible();
  await expect(page.getByText("Security alert")).toHaveCount(0);

  await shots(page, "02b-home-today");

  // Keyboard J / K moves between messages, Enter opens
  const priyaBtn = page.getByRole("button", { name: /Priya Shah/ });
  const tomBtn = page.getByRole("button", { name: /Tom Lee/ });
  await priyaBtn.focus();
  await page.keyboard.press("j");
  await expect(tomBtn).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByText("To Tom Lee, tom@northwind.com")).toBeVisible();
  await expect(priyaBtn).toContainText("Needs a date");
  await expect(page.getByText("Fill in [date] before you send.")).toHaveCount(0);
  await page.keyboard.press("k");
  await expect(priyaBtn).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByText("To Priya Shah, priya@northwind.com")).toBeVisible();

  // Go to the gap selects [date], so typing replaces it -> Send enables
  await page.getByRole("button", { name: "Go to the gap" }).click();
  await expect(draftBox).toBeFocused();
  expect(await draftBox.evaluate((el: HTMLTextAreaElement) => el.value.slice(el.selectionStart, el.selectionEnd))).toBe("[date]");
  await page.keyboard.type("Tuesday");
  await expect(draftBox).toHaveValue("Hi Priya, I can send the Q4 numbers on Tuesday.");
  await expect(page.getByText("Fill in [date] before you send.")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Go to the gap" })).toHaveCount(0);
  await expect(page.getByText("Draft ready").first()).toBeVisible();
  await expect(page.getByRole("button", { name: /Send on Mail/ })).toBeEnabled();
  await page.getByRole("button", { name: /Send on Mail/ }).click();

  await expect(page.getByText("Sent", { exact: true })).toBeVisible({ timeout: 15_000 });
  await expect(page.getByRole("link", { name: "View chat" })).toBeVisible();
  await expect(page.getByText("To Tom Lee, tom@northwind.com")).toBeVisible();

  // Skip Tom -> Tom disappears; test Change with agent first before skipping or test on Tom
  await page.getByRole("button", { name: "Change with agent" }).click();
  await expect(page.getByLabel("Message")).toHaveValue(/Are we good to publish the release notes\?/);
  await expect(page.getByLabel("Message")).toHaveValue(/Yes, looks ready to go\./);
  await expect(page).toHaveURL(/\/$/);

  await page.getByRole("button", { name: "Skip" }).click();
  await expect(tomBtn).toHaveCount(0);

  // Prepare opens a chat with event details
  await page.getByRole("button", { name: "Prepare" }).click();
  await expect(page).toHaveURL(/\/c\/\d+$/);
  await expect(page.getByTestId("user-msg")).toContainText("Design review");
  await expect(page.getByTestId("user-msg")).toContainText("Walk through the Home page layout.");
});

test("home empty waiting, undo learned, app sign-in error, and budget paused", async ({ browser, page }) => {
  await signUp(page);
  await connectMail(page);

  // Refresh returns nothing waiting and nothing on calendar
  await pushHome({ steps: ['tool: save_home {"messages": [], "events": []}'] });
  await nav(page).getByRole("link", { name: "Chats" }).click();
  await expect(page.getByText("Nothing waiting on you.")).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText("Nothing else on your calendar today.")).toBeVisible();

  // Trigger a learned note (ACF_REVIEW_INTERVAL=2 in start-acf.sh) and Undo it from Home
  await say(page, "hello");
  await expect(page.getByTestId("assistant-msg").last()).toContainText("Echo: hello");
  await say(page, "learn: memory.md | # Memory\\n- Likes green tea");
  await expect(page.getByTestId("assistant-msg").last()).toContainText("Echo: learn:");
  await expect(page.getByTestId("learned")).toBeVisible({ timeout: 15_000 });

  await nav(page).getByRole("link", { name: "Chats" }).click();
  await expect(page.getByTestId("home-agent-learned")).toBeVisible();
  await page.getByTestId("home-agent-learned").getByRole("button", { name: "Undo" }).click();
  await expect(page.getByTestId("home-agent-learned")).toHaveCount(0);

  // Add an OAuth MCP server that needs sign-in -> one line in Waiting on you
  await nav(page).getByRole("link", { name: "Connections" }).click();
  await page.getByRole("button", { name: "Add custom connection" }).click();
  const form = page.getByRole("form", { name: "New connection" });
  await form.getByLabel("Name").fill("slack");
  await form.getByLabel("Type").selectOption("http");
  await form.getByLabel("URL").fill(`http://127.0.0.1:${PORTS.oauth}/mcp`);
  await form.getByRole("button", { name: "Add connection" }).click();
  await expect(page.getByTestId("server-slack")).toContainText("Needs sign-in");

  await pushHome({ steps: ['tool: save_home {"messages": [], "events": []}'] });
  await nav(page).getByRole("link", { name: "Chats" }).click();
  await page.getByRole("button", { name: "Check now" }).click();
  // One line, in the section the app feeds, with the way out; not repeated under From your agent.
  await expect(page.getByText("Couldn't check Slack.")).toHaveCount(1, { timeout: 15_000 });
  await expect(page.getByRole("link", { name: "Sign in again." })).toHaveAttribute("href", "/connections");
  await expect(page.getByTestId("home-agent-auth")).toHaveCount(0);
  await shots(page, "02c-home-app-error");

  // Failed refresh shows error in header
  await pushHome({ error: 500 });
  await page.getByRole("button", { name: "Check now" }).click();
  await expect(page.getByText("Couldn't check your apps. Try again.")).toBeVisible({ timeout: 15_000 });

  // Budget spent -> header says Paused: your monthly AI budget is used up.
  const owner = await (await browser.newContext()).newPage();
  await owner.goto("/");
  await owner.getByLabel("Email").fill("owner@example.com");
  await owner.getByLabel("Password").fill("owner password");
  await owner.getByRole("button", { name: "Sign in" }).click();
  await expect(owner.getByRole("heading", { name: /Olivia/ })).toBeVisible();
  try {
    await owner.request.put("/api/admin/budgets", {
      data: { default_budget_micros: 1, company_cap_micros: null, allow_user_keys: false },
    });
    await page.getByRole("button", { name: "Check now" }).click();
    await expect(page.getByText("Paused: your monthly AI budget is used up.")).toBeVisible({ timeout: 15_000 });
  } finally {
    await owner.request.put("/api/admin/budgets", {
      data: { default_budget_micros: null, company_cap_micros: null, allow_user_keys: false },
    });
    await owner.close();
  }
});
