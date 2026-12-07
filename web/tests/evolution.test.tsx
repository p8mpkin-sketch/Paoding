// 能力配置的演进读数（焚决 04 §7）：在假后端上排版；只读，没有写按钮。集成记录的结论、原方案对照与试火记录（18 U4）。
import { cleanup, fireEvent, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { hrefOf, parseRoute } from "../src/app/router";
import { Evolution } from "../src/pages/Evolution";
import { navOf } from "../src/shell/AppShell";
import { renderWith, rig } from "./helpers";

afterEach(cleanup);
const $ = (c: ParentNode, sel: string) => c.querySelector<HTMLElement>(sel);

describe("能力配置页", () => {
  it("路由与侧栏：/capability", () => {
    expect(hrefOf({ page: "evolution" })).toBe("/capability");
    expect(parseRoute("/capability", "")).toEqual({ page: "evolution" });
    expect(navOf({ page: "evolution" })).toEqual({ key: "evolution", crumbs: ["能力配置"] });
  });

  it("版本历史、结论统计、集成记录（点开看读数）、Holdout 两臂与各版本的任务", async () => {
    const r = rig();
    const { container } = renderWith(r, <Evolution />);
    await waitFor(() => expect($(container, "[data-ev-history]")).not.toBeNull());
    expect($(container, "[data-ev-version]")!.textContent).toBe("v2");
    expect(container.querySelectorAll("[data-ev-history] [data-ev-jie]")).toHaveLength(4);
    expect($(container, '[data-ev-jie="2"]')!.textContent).toContain("新增能力");
    expect($(container, '[data-chart="ev-outcomes"]')!.textContent).toMatch(/新增能力.*无增益/s);
    expect($(container, '[data-ev-dossier="002"] [data-ev-outcome="binghuo"]')!.textContent).toContain("无增益");
    expect($(container, '[data-ev-more="001"]')).toBeNull();
    fireEvent.click($(container, '[data-ev-dossier="001"] [data-action="ev-dossier"]')!);
    expect($(container, '[data-ev-more="001"]')!.textContent).toContain("实时所见可回放率");
    const h = $(container, '[data-ev-holdout="H6:h6.activity@1"]')!;
    expect(h.textContent).toContain("可观测性");
    expect($(h, '[data-ev-metric="done-rate"]')!.textContent).toMatch(/75%.*100%/);
    expect($(h, "[data-ev-few]")).not.toBeNull(); // 一臂只有 1 个已结束的任务：只提示样本少
    expect(container.querySelectorAll("[data-ev-versions] [data-ev-digest]")).toHaveLength(3);
    expect(container.querySelectorAll("button:not([data-action=ev-dossier]):not([data-action=chart-table]):not([data-cap-tab])")).toHaveLength(0); // 只读：除了能力配置的三栏切换
  });

  it("集成记录的结论与两个记号：原方案对照未判、未过挂在列表、版本历史与详情里；详情有判定理由、试火记录、各维读数与成对比较", async () => {
    const r = rig();
    const { container } = renderWith(r, <Evolution />);
    await waitFor(() => expect($(container, '[data-ev-dossier="003"]')).not.toBeNull());
    // 列表：003 系统提议“不及原方案”，挂“未过”；004 按手工修订装入，挂“未判”；划线之前的 001、002 不挂
    const row3 = $(container, '[data-ev-dossier="003"]')!;
    expect($(row3, '[data-ev-outcome="buji"]')!.textContent).toBe("不及原方案（提议） 原方案对照未过");
    expect($(row3, "[data-ev-mark]")!.getAttribute("title")).toContain("判了，输了");
    expect($(container, '[data-ev-dossier="004"] [data-ev-outcome]')!.textContent).toBe("无增益 · 手工修订 原方案对照未判");
    expect(container.querySelectorAll('[data-ev-dossier="001"] [data-ev-mark], [data-ev-dossier="002"] [data-ev-mark]')).toHaveLength(0);
    // 版本历史：手工修订那一行不加版本号，挂记号
    const hist = [...container.querySelectorAll<HTMLElement>("[data-ev-history] [data-ev-jie]")].at(-1)!;
    expect(hist.textContent).toMatch(/手工修订：结果页按阶段分组（演示）（集成记录 004）.*原方案对照未判.*无增益（手工修订，不加版本号）/);
    expect($(container, "[data-ev-marks]")!.textContent).toMatch(/原方案对照未判.*原方案对照未过/);

    fireEvent.click($(row3, '[data-action="ev-dossier"]')!);
    const more = $(container, '[data-ev-more="003"]')!;
    expect($(more, "[data-ev-verdict]")!.textContent).toContain("不及原方案（系统提议，等你评审）");
    expect([...more.querySelectorAll("[data-ev-why] li")].map((x) => x.textContent)).toEqual([
      "留出题上的过线数（外部方案优势）：胜",
      "凭据泄漏数（基线保障）：不退",
      "每题次花费（通用）：不退",
      "原方案对照未过：留出题上的过线数：融合方案比原方案落后 11 个题次，超过噪声底 5",
      "本来够得上全面提升，但移植丢了东西：不及原方案，不收",
    ]);
    expect($(more, '[data-ev-gate="failed"]')!.textContent).toMatch(/原方案对照 未过.*融合方案比原方案落后 11 个题次/);
    const trial = $(more, "[data-ev-trial]")!;
    expect(trial.textContent).toMatch(/读数出自试火记录 4f1c9e0a…d5e6（计划 9a8b7c6d…5e6f，200 个题次，花费 \$41\.25）。一份计划只判一次。/);
    expect($(trial, "[data-ev-canaries]")!.textContent).toContain("st-5d2e8f1a9c3b7e40");
    expect(trial.textContent).toContain("原件留在跑试火的那台电脑上");
    expect($(more, '[data-ev-reading="留出题上的过线数"]')!.textContent).toMatch(/吸收目标，按成对比较.*外部方案优势.*胜.*未过/);
    const pairs = $(more, '[data-ev-pairs="留出题上的过线数"]')!;
    expect(pairs.textContent).toContain("预登记样本 40 题次；噪声底 5");
    expect([...pairs.querySelectorAll("[data-ev-pair]")].map((x) => [x.getAttribute("data-ev-pair"), x.lastElementChild!.textContent])).toEqual([
      ["F:B", "+11"], ["F:A1", "+11"], ["F:A0", "−11"], ["B:B1", "0"],
    ]);
    // 界面里没有设计名词
    expect(container.textContent).not.toMatch(/原形|合火|本火|异火|炼档|品阶|炼化|合炼|反噬/);

    fireEvent.click($(container, '[data-ev-dossier="004"] [data-action="ev-dossier"]')!);
    const m4 = $(container, '[data-ev-more="004"]')!;
    expect($(m4, "[data-ev-installed]")!.textContent).toBe("装入方式：手工修订，不加版本号、不计入成功的集成；原方案对照未判");
    expect($(m4, '[data-ev-gate="unjudged"]')!.textContent).toContain("原方案臂还没有读数（原方案接入的条件不具备时就是这样）");
    expect($(m4, "thead")!.textContent).toBe("指标类别基线基线复跑外部方案移植融合方案门槛噪声底判");
    expect($(m4, "[data-ev-pairs]")).toBeNull();
    // 本机原件：004 定版时存了原件、哈希核过，逐臂与逐项结论；003 还没定版，原件还没存进本机目录
    await waitFor(() => expect($(m4, '[data-ev-original="ok"]')).not.toBeNull());
    expect([...m4.querySelectorAll("[data-ev-arm]")].map((x) => x.getAttribute("data-ev-arm"))).toEqual(["B", "B1", "A1", "F"]);
    expect($(m4, '[data-ev-arm="F"]')!.textContent).toMatch(/融合方案演示模型2026-117c1e04b2…a903302480%\$4\.65/);
    expect(m4.querySelectorAll("[data-ev-items] [data-ev-q]")).toHaveLength(30);
    expect($(m4, "[data-ev-items] summary")!.textContent).toBe("逐项结论（30 项 × 4 条臂）");
    await waitFor(() => expect($(more, '[data-ev-original="missing"]')).not.toBeNull());
    expect($(more, '[data-ev-original="missing"]')!.textContent).toBe("本机目录里没有 003.json：原件在定版评审时才存进去");
    expect(await r.api.evolutionRecord("001")).toMatchObject({ state: "no_trial" });
    await expect(r.api.evolutionRecord("009")).rejects.toMatchObject({ code: "unknown_ref" });
  });
});
