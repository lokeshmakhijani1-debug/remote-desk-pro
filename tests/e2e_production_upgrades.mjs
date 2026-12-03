import fs from "node:fs";
import path from "node:path";
import http from "node:http";
import os from "node:os";
import {createHash} from "node:crypto";
import { chromium } from "../frontend/node_modules/playwright/index.mjs";

const root = path.resolve("dist");
if (!fs.existsSync(path.join(root, "index.html"))) throw new Error("Build frontend before running production-upgrade E2E");
const mime = {".html":"text/html; charset=utf-8",".js":"text/javascript; charset=utf-8",".css":"text/css; charset=utf-8",".svg":"image/svg+xml",".json":"application/manifest+json",".png":"image/png"};
const server = http.createServer((req,res) => {
  const pathname = decodeURIComponent(new URL(req.url || "/", "http://localhost").pathname);
  const target = path.resolve(root, "." + pathname);
  if (!target.startsWith(root)) { res.writeHead(403).end(); return; }
  const file = fs.existsSync(target) && fs.statSync(target).isFile() ? target : path.join(root,"index.html");
  res.writeHead(200, {"content-type":mime[path.extname(file)]||"application/octet-stream","cache-control":"no-cache"});
  fs.createReadStream(file).pipe(res);
});
await new Promise(resolve => server.listen(0,"127.0.0.1",resolve));
const origin = "http://127.0.0.1:" + server.address().port;
const jwt = payload => "e30." + Buffer.from(JSON.stringify(payload)).toString("base64url") + ".test";
let browser;
const transferPath=path.join(os.tmpdir(),"remote-desk-pro-transfer-fixture.bin");
const transferFixture=Buffer.alloc(2*1024*1024+137);
for(let i=0;i<transferFixture.length;i++)transferFixture[i]=(i*31+7)&255;
fs.writeFileSync(transferPath,transferFixture);
let refreshCount=0;
try {
  browser = await chromium.launch({headless:true,args:["--no-sandbox","--use-fake-ui-for-media-stream","--use-fake-device-for-media-stream"]});
  const context = await browser.newContext({serviceWorkers:"allow"});
  await context.grantPermissions(["microphone","clipboard-read","clipboard-write"],{origin});
  await context.addInitScript(() => {
    window.__remoteCommands = [];
    window.__socketCount = 0;
    window.__transferOffset = 0;
    window.__transferChunks = 0;
    class MockSocket {
      static CONNECTING=0; static OPEN=1; static CLOSING=2; static CLOSED=3;
      constructor(url){this.url=url;this.readyState=0;this.binaryType="arraybuffer";this.handlers={};this.count=++window.__socketCount;window.__lastSocket=this;setTimeout(()=>{this.readyState=1;this.dispatchEvent(new Event("open"));this.emit({type:"relay_ready"});},0);}
      addEventListener(type,fn){superAdd(this,type,fn);}
      removeEventListener(type,fn){(this.handlers[type]||[]).splice((this.handlers[type]||[]).indexOf(fn),1);}
      dispatchEvent(event){(this.handlers[event.type]||[]).slice().forEach(fn=>fn.call(this,event));const prop=this["on"+event.type];if(typeof prop==="function")prop.call(this,event);return true;}
      emit(value){this.dispatchEvent(new MessageEvent("message",{data:JSON.stringify(value)}));}
      send(raw){const value=JSON.parse(raw);window.__remoteCommands.push(value);if(value.type==="auth"){this.emit({type:"viewer_connected",device_online:true});setTimeout(()=>{this.emit({type:"host_approved",recording:false});this.emit({type:"clipboard_update",text:"Host clipboard fixture"});},20);}
        if(value.type==="control"&&value.event==="monitor_list")this.emit({type:"monitor_list",monitors:[{index:0,name:"Combined",width:3200,height:1080},{index:1,name:"Primary",width:1920,height:1080},{index:2,name:"Secondary 1",width:1280,height:1024}]});
        if(value.type==="control"&&value.event==="monitor_set")this.emit({type:"monitor_set_ack",index:value.index,success:true});
        if(value.type==="control"&&value.event==="screen_quality")this.emit({type:"screen_quality_ack",quality:value.quality,success:true});
        if(value.type==="control"&&value.event==="input_lock")this.emit({type:"input_lock_ack",enabled:value.enabled,success:true});
        if(value.type==="control"&&value.event==="host_action")this.emit({type:"host_action_ack",action:value.action,success:true,detail:"Mock host action accepted"});
        if(value.type==="control"&&value.event==="privacy_screen")this.emit({type:"privacy_screen_ack",enabled:value.enabled,mode:value.mode});
        if(value.type==="transfer_init"){window.__transferMeta=value;this.emit({type:"transfer_resume_req",transfer_id:value.transfer_id,next_offset:window.__transferOffset});}
        if(value.type==="transfer_chunk"){const decoded=atob(value.data);window.__transferOffset=value.offset+decoded.length;window.__transferChunks++;if(window.__transferChunks===1){this.close(1006,"simulated network loss after durable chunk");return;}this.emit({type:"transfer_ack",transfer_id:value.transfer_id,next_offset:window.__transferOffset});}
        if(value.type==="transfer_complete")this.emit({type:"transfer_complete",transfer_id:value.transfer_id,sha256:window.__transferMeta?.sha256||"",verified:true});
      }
      close(code=1000,reason=""){this.readyState=3;this.dispatchEvent(Object.assign(new Event("close"),{code,reason}));}
    }
    function superAdd(target,type,fn){(target.handlers[type]||(target.handlers[type]=[])).push(fn);}
    window.WebSocket=MockSocket;
  });
  await context.route("**/api/**",async route=>{
    const url=new URL(route.request().url()),method=route.request().method();
    const user={id:1,email:"qa@example.test",role:"admin"};
    if(url.pathname==="/api/auth/login")return route.fulfill({json:{access_token:jwt({sub:"1",role:"admin",exp:Math.floor(Date.now()/1000)+3600}),user}});
    if(url.pathname==="/api/me")return route.fulfill({json:user});
    if(url.pathname==="/api/devices"&&method==="GET")return route.fulfill({json:[]});
    if(url.pathname==="/api/devices/connect")return route.fulfill({json:{session_token:jwt({sub:"viewer:1:123456789",role:"admin",exp:Math.floor(Date.now()/1000)+30}),device_id:"123456789",ice_servers:[{urls:"stun:stun.l.google.com:19302"}]}});
    if(url.pathname==="/api/devices/refresh-session"){refreshCount++;return route.fulfill({json:{session_token:jwt({sub:"viewer:1:123456789",role:"admin",exp:Math.floor(Date.now()/1000)+3600}),access_token:jwt({sub:"1",role:"admin",exp:Math.floor(Date.now()/1000)+3600}),device_id:"123456789"}});}
    return route.fulfill({json:[]});
  });
  const page=await context.newPage();
  await page.goto(origin,{waitUntil:"networkidle"});
  const manifest=await page.evaluate(async()=>{const response=await fetch("/manifest.json");return response.json();});
  if(manifest.display!=="standalone"||!manifest.icons.some(icon=>icon.sizes==="192x192")||!manifest.icons.some(icon=>icon.sizes==="512x512"))throw new Error("PWA manifest installability metadata is incomplete");
  await page.waitForFunction(()=>navigator.serviceWorker&&navigator.serviceWorker.controller,null,{timeout:10000}).catch(async()=>{await page.evaluate(()=>navigator.serviceWorker.ready);});
  const swReady=await page.evaluate(async()=>Boolean(await navigator.serviceWorker.getRegistration("/")));
  if(!swReady)throw new Error("PWA service worker did not register");
  await page.getByLabel("Email address").fill("qa@example.test");
  await page.getByLabel("Password").fill("correct-horse-battery-staple");
  await page.getByRole("button",{name:"Sign in"}).click();
  await page.getByLabel("Partner ID").fill("123456789");
  await page.getByLabel("Dynamic password or Trusted PIN").fill("123456");
  await page.getByRole("button",{name:"Connect",exact:true}).click();
  await page.locator(".connection-state").filter({hasText:"Connected (Live)"}).waitFor({timeout:10000});
  await page.getByLabel("Text received from host clipboard").waitFor();
  if(await page.getByLabel("Text received from host clipboard").inputValue()!=="Host clipboard fixture")throw new Error("Host-to-viewer clipboard synchronization failed");
  await page.getByLabel("Text to send to host clipboard").fill("Viewer clipboard fixture");
  await page.getByRole("button",{name:"Send clipboard & paste"}).click();
  await page.locator('[aria-label="Toggle screen quality"]').click();
  await page.waitForFunction(()=>document.querySelector('[aria-label="Toggle screen quality"]')?.textContent?.includes("Low Data"),null,{timeout:5000});
  const display=page.getByLabel("Select remote display");
  await display.selectOption("2");
  await page.getByRole("button",{name:"Lock Host Input"}).first().click();
  await page.getByRole("button",{name:"Unlock Host Input"}).first().waitFor();
  page.on("dialog",dialog=>dialog.accept());
  await page.getByRole("button",{name:"Black Screen",exact:true}).click();
  await page.getByRole("button",{name:"Lock Windows",exact:true}).first().click();
  await page.getByRole("button",{name:"Sleep Host",exact:true}).first().click();
  await page.getByRole("button",{name:"Restart Agent",exact:true}).first().click();
  for(const shortcut of ["Ctrl+C","Ctrl+V","Alt+Tab","Win+D","Esc"])await page.getByRole("button",{name:shortcut,exact:true}).first().click();
  await page.locator(".dock-fab").click();
  await page.locator(".dock-grid.open").waitFor({state:"visible"});
  await page.locator(".dock-fab").click();
  await page.waitForFunction(()=>!document.querySelector(".dock-grid")?.classList.contains("open"),null,{timeout:5000});
  await page.getByLabel("Touch interaction mode").selectOption("direct");
  await page.getByLabel("Touch interaction mode").selectOption("trackpad");
  await page.evaluate(()=>{
    const canvas=document.querySelector("canvas");
    if(!canvas)throw new Error("Remote canvas is missing");
    canvas.setPointerCapture=()=>{};
    const fire=(type,pointerId,x,y)=>canvas.dispatchEvent(new PointerEvent(type,{pointerId,pointerType:"touch",clientX:x,clientY:y,bubbles:true,cancelable:true}));
    fire("pointerdown",11,100,100);fire("pointerdown",12,120,100);
    fire("pointermove",12,180,100);fire("pointerup",12,180,100);fire("pointerup",11,100,100);
  });
  await page.waitForFunction(()=>document.querySelector("canvas")?.style.transform.includes("scale(3)"),null,{timeout:5000});
  await page.waitForTimeout(1500);
  if(refreshCount<1)throw new Error("Viewer session did not silently refresh before token expiry");
  await page.locator('.transfer-tools input[type="file"]').setInputFiles(transferPath);
  await page.getByRole("button",{name:"Send selected file"}).click();
  await page.waitForFunction(()=>document.querySelector(".transfer-tools")?.innerText.includes("SHA-256 verified"),null,{timeout:20000});
  const transferState=await page.evaluate(()=>({meta:window.__transferMeta,offset:window.__transferOffset,chunks:window.__transferChunks}));
  const expectedHash=createHash("sha256").update(transferFixture).digest("hex");
  if(transferState.meta?.sha256!==expectedHash||transferState.offset!==transferFixture.length||transferState.chunks<2)throw new Error("Chunked large-file upload did not stream and verify its SHA-256");
  await page.locator(".connection-state").filter({hasText:"Connected (Live)"}).waitFor({timeout:15000});
  await page.waitForFunction(()=>window.__socketCount>=2,null,{timeout:10000});
  const sent=await page.evaluate(()=>window.__remoteCommands);
  const recovery=await page.evaluate(()=>({
    auth:window.__remoteCommands.filter(message=>message.type==="auth").map(message=>message.session_token),
    lowQuality:window.__remoteCommands.filter(message=>message.type==="control"&&message.event==="screen_quality"&&message.quality==="low_data").length,
    secondaryDisplay:window.__remoteCommands.filter(message=>message.type==="control"&&message.event==="monitor_set"&&message.index===2).length
  }));
  if(recovery.auth.length<2||recovery.auth[0]===recovery.auth[recovery.auth.length-1])throw new Error("WebSocket reconnect reused the pre-refresh session token");
  if(recovery.lowQuality<2||recovery.secondaryDisplay<2)throw new Error("Screen quality or selected monitor was not restored after reconnect");
  if(!sent.some(message=>message.type==="clipboard_paste"&&message.text==="Viewer clipboard fixture"))throw new Error("Viewer-to-host clipboard synchronization failed");
  const required=["screen_quality","monitor_set","input_lock","host_action","shortcut","privacy_screen"];
  for(const event of required)if(!sent.some(message=>message.type==="control"&&message.event===event))throw new Error("Missing live viewer control event: "+event);
  await page.waitForTimeout(1500);
  if(refreshCount<1)throw new Error("Viewer session did not silently refresh before token expiry");
  console.log("PASS: PWA install shell, silent token refresh, WebSocket reconnect, clipboard, adaptive quality, monitor switching, privacy curtain, watchdog input lock, confirmed host actions, mobile shortcuts, touch modes and multi-chunk SHA-256-verified file transfer.");
} finally {
  if(browser)await browser.close();
  fs.rmSync(transferPath,{force:true});
  await new Promise(resolve=>server.close(resolve));
}
