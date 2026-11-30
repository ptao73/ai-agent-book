"""Agent 的"大脑"：看屏幕，决定下一步点哪儿。

两种实现，接口相同：`decide(screen, observation, last) -> Decision`

- RulePlanner：不需要任何 API Key。用正则识别几类预设指令，再根据当前屏幕
  一步步反应式地操作（看不到目标就滑动），用来演示流程、跑测试。
- ClaudePlanner：真正的大模型 Agent。每一轮把屏幕的文本树交给 Claude，
  Claude 通过工具调用（tap / type_text / scroll / ...）给出一个动作，
  执行结果和新屏幕作为 tool_result 回传，直到它调用 finish。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from phone import APPS, MENU, SIZES


@dataclass
class Decision:
    kind: str                     # "action" | "finish"
    name: str = ""                # tap / type_text / scroll / back / home / open_app
    args: dict = field(default_factory=dict)
    thought: str = ""
    success: bool = True
    summary: str = ""


def act(name, thought="", **args):
    return Decision("action", name, args, thought)


# ====================================================================== 规则版
class RulePlanner:
    label = "规则"

    HELP = ("规则模式能听懂这些说法：\n"
            "· 点一杯大杯冰燕麦拿铁（可加“备注少冰”）\n"
            "· 领取所有优惠券\n"
            "· 记一条便签：明天 9 点开会\n"
            "· 打开/关闭 Wi-Fi、蓝牙、深色模式\n"
            "· 用账号 alice 登录，密码 123456（会演示密码拦截）\n"
            "· 查一下我的订单 / 退出登录\n"
            "多件事可以用“然后”连起来。配置 ANTHROPIC_API_KEY 后切到 Claude 模式可处理任意指令。")

    def __init__(self, instruction: str):
        self.instruction = instruction
        self.screen: dict = {}
        self.last: dict = {}
        self.gen = self._run(instruction)

    def decide(self, screen, observation, last) -> Decision:
        self.screen, self.last = screen, last or {}
        try:
            return next(self.gen)
        except StopIteration as stop:
            ok, summary = stop.value
            return Decision("finish", success=ok, summary=summary)

    # ---------------------------------------------------------- 通用小步骤
    def _visible(self, pred):
        for e in self.screen["elements"]:
            if pred(e):
                return e
        return None

    def _open(self, app, screen=None):
        """确保在某 App 的某一页；不在就重新打开 App（open_app 总是落在首页）。"""
        if self.screen.get("app") != app or (screen and self.screen["screen"] != screen):
            yield act("open_app", f"打开 {dict(APPS)[app]}", app=dict(APPS)[app])

    def _find(self, pred, why):
        """在可滚动列表里找元素：先滑到顶，再一屏屏往下找。"""
        while self.screen["hidden_above"]:
            yield act("scroll", "先滑回顶部", direction="up")
        while True:
            e = self._visible(pred)
            if e:
                return e
            if not self.screen["hidden_below"]:
                return None
            yield act("scroll", f"屏幕上没看到{why}，往下滑", direction="down")

    def _ok(self):
        return self.last.get("status") == "ok"

    # ---------------------------------------------------------- 指令路由
    def _run(self, text):
        parts = [p.strip(" ，,。") for p in re.split(r"然后|接着|之后|，再|；|;", text) if p.strip(" ，,。")]
        done = []
        for part in parts:
            ok, summary = yield from self._one(part)
            done.append(summary)
            if not ok:
                return False, "\n".join(done)
        return True, "\n".join(done)

    def _one(self, t):
        if "退出登录" in t or "注销" in t:
            return (yield from self._logout())
        if "登录" in t:
            return (yield from self._login(t))
        if "券" in t and ("领" in t or "拿" in t):
            return (yield from self._coupons())
        if "订单" in t:
            return (yield from self._orders())
        if re.search(r"便签|笔记|备忘", t):
            return (yield from self._note(t))
        for key, words in (("wifi", ("wifi", "wi-fi", "无线")), ("bluetooth", ("蓝牙",)),
                           ("dark_mode", ("深色", "暗色", "夜间"))):
            if any(w in t.lower() for w in words):
                on = not re.search(r"关|停", t)
                return (yield from self._toggle(key, on))
        drink = next((k for k, n, _ in sorted(MENU, key=lambda m: -len(m[1])) if n in t), None)
        if drink:
            return (yield from self._coffee(t, drink))
        return False, f"没听懂「{t}」。\n{self.HELP}"

    # ---------------------------------------------------------- 各类任务
    def _coffee(self, t, drink):
        size = next((k for k, n, _ in sorted(SIZES, key=lambda s: -len(s[1])) if n in t), "medium")
        temp = "iced" if "冰" in t.split("备注")[0] else "hot"
        m = re.search(r"备注[:：]?\s*(.+)", t)
        note = m.group(1).strip() if m else ""
        name = {k: n for k, n, _ in MENU}[drink]

        yield from self._open("coffee", "menu")
        e = yield from self._find(lambda e: e["id"] == drink, name)
        if not e:
            return False, f"菜单里没找到{name}"
        yield act("tap", f"点开{name}", element_id=drink)
        yield act("tap", "选杯型", element_id=f"size_{size}")
        yield act("tap", "选温度", element_id=f"temp_{temp}")
        yield act("tap", "加入购物车", element_id="add_to_cart")
        yield act("tap", "去购物车", element_id="cart")
        if note:
            yield act("type_text", "填写备注", element_id="note", text=note)
        yield act("tap", "去结算", element_id="checkout")
        yield act("tap", "提交支付（需要用户确认）", element_id="pay")
        if not self._ok():
            return False, f"没有下单：{self.last.get('result', '支付未确认')}"
        return True, self.last["result"]

    def _coupons(self):
        yield from self._open("coupons")
        got = 0
        while self.screen["hidden_above"]:
            yield act("scroll", "先滑回顶部", direction="up")
        while True:
            e = self._visible(lambda e: e["id"].startswith("clip_") and not e.get("disabled"))
            if e:
                yield act("tap", f"领取 {e['text'].split('  ')[0]}", element_id=e["id"])
                got += self._ok()
                continue
            if not self.screen["hidden_below"]:
                break
            yield act("scroll", "这一屏领完了，往下滑", direction="down")
        total = self._visible(lambda e: e["id"] == "clipped_count")
        return True, f"领取了 {got} 张新优惠券（{total['text'] if total else ''}）"

    def _note(self, t):
        m = re.search(r"(?:便签|笔记|备忘)(?:录)?[：:，,\s]*(.*)", t)
        body = (m.group(1) if m else t).strip() or t
        title = body[:12]
        yield from self._open("notes", "list")
        yield act("tap", "新建便签", element_id="new_note")
        yield act("type_text", "写标题", element_id="note_title", text=title)
        yield act("type_text", "写正文", element_id="note_body", text=body)
        yield act("tap", "保存", element_id="save_note")
        return self._ok(), self.last.get("result", "")

    def _toggle(self, key, on):
        yield from self._open("settings", "main")
        e = self._visible(lambda e: e["id"] == key)
        if e["on"] == on:
            return True, f"{e['text']} 本来就是{'开' if on else '关'}的"
        yield act("tap", f"{'打开' if on else '关闭'}{e['text']}", element_id=key)
        return self._ok(), self.last.get("result", "")

    def _login(self, t):
        m = re.search(r"(?:账号|用户名|用户)\s*[:：]?\s*([A-Za-z0-9_@.\-]+)", t)
        p = re.search(r"密码\s*[:：是为]?\s*(\S+)", t)
        if not m:
            return False, "要登录哪个账号？请说“用账号 xxx 登录”"
        yield from self._open("settings", "main")
        if self.screen["status"]["account"]:
            return True, f"已经登录了 {self.screen['status']['account']}"
        yield act("tap", "进入登录页", element_id="login")
        yield act("type_text", "填用户名", element_id="username", text=m.group(1))
        if p:
            yield act("type_text", "填密码", element_id="password", text=p.group(1))
        return False, ("用户名已填好。密码是敏感字段，Agent 不能代填（安全策略）。"
                       "请在左边手机画面上亲自点「密码」输入，再点「登录」。")

    def _logout(self):
        yield from self._open("settings", "main")
        if not self._visible(lambda e: e["id"] == "logout"):
            return True, "当前没有登录账号"
        yield act("tap", "退出登录并清空数据", element_id="logout")
        return self._ok(), self.last.get("result", "")

    def _orders(self):
        yield from self._open("coffee", "menu")
        yield act("tap", "打开我的订单", element_id="orders")
        rows = [e["text"] for e in self.screen["elements"] if e["role"] == "text"]
        return True, "我的订单：\n" + "\n".join(rows)


# ====================================================================== Claude 版
SYSTEM_PROMPT = """你是一个手机操作 Agent，替用户在一台手机上完成任务，就像用户本人在点屏幕。

