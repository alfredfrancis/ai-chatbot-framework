import { readFileSync } from "node:fs";
import { expect, test, type Page } from "./fixtures";
import { lastAssistant, nav, openSteps, PORTS, say, shot, signUp } from "./helpers";

const echoServer = readFileSync(new URL("../../backend/tests/fakes/echo_mcp.py", import.meta.url));

async function openConnections(page: Page) {
  await nav(page).getByRole("link", { name: "Connections" }).click();
  await expect(page.getByRole("heading", { name: "Connections", level: 1 })).toBeVisible();
}

async function addRemote(page: Page, name: string, url: string) {
  await page.getByRole("button", { name: "Add custom connection" }).click();
  const form = page.getByRole("form", { name: "New connection" });
  await form.getByLabel("Name").fill(name);
  await form.getByLabel("Type").selectOption("http");
  await form.getByLabel("URL").fill(url);
  await form.getByRole("button", { name: "Add connection" }).click();
  await expect(form).toBeHidden();
}

test("add a local MCP server with the form and use its tools", async ({ page }) => {
  await signUp(page);
  await nav(page).getByRole("link", { name: "Files" }).click();
  await page.getByTestId("upload").setInputFiles({ name: "echo_mcp.py", mimeType: "text/x-python", buffer: echoServer });
  await expect(page.getByRole("button", { name: /echo_mcp\.py/ })).toBeVisible();

  await openConnections(page);
  await expect(page.getByRole("heading", { name: "Connect your first app" })).toBeVisible();
  await page.getByRole("button", { name: "Add custom connection" }).click();
  const form = page.getByRole("form", { name: "New connection" });
  await form.getByLabel("Name").fill("calculator");
  await expect(form.getByLabel("Type")).toHaveValue("stdio");
  await form.getByLabel("Command").fill("python3");
  await form.getByLabel("Arguments").fill("echo_mcp.py");
  await form.getByLabel("Environment variables").fill("GREETING=hello");
  await shot(page, "07-connections-form");
  await form.getByRole("button", { name: "Add connection" }).click();

  const row = page.getByTestId("server-calculator");
  await expect(row).toContainText("Runs on your agent's computer · 3 tools");
  await expect(row).toContainText("Connected");
  await row.getByText("Show tools").click();
  await expect(row).toContainText("add — Add two numbers");

  // The form wrote Claude-Desktop-style JSON, visible in the JSON view.
  await page.getByRole("button", { name: "Edit as JSON" }).click();
  const json = JSON.parse(await page.getByLabel("Configuration (JSON)").inputValue());
  expect(json.mcpServers.calculator).toEqual({ command: "python3", args: ["echo_mcp.py"], env: { GREETING: "hello" } });
  await page.getByRole("button", { name: "Back to connections" }).click();
  // With a connection, the apps section is a plain list of more to add.
  await expect(page.getByRole("heading", { name: "Popular apps" })).toBeVisible();

  await nav(page).getByRole("link", { name: "New chat" }).click();
  await say(page, 'tool: mcp_call {"server": "calculator", "tool": "add", "arguments": {"a": 1234, "b": 4321}}');
  await expect(lastAssistant(page)).toHaveText("Result: 5555");
  await expect(page.getByTestId("steps-summary")).toContainText("used calculator");
  await openSteps(page);
  await expect(page.getByTestId("tool-step")).toContainText("Used calculator · add");
});

test("edit, turn off, rename and delete a connection", async ({ page }) => {
  await signUp(page);
  await openConnections(page);
  await addRemote(page, "notes", `http://127.0.0.1:${PORTS.oauth}/mcp`);
  await expect(page.getByTestId("server-notes")).toContainText("Needs sign-in");

  await page.getByRole("button", { name: "More actions for notes" }).click();
  await page.getByRole("menuitem", { name: "Edit" }).click();
  const form = page.getByRole("form", { name: "Edit notes" });
  await expect(form.getByLabel("URL")).toHaveValue(`http://127.0.0.1:${PORTS.oauth}/mcp`);
  await form.getByLabel("Name").fill("journal");
  await form.getByLabel("Headers").fill("X-Api-Key: secret");
  await page.emulateMedia({ colorScheme: "light" });
  await page.setViewportSize({ width: 390, height: 844 });
  await shot(page, "07c-connections-edit-phone-light");
  await form.getByRole("switch", { name: "Turned on" }).uncheck();
  await form.getByRole("button", { name: "Save changes" }).click();
  await expect(form).toBeHidden();

  await expect(page.getByTestId("server-notes")).toHaveCount(0);
  await expect(page.getByTestId("server-journal")).toContainText("Off");
  await page.getByRole("button", { name: "Edit as JSON" }).click();
  expect(JSON.parse(await page.getByLabel("Configuration (JSON)").inputValue()).mcpServers).toEqual({
    journal: { url: `http://127.0.0.1:${PORTS.oauth}/mcp`, headers: { "X-Api-Key": "secret" }, enabled: false },
  });
  await page.getByRole("button", { name: "Back to connections" }).click();

  // Deleting asks again inside the ⋯ menu (a bottom sheet at this phone width).
  await page.getByRole("button", { name: "More actions for journal" }).click();
  await page.getByRole("menuitem", { name: "Delete connection" }).click();
  await expect(page.getByTestId("server-journal")).toBeVisible();
  await page.getByRole("menuitem", { name: "Yes, delete this connection" }).click();
  await expect(page.getByTestId("server-journal")).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Connect your first app" })).toBeVisible();
});

