"""仿真手机：一台只存在于内存里的"Android"。

真正的 Airtap 在云端开一台真 Android，让 Agent 像人一样点、输、滑。
这里没有硬件虚拟化，所以用纯 Python 模拟一台手机：

- 每个 App 由若干"屏幕"组成，每个屏幕渲染成一棵扁平的 UI 元素列表
  （类似 Android 无障碍树 / AndroidWorld 里 T3A Agent 看到的东西）。
- 屏幕高度有限：列表一次只显示 VIEWPORT 行，看不到的要滑动（scroll）。
- 元素可以带 `sensitive`（密码 / 支付字段）和 `confirm`（付款按钮）标记，
  供安全守卫（agent.py 里的 Guard）拦截。
- 人和 Agent 走同一套 tap / type / scroll / back / home 接口；
  区别只在于 Agent 的动作要先过 Guard。
"""

from __future__ import annotations

import copy
import threading
from dataclasses import dataclass, field

VIEWPORT = 6  # 列表一屏最多显示几行

MENU = [
    ("americano", "美式", 22),
    ("latte", "拿铁", 28),
    ("oat_latte", "燕麦拿铁", 30),
    ("mocha", "摩卡", 30),
    ("flat_white", "澳白", 29),
    ("cappuccino", "卡布奇诺", 28),
    ("matcha_latte", "抹茶拿铁", 30),
    ("caramel_macchiato", "焦糖玛奇朵", 32),
    ("cold_brew", "冷萃", 26),
]
SIZES = [("medium", "中杯", 0), ("large", "大杯", 3), ("venti", "超大杯", 6)]
TEMPS = [("hot", "热"), ("iced", "冰")]

COUPONS = [
    ("c_coffee5", "豆豆咖啡 立减5元"),
    ("c_milk", "鲜牛奶 买一送一"),
    ("c_bread", "面包房 满30减8"),
    ("c_fruit", "水果店 9折"),
    ("c_movie", "电影票 立减10元"),
    ("c_taxi", "打车 8折券"),
    ("c_book", "书店 满100减20"),
    ("c_gym", "健身房 体验卡"),
    ("c_wash", "洗衣 首单免费"),
    ("c_flower", "花店 立减15元"),
    ("c_noodle", "面馆 满40减10"),
    ("c_tea", "茶饮 第二杯半价"),
]
COFFEE_COUPON = "c_coffee5"

APPS = [
    ("coffee", "豆豆咖啡"),
    ("coupons", "省钱券"),
    ("notes", "便签"),
    ("settings", "设置"),
]


def el(id, role, text, **kw):
    """一个 UI 元素。role: button / input / toggle / text / list_item。"""
    d = {"id": id, "role": role, "text": text}
    d.update(kw)
    return d


def fresh_state() -> dict:
    return {
        "app": None,            # None = 桌面
        "screen": "home",
        "stack": [],            # 返回栈：[(app, screen, ctx), ...]
        "ctx": {},              # 当前屏幕的上下文，比如正在看哪杯咖啡
        "scroll": 0,
        "toast": "",
        "settings": {"wifi": True, "bluetooth": False, "dark_mode": False},
        "account": None,        # 登录用户名
        "login_form": {"username": "", "password": ""},
        "cart": [],             # [{"item","size","temp","price"}]
        "order_note": "",
        "pay_password": "",
        "orders": [],
        "clipped": [],
        "notes": [],
        "note_draft": {"title": "", "body": ""},
    }


class ActionError(Exception):
    """动作无法执行（元素不存在、不可点击等）。"""


