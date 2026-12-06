// 浏览器里的驾驶舱、审批卡、时间轴回放与窄屏（P2-2）。后端是假后端（e2e/server.ts），剧本由测试推进。
import { expect, test, type Page } from "@playwright/test";
import { KAITI } from "../mock/kaiti";
import { runTask } from "./run-task";
import { WIDEN_PID, widenTask } from "./widen-task";

const TOKEN = "mock-human-token";

test.beforeEach(async ({ page, request }) => {
  await request.post("/__e2e/reset");
  // 令牌只在本标签页的 sessionStorage，带到期时间（与界面里填写的效果相同）
  await page.addInitScript((t) => {
    sessionStorage.setItem("paoding.human_token", JSON.stringify({ token: t, expires_at: Date.now() + 3600_000 }));
  }, TOKEN);
});

async function openCockpit(page: Page, pid: string) {
  await page.goto("/today");
  await page.locator(`[data-problem="${pid}"] a`).first().click();
  await expect(page.locator(".cockpit")).toBeVisible();
  await expect(page.locator("[data-conn-label]")).toHaveText("实时");
}

test("驾驶舱：顶栏分主次，事件到来时视图跟着走，一条事件至多一次 snapshot 请求", async ({ page, request }) => {
  const snaps: string[] = [];
  page.on("request", (r) => { if (r.url().includes("/snapshot")) snaps.push(r.url()); });
  await openCockpit(page, "demo-1");
  await expect(page.locator(".tk-head [data-terminal]")).toBeVisible();
  await expect(page.locator(".tk-rail .cost")).toBeVisible();          // 花费在右栏
  await expect(page.locator("[data-goal-attempts]")).toBeHidden();       // 次要信息收在“详情”里
  await page.locator('[data-topbar="secondary"] > summary').click();
  await expect(page.locator("[data-goal-attempts]")).toBeVisible();

  // 演示题停在等人审批：先在卡上批准，剧本才能往下走
  await page.locator("[data-todo-item] button").filter({ hasText: "审批" }).first().click();
  await page.locator('[data-card="approval"] [data-action="approve"]').click();
  await expect(page.locator("[data-todo-item]").filter({ hasText: "审批" })).toHaveCount(0);
  await page.waitForTimeout(300);
  const seq0 = Number(await page.locator(".cockpit").getAttribute("data-seq"));
  const before = snaps.length;
  let moved = 0;
  for (let i = 0; i < 3; i++) if ((await (await request.post("/__e2e/step")).json()).moved) moved++;
  expect(moved).toBeGreaterThan(0);
  await expect(page.locator(".cockpit")).toHaveAttribute("data-seq", String(seq0 + moved));
  await page.waitForTimeout(300);
  expect(snaps.length - before).toBeLessThanOrEqual(moved);
  expect(snaps.slice(before).every((u) => u.includes("parts="))).toBe(true);
});

test("工作区：会话流列出 status 里的会话，按 H 打开“给出指导”并聚焦输入框，Esc 收起", async ({ page }) => {
  await openCockpit(page, "demo-2");
  await expect(page.locator("[data-sessions]")).toBeVisible();
  const done = page.locator(".sess-done");
  if (await done.count()) { await done.locator("summary").click(); await expect(done.locator("[data-lease]").first()).toBeVisible(); }
  await page.locator("body").click({ position: { x: 5, y: 5 } });
  await page.keyboard.press("h");
  await expect(page.locator('[data-card="hint-inject"] textarea')).toBeFocused();
  await page.keyboard.type("hh");                                       // 输入框里按 H 不再触发快捷键
  await expect(page.locator('[data-card="hint-inject"] textarea')).toHaveValue("hh");
  await page.locator('[data-card="hint-inject"] textarea').blur();
  await page.keyboard.press("Escape");
  await expect(page.locator('[data-card="hint-inject"]')).toHaveCount(0);
});

test("审批卡：r2 缺回退时卡面标出，批准后待办消失", async ({ page }) => {
  await openCockpit(page, "demo-2");
  const item = page.locator("[data-todo-item]").filter({ hasText: "审批" }).first();
  await expect(item).toBeVisible();
  const before = await page.locator("[data-todo-item]").count();
  await item.locator("button").click();
  const card = page.locator('[data-card="approval"]');
  await expect(card).toBeVisible();
  await expect(card.locator('[data-flag="no-rollback"]')).toContainText("未声明回退");
  const approve = card.locator('[data-action="approve"]');
  await expect(approve).toBeEnabled();                                      // 能否批准只听 approve_enabled
  await approve.click();
  await expect(page.locator("[data-todo-item]")).toHaveCount(before - 1);
  await expect(page.locator("[data-todo-item]").filter({ hasText: "审批" })).toHaveCount(0);
});

