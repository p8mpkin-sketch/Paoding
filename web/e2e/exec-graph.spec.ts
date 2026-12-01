// 执行图（结构栏）在真浏览器里的行为：第一次打开整张图收进画布；滚轮平移、按住 Ctrl 滚轮缩放；
// 用户动过之后图再长视角也不动；在做的那一步不在视野里时边上有标可以过去；检视是抽屉、不盖住选中的节点；
// 可全屏；节点里的字不竖排、不把页面撑宽。假后端 demo-10 是同规模的示例（两个会话、81 次模型调用、61 次工具调用，带出错、人的指导、在途）。
import { expect, test, type Page } from "@playwright/test";

const TOKEN = "mock-human-token";

test.beforeEach(async ({ page, request }) => {
  await request.post("/__e2e/reset");
  await page.addInitScript((t) => {
    sessionStorage.setItem("paoding.human_token", JSON.stringify({ token: t, expires_at: Date.now() + 3600_000 }));
  }, TOKEN);
});

async function openGraph(page: Page, pid: string | null = "demo-10") {
  if (pid) {
    await page.goto(`/p/${pid}`);
    await expect(page.locator("[data-conn-label]")).toHaveText("实时");
  }
  await page.locator('[data-task-tab="struct"]').click();
  const exec = page.locator('[data-action="struct-exec"]');
  if ((await exec.getAttribute("aria-pressed")) !== "true") await exec.click();
  await expect(page.locator("[data-exec-graph] [data-node]").first()).toBeVisible();
  await page.waitForTimeout(400);                                   // 适应窗口的那一下
}
type Box = { x: number; y: number; w: number; h: number; t: string };
const rects = (page: Page, sel: string) => page.locator(sel).evaluateAll((els) => els.map((e) => { const r = e.getBoundingClientRect(); return { x: r.x, y: r.y, w: r.width, h: r.height, t: e.getAttribute("data-node-name") ?? "" }; })) as Promise<Box[]>;
const stageOf = async (page: Page) => (await rects(page, ".xg-stage"))[0];
const view = (page: Page) => page.locator("[data-graph-canvas]").evaluate((e) => ({ zoom: Number((e as HTMLElement).dataset.zoom), x: Number((e as HTMLElement).dataset.vx), y: Number((e as HTMLElement).dataset.vy) }));
const inside = (a: Box, b: Box, slack = 1) => a.x >= b.x - slack && a.y >= b.y - slack && a.x + a.w <= b.x + b.w + slack && a.y + a.h <= b.y + b.h + slack;
const pageWider = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - innerWidth);

for (const [name, width, height] of [["宽屏", 1360, 900], ["中等宽度", 1000, 800], ["手机", 390, 844]] as const) {
  test(`${name}：第一次打开，整张图都在画布里；画布占住面板；节点两行、互不重叠；页面不被撑宽`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await openGraph(page);
    const stage = await stageOf(page);
    expect(stage.h).toBeGreaterThanOrEqual(height - (width > 1100 ? 331 : 393));                    // 不再是底部一条
    expect(stage.w).toBeGreaterThan(width * (width > 1100 ? 0.6 : 0.85));
    // 打开的那一下画布整个在页面的可见范围里，不用先滚页面
    const port = (await rects(page, "[data-task-scroll]"))[0];
    expect(inside(stage, port, 2)).toBe(true);
    // 也不被底下浮着的输入条盖住
    const dock = await page.locator("#tk-dock-in").boundingBox();
    if (dock && dock.y < height) expect(stage.y + stage.h).toBeLessThanOrEqual(dock.y);
    const nodes = await rects(page, "[data-exec-graph] [data-node]");
    // 同规模示例第一次打开是骨架：不超过 30 个节点
    await expect(page.locator("[data-exec-graph]")).toHaveAttribute("data-level", "skeleton");
    expect(nodes.length).toBeGreaterThan(15);
    expect(nodes.length).toBeLessThanOrEqual(30);
    for (const n of nodes) expect(inside(n, stage), n.t).toBe(true);
    for (const b of await rects(page, "[data-exec-graph] [data-box]")) expect(inside(b, stage)).toBe(true);
    // 二维：不是一条横带
    expect(new Set(nodes.map((n) => Math.round(n.y))).size).toBeGreaterThan(3);
    expect(new Set(nodes.map((n) => Math.round(n.x))).size).toBeGreaterThan(1);
    // 同一倍率下节点一样大、宽大于高（字是横排的），两两不重叠
    const zoom = (await view(page)).zoom;
    for (const n of nodes) { expect(Math.abs(n.w - 184 * zoom)).toBeLessThan(1.5); expect(Math.abs(n.h - 48 * zoom)).toBeLessThan(1.5); }
    for (let i = 0; i < nodes.length; i++) for (let j = i + 1; j < nodes.length; j++) {
      const a = nodes[i], b = nodes[j];
      expect(a.x < b.x + b.w - 0.5 && b.x < a.x + a.w - 0.5 && a.y < b.y + b.h - 0.5 && b.y < a.y + a.h - 0.5, `${a.t} / ${b.t}`).toBe(false);
    }
    // 节点里的两行字各只有一行高
    for (const sel of [".xg-n-1", ".xg-n-2"]) for (const b of await rects(page, `[data-exec-graph] ${sel}`)) expect(b.h).toBeLessThanOrEqual(20 * zoom + 1);
    expect(await pageWider(page)).toBeLessThanOrEqual(0);
    expect(await page.locator("[data-exec-graph]").getAttribute("data-touched")).toBe("false");
  });
}

