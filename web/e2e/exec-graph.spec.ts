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
    expect(nodes.length).toBeGreaterThanOrEqual(10);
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
  // 人的操作、在做、交付都还单独看得见；出错的并在组里，角标数得出来
  for (const st of ["you", "now", "done"]) expect(await page.locator(`[data-node-state="${st}"]`).count(), st).toBeGreaterThan(0);
  const fails = await page.locator("[data-node-fails]").evaluateAll((els) => els.map((e) => Number(e.getAttribute("data-node-fails"))));
  expect(fails.reduce((a, b) => a + b, 0) + await page.locator('[data-node-state="bad"]').count()).toBe(9);     // demo-10 一共失败 9 次
  // 角标整个在画布里，不被相邻的节点盖住
  for (const b of await rects(page, "[data-node-fails]")) expect(inside(b, stage)).toBe(true);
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

// ── 适应窗口与铺满 ──
/** 图的外沿（所有节点与会话框合起来）到画布四边的距离。 */
const margins = (page: Page) => page.evaluate(() => {
  const st = document.querySelector(".xg-stage")!.getBoundingClientRect();
  const rs = [...document.querySelectorAll("[data-exec-graph] [data-node], [data-exec-graph] .xg-box.session")].map((e) => e.getBoundingClientRect());
  return { l: Math.min(...rs.map((r) => r.left)) - st.left, r: st.right - Math.max(...rs.map((r) => r.right)), t: Math.min(...rs.map((r) => r.top)) - st.top, b: st.bottom - Math.max(...rs.map((r) => r.bottom)), w: st.width, h: st.height };
});
/** 适应好了：不出界；左右、上下各自对称（居中）；至少一个方向撑到了边（或者已经放到了适应的上限 1.25 倍）。 */
async function expectFitted(page: Page, what: string) {
  await expect.poll(async () => {
    const m = await margins(page), z = (await view(page)).zoom;
    const inside = m.l >= 0 && m.r >= 0 && m.t >= 0 && m.b >= 0;
    const centred = Math.abs(m.l - m.r) <= 12 && Math.abs(m.t - m.b) <= 12;
    const filled = z >= 1.24 || Math.min(m.l, m.r) <= m.w * 0.04 + 4 || Math.min(m.t, m.b) <= m.h * 0.04 + 4;
    return inside && centred && filled ? "ok" : `${what} ${JSON.stringify({ ...m, z })}`;
  }).toBe("ok");
}

