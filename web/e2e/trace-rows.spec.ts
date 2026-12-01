// 过程列表与会话活动面板的排版（cz 2026-12-01 实战报告的问题）：原来一条记录占四行，种类标签与“看执行记录”
// 被挤成一个字一行。这里用真浏览器量：每条只占一行、种类一栏不塌、标签与按钮不竖排、长命令不把页面撑宽；
// 宽屏与手机各量一遍。假后端 demo-9 是一场长会话（长命令、多行命令、出错、截断、连续同类）。
import { expect, test, type Page } from "@playwright/test";

const TOKEN = "mock-human-token";

test.beforeEach(async ({ page, request }) => {
  await request.post("/__e2e/reset");
  await page.addInitScript((t) => {
    sessionStorage.setItem("paoding.human_token", JSON.stringify({ token: t, expires_at: Date.now() + 3600_000 }));
  }, TOKEN);
});

async function openSteps(page: Page) {
  await page.goto("/p/demo-9");
  await expect(page.locator("[data-conn-label]")).toHaveText("实时");
  // 一次调用一行的清单现在是「结构」下的执行轨迹（过程一栏改成了工作记录，见 story.spec.ts）
  await page.locator('[data-task-tab="struct"]').click();
  await page.locator('[data-action="struct-trace"]').click();
  await expect(page.locator("[data-trace] [data-run]")).toHaveCount(3);
}
/** 一组元素的外框。 */
const boxes = (page: Page, sel: string) => page.locator(sel).evaluateAll((els) => els.map((e) => { const r = e.getBoundingClientRect(); return { w: r.width, h: r.height, t: (e.textContent ?? "").trim() }; }));
const pageWider = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - innerWidth);

for (const [name, width, height] of [["宽屏", 1360, 900], ["中等宽度", 1000, 800], ["手机", 390, 844]] as const) {
  test(`${name}：执行轨迹里每条一行，种类一栏不塌，标记与状态不竖排，页面不被撑宽`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await openSteps(page);
    const lines = await boxes(page, "[data-trace] .tr-line");
    expect(lines.length).toBeGreaterThan(25);
    for (const b of lines) expect(b.h, b.t).toBeLessThanOrEqual(40);              // 一行：34 像素上下
    // 行里每一块都只有一行高（竖排时会是几十上百像素）
    for (const sel of [".tr-kind", ".tr-brief", ".tr-meta", ".tr-flag", ".tr-st", ".tr-count", ".tm"]) {
      for (const b of await boxes(page, `[data-trace] .tr-line ${sel}`)) expect(b.h, `${sel} ${b.t}`).toBeLessThanOrEqual(36);
    }
    // 种类一栏：宽屏有图标加词，宽度固定；手机只留图标
    const kinds = await boxes(page, "[data-trace] .tr-line .tr-kind");
    expect(new Set(kinds.map((b) => Math.round(b.w))).size).toBe(1);
    expect(kinds[0].w).toBeGreaterThanOrEqual(width <= 720 ? 14 : 60);
    // 状态与标记整个露在行里（没有被摘要挤出去）
    const flag = page.locator('[data-trace] [data-flags~="truncated"] [data-flag="truncated"]');
    await flag.scrollIntoViewIfNeeded();
    await expect(flag).toBeInViewport({ ratio: 1 });
    await expect(page.locator('[data-trace] [data-flags~="truncated"] [data-call-state="bad"]')).toBeInViewport({ ratio: 1 });
    expect(await pageWider(page)).toBeLessThanOrEqual(0);
  });

  test(`${name}：点开一行，全文在这一行下面换行排开；别的行不动；页面不被撑宽`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await openSteps(page);
    const row = page.locator('[data-trace] [data-call-state="now"]').locator("xpath=ancestor::li[@data-step][1]");
    await row.locator(".tr-line").click();
    await expect(row.locator("[data-call-command]")).toContainText("fromisoformat");
    const cmd = (await row.locator("[data-call-command]").boundingBox())!;
    const line = (await row.locator(".tr-line").boundingBox())!;
    expect(cmd.y).toBeGreaterThanOrEqual(line.y + line.height - 1);                // 在行的下面
    expect(cmd.height).toBeGreaterThan(40);                                         // 多行命令排开了
    expect(cmd.x + cmd.width).toBeLessThanOrEqual(line.x + line.width + 1);
    for (const b of await boxes(page, "[data-trace] .tr-line")) expect(b.h).toBeLessThanOrEqual(40);
    // 组：点开逐条看，成员也是一行一条
    const run = page.locator("[data-trace] [data-run]").first();
    await run.locator(".tr-line").first().click();
    await expect(run.locator('[data-step][data-tool="Read"]')).toHaveCount(10);
    for (const b of await boxes(page, "[data-trace] [data-run] .tr-line")) expect(b.h).toBeLessThanOrEqual(40);
    expect(await pageWider(page)).toBeLessThanOrEqual(0);
  });

  test(`${name}：会话活动面板里每次调用一行，“看执行记录”“未入账”不竖排`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await page.goto("/p/demo-9");
    await expect(page.locator("[data-activity] [data-act='call']").first()).toBeVisible();
    const all = page.locator('[data-action="activity-all"]');
    if (await all.count()) await all.click();
    await expect(page.locator('[data-activity] [data-act="run"]')).toHaveCount(3);
    for (const b of await boxes(page, "[data-activity] .act-line")) expect(b.h, b.t).toBeLessThanOrEqual(34);
    const chips = await boxes(page, '[data-activity] [data-action="act-evidence"], [data-activity] [data-act-pending], [data-activity] .act-tool, [data-activity] .act-count');
    expect(chips.length).toBeGreaterThan(8);
    for (const b of chips) { expect(b.h, b.t).toBeLessThanOrEqual(30); expect(b.w, b.t).toBeGreaterThan(20); }
    // 点开出错的那次：结果在行下面
    const bad = page.locator('[data-activity] [data-act="call"][data-state="bad"]').first();
    await bad.locator('[data-action="act-toggle"]').click();
    await expect(bad.locator("[data-act-out]")).toContainText("AssertionError");
    expect(await pageWider(page)).toBeLessThanOrEqual(0);
  });
}
