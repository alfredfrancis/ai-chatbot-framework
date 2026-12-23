import { expect, test } from "./fixtures";
import { lastAssistant, nav, openSettings, openSteps, PORTS, say, shot, signUp } from "./helpers";

const QUESTIONS = {
  urgent: { type: "noul", instructions: "Does this need a reply today?" },
  team: { type: "choice", instructions: "Which team handles it?", criteria: { billing: "Charges", support: "Bugs" } },
};
const decide = (args: object) => `tool: mcp_call ${JSON.stringify({ server: "system", tool: "decide", arguments: args })}`;

test("the agent asks a decision model, with the Kado key and an OpenRouter one", async ({ page }) => {
  await signUp(page);
  await openSettings(page, "Models");

  // Kado's decision model is listed, off until Kado has a key, and never a default chat model.
  const kado = page.getByRole("region", { name: "Kado" });
  await expect(kado.getByTestId("model-row").filter({ hasText: "Kado Decisions" })).toContainText("Decision model");
  await expect(kado.getByRole("switch", { name: "Use Kado Decisions" })).not.toBeChecked();
  await kado.getByRole("button", { name: "Add key" }).click();
  const key = kado.getByRole("form", { name: "Kado key" });
  await key.getByLabel("Kado API key").fill("kado_live_e2e_decide");
  await key.getByRole("button", { name: "Use a custom server address" }).click();
  await key.getByLabel(/Kado server address/).fill(`http://127.0.0.1:${PORTS.llm}/v1`);
  await key.getByRole("button", { name: "Save Kado key" }).click();
  await expect(kado.getByRole("switch", { name: "Use Kado Decisions" })).toBeChecked();
  await expect(page.getByLabel("Default model", { exact: true }).getByRole("option", { name: "Kado Decisions" })).toHaveCount(0);

  // OpenRouter is a provider of decision models only: what is added there is a decision model.
  await page.getByLabel("Add a provider").selectOption("openrouter");
  const added = page.getByRole("region", { name: "openrouter" });
  await added.getByLabel("openrouter API key").fill("sk-or-e2e");
  await added.getByRole("button", { name: "Use a custom server address" }).click();
  await added.getByLabel(/openrouter server address/).fill(`http://127.0.0.1:${PORTS.llm}/api/v1`);
  await added.getByRole("button", { name: "Save openrouter key" }).click();
  const openrouter = page.getByRole("region", { name: "OpenRouter" });
  await expect(openrouter).toContainText("Your key is saved");
  await openrouter.getByLabel("New OpenRouter model id").fill("typesafe/jev-latest");
  await openrouter.getByRole("button", { name: "Add model" }).click();
  const jev = openrouter.getByTestId("model-row").filter({ hasText: "typesafe/jev-latest" });
  await expect(jev).toContainText("Decision model");
  await expect(jev).toContainText("yes-or-no, pick-one and rating questions");
  await expect(openrouter.getByRole("switch", { name: "Use typesafe/jev-latest" })).toBeChecked();
  await shot(page, "12d-settings-decision-models");

  // In a chat the decision models aren't offered, and the agent's `decide` answers with probabilities.
  await nav(page).getByRole("link", { name: "New chat" }).click();
  await expect(page.getByLabel("Model", { exact: true }).getByRole("option", { name: "Kado Decisions" })).toHaveCount(0);
  await say(page, decide({ state: "I was charged twice.", questions: QUESTIONS }));
  await expect(lastAssistant(page)).toContainText('"model": "kado:kado-decisions"');
  await expect(lastAssistant(page)).toContainText('"choice": "billing"');
  await openSteps(page);
  await expect(page.getByTestId("tool-step").last()).toContainText("Used system · decide");
  await shot(page, "12e-agent-decides");

  await say(page, decide({ state: "x", questions: QUESTIONS, model: "openrouter:typesafe/jev-latest" }));
  await expect(lastAssistant(page)).toContainText('"model": "openrouter:typesafe/jev-latest"');

  // An error is one plain sentence, never the provider's answer.
  await say(page, decide({ state: "fail:429", questions: QUESTIONS }));
  await expect(lastAssistant(page)).toContainText("Kado is rate limited right now");
  await expect(lastAssistant(page)).not.toContainText("PROVIDER-SECRET");

  // A call that lost its app's name: the step still reads as words, and the agent learns where the name went.
  await say(page, `tool: mcp_call ${JSON.stringify({ arguments: { state: "x", questions: QUESTIONS, server: "system", tool: "decide" } })}`);
  await expect(lastAssistant(page)).toContainText("belongs next to");
  await openSteps(page);
  await expect(page.getByTestId("tool-step").last()).toContainText("Used a connected app");
  await expect(page.getByTestId("tool-step").last()).not.toContainText("undefined");
  await shot(page, "12g-misplaced-app-name");

  // A call whose JSON is broken: the step still reads as words, and says what was wrong and what was sent.
  await say(page, `tool: mcp_call {"server": "system", "tool": "decide", "arguments": {"state": "say "hi""}}`);
  await expect(lastAssistant(page)).toContainText("not valid JSON");
  await openSteps(page);
  const broken = page.getByTestId("tool-step").last();
  await expect(broken).toContainText("Used a connected app");
  await expect(broken).not.toContainText("undefined");
  if ((await broken.getAttribute("aria-expanded")) !== "true") await broken.click();
  await expect(page.locator(".step-output").last()).toContainText("You sent:");
  await shot(page, "12h-broken-call-json");
});

test("decision models read well on a phone, in light", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
  await signUp(page);
  await openSettings(page, "Models");
  const kado = page.getByRole("region", { name: "Kado" });
  await kado.getByRole("button", { name: "Add key" }).click();
  await kado.getByLabel("Kado API key").fill("kado_live_e2e_phone");
  await kado.getByRole("button", { name: "Save Kado key" }).click();
  await expect(kado).toContainText("Your key is saved");
  await page.setViewportSize({ width: 390, height: 844 });
  const row = kado.getByTestId("model-row").filter({ hasText: "Kado Decisions" });
  await row.scrollIntoViewIfNeeded();
  await expect(row.getByRole("switch", { name: "Use Kado Decisions" })).toBeChecked();
  const box = await row.boundingBox();
  expect(box && box.x + box.width).toBeLessThanOrEqual(390); // nothing runs off the screen
  await shot(page, "12f-phone-light-decision-model");
});