test("滚轮平移、按住 Ctrl 滚轮缩放；动过之后“跟到最新”自己关掉；“适应窗口”收回来", async ({ page }) => {
  await openGraph(page);
  const stage = await stageOf(page);
  const v0 = await view(page);
  await page.mouse.move(stage.x + stage.w / 2, stage.y + stage.h / 2);
  await expect(page.locator('[data-action="xg-follow"]')).toHaveAttribute("aria-pressed", "true");
  await page.mouse.wheel(0, 240);
  await expect.poll(async () => (await view(page)).y).toBeLessThan(v0.y - 100);
  const v1 = await view(page);
  expect(v1.zoom).toBe(v0.zoom);                                    // 普通滚轮只平移
  await expect(page.locator("[data-exec-graph]")).toHaveAttribute("data-touched", "true");
  await expect(page.locator('[data-action="xg-follow"]')).toHaveAttribute("aria-pressed", "false");
  const top = await page.evaluate(() => document.querySelector("[data-task-scroll]")?.scrollTop ?? 0);
  await page.keyboard.down("Control");
  await page.mouse.wheel(0, -300);
  await page.keyboard.up("Control");
  await expect.poll(async () => (await view(page)).zoom).toBeGreaterThan(v1.zoom);
  // 在画布上滚，页面自己不跟着滚
  expect(await page.evaluate(() => document.querySelector("[data-task-scroll]")?.scrollTop ?? 0)).toBe(top);
  await page.locator('[data-action="xg-zoom-in"]').click();
  await page.locator('[data-action="xg-fit"]').click();
  await expect.poll(async () => (await view(page)).zoom).toBeCloseTo(v0.zoom, 2);
  await expect(page.locator("[data-exec-graph]")).toHaveAttribute("data-touched", "false");
  for (const n of await rects(page, "[data-exec-graph] [data-node]")) expect(inside(n, stage), n.t).toBe(true);
});

test("拖动平移；在做的那一步不在视野里时边上有个标，点它过去；点节点滑出检视，选中的节点不被抽屉盖住", async ({ page }) => {
  await openGraph(page);
  const stage = await stageOf(page);
  await page.locator('[data-action="xg-zoom-in"]').click();
  await page.locator('[data-action="xg-zoom-in"]').click();
  await page.waitForTimeout(300);
  // 往下拖：在做的那一步（最后一步）出了视野
  await page.mouse.move(stage.x + 30, stage.y + 30);
  await page.mouse.down();
  await page.mouse.move(stage.x + 30, stage.y + stage.h - 20, { steps: 8 });
  await page.mouse.up();
  const away = page.locator('[data-action="xg-goto-live"]');
  await expect(away).toBeVisible();
  expect(inside((await rects(page, '[data-action="xg-goto-live"]'))[0], stage)).toBe(true);
  // 放大了、图看不全：小地图出来
  await expect(page.locator(".react-flow__minimap")).toBeVisible();
  // 标与小地图不叠在一起
  const [tag] = await rects(page, '[data-action="xg-goto-live"]'), [map] = await rects(page, ".react-flow__minimap");
  expect(tag.x < map.x + map.w && map.x < tag.x + tag.w && tag.y < map.y + map.h && map.y < tag.y + tag.h).toBe(false);
  await away.click();
  await expect(away).toBeHidden();
  const now = (await rects(page, '[data-node-state="now"]'))[0];
  expect(inside(now, stage)).toBe(true);
  // 点最右边的一个节点：抽屉盖在右侧，节点被平移到抽屉左边
  const nodes = await rects(page, "[data-exec-graph] [data-node]");
  const right = nodes.filter((n) => inside(n, stage)).sort((a, b) => b.x - a.x)[0];
  await page.mouse.click(right.x + 20, right.y + right.h / 2);
  const insp = page.locator("[data-exec-inspect]");
  await expect(insp).toBeVisible();
  const drawer = (await rects(page, "[data-exec-inspect]"))[0];
  expect(inside(drawer, stage)).toBe(true);
  await expect.poll(async () => { const s = (await rects(page, '[data-node][aria-pressed="true"]'))[0]; return s.x + s.w <= drawer.x + 1 && s.x >= stage.x - 1; }).toBe(true);
  await page.locator('[data-action="xg-insp-close"]').click();
  await expect(insp).toBeHidden();
});

