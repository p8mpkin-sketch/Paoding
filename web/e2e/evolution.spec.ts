// 能力配置页（焚决 04 §7）：集成记录点开看结论、原方案对照、试火记录（含本机原件）与成对比较（18 U4）；手机宽度不横向滚动。
import { expect, test } from "@playwright/test";

test.beforeEach(async ({ request }) => {
  await request.post("/__e2e/reset");
});

test("集成记录：列表挂记号，点开看结论与理由、原方案对照、试火记录、各维读数与成对比较", async ({ page }) => {
  await page.goto("/capability");
  await expect(page.locator('[data-ev-dossier="003"] [data-ev-mark]')).toHaveText("原方案对照未过");
  await expect(page.locator('[data-ev-dossier="004"] [data-ev-mark]')).toHaveText("原方案对照未判");
  await page.click('[data-ev-dossier="003"] [data-action="ev-dossier"]');
  const more = page.locator('[data-ev-more="003"]');
  await expect(more.locator("[data-ev-why] li")).toHaveCount(5);
  await expect(more.locator('[data-ev-gate="failed"]')).toContainText("落后 11 个题次");
  await expect(more.locator("[data-ev-trial]")).toContainText("200 个题次");
  await expect(more.locator("[data-ev-pair]")).toHaveCount(4);
  await expect(more.locator('[data-ev-original="missing"]')).toContainText("定版评审时才存进去");
  await page.click('[data-ev-dossier="004"] [data-action="ev-dossier"]');
  const m4 = page.locator('[data-ev-more="004"]');
  await expect(m4.locator("[data-ev-arm]")).toHaveCount(4);
  await m4.locator("[data-ev-items] summary").click();
  await expect(m4.locator("[data-ev-q]")).toHaveCount(30);
  await page.click('[data-ev-dossier="003"] [data-action="ev-dossier"]');
  await expect(more).toHaveCount(0);
});

// 只量页面内容区；宽表在自己的横向滚动框里，不算
test("手机宽度：集成记录展开后内容不超出屏宽", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/capability");
  await expect(page.locator(".shell-status")).toContainText("已连接");
  for (const no of ["003", "004"]) await page.click(`[data-ev-dossier="${no}"] [data-action="ev-dossier"]`);
  await expect(page.locator('[data-ev-more="003"] [data-ev-pairs]')).toBeVisible();
  await page.click('[data-ev-more="004"] [data-ev-items] summary');
  await expect(page.locator('[data-ev-more="004"] [data-ev-q]').first()).toBeVisible();
  const over = await page.evaluate(() => {
    const w = document.documentElement.clientWidth;
    return [...document.querySelectorAll("#content *")].filter((e) => !e.closest(".rd-tbl") && e.getBoundingClientRect().right > w + 1).map((e) => `${e.tagName}.${e.className}`).slice(0, 5);
  });
  expect(over).toEqual([]);
});