test("时间轴回放：跳到早先的序号，写操作禁用，链接带 as_of；回到实时", async ({ page }) => {
  await openCockpit(page, "demo-1");
  const head = Number(await page.locator(".cockpit").getAttribute("data-seq"));
  const target = Math.max(1, head - 5);
  await expect(page.locator(".seq-input")).toBeHidden();               // 不常用的定位手段默认收起
  await page.locator("[data-timeline-more] summary").click();
  await page.locator(".seq-input").fill(String(target));
  await page.getByRole("button", { name: "跳到" }).click();
  await expect(page).toHaveURL(new RegExp(`as_of=${target}`));
  await expect(page.locator(".cockpit")).toHaveAttribute("data-conn", "replay");
  await expect(page.locator("[data-timeline-pos]")).toContainText(`回放于 seq=${target}`);
  await expect(page.locator("[data-readonly-note]")).toContainText("回放中");
  // 刷新页面得到同一个回放（链接可分享）
  await page.reload();
  await expect(page.locator("[data-timeline-pos]")).toContainText(`回放于 seq=${target}`);
  await page.getByRole("button", { name: "回到实时" }).click();
  await expect(page.locator("[data-conn-label]")).toHaveText("实时");
  await expect(page).not.toHaveURL(/as_of=/);
});

test("窄屏（手机宽度）：右栏落到正文下面，结构一栏里选中节点后检视在下方；没有横向滚动", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openCockpit(page, "demo-1");
  const col = (await page.locator(".tk-scroll").boundingBox())!;
  const rail = (await page.locator(".tk-rail").boundingBox())!;
  expect(rail.y).toBeGreaterThanOrEqual(col.y + col.height - 1);
  await page.locator('[data-task-tab="struct"]').click();
  await page.locator('[data-action="select-node"]').first().click();
  await expect(page.locator(".cockpit")).toHaveAttribute("data-inspect", "node");
  const main = (await page.locator(".tk-struct .main").boundingBox())!;
  const right = (await page.locator(".tk-struct .right").boundingBox())!;
  expect(right.y).toBeGreaterThanOrEqual(main.y + main.height - 1);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(1);
});

test("宽屏：正文与右栏并排；结构一栏没选节点时检视收窄，选中后展开", async ({ page }) => {
  await openCockpit(page, "demo-1");
  const col = (await page.locator(".tk-col").boundingBox())!;
  const rail = (await page.locator(".tk-rail").boundingBox())!;
  expect(rail.x).toBeGreaterThanOrEqual(col.x + col.width - 1);
  await page.locator('[data-task-tab="struct"]').click();
  for (const c of [".tk-struct .main", ".tk-struct .right"]) await expect(page.locator(c)).toBeVisible();
  const narrow = (await page.locator(".tk-struct .right").boundingBox())!.width;
  expect(narrow).toBeLessThanOrEqual(240);
  await page.locator('[data-action="select-node"]').first().click();
  await expect(page.locator(".cockpit")).toHaveAttribute("data-inspect", "node");
  expect((await page.locator(".tk-struct .right").boundingBox())!.width).toBeGreaterThan(narrow + 60);
});

test("开放道任务页：结果一栏、依据抽屉、采纳要逐条确认四顾", async ({ page }) => {
  await openCockpit(page, "demo-6");
  await expect(page.locator("[data-status]")).toHaveAttribute("data-status", "look");
  await expect(page.locator("[data-answer]")).toContainText("LangGraph");
  await page.locator("[data-claim] [data-ref]").first().click();
  await expect(page.locator("[data-evidence]")).toContainText("python repro/crash_test.py");
  await page.keyboard.press("Escape");
  await expect(page.locator("[data-evidence]")).toHaveCount(0);
  // 引用的资料（资料库第二期）：与执行记录分开标示，抽屉里是资料名、位置与当时的原文
  await expect(page.locator("[data-claims-count]")).toContainText("6 条里 4 条有执行记录；1 条引用了资料");
  await page.locator('[data-claim][data-cited="true"] [data-ref-class="knowledge"]').click();
  await expect(page.locator("[data-evidence] [data-knowledge]")).toContainText("回滚用上一个标签重新发布");
  await expect(page.locator("[data-evidence] [data-kn-note]")).toHaveText("这是你给的资料里的话，没有在这次任务里验证。");
  await page.keyboard.press("Escape");
  await page.locator('[data-action="adopt-delivery"]').click();
  const ok = page.locator('[data-action="confirm-feedback"]');
  await expect(ok).toBeDisabled();
  for (const b of await page.locator("[data-four]").all()) await b.check();
  await ok.click();
  await expect(page.locator("[data-feedback]")).toHaveAttribute("data-feedback", "adopted");
  await expect(page.locator('[data-field="follow-up"]')).toHaveCount(0);   // 关闭后不再能追问
});

