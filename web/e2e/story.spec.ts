// 过程一栏的工作记录（cz 2026-11-30《过程页设计要求》第十一节的验收清单里能用浏览器量的那几条）。
// 假后端 demo-10：两个会话、81 次模型调用、61 次工具调用，带出错、人的指导、在途的调用。
// 量的是：一屏露出几段、进度带多高且吸顶、有没有逐行的时间列与表格线、动作是不是一行、
// 三层展开各在哪、标记点得开、搜索时其余变淡、键盘走得通、与执行轨迹互跳；宽屏、中等宽度、手机各一遍。
import { expect, test, type Page } from "@playwright/test";

const TOKEN = "mock-human-token";

test.beforeEach(async ({ page, request }) => {
  await request.post("/__e2e/reset");
  await page.addInitScript((t) => {
    sessionStorage.setItem("paoding.human_token", JSON.stringify({ token: t, expires_at: Date.now() + 3600_000 }));
  }, TOKEN);
});

async function openStory(page: Page) {
  await page.goto("/p/demo-10");
  await expect(page.locator("[data-conn-label]")).toHaveText("实时");
  await page.locator('[data-task-tab="steps"]').click();
  await expect(page.locator("[data-story] [data-say]").nth(15)).toBeAttached();
}
const pageWider = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
/** 整个露在视口里的段落（章节标题不算）。 */
const visibleParas = (page: Page) => page.locator("[data-story] [data-para]").evaluateAll((els) => els.filter((e) => { const r = e.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight; }).length);

test("宽屏 1360×900：停在最新时一屏露出 8 到 20 段；自述是正文、动作一行、没有时间列与表格线", async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  await openStory(page);
  // 在做的任务默认跟到最新；量的就是打开那一刻的一屏
  await page.waitForTimeout(400);
  const n = await visibleParas(page);
  expect(n).toBeGreaterThanOrEqual(8);
  expect(n).toBeLessThanOrEqual(20);
  // 从头看也一样
  await page.locator('[data-action="story-follow"]').click();
  await page.locator("[data-task-scroll]").evaluate((e) => { e.scrollTop = 0; });
  await page.locator("[data-story] [data-para]").first().scrollIntoViewIfNeeded();
  // 每一段的动作只占一行；自述的字比动作那一行大
  const lines = await page.locator("[data-story] [data-action-line]").evaluateAll((els) => els.map((e) => e.getBoundingClientRect().height));
  expect(lines.length).toBeGreaterThan(15);
  for (const h of lines) expect(h).toBeLessThanOrEqual(30);
  const size = (sel: string) => page.locator(sel).first().evaluate((e) => parseFloat(getComputedStyle(e).fontSize));
  expect(await size("[data-story] [data-say]")).toBeGreaterThan(await size("[data-story] [data-sum]"));
  // 收着的时候没有逐行的时间、没有表格线
  expect(await page.locator("[data-story] [data-para] .tm").count()).toBe(0);
  const ruled = await page.locator("[data-story] [data-para]").evaluateAll((els) => els.filter((e) => { const s = getComputedStyle(e); return parseFloat(s.borderTopWidth) > 0 || parseFloat(s.borderBottomWidth) > 0; }).length);
  expect(ruled).toBe(0);
  expect(await pageWider(page)).toBeLessThanOrEqual(0);
});