test("a connection to a private network address is refused", async ({ page }) => {
  // The app connects to remote servers itself, so a member can't point it at the cloud's metadata address or
  // other internal services; only 127.0.0.1 (the fakes) is allowed in these tests (ACF_ALLOW_PRIVATE_HOSTS).
  await signUp(page);
  await openConnections(page);
  await addRemote(page, "internal", "http://169.254.169.254/mcp");
  const row = page.getByTestId("server-internal");
  await expect(row).toContainText("Not working");
  await expect(row).toContainText("169.254.169.254 is on a private network");
  await expect(row).toContainText("An administrator can allow it with ACF_ALLOW_PRIVATE_HOSTS.");
  await shot(page, "09d-connections-private-address");
});

test("form validation errors are shown", async ({ page }) => {
  await signUp(page);
  await openConnections(page);
  await page.getByRole("button", { name: "Add custom connection" }).click();
  const form = page.getByRole("form", { name: "New connection" });
  await form.getByLabel("Name").fill("bad name");
  await form.getByLabel("Command").fill("npx");
  await form.getByRole("button", { name: "Add connection" }).click();
  await expect(form.getByRole("alert")).toContainText("may only use letters");

  await form.getByLabel("Name").fill("ok");
  await form.getByLabel("Environment variables").fill("not a pair");
  await form.getByRole("button", { name: "Add connection" }).click();
  await expect(form.getByRole("alert")).toContainText("Environment variables line 1: use NAME=value");
});

test("JSON view: invalid configuration is rejected with a clear message", async ({ page }) => {
  await signUp(page);
  // The page's first load answers after the person has typed (slow connections): what they typed stays.
  let answer!: () => void;
  const held = new Promise<void>((r) => { answer = r; });
  await page.route("**/api/mcp/servers", async (route) => { await held; await route.fulfill({ json: { error: null, servers: [] } }); });
  await openConnections(page);
  await page.getByRole("button", { name: "Edit as JSON" }).click();
  await page.getByLabel("Configuration (JSON)").fill('{"mcpServers": {"x": {}}}');
  const loaded = page.waitForResponse("**/api/mcp/servers");
  answer();
  await loaded;
  await page.unroute("**/api/mcp/servers");
  await expect(page.getByLabel("Configuration (JSON)")).toHaveValue('{"mcpServers": {"x": {}}}');
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("alert")).toContainText('"x" needs either a "command"');

  await page.getByLabel("Configuration (JSON)").fill(JSON.stringify({ mcpServers: { linear: { url: "https://mcp.example.com/mcp" } } }));
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("status")).toHaveText("Saved");
  await shot(page, "07b-connections-json");
  await page.getByRole("button", { name: "Back to connections" }).click();
  await expect(page.getByTestId("server-linear")).toBeVisible();
});

test("sign in to a remote MCP server with OAuth in a popup", async ({ page }) => {
  await signUp(page);
  await openConnections(page);
  await addRemote(page, "notes", `http://127.0.0.1:${PORTS.oauth}/mcp`);
  const row = page.getByTestId("server-notes");
  await expect(row.getByRole("button", { name: "Sign in" })).toBeVisible();
  await shot(page, "08-connections-sign-in");

  const popupPromise = page.waitForEvent("popup");
  await row.getByRole("button", { name: "Sign in" }).click();
  const popup = await popupPromise;
  await expect(popup.getByRole("heading", { name: "Notes wants access" })).toBeVisible();
  await popup.getByRole("link", { name: "Allow access" }).click();
  await popup.waitForEvent("close");

  await expect(row).toContainText("Connected");
  await expect(row).toContainText("1 tool");
  await expect(row.getByRole("button", { name: "Sign out" })).toBeVisible();
  await shot(page, "09-connections-connected");

  await nav(page).getByRole("link", { name: "New chat" }).click();
  await say(page, 'tool: mcp_call {"server": "notes", "tool": "get_secret_note", "arguments": {}}');
  await expect(lastAssistant(page)).toContainText("pineapple");

  await openConnections(page);
  await page.getByTestId("server-notes").getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByTestId("server-notes").getByRole("button", { name: "Sign in" })).toBeVisible();
});

