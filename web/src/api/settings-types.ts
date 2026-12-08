// 设置层的应答形状（宪章 03 §2–§7；scripts/settings_hub.py 的 /v1/settings、/v1/keys）。
// 这些端点挂在组装根上，不在图服务的线格式 schema 里，所以不放进生成物 types.ts。
export type Caps = {
  global_usd_milli: number;
  open_usd_milli: number;
  open_wall_s: number;
  practice_usd_milli: number;
  practice_wall_s: number;
};
export type RiskRule = { resource: string; pattern: string; actions: string[]; risk: "r0" | "r1" | "r2" };
// format：上游说哪种格式；可缺，缺省 anthropic（旧快照里没有这一项）。openai 时端点代理改写成 Chat Completions
export type ApiFormat = "anthropic" | "openai";
// context_window（token）、compact_at（百分数）：可缺，交给会话的 CLI 按真窗口压缩（docs/design/fenjue/19-after-r3.md YH2）；页面编辑时原样保留
export type ModelProfile = { name: string; endpoint: string; model: string; family: string; tier: "strong" | "mid" | "light"; key_slot: string; format?: ApiFormat; context_window?: number; compact_at?: number };
// solve：开放道的求解会话。后加的角色，旧快照里可缺，缺即 default 档案、没有 default 时跟 reason（model/settings.ts 的 routeOf）
export type ModelRole = "draft" | "bootstrap" | "reason" | "explore" | "verify" | "solve";
export type Routes = Record<Exclude<ModelRole, "solve">, string> & { solve?: string };
// grants：运行时扩权（docs/design/runtime-grants/ §10.3），设置页的呈现随 §12 第三步；旧快照里可缺
// statement：题面里写明的地址开题就能访问（执行模型重做 §7.3）的回滚开关；可缺，缺省开
export type Grants = { runtime: boolean; auto: { practice: boolean }; statement?: boolean; spans?: boolean };
// budget：时限与花费分开的开关（docs/design/external-verdict/ §5.6）；旧快照里可缺，缺省 wall_mode=elapsed（旧行为）
export type BudgetMode = { wall_mode: "elapsed" | "spend"; life_s: number };
// net：包源表（执行模型重做 §7.1、§7.2）。可缺，缺即内置的那一张（/v1/settings/sources 的 packages.builtin）；
// 写了就以写的为准，空表即一个也不放。每行是 主机:端口
export type NetSettings = { packages: string[] };
export type Settings = {
  caps: Caps;
  risk: RiskRule[];
  models: { profiles: ModelProfile[]; routes: Routes };
  grants?: Grants;
  budget?: BudgetMode;
  net?: NetSettings;
};
export type SettingsDoc = { version: number; digest: string; settings: Settings };
export type SettingsLogEntry = { version: number; from: string | null; to: string; keys: string[]; by: string; ts: number };
/** 密钥槽：没有任何字段是密钥本身；指纹 = 加盐 sha256 前 8 位 + 末 4 位。 */
export type KeySlot = { slot: string; set: boolean; fingerprint: string | null; set_at: number | null; source: "page" | "env" | "config" | "fake" | null; env: string };
export type KeysView = { slots: KeySlot[]; note: string };
/** POST /v1/models/test 的应答：ok 时带延迟；不 ok 时 code 与一句人话（已去掉密钥）。 */
export type ModelProbe = { ok: boolean; latency_ms?: number; status?: number; code?: string; message?: string };
/** 设置页的两节只读（宪章 Q6）：练习道信封（内核此刻加载的那一份）与预算先验表（外部注入的可插拔数据源）。 */
export type PracticeEnvelope = {
  version: number;
  digest: string | null;
  zero_confirm: boolean;
  allow: { resources: string[]; net_patterns: string[]; max_risk: "r0" | "r1" | "r2" };
  judge: { ids: string[]; require_sealed: boolean };
  budget: { usd_milli_max: number; wall_s_max: number };
  goal: { max_attempts_max: number };
};
export type PriorTier = { usd_milli: number; wall_s: number; bootstrap_share: number | null; note: string };
/** live：这个部署的组装根放行了哪几样（可缺，缺即都没放行）。没放行的，设置页不出对应的开关：改了也不起作用。
 *  packages.builtin：内置的包源表，设置里没写 net 一节时用的就是它。 */
export type SettingsSources = {
  envelope: PracticeEnvelope;
  priors: { version: string; placeholder: boolean; tiers: Record<string, PriorTier> };
  packages?: { builtin: string[] };
  live?: { statement?: boolean; packages?: boolean; spans?: boolean };
};