for (const [name, width, height] of [["宽屏", 1360, 900], ["中等宽度", 1000, 800], ["手机", 390, 844]] as const) {
  test(`${name}：进度带吸顶、不高过${width <= 720 ? "两行" : " 56 像素"}；页面不被撑宽`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await openStory(page);
    await page.locator('[data-action="story-follow"]').click();
    const band = page.locator("[data-story-band]");
    await expect(band.locator("[data-band-state]")).toContainText("在做");
    await expect(band.locator("[data-band-doing]")).not.toBeEmpty();
    expect((await band.boundingBox())!.height).toBeLessThanOrEqual(width <= 720 ? 72 : 56);
    // 滚到中间：进度带还在视口里，位置不随内容走
    const mid = page.locator("[data-story] [data-para]").nth(12);
    await mid.scrollIntoViewIfNeeded();
    await page.mouse.wheel(0, 300);
    await page.waitForTimeout(200);
    const a = (await band.boundingBox())!;
    await page.mouse.wheel(0, 200);
    await page.waitForTimeout(200);
    const b = (await band.boundingBox())!;
    await expect(band).toBeInViewport({ ratio: 1 });
    expect(Math.abs(a.y - b.y)).toBeLessThanOrEqual(1);
    expect(await pageWider(page)).toBeLessThanOrEqual(0);
  });

  test(`${name}：三层展开——动作清单在动作行下面，命令与输出在同一个面板里；全部展开只到动作清单`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await openStory(page);
    await page.locator('[data-action="story-follow"]').click();
    expect(await page.locator("[data-story] [data-acts]").count()).toBe(0);
    const para = page.locator('[data-story] [data-para][data-para-type="work"]').filter({ has: page.locator('[data-flag="failed"]') }).first();
    await para.scrollIntoViewIfNeeded();
    await para.locator('[data-action="para-toggle"]').click();
    const acts = para.locator("[data-acts]");
    await expect(acts).toBeVisible();
    const line = (await para.locator("[data-action-line]").boundingBox())!;
    expect((await acts.boundingBox())!.y).toBeGreaterThanOrEqual(line.y + line.height - 1);
    // 动作清单里一条一行
    for (const h of await acts.locator("[data-action='act-toggle']").evaluateAll((els) => els.map((e) => e.getBoundingClientRect().height))) expect(h).toBeLessThanOrEqual(40);
    const bad = para.locator('[data-act][data-call-state="bad"]').first();
    await bad.locator('[data-action="act-toggle"]').click();
    const raw = bad.locator("[data-raw]");
    await expect(raw.locator("[data-raw-command]")).toBeVisible();
    await expect(raw.locator("[data-raw-output]")).toBeVisible();
    const cmd = (await raw.locator("[data-raw-command]").boundingBox())!;
    const out = (await raw.locator("[data-raw-output]").boundingBox())!;
    expect(out.y).toBeGreaterThanOrEqual(cmd.y + cmd.height - 1);                  // 命令在上、输出在下
    const code = (await raw.locator(".st-code").boundingBox())!;
    expect(cmd.y).toBeGreaterThanOrEqual(code.y - 1);
    expect(out.y + out.height).toBeLessThanOrEqual(code.y + code.height + 1);      // 同一个面板
    expect(await pageWider(page)).toBeLessThanOrEqual(0);
    // 全部展开：每一段到动作清单为止，不替人把原始输出、思考都摊开
    await page.locator('[data-action="story-collapse"]').click();
    await expect(page.locator("[data-story] [data-acts]")).toHaveCount(0);
    await page.locator('[data-action="story-expand"]').click();
    await expect(page.locator("[data-story] [data-acts]").nth(15)).toBeAttached();
    expect(await page.locator("[data-story] [data-raw]").count()).toBe(0);
    expect(await page.locator("[data-story] [data-heads]").count()).toBe(0);
    expect(await pageWider(page)).toBeLessThanOrEqual(0);
  });
}

test("标记是数出来的：点开看得到数的是哪几条；人的指导与紧跟着的自述在同一段、左边有线", async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  await openStory(page);
  await page.locator('[data-action="story-follow"]').click();
  const mark = page.locator('[data-story] [data-mark="fail-streak"]').first();
  await mark.scrollIntoViewIfNeeded();
  const n = Number(await mark.getAttribute("data-mark-n"));
  expect(n).toBeGreaterThanOrEqual(3);
  await expect(mark).toContainText(`连续失败 ${n} 次`);
  await mark.click();
  const para = mark.locator("xpath=ancestor::li[@data-para][1]");
  await expect(para.locator("[data-mark-list] [data-mark-entry]")).toHaveCount(n);
  const you = page.locator('[data-story] [data-para][data-human="hint"]').first();
  await you.scrollIntoViewIfNeeded();
  await expect(you.locator("[data-you]")).toBeVisible();
  await expect(you.locator("[data-say]").first()).toBeVisible();
  expect(await you.evaluate((e) => parseFloat(getComputedStyle(e).borderLeftWidth))).toBe(2);
  const size = (l: ReturnType<Page["locator"]>) => l.evaluate((e) => parseFloat(getComputedStyle(e).fontSize));
  expect(await size(you.locator("[data-you]"))).toBeGreaterThan(await size(page.locator('[data-story] [data-para]:not([data-human]) [data-say]').first()));
});