test.describe("第一次打开（没有“留在页内”的记号）", () => {
  test.use({ storageState: { cookies: [], origins: [] } });

  test("验收：1280×720 第一次打开骨架，画布铺满窗口、占窗口高度三分之二以上，适应后不低于 0.8 倍，图居中不出界；Esc 回到页内并记住，再点全屏又记回来", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 720 });
    await page.goto("/p/demo-10");
    await expect(page.locator("[data-conn-label]")).toHaveText("实时");
    await page.locator('[data-task-tab="struct"]').click();
    const g = page.locator("[data-exec-graph]");
    await expect(g).toHaveAttribute("data-full", "true");
    await expect(g).toHaveAttribute("data-level", "skeleton");
    expect(Number(await g.getAttribute("data-nodes"))).toBeLessThanOrEqual(30);
    await expectFitted(page, "铺满");
    expect((await view(page)).zoom).toBeGreaterThanOrEqual(0.8);
    expect((await stageOf(page)).h).toBeGreaterThanOrEqual(720 * 2 / 3);
    // 退出的钮看得见，写着 Esc
    await expect(page.locator('[data-action="xg-full"]')).toContainText("退出全屏");
    await expect(page.locator('[data-action="xg-full"]')).toContainText("Esc");
    expect(await page.locator('[data-action="xg-full"]').evaluate((e) => { const c = getComputedStyle(e); return c.color !== c.backgroundColor; }), "退出的钮字与底不同色").toBe(true);
    await page.keyboard.press("Escape");
    await expect(g).toHaveAttribute("data-full", "false");
    await expectFitted(page, "回到页内");
    // 记住了：刷新后再打开，留在页内
    await page.reload();
    await page.locator('[data-task-tab="struct"]').click();
    await expect(page.locator("[data-exec-graph] [data-node]").first()).toBeVisible();
    await page.waitForTimeout(500);
    await expect(g).toHaveAttribute("data-full", "false");
    // 自己点全屏：下次又缺省铺满
    await page.locator('[data-action="xg-full"]').click();
    await expect(g).toHaveAttribute("data-full", "true");
    await page.reload();
    await page.locator('[data-task-tab="struct"]').click();
    await expect(g).toHaveAttribute("data-full", "true");
  });

  test("Esc 一次只关最上面的一层：检视抽屉开着只关抽屉、图例开着只关图例，仍然铺满、不记；没有可关的才退出铺满、才记“留在页内”", async ({ page }) => {
    // cz 2026-12-01 实测到的坑：铺满里开着检视按 Esc，结果退出了铺满并把以后的缺省都改了，抽屉却没关
    await page.setViewportSize({ width: 1280, height: 720 });
    await page.goto("/p/demo-10");
    await expect(page.locator("[data-conn-label]")).toHaveText("实时");
    await page.locator('[data-task-tab="struct"]').click();
    const g = page.locator("[data-exec-graph]");
    await expect(g).toHaveAttribute("data-full", "true");
    const stays = () => page.evaluate(() => localStorage.getItem("paoding.exec_graph.stay_in_page"));
    await page.locator("[data-exec-graph] [data-node]").nth(3).click();
    await expect(page.locator("[data-exec-inspect]")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.locator("[data-exec-inspect]")).toBeHidden();
    await expect(g).toHaveAttribute("data-full", "true");
    expect(await stays()).toBeNull();
    // 图例与检视都开着：先图例，再检视，再铺满
    await page.locator("[data-exec-graph] [data-node]").nth(3).click();
    await page.locator(".xg-legend summary").click();
    await expect(page.locator(".xg-legend-b")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.locator(".xg-legend-b")).toBeHidden();
    await expect(page.locator("[data-exec-inspect]")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.locator("[data-exec-inspect]")).toBeHidden();
    await expect(g).toHaveAttribute("data-full", "true");
    expect(await stays()).toBeNull();
    await page.keyboard.press("Escape");
    await expect(g).toHaveAttribute("data-full", "false");
    expect(await stays()).toBe("1");
    // 页内：Esc 也关检视；再按没有东西可关，什么都不变
    await page.locator("[data-exec-graph] [data-node]").nth(3).click();
    await expect(page.locator("[data-exec-inspect]")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.locator("[data-exec-inspect]")).toBeHidden();
    await page.keyboard.press("Escape");
    await expect(g).toHaveAttribute("data-full", "false");
  });

  test("页内放得下一张读得清的图、画布也够高（1920×1080）就留在页内，不盖住页面", async ({ page }) => {
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/p/demo-10");
    await expect(page.locator("[data-conn-label]")).toHaveText("实时");
    await page.locator('[data-task-tab="struct"]').click();
    await expect(page.locator("[data-exec-graph] [data-node]").first()).toBeVisible();
    await page.waitForTimeout(500);
    await expect(page.locator("[data-exec-graph]")).toHaveAttribute("data-full", "false");
    expect((await view(page)).zoom).toBeGreaterThanOrEqual(0.8);
    expect((await stageOf(page)).h).toBeGreaterThanOrEqual(1080 * 2 / 3);
    await expectFitted(page, "页内");
  });

  test("手机第一次打开也铺满；从过程里“在执行图里看”跳过来，铺满着选中那个节点", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/p/demo-10");
    await expect(page.locator("[data-conn-label]")).toHaveText("实时");
    await page.locator('[data-task-tab="steps"]').click();
    const to = page.locator('[data-story] [data-action="story-to-graph"]').nth(3);
    await to.scrollIntoViewIfNeeded();
    await to.click();
    const g = page.locator("[data-exec-graph]");
    await expect(g).toHaveAttribute("data-full", "true");
    await expect(g).toHaveAttribute("data-inspect", "node");
    expect((await stageOf(page)).h).toBeGreaterThanOrEqual(844 * 2 / 3);
    expect(await pageWider(page)).toBeLessThanOrEqual(0);
  });
});

