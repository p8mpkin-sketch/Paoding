// Playwright 用的服务：构建产物（dist/）加进程内假后端，剧本不自动播放，测试自己推进。
// 只有测试用的 /__e2e/step 推进一步；页面本身只走 /v1/，与连真图服务时相同。
// /__e2e/append 给测试直接往日志里追加事件：剧本里没有的局面（例如做到做完为止的任务上等人批的申请）由测试自己摆。
import { createServer } from "node:http";
import { readFile } from "node:fs/promises";
import { extname, join, normalize } from "node:path";
import { createMock } from "../mock/backend";
import { nodeMiddleware } from "../mock/node";

const port = Number(process.env.PORT ?? 4317);
const dist = join(import.meta.dirname, "..", "dist");
const TYPES: Record<string, string> = { ".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml" };

let mock = createMock();
let api = nodeMiddleware(mock);

createServer((req, res) => {
  const url = new URL(req.url ?? "/", "http://x");
  if (url.pathname === "/__e2e/step" && req.method === "POST") return void res.writeHead(200).end(JSON.stringify({ moved: mock.step() }));
  if (url.pathname === "/__e2e/reset" && req.method === "POST") {
    mock = createMock();
    api = nodeMiddleware(mock);
    return void res.writeHead(200).end("{}");
  }
  if (url.pathname === "/__e2e/append" && req.method === "POST") {
    const chunks: Buffer[] = [];
    req.on("data", (c: Buffer) => chunks.push(c));
    req.on("end", () => {
      // events 逐条追加；body 里的 "$blob:<文字>" 换成这段文字的 Blob 摘要，"$id:<前缀>:<第几条>" 换成前面某一条的 id
      const { pid, events } = JSON.parse(Buffer.concat(chunks).toString("utf8")) as { pid: string; events: { actor: Parameters<typeof mock.append>[1]; kind: string; body: Record<string, unknown> }[] };
      const seqs: number[] = [];
      const fill = (v: unknown): unknown =>
        typeof v === "string" && v.startsWith("$blob:") ? mock.putBlob(v.slice(6))
        : typeof v === "string" && v.startsWith("$id:") ? `${v.split(":")[1]}_${seqs[Number(v.split(":")[2])]}`
        : Array.isArray(v) ? v.map(fill)
        : v && typeof v === "object" ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, fill(x)]))
        : v;
      for (const e of events) seqs.push(mock.append(pid, fill(e.actor) as typeof e.actor, e.kind, fill(e.body) as Record<string, unknown>).seq);
      res.writeHead(200).end(JSON.stringify({ seqs }));
    });
    return;
  }
  if (url.pathname.startsWith("/v1/")) return api(req, res);
  const file = normalize(join(dist, url.pathname));
  const send = (path: string): Promise<unknown> =>
    readFile(path).then(
      (b) => res.writeHead(200, { "content-type": TYPES[extname(path)] ?? "application/octet-stream" }).end(b),
      (): Promise<unknown> => send(join(dist, "index.html")),              // 前端路由：其余路径都回 index.html
    );
  void send(file.startsWith(dist) && extname(file) ? file : join(dist, "index.html"));
}).listen(port, "127.0.0.1", () => console.log(`e2e 服务在 http://127.0.0.1:${port}`));
