"""Read the publicly shared Weidian cabinet. Only wardrobe metadata leaves this module."""
from __future__ import annotations

import asyncio
import hashlib
import html
import json
import re
from urllib.parse import parse_qs, urlsplit

import httpx

from .category_hints import category_hints

PAGE_SIZE = 20
API = "https://thor.youshop02.com/wukong/cabinet."
PUBLIC_HEADERS = {"Referer":"https://www.youshop02.com/", "User-Agent":"MIRROW-Wardrobe/1.0"}
ID = re.compile(r"[1-9][0-9]{0,19}\Z")


def cabinet_id(share: str) -> str:
    text = html.unescape(share).replace("\\&", "&")
    seen = set()
    for link in re.findall(r"https://[^\s<>\])）】]+", text):
        u = urlsplit(link)
        if u.username or u.password or not re.fullmatch(r"(?:(?:www\.)?youshop[0-9]{2}\.com|(?:h5\.|www\.)?weidian\.com)", u.netloc, re.I):
            continue
        if "/baby-cabinet/" not in u.path:
            continue
        for part in (u.query, u.fragment.partition("?")[2]):
            seen.update(parse_qs(part).get("cabinetId", []))
    if len(seen) != 1 or not ID.fullmatch(next(iter(seen), "")):
        raise ValueError("请粘贴一个微店柜子的完整分享链接")
    return seen.pop()


def card_key(cid, gid):
    if not ID.fullmatch(str(cid)) or not ID.fullmatch(str(gid)):
        raise ValueError("柜子或单品编号无效")
    return hashlib.sha256(f"weidian-cabinet/{cid}/{gid}".encode()).hexdigest()[:32]


def photo_url(value):
    if not isinstance(value, str) or len(value) > 2048 or "," in value:
        return ""
    try:
        u = urlsplit(value)
    except ValueError:
        return ""
    if u.scheme != "https" or not re.fullmatch(r"(?:[a-z0-9-]+\.)?geilicdn\.com", u.netloc, re.I):
        return ""
    return value


def _parts(text):
    extra = {"头饰":r"头纱|头花|发饰|面纱|发冠","打底裙":"打底裙","裙撑":"裙撑",
             "包":r"手提包|挎包|手包|布包|背包|包袋","颈饰":r"颈饰|choker|项圈|项链",
             "耳饰":"耳饰|耳环|耳钉","手饰":"手饰|手链|手镯"}
    matches = set(category_hints(text))
    matches.update(k for k,v in extra.items() if re.search(v,text,re.I))
    return matches


def classify(name, note, cabinet):
    named = _parts(name)
    explicit = re.search(r"(?:品类|类别|类型|本件|款型)\s*[：:为]\s*([^，。；\n]{1,24})",note)
    # Phrases describing accompanying items don't identify the purchased piece.
    primary = re.split(r"搭配|另购|可配|赠送|配有|附带|配件有", note, maxsplit=1)[0]
    from_note = _parts(explicit.group(1) if explicit else primary)
    for matches, source in [(named | from_note, "名称／备注"), (_parts(cabinet), "柜名")]:
        if matches:
            return (next(iter(matches)),source) if len(matches)==1 else ("","待确认")
    return "", "待确认"


def compact(value, limit):
    return str(value).strip()[:limit] if isinstance(value,(str,int,float)) and not isinstance(value,bool) else ""


async def _request(client, method, params):
    resp = await client.get(API + method + "/1.0", params={"param":json.dumps(params,separators=(",",":"))},
                            headers=PUBLIC_HEADERS)
    resp.raise_for_status()
    result = resp.json()
    if not isinstance(result,dict) or result.get("status",{}).get("code")!=0:
        raise ValueError("微店暂未提供这个公开柜子的资料，请检查分享权限或稍后重试")
    return result.get("result")


async def read_page(client, cid, page):
    meta = await _request(client,"cabinetDetail",{"cabinetId":cid})
    if not isinstance(meta,dict) or str(meta.get("cabinetId"))!=cid:
        raise ValueError("柜子资料与分享链接不一致")
    cabinet = compact(meta.get("cabinetName"),140)
    total = meta.get("totalCount")
    if type(total) is not int or total < 0:
        raise ValueError("微店柜子的条目总数无法读取")
    rows = await _request(client,"cabinetGoodDetail",{"cabinetId":int(cid),"pageIndex":page,"pageSize":PAGE_SIZE})
    if not isinstance(rows,list) or len(rows)>PAGE_SIZE:
        raise ValueError("微店柜子列表格式有变，请改用页面截图导入")
    semaphore = asyncio.Semaphore(4)

    async def item(row):
        if not isinstance(row,dict) or row.get("cabinetId") is not None and str(row["cabinetId"])!=cid:
            raise ValueError("微店返回了其他柜子的条目，请重新读取")
        gid=str(row.get("goodId", ""))
        key=card_key(cid,gid)
        detail={}
        partial=False
        async with semaphore:
            try:
                d=await _request(client,"goodsDetail",{"id":gid,"cabinetId":cid,"fromType":"1"})
                if not isinstance(d,dict) or str(d.get("id"))!=gid or str(d.get("cabinetId"))!=cid:
                    raise ValueError("单品详情与列表不一致")
                detail=d
            except (httpx.HTTPError,ValueError,TypeError):
                partial=True
        name=compact(detail.get("goodsName") or row.get("goodName"),140)
        notes=compact(detail.get("tips"),800)
        category, basis=classify(name,notes,cabinet)
        # The public detail field contains comma-separated album photos.
        pictures = detail.get("picture") or ""
        entries = pictures.split(",") if isinstance(pictures,str) else []
        photos = list(dict.fromkeys(u for v in [row.get("goodImage"),*entries] if (u:=photo_url(v))))
        return dict(good_id=gid,id=key,name=name,category=category,basis=basis,
                    photos=photos, image_url=next(iter(photos), ""),
                    package_note=notes[:160], description=notes if len(notes)>160 else "",partial=partial)

    items = await asyncio.gather(*(item(row) for row in rows))
    received=(page-1)*PAGE_SIZE+len(rows)
    if received<total and len(rows)<PAGE_SIZE:
        raise ValueError("微店列表在读取时发生变化，请重新读取本页")
    return dict(cabinet_id=cid,cabinet_name=cabinet,total=total,page=page,
                next_page=page+1 if received<total else None,items=items)