每一轮你会看到当前屏幕的无障碍树：每行一个元素，带 role、id 和文字。
用工具一次只做一个动作（tap / type_text / scroll / back / home / open_app），
动作结果和新的屏幕会在下一轮返回给你。列表一屏只显示几行，看不到的内容要 scroll。

安全规则由系统强制执行：
- 标着"敏感字段"的输入框（密码、支付密码）你不能输入，会被拦截。需要时请结束任务并请用户亲自填写。
- 标着"需用户确认"的按钮（付款）点了以后会暂停，等用户批准；被拒绝就不要再试。

任务完成、无法完成、或需要用户提供信息时，调用 finish，用简短的中文告诉用户结果。
不要编造屏幕上没有的信息。"""

APP_NAMES = [n for _, n in APPS]


def _tool(name, description, props=None, required=None):
    return {
        "name": name,
        "description": description,
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": props or {},
            "required": required or [],
            "additionalProperties": False,
        },
    }


TOOLS = [
    _tool("tap", "点击屏幕上的一个元素。", {"element_id": {"type": "string", "description": "元素 id"}}, ["element_id"]),
    _tool("type_text", "在输入框里输入文字（会覆盖原内容）。",
          {"element_id": {"type": "string"}, "text": {"type": "string"}}, ["element_id", "text"]),
    _tool("scroll", "上下滑动当前列表一屏。",
          {"direction": {"type": "string", "enum": ["up", "down"]}}, ["direction"]),
    _tool("back", "返回上一页。"),
    _tool("home", "回到桌面。"),
    _tool("open_app", "直接打开一个 App。", {"app": {"type": "string", "enum": APP_NAMES}}, ["app"]),
    _tool("finish", "结束任务并向用户汇报。",
          {"success": {"type": "boolean"}, "summary": {"type": "string", "description": "给用户看的中文结果"}},
          ["success", "summary"]),
]


class ClaudePlanner:
    label = "Claude"

    def __init__(self, instruction: str):
        import anthropic  # 只有用 Claude 模式时才需要安装

        self.anthropic = anthropic
        self.client = anthropic.Anthropic()
        self.model = os.environ.get("AIRTAP_MODEL", "claude-opus-5-5")
        self.effort = os.environ.get("AIRTAP_EFFORT", "medium")
        self.instruction = instruction
        self.messages: list = []
        self.pending_id: str | None = None

    def decide(self, screen, observation, last) -> Decision:
        if self.pending_id is None:
            self.messages.append({"role": "user", "content": f"任务：{self.instruction}\n\n当前屏幕：\n{observation}"})
        else:
            self.messages.append({"role": "user", "content": [{
                "type": "tool_result",
                "tool_use_id": self.pending_id,
                "content": f"{last.get('result', '')}\n\n当前屏幕：\n{observation}",
                "is_error": last.get("status") in ("error", "blocked", "denied"),
            }]})
        a = self.anthropic
        try:
            resp = self.client.beta.messages.create(
                model=self.model,
                max_tokens=16000,
                system=SYSTEM_PROMPT,
                tools=TOOLS,
                tool_choice={"type": "auto", "disable_parallel_tool_use": True},
                messages=self.messages,
                output_config={"effort": self.effort},
                cache_control={"type": "ephemeral"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except a.AuthenticationError:
            return Decision("finish", success=False, summary="Claude API 认证失败：请检查 ANTHROPIC_API_KEY。")
        except a.RateLimitError:
            return Decision("finish", success=False, summary="Claude API 限流了，稍后再试。")
        except a.APIStatusError as e:
            return Decision("finish", success=False, summary=f"Claude API 出错（HTTP {e.status_code}）：{e.message}")
        except a.APIConnectionError:
            return Decision("finish", success=False, summary="连不上 Claude API，检查网络。")

        self.messages.append({"role": "assistant", "content": resp.content})
        if resp.stop_reason == "refusal":
            return Decision("finish", success=False, summary="模型拒绝执行这个任务。")
        if resp.stop_reason == "max_tokens":
            return Decision("finish", success=False, summary="模型输出被截断，任务中止。")

        thought = " ".join(b.text for b in resp.content if b.type == "text").strip()
        call = next((b for b in resp.content if b.type == "tool_use"), None)
        if call is None:
            return Decision("finish", success=True, summary=thought or "（模型没有给出结果）")
        args = dict(call.input)
        if call.name == "finish":
            return Decision("finish", success=bool(args.get("success")), summary=args.get("summary", ""), thought=thought)
        self.pending_id = call.id
        return Decision("action", call.name, args, thought)


def planner_mode() -> str:
    mode = os.environ.get("AIRTAP_PLANNER", "auto")
    if mode == "auto":
        has_key = os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")
        return "claude" if has_key else "rule"
    return mode


def make_planner(instruction: str, mode: str | None = None):
    mode = mode or planner_mode()
    return ClaudePlanner(instruction) if mode == "claude" else RulePlanner(instruction)
