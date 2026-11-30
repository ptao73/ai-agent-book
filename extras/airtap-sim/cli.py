"""命令行版：不开网页，直接在终端里给 Agent 下指令。

    python cli.py "领取所有优惠券，然后点一杯大杯冰拿铁"
    python cli.py --planner claude "把深色模式打开，再记一条便签：买牛奶"
    python cli.py            # 进入交互模式，可以连续下指令（同一台手机）
"""

import argparse

from agent import PhoneAgent


def ask(task, message):
    return input(f"\n  ⏸ {message}，批准吗？[y/N] ").strip().lower() in ("y", "yes", "是")


def show(task):
    for s in task.steps:
        mark = {"ok": "✓", "error": "✗", "blocked": "⛔", "denied": "🚫"}[s["status"]]
        args = ", ".join(f"{k}={v}" for k, v in s["args"].items())
        print(f"  {s['i']:>2}. {mark} {s['action']}({args})  → {s['result']}")
        if s["thought"]:
            print(f"      ({s['thought']})")
    print(f"\n{'✅' if task.status == 'done' else '❌'} {task.summary}\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("instruction", nargs="?")
    ap.add_argument("--planner", choices=["rule", "claude"])
    ap.add_argument("--yes", action="store_true", help="自动批准付款（仅用于演示）")
    ap.add_argument("--show-screen", action="store_true", help="结束后打印手机屏幕")
    args = ap.parse_args()
    agent = PhoneAgent(confirm_handler=(lambda t, m: True) if args.yes else ask, planner=args.planner)

    def once(text):
        t = agent.submit(text, background=False)
        print(f"[{'Claude' if t.planner == 'claude' else '规则'} 模式]")
        show(t)
        if args.show_screen:
            print(agent.phone.observe_text(), "\n")

    if args.instruction:
        once(args.instruction)
        return
    print("交互模式：输入指令，回车执行；输入 屏幕 查看手机，空行退出。")
    while (text := input("> ").strip()):
        if text == "屏幕":
            print(agent.phone.observe_text())
        else:
            once(text)


if __name__ == "__main__":
    main()