test("图：键盘聚焦节点、Enter 检视，+ − 缩放", async ({ page }) => {
  await openCockpit(page, "demo-1");
  await page.locator('[data-task-tab="struct"]').click();
  await page.locator('[data-action="graph-always"]').check();
  await page.locator('[data-action="tab-graph"]').click();
  const vp = page.locator("[data-graph-viewport]");
  await vp.focus();
  await page.keyboard.press("+");
  await expect(page.locator("[data-zoom]")).toHaveAttribute("data-zoom", "1.25");
  await page.keyboard.press("0");
  await expect(page.locator("[data-zoom]")).toHaveAttribute("data-zoom", "1.00");
  const box = (await vp.boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  const scrollY = await page.evaluate(() => window.scrollY);
  await page.mouse.wheel(0, -200);
  await expect(page.locator("[data-zoom]")).toHaveAttribute("data-zoom", "1.25");     // 滚轮缩放
  expect(await page.evaluate(() => window.scrollY)).toBe(scrollY);                   // 页面不跟着滚
  await page.keyboard.press("0");
  await page.keyboard.press("Tab");
  const focused = await page.evaluate(() => document.activeElement?.getAttribute("data-graph-node"));
  expect(focused).toBeTruthy();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(new RegExp(`node=${focused}`));
});

test("总览：进行中卡片、等你处理、主题切换；手机宽度只留待审批与进行中", async ({ page }) => {
  await page.goto("/today");
  await expect(page.locator(".run-card").first()).toBeVisible();
  await expect(page.locator("[data-waiting]")).toBeVisible();
  await expect(page.locator(".dash-stats")).toBeVisible();
  await page.locator('[data-field="theme"]').selectOption("dark");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark"); // 本机偏好
  await page.setViewportSize({ width: 390, height: 800 });
  await expect(page.locator(".dash-stats")).toBeHidden();
  await expect(page.locator(".run-card").first()).toBeVisible();
});

test("待办：侧栏数量与页面一致，去处理进工作区并定位节点", async ({ page }) => {
  await page.goto("/");
  await page.locator('[data-nav="inbox"]').click();
  await expect(page).toHaveURL(/\/inbox$/);
  const items = page.locator("[data-inbox-item]");
  await expect(items.first()).toBeVisible();
  await expect(page.locator("[data-inbox-analysis]").first()).toBeVisible(); // 方案分析的确认点也算进待办
  const n = (await items.count()) + (await page.locator("[data-inbox-analysis]").count());
  await expect(page.locator('[data-nav="inbox"] .ct')).toHaveText(new RegExp(`^${n}\\D`));
  await items.first().locator("a").click();
  await expect(page).toHaveURL(/\/p\/.+node=/);
  await expect(page.locator(".cockpit")).toBeVisible();
});

test("任务库：筛选写进 URL，刷新后仍在", async ({ page }) => {
  await page.goto("/problems");
  await expect(page.locator("[data-list] [data-problem]").first()).toBeVisible();
  await page.locator('[data-tab="running"]').click();
  await expect(page).toHaveURL(/terminal=running/);
  await page.reload();
  await expect(page.locator('[data-tab="running"]')).toHaveAttribute("aria-selected", "true");
  for (const t of await page.locator("[data-list] [data-terminal]").all()) await expect(t).toHaveAttribute("data-terminal", "running");
});

test("一句话新建：回车起草，确认卡核对出处，创建后进工作区", async ({ page }) => {
  await page.goto("/new");
  await page.locator('[data-field="kaiti-text"]').fill(KAITI.drafts.practice.text);
  await expect(page.locator('[data-kaiti-extract] [data-kind="addr"]')).toContainText("q1:8080");
  await page.locator('[data-field="kaiti-text"]').press("Enter");
  await expect(page.locator("[data-kaiti-card] [data-eligible]")).toContainText("零确认尚未放行");
  await expect(page.locator("[data-kaiti-card]")).not.toContainText("PD-7Q2M9XKD");
  await page.locator('[data-action="open-problem"]').click();
  await expect(page).toHaveURL(new RegExp(`/p/${KAITI.drafts.practice.out.pid}`));
  await expect(page.locator(".cockpit")).toBeVisible();
});

test("原文里写明的地址：回车前逐条列出、可以勾；新建后任务页固定列出同一份，当场撤销", async ({ page }) => {
  const rec = KAITI.drafts.stated;
  await page.goto("/new");
  await page.locator('[data-field="kaiti-text"]').fill(rec.text);
  const row = (v: string) => page.locator(`[data-kaiti-stated] [data-stated="${v}"]`);
  await expect(page.locator("[data-kaiti-stated] legend")).toHaveText("新建后直接可以访问");
  await expect(row("svc.lab:8443").locator("input")).toBeChecked();
  await expect(row("old.lab:9000").locator("input")).not.toBeChecked();
  await expect(row("old.lab:9000")).toContainText("引用材料里的，默认不开");
  await expect(row("localhost:3000").locator("input")).toBeDisabled();
  await row("old.lab:9000").locator("input").check();
  await page.locator('[data-field="kaiti-text"]').press("Enter");
  await expect(page).toHaveURL(new RegExp(`/p/${rec.out.pid}`)); // 开放道：不出确认卡，回车即新建
  await page.locator('[data-task-tab="struct"]').click();
  const rule = (k: number) => page.locator(`[data-stated-reach] [data-stated-rule="${k}"]`);
  await expect(page.locator("[data-stated-reach] h3")).toHaveText("新建时即可访问");
  await expect(rule(0)).toContainText("svc.lab:8443");
  await expect(rule(0)).toContainText("原文第 1 句");
  await expect(rule(1)).toContainText("引用材料里的，新建时你勾上了");
  await rule(1).locator('[data-action="stated-revoke"]').click();
  await expect(rule(1).locator('[data-action="stated-revoke-go"]')).toBeDisabled();
  await rule(1).locator('[data-field="stated-revoke-reason"]').fill("旧服务，不该开");
  await rule(1).locator('[data-action="stated-revoke-go"]').click();
  await expect(rule(1).locator("[data-stated-off]")).toContainText("已撤销");
  await expect(rule(0).locator('[data-action="stated-revoke"]')).toBeVisible();
  await expect(page.locator("[data-rail-scope] li.off")).toContainText("old.lab:9000");
});

test("向导：四步走完，文字材料与初始指导，创建后进工作区；草稿刷新不丢", async ({ page }) => {
  await page.goto("/new/advanced");
  await page.locator('[data-field="id"]').fill("e2e-wiz");
  await page.locator('[data-field="title"]').fill("浏览器里开的题");
  await page.locator('[data-field="statement"]').fill("提交答案串");
  await page.reload();
  await expect(page.locator("[data-restored]")).toBeVisible();
  await expect(page.locator('[data-field="title"]')).toHaveValue("浏览器里开的题");
  await page.locator('[data-material="0"] [data-kind="text"]').click();
  await page.locator('[data-text-slot="0"]').fill("题面：登录后页面上有一串答案");
  await expect(page.locator(".sheet-title")).toHaveText("浏览器里开的题"); // 右侧任务单随填随变
  await page.locator('[data-action="next"]').click();
  await page.locator('[data-action="next"]').click();
  await page.locator('[data-rule="0"] input').nth(1).fill("target:8080");
  await page.locator('[data-step-tab="3"]').click();
  await page.locator('[data-field="hint"]').fill("先看登录页源码");
  await expect(page.locator("[data-profile-preview] [data-axis]")).toHaveCount(3);
  await page.locator('[data-action="open-problem"]').click();
  await expect(page).toHaveURL(/\/p\/e2e-wiz/);
  await expect(page.locator(".cockpit")).toBeVisible();
});

test("任务库：克隆一个任务进向导，id 留空、判据与 scope 已预填", async ({ page }) => {
  await page.goto("/problems");
  await page.locator('[data-list] [data-problem] [data-action="row-menu"]').first().click();
  await page.locator('[data-menu="clone"]').click();
  await expect(page).toHaveURL(/\/new\/advanced\?from=/);
  await expect(page.locator("[data-cloned-from]")).toBeVisible();
  await expect(page.locator('[data-field="id"]')).toHaveValue("");
  await page.locator('[data-step-tab="2"]').click();
  await expect(page.locator('[data-rule="0"] input').nth(1)).not.toHaveValue("");
});

test("运行时扩权：横幅点开扩权卡，批准后横幅的数字减一，时间轴多一个扩权节点", async ({ page }) => {
  await openCockpit(page, "demo-4");
  const banner = page.locator('[data-banner="scope"]');
  await expect(banner).toContainText("等你批准访问 2 个地址");
  await banner.click();
  const card = page.locator('[data-card="scope"]');
  await expect(card.locator("[data-risk-source]").first()).toBeVisible();
  const before = await page.locator('.tick[data-tick="S"]').count();
  await card.locator('[data-action="approve"]').click();
  await expect(banner).toContainText("等你批准访问 1 个地址");
  await expect(page.locator('.tick[data-tick="S"]')).toHaveCount(before + 1);
});

test("扩权卡：把申请的端口改成一段端口再批准，右栏“可以访问”里是批成的那一段", async ({ page, request }) => {
  await widenTask(request);
  await openCockpit(page, WIDEN_PID);
  // 做到做完为止的任务：等人批的申请在顶部状态条上逐个批（17 §9.1），不再另放横幅
  await expect(page.locator('[data-banner="scope"]')).toHaveCount(0);
  await page.locator('[data-action="run-requests"]').click();
  const card = page.locator('[data-runbar-body] [data-card="scope"]');
  await expect(card.locator("[data-widen] legend")).toContainText("svc.lab");
  await card.locator('[data-widen-mode="span"]').check();
  await expect(card.locator('[data-action="approve"]')).toBeDisabled(); // 后一格还没填
  await card.locator("[data-widen-lo]").fill("30000");
  await card.locator("[data-widen-hi]").fill("32767");
  await expect(card.locator("[data-widen-note]")).toContainText("svc.lab:30000-32767");
  await card.locator('[data-action="approve"]').click();
  await expect(page.locator("[data-rail-scope]")).toContainText("svc.lab:30000-32767");
  await expect(page.locator("[data-run-requests]")).toHaveCount(0);
  await expect(page.locator("section[data-runbar]")).not.toHaveAttribute("data-pending", /.*/);
});

test("任务列表：删除进回收站，30 天内可恢复；账不动", async ({ page }) => {
  await page.goto("/tasks");
  const row = page.locator('[data-list] [data-group-of="end"]').first();
  const pid = await row.getAttribute("data-problem");
  await row.locator('[data-action="row-menu"]').click();
  await page.locator('[data-menu="delete"]').click();
  await expect(page.locator("[data-confirm-delete]")).toContainText("30 天内可以恢复");
  await page.locator('[data-action="confirm-delete"]').click();
  await expect(page.locator(`[data-list] [data-problem="${pid}"]`)).toHaveCount(0);
  await page.locator('[data-tab="trash"]').click();
  await expect(page.locator(`[data-list] [data-problem="${pid}"]`)).toBeVisible();
  await page.locator(`[data-problem="${pid}"] [data-action="row-menu"]`).click();
  await page.locator('[data-menu="restore"]').click();
  await expect(page.locator(`[data-list] [data-problem="${pid}"]`)).toHaveCount(0);
  await page.locator('[data-tab="all"]').click();
  await expect(page.locator(`[data-list] [data-problem="${pid}"]`)).toBeVisible();
});

test("知识页资料：粘贴一段文字导入，几轮后可用并能查到", async ({ page }) => {
  await page.goto("/knowledge");
  await expect(page.locator('[data-job="s_runbk01"]')).toBeVisible();
  await page.locator('[data-action="kn-import"]').click();
  await page.locator('[data-mode="text"]').click();
  await page.locator('[data-field="kn-name"]').fill("值班约定");
  await page.locator('[data-field="kn-text"]').fill("交接时写清楚未关的告警和正在做的变更。");
  await page.locator('[data-action="kn-start"]').click();
  await expect(page.locator("[data-kn-import]")).toHaveCount(0);
  const row = page.locator("[data-source]", { hasText: "值班约定" });
  await expect(row).toBeVisible();
  await expect(row).toHaveAttribute("data-live", "1", { timeout: 15_000 }); // 每 2 秒一轮，一轮推进一步
  await page.locator('[data-field="kn-query"]').fill("未关的告警");
  await page.locator('[data-action="kn-search"]').click();
  await expect(page.locator("[data-hit]", { hasText: "值班约定" }).first()).toBeVisible();
});

test("知识页资料：选文件后列在抽屉里，导入后出现作业", async ({ page }) => {
  await page.goto("/knowledge");
  await page.locator('[data-action="kn-import"]').click();
  await page.locator('[data-field="kn-files"]').setInputFiles([{ name: "告警规则.yaml", mimeType: "text/yaml", buffer: Buffer.from("延迟超过 300ms 报警\n") }]);
  await expect(page.locator('[data-picked="告警规则.yaml"]')).toBeVisible();
  await page.locator('[data-action="kn-start"]').click();
  await expect(page.locator("[data-kn-import]")).toHaveCount(0);
  await expect(page.locator("[data-source]", { hasText: "告警规则.yaml" })).toBeVisible();
});

test("设置页包源表：换成内网镜像、保存、重读还在；改回内置的表", async ({ page }) => {
  await page.goto("/settings");
  const sec = page.locator("[data-settings-packages]");
  await expect(sec.locator("[data-package-row]")).toHaveCount(4);
  await sec.locator('[data-action="own-packages"]').click();
  for (let i = 3; i >= 1; i--) await sec.locator('[data-action="drop-package"]').nth(i).click();
  await sec.locator('[data-field="net.packages.0"]').fill("mirror.corp:8443");
  await page.locator('[data-action="save-settings"]').click();
  await expect(page.locator(".settings")).toHaveAttribute("data-settings-version", "2");
  await page.reload();
  await expect(sec.locator('[data-field="net.packages.0"]')).toHaveValue("mirror.corp:8443");
  await expect(sec.locator("[data-packages]")).toHaveAttribute("data-packages", "own");
  await sec.locator('[data-action="builtin-packages"]').click();
  await page.locator('[data-action="save-settings"]').click();
  await expect(page.locator(".settings")).toHaveAttribute("data-settings-version", "3");
  await expect(sec.locator("[data-package-row]")).toHaveCount(4);
});

// 顶部状态条（执行模型重做 17 §9.1；1f）：停下等你的求助就地回答；各宽度上那一行都吸顶，标签条排在它下面。
test("状态条：智能体停下等你，就地回答，它带着这句话接着做；待办页同时列出", async ({ page, request }) => {
  await runTask(request, "run-asked", "asked");
  await page.goto("/inbox");
  await expect(page.locator('[data-inbox-problem="run-asked"] [data-inbox-item^="asked:"]')).toContainText("智能体停了，在等你回答");
  await page.locator('[data-inbox-problem="run-asked"] [data-inbox-item^="asked:"] a').click();
  await expect(page.locator("[data-conn-label]")).toHaveText("实时");
  const bar = page.locator("section[data-runbar]");
  await expect(bar).toHaveAttribute("data-runbar", "asked");
  await expect(bar.locator("[data-run-head]")).toHaveText("智能体停了，在等你");
  await expect(page.locator("[data-dock]")).toHaveCount(0); // 让它接着做的那一句写在条上
  await bar.locator('[data-action="run-answer"]').click();
  const box = page.locator('[data-runbar-body] [data-field="ask-answer"]');
  await expect(box).toBeFocused();
  await box.fill("用 reader 这个只读账号");
  await box.press("Control+Enter");
  await expect(bar).toHaveAttribute("data-runbar", "working");
  await expect(bar.locator("[data-run-head]")).toHaveText("智能体在做");
  await expect(page.locator("[data-runbar-body] [data-meter='spent']")).toHaveText("已花 $0.32 / $2.00");
  await expect(page.locator("[data-dock]")).toBeVisible();
});

test("状态条：预算用完时填追加金额继续；出了故障时立即重试", async ({ page, request }) => {
  await runTask(request, "run-ex", "exhausted");
  await page.goto("/p/run-ex");
  const bar = page.locator("section[data-runbar]");
  await expect(bar).toHaveAttribute("data-runbar", "exhausted");
  await bar.locator('[data-action="run-add"]').click();
  await expect(page.locator('[data-field="run-add"]')).toBeFocused();
  await page.locator('[data-field="run-add"]').fill("2");
  await page.locator('[data-field="run-resume-text"]').fill("把说明写完");
  await page.locator('[data-action="run-resume-send"]').click();
  await expect(bar).toHaveAttribute("data-runbar", "scheduling");
  await expect(page.locator(".tk-rail")).toContainText("$4.00");

  await runTask(request, "run-retry", "retrying");
  await page.goto("/p/run-retry");
  await expect(bar).toHaveAttribute("data-runbar", "retrying");
  await expect(page.locator("[data-run-retry-when]")).toHaveText("第 1 次重试，约 10 秒后开始");
  await bar.locator('[data-action="run-retry"]').click();
  await expect(page.locator("[data-run-retry-msg]")).toHaveText("已叫它马上重试");
  await expect(page.locator("[data-run-retry-when]")).toHaveText("第 1 次重试，马上开始");
});

for (const [width, height] of [[390, 844], [900, 760]] as const) {
  test(`状态条：${width}px 宽时那一行吸顶、高 48px，标签条排在它下面；按钮都在一行里`, async ({ page, request }) => {
    await runTask(request, "run-req", "requests");
    await page.setViewportSize({ width, height });
    await page.goto("/p/run-req");
    await expect(page.locator("[data-conn-label]")).toHaveText("实时");
    const bar = page.locator("section[data-runbar]");
    await expect(bar).toHaveAttribute("data-pending", "1");
    // 滚到标签条吸住的位置（正文的开头贴在标签条下面）
    await page.locator(".tk-pane").evaluate((el) => {
      const box = el.closest(".cockpit") as HTMLElement;
      const scroller = getComputedStyle(box).overflowY === "auto" ? box : document.scrollingElement!;
      scroller.scrollTop += el.getBoundingClientRect().top - 48 - 37 - (scroller === box ? box.getBoundingClientRect().top : 0);
    });
    await page.waitForTimeout(150);
    const b = (await bar.boundingBox())!;
    const t = (await page.locator(".tk-tabs").boundingBox())!;
    const root = (await page.locator(".cockpit").boundingBox())!;
    const edge = width < 600 ? 0 : root.y; // 手机上整页滚：贴在视口顶上；窄屏上任务页自己滚：贴在它的顶上
    expect(Math.abs(b.y - edge)).toBeLessThanOrEqual(1);
    expect(b.height).toBe(48);
    expect(Math.abs(t.y - (b.y + 48))).toBeLessThanOrEqual(1);
    // 按钮不换行、不出界
    const acts = (await bar.locator(".rb-acts").boundingBox())!;
    expect(acts.x + acts.width).toBeLessThanOrEqual(width);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    // 一直滚到页面最底下（右栏、时间轴）：状态条还在顶上
    await page.locator(".tk-col > .bottom").evaluate((el) => el.scrollIntoView({ block: "end" }));
    await page.waitForTimeout(150);
    expect(Math.abs((await bar.boundingBox())!.y - edge)).toBeLessThanOrEqual(1);
    expect(Math.abs((await page.locator(".tk-tabs").boundingBox())!.y - (edge + 48))).toBeLessThanOrEqual(1);
    // 吸顶时点“逐个批”：卡片在下面那一块里展开，页面滚回去给它
    await page.locator('[data-action="run-requests"]').click();
    await expect(page.locator('[data-runbar-body] [data-card="scope"] [data-action="approve"]')).toBeVisible();
  });
}

// 宽屏（cz 2026-12-06）：1100 以上正文是自己的滚动盒，条吸在这个盒的顶上，只吸上面那一行，下面的细节块照常滚走。
const WIDE = { width: 1440, height: 900 } as const;
/** 正文滚动盒（宽屏上的 .tk-scroll）的顶与底。 */
const scrollBox = async (page: Page) => (await page.locator("[data-task-scroll]").boundingBox())!;
const toBottom = (page: Page) => page.locator("[data-task-scroll]").evaluate((e) => { e.scrollTop = e.scrollHeight; });

test("状态条：1440×900 宽屏上那一行吸在正文滚动盒的顶上，标签条在它下面，细节块照常滚走，滚到底还在", async ({ page, request }) => {
  await runTask(request, "run-wide", "requests", { long: true });
  await page.setViewportSize(WIDE);
  await page.goto("/p/run-wide");
  await expect(page.locator("[data-conn-label]")).toHaveText("实时");
  const bar = page.locator("section[data-runbar]");
  await expect(bar).toHaveAttribute("data-pending", "1");
  expect(await page.locator("[data-task-scroll]").evaluate((e) => getComputedStyle(e).overflowY)).toBe("auto"); // 宽屏上正文自己滚
  const top = (await scrollBox(page)).y;
  // 往下读一段：条贴在盒顶，高 48，标签条紧贴在它下面；细节块滚到条后面去了
  await page.locator("[data-task-scroll]").evaluate((e) => { e.scrollTop = 600; });
  await page.waitForTimeout(150);
  const b = (await bar.boundingBox())!;
  const t = (await page.locator(".tk-tabs").boundingBox())!;
  const body = (await page.locator("[data-runbar-body]").boundingBox())!;
  expect(Math.abs(b.y - top)).toBeLessThanOrEqual(1);
  expect(b.height).toBe(48);
  expect(Math.abs(t.y - (b.y + 48))).toBeLessThanOrEqual(1);
  expect(body.y + body.height).toBeLessThanOrEqual(b.y + 48 + 1);
  const acts = (await bar.locator(".rb-acts").boundingBox())!;
  expect(acts.x + acts.width).toBeLessThanOrEqual(b.x + b.width);
  // 滚到时间轴底部：条还在盒顶，标签条在它下面不重叠，时间轴在盒子下面看得见
  await toBottom(page);
  await page.waitForTimeout(150);
  const b2 = (await bar.boundingBox())!;
  const t2 = (await page.locator(".tk-tabs").boundingBox())!;
  expect(Math.abs(b2.y - top)).toBeLessThanOrEqual(1);
  expect(Math.abs(t2.y - (b2.y + 48))).toBeLessThanOrEqual(1);
  const tl = (await page.locator(".tk-col > .bottom").boundingBox())!;
  expect(tl.y).toBeGreaterThanOrEqual(b2.y + 48);
  expect(tl.y + tl.height).toBeLessThanOrEqual(WIDE.height + 1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(WIDE.width);
  // 吸顶时点“逐个批”：卡片在下面那一块里展开，盒子滚回去给它
  await page.locator('[data-action="run-requests"]').click();
  await expect(page.locator('[data-runbar-body] [data-card="scope"] [data-action="approve"]')).toBeVisible();
});

for (const [scene, act, field] of [["asked", "run-answer", "ask-answer"], ["halted", "run-resume", "run-resume-text"], ["exhausted", "run-add", "run-add"]] as const) {
  test(`状态条：宽屏上停在“${scene}”，滚到底再点条上的按钮，回话的输入框露在条下面、不被遮住`, async ({ page, request }) => {
    await runTask(request, `run-wide-${scene}`, scene, { long: true });
    await page.setViewportSize(WIDE);
    await page.goto(`/p/run-wide-${scene}`);
    await expect(page.locator("[data-conn-label]")).toHaveText("实时");
    const bar = page.locator("section[data-runbar]");
    await expect(bar).toHaveAttribute("data-runbar", scene);
    await toBottom(page);
    await page.waitForTimeout(150);
    await bar.locator(`[data-action="${act}"]`).click();
    const box = page.locator(`[data-runbar-body] [data-field="${field}"]`);
    await expect(box).toBeFocused();
    await page.waitForTimeout(150);
    const b = (await bar.boundingBox())!;
    const f = (await box.boundingBox())!;
    const sb = await scrollBox(page);
    expect(f.y).toBeGreaterThanOrEqual(b.y + b.height); // 不在吸顶的那一行底下
    expect(f.y + f.height).toBeLessThanOrEqual(sb.y + sb.height + 1); // 在盒子里看得见
    // 输入框正中那一点上最上面的就是它自己：没有条、标签条或别的东西盖在上面
    expect(await box.evaluate((el) => { const r = el.getBoundingClientRect(); const top = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2); return top === el || el.contains(top); })).toBe(true);
  });
}

test("状态条：宽屏的回放里照常显示、照样吸顶，按钮都不能点", async ({ page, request }) => {
  await runTask(request, "run-wide-replay", "asked", { long: true });
  await page.setViewportSize(WIDE);
  await page.goto("/p/run-wide-replay");
  await expect(page.locator("[data-conn-label]")).toHaveText("实时");
  const seq = await page.locator(".cockpit").getAttribute("data-seq");
  await page.goto(`/p/run-wide-replay?as_of=${seq}`);
  await expect(page.locator(".cockpit")).toHaveAttribute("data-conn", "replay");
  const bar = page.locator("section[data-runbar]");
  await expect(bar).toHaveAttribute("data-runbar", "asked");
  await expect(page.locator("[data-run-replay]")).toBeVisible();
  const buttons = bar.locator(".rb-acts button");
  expect(await buttons.count()).toBeGreaterThan(0);
  for (const b of await buttons.all()) await expect(b).toBeDisabled();
  const top = (await scrollBox(page)).y;
  await toBottom(page);
  await page.waitForTimeout(150);
  expect(Math.abs((await bar.boundingBox())!.y - top)).toBeLessThanOrEqual(1);
});

