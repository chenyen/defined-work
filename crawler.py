import argparse
import csv
import json
import logging
import math
import re
import time
from collections import deque
from html.parser import HTMLParser
from http.client import HTTPException
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.robotparser import RobotFileParser


USER_AGENT = "DefinedWorkCrawler/1.0"
MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_REDIRECTS = 5
REDIRECT_CODES = {301, 302, 303, 307, 308}
HTML_TYPES = {"text/html", "application/xhtml+xml"}
CSV_FIELDS = ("url", "title", "description", "depth")
META_CHARSET = re.compile(rb"<meta\b[^>]*?\bcharset\s*=\s*[\"']?([\w.-]+)", re.I)


class CrawlError(Exception):
    pass


class ManualRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title = ""
        self.description = ""
        self.base_href = None
        self.links = []
        self._title_parts = None

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "title" and not self.title:
            self._title_parts = []
        elif tag == "meta" and (attributes.get("name") or "").lower() == "description":
            if not self.description:
                self.description = " ".join((attributes.get("content") or "").split())
        elif tag == "base" and self.base_href is None and "href" in attributes:
            self.base_href = attributes["href"] or ""
        elif tag in {"a", "area"} and attributes.get("href"):
            self.links.append(attributes["href"])

    def handle_endtag(self, tag):
        if tag == "title" and self._title_parts is not None:
            self.title = " ".join("".join(self._title_parts).split())
            self._title_parts = None

    def handle_data(self, data):
        if self._title_parts is not None:
            self._title_parts.append(data)


def normalize_url(value, base=""):
    try:
        parts = urlsplit(urljoin(base, value.strip()))
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            return None
        if parts.username is not None or parts.password is not None:
            return None

        host = parts.hostname.encode("idna").decode("ascii")
        if any(character.isspace() or ord(character) < 32 for character in host):
            return None
        if ":" in host:
            host = f"[{host}]"
        default_port = 443 if parts.scheme == "https" else 80
        if parts.port is not None and parts.port != default_port:
            host = f"{host}:{parts.port}"

        path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=")
        query = quote(parts.query, safe="/%?:@!$&'()*+,;=")
        return urlunsplit((parts.scheme, host, path, query, ""))
    except (ValueError, UnicodeError):
        return None


def decode_html(body, declared_charset):
    if body.startswith(b"\xef\xbb\xbf"):
        return body.decode("utf-8-sig", errors="replace")
    if body.startswith((b"\xff\xfe", b"\xfe\xff")):
        return body.decode("utf-16", errors="replace")

    match = META_CHARSET.search(body[:1024])
    meta_charset = match.group(1).decode("ascii") if match else None
    for charset in (declared_charset, meta_charset, "utf-8"):
        if not charset:
            continue
        if charset.lower() in {"gb2312", "gbk"}:
            charset = "gb18030"
        try:
            return body.decode(charset)
        except (LookupError, UnicodeError):
            continue
    return body.decode("utf-8", errors="replace")


