import argparse
import json
import logging
import re
import sys
import time
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from crawler import CrawlError, Crawler, main as run_cli, normalize_url, write_results


WEB_ROOT = Path(__file__).resolve().with_name("web")
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/regions.js": ("regions.js", "text/javascript; charset=utf-8"),
    "/regions.json": ("regions.json", "application/json; charset=utf-8"),
}
RESULT_ROUTE = re.compile(r"/api/results/([a-f0-9]{32})\.(json|csv)")
LOCAL_HOST = re.compile(r"(?:localhost|127\.0\.0\.1)(?::[0-9]{1,5})?")


def crawl_options(payload):
    if not isinstance(payload, dict):
        raise ValueError("请输入抓取设置。")
    value = payload.get("url")
    url = normalize_url(value) if isinstance(value, str) and len(value) <= 2048 else None
    if url is None:
        raise ValueError("请输入有效的 HTTP 或 HTTPS 起始网址。")

    options = {}
    for key, label, default, lower, upper in (
        ("max_pages", "最多页数", 20, 1, 100),
        ("max_depth", "链接深度", 2, 0, 20),
        ("delay", "请求间隔", 1.0, 0, 30),
        ("timeout", "请求超时", 10.0, 1, 30),
    ):
        value = payload.get(key, default)
        allowed_types = (int,) if type(default) is int else (int, float)
        if type(value) not in allowed_types or not lower <= value <= upper:
            raise ValueError(f"{label}应在 {lower} 至 {upper} 之间。")
        options[key] = value
    return url, options


class WebServer(ThreadingHTTPServer):
    def __init__(self, address, data_dir):
        self.data_dir = data_dir
        super().__init__(address, RequestHandler)

    def save_results(self, pages):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        run_id = uuid4().hex
        with TemporaryDirectory(dir=self.data_dir) as temporary:
            directory = Path(temporary)
            for format_name in ("json", "csv"):
                write_results(directory / f"results.{format_name}", pages)
            directory.rename(self.data_dir / run_id)
        return {name: f"/api/results/{run_id}.{name}" for name in ("json", "csv")}


class RequestHandler(BaseHTTPRequestHandler):
    def send_content(self, status, content_type, body, filename=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_content(status, "application/json; charset=utf-8", body)

    def allow_request(self):
        host = self.headers.get("Host", "").lower()
        origin = self.headers.get("Origin")
        if LOCAL_HOST.fullmatch(host) and (origin is None or origin == f"http://{host}"):
            return True
        self.send_json(403, {"error": "请通过 localhost 或 127.0.0.1 打开页面。"})
        return False

    def do_GET(self):
        if not self.allow_request():
            return

        path = self.path.partition("?")[0]
        asset = ASSETS.get(path)
        if asset:
            filename, content_type = asset
            self.send_content(200, content_type, (WEB_ROOT / filename).read_bytes())
            return

        result = RESULT_ROUTE.fullmatch(path)
        if result:
            run_id, format_name = result.groups()
            filename = f"results.{format_name}"
            result_path = self.server.data_dir / run_id / filename
            try:
                body = result_path.read_bytes()
            except FileNotFoundError:
                self.send_json(404, {"error": "抓取结果已不存在。"})
                return
            content_type = "text/csv" if format_name == "csv" else "application/json"
            self.send_content(200, f"{content_type}; charset=utf-8", body, filename)
            return

        self.send_json(404, {"error": "页面不存在。"})

    do_HEAD = do_GET

    def do_POST(self):
        if not self.allow_request():
            return
        if self.path != "/api/crawl":
            self.send_json(404, {"error": "接口不存在。"})
            return
        if self.headers.get_content_type() != "application/json":
            self.send_json(415, {"error": "请求须使用 JSON 格式。"})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 1 <= length <= 8192:
                raise ValueError
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except ValueError:
            self.send_json(400, {"error": "无法读取抓取设置。"})
            return
        try:
            url, options = crawl_options(payload)
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
            return

        start = time.monotonic()
        try:
            crawler = Crawler(url, options["delay"], options["timeout"])
            pages = crawler.crawl(options["max_pages"], options["max_depth"])
        except (CrawlError, OSError, HTTPException) as error:
            self.send_json(502, {"error": f"抓取失败。{error}"})
            return
        if not pages:
            self.send_json(422, {"error": "未抓取到 HTML 页面，请检查网址、页面类型或站点的 robots.txt。"})
            return

        try:
            downloads = self.server.save_results(pages)
        except OSError:
            logging.exception("保存抓取结果失败")
            self.send_json(500, {"error": "无法保存抓取结果，请检查输出目录是否可写。"})
            return

        self.send_json(200, {
            "pages": pages,
            "elapsed": round(time.monotonic() - start, 2),
            "downloads": downloads,
        })


def serve(argv):
    parser = argparse.ArgumentParser(description="启动网页爬虫界面。")
    parser.add_argument("--host", choices=("127.0.0.1", "0.0.0.0"), default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("--port 必须在 0 至 65535 之间")

    logging.basicConfig(format="%(levelname)s %(message)s")
    try:
        with WebServer((args.host, args.port), args.data_dir.resolve() / "web") as server:
            print(f"网页爬虫已启动。http://127.0.0.1:{server.server_port}/", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        return 0
    except OSError as error:
        logging.error("启动失败 (%s)", error)
        return 1
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["serve"]:
        raise SystemExit(serve(sys.argv[2:]))
    raise SystemExit(run_cli())
