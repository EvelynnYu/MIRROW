"""Browser host for a public artifact, retaining the workshop preview sandbox."""
import html
import secrets


def page(artifact, path, title):
    from .delivery_policy import IMAGES
    from .runtime import supports_mood, supports_storage
    from .preview import SANDBOX
    nonce = secrets.token_hex(16)
    root = '/api/workshop/artifacts/'+artifact['id']
    if path.suffix.lower() in ('.html','.htm'):
        content = f'<iframe id="work" title="作品预览" sandbox="{SANDBOX}" src="{root}/preview"></iframe>'
    elif path.suffix.lower() in IMAGES or path.suffix.lower() == '.svg':
        content = f'<img alt="{html.escape(title,quote=True)}" src="{root}/preview">'
    else:
        content = '<p class="file-note">这是一份可保存的作品文件，请通过上方入口下载。</p>'
    want_mood = supports_mood(path)
    want_storage = supports_storage(path)
    script_parts = []
    if want_mood or want_storage:
        script_parts.append("const frame=document.getElementById('work');")
    if want_mood:
        script_parts.append(f'''let serial=0;
async function sendMood(){{
 if(document.hidden)return;const current=++serial;const controller=new AbortController();
 const timer=setTimeout(()=>controller.abort(),8000);
 let mood={{status:'unavailable',family:null,checked_at:new Date().toISOString()}};
 try{{const response=await fetch('/api/workshop/runtime/{artifact['id']}/mood',{{cache:'no-store',signal:controller.signal}});if(response.ok)mood=await response.json();}}catch{{}}finally{{clearTimeout(timer);}}
 if(current===serial)frame.contentWindow?.postMessage({{type:'mirrow-workshop-mood',version:1,artifact_id:'{artifact['id']}',mood}},'*');
}}
frame.addEventListener('load',sendMood);setInterval(sendMood,15000);document.addEventListener('visibilitychange',()=>{{if(!document.hidden)sendMood();}});sendMood();''')
    if want_storage:
        script_parts.append(f'''async function sendStorage(requestId='init'){{
 let payload={{artifact_id:'{artifact['id']}',data:{{}},updated_at:null,ok:false}};
 try{{const response=await fetch('/api/workshop/runtime/{artifact['id']}/storage',{{cache:'no-store'}});if(response.ok){{payload={{...(await response.json()),ok:true}};}}}}catch{{}}
 frame.contentWindow?.postMessage({{type:'mirrow-workshop-storage',version:1,artifact_id:'{artifact['id']}',request_id:requestId,ok:payload.ok,data:payload.data||{{}},updated_at:payload.updated_at||null}},'*');
}}
frame.addEventListener('load',()=>sendStorage('init'));
window.addEventListener('message',async(e)=>{{
 if(e.source!==frame.contentWindow||!e.data||e.data.version!==1)return;
 const reqId=typeof e.data.request_id==='string'?e.data.request_id:'';
 if(e.data.type==='mirrow-workshop-storage-get'){{await sendStorage(reqId);return;}}
 if(e.data.type==='mirrow-workshop-storage-set'){{
  let reply={{type:'mirrow-workshop-storage',version:1,artifact_id:'{artifact['id']}',request_id:reqId,ok:false,data:{{}},updated_at:null}};
  try{{
   const response=await fetch('/api/workshop/runtime/{artifact['id']}/storage',{{method:'PUT',headers:{{'Content-Type':'application/json','X-Workshop-Runtime':'storage'}},body:JSON.stringify({{data:e.data.data}})}});
   if(response.ok){{const saved=await response.json();reply={{...reply,ok:true,data:saved.data||{{}},updated_at:saved.updated_at||null}};}}
   else{{const err=await response.json().catch(()=>({{}}));reply.error=err.detail||'storage_save_failed';}}
  }}catch{{reply.error='storage_network_error';}}
  frame.contentWindow?.postMessage(reply,'*');
  return;
 }}
 if(e.data.type==='mirrow-workshop-storage-clear'){{
  let reply={{type:'mirrow-workshop-storage',version:1,artifact_id:'{artifact['id']}',request_id:reqId,ok:false,data:{{}},updated_at:null}};
  try{{
   const response=await fetch('/api/workshop/runtime/{artifact['id']}/storage',{{method:'DELETE',headers:{{'X-Workshop-Runtime':'storage'}}}});
   if(response.ok){{const cleared=await response.json();reply={{...reply,ok:true,data:cleared.data||{{}},updated_at:cleared.updated_at||null}};}}
  }}catch{{reply.error='storage_network_error';}}
  frame.contentWindow?.postMessage(reply,'*');
 }}
}});''')
    script = f'<script nonce="{nonce}">\n' + '\n'.join(script_parts) + '\n</script>' if script_parts else ''
    document = f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><title>{html.escape(title)} · 小机工作坊</title>
<style nonce="{nonce}">*{{box-sizing:border-box}}body{{margin:0;background:#f4efe3;color:#474838;font:14px system-ui;display:flex;flex-direction:column;height:100vh;height:100dvh}}header{{display:flex;justify-content:space-between;gap:16px;align-items:center;padding:calc(12px + env(safe-area-inset-top)) 18px 12px;border-bottom:1px solid #d9cfb9}}header small{{display:block;color:#827a62;font-size:10px;letter-spacing:.1em}}h1{{font-size:15px;font-weight:500;margin:4px 0;overflow-wrap:anywhere}}a{{color:inherit;white-space:nowrap}}main{{flex:1;min-height:0;display:flex;align-items:center;justify-content:center;padding-bottom:env(safe-area-inset-bottom)}}iframe{{width:100%;height:100%;border:0}}img{{max-width:100%;max-height:100%;object-fit:contain}}.file-note{{padding:24px}}</style></head>
<body><header><div><small>来自 AI 的小机工作坊 · v{artifact['revision']}</small><h1>{html.escape(title)}</h1></div><a href="{root}/download">保存作品 ↓</a></header><main>{content}</main>{script}</body></html>'''
    headers = {'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
               'Content-Security-Policy':f"default-src 'none'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; img-src 'self'; frame-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'"}
    return document, headers
