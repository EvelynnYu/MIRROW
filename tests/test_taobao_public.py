"""Public website fixtures. No access to MIRROW, a device, accounts or live listings."""
import asyncio
import json
from unittest.mock import patch

import httpx
import pytest

from lolita_wardrobe.taobao_public import checked_image_url, product_from_url, read_public_product

LINK = "https://item.taobao.com/item.htm?id=123456789"
SHARE = "https://e.tb.cn/h.example"
PHOTO = "https://img.alicdn.com/test/rose.jpg"
COVER = "https://img.alicdn.com/test/cover.jpg"


def run_import(share, pages):
    visited = []
    def serve(request):
        url = str(request.url)
        visited.append(url)
        headers, html, status = pages[url]
        return httpx.Response(status, headers={"content-type":"text/html; charset=utf-8", **headers}, text=html)
    client = httpx.AsyncClient
    with patch("lolita_wardrobe.taobao_public.httpx.AsyncClient",
               side_effect=lambda **kw: client(transport=httpx.MockTransport(serve), **kw)):
        return asyncio.run(read_public_product(share)), visited


def test_canonicalization_and_cdn_boundaries():
    assert product_from_url(LINK + "&skuId=222#tracking") == {"item_id":"123456789", "url":LINK}
    for url in ("https://item.taobao.com.evil.example/?id=123456789", "https://me@item.taobao.com/?id=123456789"):
        with pytest.raises(ValueError):
            product_from_url(url)
    assert checked_image_url("//img.alicdn.com/a.jpg").startswith("https:")
    for url in ("http://img.alicdn.com/a.jpg", "https://alicdn.com.evil.example/a", "https://u@img.alicdn.com/a", "https://img.alicdn.com:444/a"):
        with pytest.raises(ValueError):
            checked_image_url(url)


def test_product_scope_and_sku_photo_ownership():
    styles = [{"name":"粉色JSK","image":PHOTO},{"name":"白色JSK"}] + [{"name":f"款式{i}"} for i in range(60)]
    data = {"data":{"item":{"itemId":"123456789","title":"测试裙","images":[COVER]},
                    "skuBase":{"props":[{"name":"款式","values":styles},{"name":"尺码","values":[{"name":"S"}]}]}}}
    page = '<head></head><script type="application/json">'+json.dumps(data)+'</script>'
    result,visited = run_import(LINK, {LINK:({}, page, 200)})
    assert visited == [LINK]
    assert result["product"]["title"] == "测试裙" and result["product_images"] == [COVER]
    assert len(result["options"]) == len(styles)
    assert [o["image_url"] for o in result["options"][:2]] == [PHOTO, None]
    wrong=page.replace("123456789","888888")
    result,_=run_import(LINK,{LINK:({},wrong,200)})
    assert result["product_images"] == result["options"] == []


def test_graph_cannot_borrow_recommended_products_or_unbound_images():
    records = {"@graph":[{"@type":"Product","url":"https://item.taobao.com/item.htm?id=555555","name":"推荐商品","image":COVER},
                         {"@type":"Product","image":COVER},
                         {"@type":"ProductGroup","productID":"123456789","name":"茶会",
                          "hasVariant":[{"name":"玫瑰色","image":{"contentUrl":PHOTO}},{"name":"薄荷色"}]}]}
    html = '<script type="application/ld+json">'+json.dumps(records)+'</script>'
    result,_ = run_import(LINK, {LINK:({},html,200)})
    assert result["product"]["title"] == "茶会" and result["product_images"] == []
    assert [o["image_url"] for o in result["options"]] == [PHOTO,None]


def test_share_resolves_then_login_page_offers_manual_card():
    landing = "<script>\nvar shortName='ok';\nvar status='true';\nvar url='"+LINK+"';\n</script>"
    fallback = ({'location':'https://login.taobao.com/login.htm'},'',302)
    result,visited=run_import(f"[{SHARE}]({SHARE}) 「示例商品丙」",{SHARE:({},landing,200), LINK:fallback})
    assert visited == [SHARE,LINK]
    assert result["product"] == {"item_id":"123456789","url":LINK,"title":"示例商品丙","title_source":"分享文字"}
    assert result["notices"] and result["product_images"] == result["options"] == []
    lost,_=run_import(SHARE+' 「备用裙名」',{SHARE:({},'<html>过期</html>',200)})
    assert lost["product"]["title"] == "备用裙名" and not lost["product"]["url"]


def test_cover_needs_matching_identity_and_never_follows_unknown_redirect():
    meta = f'<meta property="og:image" content="{COVER}"><link rel="canonical" href="{LINK}">'
    good,visited = run_import(SHARE,{SHARE:({},meta,200), LINK:({},'<html></html>',200)})
    assert visited == [SHARE,LINK] and good["product_images"] == [COVER] and not good["options"]
    bad,_=run_import(LINK, {LINK:({},meta.replace("123456789","666666"),200)})
    assert not bad["product_images"]
    with pytest.raises(ValueError):
        run_import(SHARE, {SHARE:({"location":"https://evil.example/"},'',302)})
    with pytest.raises(ValueError):
        run_import(LINK+' https://item.taobao.com/item.htm?id=123456788',{})
