"""Preview a public Taobao listing using plain HTTPS on the host computer."""
from __future__ import annotations

import asyncio
import re
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx

from .taobao_page import read_metadata, share_title

PRODUCT_HOSTS = {"item.taobao.com", "detail.tmall.com", "item.m.taobao.com", "detail.m.tmall.com", "h5.m.taobao.com"}
SHARE_HOSTS = {"e.tb.cn", "m.tb.cn", "s.click.taobao.com", "click.simba.taobao.com"}


class UnresolvedShareLink(ValueError):
    """An official link was found but did not identify a product."""


def checked_taobao_url(url: str) -> str:
    parsed = urlsplit(url)
    if (parsed.scheme not in {"http", "https"} or parsed.hostname not in PRODUCT_HOSTS | SHARE_HOSTS
            or parsed.username or parsed.password or parsed.port not in {None, 80, 443}):
        raise ValueError("请粘贴淘宝或天猫商品链接（也支持淘宝分享文本）")
    return parsed._replace(scheme="https", fragment="").geturl()


def product_from_url(url: str) -> dict | None:
    url = checked_taobao_url(url)
    parsed = urlsplit(url)
    if parsed.hostname not in PRODUCT_HOSTS:
        return None
    query = parse_qs(parsed.query)
    ids = query.get("id", []) + query.get("itemId", [])
    if len(ids) != 1 or not re.fullmatch(r"\d{5,30}", ids[0]):
        return None
    host = "detail.tmall.com" if "tmall.com" in parsed.hostname else "item.taobao.com"
    return {"item_id": ids[0], "url": f"https://{host}/item.htm?id={ids[0]}"}


async def resolve_listing(share_text: str):
    matches = re.findall(r"""https?://[^\s<>"'\[\]()，。；！？（）【】]+""", share_text)
    urls = {}
    for match in matches:
        url = checked_taobao_url(match.rstrip(".,;"))
        product = product_from_url(url)
        urls[product["item_id"] if product else url] = url
    if len(urls) != 1:
        raise ValueError("请一次粘贴一个淘宝商品链接或分享文本")
    url = next(iter(urls.values()))
    direct = product_from_url(url)
    if direct:
        return direct, {}
    async with httpx.AsyncClient(trust_env=False, timeout=12, follow_redirects=False) as client:
        for _ in range(5):
            product = product_from_url(url)
            if product:
                return product, {}
            # Every redirect is checked before any new network request.
            async with client.stream("GET", url) as response:
                if response.status_code not in {301, 302, 303, 307, 308}:
                    page = await read_metadata(response, landing=True)
                    if not page:
                        break
                    targets = page.links + page.refresh
                    if urlsplit(url).hostname in SHARE_HOSTS:
                        targets += page.share_targets
                    refs = [checked_taobao_url(urljoin(url, target)) for target in targets if target]
                    products = [product_from_url(ref) for ref in refs]
                    if products and all(p and p["item_id"] == (products[0] or {}).get("item_id") for p in products):
                        return products[0], page_material(page, products[0])
                    if len(set(refs)) == 1 and refs[0] != url:
                        url = refs[0]
                        continue
                    break
                location = response.headers.get("location")
                if not location:
                    break
                target = urljoin(url, location)
                if urlsplit(target).hostname in {"login.taobao.com","login.m.taobao.com"}:
                    break
                url = checked_taobao_url(target)
    raise UnresolvedShareLink("分享短链接暂时无法解析，请从商品页复制完整链接后重试")


def checked_image_url(value: str) -> str:
    if not isinstance(value, str) or len(value) > 2500:
        raise ValueError("商品图片地址无效")
    if value.startswith("//"):
        value = "https:" + value
    parsed = urlsplit(value)
    host = parsed.hostname or ""
    if (parsed.scheme != "https" or not (host == "alicdn.com" or host.endswith(".alicdn.com"))
            or parsed.username or parsed.password or parsed.port not in {None, 443}):
        raise ValueError("商品图片不是可核对的淘宝图片地址，请手动上传")
    return parsed._replace(fragment="").geturl()



def _page_identity(product, url):
    try:
        ref = product_from_url(urljoin(product["url"], url))
        return bool(ref and ref["item_id"] == product["item_id"])
    except (TypeError, ValueError):
        return False


def _images(value):
    sources = value if isinstance(value, list) else [value]
    result = []
    for source in sources[:24]:
        if isinstance(source, dict):
            source = source.get("contentUrl") or source.get("url")
        try:
            image = checked_image_url(source)
        except ValueError:
            continue
        if image not in result:
            result.append(image)
    return result


