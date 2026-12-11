"""API mẫu cho buổi 1 FIT4110. Chỉ dùng thư viện chuẩn của Python 3.8+.

Chạy:   python mock_api.py               (cổng 8000, cho máy khác trong mạng gọi vào)
        python mock_api.py --port 8080
        python mock_api.py --host 127.0.0.1   (chỉ máy này)

Dữ liệu giả, lưu trong bộ nhớ, mất khi tắt chương trình. Không có đăng nhập:
chỉ chạy trong mạng lớp học và tắt sau buổi học.
"""
import argparse
import json
import os
import socket
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

MAX_BODY = 64 * 1024
MAX_ITEMS = 1000
LOCK = threading.Lock()

DATA = {
    "events": {
        "evt-1": {"id": "evt-1", "name": "Phiên khai mạc", "capacity": 100},
        "evt-2": {"id": "evt-2", "name": "Workshop REST API", "capacity": 2},
    },
    "devices": {
        "dev-1": {"id": "dev-1", "name": "Máy chiếu", "quantity": 1},
        "dev-2": {"id": "dev-2", "name": "Laptop thực hành", "quantity": 5},
    },
}
# resource -> (id prefix, required positive integer field, not-found code)
SCHEMA = {
    "events": ("evt", "capacity", "EVENT_NOT_FOUND"),
    "devices": ("dev", "quantity", "DEVICE_NOT_FOUND"),
}


class Handler(BaseHTTPRequestHandler):
    server_version = "FIT4110Mock/1.0"
    timeout = 15

    def _send(self, status, payload, extra=None):
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Request-Id", self.request_id)
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _error(self, status, code, message, extra=None):
        self._send(status, {"code": code, "message": message, "requestId": self.request_id}, extra)

    def _route(self):
        """Return (resource, item_id) or None for an unknown path."""
        raw = self.headers.get("X-Request-Id", "")
        safe = "".join(ch for ch in raw if ch.isascii() and (ch.isalnum() or ch in "-_"))[:64]
        self.request_id = safe or uuid.uuid4().hex[:8]
        parts = [p for p in urlsplit(self.path).path.split("/") if p]
        if parts == ["health"]:
            return ("health", None)
        if len(parts) in (2, 3) and parts[0] == "v1" and parts[1] in SCHEMA:
            return (parts[1], parts[2] if len(parts) == 3 else None)
        return None

    def do_GET(self):
        route = self._route()
        if route is None:
            return self._error(404, "NOT_FOUND", "Không có đường dẫn này")
        resource, item_id = route
        if resource == "health":
            return self._send(200, {"status": "ok"})
        with LOCK:
            if item_id is None:
                return self._send(200, {"items": list(DATA[resource].values())})
            item = DATA[resource].get(item_id)
        if item is None:
            return self._error(404, SCHEMA[resource][2], "Không tìm thấy bản ghi " + item_id[:50])
        return self._send(200, item)

    do_HEAD = do_GET

    def do_POST(self):
        route = self._route()
        if route is None:
            return self._error(404, "NOT_FOUND", "Không có đường dẫn này")
        resource, item_id = route
        if resource == "health" or item_id is not None:
            return self._error(405, "METHOD_NOT_ALLOWED", "Đường dẫn này chỉ hỗ trợ GET", {"Allow": "GET"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length < 0:
            return self._error(400, "INVALID_LENGTH", "Content-Length không hợp lệ")
        if length > MAX_BODY:
            return self._error(413, "BODY_TOO_LARGE", "Nội dung gửi lên quá lớn")
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            return self._error(400, "INVALID_JSON", "Body phải là JSON hợp lệ (UTF-8)")
        if not isinstance(body, dict):
            return self._error(400, "INVALID_JSON", "Body phải là một đối tượng JSON")

        prefix, number_field, _ = SCHEMA[resource]
        name = body.get("name")
        if not isinstance(name, str) or not name.strip() or len(name) > 100:
            return self._error(400, "INVALID_NAME", "Trường 'name' bắt buộc, là chuỗi 1-100 ký tự")
        number = body.get(number_field)
        if type(number) is not int or not 1 <= number <= 10000:
            return self._error(400, "INVALID_" + number_field.upper(),
                               "Trường '%s' bắt buộc, là số nguyên từ 1 đến 10000" % number_field)
        with LOCK:
            if len(DATA[resource]) >= MAX_ITEMS:
                return self._error(503, "STORE_FULL", "Bộ nhớ mẫu đã đầy, hãy khởi động lại API")
            new_id = "%s-%d" % (prefix, len(DATA[resource]) + 1)
            item = {"id": new_id, "name": name.strip(), number_field: number}
            DATA[resource][new_id] = item
        return self._send(201, item, {"Location": "/v1/%s/%s" % (resource, new_id)})

    def _not_allowed(self):
        if self._route() is None:
            return self._error(404, "NOT_FOUND", "Không có đường dẫn này")
        return self._error(405, "METHOD_NOT_ALLOWED", "API mẫu chỉ hỗ trợ GET và POST", {"Allow": "GET, POST"})

    do_PUT = do_PATCH = do_DELETE = _not_allowed

    def log_message(self, fmt, *args):
        text = "%s %s  [requestId=%s]" % (
            self.address_string(), fmt % args, getattr(self, "request_id", "-"))
        print("".join(ch if ch.isprintable() else "?" for ch in text), flush=True)


class Server(ThreadingHTTPServer):
    # On Windows, address reuse would let a second program silently share the port.
    allow_reuse_address = os.name != "nt"
    daemon_threads = True


def local_addresses():
    try:
        return sorted({a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)})
    except OSError:
        return []


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="API mẫu FIT4110 buổi 1")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    try:
        server = Server((args.host, args.port), Handler)
    except OSError as exc:
        sys.exit("Không mở được cổng %d (%s). Thử: python mock_api.py --port 8080" % (args.port, exc))
    print("API mẫu đang chạy. Thử: http://localhost:%d/health" % args.port)
    if args.host == "0.0.0.0":
        for ip in local_addresses():
            if not ip.startswith("127."):
                print("  Máy khác gọi: http://%s:%d/health" % (ip, args.port))
        print("  (Nếu dùng Radmin VPN, dùng IP hiển thị trong Radmin VPN.)")
    print("Nhấn Ctrl+C để dừng.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