test("add a popular app in one click and sign in", async ({ page }) => {
  await signUp(page);
  await nav(page).getByRole("link", { name: "Connections" }).click();
  const apps = page.getByRole("region", { name: "Popular apps" });
  await expect(apps.getByRole("button", { name: "Connect Linear" })).toBeVisible();
  await expect(apps.getByRole("button", { name: "Connect Notion" })).toBeVisible();
  await shot(page, "09b-connections-popular-apps");

  await apps.getByRole("button", { name: "Connect Notes" }).click();
  await expect(apps.getByTestId("preset-notes")).toContainText("Added");
  await expect(apps.getByRole("button", { name: "Connect Notes" })).toHaveCount(0);

  const row = page.getByTestId("server-notes");
  const popupPromise = page.waitForEvent("popup");
  await row.getByRole("button", { name: "Sign in" }).click();
  const popup = await popupPromise;
  await popup.getByRole("link", { name: "Allow access" }).click();
  await popup.waitForEvent("close");
  await expect(row).toContainText("Connected");

  await page.getByRole("button", { name: "Edit as JSON" }).click();
  const json = JSON.parse(await page.getByLabel("Configuration (JSON)").inputValue());
  expect(json.mcpServers.notes).toEqual({ url: `http://127.0.0.1:${PORTS.oauth}/mcp` });
});

test("popular apps and the connections made from them show the app's logo, others a letter", async ({ page }) => {
  await signUp(page);
  await openConnections(page);
  const apps = page.getByRole("region", { name: "Popular apps" });
  const logo = (testId: string) => page.getByTestId(testId).locator(".tile img");
  const loaded = (testId: string) => logo(testId).evaluate((img: HTMLImageElement) => img.complete && img.naturalWidth > 0);

  await expect(logo("preset-linear")).toHaveAttribute("src", "/connections/linear.svg");
  expect(await loaded("preset-linear")).toBe(true);
  expect(await loaded("preset-stripe")).toBe(true);
  await expect(page.getByTestId("preset-canva").locator(".tile")).toHaveText("C");
  await expect(logo("preset-canva")).toHaveCount(0);
  // Decorative: the row is named by its text, the tile adds nothing to it.
  await expect(page.getByTestId("preset-linear").locator(".tile")).toHaveAttribute("aria-hidden", "true");
  await expect(logo("preset-linear")).toHaveAttribute("alt", "");

  await apps.getByRole("button", { name: "Connect Notes" }).click();
  await expect(apps.getByTestId("preset-notes")).toContainText("Added");
  await expect(logo("server-notes")).toHaveAttribute("src", "/connections/notion.svg");
  expect(await loaded("server-notes")).toBe(true);

  await addRemote(page, "wiki", `http://127.0.0.1:${PORTS.oauth}/mcp`);
  await expect(page.getByTestId("server-wiki").locator(".tile")).toHaveText("w");
  await expect(logo("server-wiki")).toHaveCount(0);
  await shot(page, "09e-connections-logos");
  await page.emulateMedia({ colorScheme: "light" });
  await shot(page, "09e-connections-logos-light");
  await page.emulateMedia({ colorScheme: "dark" });
  await page.setViewportSize({ width: 390, height: 844 });
  await shot(page, "09e-connections-logos-phone");
});

test("connect an app that takes an optional API key", async ({ page }) => {
  await signUp(page);
  await nav(page).getByRole("link", { name: "Connections" }).click();
  const apps = page.getByRole("region", { name: "Popular apps" });
  await expect(apps.getByTestId("preset-parallel")).toContainText("Parallel Search");

  // Parallel asks for its key first; Cancel goes back without adding anything.
  await apps.getByRole("button", { name: "Connect Parallel Search" }).click();
  const parallel = apps.getByRole("form", { name: "Connect Parallel Search" });
  await expect(parallel.getByLabel("Parallel API key (optional)")).toBeFocused();
  await parallel.getByRole("button", { name: "Cancel" }).click();
  await expect(parallel).toHaveCount(0);

  await apps.getByRole("button", { name: "Connect Keyed Notes" }).click();
  const form = apps.getByRole("form", { name: "Connect Keyed Notes" });
  await form.getByLabel("Notes API key (optional)").fill("notes-api-key");
  await shot(page, "09c-connections-api-key");
  await form.getByRole("button", { name: "Connect" }).click();
  await expect(apps.getByTestId("preset-notes-key")).toContainText("Added");

  // The key stands in for signing in.
  const row = page.getByTestId("server-notes-key");
  await expect(row).toContainText("Connected");
  await expect(row.getByRole("button", { name: "Sign in" })).toHaveCount(0);

  await page.getByRole("button", { name: "Edit as JSON" }).click();
  const json = JSON.parse(await page.getByLabel("Configuration (JSON)").inputValue());
  expect(json.mcpServers["notes-key"]).toEqual({
    url: `http://127.0.0.1:${PORTS.oauth}/mcp`,
    headers: { Authorization: "Bearer notes-api-key" },
  });

  await nav(page).getByRole("link", { name: "New chat" }).click();
  await say(page, 'tool: mcp_call {"server": "notes-key", "tool": "get_secret_note", "arguments": {}}');
  await expect(lastAssistant(page)).toContainText("pineapple");
});
