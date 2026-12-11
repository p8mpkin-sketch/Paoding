"""司南的最小循环（§4.1，D11）：读 /work → 挑一项 → 申请租约（同时预留预算）→ 按租约启动会话。

确定性代码，不调用模型，不写任何与等级有关的东西（I8）：它提交的只有 `lease`。
判定不归它管：/work 里的 judge 项由判官运行器领走，司南只是在判定未决时先不开新任务（开关 `wait_for_judges`）。

并发：会话在线程池里跑（`max_sessions`，默认 3），调度本身仍是单线程——`dispatch` 领租约、把会话交给线程池
就返回，`collect` 收回跑完的。互斥有两层：内核的租约（同一目标上已有在途租约则 `conflict_leased`，Reason
每题至多一个在途）与司南自己记的在途表（同一 Intent 的上一个会话线程没收尾之前不再开）。
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any

from paoding_adapter.contract import SessionPort, pool
from paoding_fenjue.contract import for_problem, params
from paoding_graph.contract import BlobError, BlobPort, GraphPort, GraphReader, spawns

# 编排（功法 H2 的清单 h2.sinan）：先做哪类事项、每类怎么预留。solve 是开放道的求解会话（docs/design/open-lane/）
ORCH = params("H2")  # 此刻的功法；每道题派工时用它开题时那一版的 H2（FJ6，_orch）
TASK_ORDER: tuple[str, ...] = tuple(ORCH["order"])
RESERVE: dict[str, str] = dict(ORCH["reserve"])  # 事项种类 → 预留规则：remainder | intent_capped | fixed | verify_share


def _main(w: dict) -> bool:
    """主循环的求解事项：不带目标的 solve（带目标的是子任务，体质修炼 011）。"""
    return w["kind"] == "solve" and not w.get("target")


def _orch(problem: dict | None) -> dict:
    """这道题的编排参数（功法 H2：事项顺序、预留规则），取它开题时那一版功法（FJ6）。"""
    return for_problem(problem).params("H2")


@dataclass
class SinanConfig:
    token: str
    holder: str = "sn1"
    ttl_s: int = 600
    reserve: dict = field(
        default_factory=lambda: {
            "bootstrap": {"usd_milli": 500, "wall_s": 600},
            "reason": {"usd_milli": 300, "wall_s": 300},
            "verify": {"usd_milli": 500, "wall_s": 600},  # 复核会话的上限；实际再压到验证份额里剩下的
        }
    )
    explore_cap: dict = field(default_factory=lambda: {"usd_milli": 1000, "wall_s": 900})
    max_sessions: int = 3  # 本实例同时在途的会话上限；1 即退回串行
    # —— T-1 结构的开关（附录 B）：关掉后退化为按 /work 给出的顺序 ——
    order_by_gain: bool = True  # explore 之间按 expected_gain 从高到低（估值类字段，只读）
    wait_for_judges: bool = True  # 判定未决时不开新任务：让下一轮 Reason 看到裁决后的图
    thin_bootstrap: bool = True  # Bootstrap 先瘦：预留不超过 bootstrap_share × cap
    # 故障退避用的钟（单调秒数）。司南自己不读时钟：组装根给 time.monotonic，测试给可拨的钟；不给就不退避
    clock: Callable[[], float] | None = None


class Sinan:
    def __init__(self, cfg: SinanConfig, graph: GraphPort, reader: GraphReader, blobs: BlobPort, sessions: SessionPort):
        if cfg.max_sessions < 1:
            raise ValueError("max_sessions 至少为 1")
        self.cfg, self.graph, self.reader, self.blobs, self.sessions = cfg, graph, reader, blobs, sessions
        self.history: list[dict] = []
        self._pool: ThreadPoolExecutor | None = None  # 用到时才建：只读的用法（pick）不起线程
        self._flying: dict[Future, dict] = {}  # 在途会话：{"pid", "item", "lease"}
        self._lock = threading.Lock()
        self._backoff: dict[str, dict] = {}  # 题 → {"n": 接连第几次, "at": 钟上可以再派的时刻, "why": 最近一次的原因}

    # ---------- 在途 ----------

    def in_flight(self, pid: str | None = None) -> list[dict]:
        """本实例交给线程池、还没收回的会话。"""
        with self._lock:
            return [dict(f) for f in self._flying.values() if pid is None or f["pid"] == pid]

    def close(self) -> None:
        """不再接新会话。在途会话由调用方叫停（SessionRunner.kill），这里不等。"""
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)

    # ---------- 选择 ----------

    def pick(self, pid: str) -> dict:
        """从 /work 里挑下一步。返回 {"do": 项} 或 {"wait": 原因} 或 {"stop": 原因}。只读。"""
        st = self.reader.state
        p = st["problems"].get(pid)
        if p is None:
            return {"stop": "unknown_problem"}
        if p.get("closed"):
            return {"stop": "closed"}
        work = self.reader.work(pid)
        leases = [l for l in st["leases"].values() if l["problem_id"] == pid and l["active"]]
        # 判定未决 = /work 里还有 judge 项，或判官已领走、裁决还没落盘（领走后它就不在 /work 里了）。
        # 多线程部署里判官与司南并行，只看 /work 会让 Reason 读到裁决之前的图。
        judging = any(w["kind"] in ("judge", "rejudge") for w in work) or any(l["kind"] == "judge" for l in leases)
        # 召回复核（v1.5）由不含模型的召回运行器做，先于 Bootstrap：没做完之前司南什么都不开
        if any(w["kind"] == "recall" for w in work) or any(l["kind"] == "recall" for l in leases):
            return {"wait": "recall"}
        if self.cfg.wait_for_judges and judging:
            return {"wait": "judge"}
        mine = {(f["item"]["kind"], f["item"].get("target")) for f in self.in_flight(pid)}
        order = _orch(p)["order"]
        tasks = [w for w in work if w["kind"] in order and (w["kind"], w.get("target")) not in mine]
        # Reason 先于新的 Explore：Reason 该跑或正在跑时不开新的 Explore（它会改写 Intent 的格局），
        # 已在途的 Explore 不受影响。串行时这条由排序保证，并发时要显式守住。
        reasoning = any(l["kind"] == "reason" for l in leases) or ("reason", None) in mine
        if reasoning or any(w["kind"] == "reason" for w in tasks):
            tasks = [w for w in tasks if w["kind"] != "explore"]
        if self._verify_room(st, pid) <= 0:  # 验证份额花完了：交付照常等人看，只是不复核
            tasks = [w for w in tasks if w["kind"] != "verify"]
        # 故障退避只挡主循环的求解会话（cz 2026-12-02）：solve 在退避时把它从候选里拿掉、照常挑别的，都不剩才等。
        # 子任务（带目标的 solve，体质修炼 011）只领一次租约，不在退避里
        par = pool.Params.of(_orch(p))
        if par is not None:  # 多题并行（h2.sinan@7，焚决 26 QY6）：钱池的子任务按份额与空位派，它们在做时不叫领头的
            tasks = self._parallel(st, pid, tasks, leases, par)
        bo = self.backoff(pid) if any(_main(w) for w in tasks) else None
        if bo is not None and bo["in_s"] > 0:
            tasks = [w for w in tasks if not _main(w)]
            if not tasks:
                return {"wait": "backoff", **bo}
        if not tasks:
            if judging:
                return {"wait": "judge"}
            if reasoning:
                return {"wait": "reason"}
            if leases or mine:
                return {"wait": "in_flight"}
            humans = [w for w in work if w["kind"] == "human"]
            return {"stop": "needs_human", "items": humans} if humans else {"stop": "idle"}
        return {"do": min(tasks, key=lambda w: self._rank(st, w, tasks, order))}

    def _parallel(self, st: dict, pid: str, tasks: list, leases: list, par: pool.Params) -> list:
        """多题并行时哪些项此刻能派（焚决 26 QY6）：
        - 钱池的子任务：同时在做的不到 par.max 个、钱池分得出一份（pool.share）才派；
        - 领头的（主循环）：有子任务在做、或等着派又分得出钱时不叫，等它们回来（r5：领头的被挡下后两分钟里
          连起十几个主循环）。
        带份额的老式子任务（体质修炼 011）照旧。"""
        running = sum(1 for l in leases if l["kind"] == "solve" and l.get("target"))
        fund = self._share(st, pid, par)
        waiting = any(x["state"] == "pending" and pool.pooled(x) for x in spawns(st, pid))
        busy = running > 0 or (waiting and fund > 0)
        out = []
        for w in tasks:
            if w["kind"] == "solve" and w.get("target"):
                sp = next((x for x in st["problems"][pid].get("spawns") or [] if x["id"] == w["target"]), None)
                if (
                    sp is not None
                    and pool.pooled(sp)
                    and (running >= par.max or fund == 0 or self._share(st, pid, par, sp) == 0)
                ):
                    continue
            elif _main(w) and busy:
                continue
            out.append(w)
        return out

    def _share(self, st: dict, pid: str, par: pool.Params, sp: dict | None = None) -> int:
        """钱池子任务 sp 此刻领多少（毫美元）；不给 sp 就答此刻有没有哪一件分得出钱（各件里最大的一份）。0 即分不出。
        第一版按等着的个数平分；第二版（probe）分头一轮与深做（pool.next_share）。"""
        p = st["problems"][pid]
        active = [l for l in st["leases"].values() if l["problem_id"] == pid and l["active"]]
        keep = bool(_orch(p).get("keep_verify_share"))
        fund = pool.pool_of(self.reader.budget(pid), p, active, par, keep)
        return pool.next_share(fund, [x for x in spawns(st, pid) if pool.pooled(x)], par, sp)

    def _rank(self, st: dict, w: dict, tasks: list, order: list) -> tuple:
        gain = 0.0
        if w["kind"] == "explore" and self.cfg.order_by_gain:
            gain = float(st["intents"][w["target"]].get("expected_gain") or 0.0)
        return (order.index(w["kind"]), -gain, tasks.index(w))

    def _verify_room(self, st: dict, pid: str) -> int:
        """验证份额里还能预留多少（金额轨）：verify_share × cap − 已花 − 判官与复核在途的预留。"""
        b = self.reader.budget(pid)
        cap = b["cap"].get("usd_milli", 0)
        share = float(st["problems"][pid]["budget"].get("verify_share") or 0)
        pool = sum(
            l["reserve"].get("usd_milli", 0)
            for l in st["leases"].values()
            if l["problem_id"] == pid and l["active"] and l["kind"] in ("judge", "verify")
        )
        return int(share * cap) - int(b["verify_spent"]["usd_milli"]) - int(pool)

    def _reserve(self, st: dict, pid: str, w: dict) -> dict:
        if w["kind"] == "solve" and w.get("target"):  # 子任务（体质修炼 011）：预留就是主循环分给它的那一份
            p = st["problems"][pid]
            sp = next(x for x in p.get("spawns") or [] if x["id"] == w["target"])
            wall = int(sp.get("wall_s") or p["budget"]["wall_s"])
            if pool.pooled(sp):  # 钱池的子任务（体质修炼 015、焚决 26 QY6）：此刻从题的钱池里分一份
                par = pool.Params.of(_orch(p)) or pool.Params()
                return {"usd_milli": max(1, self._share(st, pid, par, sp)), "wall_s": wall}
            return {"usd_milli": int(sp["usd_milli"]), "wall_s": wall}
        rule = _orch(st["problems"][pid])["reserve"][w["kind"]]
        # 开了复核的题（h2.sinan@2 的 keep_verify_share），求解会话的余额预留让出验证份额里还没花的部分：
        # 不然求解会话花到收尾线，复核就没钱可用（地图 Q34）
        if rule == "remainder":
            # 开放道（open-lane §3.3）：一个会话做到底，预留题里剩下的全部金额；哮天犬在预留的 90% 处叫它收尾交付，
            # 所以最后 10% 是收尾保留。接力的下一个会话拿到的是上一个用剩的
            b = self.reader.budget(pid)
            left = b["cap"].get("usd_milli", 0) - b["spent"]["usd_milli"] - b["reserved"]["usd_milli"]
            if _orch(st["problems"][pid]).get("keep_verify_share") and st["problems"][pid].get("review"):
                left -= max(0, self._verify_room(st, pid))
            par = pool.Params.of(_orch(st["problems"][pid]))
            if par is not None:  # 多题并行：领头的只拿安排与收尾的那一份，其余留在钱池里给子任务（焚决 26 QY6）
                left = pool.lead_reserve(int(left), par)
            return {"usd_milli": max(1, int(left)), "wall_s": int(st["problems"][pid]["budget"]["wall_s"])}
        if rule == "verify_share":
            want = dict(self.cfg.reserve[w["kind"]])
            want["usd_milli"] = max(1, min(int(want["usd_milli"]), self._verify_room(st, pid)))
            return want
        if rule == "intent_capped":
            want = st["intents"][w["target"]].get("budget") or self.cfg.explore_cap
            return {k: min(int(want.get(k, v)), v) for k, v in self.cfg.explore_cap.items()}
        r = dict(self.cfg.reserve[w["kind"]])
        if w["kind"] == "bootstrap" and self.cfg.thin_bootstrap:
            b = st["problems"][pid]["budget"]
            r["usd_milli"] = min(r["usd_milli"], int(b["bootstrap_share"] * b["usd_milli"]))
        return r

    # ---------- 开一个会话（不等它跑完） ----------

    def dispatch(self, pid: str) -> dict:
        """挑一项、领租约（同时预留预算）、把会话交给线程池。返回 {"started": 项, "lease": id}，
        或与 pick 同形的 {"wait": …} / {"stop": …}。只由调度线程调用。"""
        with self._lock:
            if len(self._flying) >= self.cfg.max_sessions:
                return {"wait": "capacity"}
        choice = self.pick(pid)
        if "do" not in choice:
            return choice
        w, st = choice["do"], self.reader.state
        # 幂等键带上项本身：同一 seq 上接连领两个租约时，后一个不能被当成前一个的重放
        idem = f"sinan-lease:{pid}:{st['seq']}:{w['kind']}:{w.get('target') or '-'}"
        out = self.graph.submit(
            self.cfg.token,
            pid,
            idem,
            [
                {
                    "op": "lease",
                    "body": {
                        "kind": w["kind"],
                        **({"target": w["target"]} if w.get("target") else {}),
                        "holder": self.cfg.holder,
                        "reserve": self._reserve(st, pid, w),
                        "ttl_s": self.cfg.ttl_s,
                    },
                }
            ],
        )
        if not out["ok"]:
            r = out["results"][0]
            code = r.get("code", "rejected")
            # 别的会话还占着预留或目标：等它们收尾，不是停机
            if code in ("over_budget", "conflict_leased") and self.in_flight():
                return {"wait": code, "item": w}
            return {"stop": code, "item": w, "detail": r.get("detail", "")}
        lid = out["results"][0]["id"]
        if self._pool is None:
            self._pool = ThreadPoolExecutor(max_workers=self.cfg.max_sessions, thread_name_prefix="sinan-session")
        statement = self._statement(pid)
        with self._lock:
            fut = self._pool.submit(self.sessions.run, pid, lid, statement=statement)
            self._flying[fut] = {"pid": pid, "item": w, "lease": lid}
        return {"started": w, "lease": lid}

    def collect(self, timeout: float | None = 0, pid: str | None = None) -> list[dict]:
        """收回跑完的会话，记入 history。timeout=0 不等；None 等到至少一个跑完；正数最多等这么久。
        会话线程里抛出的异常在这里变成一条 status="crashed" 的记录，不带倒调度线程。"""
        with self._lock:
            futs = [f for f, v in self._flying.items() if pid is None or v["pid"] == pid]
        if not futs:
            return []
        ready, _ = wait(futs, timeout=timeout, return_when=FIRST_COMPLETED)
        out = []
        for fut in sorted(ready, key=futs.index):
            with self._lock:
                info = self._flying.pop(fut)
            out.append(self._done(info, fut))
        self.history.extend(out)
        return out

    def _done(self, info: dict, fut: Future) -> dict:
        r = self._record(info, fut)
        self._tally(info["pid"], r)
        return r

    @staticmethod
    def _record(info: dict, fut: Future) -> dict:
        err = fut.exception()
        if err is not None:
            return {
                "did": info["item"],
                "lease": info["lease"],
                "status": "crashed",
                "outcome": None,
                "detail": f"{type(err).__name__}: {err}",
            }
        rec = fut.result()
        out = {
            "did": info["item"],
            "lease": info["lease"],
            "status": rec.status,
            "outcome": (rec.release or {}).get("outcome"),
        }
        calls = getattr(rec, "tool_calls", None)  # 别的 SessionPort 实现可以不报；不报即不知道
        if calls is not None:
            out["tool_calls"] = calls
        if (rec.release or {}).get("why"):
            out["detail"] = rec.release["why"]
        return out

    # ---------- 故障退避（h2.sinan@3） ----------

    def _tally(self, pid: str, r: dict) -> None:
        """一个会话收回之后记账：求解会话一次工具调用都没有就以故障或“什么都没做”结束，接连的次数加一、往后推
        下次可派的时刻；别的结局（做了事、交付了、求助了）清零。只在开题时钉住的编排带 backoff、做完模型的题上算。"""
        if not _main(r["did"]):  # 子任务出错不推迟主循环（体质修炼 011：它们只领一次，由主循环决定再不再交）
            return
        p = self.reader.state["problems"].get(pid)
        rule = _orch(p).get("backoff") if p is not None and p.get("exec_model") == "continuous" else None
        if not rule or self.cfg.clock is None:
            return
        idle = r.get("tool_calls", 0) == 0  # 收不回记录（线程里抛了异常）的当作一次都没调
        # 以“什么都没做”正常结束（nothing）而一次工具都没调的同样算（17 §4.3 第 4 条末句）：内核把它看成“正在安排”，
        # 不退避的话会一个接一个地起空会话
        failed = r["status"] == "crashed" or r["outcome"] in ("failed", "expired", "nothing")
        with self._lock:
            if not (idle and failed):
                self._backoff.pop(pid, None)
                return
            n = self._backoff.get(pid, {}).get("n", 0) + 1
            wait_s = min(int(rule["cap_s"]), int(rule["base_s"]) * 2 ** (n - 1))
            why = r.get("detail") or f"会话以 {r['outcome'] or r['status']} 结束，一次工具调用都没有"
            self._backoff[pid] = {"n": n, "at": self._now() + wait_s, "wait_s": wait_s, "why": why}

    def backoff(self, pid: str) -> dict | None:
        """这道题此刻是否在退避：{"retry": 下一次是接连第几次重试, "in_s": 还要等几秒, "wait_s": 这一档的间隔,
        "why": 最近一次的原因}；没在退避 None。任务页顶部“出了故障，正在重试”读这个（17 §4.6），不进事件账。"""
        with self._lock:
            b = self._backoff.get(pid)
            if b is None:
                return None
            left = max(0.0, b["at"] - self._now())
            return {"retry": b["n"], "in_s": round(left, 1), "wait_s": b["wait_s"], "why": b["why"]}

    def retry_now(self, pid: str) -> bool:
        """人点了“立即重试”：这一次不用等，下一轮就派。接连的次数不清，再失败照旧往上加。没在退避回 False。"""
        with self._lock:
            b = self._backoff.get(pid)
            if b is None:
                return False
            b["at"] = self._now()
            return True

    def _now(self) -> float:
        assert self.cfg.clock is not None  # 只在给了钟时才有退避记录
        return self.cfg.clock()

    # ---------- 一步（串行：开一个会话并等它跑完） ----------

    def step(self, pid: str) -> dict:
        r = self.dispatch(pid)
        if "started" not in r:
            return r
        with self._lock:
            fut = next(f for f, v in self._flying.items() if v["lease"] == r["lease"])
        wait([fut])
        with self._lock:
            info = self._flying.pop(fut)
        done = self._done(info, fut)
        self.history.append(done)
        return done

    def _statement(self, pid: str) -> str:
        st = self.reader.state
        ref = st["problems"][pid]["origin"]["statement_ref"]
        try:
            return self.blobs.get(st["artifacts"][ref]["hash"]).decode("utf-8", "replace")
        except (BlobError, OSError):  # 题面 Blob 不在本机或读不出：会话仍可从任务包里读到 Goal
            return st["problems"][pid]["goal"]["statement"]

    # ---------- 跑到停 ----------

    def run(self, pid: str, max_steps: int = 50, between: Callable[[], Any] | None = None) -> dict:
        """循环到题目关闭、需要人或没有可做的事。between 在每一轮之前调用（单进程部署里用来驱动判官运行器）。

        每一轮：把能开的会话都开出去（至多 max_sessions 个在途），再等至少一个跑完。"""
        waits = 0
        for _ in range(max_steps):
            if between is not None:
                between()
            r = self.dispatch(pid)
            while "started" in r:
                r = self.dispatch(pid)
            if self.in_flight(pid):
                self.collect(None, pid)
                waits = 0
                continue
            if "stop" in r:
                return {**r, "steps": list(self.history)}
            waits += 1
            if between is None or waits > 3:  # 没有人会来推进：交回调用方
                return {"stop": f"waiting_{r['wait']}", "steps": list(self.history)}
        return {"stop": "max_steps", "steps": list(self.history)}