class Crawler:
    def __init__(self, start_url, delay, timeout):
        self.start_url = start_url
        self.origin = urlsplit(start_url)[:2]
        self.delay = delay
        self.timeout = timeout
        self._next_request = 0.0
        self._opener = build_opener(ManualRedirects())
        self._robots = RobotFileParser(urljoin(start_url, "/robots.txt"))

    def _open(self, url):
        wait = self._next_request - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._next_request = time.monotonic() + self.delay
        request = Request(url, headers={"User-Agent": USER_AGENT})
        return self._opener.open(request, timeout=self.timeout)

    def _fetch(self, url, *, page):
        redirect_chain = {url}
        while True:
            if page and not self._robots.can_fetch(USER_AGENT, url):
                logging.warning("robots.txt 禁止抓取 %s", url)
                return None

            try:
                with self._open(url) as response:
                    if page and response.headers.get_content_type() not in HTML_TYPES:
                        return None
                    body = response.read(MAX_BODY_BYTES + 1)
                    if len(body) > MAX_BODY_BYTES:
                        raise CrawlError(f"响应超过 4 MiB 大小限制 ({url})")
                    content = (
                        decode_html(body, response.headers.get_content_charset())
                        if page else body.decode("utf-8-sig", errors="replace")
                    )
                    return url, content
            except HTTPError as error:
                location = error.headers.get("Location")
                error.close()
                if error.code not in REDIRECT_CODES or not location:
                    raise

            target = normalize_url(location, url)
            if target is None or urlsplit(target)[:2] != self.origin:
                raise CrawlError(f"跳过不同源或无效的重定向 ({url})")
            if target in redirect_chain or len(redirect_chain) > MAX_REDIRECTS:
                raise CrawlError(f"重定向重复或超过次数限制 ({url})")
            redirect_chain.add(target)
            url = target

    def _load_robots(self):
        try:
            _, content = self._fetch(self._robots.url, page=False)
        except HTTPError as error:
            if error.code not in {404, 410}:
                raise CrawlError(f"读取 robots.txt 失败 ({error})") from error
            content = ""
        self._robots.parse(content.splitlines())
        site_delay = self._robots.crawl_delay(USER_AGENT)
        if site_delay is not None and site_delay > self.delay:
            self._next_request += site_delay - self.delay
            self.delay = site_delay

    def crawl(self, max_pages, max_depth):
        self._load_robots()
        queue = deque([(self.start_url, 0)])
        scheduled = {self.start_url}
        pages = {}

        while queue:
            url, depth = queue.popleft()
            if url in pages:
                continue
            try:
                fetched = self._fetch(url, page=True)
            except (CrawlError, OSError, HTTPException) as error:
                logging.warning("抓取 %s 失败 (%s)", url, error)
                continue
            if fetched is None:
                continue

            final_url, html = fetched
            if final_url in pages:
                continue
            parsed = PageParser()
            parsed.feed(html)
            parsed.close()
            pages[final_url] = {
                "url": final_url,
                "title": parsed.title,
                "description": parsed.description,
                "depth": depth,
            }
            if depth >= max_depth:
                continue

            base_url = normalize_url(parsed.base_href or "", final_url) or final_url
            for link in parsed.links:
                if len(scheduled) >= max_pages:
                    break
                target = normalize_url(link, base_url)
                if target is None or urlsplit(target)[:2] != self.origin:
                    continue
                if target not in scheduled and target not in pages:
                    scheduled.add(target)
                    queue.append((target, depth + 1))

        return list(pages.values())


def write_results(path, pages):
    is_csv = path.suffix.lower() == ".csv"
    encoding = "utf-8-sig" if is_csv else "utf-8"
    temporary_path = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding=encoding, newline="", dir=path.parent, delete=False
        ) as file:
            temporary_path = Path(file.name)
            if is_csv:
                writer = csv.DictWriter(file, fieldnames=CSV_FIELDS)
                writer.writeheader()
                for page in pages:
                    row = page.copy()
                    for field in ("title", "description"):
                        if row[field].startswith(("=", "+", "-", "@")):
                            row[field] = "'" + row[field]
                    writer.writerow(row)
            else:
                json.dump(pages, file, ensure_ascii=False, indent=2)
                file.write("\n")
        temporary_path.replace(path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description="抓取同源 HTML 网页并导出标题和描述。")
    parser.add_argument("url", help="起始 URL，包含 http:// 或 https://")
    parser.add_argument("--max-pages", type=int, default=20, help="最多处理的起始和发现链接总数，默认 20")
    parser.add_argument("--max-depth", type=int, default=2, help="最大链接深度，默认 2，起始 URL 为 0")
    parser.add_argument("--delay", type=float, default=1.0, help="相邻 HTTP 请求的最短间隔（秒），默认 1")
    parser.add_argument("--timeout", type=float, default=10.0, help="网络操作的超时设置（秒），默认 10")
    parser.add_argument("--output", type=Path, default=Path("results.json"), help=".json 或 .csv 输出路径")
    args = parser.parse_args(argv)

    start_url = normalize_url(args.url)
    if start_url is None:
        parser.error("请输入有效的 HTTP 或 HTTPS 起始网址")
    if args.max_pages < 1 or args.max_depth < 0:
        parser.error("--max-pages 至少为 1，--max-depth 至少为 0")
    if not math.isfinite(args.delay) or args.delay < 0:
        parser.error("--delay 必须是大于或等于 0 的有限数值")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout 必须是大于 0 的有限数值")
    if args.output.suffix.lower() not in {".json", ".csv"}:
        parser.error("--output 必须以 .json 或 .csv 结尾")

    logging.basicConfig(format="%(levelname)s %(message)s")
    try:
        pages = Crawler(start_url, args.delay, args.timeout).crawl(args.max_pages, args.max_depth)
        if not pages:
            logging.error("抓取结果为空，请检查起始网址、页面类型或 robots.txt 规则。")
            return 1
        write_results(args.output, pages)
    except (CrawlError, OSError, HTTPException, OverflowError) as error:
        logging.error("%s", error)
        return 1

    print(f"已抓取 {len(pages)} 个页面，结果已写入 {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
