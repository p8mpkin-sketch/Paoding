// 前端发出的全部 HTTP 请求都从这里与 stream.ts 走（HT-12：只到图服务 API，没有任何模型端点）。
// 契约是 graph/SPEC.md 的「HTTP 绑定」：读用 GET；写只有 POST /v1/problems、POST …/proposals 与 PUT /v1/blobs，
// 都带人的令牌，与 pd 是同一条提议通道。做完模型的题另有 POST …/retry（人点“立即重试”，司南的运行时动作，不进事件账）。
// 设置层（宪章 03 §7）另有 PUT /v1/settings 与 /v1/keys 的 PUT/DELETE，
// 也只认人的令牌；密钥只经 PUT 发出一次，没有任何读端点能把它读回来。一句话开题多三个：PUT /v1/vault（答案只写不读）
// 与起草服务的 POST /v1/drafts、/v1/drafts/extract（组装根挂在图服务上，同源；只算不写，模型调用在服务端，前端不碰模型）。
import type { KnChunk, KnJob, KnPut, KnSearch, KnSourceVerb, KnSources } from "./knowledge-types";
import type { MemCard, MemDecision, MemRow, MemSeen } from "./memory-types";
import type {
  ArtifactView, BudgetResponse, BudgetSeriesResponse, SnapshotPart, SnapshotResponse, TicksResponse, CardKind, CardResponse, Catalog, ErrorBody, EventsResponse, GraphView, HintTrace, JudgeEntry,
  NodeEvidence, Op, OpResult, OpenReadingsView, ProblemInput, ProblemsView, ProfilePreview, ProposalResponse, ScopeRule, StatusView, VaultRef, WorkView,
} from "./types";
import type { KaitiAcceptance, KaitiExtract, KaitiOverrides, KaitiVetted, PlatformEntry, PlatformTask } from "./kaiti";
import { HUMAN_OPS } from "./ops";
import type { SessionActivity } from "./activity-types";
import type { RetryView } from "./run-types";
import type { AlertRow, TelemetryPage } from "./telemetry-types";
import type { EvoTrialRecord, Evolution } from "./evolution-types";
import type { AnArtifactView, AnDecideBody, AnSubmitted, AnalysesView, AnalysisDetail, BangView } from "./analysis-types";
import type { KeySlot, KeysView, ModelProbe, ModelProfile, Settings, SettingsDoc, SettingsLogEntry, SettingsSources } from "./settings-types";

export type ApiConfig = {
  /** 图服务的基址；同源部署时为空串。 */
  base: string;
  /** 人的令牌（本机配置）。组件令牌永不进入前端。读端点不带它。 */
  token: string | null;
  fetch: typeof fetch;
};

export class ApiError extends Error {
  constructor(readonly status: number, readonly code: string | null, readonly detail: string, readonly extra?: unknown) {
    super(code ? `${code}${detail ? `：${detail}` : ""}` : detail);
  }
}

/** 幂等键只用于"同一请求的重试"。改正后重交必须换新键（graph/SPEC.md 的调用方惯例）。 */
export const newIdemKey = (): string => crypto.randomUUID();

const enc = encodeURIComponent;
const withAsOf = (path: string, asOf?: number, extra: Record<string, string> = {}) => {
  const q = new URLSearchParams(extra);
  if (asOf !== undefined) q.set("as_of", String(asOf));
  const s = q.toString();
  return s ? `${path}?${s}` : path;
};