test("适应窗口每个时刻都重算：第一次打开、进全屏、窗口变大变小、退出全屏、点“适应窗口”，图都居中、不出界、撑到边；用户动过之后窗口再变不挪", async ({ page }) => {
  // cz 2026-12-01 量到的：1280×720 进全屏后图只占上面一半、右边空着，倍数没变——窗口变了而每行个数没变时没有重算
  await page.setViewportSize({ width: 1280, height: 720 });
  await openGraph(page);
  await expectFitted(page, "第一次打开");
  // 点最右边的节点：图平移给抽屉让位；关掉检视，图回到正中（没动过视角）
  const right = (await rects(page, "[data-exec-graph] [data-node]")).sort((a, b) => b.x - a.x)[0];
  await page.mouse.click(right.x + 20, right.y + right.h / 2);
  await expect(page.locator("[data-exec-inspect]")).toBeVisible();
  await page.waitForTimeout(400);
  await page.locator('[data-action="xg-insp-close"]').click();
  await expectFitted(page, "关掉检视");
  const z0 = (await view(page)).zoom;
  await page.locator('[data-action="xg-full"]').click();
  await expectFitted(page, "进全屏");
  const z1 = (await view(page)).zoom;
  expect(z1).toBeGreaterThan(z0 * 1.3);                              // 画布大了一截，图跟着大
  for (const [w, h] of [[1600, 900], [1100, 700], [900, 900], [1280, 720]] as const) {
    await page.setViewportSize({ width: w, height: h });
    await expectFitted(page, `全屏 ${w}×${h}`);
  }
  expect(Math.abs((await view(page)).zoom - z1)).toBeLessThan(0.02);  // 回到原来的窗口，回到原来的倍数
  await page.keyboard.press("Escape");
  await expectFitted(page, "退出全屏");
  await page.setViewportSize({ width: 1500, height: 950 });
  await expectFitted(page, "页内窗口变大");
  // 用户动过（放大）之后，窗口再变也不重排、不挪
  await page.locator('[data-action="xg-zoom-in"]').click();
  await page.waitForTimeout(300);
  const v = await view(page);
  await page.setViewportSize({ width: 1400, height: 900 });
  await page.waitForTimeout(400);
  expect(await view(page)).toEqual(v);
  // 点“适应窗口”：按现在的窗口重算
  await page.locator('[data-action="xg-fit"]').click();
  await expectFitted(page, "点适应窗口");
});

