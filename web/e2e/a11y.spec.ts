// 可访问性（95 分计划阶段二第 10 项）：每个页面在亮、暗、高对比三套主题下跑 axe（WCAG 2.1 AA）。
// 只查外壳与页面上真实可交互、可读的部分；标志图形对读屏器隐藏。
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { KAITI } from "../mock/kaiti";
import { runTask, type RunScene } from "./run-task";
import { WIDEN_PID, widenTask } from "./widen-task";

const TOKEN = "mock-human-token";
const PAGES = ["/", "/today", "/inbox", "/problems", "/new", "/import", "/import/platform", "/readings", "/capability", "/capability/analyses", "/capability/analyses/p_fixture_delta_code", "/capability/analyses/p_fixture_delta_code.g2", "/capability/analyses/p_fixture_delta_code.g3", "/capability/analyses/p_fixture_alpha_code/process", "/capability/analyses/p_fixture_gamma_code", "/capability/analyses/p_fixture_beta_code", "/capability/analyses/p_fixture_delta_code.dry", "/capability/candidates", "/models", "/knowledge", "/knowledge/memory", "/settings", "/p/demo-1", "/p/demo-3", "/p/demo-4", "/p/demo-5", "/p/demo-6", "/p/demo-7", "/p/demo-8", "/p/demo-11"];
const THEMES = ["light", "dark", "contrast"];

test.beforeEach(async ({ page, request }) => {
  await request.post("/__e2e/reset");
  await page.addInitScript((t) => {
    sessionStorage.setItem("paoding.human_token", JSON.stringify({ token: t, expires_at: Date.now() + 3600_000 }));
  }, TOKEN);
});

for (const theme of THEMES) {
  for (const path of PAGES) {
    test(`axe：${path}（${theme}）`, async ({ page }) => {
      await page.addInitScript((t) => localStorage.setItem("paoding.theme", t), theme);
      await page.goto(path);
      await expect(page.locator(".shell-status")).toContainText("已连接");
      await page.waitForTimeout(300);
      const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      const found = r.violations.map((v) => `${v.id}（${v.impact}）× ${v.nodes.length}：${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`);
      expect(found).toEqual([]);
    });
  }
}

for (const theme of THEMES) {
  test(`axe：集成记录展开（结论、原方案对照、试火记录与本机原件、成对比较；${theme}）`, async ({ page }) => {
    await page.addInitScript((t) => localStorage.setItem("paoding.theme", t), theme);
    await page.goto("/capability");
    await expect(page.locator(".shell-status")).toContainText("已连接");
    for (const no of ["003", "004"]) await page.click(`[data-ev-dossier="${no}"] [data-action="ev-dossier"]`);
    await expect(page.locator('[data-ev-more="003"] [data-ev-pairs]')).toBeVisible();
    await page.click('[data-ev-more="004"] [data-ev-items] summary');
    await expect(page.locator('[data-ev-more="004"] [data-ev-q]').first()).toBeVisible();
    const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
    const found = r.violations.map((v) => `${v.id}（${v.impact}）× ${v.nodes.length}：${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`);
    expect(found).toEqual([]);
  });
}

