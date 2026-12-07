// 浏览器测试（P2-2）：驾驶舱、审批卡、时间轴回放、窄屏。npm run e2e。
import { defineConfig, devices } from "@playwright/test";

const port = 4317;
export default defineConfig({
  testDir: "e2e",
  fullyParallel: false,
  workers: 1,                                   // 共用一个假后端；每个用例开头 reset
  retries: 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  // 执行图在页内放不下一张读得清的图时会自己铺满窗口（盖住页面别的部分）。别的用例测的是页内的行为，
  // 所以缺省带着“留在页内”的记号（等于用户退出过一次全屏）；铺满的缺省行为在 exec-graph.spec.ts 里去掉这个记号单独测。
  use: { baseURL: `http://127.0.0.1:${port}`, trace: "off", viewport: { width: 1360, height: 900 }, storageState: { cookies: [], origins: [{ origin: `http://127.0.0.1:${port}`, localStorage: [{ name: "paoding.exec_graph.stay_in_page", value: "1" }] }] } },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], viewport: { width: 1360, height: 900 } } }],
  webServer: { command: `npx tsx e2e/server.ts`, url: `http://127.0.0.1:${port}/`, env: { PORT: String(port) }, reuseExistingServer: !process.env.CI, timeout: 30_000 },
});
