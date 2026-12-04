import { fileURLToPath } from "node:url";
import { defineConfig, devices } from "@playwright/test";

const root = fileURLToPath(new URL("..", import.meta.url));
const py = process.env.PYTHON ?? `${root}.venv/bin/python`;
// Other ports let two checkouts run their suites at once (start-acf.sh reads ACF_PORT and FAKE_LLM_PORT too).
const app = process.env.ACF_PORT ?? "8765";
const llm = process.env.FAKE_LLM_PORT ?? "9100";
const oauth = process.env.OAUTH_MCP_PORT ?? "9200";

export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: `http://127.0.0.1:${app}`,
    trace: "off",
    screenshot: "only-on-failure",
    deviceScaleFactor: 2,
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], viewport: { width: 1280, height: 800 }, deviceScaleFactor: 2, colorScheme: "dark" } }],
  webServer: [
    {
      command: `"${py}" -m tests.fakes.fake_llm --port ${llm}`,
      cwd: `${root}backend`,
      url: `http://127.0.0.1:${llm}/_requests`,
      reuseExistingServer: !process.env.CI,
    },
    {
      command: `"${py}" -m tests.fakes.oauth_mcp --port ${oauth}`,
      cwd: `${root}backend`,
      url: `http://127.0.0.1:${oauth}/.well-known/oauth-authorization-server`,
      reuseExistingServer: !process.env.CI,
    },
    {
      command: "bash e2e/start-acf.sh",
      url: `http://127.0.0.1:${app}/api/health`,
      reuseExistingServer: false,
      timeout: 60_000,
    },
  ],
});
