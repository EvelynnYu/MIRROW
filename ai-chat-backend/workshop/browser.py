"""Bounded offline browser preview; real screenshots and interaction receipts."""
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from .preview import HEADERS, SANDBOX


class BrowserUnavailable(RuntimeError):
    def __init__(self, category):
        self.category = category
        super().__init__(category)


async def launch_browser(pw):
    from playwright.async_api import Error
    for attempt in range(2):
        try:
            return await pw.chromium.launch(channel='msedge',headless=True,timeout=15000)
        except Error as exc:
            # Edge can exit cleanly during startup (e.g. while updating). Nothing
            # in the work has run yet, so this one retry cannot replay interaction.
            if attempt == 0 and type(exc).__name__ == 'TargetClosedError':
                continue
            raise BrowserUnavailable('browser_launch_failed') from exc


@asynccontextmanager
async def browser_session(pw):
    from playwright.async_api import Error
    browser = await launch_browser(pw)
    try:
        yield browser
    except Error as exc:
        # After launch, never replay a possibly performed click or form submit.
        raise BrowserUnavailable('browser_session_failed') from exc
    finally:
        try:
            await browser.close()
        except Error:
            pass  # Closing an already closed process does not erase real results.

SUPPORTED_KEYS = ('Enter', 'Tab', 'Escape', 'Space')
_ALLOWED_KEYS = {'action', 'type', 'op', 'selector', 'target', 'value', 'text', 'key'}
_KEY_ALIASES = {'enter': 'Enter', 'tab': 'Tab', 'escape': 'Escape', 'esc': 'Escape', 'space': 'Space', ' ': 'Space'}
_MISSING = object()
ACTION_SCHEMA = {'type':'array', 'maxItems':16, 'items':{'type':'object', 'properties':{
    'action':{'type':'string','enum':['fill','click','press','expect_text','mood']},
    'selector':{'type':'string','maxLength':200}, 'value':{'type':'string','maxLength':1000}},
    'required':['action','selector'], 'additionalProperties':False}}


def _pick_alias(item, *names):
    present = [(name, item[name]) for name in names if name in item]
    if not present:
        return _MISSING
    first = present[0][1]
    if any(value != first for _, value in present[1:]):
        raise ValueError('invalid_browser_action')
    return first


def validate_actions(actions):
    if actions is None:
        return []
    if not isinstance(actions,list) or len(actions)>16:
        raise ValueError('bounded_browser_actions_required')
    normalized = []
    for raw in actions:
        if not isinstance(raw,dict):
            raise ValueError('invalid_browser_action')
        item = {k: v for k, v in raw.items() if v is not None}
        if set(item) - _ALLOWED_KEYS:
            raise ValueError('invalid_browser_action')
        act = _pick_alias(item, 'action', 'type', 'op')
        if act not in ('fill','click','press','expect_text','mood'):
            raise ValueError('invalid_browser_action')
        selector = _pick_alias(item, 'selector', 'target')
        if selector is _MISSING and act == 'mood':
            selector = 'body'
        if not isinstance(selector,str) or not 1<=len(selector)<=200:
            raise ValueError('bounded_selector_required')
        if act in ('fill', 'expect_text'):
            if 'key' in item:
                raise ValueError('invalid_browser_action')
            value = _pick_alias(item, 'value', 'text')
        elif act == 'press':
            if 'text' in item:
                raise ValueError('invalid_browser_action')
            value = _pick_alias(item, 'value', 'key')
        else:
            if 'text' in item or 'key' in item:
                raise ValueError('invalid_browser_action')
            value = item['value'] if 'value' in item else _MISSING
        if act == 'click':
            if value is not _MISSING and value != '':
                raise ValueError('bounded_action_value_required')
            normalized.append({'action': 'click', 'selector': selector})
            continue
        if value is _MISSING or not isinstance(value,str) or len(value)>1000:
            raise ValueError('bounded_action_value_required')
        if act == 'press':
            value = _KEY_ALIASES.get(value.lower(), value)
            if value not in SUPPORTED_KEYS:
                raise ValueError('supported_key_required')
        if act == 'mood':
            from .runtime import FAMILIES
            if selector != 'body' or value not in FAMILIES | {'unavailable'}:
                raise ValueError('bounded_mood_fixture_required')
        normalized.append({'action': act, 'selector': selector, 'value': value})
    return normalized


