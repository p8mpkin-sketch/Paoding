// 执行图的零行：读不到、还在读、这一刻还没有执行过程、会话刚起，各有一句说明，不留白。
import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { buildTrace } from "../src/model/trace";
import type { ViewModel } from "../src/model/viewmodel";
import { ExecGraph } from "../src/ui/ExecGraph";

afterEach(cleanup);

describe("执行图：零行", () => {
  const vm = {} as ViewModel;
  const show = (data: Parameters<typeof ExecGraph>[0]["data"], live: boolean) =>
    render(<ExecGraph data={data} vm={vm} seq={0} live={live} onLocate={() => {}} />).container;
  const empty = buildTrace([], {});

  it("这一刻还没有执行过程", () => {
    const c = show({ trace: empty, error: null, actErrors: {}, t0: 0 }, false);
    expect(c.querySelector("[data-exec-empty]")?.textContent).toBe("这一刻还没有执行过程。");
    expect(c.querySelector("[data-exec-graph]")).toBeNull();
  });
  it("实时、会话刚起：说图会从这里长出来", () => {
    const c = show({ trace: empty, error: null, actErrors: {}, t0: 0 }, true);
    expect(c.querySelector("[data-exec-empty]")?.textContent).toContain("第一步出来后图会从这里长出来");
  });
  it("还在读、读不到", () => {
    expect(show({ trace: null, error: null, actErrors: {}, t0: 0 }, true).textContent).toBe("读取执行过程…");
    expect(show({ trace: null, error: "连不上", actErrors: {}, t0: 0 }, true).textContent).toContain("读不到执行过程：连不上");
  });
});
