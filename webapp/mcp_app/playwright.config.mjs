import { defineConfig } from "@playwright/test";

const executable = process.env.MCP_TEST_CHROMIUM;
export default defineConfig({
  testDir: "./tests",
  timeout: 20000,
  use: {
    baseURL: "http://127.0.0.1:4173",
    headless: true,
    launchOptions: executable ? {
      executablePath: executable,
      args: ["--no-sandbox","--no-zygote","--disable-dev-shm-usage",
             "--use-gl=angle","--use-angle=swiftshader","--enable-unsafe-swiftshader"]
    } : {}
  },
  webServer: { command: "node tests/server.mjs", port: 4173, reuseExistingServer: false },
  workers: 1,
  reporter: "line"
});