for (const theme of THEMES) {
  test(`axe：命令面板打开（${theme}）`, async ({ page }) => {
    await page.addInitScript((t) => localStorage.setItem("paoding.theme", t), theme);
    await page.goto("/problems");
    await expect(page.locator(".shell-status")).toContainText("已连接");
    await page.keyboard.press("Control+k");
    await expect(page.locator("[cmdk-input]")).toBeFocused();
    await page.waitForTimeout(200);
    const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
    expect(r.violations.map((v) => `${v.id}（${v.impact}）× ${v.nodes.length}：${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
  });
}

// 工作区的几个状态：审批卡打开、图视图、给出指导打开（第三期）
for (const theme of THEMES) {
  test(`axe：工作区卡片、图与指导（${theme}）`, async ({ page }) => {
    await page.addInitScript((t) => { localStorage.setItem("paoding.theme", t); localStorage.setItem("paoding.graph_view", "always"); }, theme);
    await page.goto("/p/demo-1?node=goal");
    await expect(page.locator("[data-conn-label]")).toHaveText("实时");
    const scan = async (what: string) => {
      await page.waitForTimeout(200);
      const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      expect(r.violations.map((v) => `${what} ${v.id}（${v.impact}）× ${v.nodes.length}：${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
    };
    await page.locator("[data-todo-item] button").first().click();
    await expect(page.locator(".tk-scroll > .sheet")).toBeVisible();
    await scan("卡片");
    await page.locator('[data-action="tab-graph"]').click();
    await expect(page.locator(".graph-wrap")).toBeVisible();
    await scan("图");
    await page.locator('[data-action="open-inject"]').click();
    await expect(page.locator('[data-card="hint-inject"]')).toBeVisible();
    await scan("指导");
  });
}

// 开放道任务页（v5 第三期）：结果一栏、依据抽屉、采纳确认框、过程一栏
for (const theme of THEMES) {
  test(`axe：开放道任务页（${theme}）`, async ({ page }) => {
    await page.addInitScript((t) => localStorage.setItem("paoding.theme", t), theme);
    const scan = async (what: string) => {
      await page.waitForTimeout(200);
      const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      expect(r.violations.map((v) => `${what} ${v.id}（${v.impact}）× ${v.nodes.length}：${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
    };
    await page.goto("/p/demo-6");
    await expect(page.locator("[data-answer]")).toContainText("LangGraph");
    await scan("结果");
    await page.locator("[data-claim] [data-ref]").first().click();
    await expect(page.locator("[data-evidence] [data-artifact]")).toBeVisible();
    await scan("依据抽屉");
    await page.keyboard.press("Escape");
    await page.locator('[data-ref-class="knowledge"]').click();
    await expect(page.locator("[data-evidence] [data-knowledge]")).toContainText("团队约定");
    await scan("引用的资料");
    await page.keyboard.press("Escape");
    await page.locator('[data-action="adopt-delivery"]').click();
    await expect(page.locator("[data-four]").first()).toBeVisible();
    await scan("采纳确认");
    await page.keyboard.press("Escape");
    await page.locator('[data-task-tab="steps"]').click();
    await expect(page.locator("[data-story] [data-para]").first()).toBeVisible();
    await scan("过程");
    await page.locator('[data-task-tab="struct"]').click();
    await page.locator('[data-action="struct-trace"]').click();
    await expect(page.locator("[data-trace] [data-step]").first()).toBeVisible();
    await scan("执行轨迹");
  });
}

// 结果一栏的排版（任务页滚动与排版修复）：答案里的表格（宽表、数列、产物对照的摘要值）、代码块、
// “没有经过独立判定”的概要、“要你补的”、依据与依据抽屉；摘要值展开与复制之后；再加文件栏的预览与过程栏。
// 整页扫（不限定区域），滚到中间和底部各扫一次：吸顶的标签条盖在内容上时对比度也要过。
for (const theme of THEMES) {
  test(`axe：结果页的表格、产物对照、要你补的与依据（${theme}）`, async ({ page }) => {
    await page.addInitScript((t) => localStorage.setItem("paoding.theme", t), theme);
    const scan = async (what: string) => {
      await page.waitForTimeout(200);
      const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      expect(r.violations.map((v) => `${what} ${v.id}（${v.impact}）× ${v.nodes.length}：${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
    };
    await page.goto("/p/demo-8");
    await expect(page.locator("[data-conn-label]")).toHaveText("实时");
    await expect(page.locator("[data-answer] [data-prose-table]")).toHaveCount(3);
    await expect(page.locator("[data-needs] [data-need]")).toHaveCount(3);
    await scan("结果（顶部）");
    await page.locator('[data-prose-table][data-wide="true"] tbody tr').nth(3).hover();   // 行悬停的底色
    await page.locator("[data-task-scroll]").evaluate((e) => { e.scrollTop = 700; });
    await scan("新表格（滚到中间）");
    const chip = page.locator("[data-answer] [data-hash]").first();
    await chip.locator(".pr-hash-v").click();
    await expect(chip).toHaveAttribute("data-open", "true");
    await chip.locator('[data-action="copy"]').click();
    await scan("产物对照（摘要值展开、点过复制）");
    await page.locator('[data-jump="needs"]').click();
    await expect(page.locator("[data-needs]")).toBeFocused();
    await scan("要你补的");
    await page.locator("[data-task-scroll]").evaluate((e) => { e.scrollTop = e.scrollHeight; });
    await scan("依据（滚到底）");
    await page.locator("[data-claim] [data-ref]").first().click();
    await expect(page.locator("[data-evidence] [data-artifact]")).toBeVisible();
    await scan("依据抽屉");
    await page.keyboard.press("Escape");
    await page.locator('[data-task-tab="files"]').click();
    await expect(page.locator("[data-file-trust]")).toBeVisible();
    await scan("文件");
    await page.locator('[data-task-tab="steps"]').click();
    await expect(page.locator("[data-story] [data-para]").first()).toBeVisible();
    await scan("过程");
    await page.locator('[data-task-tab="struct"]').click();
    await page.locator('[data-action="struct-trace"]').click();
    await expect(page.locator("[data-trace] [data-step]").first()).toBeVisible();
    await scan("执行轨迹");
    await page.locator('[data-task-tab="struct"]').click();
    await expect(page.locator('[role="tabpanel"]')).toHaveAttribute("data-pane", "struct");
    await scan("结构");
  });
}

// 手机宽度下的结果一栏（整页滚动、表格横向滚动）
for (const theme of THEMES) {
  test(`axe：结果页的表格与要你补的，手机宽度（${theme}）`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.addInitScript((t) => localStorage.setItem("paoding.theme", t), theme);
    await page.goto("/p/demo-8");
    await expect(page.locator("[data-answer] [data-prose-table]")).toHaveCount(3);
    await page.waitForTimeout(200);
    const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
    expect(r.violations.map((v) => `${v.id}（${v.impact}）× ${v.nodes.length}：${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
  });
}

// 知识页的记忆一栏：钉住 / 忘掉的确认弹层（v5 第四期）
for (const theme of THEMES) {
  test(`axe：记忆的确认弹层（${theme}）`, async ({ page }) => {
    await page.addInitScript((t) => localStorage.setItem("paoding.theme", t), theme);
    await page.goto("/knowledge/memory");
    await page.locator('[data-mem="m-ex-1"] [data-action="mem-forget"]').click();
    await expect(page.locator('[data-mem-card="m-ex-1"]')).toBeVisible();
    await page.waitForTimeout(200);
    const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
    expect(r.violations.map((v) => `${v.id}（${v.impact}）× ${v.nodes.length}：${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
  });
}

// 知识页的资料一栏：导入抽屉与“试一下”的结果（v5 第四期）
for (const theme of THEMES) {
  test(`axe：资料的导入抽屉与检索结果（${theme}）`, async ({ page }) => {
    await page.addInitScript((t) => localStorage.setItem("paoding.theme", t), theme);
    await page.goto("/knowledge");
    await page.locator('[data-field="kn-query"]').fill("回滚怎么做");
    await page.locator('[data-action="kn-search"]').click();
    await expect(page.locator("[data-hit]").first()).toBeVisible();
    const scan = async () => {
      await page.waitForTimeout(200);
      const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      expect(r.violations.map((v) => `${v.id}（${v.impact}）× ${v.nodes.length}：${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
    };
    await scan();
    await page.locator('[data-action="kn-import"]').click();
    await expect(page.locator("[data-kn-import]")).toBeVisible();
    await scan();
    await page.locator('[data-mode="text"]').click();
    await scan();
  });
}

// L2：读数页“按判定来源分列”表、人工验收卡（demo-5，逐条判到一半）、关闭任务的结果页（demo-3）
for (const theme of THEMES) {
  test(`axe：判定来源分列、人工验收卡与结果页（${theme}）`, async ({ page }) => {
    await page.addInitScript((t) => localStorage.setItem("paoding.theme", t), theme);
    const scan = async (what: string, include?: string) => {
      await page.waitForTimeout(200);
      const b = new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]);
      const r = await (include ? b.include(include) : b).analyze();
      expect(r.violations.map((v) => `${what} ${v.id}（${v.impact}）× ${v.nodes.length}：${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
    };
    await page.goto("/readings");
    await expect(page.locator('[data-by-authority] [data-authority="human"]')).toBeVisible();
    await scan("判定来源表", "[data-by-authority]");
    await page.goto("/p/demo-5");
    await expect(page.locator("[data-conn-label]")).toHaveText("实时");
    await page.locator('[data-todo-item="acceptance:demo-5"] button').click();
    await expect(page.locator('[data-card="acceptance"] [data-accept-item]')).toHaveCount(3);
    await expect(page.locator('[data-card="acceptance"] [data-four]')).not.toHaveCount(0);
    await scan("验收卡（未判）");
    await page.locator('[data-accept-item="a1"] [data-verdict="pass"]').check();
    await page.locator('[data-accept-item="a2"] [data-verdict="fail"]').check();
    await expect(page.locator('[data-field="reject-reason"]')).toBeVisible();
    await scan("验收卡（拒收）");
    await page.goto("/p/demo-3");
    await expect(page.locator("[data-result]")).toBeVisible();
    await scan("结果页", "[data-result]");
  });
}

// v5 第二期：模型页的添加抽屉（测过一次，结果条显示着）
for (const theme of THEMES) {
  test(`axe：模型页添加抽屉（${theme}）`, async ({ page }) => {
    await page.addInitScript((t) => localStorage.setItem("paoding.theme", t), theme);
    await page.goto("/models");
    await expect(page.locator(".shell-status")).toContainText("已连接");
    await page.locator('[data-action="add-model"]').click();
    await page.locator('[data-field="model.name"]').fill("备用");
    await page.locator('[data-field="model.model"]').fill("bad-1");
    await page.locator('[data-action="probe-model"]').click();
    await expect(page.locator("[data-probe-result]")).toHaveAttribute("data-probe-result", "not_found");
    await page.waitForTimeout(200);
    const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
    expect(r.violations.map((v) => `${v.id}（${v.impact}）× ${v.nodes.length}：${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
  });
}

// v5 第三期：任务列表的行菜单、删除确认与选择模式
for (const theme of THEMES) {
  test(`axe：任务列表菜单、删除确认与批量栏（${theme}）`, async ({ page }) => {
    await page.addInitScript((t) => localStorage.setItem("paoding.theme", t), theme);
    await page.goto("/tasks");
    await expect(page.locator(".shell-status")).toContainText("已连接");
    const scan = async (what: string) => {
      await page.waitForTimeout(200);
      const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      expect(r.violations.map((v) => `${what} ${v.id}（${v.impact}）× ${v.nodes.length}：${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
    };
    await page.locator('[data-list] [data-problem] [data-action="row-menu"]').first().click();
    await expect(page.locator("[data-row-menu]")).toBeVisible();
    await scan("行菜单");
    await page.locator('[data-menu="delete"]').click();
    await expect(page.locator("[data-confirm-delete]")).toBeVisible();
    await scan("删除确认");
    await page.keyboard.press("Escape");
    await page.locator('[data-action="select-mode"]').click();
    await page.locator("[data-pick]").first().check();
    await scan("批量栏");
  });
}

// v5 第三期：首页输入框的预算选项展开、严格判定打开
for (const theme of THEMES) {
  test(`axe：首页输入框的选项与严格判定（${theme}）`, async ({ page }) => {
    await page.addInitScript((t) => localStorage.setItem("paoding.theme", t), theme);
    await page.goto("/");
    await expect(page.locator(".shell-status")).toContainText("已连接");
    const scan = async (what: string) => {
      await page.waitForTimeout(200);
      const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      expect(r.violations.map((v) => `${what} ${v.id}（${v.impact}）× ${v.nodes.length}：${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
    };
    await page.locator('button[data-field="budget-tier"]').click();
    await expect(page.locator('[data-pop="budget-tier"]')).toBeVisible();
    await scan("预算选项");
    await page.keyboard.press("Escape");
    await page.locator('[data-action="strict"]').click();
    await expect(page.locator('[data-field="kaiti-answer"]')).toBeVisible();
    await scan("严格判定");
  });
}

// 原文里写明的地址（执行模型重做 §7.3）：新建页那一行、任务页结构一栏顶部那一块与撤销的输入框，各扫一遍。
for (const theme of THEMES) {
  test(`axe：新建后直接可以访问一行、新建时即可访问一块（${theme}）`, async ({ page }) => {
    await page.addInitScript((t) => localStorage.setItem("paoding.theme", t), theme);
    const scan = async (what: string) => {
      await page.waitForTimeout(200);
      const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      expect(r.violations.map((v) => `${what} ${v.id}（${v.impact}）× ${v.nodes.length}：${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
    };
    await page.goto("/new");
    await expect(page.locator(".shell-status")).toContainText("已连接");
    await page.locator('[data-field="kaiti-text"]').fill(KAITI.drafts.stated.text);
    await expect(page.locator("[data-kaiti-stated] [data-stated]")).toHaveCount(3);
    await scan("新建页那一行");
    await page.locator('[data-field="kaiti-text"]').press("Enter");
    await expect(page).toHaveURL(new RegExp(`/p/${KAITI.drafts.stated.out.pid}`));
    await page.locator('[data-task-tab="struct"]').click();
    await expect(page.locator("[data-stated-reach] [data-stated-rule]")).toHaveCount(1);
    await scan("任务页那一块");
    await page.locator('[data-action="stated-revoke"]').click();
    await scan("撤销的输入框");
    await page.locator('[data-field="stated-revoke-reason"]').fill("不该开");
    await page.locator('[data-action="stated-revoke-go"]').click();
    await expect(page.locator("[data-stated-reach] [data-stated-off]")).toBeVisible();
    await scan("撤销之后");
  });
}

// 扩权卡上把申请的端口改宽：三种选法、填错时的提示，各扫一遍。
for (const theme of THEMES) {
  test(`axe：扩权卡上把端口改宽（${theme}）`, async ({ page, request }) => {
    await page.addInitScript((t) => localStorage.setItem("paoding.theme", t), theme);
    const scan = async (what: string) => {
      await page.waitForTimeout(200);
      const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      expect(r.violations.map((v) => `${what} ${v.id}（${v.impact}）× ${v.nodes.length}：${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
    };
    await widenTask(request);
    await page.goto(`/p/${WIDEN_PID}`);
    await expect(page.locator("[data-conn-label]")).toHaveText("实时");
    await page.locator('[data-action="run-requests"]').click();
    const card = page.locator('[data-runbar-body] [data-card="scope"]');
    await expect(card.locator("[data-widen]")).toBeVisible();
    await scan("只这个端口");
    await card.locator('[data-widen-mode="span"]').check();
    await expect(card.locator("[data-widen-error]")).toBeVisible();
    await scan("端口段没填全");
    await card.locator("[data-widen-hi]").fill("32767");
    await expect(card.locator("[data-widen-note]")).toBeVisible();
    await scan("端口段填好");
    await card.locator('[data-widen-mode="all"]').check();
    await scan("整台主机");
  });
}

// 设置页的包源一节：自己的表、就地标出的问题行，各扫一遍（内置的那张在上面 /settings 里已扫过）。
for (const theme of THEMES) {
  test(`axe：设置页包源表（${theme}）`, async ({ page }) => {
    await page.addInitScript((t) => localStorage.setItem("paoding.theme", t), theme);
    const scan = async (what: string) => {
      await page.waitForTimeout(200);
      const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      expect(r.violations.map((v) => `${what} ${v.id}（${v.impact}）× ${v.nodes.length}：${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
    };
    await page.goto("/settings");
    const sec = page.locator("[data-settings-packages]");
    await sec.locator('[data-action="own-packages"]').click();
    await expect(sec.locator('[data-field="net.packages.0"]')).toBeVisible();
    await scan("自己的表");
    await sec.locator('[data-action="add-package"]').click();
    await sec.locator('[data-field="net.packages.4"]').fill("127.0.0.1:3142");
    await expect(sec.locator("[data-package-issue]")).toBeVisible();
    await scan("有问题的行");
  });
}

// 过程列表改成一条一行之后（长会话 demo-9）：收着的行、会话活动面板、全部展开后的全文与输出、点开的组，各扫一遍。
for (const theme of THEMES) {
  test(`axe：过程列表一条一行、展开、连续同类的组（${theme}）`, async ({ page }) => {
    await page.addInitScript((t) => localStorage.setItem("paoding.theme", t), theme);
    const scan = async (what: string) => {
      await page.waitForTimeout(200);
      const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      expect(r.violations.map((v) => `${what} ${v.id}（${v.impact}）× ${v.nodes.length}：${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
    };
    await page.goto("/p/demo-9");
    await expect(page.locator("[data-conn-label]")).toHaveText("实时");
    await page.locator('[data-task-tab="struct"]').click();
    await page.locator('[data-action="struct-trace"]').click();
    await expect(page.locator("[data-trace] [data-run]")).toHaveCount(3);
    await scan("执行轨迹（收着）");
    await page.locator('[data-action="trace-follow"]').click();
    await page.locator("[data-trace] [data-run] .tr-line").first().click();
    await page.locator('[data-trace] [data-flags~="truncated"] .tr-line').click();
    await page.locator('[data-trace] [data-flags~="truncated"]').scrollIntoViewIfNeeded();
    await scan("执行轨迹（点开一组与一条出错的命令）");
    await page.locator('[data-action="trace-expand"]').click();
    await expect(page.locator("[data-trace] [data-row-detail]").first()).toBeVisible();
    await scan("执行轨迹（全部展开）");
    await page.locator("[data-task-scroll]").evaluate((e) => { e.scrollTop = e.scrollHeight; });
    await scan("执行轨迹（全部展开，滚到底）");
  });
}


// 执行图（结构栏）：骨架、全部展开、检视抽屉打开、全屏，各扫一遍；宽屏与手机。
for (const theme of THEMES) {
  for (const [name, width, height] of [["宽屏", 1360, 900], ["手机", 390, 844]] as const) {
    test(`axe：执行图的骨架、展开、检视与全屏，${name}（${theme}）`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await page.addInitScript((t) => localStorage.setItem("paoding.theme", t), theme);
      const scan = async (what: string) => {
        await page.waitForTimeout(300);
        const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
        expect(r.violations.map((v) => `${what} ${v.id}（${v.impact}）× ${v.nodes.length}：${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
      };
      await page.goto("/p/demo-9");
      await page.locator('[data-task-tab="struct"]').click();
      await expect(page.locator("[data-exec-graph] [data-node]").first()).toBeVisible();
      await scan("全部展开");
      await page.locator('[data-action="xg-fold-all"]').click();
      await expect(page.locator("[data-exec-graph]")).toHaveAttribute("data-level", "skeleton");
      await scan("骨架");
      await page.locator('[data-exec-graph] [data-node-kind="group"]').first().click();
      await expect(page.locator("[data-exec-inspect]")).toBeVisible();
      await scan("检视一组");
      await page.locator('[data-action="xg-insp-open-group"]').click();
      await expect(page.locator('[data-action="xg-group-close"]')).toHaveCount(1);
      await scan("展开一组");
      await page.locator('[data-action="xg-open-steps"]').click();
      await expect(page.locator('[data-exec-graph] [data-node-kind="run"]')).toHaveCount(3);
      await scan("展开到步");
      await page.locator(".xg-legend summary").click();
      await scan("图例");
      await page.locator(".xg-legend summary").click();
      await page.locator('[data-exec-graph] [data-node-kind="run"]').first().click();
      await expect(page.locator("[data-exec-inspect]")).toBeVisible();
      await page.locator("[data-exec-inspect] .tr-line").nth(1).click();
      await scan("检视");
      await page.locator('[data-action="xg-insp-close"]').click();
      // 细节层：一步展开成一小列、选中着；一个框收成节点；搜索时其余变淡；按种类筛
      const more = page.locator('[data-action="xg-step-open"]').first();
      const id = (await more.getAttribute("data-step"))!;
      await more.click();
      await expect(page.locator(`[data-detail="${id}"]`)).toBeVisible();
      await page.locator(`[data-node="${id}"]`).click();
      await scan("步展开");
      await page.locator('[data-action="xg-insp-close"]').click();
      await page.locator('[data-action="xg-box-fold"]').first().click();
      await expect(page.locator('[data-node-kind="fold"]')).toHaveCount(1);
      await scan("框收起");
      await page.locator('[data-node-kind="fold"]').click();
      await scan("检视收起的框");
      await page.locator('[data-action="xg-insp-open-box"]').click();
      await page.locator('[data-action="xg-search"]').fill("py");
      await expect(page.locator("[data-exec-hits]")).toBeVisible();
      await scan("搜索");
      await page.locator('[data-action="xg-find-clear"]').click();
      await page.locator('[data-action="xg-filter"]').selectOption("error");
      await scan("按种类筛");
      await page.locator('[data-action="xg-find-clear"]').click();
      await page.locator('[data-action="xg-full"]').click();
      await expect(page.locator("[data-exec-graph]")).toHaveAttribute("data-full", "true");
      await scan("全屏");
    });
  }
}

// 过程一栏的工作记录（demo-10：两个会话、八十多次模型调用）：收着、展开到动作清单、点开原始输出与思考、
// 点开一个“数出来的”标记、搜索时其余段落变淡、滚到底（吸顶的进度带盖在内容上）；宽屏与手机各一遍。
for (const theme of THEMES) {
  for (const [name, width, height] of [["宽屏", 1360, 900], ["手机", 390, 844]] as const) {
    test(`axe：过程的工作记录，${name}（${theme}）`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await page.addInitScript((t) => localStorage.setItem("paoding.theme", t), theme);
      const scan = async (what: string) => {
        await page.waitForTimeout(200);
        const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
        expect(r.violations.map((v) => `${what} ${v.id}（${v.impact}）× ${v.nodes.length}：${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
      };
      await page.goto("/p/demo-10");
      await expect(page.locator("[data-conn-label]")).toHaveText("实时");
      await page.locator('[data-task-tab="steps"]').click();
      await expect(page.locator("[data-story] [data-para]").first()).toBeVisible();
      await page.locator('[data-action="story-follow"]').click();
      await scan("工作记录（收着）");
      // 进度带上的入账说明与右侧的操作（原来在会话活动面板里）
      if (width > 720) await expect(page.locator('[data-story-band] [data-action="band-inject"]')).toBeVisible();
      await page.locator('[data-story] [data-mark]').first().click();
      await expect(page.locator("[data-story] [data-mark-list]").first()).toBeVisible();
      await scan("工作记录（点开一个标记）");
      await page.locator('[data-action="story-expand"]').click();
      await expect(page.locator("[data-story] [data-acts]").first()).toBeVisible();
      await scan("工作记录（展开到动作清单）");
      const bad = page.locator('[data-story] [data-act][data-call-state="bad"] [data-action="act-toggle"]').first();
      await bad.scrollIntoViewIfNeeded();
      await bad.click();
      await expect(page.locator("[data-story] [data-raw]").first()).toBeVisible();
      await page.locator('[data-story] [data-action="heads-toggle"]').first().click();
      await scan("工作记录（原始输出与思考）");
      await page.locator("[data-story-search]").fill("pytest");
      await expect(page.locator("[data-story] [data-para].dim").first()).toBeAttached();
      await scan("工作记录（搜索）");
      await page.locator("[data-story-search]").fill("");
      await page.locator("[data-task-scroll]").evaluate((e) => { e.scrollTop = e.scrollHeight; });
      await page.evaluate(() => scrollTo(0, document.documentElement.scrollHeight));
      await scan("工作记录（滚到底）");
    });
  }
}

// 顶部状态条（17 §9.1；1f）：每种状态、展开的表单与扩权卡，三套主题各扫一遍；手机宽度与宽屏上吸顶的那一行另扫。
const SCENES: RunScene[] = ["working", "asked", "halted", "exhausted", "retrying", "requests", "delivered"];
for (const theme of THEMES) {
  test(`axe：任务页顶部状态条（${theme}）`, async ({ page, request }) => {
    await page.addInitScript((t) => localStorage.setItem("paoding.theme", t), theme);
    const scan = async (what: string) => {
      await page.waitForTimeout(200);
      const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      expect(r.violations.map((v) => `${what} ${v.id}（${v.impact}）× ${v.nodes.length}：${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`)).toEqual([]);
    };
    for (const scene of SCENES) {
      await runTask(request, `run-${scene}`, scene);
      await page.goto(`/p/run-${scene}`);
      await expect(page.locator("[data-conn-label]")).toHaveText("实时");
      await expect(page.locator("section[data-runbar]")).toHaveAttribute("data-runbar", scene === "requests" ? "working" : scene);
      if (scene === "working") await expect(page.locator('[data-run-doing="ok"]')).toBeVisible();
      if (scene === "retrying") await expect(page.locator('[data-run-retry="ok"]')).toBeVisible();
      await scan(scene);
      if (scene === "requests") {
        await page.locator('[data-action="run-requests"]').click();
        await expect(page.locator('[data-runbar-body] [data-card="scope"]')).toBeVisible();
        await scan("条上展开的扩权卡");
      }
      if (scene === "asked") {
        await page.locator('[data-field="ask-answer"]').fill("用 reader");
        await scan("写了回答");
      }
      // 进度板（17 §9.3）：在做与求助两种局面都列了计划；点开一行看全文与历次更新
      if (scene === "working" || scene === "asked") {
        await expect(page.locator("section[data-plan]")).toBeVisible();
        await page.locator('[data-plan-item="2"] [data-action="plan-open"]').click();
        await expect(page.locator('[data-plan-more="2"] [data-plan-history="ok"]')).toBeVisible();
        await scan(`${scene} 进度板点开一行`);
      }
    }
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/p/run-asked");
    await expect(page.locator("section[data-runbar]")).toHaveAttribute("data-runbar", "asked");
    await page.mouse.wheel(0, 600);
    await scan("手机上吸顶");
    await page.locator('[data-plan-item="2"] [data-action="plan-open"]').click();
    await scan("手机上的进度板");
    // 宽屏（cz 2026-12-06）：条吸在正文滚动盒的顶上；滚到底再点“回答”，回话的输入框露在条下面
    await runTask(request, "run-wide-a11y", "asked", { long: true });
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/p/run-wide-a11y");
    await expect(page.locator("section[data-runbar]")).toHaveAttribute("data-runbar", "asked");
    await page.locator("[data-task-scroll]").evaluate((e) => { e.scrollTop = e.scrollHeight; });
    await scan("宽屏上吸顶（滚到底）");
    await page.locator('[data-action="run-answer"]').click();
    await expect(page.locator('[data-field="ask-answer"]')).toBeFocused();
    await scan("宽屏上点了回答");
  });
}