test.describe("触屏手机第一次打开", () => {
  test.use({ storageState: { cookies: [], origins: [] }, viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

  test("铺满时“退出全屏”排在工具栏最前面、整个在屏幕里；触屏没有 Esc 键，钮上不写这两个字；点它回到页内，输入条露出来", async ({ page }) => {
    await page.goto("/p/demo-10");
    await expect(page.locator("[data-conn-label]")).toHaveText("实时");
    await page.locator('[data-task-tab="struct"]').tap();
    const g = page.locator("[data-exec-graph]");
    await expect(g).toHaveAttribute("data-full", "true");
    const exit = page.locator('[data-action="xg-full"]');
    await expect(exit).toContainText("退出全屏");
    await expect(exit.locator(".xg-kbd")).toBeHidden();
    const [b] = await rects(page, '[data-action="xg-full"]');
    const others = await rects(page, ".xg-bar button:not([data-action=\"xg-full\"]), .xg-bar summary");
    expect(others.every((o) => o.y > b.y - 1 && (o.y > b.y + 1 || o.x > b.x)), "排在最前").toBe(true);
    expect(b.x >= 0 && b.x + b.w <= 390 && b.y >= 0 && b.h >= 24).toBe(true);
    await exit.tap();
    await expect(g).toHaveAttribute("data-full", "false");
    await page.locator("#tk-dock-in").tap();                           // 没有东西盖着它，点得到
    await expect(page.locator("#tk-dock-in")).toBeFocused();
  });

  test("单指拖动平移、双指捏合缩放；点节点，检视从底部滑出", async ({ page }) => {
    await page.goto("/p/demo-10");
    await expect(page.locator("[data-conn-label]")).toHaveText("实时");
    await page.locator('[data-task-tab="struct"]').tap();
    await expect(page.locator("[data-exec-graph] [data-node]").first()).toBeVisible();
    await page.waitForTimeout(500);
    const stage = await stageOf(page);
    const cdp = await page.context().newCDPSession(page);
    const touch = (type: string, pts: [number, number][]) => cdp.send("Input.dispatchTouchEvent", { type: type as "touchStart", touchPoints: pts.map(([x, y], id) => ({ x, y, id })) });
    const x = stage.x + stage.w / 2, y = stage.y + stage.h - 12;
    const v0 = await view(page);
    // 双指：在画布空白处（最下面的留白）张开，放大
    await touch("touchStart", [[x - 20, y], [x + 20, y]]);
    for (let i = 1; i <= 6; i++) { await touch("touchMove", [[x - 20 - i * 12, y], [x + 20 + i * 12, y]]); await page.waitForTimeout(30); }
    await touch("touchEnd", []);
    await expect.poll(async () => (await view(page)).zoom).toBeGreaterThan(v0.zoom * 1.3);
    await expect(page.locator("[data-exec-graph]")).toHaveAttribute("data-touched", "true");
    // 单指：按住往上拖，图跟着走，倍数不变
    await page.waitForTimeout(700);                                  // 隔开，免得被当成双击的后一下
    const v1 = await view(page);
    const blank = await page.evaluate(([px, py]) => { for (let dy = 0; dy < 200; dy += 8) { const el = document.elementFromPoint(px, py - dy); if (el?.classList.contains("react-flow__pane")) return py - dy; } return py; }, [x, y]);
    await touch("touchStart", [[x, blank]]);
    for (let i = 1; i <= 6; i++) { await touch("touchMove", [[x - i * 5, blank - i * 15]]); await page.waitForTimeout(30); }
    await touch("touchEnd", []);
    await expect.poll(async () => (await view(page)).y).toBeLessThan(v1.y - 50);
    expect((await view(page)).zoom).toBeCloseTo(v1.zoom, 2);
    // 点“适应窗口”回来，点一个节点
    await page.locator('[data-action="xg-fit"]').tap();
    await page.waitForTimeout(400);
    await page.locator("[data-exec-graph] [data-node]").nth(2).tap();
    await expect(page.locator("[data-exec-graph]")).toHaveAttribute("data-sheet", "bottom");
    await expect(page.locator("[data-exec-inspect]")).toBeVisible();
  });
});

// ── 细节层 ──
const overlap = (a: Box, b: Box) => a.x < b.x + b.w - 0.5 && b.x < a.x + a.w - 0.5 && a.y < b.y + b.h - 0.5 && b.y < a.y + a.h - 0.5;

test("步展开成一小列：下面叠着它发起的工具调用，节点还是那个节点、选中不丢；别的节点让开不重叠；换一层就都收回", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openGraph(page);
  const g = page.locator("[data-exec-graph]");
  await page.locator('[data-action="xg-open-steps"]').click();
  await expect(g).toHaveAttribute("data-level", "steps");
  const n = Number(await g.getAttribute("data-nodes"));
  const more = page.locator('[data-action="xg-step-open"]');
  expect(await more.count()).toBeGreaterThan(10);
  // 先选中它，再展开：选中的还是它
  const id = (await more.nth(2).getAttribute("data-step"))!;
  const node = page.locator(`[data-node="${id}"]`);
  await node.click();
  await expect(page.locator("[data-exec-inspect]")).toBeVisible();
  const calls = await page.locator("[data-exec-inspect] [data-step]").count();
  await page.locator('[data-action="xg-insp-step-detail"]').click();
  const detail = page.locator(`[data-detail="${id}"]`);
  await expect(detail).toBeVisible();
  await expect(node).toHaveAttribute("aria-pressed", "true");
  await expect(g).toHaveAttribute("data-nodes", String(n));
  const rows = await detail.locator("[data-detail-row]").count();
  expect(rows).toBeGreaterThan(0);
  expect(rows).toBeLessThan(calls);                                  // 检视里还有模型调用、自述；图上的小列只有工具调用与留档
  // 图上直接点小箭头再开两步
  await more.nth(0).click();
  await more.nth(0).click();
  await expect(page.locator("[data-detail]")).toHaveCount(3);
  await page.waitForTimeout(400);
  const boxes = await rects(page, "[data-exec-graph] [data-node-box]");
  for (let i = 0; i < boxes.length; i++) for (let j = i + 1; j < boxes.length; j++) expect(overlap(boxes[i], boxes[j]), `${i} ${j}`).toBe(false);
  // 小列里的每一行都在它的节点框里，不溢出
  const [host] = await rects(page, `[data-node-box="${id}"]`);
  for (const r of await rects(page, `[data-detail="${id}"] [data-detail-row]`)) expect(inside(r, host, 2)).toBe(true);
  // 收回一步；换一层全收
  await page.locator(`[data-action="xg-step-close"][data-step="${id}"]`).click();
  await expect(page.locator("[data-detail]")).toHaveCount(2);
  await page.locator('[data-action="xg-open-steps"]').click();
  await expect(page.locator("[data-detail]")).toHaveCount(0);
  await expect(g).toHaveAttribute("data-nodes", String(n));
});

test("轮框与会话框收成一个带合计的节点：点它看得到里面的每一条；展开复原；换一层时收着的框照旧收着", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openGraph(page);
  const g = page.locator("[data-exec-graph]");
  const n = Number(await g.getAttribute("data-nodes"));
  // 收第一个会话
  const lane = (await page.locator(".xg-box.session").first().getAttribute("data-lane"))!;
  await page.locator(`[data-action="xg-box-fold"][data-fold="b:${lane}"]`).click();
  await expect(g).toHaveAttribute("data-boxes-folded", "1");
  const fold = page.locator('[data-node-kind="fold"]');
  await expect(fold).toHaveCount(1);
  await expect(fold).toHaveAttribute("data-node-name", /会话.*模型 \d+ · 工具 \d+.*收着/);
  // 里面出过错不把它整个标成出错：角标上是出错的次数（demo-10 第一个会话失败 5 次）
  await expect(fold).toHaveAttribute("data-node-state", "idle");
  await expect(page.locator('[data-node-kind="fold"]').locator("xpath=..").locator("[data-node-fails]")).toHaveText("出错 5");
  await expect(page.locator(`.xg-box[data-lane="${lane}"]`)).toHaveCount(0);
  const folded = Number(await g.getAttribute("data-nodes"));
  expect(folded).toBeLessThan(n);
  await expect(page.locator("[data-exec-count]")).toContainText("1 个框收着");
  await page.waitForTimeout(400);
  const stage = await stageOf(page);
  for (const b of await rects(page, "[data-exec-graph] [data-node]")) expect(inside(b, stage), b.t).toBe(true);
  // 换一层：框还收着
  await page.locator('[data-action="xg-open-steps"]').click();
  await expect(g).toHaveAttribute("data-boxes-folded", "1");
  await page.locator('[data-action="xg-fold-all"]').click();
  await expect(g).toHaveAttribute("data-nodes", String(folded));
  // 点它：检视里是整个会话的每一条；从检视里展开
  await fold.click();
  await expect(page.locator("[data-exec-inspect] h2")).toContainText("会话");
  expect(Number(await page.locator("[data-exec-rows]").getAttribute("data-exec-rows"))).toBeGreaterThan(50);
  await page.locator('[data-action="xg-insp-open-box"]').click();
  await expect(g).toHaveAttribute("data-boxes-folded", "0");
  await expect(g).toHaveAttribute("data-nodes", String(n));
  // 轮也能收；节点上的钮展开
  await page.locator('[data-action="xg-box-fold"][data-fold*="#"]').first().click();
  await expect(fold).toHaveAttribute("data-node-name", /第 1 轮 模型调用 \d+ · 工具调用 \d+ 收着/);
  await page.locator('[data-action="xg-box-open"]').click();
  await expect(g).toHaveAttribute("data-nodes", String(n));
});

