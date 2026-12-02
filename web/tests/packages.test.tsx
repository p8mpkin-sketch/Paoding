// 包源表（执行模型重做 §7.1、§7.2）：设置页的一节与页面上的检查。服务端（scripts/settings_hub.py）写入时再查一遍，
// 这里的检查只是让人在点保存之前就看见问题。
import { cleanup, fireEvent, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { createApi } from "../src/api/client";
import { packageIssues, packageRowIssue } from "../src/model/settings";
import { SettingsPage } from "../src/pages/Settings";
import { renderWith, rig, type Rig } from "./helpers";

afterEach(cleanup);

const BUILTIN = ["deb.debian.org:80", "deb.debian.org:443", "pypi.org:443", "files.pythonhosted.org:443"];

describe("一行包源的检查（与 settings_hub._packages 同样的规则）", () => {
  it.each(["pypi.org:443", "Mirror.Corp:8443", "10.0.0.5:3142", "a:1", "x-1.y.example:65535", "192.168.1.9:80"])("收 %s", (row) => {
    expect(packageRowIssue(row)).toBeNull();
  });
  it.each([
    "", "pypi.org", "pypi.org:0", "pypi.org:065", "pypi.org:65536", "pypi.org:443-444", "pypi.org:*", "*.pypi.org:443",
    "pypi.org:443\n", "https://pypi.org:443", "pypi.org:443/simple", "[::1]:443", "-pypi.org:443", " pypi.org:443",
  ])("形状不对：%j", (row) => {
    expect(packageRowIssue(row)).toMatch(/主机:端口/);
  });
  it.each([
    "localhost:3142", "mirror.localhost:3142", "127.0.0.1:3142", "127.8.0.1:3142", "0.0.0.0:3142", "169.254.169.254:80",
    "224.0.0.1:80", "255.255.255.255:80", "host.docker.internal:3142", "Gateway.Docker.Internal:3142",
  ])("网关一律不放行：%s", (row) => {
    expect(packageRowIssue(row)).toMatch(/这台电脑自己/);
  });
  it("整张表：重复不分大小写，至多 64 行", () => {
    expect(packageIssues(BUILTIN)).toEqual([]);
    expect(packageIssues(["pypi.org:443", "PyPI.org:443"])).toEqual(["包源第 2 行与前面的重复"]);
    expect(packageIssues(Array.from({ length: 65 }, (_, i) => `m${i}.corp:80`))).toEqual(["包源表至多 64 行"]);
    expect(packageIssues(["ok.corp:80", "bad"])).toEqual([expect.stringMatching(/^包源第 2 行要写成 主机:端口/)]);
  });
});

describe("设置页：包源一节", () => {
  const sec = (c: HTMLElement) => c.querySelector<HTMLElement>("[data-settings-packages]");
  const rowIn = (c: HTMLElement, i: number) => c.querySelector<HTMLInputElement>(`[data-field="net.packages.${i}"]`)!;
  const act = (c: HTMLElement, a: string) => c.querySelector<HTMLButtonElement>(`[data-settings-packages] [data-action="${a}"]`)!;
  const save = (c: HTMLElement) => c.querySelector<HTMLButtonElement>('[data-action="save-settings"]')!;
  const puts = (r: Rig) => r.fetch.calls.filter((c) => c.method === "PUT" && c.url === "/v1/settings").map((c) => JSON.parse(c.body!).settings);
  const version = (c: HTMLElement) => c.querySelector(".settings")!.getAttribute("data-settings-version");

  it("设置里没写这一节：只读列出内置的那张，不可编辑", async () => {
    const { container } = renderWith(rig(), <SettingsPage />);
    await waitFor(() => expect(sec(container)).not.toBeNull());
    expect(sec(container)!.querySelector("[data-packages]")!.getAttribute("data-packages")).toBe("builtin");
    expect([...sec(container)!.querySelectorAll("[data-package-row]")].map((e) => e.textContent)).toEqual(BUILTIN);
    expect(sec(container)!.querySelector("input")).toBeNull();
    expect(sec(container)!.querySelector("[data-packages-state]")!.textContent).toContain("内置的表（4 行）");
  });

  it("改成自己的表：从内置的那张起头，改一行、加一行、删一行，保存写进 net.packages", async () => {
    const r = rig();
    const { container } = renderWith(r, <SettingsPage />);
    await waitFor(() => expect(sec(container)).not.toBeNull());
    fireEvent.click(act(container, "own-packages"));
    expect(rowIn(container, 2).value).toBe("pypi.org:443");
    fireEvent.change(rowIn(container, 2), { target: { value: "pypi.mirror.corp:8443" } });
    fireEvent.click(act(container, "add-package"));
    fireEvent.change(rowIn(container, 4), { target: { value: "apt.mirror.corp:3142" } });
    fireEvent.click(container.querySelectorAll<HTMLButtonElement>('[data-action="drop-package"]')[0]);
    fireEvent.click(save(container));
    await waitFor(() => expect(version(container)).toBe("2"));
    expect(puts(r)[0].net).toEqual({ packages: ["deb.debian.org:443", "pypi.mirror.corp:8443", "files.pythonhosted.org:443", "apt.mirror.corp:3142"] });
    expect(sec(container)!.querySelector("[data-packages]")!.getAttribute("data-packages")).toBe("own");
    expect(sec(container)!.querySelector("[data-packages-state]")!.textContent).toContain("4 行");
  });

  it("有问题的行就地标出，保存键不可按；刚加的空行先不标红，但保存键下面列着它", async () => {
    const { container } = renderWith(rig(), <SettingsPage />);
    await waitFor(() => expect(sec(container)).not.toBeNull());
    fireEvent.click(act(container, "own-packages"));
    fireEvent.click(act(container, "add-package"));
    expect(sec(container)!.querySelector("[data-package-issue]")).toBeNull();
    expect(save(container).disabled).toBe(true);
    expect(container.querySelector("[data-settings-issues]")!.textContent).toContain("包源第 5 行要写成 主机:端口");
    fireEvent.change(rowIn(container, 4), { target: { value: "127.0.0.1:3142" } });
    expect(rowIn(container, 4).getAttribute("aria-invalid")).toBe("true");
    expect(sec(container)!.querySelector('[data-package-row="4"] [data-package-issue]')!.textContent).toContain("这台电脑自己");
    fireEvent.change(rowIn(container, 4), { target: { value: "PyPI.org:443" } });
    expect(container.querySelector("[data-settings-issues]")!.textContent).toContain("包源第 5 行与前面的重复");
    expect(save(container).disabled).toBe(true);
    fireEvent.change(rowIn(container, 4), { target: { value: "mirror.corp:443" } });
    expect(container.querySelector("[data-settings-issues]")).toBeNull();
    expect(save(container).disabled).toBe(false);
  });

  it("删到一行都不剩：照样可以保存（空表即一个也不放），页面上说清楚后果", async () => {
    const r = rig();
    const { container } = renderWith(r, <SettingsPage />);
    await waitFor(() => expect(sec(container)).not.toBeNull());
    fireEvent.click(act(container, "own-packages"));
    for (let i = 0; i < BUILTIN.length; i++) fireEvent.click(container.querySelector<HTMLButtonElement>('[data-action="drop-package"]')!);
    expect(sec(container)!.querySelector("[data-packages-state]")!.textContent).toContain("什么也连不上");
    fireEvent.click(save(container));
    await waitFor(() => expect(version(container)).toBe("2"));
    expect(puts(r)[0].net).toEqual({ packages: [] });
  });

  it("改回内置的表：这一节从设置里删掉，别的项原样", async () => {
    const r = rig();
    const { container } = renderWith(r, <SettingsPage />);
    await waitFor(() => expect(sec(container)).not.toBeNull());
    fireEvent.click(act(container, "own-packages"));
    fireEvent.change(rowIn(container, 0), { target: { value: "deb.mirror.corp:80" } });
    fireEvent.click(save(container));
    await waitFor(() => expect(version(container)).toBe("2"));
    fireEvent.click(act(container, "builtin-packages"));
    expect(sec(container)!.querySelector("[data-packages]")!.getAttribute("data-packages")).toBe("builtin");
    fireEvent.click(save(container));
    await waitFor(() => expect(version(container)).toBe("3"));
    const [first, second] = puts(r);
    expect("net" in second).toBe(false);
    const { net: _net, ...rest } = first;
    expect(second).toEqual(rest);
  });

  it("放弃改动：回到读来的那一份", async () => {
    const { container } = renderWith(rig(), <SettingsPage />);
    await waitFor(() => expect(sec(container)).not.toBeNull());
    fireEvent.click(act(container, "own-packages"));
    fireEvent.click(container.querySelector<HTMLButtonElement>('[data-action="revert-settings"]')!);
    expect(sec(container)!.querySelector("[data-packages]")!.getAttribute("data-packages")).toBe("builtin");
  });

  it("没填人的令牌：只读，按钮都不可按", async () => {
    const { container } = renderWith(rig(null), <SettingsPage />);
    await waitFor(() => expect(sec(container)).not.toBeNull());
    expect(act(container, "own-packages").disabled).toBe(true);
  });

  it("部署没有放行（应答里 live.packages 不为真）：不出这一节；设置里已有的表保存别的项时原样带回", async () => {
    const r = rig();
    // 先在服务端写一张自己的表
    const doc = await r.api.settings();
    await r.api.putSettings(doc.digest, { ...doc.settings, net: { packages: ["mirror.corp:443"] } });
    const plain: typeof fetch = async (input, init) => {
      const res = await r.fetch(input, init);
      if (!String(input).endsWith("/v1/settings/sources")) return res;
      const body = (await res.json()) as { live: Record<string, boolean> };
      return new Response(JSON.stringify({ ...body, live: { ...body.live, packages: false } }), { status: 200 });
    };
    const cfg = { ...r.cfg, fetch: plain };
    const { container } = renderWith({ ...r, cfg, api: createApi(cfg) }, <SettingsPage />);
    await waitFor(() => expect(container.querySelector("[data-settings-envelope]")).not.toBeNull()); // 那份应答已经读回来了
    expect(sec(container)).toBeNull();
    fireEvent.click(container.querySelector<HTMLInputElement>('[data-field="grants.auto.practice"]')!);
    fireEvent.click(save(container));
    await waitFor(() => expect(version(container)).toBe("3"));
    expect(puts(r).at(-1).net).toEqual({ packages: ["mirror.corp:443"] });
  });

  it("这个部署没带出内置的表：说一句，改成自己的表时从空表起头", async () => {
    const r = rig();
    const plain: typeof fetch = async (input, init) => {
      const res = await r.fetch(input, init);
      if (!String(input).endsWith("/v1/settings/sources")) return res;
      const { packages: _p, ...rest } = (await res.json()) as Record<string, unknown>;
      return new Response(JSON.stringify(rest), { status: 200 });
    };
    const cfg = { ...r.cfg, fetch: plain };
    const { container } = renderWith({ ...r, cfg, api: createApi(cfg) }, <SettingsPage />);
    await waitFor(() => expect(sec(container)).not.toBeNull());
    expect(sec(container)!.querySelector("[data-packages-unknown]")).not.toBeNull();
    fireEvent.click(act(container, "own-packages"));
    expect(sec(container)!.querySelector("[data-packages-state]")!.textContent).toContain("什么也连不上");
  });

  it("服务端拒了（页面上没拦住的情形）：照常报出来，设置不变", async () => {
    const r = rig();
    const doc = await r.api.settings();
    await expect(r.api.putSettings(doc.digest, { ...doc.settings, net: { packages: ["127.0.0.1:3142"] } })).rejects.toThrow(/不放行/);
    await expect(r.api.putSettings(doc.digest, { ...doc.settings, net: { packages: ["a.corp:80", "A.corp:80"] } })).rejects.toThrow(/重复/);
    expect((await r.api.settings()).version).toBe(1);
  });
});
