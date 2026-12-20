import { expect, test } from "./fixtures";
import { lastAssistant, nav, openSettings, PORTS, say, shot, signUp } from "./helpers";

test("switch to an OpenAI-compatible model server", async ({ page }) => {
  await signUp(page);
  await openSettings(page, "Computer");
  await expect(page.getByText("Local folder (development mode)").or(page.getByText("Private container"))).toBeVisible();
  await openSettings(page, "Models");
  // A key and address for OpenAI-compatible servers…
  const openai = page.getByRole("region", { name: "OpenAI" });
  await expect(openai).toContainText("No API key");
  await openai.getByRole("button", { name: "Add key" }).click();
  const key = openai.getByRole("form", { name: "OpenAI key" });
  await key.getByLabel("OpenAI server address").fill(`http://127.0.0.1:${PORTS.llm}/v1`);
  await key.getByLabel("OpenAI API key").fill("sk-local");
  await key.getByRole("button", { name: "Save OpenAI key" }).click();
  await expect(openai.getByRole("status")).toHaveText("Saved");
  await expect(openai).toContainText(`Your key is saved · http://127.0.0.1:${PORTS.llm}/v1`);
  await expect(openai).not.toContainText("No API key");
  await openai.getByRole("button", { name: "Change key" }).click();
  await expect(key.getByLabel("OpenAI API key")).toHaveAttribute("placeholder", "•••••••• (saved)");
  await key.getByRole("button", { name: "Cancel" }).click();
  // …a model that server runs, made the default.
  await openai.getByLabel("New OpenAI model id").fill("llama3");
  await openai.getByRole("button", { name: "Add model" }).click();
  await expect(openai.getByRole("switch", { name: "Use llama3" })).toBeChecked();
  await page.getByLabel("Default model", { exact: true }).selectOption({ label: "llama3" });
  await expect(page.getByRole("region", { name: "New chats" }).getByRole("status")).toHaveText("Saved");
  await shot(page, "12-settings");

  await nav(page).getByRole("link", { name: "New chat" }).click();
  await expect(page.getByLabel("Model", { exact: true })).toHaveValue("openai:llama3");
  await say(page, "run: echo via-openai");
  await expect(lastAssistant(page)).toContainText("Result: via-openai");
});

test("configure and chat with Kado Managed Free", async ({ page }) => {
  await signUp(page);
  await openSettings(page, "Models");
  const kado = page.getByRole("region", { name: "Kado" });
  await expect(kado).toContainText("No API key");
  await expect(kado.getByRole("switch", { name: "Use Kado", exact: true })).not.toBeChecked();
  await kado.getByRole("button", { name: "Add key" }).click();
  const key = kado.getByRole("form", { name: "Kado key" });
  await expect(key).toContainText("kado.so");
  await key.getByLabel("Kado API key").fill("kado_live_e2e_test");
  await key.getByRole("button", { name: "Use a custom server address" }).click();
  await key.getByLabel(/Kado server address/).fill(`http://127.0.0.1:${PORTS.llm}/v1`);
  await key.getByRole("button", { name: "Save Kado key" }).click();
  await expect(kado.getByRole("status")).toHaveText("Saved");
  await expect(kado).toContainText("Your key is saved");
  await expect(kado.getByRole("switch", { name: "Use Kado", exact: true })).toBeChecked();

  await page.getByLabel("Default model", { exact: true }).selectOption("kado:kado");
  await expect(page.getByRole("region", { name: "New chats" }).getByRole("status")).toHaveText("Saved");
  await shot(page, "12c-settings-kado");

  await nav(page).getByRole("link", { name: "New chat" }).click();
  await expect(page.getByLabel("Model", { exact: true })).toHaveValue("kado:kado");
  await say(page, "run: echo via-kado");
  await expect(lastAssistant(page)).toContainText("Result: via-kado");
});

test("configure and chat with Grok (xAI)", async ({ page }) => {
  await signUp(page);
  await openSettings(page, "Models");
  const xai = page.getByRole("region", { name: "xAI" });
  await expect(xai).toContainText("No API key");
  await expect(xai.getByRole("switch", { name: "Use Grok 4.7", exact: true })).not.toBeChecked();
  await expect(xai.getByRole("switch", { name: "Use Grok 4.3", exact: true })).not.toBeChecked();
  await xai.getByRole("button", { name: "Add key" }).click();
  const key = xai.getByRole("form", { name: "xAI key" });
  await expect(key).toContainText("console.x.ai");
  await key.getByLabel("xAI API key").fill("xai-e2e-test-key");
  await key.getByRole("button", { name: "Use a custom server address" }).click();
  await expect(key.getByLabel(/xAI server address/)).toHaveAttribute("placeholder", "https://api.x.ai/v1");
  await key.getByLabel(/xAI server address/).fill(`http://127.0.0.1:${PORTS.llm}/v1`);
  await key.getByRole("button", { name: "Save xAI key" }).click();
  await expect(xai.getByRole("status")).toHaveText("Saved");
  await expect(xai).toContainText("Your key is saved");
  await expect(xai.getByRole("switch", { name: "Use Grok 4.7", exact: true })).toBeChecked();

  await page.getByLabel("Default model", { exact: true }).selectOption("xai:grok-4.7");
  await expect(page.getByRole("region", { name: "New chats" }).getByRole("status")).toHaveText("Saved");
  await shot(page, "12d-settings-xai");

  await nav(page).getByRole("link", { name: "New chat" }).click();
  await expect(page.getByLabel("Model", { exact: true })).toHaveValue("xai:grok-4.7");
  await say(page, "show model");
  await expect(lastAssistant(page)).toContainText("grok-4.7");
  await say(page, "run: echo via-grok");
  await expect(lastAssistant(page)).toContainText("Result: via-grok");
});

