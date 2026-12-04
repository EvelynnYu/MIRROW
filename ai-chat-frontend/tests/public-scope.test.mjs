import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync,readdirSync,existsSync} from 'node:fs';
import {join,resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
const root=resolve(fileURLToPath(new URL('..',import.meta.url)));
const read=p=>readFileSync(join(root,p),'utf8');
function sources(dir){return readdirSync(dir,{withFileTypes:true}).flatMap(e=>e.isDirectory()?sources(join(dir,e.name)):/\.(tsx?|java)$/.test(e.name)?[join(dir,e.name)]:[]);}
test('excluded module routes and consumers are absent from source',()=>{
 const forbidden=/\/api\/(?:intimacy-book|image-generation|wardrobe|qq|taobao|federated-rooms|group-chat|harem)|\bscp_daily\b|\bscp_display_cap\b|\bTHEATER_PORTAL_ID\b|\bmind_room\b/;
 for(const file of sources(join(root,'src')))assert.equal(forbidden.test(readFileSync(file,'utf8')),false,file);
});
test('room extension and focus ports have no network effects',()=>{
 for(const f of ['src/pages/LoungePage.tsx','src/hooks/useLoungeFocus.ts'])assert.doesNotMatch(read(f),/fetch\s*\(|new WebSocket|iframe|XMLHttpRequest/);
 assert.match(read('src/pages/LoungePage.tsx'),/当前未接入/);
 assert.match(read('src/pages/LoungePage.tsx'),/留言板扩展接口/);
});
test('source has no literal device addresses',()=>{
 for(const f of [...sources(join(root,'src')),...sources(join(root,'android/app/src/main/java'))])assert.doesNotMatch(readFileSync(f,'utf8'),/(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}/,f);
});
test('private toy, intimacy, and deep-night implementations are absent',()=>{
 const app=read('src/App.tsx');
 const messageRow=read('src/components/MessageRow.tsx');
 const plugin=read('android/app/src/main/java/com/mirrow/app/plugins/MobileToolPlugin.java');
 const relay=read('android/app/src/main/java/com/mirrow/app/MirrowRelayService.java');
 assert.doesNotMatch(app,/\/api\/night-mode|nightControl|FloatingHearts|深夜模式/);
 assert.match(app,/darkMode/);
 assert.doesNotMatch(messageRow,/\b(?:toys|toy2)\b/);
 assert.doesNotMatch(plugin,/mobile_toy2|BLEController|Tianyan/);
 assert.doesNotMatch(relay,/mobile_toy2|BLEController|Tianyan/);
 for (const f of [
   'src/components/FloatingHearts.tsx',
   'android/app/src/main/java/com/mirrow/app/plugins/BLEController.java',
   'android/app/src/main/java/com/mirrow/app/plugins/TianyanGattSession.java',
   'android/app/src/main/java/com/mirrow/app/plugins/TianyanCommandPlan.java',
   'android/app/src/main/java/com/mirrow/app/plugins/ToyGattSession.java',
 ]) assert.equal(existsSync(join(root,f)),false,f);
});
test('music, perception and attribution remain, private image assets do not',()=>{
 assert.ok(existsSync(join(root,'src/components/music/MusicHost.tsx')));
 assert.ok(existsSync(join(root,'android/app/src/main/java/com/mirrow/app/miband/MiBandRuntime.java')));
 assert.match(read('android/app/src/main/java/com/mirrow/app/miband/LICENSE-AionsHome.txt'),/MIT License/);
 assert.doesNotMatch(read('src/workshop/WorkshopScene.tsx'),/from ['"].*assets\//);
 assert.doesNotMatch(read('android/app/src/main/java/com/mirrow/app/MainActivity.java'),/TheaterExport/);
});