test("搜索与键盘：命中的照常、其余变淡；j/k 走段落、回车展开、Esc 一层一层收", async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  await openStory(page);
  await page.locator('[data-action="story-follow"]').click();
  await page.locator("[data-story-search]").fill("src/calendar/ics.py");
  await expect(page.locator("[data-story-hits]")).toContainText("段命中");
  const dim = page.locator("[data-story] [data-para].dim").first();
  const hit = page.locator("[data-story] [data-para].hit").first();
  // 变淡用的是次要字色（不调透明度，淡了也读得清）；命中的那一段照常
  const ink = (l: ReturnType<Page["locator"]>) => l.evaluate((e) => getComputedStyle(e).color);
  const dimPara = page.locator("[data-story] [data-para].dim").filter({ has: page.locator("[data-say]") }).filter({ has: page.locator("[data-sum]") }).first();
  const dimSay = dimPara.locator("[data-say]").first();
  expect(await ink(dimSay)).toBe(await ink(dimPara.locator("[data-sum]").first()));
  expect(await ink(hit.locator("[data-say]").first())).not.toBe(await ink(dimSay));
  await expect(dim).toBeAttached();
  await page.keyboard.press("Escape");
  await expect(page.locator("[data-story-search]")).toHaveValue("");
  await page.locator("[data-story] [data-chapter]").first().click({ position: { x: 5, y: 5 } });
  await page.keyboard.press("j");
  const sel = page.locator('[data-story] [data-para][data-selected="true"]');
  await expect(sel).toHaveCount(1);
  const first = await sel.getAttribute("data-para");
  await page.keyboard.press("j");
  expect(await sel.getAttribute("data-para")).not.toBe(first);
  await page.keyboard.press("k");
  expect(await sel.getAttribute("data-para")).toBe(first);
  // 走到一段有动作的（开头几段可能是事件）
  for (let i = 0; i < 6 && (await sel.locator("[data-action-line]").count()) === 0; i++) await page.keyboard.press("j");
  await page.keyboard.press("Enter");
  await expect(sel.locator("[data-acts]")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(sel.locator("[data-acts]")).toHaveCount(0);
});

test("与执行轨迹互跳：原始面板里去执行轨迹，落在结构下的那一条；那一条上回到过程里的这一段", async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  await openStory(page);
  await page.locator('[data-action="story-follow"]').click();
  const para = page.locator('[data-story] [data-para][data-para-type="work"]').filter({ has: page.locator('[data-flag="failed"]') }).first();
  const key = await para.getAttribute("data-para");
  await para.scrollIntoViewIfNeeded();
  await para.locator('[data-action="para-toggle"]').click();
  await para.locator('[data-act][data-call-state="bad"] [data-action="act-toggle"]').first().click();
  await para.locator('[data-action="story-to-exec"]').first().click();
  await expect(page.locator('[role="tabpanel"]')).toHaveAttribute("data-pane", "struct");
  const row = page.locator('[data-trace] [data-step][data-selected="true"]').first();
  await expect(row).toBeInViewport();
  await row.locator('[data-action="row-toggle"]').click();
  await row.locator('[data-action="trace-to-story"]').click();
  await expect(page.locator('[role="tabpanel"]')).toHaveAttribute("data-pane", "steps");
  await expect(page.locator(`[data-story] [data-para="${key}"]`)).toHaveAttribute("data-selected", "true");
  await expect(page.locator(`[data-story] [data-para="${key}"]`)).toBeInViewport();
});

test("会话活动面板撤掉了：页面上没有它；它的东西在进度带上——入账说明、指导与叫停；带上这些以后进度带仍不高过 56 像素", async ({ page }) => {
  for (const [width, height] of [[1360, 900], [1000, 800]] as const) {
    await page.setViewportSize({ width, height });
    await openStory(page);
    await expect(page.locator("[data-activity]")).toHaveCount(0);
    await expect(page.locator('[data-action="activity-show"]')).toHaveCount(0);
    const band = page.locator("[data-story-band]");
    await expect(band.locator("[data-band-ledger]")).toContainText("入账");
    await expect(band.locator('[data-action="band-inject"]')).toBeVisible();
    await expect(band.locator('[data-action="band-halt"]')).toBeVisible();
    expect((await band.boundingBox())!.height).toBeLessThanOrEqual(56);
    // 一行里排得下：每一块都整个在带子里，没有被挤出去或折行
    const bb = (await band.boundingBox())!;
    for (const sel of ["[data-band-state]", "[data-band-doing]", "[data-band-counts]", "[data-band-ledger]", '[data-action="story-open-exec"]', '[data-action="band-halt"]']) {
      const b = (await band.locator(sel).boundingBox())!;
      expect(b.x + b.width, sel).toBeLessThanOrEqual(bb.x + bb.width + 1);
      expect(b.height, sel).toBeLessThanOrEqual(40);
    }
    expect((await band.locator("[data-band-doing]").boundingBox())!.width, "正在做什么还有地方").toBeGreaterThan(120);
    expect(await pageWider(page)).toBeLessThanOrEqual(0);
  }
  // 从带子上叫停：确认框照常出来
  await page.locator('[data-story-band] [data-action="band-halt"]').click();
  await expect(page.locator("[data-confirm-halt]")).toBeVisible();
  await page.keyboard.press("Escape");
  // 从带子上给出指导：指导卡打开并回到页面顶上
  await page.locator('[data-story-band] [data-action="band-inject"]').click();
  await expect(page.locator('[data-action="open-inject"]')).toHaveAttribute("aria-pressed", "true");
});

