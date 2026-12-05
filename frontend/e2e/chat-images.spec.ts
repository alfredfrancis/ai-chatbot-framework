import { expect, test } from "@playwright/test";
import { lastAssistant, say, shot, signUp } from "./helpers";

const CHART = '<svg xmlns="http://www.w3.org/2000/svg" width="240" height="120"><rect width="240" height="120" fill="#4a946a"/></svg>';

test("a reply shows workspace images inline and links workspace files so they open", async ({ page }) => {
  await signUp(page);
  await say(page, `tool: write ${JSON.stringify({ path: "shots/step 1.svg", content: CHART })}\ntool: write ${JSON.stringify({ path: "shots/notes.txt", content: "Soak the rice." })}`);
  await expect(lastAssistant(page)).toContainText("Result: Wrote");
  await expect(page.getByRole("button", { name: "Stop" })).toHaveCount(0);

  await say(page, [
    "reply: Here is the first step:",
    "",
    "![Frying the onions](file:///workspace/shots/step%201.svg)",
    "",
    "Notes are in [notes.txt](file:///workspace/shots/notes.txt), the recipe is on [the site](https://example.com/biryani).",
  ].join("\n"));
  const reply = lastAssistant(page);
  const img = reply.getByRole("img", { name: "Frying the onions" });
  await expect(img).toHaveAttribute("src", /path=shots%2Fstep%201\.svg/);
  await expect.poll(() => img.evaluate((el: HTMLImageElement) => el.naturalWidth)).toBeGreaterThan(0);

  const file = reply.getByRole("link", { name: "notes.txt" });
  await expect(file).toHaveAttribute("href", /path=shots%2Fnotes\.txt/);
  await expect(file).toHaveAttribute("target", "_blank");
  const web = reply.getByRole("link", { name: "the site" });
  await expect(web).toHaveAttribute("href", "https://example.com/biryani");
  await expect(web).toHaveAttribute("target", "_blank");

  // The link really opens the file
  const res = await page.request.get((await file.getAttribute("href"))!);
  expect(await res.text()).toBe("Soak the rice.");
  await web.scrollIntoViewIfNeeded();
  await shot(page, "91-chat-image");

  // Phone width: the image fits the column
  await page.setViewportSize({ width: 390, height: 844 });
  const box = await img.boundingBox();
  expect(box!.x + box!.width).toBeLessThanOrEqual(390);
});
