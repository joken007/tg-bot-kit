#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fake_tg.py —— 假 Telegram Bot API，用来在没有真频道的情况下验证 tick.py 的发送分支。

只实现 sendPhoto / sendMessage，把收到的 multipart 大小、caption、按钮数记下来，
返回一个符合 Bot API 形状的 JSON。用法：

    python fake_tg.py --port 18081 --log fake-tg.log

然后把 tick.py 指向它：
    set TG_API_BASE=http://127.0.0.1:18081
    set TG_BOT_TOKEN=test:token
"""
import argparse
import json
import re
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer


class Handler(BaseHTTPRequestHandler):
    mode = "ok"          # ok | http400 | http401 | slow

    def log_message(self, *a):
        pass

    def do_POST(self):
        method = re.sub(r"^/bot[^/]+/", "", self.path)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        ctype = self.headers.get("Content-Type") or ""
        cap = ""
        buttons = 0
        photo_bytes = 0
        if "multipart/form-data" in ctype:
            text = body.decode("utf-8", "ignore")
            m = re.search(r'name="caption"\r\n\r\n(.*?)\r\n--', text, re.S)
            cap = m.group(1) if m else ""
            n = re.search(r'name="photo"; filename="[^"]*"\r\nContent-Type: [^\r]+\r\n\r\n', text)
            if n:
                photo_bytes = len(body) - n.end()
        else:
            try:
                payload = json.loads(body or b"{}")
            except Exception:
                payload = {}
            cap = payload.get("text") or payload.get("caption") or ""
            markup = payload.get("reply_markup")
            if markup:
                buttons = sum(len(row) for row in json.loads(markup).get("inline_keyboard", [])) \
                    if isinstance(markup, str) else 0

        rec = {"method": method, "captionLen": len(cap), "photoBytes": photo_bytes,
               "hasQuarkLink": bool(re.search(r"pan\.quark\.cn/s/[0-9a-z]+", cap)), "buttons": buttons}
        with open(Handler.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

        if Handler.mode == "http401":
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b'{"ok":false,"description":"Unauthorized"}')
            return
        if Handler.mode == "http400" and method == "sendPhoto":
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b'{"ok":false,"description":"Bad Request: wrong file identifier"}')
            return

        msg_id = 900 + len(open(Handler.log_path, encoding="utf-8").readlines())
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({
            "ok": True, "result": {"message_id": msg_id, "chat": {"id": -100},
                                   "reply_markup": {"inline_keyboard": [[]]}}
        }).encode("utf-8"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18081)
    ap.add_argument("--log", default="fake-tg.log")
    ap.add_argument("--mode", default="ok", choices=["ok", "http400", "http401"])
    args = ap.parse_args()
    Handler.mode = args.mode
    Handler.log_path = args.log
    open(args.log, "w", encoding="utf-8").close()
    srv = HTTPServer(("127.0.0.1", args.port), Handler)
    srv.serve_forever()


if __name__ == "__main__":
    main()