test("动作行：标记紧贴动作摘要，思考与模型调用的入口靠行尾对齐；“没有说明”与动作摘要在同一行", async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  await openStory(page);
  await page.locator('[data-action="story-follow"]').click();
  const rows = await page.locator("[data-story] [data-action-line]").evaluateAll((els) => els.map((line) => {
    const box = (e: Element | null) => { if (!e) return null; const r = e.getBoundingClientRect(); return { l: r.left, r: r.right, t: r.top, b: r.bottom }; };
    const sum = box(line.querySelector("[data-sum]"));
    const first = box(line.querySelector(":scope > .st-warn, :scope > .st-mark"));
    const heads = line.querySelector<HTMLElement>('[data-action="heads-toggle"]');
    return { line: box(line)!, sum, first, heads: heads ? box(heads) : null, silent: box(line.querySelector('[data-mark="silent"]')) };
  }));
  const marked = rows.filter((r) => r.sum && r.first);
  expect(marked.length).toBeGreaterThan(5);
  // 标记离动作摘要不远（一个间距），而且在同一行
  for (const r of marked) { expect(r.first!.l - r.sum!.r).toBeLessThanOrEqual(16); expect(Math.abs((r.first!.t + r.first!.b) / 2 - (r.sum!.t + r.sum!.b) / 2)).toBeLessThanOrEqual(3); }
  // 思考与模型调用的入口：每一行都贴着同一条右边线
  const heads = rows.filter((r) => r.heads);
  expect(heads.length).toBeGreaterThan(5);
  for (const r of heads) expect(Math.abs(r.line.r - r.heads!.r)).toBeLessThanOrEqual(1);
  expect(new Set(heads.map((r) => Math.round(r.heads!.r))).size).toBe(1);
  // 没有说明：与动作摘要同一行，而且这一段只占这一行
  const silent = rows.filter((r) => r.silent);
  expect(silent.length).toBeGreaterThan(0);
  for (const r of silent) { expect(Math.abs(r.silent!.t - r.sum!.t)).toBeLessThanOrEqual(3); expect(r.line.b - r.line.t).toBeLessThanOrEqual(30); }
});

test("两个会话同时在途（demo-11）：进度带显示在途的求解，其余折成“+1 个会话”，点开才列，点了落到那个会话的章节", async ({ page }) => {
  for (const [width, height] of [[1360, 900], [390, 844]] as const) {
    await page.setViewportSize({ width, height });
    await page.goto("/p/demo-11");
    await expect(page.locator("[data-conn-label]")).toHaveText("实时");
    await page.locator('[data-task-tab="steps"]').click();
    const band = page.locator("[data-story-band]");
    await expect(band.locator("[data-band-state]")).toHaveText("求解会话在做");
    const more = band.locator('[data-action="band-others"]');
    await expect(more).toHaveText("+1 个会话");
    await expect(band.locator("[data-band-others]")).toHaveCount(0);
    expect((await band.boundingBox())!.height).toBeLessThanOrEqual(width <= 720 ? 72 : 56);
    await more.click();
    const list = band.locator("[data-band-others]");
    await expect(list).toBeInViewport({ ratio: 1 });
    await expect(list.locator("[data-band-other]")).toHaveCount(1);
    await expect(list).toContainText("复核会话");
    // 列表盖在记录上面，不把带子撑高
    expect((await band.boundingBox())!.height).toBeLessThanOrEqual(width <= 720 ? 72 : 56);
    await list.locator("[data-band-other]").click();
    await expect(list).toHaveCount(0);
    const ch = page.locator('[data-story] [data-chapter][data-selected="true"]');
    await expect(ch).toContainText("复核会话");
    await expect(ch).toBeInViewport();
    expect(await pageWider(page)).toBeLessThanOrEqual(0);
  }
});