test("筛选与搜索：命中的节点照常、其余变淡，数得出命中几个；回车跳到下一个命中并把它带进视野；清掉复原", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openGraph(page);
  const g = page.locator("[data-exec-graph]");
  const n = Number(await g.getAttribute("data-nodes"));
  await expect(page.locator("[data-exec-hits]")).toHaveCount(0);
  const box = page.locator('[data-action="xg-search"]');
  await box.fill("pytest");
  const hits = Number(await g.getAttribute("data-hits"));
  expect(hits).toBeGreaterThan(0);
  expect(hits).toBeLessThan(n);
  await expect(page.locator('[data-node-box][data-hit="true"]')).toHaveCount(hits);
  await expect(page.locator('[data-node-box][data-hit="false"]')).toHaveCount(n - hits);
  await expect(page.locator("[data-exec-hits]")).toHaveText(`命中 ${hits} 个节点`);
  // 变淡的确实淡了：边框颜色与命中的不同
  const border = (sel: string) => page.locator(sel).first().evaluate((e) => getComputedStyle(e.querySelector(".xg-n-b")!).borderColor);
  expect(await border('[data-node-box][data-hit="false"]')).not.toBe(await border('[data-node-box][data-hit="true"]'));
  // 放大后回车：一个个跳，焦点落在命中的节点上，节点在画布里
  await page.locator('[data-action="xg-zoom-in"]').click();
  await page.locator('[data-action="xg-zoom-in"]').click();
  await box.focus();
  const seen = new Set<string>();
  const stage = await stageOf(page);
  for (let i = 0; i < Math.min(hits, 4); i++) {
    await (i === 0 ? box.press("Enter") : page.locator('[data-action="xg-hit-next"]').click());
    await expect.poll(() => page.evaluate(() => document.activeElement?.closest("[data-node-box]")?.getAttribute("data-hit"))).toBe("true");
    const id = (await page.evaluate(() => document.activeElement?.getAttribute("data-node")))!;
    seen.add(id);
    await expect.poll(async () => inside((await rects(page, `[data-node="${id}"]`))[0], stage)).toBe(true);
  }
  expect(seen.size).toBe(Math.min(hits, 4));
  // 换成按种类筛：出错的
  await page.locator('[data-action="xg-find-clear"]').click();
  await expect(g).not.toHaveAttribute("data-hits", /\d/);
  await expect(page.locator("[data-node-box][data-hit]")).toHaveCount(0);
  await page.locator('[data-action="xg-filter"]').selectOption("error");
  const bad = Number(await g.getAttribute("data-hits"));
  expect(bad).toBeGreaterThan(0);
  expect(await page.locator('[data-node-state="bad"]').count()).toBeLessThanOrEqual(bad);
  for (const id of await page.locator('[data-node-state="bad"]').evaluateAll((els) => els.map((e) => e.getAttribute("data-node")))) await expect(page.locator(`[data-node-box="${id}"]`)).toHaveAttribute("data-hit", "true");
  // 搜不到
  await box.fill("这串字哪里都没有");
  await expect(page.locator("[data-exec-hits]")).toHaveText("没有命中");
  await expect(page.locator('[data-action="xg-hit-next"]')).toBeDisabled();
});