test("用户动过之后，图再长视角也不动；没动过的，图长了仍然整张收在画布里", async ({ page, request }) => {
  // 演示题（严格判定）会随 /__e2e/step 往前走，执行图跟着长
  const grow = async () => { let n = 0; for (let i = 0; i < 4; i++) if ((await (await request.post("/__e2e/step")).json()).moved) n++; return n; };
  await page.goto("/p/demo-1");
  await expect(page.locator("[data-conn-label]")).toHaveText("实时");
  // 演示题停在等人审批：先在卡上批准，剧本才能往下走
  await page.locator("[data-todo-item] button").filter({ hasText: "审批" }).first().click();
  await page.locator('[data-card="approval"] [data-action="approve"]').click();
  await expect(page.locator("[data-todo-item]").filter({ hasText: "审批" })).toHaveCount(0);
  await openGraph(page, null);
  const count = () => page.locator("[data-exec-graph]").evaluate((e) => Number((e as HTMLElement).dataset.nodes));
  const n0 = await count();
  expect(await grow()).toBeGreaterThan(0);
  await expect.poll(count).toBeGreaterThan(n0);
  await page.waitForTimeout(400);
  const stage = await stageOf(page);
  for (const n of await rects(page, "[data-exec-graph] [data-node]")) expect(inside(n, stage), n.t).toBe(true);
  // 动一下
  await page.mouse.move(stage.x + stage.w / 2, stage.y + stage.h / 2);
  await page.mouse.wheel(0, 120);
  await expect(page.locator("[data-exec-graph]")).toHaveAttribute("data-touched", "true");
  await page.waitForTimeout(300);
  const v1 = await view(page), n1 = await count();
  const per = await page.locator("[data-graph-canvas]").getAttribute("data-per-row");
  expect(await grow()).toBeGreaterThan(0);
  await expect.poll(count).toBeGreaterThan(n1);
  await page.waitForTimeout(500);
  expect(await view(page)).toEqual(v1);
  expect(await page.locator("[data-graph-canvas]").getAttribute("data-per-row")).toBe(per);     // 每行排几个也钉住了，不在眼前重排
});

test("全屏：画布铺满窗口，重新适应；Esc 退出", async ({ page }) => {
  await openGraph(page);
  const before = await stageOf(page);
  await page.locator('[data-action="xg-full"]').click();
  await expect(page.locator("[data-exec-graph]")).toHaveAttribute("data-full", "true");
  await page.waitForTimeout(400);
  const full = await stageOf(page);
  expect(full.w).toBeGreaterThan(1300);
  expect(full.h).toBeGreaterThan(800);
  expect(full.w * full.h).toBeGreaterThan(before.w * before.h * 1.5);
  for (const n of await rects(page, "[data-exec-graph] [data-node]")) expect(inside(n, full), n.t).toBe(true);
  await page.keyboard.press("Escape");
  await expect(page.locator("[data-exec-graph]")).toHaveAttribute("data-full", "false");
});