def page_material(page, product):
    """Accept covers and SKU facts only from a matching product record."""
    links = [link for link in page.links if link]
    if any(not _page_identity(product, url) for url in links):
        return {}
    title = next((s.strip()[:220] for s in page.titles if s.strip()), "") if links else ""
    images = _images(page.images) if links else []
    options = {}

    def add_style(group, label, photo):
        if not isinstance(label, str) or not label.strip() or not isinstance(group, str):
            return
        key = (group.strip()[:80], " ".join(label.split())[:180])
        urls = _images(photo)
        options.setdefault(key, set()).update(urls[:1])

    for kind, record in page.records:
        if kind == "application/ld+json":
            roots = record if isinstance(record, list) else [record]
            for root in roots:
                if not isinstance(root, dict):
                    continue
                graph = root.get("@graph")
                for node in graph if isinstance(graph, list) else [root]:
                    if not isinstance(node, dict):
                        continue
                    types = node.get("@type")
                    if not any(t in ("Product", "ProductGroup") for t in (types if isinstance(types, list) else [types])):
                        continue
                    pid = node.get("productID")
                    url = node.get("url")
                    if pid is not None and str(pid) != product["item_id"]:
                        continue
                    if url and not _page_identity(product, url):
                        continue
                    if not (pid or url or (links and node is record)):
                        continue
                    if isinstance(node.get("name"), str):
                        title = title or node["name"].strip()[:220]
                    images.extend(_images(node.get("image")))
                    variants = node.get("hasVariant")
                    if isinstance(variants, dict):
                        variants = [variants]
                    for variant in variants if isinstance(variants, list) else []:
                        if isinstance(variant, dict) and (not variant.get("url") or _page_identity(product, variant["url"])):
                            add_style("款式", variant.get("color") or variant.get("name"), variant.get("image"))
        elif isinstance(record, dict):
            # Taobao publishes the item and its skuBase side by side in some product payloads.
            for envelope in (record, record.get("data")):
                if not isinstance(envelope, dict):
                    continue
                item = envelope.get("item")
                if not isinstance(item, dict) or str(item.get("itemId")) != product["item_id"]:
                    continue
                if isinstance(item.get("title"), str):
                    title = title or item["title"].strip()[:220]
                images.extend(_images(item.get("images")))
                base = envelope.get("skuBase")
                props = base.get("props") if isinstance(base, dict) else None
                for prop in props if isinstance(props, list) else []:
                    if not isinstance(prop, dict) or prop.get("name") in ("尺码", "尺寸", "数量", "购买数量"):
                        continue
                    values = prop.get("values")
                    for value in values if isinstance(values, list) else []:
                        if isinstance(value, dict):
                            add_style(prop.get("name") or "款式", value.get("name"), value.get("image") or value.get("imageUrl"))
    if not (title or images or options):
        return {}
    return {"title": title, "images": list(dict.fromkeys(images)),
            "options": [{"id": str(index), "group": group, "label": label,
                         "image_url": next(iter(urls)) if len(urls) == 1 else None}
                        for index, ((group, label), urls) in enumerate(options.items())]}


async def public_product_metadata(product):
    url = product["url"]
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=4) as client:
        for _ in range(3):
            async with client.stream("GET", url) as response:
                if response.is_redirect:
                    target = urljoin(url, response.headers.get("location", ""))
                    if target == url or not _page_identity(product, target):
                        return {}
                    url = checked_taobao_url(target)
                    continue
                page = await read_metadata(response)
            return page_material(page, product) if page else {}
    return {}


async def read_public_product(share_text: str) -> dict:
    """Resolve the shared listing and read its public images and style options once."""
    if not isinstance(share_text, str) or not 1 <= len(share_text.strip()) <= 4000:
        raise ValueError("请粘贴一个淘宝商品链接或分享文字")
    title = share_title(share_text)
    try:
        product, landing = await asyncio.wait_for(resolve_listing(share_text), timeout=6)
    except (UnresolvedShareLink, httpx.HTTPError, LookupError, asyncio.TimeoutError) as exc:
        if not title:
            raise ValueError("分享链接暂未打开，可粘贴完整商品链接或手动添加") from exc
        return {"product": {"title": title, "url": "", "item_id": "", "title_source": "分享文字"},
                "product_images": [], "options": [], "notices": ["已读到分享标题，可手动选图。"]}
    try:
        public = await asyncio.wait_for(public_product_metadata(product), timeout=4)
    except (ValueError, httpx.HTTPError, LookupError, asyncio.TimeoutError):
        public = {}
    page_title = public.get("title") or landing.get("title") or ""
    options = public.get("options") or landing.get("options", [])
    images = list(dict.fromkeys(public.get("images", []) + landing.get("images", [])))
    notices = [] if images or any(o["image_url"] for o in options) else ["公开页缺少商品图，可从相册或电脑选图。"]
    return {"product": {**product, "title": page_title or title,
                        "title_source": "商品页" if page_title else "分享文字" if title else ""},
            "product_images": images, "options": options, "notices": notices}