export function createApi(cfg: ApiConfig) {
  async function call(method: "GET" | "POST" | "PUT" | "DELETE", path: string, body?: BodyInit, contentType?: string, auth = false): Promise<Response> {
    const write = method !== "GET" || auth;
    if (write && !cfg.token) throw new ApiError(401, "forbidden_op", "还没有配置人的令牌（页面右上角）");
    const res = await cfg.fetch(cfg.base + path, {
      method,
      headers: { ...(write ? { authorization: `Bearer ${cfg.token}` } : {}), ...(contentType ? { "content-type": contentType } : {}) },
      body,
      credentials: "omit",
    });
    if (!res.ok) {
      let e: Partial<ErrorBody> = {};
      try {
        e = (await res.json()) as ErrorBody;
      } catch {
        /* 非 JSON 的错误体 */
      }
      const { ok: _ok, code: _c, detail: _d, ...extra } = e as Record<string, unknown>;
      throw new ApiError(res.status, e.code ?? null, e.detail ?? `HTTP ${res.status}`, Object.keys(extra).length ? extra : undefined);
    }
    return res;
  }
  const get = async <T>(path: string): Promise<T> => (await call("GET", path)).json() as Promise<T>;
  const post = async <T>(path: string, body: unknown): Promise<T> =>
    (await call("POST", path, JSON.stringify(body), "application/json")).json() as Promise<T>;

  const json = (body: unknown) => JSON.stringify(body);

  /** 一批提议被内核拒绝仍是 200，逐条结果在 results 里；这里把"整批被拒"变成异常。 */
  function accepted(r: ProposalResponse): Extract<OpResult, { ok: true }>[] {
    if (!r.ok) {
      const bad = r.results.find((x) => !x.ok && x.code !== "batch_aborted") ?? r.results.find((x) => !x.ok);
      const b = bad as Extract<OpResult, { ok: false }> | undefined;
      throw new ApiError(200, b?.code ?? "schema_error", b?.detail ?? "提议被拒", b?.card);
    }
    return r.results as Extract<OpResult, { ok: true }>[];
  }
  function onlyHuman(ops: Op[]) {
    for (const o of ops) if (!HUMAN_OPS.has(o.op)) throw new Error(`不是人可提交的操作：${o.op}`);
  }

  return {
    problems: () => get<ProblemsView>("/v1/problems"),
    /** 开放道读数表（地图 Q35）：交付、反馈、复核读数单独成表，不进解出率。 */
    openReadings: () => get<OpenReadingsView>("/v1/readings/open"),
    status: (pid: string, asOf?: number) => get<StatusView>(withAsOf(`/v1/problems/${enc(pid)}/status`, asOf, { state_hash: "1" })),
    /** 只取前沿：节点本身在 status 里已经有了。 */
    view: (pid: string, asOf?: number) => get<GraphView>(withAsOf(`/v1/problems/${enc(pid)}/view`, asOf, { layer: "title" })),
    budget: (pid: string, asOf?: number) => get<BudgetResponse>(withAsOf(`/v1/problems/${enc(pid)}/budget`, asOf)),
    /** 花费序列（地图 Q15 C2）：点上带累计花费、令牌与时刻。 */
    budgetSeries: (pid: string, step = 1) => get<BudgetSeriesResponse>(`/v1/problems/${enc(pid)}/budget/series?step=${step}`),
    work: (pid: string, asOf?: number) => get<WorkView>(withAsOf(`/v1/problems/${enc(pid)}/work`, asOf)),
    /** 合并读：一次取 status（带 state_hash）、view（layer=title）、budget、work；parts 只要其中几份。 */
    snapshot: (pid: string, asOf?: number, parts?: readonly SnapshotPart[]) =>
      get<SnapshotResponse>(withAsOf(`/v1/problems/${enc(pid)}/snapshot`, asOf, {
        state_hash: "1", ...(parts ? { parts: parts.join(",") } : {}),
      })),
    /** 时间轴刻度：每条事件只有 seq、ts、种类，外加链尾哈希。冷启动用它，不再分页读全部事件。 */
    ticks: (pid: string, asOf?: number) => get<TicksResponse>(withAsOf(`/v1/problems/${enc(pid)}/ticks`, asOf)),
    /** 审计日志的一段。不带 wait：有就返回，没有也立刻返回。 */
    events: (pid: string, after: number) => get<EventsResponse>(`/v1/problems/${enc(pid)}/events?after=${after}&limit=1000`),
    node: (id: string, asOf?: number) => get<NodeEvidence>(withAsOf(`/v1/nodes/${enc(id)}`, asOf, { layer: "evidence" })),
    card: <F = Record<string, unknown>, D = Record<string, unknown>>(pid: string, kind: CardKind, id: string, asOf?: number) =>
      get<CardResponse<F, D>>(withAsOf(`/v1/problems/${enc(pid)}/cards/${kind}/${enc(id)}`, asOf)),
    hintTrace: (hid: string, asOf?: number) => get<HintTrace>(withAsOf(`/v1/hints/${enc(hid)}/trace`, asOf)),
    judges: () => get<{ items: JudgeEntry[]; external_resources: string[] }>("/v1/judges"),
    templates: () => get<Catalog>("/v1/templates"),
    renderers: () => get<Catalog>("/v1/renderers"),
    artifact: (id: string, asOf?: number) => get<ArtifactView>(withAsOf(`/v1/artifacts/${enc(id)}`, asOf)),
    /** 取回 Blob 的字节。调用方自己算 sha256 与登记值比对，不信任服务端的回显。 */
    blob: async (hash: string): Promise<Uint8Array> => new Uint8Array(await (await call("GET", `/v1/blobs/${enc(hash)}`)).arrayBuffer()),

    /** 画像预检：与开题同一个推导函数，不写日志。 */
    profilePreview: (p: { scope: Partial<ScopeRule>[]; goal: { check: { judge_id: string } } | { accept: "open" } }) => post<ProfilePreview>("/v1/profile/preview", p),
    putBlob: async (bytes: Uint8Array): Promise<{ hash: string; size: number }> =>
      (await (await call("PUT", "/v1/blobs", bytes as BodyInit, "application/octet-stream")).json()) as { hash: string; size: number },
    /** 保密库：只写，返回写进 sealed 的引用。答案不进 Blob、不进日志。 */
    putVault: async (bytes: Uint8Array): Promise<VaultRef> =>
      (await (await call("PUT", "/v1/vault", bytes as BodyInit, "application/octet-stream")).json()) as VaultRef,
    /** 一句话开题的前置抽取：确定性，不调模型；输入时实时显示。 */
    draftExtract: (text: string) => post<KaitiExtract>("/v1/drafts/extract", { text }),
    /** 起草并校验。交回 draft（与 nonce）即不再调模型，只重新校验；overrides 是确认卡上人改的风险与预算。 */
    /** raw：上一轮起草不可用、已按原话开题（地图 Q38）；交回人选的项时不再调起草模型。不能与 draft 同给。 */
    /** stated：新建页“开题后直接可以访问”一行的勾选，{地址: 进不进}；这项功能不适用的题上服务端不看它。 */
    draftVet: (body: { text: string; answer?: string; profile?: string; draft?: Record<string, unknown>; raw?: boolean; model?: string; nonce?: string; overrides?: KaitiOverrides; acceptance?: KaitiAcceptance[]; strict?: boolean; stated?: Record<string, boolean> }) =>
      post<KaitiVetted>("/v1/drafts", body),
    // ---- 从平台导入（external-verdict §5.8）----
    // 读也要人的令牌（服务端只对人开放）
    platforms: async () => (await call("GET", "/v1/connectors", undefined, undefined, true)).json() as Promise<{ items: PlatformEntry[] }>,
    platformTasks: async (id: string) =>
      (await call("GET", `/v1/connectors/${enc(id)}/tasks`, undefined, undefined, true)).json() as Promise<{ items: PlatformTask[] }>,
    /** 领题：平台从此刻开始计时。回来的是与起草同形的确认卡与批次，仍由人的令牌提交。 */
    platformImport: (id: string, body: { task: string; nonce?: string; budget?: { usd_milli?: number; wall_s?: number } }) =>
      post<KaitiVetted>(`/v1/connectors/${enc(id)}/import`, body),
    /** 开题：若干条 input 类登记加最后一条 open_problem，Origin 用 "$<下标>" 指向前面的材料。整批原子。 */
    openProblem: async (id: string, materials: Op[], problem: ProblemInput, idemKey: string) => {
      const ops: Op[] = [...materials, { op: "open_problem", body: problem as unknown as Record<string, unknown> }];
      onlyHuman(ops);
      return accepted(await post<ProposalResponse>("/v1/problems", { id, idem_key: idemKey, ops }));
    },
    // ---- 记忆（通鉴，v5 第四期知识页）----
    /** 司南此刻是否在故障退避（17 §4.6）：第几次重试、还要等多久、原因。运行时事实，不在事件账里，所以没有 as_of。 */
    retryView: (pid: string) => get<RetryView>(`/v1/problems/${enc(pid)}/retry`),
    /** 运行流水里的告警（19 YH12）：after 之后的，按种类读（服务端只回 alert，游标照样往前走）。 */
    alerts: (pid: string, after = 0) => get<TelemetryPage<AlertRow>>(`/v1/problems/${enc(pid)}/telemetry?after=${after}&kind=alert&limit=500`),
    /** 人点了“立即重试”：这一次不用等。没在退避时 409 not_backing_off。只认人的令牌。 */
    retryNow: (pid: string) => post<RetryView>(`/v1/problems/${enc(pid)}/retry`, {}),
    activity: (lease: string, after = 0, asOf: number | null = null) =>
      get<SessionActivity>(`/v1/leases/${enc(lease)}/activity?after=${after}${asOf !== null ? `&as_of=${asOf}` : ""}`),
    memory: () => get<{ items: MemRow[]; as_of: number }>("/v1/memory"),
    memoryCard: (id: string) => get<MemCard>(`/v1/memory/items/${enc(id)}`),
    /** 钉住或遗忘：须写理由；seen 取自刚看的卡，卡变了回 409 stale_view。 */
    memoryDecide: (id: string, verb: "pin" | "forget", reason: string, seen: MemSeen) =>
      post<MemDecision>(`/v1/memory/items/${enc(id)}/${verb}`, { reason, seen }),
    // ---- 资料（书库，v5 第四期知识页）----
    knSources: () => get<KnSources>("/v1/knowledge/sources"),
    knJobs: () => get<{ jobs: KnJob[]; as_of: number }>("/v1/knowledge/jobs"),
    /** 新建一份资料：粘贴的文字，或先 putBlob 再交 file。只收网页交来的字节。 */
    knPut: (body: KnPut) => post<{ source: string; revision: number; jobs: KnJob[] }>("/v1/knowledge/sources", body),
    knSource: (id: string, verb: KnSourceVerb) => post<{ ok: true }>(`/v1/knowledge/sources/${enc(id)}/${verb}`, {}),
    /** mask：只对因凭据停下的版本有效，遮盖认出的串后再导入。 */
    knJob: (id: string, revision: number, verb: "retry" | "cancel", mask = false) =>
      post<{ ok: true; jobs: KnJob[] }>(`/v1/knowledge/jobs/${enc(id)}/${revision}/${verb}`, mask ? { mask: true } : {}),
    /** “试一下”：与执行中的检索同一个函数，不登记引用。 */
    knSearch: (q: string, k = 8) => post<KnSearch>("/v1/knowledge/search", { q, k }),
    /** 一段的原文与位置（证据抽屉里引用的资料）。 */
    knChunk: (id: string) => get<KnChunk>(`/v1/knowledge/chunks/${enc(id)}`),
    // ---- 能力配置的演进读数（焚决 04 §7）：只读 ----
    evolution: () => get<Evolution>("/v1/evolution"),
    evolutionRecord: (no: string) => get<EvoTrialRecord>(`/v1/evolution/records/${encodeURIComponent(no)}`),
    /** 方案分析（界面一期）：组装根读引擎工作区；提交第 1 次确认只认人的令牌，校验不过 400，所见交付变了 409 stale_view。 */
    analyses: () => get<AnalysesView>("/v1/analyses"),
    analysis: (run: string) => get<AnalysisDetail>(`/v1/analyses/${enc(run)}`),
    analysisArtifact: (run: string, sha: string) => get<AnArtifactView>(`/v1/analyses/${enc(run)}/artifacts/${enc(sha)}`),
    analysisDecide: (run: string, body: AnDecideBody) => post<{ ok: true; submitted: AnSubmitted }>(`/v1/analyses/${enc(run)}/decision`, body),
    bang: () => get<BangView>("/v1/fenjue/bang"),
    // ---- 设置层 ----
    settings: () => get<SettingsDoc>("/v1/settings"),
    settingsLog: () => get<{ items: SettingsLogEntry[] }>("/v1/settings/log"),
    /** 练习道信封与预算先验：只读，改它们不在设置页（信封随起草组件发版，先验表外部注入）。 */
    settingsSources: () => get<SettingsSources>("/v1/settings/sources"),
    /** base_digest 不是当前摘要 → 409 stale_view（extra.current 是当前摘要）：重读再改。 */
    putSettings: async (baseDigest: string, settings: Settings) =>
      (await call("PUT", "/v1/settings", json({ base_digest: baseDigest, settings }), "application/json")).json() as Promise<SettingsDoc>,
    keys: async () => (await call("GET", "/v1/keys", undefined, undefined, true)).json() as Promise<KeysView>,
    /** 密钥只在这一次请求里出现；调用方发完即清空输入框，不在任何存储里留它。 */
    putKey: async (slot: string, key: string) =>
      (await call("PUT", `/v1/keys/${enc(slot)}`, json({ key }), "application/json")).json() as Promise<KeySlot & { note: string }>,
    clearKey: async (slot: string) => (await call("DELETE", `/v1/keys/${enc(slot)}`)).json() as Promise<KeySlot>,
    clearKeys: async () => (await call("DELETE", "/v1/keys")).json() as Promise<KeysView>,
    /** 测试连接：按档案（可以还没保存）实际调一次上游；密钥只从服务端钥匙环取，不经这里。 */
    testModel: async (profile: Pick<ModelProfile, "endpoint" | "model" | "key_slot" | "format">) =>
      (await call("POST", "/v1/models/test", json({ profile }), "application/json")).json() as Promise<ModelProbe>,

    /** 人的其余操作都走这里。批内只能有人可提交的操作。 */
    propose: async (pid: string, ops: Op[], idemKey: string) => {
      onlyHuman(ops);
      return accepted(await post<ProposalResponse>(`/v1/problems/${enc(pid)}/proposals`, { idem_key: idemKey, ops }));
    },
  };
}
export type Api = ReturnType<typeof createApi>;