test("键盘走图：Tab 进画布只停一处，方向键在节点间移动，回车打开检视；加减号缩放，0 适应窗口", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openGraph(page);
  // 画布里可 Tab 到的只有一个节点（其余用方向键走），节点上的小钮不占 Tab
  expect(await page.locator('[data-graph-canvas] button[tabindex="0"]').count()).toBe(1);
  const ids = await page.locator("[data-exec-graph] [data-node]").evaluateAll((els) => els.map((e) => e.getAttribute("data-node")!));
  const at = () => page.evaluate(() => document.activeElement?.getAttribute("data-node"));
  await page.locator('[data-graph-canvas] button[tabindex="0"]').focus();
  expect(await at()).toBe(ids[0]);
  await page.keyboard.press("ArrowRight");
  await expect.poll(at).toBe(ids[1]);
  await page.keyboard.press("ArrowLeft");
  await expect.poll(at).toBe(ids[0]);
  await page.keyboard.press("End");
  await expect.poll(at).toBe(ids[ids.length - 1]);
  await page.keyboard.press("Home");
  await expect.poll(at).toBe(ids[0]);
  // 往下：落到更下面的一个节点上
  const y0 = (await rects(page, `[data-node="${ids[0]}"]`))[0].y;
  await page.keyboard.press("ArrowDown");
  await expect.poll(async () => { const id = await at(); return id && id !== ids[0] ? (await rects(page, `[data-node="${id}"]`))[0].y > y0 : false; }).toBe(true);
  // 走到哪，Tab 停留处就是哪
  const cur = (await at())!;
  await expect(page.locator('[data-graph-canvas] button[tabindex="0"]')).toHaveAttribute("data-node", cur);
  // 缩放与适应
  const z0 = (await view(page)).zoom;
  await page.keyboard.press("+");
  await expect.poll(async () => (await view(page)).zoom).toBeGreaterThan(z0);
  await expect(page.locator("[data-exec-graph]")).toHaveAttribute("data-touched", "true");
  await page.waitForTimeout(250);                                    // 缩放有一小段动画，等它停了再按下一次
  await page.keyboard.press("-");
  await page.waitForTimeout(250);
  await page.keyboard.press("-");
  await expect.poll(async () => (await view(page)).zoom).toBeLessThan(z0);
  await page.keyboard.press("0");
  await expect.poll(async () => Math.abs((await view(page)).zoom - z0) < 0.01).toBe(true);
  await expect(page.locator("[data-exec-graph]")).toHaveAttribute("data-touched", "false");
  // 回车：检视
  await page.keyboard.press("Enter");
  await expect(page.locator("[data-exec-inspect]")).toBeVisible();
  await expect(page.locator(`[data-node="${cur}"]`)).toHaveAttribute("aria-pressed", "true");
  // 放大后走到视野外的节点：它被带进画布
  await page.keyboard.press("Enter");
  for (let i = 0; i < 3; i++) await page.keyboard.press("+");
  await page.keyboard.press("End");
  const stage = await stageOf(page);
  await expect.poll(async () => { const r = (await rects(page, `[data-node="${ids[ids.length - 1]}"]`))[0]; return !!r && inside(r, stage); }).toBe(true);
  await expect.poll(at).toBe(ids[ids.length - 1]);
  // 在搜索框里打 0 和加减号是打字，不动图
  await page.waitForTimeout(500);
  const z1 = (await view(page)).zoom;
  await page.locator('[data-action="xg-search"]').fill("0+-");
  expect((await view(page)).zoom).toBe(z1);
});

