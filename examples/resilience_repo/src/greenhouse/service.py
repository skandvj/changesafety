import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from greenhouse import moisture, waterlog
from greenhouse.kv import Unavailable


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            return self.reply(200, {"ok": True})
        try:
            self.reply(200, moisture.read())
        except Unavailable:
            self.reply(503, {"error": "unavailable"})

    def do_POST(self):
        key = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["key"]
        ok = waterlog.record(key)
        self.reply(200 if ok else 503, {"recorded": ok})

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