test("only providers the server offers can be chosen", async ({ page }) => {
  await signUp(page);
  await openSettings(page, "Models");
  await expect(page.getByRole("region", { name: "Anthropic" })).toBeVisible();
  const more = page.getByLabel("Add a provider");
  expect(await more.locator("option").allTextContents()).not.toContain("bedrock_converse");
  // A provider added from the menu opens on its key.
  await more.selectOption("google_genai");
  await expect(page.getByRole("region", { name: "google_genai" }).getByLabel("google_genai API key")).toBeVisible();
});

test("the server's key is only offered for the server's own model", async ({ page }) => {
  await signUp(page);
  await openSettings(page, "Models");
  const region = page.getByRole("region", { name: "Anthropic" });
  await expect(region).toContainText("Uses the server's key");
  await region.getByRole("button", { name: "Use my own key" }).click();
  const anthropic = region.getByRole("form", { name: "Anthropic key" });
  await expect(anthropic.getByLabel("Anthropic API key")).toHaveAttribute("placeholder", "Using the server's key");
  // The server's own model needs no address; the field is one click away.
  await expect(anthropic.getByLabel(/server address/)).toHaveCount(0);
  await anthropic.getByRole("button", { name: "Use a custom server address" }).click();
  await anthropic.getByLabel(/server address/).fill("https://models.example.com");
  await expect(anthropic.getByLabel("Anthropic API key")).toHaveAttribute("placeholder", "Paste your API key");
  await expect(anthropic.getByText("The server's key only works with its own model provider and address.")).toBeVisible();
  await shot(page, "12b-settings-own-key");
  await anthropic.getByLabel(/server address/).fill("");
  await expect(anthropic.getByLabel("Anthropic API key")).toHaveAttribute("placeholder", "Using the server's key");
  // Another provider never gets the server's key.
  const openai = page.getByRole("region", { name: "OpenAI" });
  await openai.getByRole("button", { name: "Add key" }).click();
  await expect(openai.getByLabel("OpenAI API key")).toHaveAttribute("placeholder", "Paste your API key");
});

test("model errors are shown to the user", async ({ page }) => {
  await signUp(page);
  await openSettings(page, "Models");
  const openai = page.getByRole("region", { name: "OpenAI" });
  await openai.getByRole("button", { name: "Add key" }).click();
  await openai.getByLabel("OpenAI server address").fill("http://127.0.0.1:1/v1");
  await openai.getByLabel("OpenAI API key").fill("k");
  await openai.getByRole("button", { name: "Save OpenAI key" }).click();
  await expect(openai.getByRole("status")).toHaveText("Saved");
  await nav(page).getByRole("link", { name: "New chat" }).click();
  await page.getByLabel("Model", { exact: true }).selectOption({ label: "GPT-4.1 mini" });
  await say(page, "hi");
  await expect(page.getByRole("alert")).toContainText("Could not reach the model");
});

test("a model server address on a private network is refused", async ({ page }) => {
  await signUp(page);
  await openSettings(page, "Models");
  const openai = page.getByRole("region", { name: "OpenAI" });
  await openai.getByRole("button", { name: "Add key" }).click();
  await openai.getByLabel("OpenAI server address").fill("http://10.0.0.1:11434/v1");
  await openai.getByLabel("OpenAI API key").fill("k");
  await openai.getByRole("button", { name: "Save OpenAI key" }).click();
  await expect(openai.getByRole("alert")).toContainText("10.0.0.1 is on a private network");
  await shot(page, "12f-settings-private-model-address");
});

test.describe("phone and light mode", () => {
  test.use({ viewport: { width: 390, height: 844 }, colorScheme: "light" });
  test("works on a phone in light mode", async ({ page }) => {
    await signUp(page);
    await shot(page, "13-phone-light-home");
    await expect(nav(page)).not.toBeInViewport();
    await say(page, "run: echo phone");
    await expect(lastAssistant(page)).toContainText("Result: phone");
    await shot(page, "14-phone-light-chat");
    await page.getByRole("button", { name: "Open menu" }).click();
    await nav(page).getByRole("link", { name: "Skills" }).click();
    await expect(page.getByRole("heading", { name: "Skills" })).toBeVisible();
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
    expect(overflow).toBe(false);
  });
});

test("settings show which version is running", async ({ page }) => {
  await signUp(page);
  await openSettings(page);
  const version = page.getByTestId("app-version");
  await expect(version).toHaveText(/^AI Chatbot Framework \d+\.\d+\.\d+/);
  await version.scrollIntoViewIfNeeded();
  await shot(page, "73-settings-version");
});
