// 任务页顶部状态条的排版（执行模型重做 17 §3.1、§9.1）：内核派生的 run（七种状态之一，外加“有申请等你批”）
// 换成界面上的一句话、色调与人能做的事。纯函数：状态只取服务端给的 run，这里不从别的字段推断它；
// 时间只用视图所在序号的事件时钟（now_ts）与服务端给的钟，不读本机时钟。
import type { RunClock, RunState } from "../api/types";
import { minutes } from "./dashboard";

export type RunKey = RunState["state"] | "unknown";
/** 色调与任务页同一套三义：蓝 = 在做，琥珀 = 等你，绿 = 交付；另有“系统在重试”的中性色与“停了、等你决定”的弱琥珀。 */
export type RunTone = "live" | "plan" | "sys" | "ask" | "wait" | "done";
/** 人能做的事（17 §3.1 最后一栏、§9.4）。feedback 是采纳与不采纳两个按钮。 */
export type RunAction = "halt" | "hint" | "retry" | "answer" | "close" | "resume" | "add" | "follow" | "feedback";

export type RunLine = {
  key: RunKey;
  tone: RunTone;
  /** 状态条的头一句：§3.1 “顶部写什么”那一栏的前半句。后半句（它说的话、原因、做到哪了）由组件接在后面。 */
  head: string;
  /** 同一状态的补充一句；没有为 null。 */
  note: string | null;
  /** 算不算停（§3.1 第三栏），给读屏与样式用。 */
  stop: "no" | "brief" | "system" | "stop" | "limit";
  actions: RunAction[];
};

const AXIS_HEAD: Record<NonNullable<RunState["axis"]>, string> = {
  usd_milli: "预算用完，停了",
  tokens: "token 用完，停了",
  wall_s: "时间用完，停了",
};
const OUTCOME_HEAD: Record<NonNullable<RunState["outcome"]>, string> = {
  answered: "已交付，等你看",
  partial: "交了一部分，等你看",
  blocked: "受阻了，交了说明，等你补",
};

/**
 * 状态条说什么。busy：有在途的求解会话（叫停之后它可能还在收尾）。
 * run 缺失而题是没关的做完模型任务时返回 unknown：读不到就照实说读不到，不由前端猜一个状态。
 */
export function runLine(run: RunState | null, busy: boolean): RunLine {
  if (!run) return { key: "unknown", tone: "sys", head: "读不到智能体现在的状态", note: "服务端这一版没有给出任务状态；下面的过程与结果照常可看。", stop: "system", actions: [] };
  switch (run.state) {
    case "working":
      return { key: "working", tone: "live", head: "智能体在做", note: null, stop: "no", actions: ["halt", "hint"] };
    case "scheduling":
      return { key: "scheduling", tone: "plan", head: "正在安排下一步", note: "上一个会话结束了，下一个马上开始。", stop: "brief", actions: ["halt"] };
    case "retrying":
      return { key: "retrying", tone: "sys", head: "执行环境起不来，正在重试", note: null, stop: "system", actions: ["retry", "halt"] };
    case "asked":
      return { key: "asked", tone: "ask", head: "智能体停了，在等你", note: null, stop: "stop", actions: ["answer", "close"] };
    case "halted":
      return busy
        ? { key: "halted", tone: "wait", head: "你叫停了", note: "在途的会话正在收尾，大约 1 分钟内交出已有结果；做到哪了见下面。", stop: "stop", actions: ["close"] }
        : { key: "halted", tone: "wait", head: "你叫停了", note: "做到哪了见下面的过程。", stop: "stop", actions: ["resume", "close"] };
    case "exhausted": {
      const axis = run.axis ?? "usd_milli";
      return {
        key: "exhausted", tone: "wait", head: AXIS_HEAD[axis],
        note: axis === "wall_s" ? "钱还够：说一句接着做什么就开始新的一轮，时间从那时重新算。做到哪了见下面。" : "做到哪了见下面。",
        stop: "limit", actions: [axis === "wall_s" ? "resume" : "add", "close"],
      };
    }
    case "delivered":
      return { key: "delivered", tone: "done", head: OUTCOME_HEAD[run.outcome ?? "answered"], note: null, stop: "stop", actions: ["follow", "feedback"] };
  }
}

/** 在做时的钟（§9.1）：已工作多久、距时限多久，取服务端给的这一轮的墙钟；有时限的题另给距截止多久。 */
export function clockLine(clock: RunClock | null, nowTs: number): { worked: string; left: string; over: boolean; deadline: string | null } | null {
  if (!clock) return null;
  const left = clock.wall_cap_s - clock.wall_used_s;
  const due = clock.deadline_at !== undefined ? Math.floor((clock.deadline_at - nowTs) / 1000) : null;
  return {
    worked: minutes(Math.max(0, clock.wall_used_s)),
    left: left > 0 ? minutes(left) : "0 秒",
    over: left <= 0,
    deadline: due === null ? null : due > 0 ? `距${clock.deadline_source === "external" ? "平台" : ""}截止 ${minutes(due)}` : `${clock.deadline_source === "external" ? "平台" : ""}截止时间已过`,
  };
}

/** 退避的读数换成一句话：第几次重试、多久之后（司南的运行时事实，见 api/run-types）。 */
export function retryLine(b: { retry: number; in_s: number } | null, fails: number): string {
  if (!b) return `连续 ${fails} 个会话以故障结束；下一次重试马上开始`;
  const when = b.in_s <= 0 ? "马上开始" : `约 ${minutes(Math.ceil(b.in_s))}后开始`;
  return `第 ${b.retry} 次重试，${when}`;
}

/** 状态条在页头里的短说法（窄屏吸顶那一行与页面标题用）。 */
export const RUN_WORD: Record<RunKey, string> = {
  working: "在做",
  scheduling: "正在安排",
  retrying: "正在重试",
  asked: "在等你回答",
  halted: "你叫停了",
  exhausted: "额度用完",
  delivered: "已交付",
  unknown: "状态读不到",
};
