"""网页控制台：左边是实时手机画面，右边是聊天 + 任务步骤 + 例程。

    python server.py            # 默认 http://127.0.0.1:8765
    python server.py --port 9000 --planner claude

只用 Python 标准库，不需要装 Web 框架。
"""

from __future__ import annotations

import argparse
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from agent import PhoneAgent
from phone import ActionError

STATIC = Path(__file__).parent / "static"
AGENT: PhoneAgent


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):  # 安静一点
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            return self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
        if self.path == "/api/state":
            return self._send(200, AGENT.snapshot())
        self._send(404, {"error": "not found"})

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
        except (ValueError, json.JSONDecodeError):
            return self._send(400, {"error": "bad json"})
        p, a = self.path, AGENT
        try:
            if p == "/api/message":
                text = str(body.get("text", "")).strip()
                if not text:
                    return self._send(400, {"error": "empty"})
                t = a.submit(text)
                return self._send(200, {"task": t.id})
            if p == "/api/confirm":
                ok = a.resolve(body["task"], bool(body["approve"]))
                return self._send(200 if ok else 409, {"ok": ok})
            if p == "/api/routine":
                r = a.save_routine(body["task"], float(body.get("every_minutes", 60)))
                return self._send(200, r.public())
            if p == "/api/routine/delete":
                a.delete_routine(body["id"])
                return self._send(200, {"ok": True})
            if p == "/api/routine/run":
                a.run_routine_now(body["id"])
                return self._send(200, {"ok": True})
            if p == "/api/planner":
                mode = body.get("mode")
                a.planner_override = mode if mode in ("rule", "claude") else None
                a.version += 1
                return self._send(200, {"planner": mode})
            # —— 人亲手操作手机：不过 Guard（可以自己输密码）——
            if p == "/api/human/tap":
                return self._send(200, {"result": a.phone.tap(body["id"])})
            if p == "/api/human/type":
                return self._send(200, {"result": a.phone.type(body["id"], str(body["text"]))})
            if p == "/api/human/scroll":
                return self._send(200, {"result": a.phone.scroll(body["direction"])})
            if p == "/api/human/back":
                return self._send(200, {"result": a.phone.back()})
            if p == "/api/human/home":
                return self._send(200, {"result": a.phone.home()})
            if p == "/api/reset":
                a.phone.wipe()
                return self._send(200, {"ok": True})
        except (ActionError, ValueError, KeyError) as e:
            return self._send(400, {"error": str(e)})
        self._send(404, {"error": "not found"})


def main():
    global AGENT
    ap = argparse.ArgumentParser(description="仿真手机 + 手机操作 Agent")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--planner", choices=["auto", "rule", "claude"], default="auto")
    ap.add_argument("--step-delay", type=float, default=0.6, help="每步停顿秒数，便于观看")
    args = ap.parse_args()
    AGENT = PhoneAgent(planner=None if args.planner == "auto" else args.planner, step_delay=args.step_delay)
    threading.Thread(target=AGENT.scheduler_loop, daemon=True).start()
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"仿真手机已启动：http://{args.host}:{args.port}  （大脑：{AGENT.snapshot()['planner']}）")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