@dataclass
class Phone:
    state: dict = field(default_factory=fresh_state)
    lock: threading.RLock = field(default_factory=threading.RLock)
    version: int = 0  # 每次变化 +1，网页据此刷新

    # ------------------------------------------------------------ 渲染
    def screen(self) -> dict:
        """返回当前屏幕：标题 + 可见元素 + 滚动信息。"""
        with self.lock:
            s = self.state
            title, elements, scrollable = self._render(s)
            hidden_above = hidden_below = 0
            if scrollable is not None:
                head, rows, tail = scrollable
                max_off = max(0, len(rows) - VIEWPORT)
                s["scroll"] = min(s["scroll"], max_off)
                off = s["scroll"]
                visible = rows[off:off + VIEWPORT]
                hidden_above = off
                hidden_below = max(0, len(rows) - off - VIEWPORT)
                elements = head + visible + tail
            return {
                "app": s["app"],
                "app_name": dict(APPS).get(s["app"], "桌面"),
                "screen": s["screen"],
                "title": title,
                "elements": elements,
                "hidden_above": hidden_above,
                "hidden_below": hidden_below,
                "toast": s["toast"],
                "status": {
                    "wifi": s["settings"]["wifi"],
                    "bluetooth": s["settings"]["bluetooth"],
                    "dark_mode": s["settings"]["dark_mode"],
                    "account": s["account"],
                },
                "version": self.version,
            }

    def observe_text(self) -> str:
        """把屏幕转成给大模型看的纯文本（类似无障碍树）。"""
        sc = self.screen()
        lines = [f"[{sc['app_name']}] {sc['title']}"]
        if sc["toast"]:
            lines.append(f"(提示: {sc['toast']})")
        if sc["hidden_above"]:
            lines.append(f"(上方还有 {sc['hidden_above']} 行，可 scroll up)")
        for e in sc["elements"]:
            flags = []
            if e.get("sensitive"):
                flags.append("敏感字段")
            if e.get("confirm"):
                flags.append("需用户确认")
            if e["role"] == "toggle":
                flags.append("开" if e.get("on") else "关")
            if e["role"] == "input":
                v = e.get("value", "")
                if e.get("sensitive") and v:
                    v = "•" * len(v)
                flags.append(f"当前值: {v!r}")
            if e.get("disabled"):
                flags.append("不可用")
            extra = f" ({', '.join(flags)})" if flags else ""
            lines.append(f'- {e["role"]} id="{e["id"]}": {e["text"]}{extra}')
        if sc["hidden_below"]:
            lines.append(f"(下方还有 {sc['hidden_below']} 行，可 scroll down)")
        return "\n".join(lines)

    def _render(self, s):
        """返回 (title, elements, scrollable)。scrollable = (head, rows, tail) 或 None。"""
        app, scr, ctx = s["app"], s["screen"], s["ctx"]
        if app is None:
            return "桌面", [el(f"app_{a}", "button", n) for a, n in APPS], None

        if app == "coffee":
            price = {k: p for k, _, p in MENU}
            name = {k: n for k, n, _ in MENU}
            if scr == "menu":
                head = [el("cart", "button", f"购物车 ({len(s['cart'])})")]
                rows = [el(k, "list_item", f"{n} ¥{p}") for k, n, p in MENU]
                tail = [el("orders", "button", "我的订单")]
                return "菜单", [], (head, rows, tail)
            if scr == "item":
                k = ctx["item"]
                sz, tp = ctx.get("size", "medium"), ctx.get("temp", "hot")
                es = [el("item_title", "text", f"{name[k]}  基础价 ¥{price[k]}")]
                for sk, sn, add in SIZES:
                    es.append(el(f"size_{sk}", "button", f"{sn} +¥{add}", selected=(sz == sk)))
                for tk, tn in TEMPS:
                    es.append(el(f"temp_{tk}", "button", tn, selected=(tp == tk)))
                es.append(el("add_to_cart", "button", "加入购物车"))
                return name[k], es, None
            if scr == "cart":
                es = []
                for i, line in enumerate(s["cart"]):
                    es.append(el(f"line_{i}", "text", self._line_text(line)))
                    es.append(el(f"remove_{i}", "button", "删除"))
                if not s["cart"]:
                    es.append(el("empty", "text", "购物车是空的"))
                es.append(el("note", "input", "备注", value=s["order_note"]))
                es.append(el("checkout", "button", "去结算", disabled=not s["cart"]))
                return "购物车", es, None
            if scr == "checkout":
                total, disc = self._cart_total(s)
                es = [el("summary", "text", f"共 {len(s['cart'])} 杯，合计 ¥{total}"
                         + (f"（已用优惠券 -¥{disc}）" if disc else ""))]
                es.append(el("pay_password", "input", "支付密码", value=s["pay_password"], sensitive=True))
                es.append(el("pay", "button", f"确认支付 ¥{total}", confirm=True))
                return "结算", es, None
            if scr == "orders":
                rows = [el(f"order_{i}", "text", f"订单#{o['no']} ¥{o['total']}：{o['desc']}")
                        for i, o in enumerate(s["orders"])] or [el("none", "text", "还没有订单")]
                return "我的订单", [], ([], rows, [])

        if app == "coupons":
            head = [el("clipped_count", "text", f"已领取 {len(s['clipped'])}/{len(COUPONS)}")]
            rows = []
            for k, n in COUPONS:
                got = k in s["clipped"]
                rows.append(el(f"clip_{k}", "button", f"{n}  [{'已领取' if got else '领取'}]", disabled=got))
            return "今日优惠券", [], (head, rows, [])

        if app == "notes":
            if scr == "list":
                head = [el("new_note", "button", "+ 新建便签")]
                rows = [el(f"note_{i}", "list_item", n["title"] or "(无标题)")
                        for i, n in enumerate(s["notes"])] or [el("none", "text", "还没有便签")]
                return "便签", [], (head, rows, [])
            if scr == "edit":
                d = s["note_draft"]
                return "编辑便签", [
                    el("note_title", "input", "标题", value=d["title"]),
                    el("note_body", "input", "正文", value=d["body"]),
                    el("save_note", "button", "保存"),
                ], None
            if scr == "view":
                n = s["notes"][ctx["index"]]
                return n["title"] or "(无标题)", [el("note_text", "text", n["body"])], None

        if app == "settings":
            st = s["settings"]
            if scr == "main":
                es = [
                    el("wifi", "toggle", "Wi-Fi", on=st["wifi"]),
                    el("bluetooth", "toggle", "蓝牙", on=st["bluetooth"]),
                    el("dark_mode", "toggle", "深色模式", on=st["dark_mode"]),
                ]
                if s["account"]:
                    es.append(el("account_info", "text", f"已登录：{s['account']}"))
                    es.append(el("logout", "button", "退出登录（清空手机数据）"))
                else:
                    es.append(el("login", "button", "登录账号"))
                return "设置", es, None
            if scr == "login":
                f = s["login_form"]
                return "登录", [
                    el("username", "input", "用户名", value=f["username"]),
                    el("password", "input", "密码", value=f["password"], sensitive=True),
                    el("do_login", "button", "登录"),
                ], None
        raise RuntimeError(f"未知屏幕 {app}/{scr}")

    # ------------------------------------------------------------ 工具函数
    @staticmethod
    def _line_text(line):
        n = {k: v for k, v, _ in MENU}[line["item"]]
        return (f"{dict((k, v) for k, v, _ in SIZES)[line['size']]}"
                f"{dict(TEMPS)[line['temp']]}{n} ¥{line['price']}")

    @staticmethod
    def _cart_total(s):
        total = sum(l["price"] for l in s["cart"])
        disc = 5 if COFFEE_COUPON in s["clipped"] and total >= 5 else 0
        return total - disc, disc

    def find(self, element_id: str) -> dict:
        for e in self.screen()["elements"]:
            if e["id"] == element_id:
                return e
        raise ActionError(f"当前屏幕上没有 id={element_id!r} 的元素（可能需要滑动或先进入别的页面）")

    def _go(self, app, screen, ctx=None, push=True):
        s = self.state
        if push:
            s["stack"].append((s["app"], s["screen"], copy.deepcopy(s["ctx"]), s["scroll"]))
        s["app"], s["screen"], s["ctx"], s["scroll"] = app, screen, ctx or {}, 0

    def _changed(self, toast=""):
        self.state["toast"] = toast
        self.version += 1

    # ------------------------------------------------------------ 动作
    def tap(self, element_id: str) -> str:
        with self.lock:
            e = self.find(element_id)
            if e.get("disabled"):
                raise ActionError(f"{e['text']} 当前不可点击")
            s = self.state
            msg = self._tap(s, e)
            self._changed(msg if msg else "")
            return msg or f"点击了「{e['text']}」"

    def _tap(self, s, e):
        i = e["id"]
        if s["app"] is None:
            app = i.removeprefix("app_")
            first = {"coffee": "menu", "coupons": "list", "notes": "list", "settings": "main"}[app]
            self._go(app, first)
            return f"打开了 {dict(APPS)[app]}"
        if e["role"] == "input":
            return f"选中了输入框「{e['text']}」，请用 type 输入内容"

        app, scr = s["app"], s["screen"]
        if app == "coffee":
            if scr == "menu":
                if i == "cart":
                    self._go("coffee", "cart")
                elif i == "orders":
                    self._go("coffee", "orders")
                else:
                    self._go("coffee", "item", {"item": i, "size": "medium", "temp": "hot"})
                return ""
            if scr == "item":
                if i.startswith("size_"):
                    s["ctx"]["size"] = i.removeprefix("size_")
                    return f"已选 {e['text'].split()[0]}"
                if i.startswith("temp_"):
                    s["ctx"]["temp"] = i.removeprefix("temp_")
                    return f"已选 {e['text']}"
                if i == "add_to_cart":
                    c = s["ctx"]
                    base = {k: p for k, _, p in MENU}[c["item"]]
                    add = {k: a for k, _, a in SIZES}[c["size"]]
                    line = {"item": c["item"], "size": c["size"], "temp": c["temp"], "price": base + add}
                    s["cart"].append(line)
                    self._back()
                    return f"已加入购物车：{self._line_text(line)}"
            if scr == "cart":
                if i.startswith("remove_"):
                    line = s["cart"].pop(int(i.removeprefix("remove_")))
                    return f"已删除 {self._line_text(line)}"
                if i == "checkout":
                    self._go("coffee", "checkout")
                    return ""
            if scr == "checkout" and i == "pay":
                total, disc = self._cart_total(s)
                no = 1000 + len(s["orders"]) + 1
                desc = "、".join(self._line_text(l) for l in s["cart"])
                if s["order_note"]:
                    desc += f"（备注：{s['order_note']}）"
                s["orders"].append({"no": no, "total": total, "desc": desc})
                if disc:
                    s["clipped"].remove(COFFEE_COUPON)  # 券用掉了
                s["cart"], s["order_note"], s["pay_password"] = [], "", ""
                s["stack"].clear()
                self._go("coffee", "orders", push=False)
                return f"支付成功，订单#{no}，实付 ¥{total}"
        if app == "coupons" and i.startswith("clip_"):
            k = i.removeprefix("clip_")
            s["clipped"].append(k)
            return f"已领取：{dict(COUPONS)[k]}"
        if app == "notes":
            if i == "new_note":
                s["note_draft"] = {"title": "", "body": ""}
                self._go("notes", "edit")
                return ""
            if i.startswith("note_") and scr == "list":
                self._go("notes", "view", {"index": int(i.removeprefix("note_"))})
                return ""
            if i == "save_note":
                d = s["note_draft"]
                if not (d["title"] or d["body"]):
                    raise ActionError("便签是空的，先输入标题或正文")
                s["notes"].append(dict(d))
                self._back()
                return f"便签已保存：{d['title'] or '(无标题)'}"
        if app == "settings":
            if e["role"] == "toggle":
                s["settings"][i] = not s["settings"][i]
                return f"{e['text']} 已{'打开' if s['settings'][i] else '关闭'}"
            if i == "login":
                s["login_form"] = {"username": "", "password": ""}
                self._go("settings", "login")
                return ""
            if i == "do_login":
                f = s["login_form"]
                if not f["username"] or not f["password"]:
                    raise ActionError("用户名和密码都要填")
                s["account"] = f["username"]
                s["login_form"] = {"username": "", "password": ""}
                self._back()
                return f"已登录 {s['account']}"
            if i == "logout":
                self.wipe()
                return "已退出登录，手机数据已清空"
        return ""  # 纯文本元素，点了没反应

    def type(self, element_id: str, text: str) -> str:
        with self.lock:
            e = self.find(element_id)
            if e["role"] != "input":
                raise ActionError(f"「{e['text']}」不是输入框")
            s = self.state
            target = {
                "note": (s, "order_note"),
                "pay_password": (s, "pay_password"),
                "note_title": (s["note_draft"], "title"),
                "note_body": (s["note_draft"], "body"),
                "username": (s["login_form"], "username"),
                "password": (s["login_form"], "password"),
            }[element_id]
            target[0][target[1]] = text
            self._changed()
            shown = "•" * len(text) if e.get("sensitive") else text
            return f"在「{e['text']}」输入了 {shown!r}"

    def scroll(self, direction: str) -> str:
        with self.lock:
            sc = self.screen()
            s = self.state
            if direction == "down":
                if not sc["hidden_below"]:
                    self._changed()
                    return "已经到底了"
                s["scroll"] += VIEWPORT - 1
            elif direction == "up":
                if not sc["hidden_above"]:
                    self._changed()
                    return "已经到顶了"
                s["scroll"] = max(0, s["scroll"] - (VIEWPORT - 1))
            else:
                raise ActionError("direction 只能是 up 或 down")
            self._changed()
            return f"向{'下' if direction == 'down' else '上'}滑动了一屏"

    def _back(self):
        s = self.state
        if s["stack"]:
            s["app"], s["screen"], s["ctx"], s["scroll"] = s["stack"].pop()
        else:
            s["app"], s["screen"], s["ctx"], s["scroll"] = None, "home", {}, 0

    def back(self) -> str:
        with self.lock:
            self._back()
            self._changed()
            return "返回上一页"

    def home(self) -> str:
        with self.lock:
            s = self.state
            s["app"], s["screen"], s["ctx"], s["scroll"], s["stack"] = None, "home", {}, 0, []
            self._changed()
            return "回到桌面"

    def open_app(self, app: str) -> str:
        """快捷方式：回桌面再点图标（真手机上 Agent 也常这么干）。"""
        names = {a: a for a, _ in APPS} | {n: a for a, n in APPS}
        if app not in names:
            raise ActionError(f"没有这个 App：{app}。可选：{', '.join(n for _, n in APPS)}")
        self.home()
        return self.tap(f"app_{names[app]}")

    def wipe(self):
        """退出登录 = 清空整台手机（Airtap：登出即清除会话）。"""
        with self.lock:
            self.state = fresh_state()
            self.version += 1