test("手机：检视从底部滑出，占画布下面一截；选中的节点留在它上面看得见", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openGraph(page);
  const g = page.locator("[data-exec-graph]");
  await expect(g).toHaveAttribute("data-sheet", "bottom");
  // 选最下面的一个节点：它本来在底部那一截里
  const stage = await stageOf(page);
  const low = (await rects(page, "[data-exec-graph] [data-node]")).sort((a, b) => b.y - a.y)[0];
  await page.mouse.click(low.x + low.w / 2, low.y + low.h / 2);
  await expect(page.locator("[data-exec-inspect]")).toBeVisible();
  const sheet = (await rects(page, "[data-exec-inspect]"))[0];
  expect(Math.abs(sheet.w - stage.w)).toBeLessThanOrEqual(2);                     // 占满画布的宽
  expect(Math.abs(sheet.y + sheet.h - (stage.y + stage.h))).toBeLessThanOrEqual(2); // 贴着底
  expect(sheet.y).toBeGreaterThan(stage.y + stage.h * 0.3);                       // 上面留着图
  await expect.poll(async () => { const s = (await rects(page, '[data-node][aria-pressed="true"]'))[0]; return !!s && s.y >= stage.y - 1 && s.y + s.h <= sheet.y + 1; }).toBe(true);
  expect(await pageWider(page)).toBeLessThanOrEqual(0);
  await page.locator('[data-action="xg-insp-close"]').click();
  await expect(page.locator("[data-exec-inspect]")).toBeHidden();
});

test("执行轨迹的一行“在执行图上看这一步”：回到图上，装着它的节点被选中、带进视野", async ({ page }) => {
  await page.goto("/p/demo-10");
  await expect(page.locator("[data-conn-label]")).toHaveText("实时");
  await page.locator('[data-task-tab="struct"]').click();
  await page.locator('[data-action="struct-trace"]').click();
  const row = page.locator("[data-trace] [data-step] .tr-line").nth(12);
  await row.scrollIntoViewIfNeeded();
  await row.click();
  const to = page.locator('[data-action="trace-to-graph"]').first();
  await expect(to).toBeVisible();
  await to.click();
  await expect(page.locator('[data-action="struct-exec"]')).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator("[data-exec-graph]")).toHaveAttribute("data-inspect", "node");
  const stage = await stageOf(page);
  await expect.poll(async () => { const s = (await rects(page, '[data-node][aria-pressed="true"]'))[0]; return !!s && inside(s, stage); }).toBe(true);
});