async def inspect_html(path, screenshot, selector='', *, actions=None, viewport=None):
    from playwright.async_api import async_playwright, expect
    path = Path(path).resolve()
    actions = validate_actions(actions)
    viewport = viewport or {'width':390,'height':844}
    if set(viewport)!={'width','height'} or any(type(v) is not int for v in viewport.values()) or not 320<=viewport['width']<=1600 or not 320<=viewport['height']<=1200:
        raise ValueError('bounded_viewport_required')
    errors = []
    console_errors = []
    checks = []
    async with async_playwright() as pw:
        async with browser_session(pw) as browser:
            page = await browser.new_page(viewport=viewport)
            page.on('pageerror', lambda error: errors.append(str(error)[:300]))
            page.on('console',lambda msg:console_errors.append(msg.text[:300]) if msg.type=='error' else None)
            origin = 'http://workshop-preview.test/'
            host_html = (
                f'<style>body{{margin:0}}iframe{{width:100%;height:100vh;border:0}}</style>'
                f'<iframe id="work" sandbox="{SANDBOX}" src="{origin}artifact.html"></iframe>'
                f'<script>'
                f'const frame=document.getElementById("work");'
                f'let saved={{}},updatedAt=null;'
                f'function replyStorage(reqId,ok,err){{frame.contentWindow&&frame.contentWindow.postMessage({{type:"mirrow-workshop-storage",version:1,artifact_id:"preview-fixture",request_id:reqId,ok:ok,data:saved,updated_at:updatedAt,...(err?{{error:err}}:{{}})}},"*");}}'
                f'frame.addEventListener("load",()=>replyStorage("init",true));'
                f'window.addEventListener("message",e=>{{'
                f'if(e.source!==frame.contentWindow||!e.data||e.data.version!==1)return;'
                f'const reqId=typeof e.data.request_id==="string"?e.data.request_id:"";'
                f'if(e.data.type==="mirrow-workshop-storage-get"){{replyStorage(reqId,true);return;}}'
                f'if(e.data.type==="mirrow-workshop-storage-set"){{'
                f'const val=e.data.data;'
                f'if(!val||typeof val!=="object"||Array.isArray(val)){{replyStorage(reqId,false,"storage_dict_required");return;}}'
                f'const raw=JSON.stringify(val);'
                f'if(new TextEncoder().encode(raw).length>65536){{replyStorage(reqId,false,"storage_too_large");return;}}'
                f'saved=JSON.parse(raw);updatedAt=new Date().toISOString();replyStorage(reqId,true);return;}}'
                f'if(e.data.type==="mirrow-workshop-storage-clear"){{saved={{}};updatedAt=null;replyStorage(reqId,true);}}'
                f'}});</script>'
            )
            async def route(req):
                if req.request.url == origin:
                    await req.fulfill(content_type='text/html', body=host_html)
                elif req.request.url == origin+'artifact.html':
                    await req.fulfill(content_type='text/html; charset=utf-8',body=path.read_text(encoding='utf8'),headers=HEADERS)
                else:
                    await req.abort()
            await page.route('**/*', route)
            await page.goto(origin, wait_until='load', timeout=20000)
            frame = page.frame_locator('iframe')
            if selector:
                await frame.locator(selector).first.click(timeout=5000)
            for item in actions:
                locator = frame.locator(item['selector']).first
                try:
                    if item['action']=='mood':
                        from .store import now
                        await page.evaluate("message => document.querySelector('iframe').contentWindow.postMessage(message, '*')", {
                            'type':'mirrow-workshop-mood','version':1,'artifact_id':'quality-fixture',
                            'mood':{'status':'unavailable' if item['value']=='unavailable' else 'available',
                                'family':None if item['value']=='unavailable' else item['value'], 'checked_at':now()}})
                    elif item['action']=='fill':
                        await locator.fill(item['value'],timeout=5000)
                    elif item['action']=='click':
                        await locator.click(timeout=5000)
                    elif item['action']=='press':
                        await locator.press(item['value'],timeout=5000)
                    else:
                        await expect(locator).to_contain_text(item['value'],timeout=3000)
                    checks.append({**item,'status':'passed' if item['action']=='expect_text' else 'performed'})
                except Exception as exc:
                    checks.append({**item,'status':'failed','error':type(exc).__name__})
                    break
            await page.screenshot(path=str(screenshot), full_page=False)
            has_visual = await frame.locator('body').evaluate(
                "body => Boolean(body && ((body.innerText || '').trim().length > 0 || Array.from(document.querySelectorAll('canvas,svg,img,video,button,input')).some(el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; })))"
            )
            return {'text': (await frame.locator('body').inner_text())[:12000], 'page_errors': errors,
                    'controls':await frame.locator('input,textarea,button,select').evaluate_all("nodes => nodes.slice(0,30).map(node => ({tag:node.tagName.toLowerCase(),id:node.id,type:node.getAttribute('type'),label:node.getAttribute('aria-label')||node.getAttribute('placeholder')||node.innerText?.slice(0,120)||''}))"),
                    'console_errors':console_errors, 'checks':checks, 'viewport':viewport,
                    'status':'failed' if errors or console_errors or any(row['status']=='failed' for row in checks) else
                        'passed' if any(row['action']=='expect_text' and row['status']=='passed' for row in checks) else
                        'interaction_only' if actions or selector else 'preview_only',
                    'interaction': {'action': 'click', 'selector': selector, 'status': 'performed'} if selector else None,
                    'has_visual': bool(has_visual),
                    'screenshot': str(screenshot), 'browser': 'Chromium/msedge', 'source': '真实离线页面；同工作坊预览 CSP 与 iframe 沙箱'}
