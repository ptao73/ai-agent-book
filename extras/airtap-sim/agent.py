"""Agent 运行时：把"大脑"(planners.py) 和"手机"(phone.py) 接起来。

一个任务的生命周期（对应 Airtap 的使用流程）：

    用户发消息 ──> 建任务 ──> 循环 { 看屏幕 → 大脑决定动作 → Guard 审查 → 执行 }
                                  │                     │
                                  │                     ├─ 敏感字段：直接拦截，告诉大脑
                                  │                     └─ 付款按钮：暂停，等用户在网页上批准
                                  └─> finish：把总结发回聊天

成功的任务可以"存为例程"：记下动作序列，按间隔自动重放；
重放失败（界面变了）就退回让大脑重新做一遍。付款在例程里同样要人确认。
"""

from __future__ import annotations

import itertools
import threading
import time
import uuid
from dataclasses import dataclass, field

from phone import ActionError, Phone
from planners import Decision, make_planner, planner_mode

MAX_STEPS = 40
CONFIRM_TIMEOUT = 600  # 秒


class Guard:
    """安全守卫：只管 Agent 的动作，人亲手操作不受限制。"""

    @staticmethod
    def check(phone: Phone, d: Decision) -> tuple[str, str]:
        if d.name not in ("tap", "type_text"):
            return "allow", ""
        try:
            e = phone.find(d.args.get("element_id", ""))
        except ActionError:
            return "allow", ""  # 让执行阶段报"找不到元素"
        if d.name == "type_text" and e.get("sensitive"):
            return "block", (f"已拦截：「{e['text']}」是敏感字段（密码/支付），"
                             "Agent 不允许输入。请让用户亲自在手机上填写。")
        if d.name == "tap" and e.get("confirm"):
            return "confirm", f"Agent 想点击「{e['text']}」，需要你批准"
        return "allow", ""


@dataclass
class Task:
    instruction: str
    source: str = "chat"              # chat / routine
    planner: str = "rule"
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    status: str = "queued"            # queued / running / waiting_confirm / done / failed
    steps: list = field(default_factory=list)
    summary: str = ""
    pending: dict | None = None       # 等待确认的动作
    created: float = field(default_factory=time.time)
    _decision: threading.Event = field(default_factory=threading.Event, repr=False)
    _approved: bool = field(default=False, repr=False)

    def public(self):
        return {k: v for k, v in self.__dict__.items() if not k.startswith("_")}


@dataclass
class Routine:
    instruction: str
    every_minutes: float
    actions: list
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:6])
    next_run: float = 0.0
    runs: int = 0
    last_status: str = ""

    def public(self):
        return dict(self.__dict__)


