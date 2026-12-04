"""Read the declared product data in bounded public HTML. Scripts are treated as text."""
import json
from html.parser import HTMLParser
from html import unescape
import re



class PageMetadata(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.refresh = []
        self.titles = []
        self.images = []
        self.share_targets = []
        self.inline_script = False
        self.json_type = ""
        self.records = []

    def handle_starttag(self, tag, attrs):
        values = {k: v or "" for k, v in attrs}
        if tag == "script":
            self.inline_script = not values.get("src")
            self.json_type = values.get("type", "").lower().split(";")[0].strip()
        if tag == "link" and "canonical" in values.get("rel", "").lower().split():
            self.links.append(values.get("href", ""))
        if tag != "meta":
            return
        key = (values.get("property") or values.get("name", "")).lower()
        value = values.get("content", "").strip()
        if key == "og:url":
            self.links.append(value)
        elif key == "og:title":
            self.titles.append(value)
        elif key == "og:image":
            self.images.append(value)
        elif values.get("http-equiv", "").lower() == "refresh":
            target = re.fullmatch(r"\s*\d+\s*;\s*url\s*=\s*(.+?)\s*", value, re.I)
            if target:
                self.refresh.append(target[1].strip("'\""))

    def handle_endtag(self, tag):
        if tag == "script":
            self.inline_script = False

    def handle_data(self, text):
        if self.inline_script and self.json_type in {"application/json", "application/ld+json"} and len(self.records) < 64:
            try:
                self.records.append((self.json_type, json.loads(text)))
            except (ValueError, RecursionError):
                pass
        # Official short-share pages declare a literal destination alongside their status.
        # Read that single field; never evaluate script or follow analytics/advertising URLs.
        if not self.inline_script or not re.search(r"(?m)^\s*var\s+shortName\s*=", text):
            return
        if not re.search(r"""(?m)^\s*var\s+status\s*=\s*["']true["']\s*;""", text):
            return
        for match in re.finditer(r"""(?m)^\s*var\s+url\s*=\s*(["'])(https?://[^'"\s<>]+)\1\s*;""", text):
            self.share_targets.append(unescape(match[2].replace(r"\u0026","&").replace(r"\x26","&")))

async def read_metadata(response, *, landing=False):
    if response.status_code != 200 or "html" not in response.headers.get("content-type", "").lower():
        return None
    data = bytearray()
    async for chunk in response.aiter_bytes(16384):
        data.extend(chunk)
        if len(data) >= (256 * 1024 if landing else 1024 * 1024):
            break
    parser = PageMetadata()
    parser.feed(data.decode(response.charset_encoding or "utf-8", errors="replace"))
    parser.close()
    return parser


def share_title(text):
    # Taobao's copied share text marks the merchant title with corner quotes.
    titles = re.findall(r"「([^「」\r\n]{2,220})」", text)
    return titles[0].strip() if len(titles) == 1 and "http" not in titles[0].lower() else ""
