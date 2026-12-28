"""仅供手动演示授权流程，监听本机，使用虚构的密钥。不会连接公网或产生费用。"""

import json
from uuid import uuid4
from http.server import BaseHTTPRequestHandler, HTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/analyze" or self.headers.get("Authorization") != "Bearer demo":
            self.send_error(403)
            return
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        text = request["text"]
        details = {"characters": len(text)}
        if request["mode"] == "详细":
            details["lines"] = len(text.splitlines())
        data = json.dumps({"summary": f"共 {len(text)} 个字符", "details": details}).encode()
        self.send_response(200)
        self.send_header("X-Request-ID", uuid4().hex)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 8765), Handler) as server:
        print("本机演示服务已启动，密钥填写 demo。按 Ctrl+C 退出。")
        server.serve_forever()
