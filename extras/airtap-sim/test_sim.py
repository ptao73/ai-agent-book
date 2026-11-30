"""离线测试：不需要 API Key。  python -m unittest -v test_sim.py"""

import os
import unittest
from types import SimpleNamespace as NS

os.environ["AIRTAP_PLANNER"] = "rule"

from agent import PhoneAgent  # noqa: E402
from phone import ActionError, Phone  # noqa: E402
import planners  # noqa: E402


def run(ins, approve=True, agent=None):
    a = agent or PhoneAgent(confirm_handler=lambda t, m: approve)
    return a, a.submit(ins, background=False)


class PhoneTests(unittest.TestCase):
    def test_scroll_needed_for_long_menu(self):
        p = Phone()
        p.open_app("豆豆咖啡")
        with self.assertRaises(ActionError):
            p.find("cold_brew")          # 第 9 项，第一屏看不到
        p.scroll("down")
        self.assertEqual(p.find("cold_brew")["text"], "冷萃 ¥26")

    def test_logout_wipes_everything(self):
        p = Phone()
        p.state["account"] = "bob"
        p.state["notes"].append({"title": "x", "body": "y"})
        p.open_app("设置")
        p.tap("logout")
        self.assertIsNone(p.state["account"])
        self.assertEqual(p.state["notes"], [])


class RuleAgentTests(unittest.TestCase):
    def test_coupon_then_order_uses_discount(self):
        a, t = run("领取所有优惠券，然后点一杯大杯冰燕麦拿铁，备注少冰")
        self.assertEqual(t.status, "done", t.summary)
        o = a.phone.state["orders"][0]
        self.assertEqual(o["total"], 30 + 3 - 5)
        self.assertIn("大杯冰燕麦拿铁", o["desc"])
        self.assertIn("少冰", o["desc"])

    def test_payment_denied_means_no_order(self):
        a, t = run("点一杯拿铁", approve=False)
        self.assertEqual(t.status, "failed")
        self.assertEqual(a.phone.state["orders"], [])
        self.assertEqual(t.steps[-1]["status"], "denied")

    def test_second_order_from_orders_screen(self):
        a, _ = run("点一杯美式")
        _, t = run("来一杯焦糖玛奇朵", agent=a)
        self.assertEqual(t.status, "done", t.summary)
        self.assertEqual(len(a.phone.state["orders"]), 2)

    def test_password_is_blocked(self):
        a, t = run("用账号 alice 登录，密码 123456")
        self.assertEqual(t.status, "failed")
        self.assertIn("blocked", [s["status"] for s in t.steps])
        self.assertEqual(a.phone.state["login_form"]["password"], "")
        self.assertEqual(a.phone.state["login_form"]["username"], "alice")

    def test_note_and_toggle(self):
        a, t = run("记一条便签：周五交周报，然后打开深色模式")
        self.assertEqual(t.status, "done", t.summary)
        self.assertEqual(a.phone.state["notes"][0]["body"], "周五交周报")
        self.assertTrue(a.phone.state["settings"]["dark_mode"])

    def test_routine_replay_and_fallback(self):
        a, t = run("记一条便签：喝水")
        r = a.save_routine(t.id, 1)
        t2 = a.submit(r.instruction, source="routine", replay=r.actions, background=False)
        self.assertEqual(t2.status, "done")
        self.assertEqual(len(a.phone.state["notes"]), 2)
        # 界面变了（便签按钮不在当前屏），重放失败 → 退回让 Agent 重做
        r.actions.insert(0, {"name": "tap", "args": {"element_id": "nope"}})
        t3 = a.submit(r.instruction, source="routine", replay=r.actions, background=False)
        self.assertEqual(t3.status, "done")
        self.assertEqual(len(a.phone.state["notes"]), 3)

    def test_unknown_instruction(self):
        _, t = run("帮我跳个舞")
        self.assertEqual(t.status, "failed")
        self.assertIn("规则模式能听懂", t.summary)


class FakeClaude:
    """假的 API 客户端：按剧本返回 tool_use，用来检查 ClaudePlanner 的消息拼装。"""

    def __init__(self, script):
        self.script, self.calls = list(script), []
        self.beta = NS(messages=NS(create=self.create))

    def create(self, **kw):
        self.calls.append(kw)
        name, args = self.script.pop(0)
        block = NS(type="tool_use", id=f"tu{len(self.calls)}", name=name, input=args)
        return NS(content=[NS(type="text", text=f"想做 {name}"), block], stop_reason="tool_use")


class ClaudePlannerTests(unittest.TestCase):
    def test_loop_with_fake_client(self):
        fake = FakeClaude([("open_app", {"app": "设置"}), ("tap", {"element_id": "bluetooth"}),
                           ("finish", {"success": True, "summary": "蓝牙已打开"})])
        orig = planners.ClaudePlanner.__init__

        def init(self, instruction):
            orig(self, instruction)
            self.client = fake
        planners.ClaudePlanner.__init__ = init
        try:
            os.environ.setdefault("ANTHROPIC_API_KEY", "dummy-for-test")
            a = PhoneAgent(planner="claude")
            t = a.submit("打开蓝牙", background=False)
        finally:
            planners.ClaudePlanner.__init__ = orig
        self.assertEqual(t.status, "done", t.summary)
        self.assertTrue(a.phone.state["settings"]["bluetooth"])
        # 最后一次请求里，倒数第二条是回传给 tap 的 tool_result（最后一条是随后追加的 assistant 回复）
        result = fake.calls[-1]["messages"][-2]["content"][0]
        self.assertEqual(result["type"], "tool_result")
        self.assertEqual(result["tool_use_id"], "tu2")
        self.assertIn("当前屏幕", result["content"])
        self.assertEqual(fake.calls[0]["model"], "claude-opus-5-5")


if __name__ == "__main__":
    unittest.main()