class PhoneAgent:
    def __init__(self, phone: Phone | None = None, confirm_handler=None, planner: str | None = None,
                 step_delay: float = 0.0):
        """confirm_handler(task, message) -> bool。不给就等网页上的批准按钮。
        step_delay：每步之间停顿几秒，方便在网页上看清 Agent 的操作。"""
        self.step_delay = step_delay
        self.phone = phone or Phone()
        self.confirm_handler = confirm_handler
        self.planner_override = planner
        self.tasks: list[Task] = []
        self.chat: list[dict] = []
        self.routines: list[Routine] = []
        self.run_lock = threading.Lock()   # 一台手机同一时间只跑一个任务
        self.lock = threading.RLock()
        self._seq = itertools.count()
        self.version = 0

    # ------------------------------------------------------------ 对外接口
    def say(self, who: str, text: str, task_id: str | None = None):
        with self.lock:
            self.chat.append({"n": next(self._seq), "who": who, "text": text, "task": task_id, "t": time.time()})
            self.version += 1

    def submit(self, instruction: str, source="chat", replay=None, background=True) -> Task:
        mode = self.planner_override or planner_mode()
        task = Task(instruction, source=source, planner=mode)
        with self.lock:
            self.tasks.append(task)
            self.version += 1
        if source == "chat":
            self.say("user", instruction, task.id)
        if background:
            threading.Thread(target=self._run, args=(task, replay), daemon=True).start()
        else:
            self._run(task, replay)
        return task

    def resolve(self, task_id: str, approve: bool) -> bool:
        t = self.get(task_id)
        if not t or t.status != "waiting_confirm":
            return False
        t._approved = approve
        t._decision.set()
        return True

    def get(self, task_id):
        return next((t for t in self.tasks if t.id == task_id), None)

    def save_routine(self, task_id: str, every_minutes: float) -> Routine:
        t = self.get(task_id)
        if not t or t.status != "done":
            raise ValueError("只有成功完成的任务才能存为例程")
        actions = [{"name": s["action"], "args": s["args"]} for s in t.steps if s["status"] == "ok"]
        r = Routine(t.instruction, every_minutes, actions, next_run=time.time() + every_minutes * 60)
        with self.lock:
            self.routines.append(r)
            self.version += 1
        self.say("agent", f"已存为例程：每 {every_minutes:g} 分钟执行一次「{t.instruction}」")
        return r

    def delete_routine(self, rid: str):
        with self.lock:
            self.routines = [r for r in self.routines if r.id != rid]
            self.version += 1

    def run_routine_now(self, rid: str):
        r = next((r for r in self.routines if r.id == rid), None)
        if r:
            r.next_run = 0

    def scheduler_loop(self, interval=2.0):
        while True:
            now = time.time()
            for r in list(self.routines):
                if r.next_run <= now and not self.run_lock.locked():
                    r.next_run = now + r.every_minutes * 60
                    r.runs += 1
                    t = self.submit(r.instruction, source="routine", replay=r.actions, background=False)
                    r.last_status = t.status
                    self.version += 1
            time.sleep(interval)

    # ------------------------------------------------------------ 执行
    def _record(self, task, d: Decision, status, result):
        task.steps.append({
            "i": len(task.steps) + 1,
            "thought": d.thought,
            "action": d.name,
            "args": d.args,
            "status": status,       # ok / error / blocked / denied
            "result": result,
            "screen": self.phone.screen()["title"],
        })
        self.version += 1
        return {"status": status, "result": result}

    def _execute(self, task, d: Decision) -> dict:
        verdict, why = Guard.check(self.phone, d)
        if verdict == "block":
            return self._record(task, d, "blocked", why)
        if verdict == "confirm":
            if not self._ask_confirm(task, d, why):
                return self._record(task, d, "denied", "用户拒绝了这个操作，不要再尝试。")
        p = self.phone
        try:
            fn = {
                "tap": lambda: p.tap(d.args["element_id"]),
                "type_text": lambda: p.type(d.args["element_id"], d.args["text"]),
                "scroll": lambda: p.scroll(d.args["direction"]),
                "back": p.back,
                "home": p.home,
                "open_app": lambda: p.open_app(d.args["app"]),
            }[d.name]
        except KeyError:
            return self._record(task, d, "error", f"未知动作 {d.name}")
        try:
            return self._record(task, d, "ok", fn())
        except (ActionError, KeyError) as e:
            return self._record(task, d, "error", f"失败：{e}")

    def _ask_confirm(self, task, d, why) -> bool:
        task.status = "waiting_confirm"
        task.pending = {"action": d.name, "args": d.args, "message": why}
        self.version += 1
        self.say("agent", f"⏸ {why}。请在下方点「批准」或「拒绝」。", task.id)
        if self.confirm_handler:
            ok = bool(self.confirm_handler(task, why))
        else:
            task._decision.clear()
            ok = task._decision.wait(CONFIRM_TIMEOUT) and task._approved
        task.status, task.pending = "running", None
        self.version += 1
        self.say("user" if self.confirm_handler is None else "agent",
                 "批准" if ok else "拒绝（或超时）", task.id)
        return ok

    def _run(self, task: Task, replay=None):
        with self.run_lock:
            task.status = "running"
            self.version += 1
            if task.source == "chat":
                self.say("agent", f"收到（{'Claude' if task.planner == 'claude' else '规则'}模式），开始在手机上操作…", task.id)
            try:
                if replay and self._replay(task, replay):
                    task.status = "done"
                    task.summary = f"例程重放成功：{task.steps[-1]['result'] if task.steps else ''}"
                else:
                    if replay:
                        self._record(task, Decision("action", "note"), "error", "重放失败，改由 Agent 重新执行")
                    self._plan_loop(task)
            except Exception as e:  # 兜底：任务失败不该拖垮服务
                task.status, task.summary = "failed", f"内部错误：{type(e).__name__}: {e}"
            self.version += 1
            prefix = "[例程] " if task.source == "routine" else ""
            self.say("agent", f"{prefix}{'✅' if task.status == 'done' else '❌'} {task.summary}", task.id)

    def _replay(self, task, actions) -> bool:
        self.phone.home()
        for a in actions:
            res = self._execute(task, Decision("action", a["name"], a["args"], "例程重放"))
            time.sleep(self.step_delay)
            if res["status"] != "ok":
                return False
        return True

    def _plan_loop(self, task: Task):
        try:
            planner = make_planner(task.instruction, task.planner)
        except ImportError:
            task.status, task.summary = "failed", "Claude 模式需要先 pip install anthropic"
            return
        last = None
        for _ in range(MAX_STEPS):
            screen = self.phone.screen()
            d = planner.decide(screen, self.phone.observe_text(), last)
            if d.kind == "finish":
                task.status = "done" if d.success else "failed"
                task.summary = d.summary
                return
            last = self._execute(task, d)
            time.sleep(self.step_delay)
        task.status, task.summary = "failed", f"超过 {MAX_STEPS} 步还没完成，已停止"

    # ------------------------------------------------------------ 给网页的快照
    def snapshot(self):
        with self.lock:
            return {
                "version": self.version + self.phone.version,
                "planner": self.planner_override or planner_mode(),
                "planner_override": self.planner_override,
                "screen": self.phone.screen(),
                "chat": self.chat[-200:],
                "tasks": [t.public() for t in self.tasks[-30:]][::-1],
                "routines": [r.public() for r in self.routines],
            }