test("画布连同图库单独成一块：不打开结构就不取", async ({ page }) => {
  const got: string[] = [];
  page.on("response", (r) => { if (/ExecCanvas.*\.js$/.test(r.url())) got.push(r.url()); });
  await page.goto("/p/demo-9");
  await expect(page.locator("[data-conn-label]")).toHaveText("实时");
  await page.locator('[data-task-tab="steps"]').click();
  await expect(page.locator("[data-story]")).toBeVisible();
  expect(got).toEqual([]);
  await page.locator('[data-task-tab="struct"]').click();
  await expect(page.locator("[data-exec-graph] [data-node]").first()).toBeVisible();
  expect(got).toHaveLength(1);
  // 那行图库的署名小字关掉了
  await expect(page.locator(".react-flow__attribution")).toHaveCount(0);
});

test("两头定位：过程里一段“在执行图里看”，图上那个节点被选中、带进视野；检视里“在过程里定位”落到执行轨迹的那一条", async ({ page }) => {
  await page.goto("/p/demo-10");
  await expect(page.locator("[data-conn-label]")).toHaveText("实时");
  await page.locator('[data-task-tab="steps"]').click();
  const to = page.locator('[data-story] [data-action="story-to-graph"]').nth(5);
  await to.scrollIntoViewIfNeeded();
  await to.click();
  await expect(page.locator("[data-exec-graph]")).toHaveAttribute("data-inspect", "node");
  const stage = await stageOf(page), insp = page.locator("[data-exec-inspect]");
  await expect(insp).toBeVisible();
  const drawer = (await rects(page, "[data-exec-inspect]"))[0];
  await expect.poll(async () => { const s = (await rects(page, '[data-node][aria-pressed="true"]'))[0]; return !!s && inside(s, stage) && s.x + s.w <= drawer.x + 1; }).toBe(true);
  await page.locator('[data-action="xg-locate"]').click();
  await expect(page.locator('[data-action="struct-trace"]')).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator('[data-trace] [data-step][data-selected="true"]').first()).toBeVisible();
});

test("验收：同规模示例 1440×900 第一次打开，骨架不超过 30 个节点、适应窗口后不低于 0.8 倍；三层来回切，展开一组再收起", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openGraph(page);
  const g = page.locator("[data-exec-graph]");
  await expect(g).toHaveAttribute("data-level", "skeleton");
  const skeleton = Number(await g.getAttribute("data-nodes"));
  expect(skeleton).toBeLessThanOrEqual(30);
  expect((await view(page)).zoom).toBeGreaterThanOrEqual(0.8);
  const stage = await stageOf(page);
  for (const n of await rects(page, "[data-exec-graph] [data-node]")) expect(inside(n, stage), n.t).toBe(true);
  // 组上的字：两行以内，不溢出节点
  const zoom = (await view(page)).zoom;
  for (const b of await rects(page, "[data-exec-graph] .xg-lead")) expect(b.h).toBeLessThanOrEqual(36 * zoom + 1);
  // 人的操作、出错、在做、交付都还单独看得见
  for (const st of ["you", "bad", "now", "done"]) expect(await page.locator(`[data-node-state="${st}"]`).count(), st).toBeGreaterThan(0);
  // 展开一组：多出它的各步，整张图重新收进画布；收回去复原
  const first = page.locator('[data-action="xg-group-open"]').first();
  const steps = Number((await first.textContent())!.replace("×", ""));
  await first.click();
  await expect(g).toHaveAttribute("data-nodes", String(skeleton + steps - 1));
  await page.waitForTimeout(400);
  for (const n of await rects(page, "[data-exec-graph] [data-node]")) expect(inside(n, stage), n.t).toBe(true);
  await page.locator('[data-action="xg-group-close"]').click();
  await expect(g).toHaveAttribute("data-nodes", String(skeleton));
  // 展开到步、全部展开
  await page.locator('[data-action="xg-open-steps"]').click();
  await expect(g).toHaveAttribute("data-level", "steps");
  const stepsN = Number(await g.getAttribute("data-nodes"));
  expect(stepsN).toBeGreaterThan(60);
  await expect(page.locator('[data-node-kind="group"]')).toHaveCount(0);
  await page.locator('[data-action="xg-open-all"]').click();
  await expect(g).toHaveAttribute("data-level", "full");
  expect(Number(await g.getAttribute("data-nodes"))).toBeGreaterThan(stepsN);
  await page.locator('[data-action="xg-fold-all"]').click();
  await expect(g).toHaveAttribute("data-nodes", String(skeleton));
});
