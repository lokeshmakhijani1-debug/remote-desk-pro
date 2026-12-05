import assert from "node:assert/strict";
import { chromium } from "../../frontend/node_modules/playwright/index.mjs";
import { resolve } from "node:path";

const baseURL=process.env.APP_BASE_URL||"http://127.0.0.1:5173";
const audioPath=resolve(process.env.AUDIO_FIXTURE||"artifacts/v2-audio/fake-microphone.wav");
const errors=[];
const api=async(path,options={})=>{
 const response=await fetch(new URL(path,baseURL),{...options,headers:{"content-type":"application/json",...(options.headers||{})}});
 const body=await response.json().catch(()=>({}));
 assert.ok(response.ok,(options.method||"GET")+" "+path+": HTTP "+response.status+" "+JSON.stringify(body));
 return body;
};
const unique="browser-host-"+Date.now()+"-"+Math.random().toString(16).slice(2)+"@example.com";
const password="Browser-Host-Test-Password-2026!";
const auth=process.env.RDP_TEST_EMAIL&&process.env.RDP_TEST_PASSWORD
 ?await api("/api/auth/login",{method:"POST",body:JSON.stringify({email:process.env.RDP_TEST_EMAIL,password:process.env.RDP_TEST_PASSWORD})})
 :await api("/api/auth/register",{method:"POST",body:JSON.stringify({email:unique,password})});
const token=auth.access_token;
const browser=await chromium.launch({headless:true,args:[
 "--use-fake-ui-for-media-stream","--use-fake-device-for-media-stream",
 "--use-file-for-fake-audio-capture="+audioPath,"--autoplay-policy=no-user-gesture-required"
]});
let hostContext,viewerContext;
try{
 hostContext=await browser.newContext({viewport:{width:390,height:844},isMobile:true,hasTouch:true,permissions:["microphone"]});
 viewerContext=await browser.newContext({viewport:{width:390,height:844},isMobile:true,hasTouch:true,permissions:["microphone"]});
 const host=await hostContext.newPage(),viewer=await viewerContext.newPage();
 for(const page of [host,viewer]){
  page.on("pageerror",error=>errors.push("pageerror: "+error.message));
  page.on("console",message=>{if(message.type()==="error")errors.push("console: "+message.text());});
  page.on("websocket",socket=>socket.on("socketerror",error=>errors.push("websocket: "+socket.url()+" "+error)));
  await page.addInitScript(value=>localStorage.setItem("rdp-token",value),token);
 }
 await host.goto(baseURL+"/host-simulator");
 await host.getByRole("button",{name:"Register Mobile Web Host",exact:true}).waitFor({timeout:20000});
 await host.getByRole("button",{name:"Register Mobile Web Host",exact:true}).click();
 await host.getByTestId("host-device-id").waitFor({timeout:20000});
 const deviceId=(await host.getByTestId("host-device-id").innerText()).trim();
 const dynamicPassword=(await host.getByTestId("host-device-password").innerText()).trim();
 await host.getByText(/Host online/).waitFor({timeout:20000});
 await host.getByRole("button",{name:"Enable Host Microphone",exact:true}).click();

 await viewer.goto(baseURL);
 await viewer.getByLabel("Partner ID").fill(deviceId);
 await viewer.getByLabel("Dynamic password or Trusted PIN").fill(dynamicPassword);
 await viewer.getByRole("button",{name:"Connect",exact:true}).click();
 await viewer.getByRole("status").filter({hasText:"Connected (Live)"}).waitFor({timeout:30000});
 await host.getByTestId("host-status").filter({hasText:"Phone 2 connected"}).waitFor({timeout:15000});

 // The Phone 1 canvas is streamed as JPEG binary frames over the existing host relay.
 const remoteCanvas=viewer.locator(".screen canvas").last();
 await viewer.waitForFunction(()=>{const canvas=document.querySelector(".screen canvas");return !!canvas&&canvas.width>=800&&canvas.height>=500;},null,{timeout:20000});

 // Existing V2 authenticated WebRTC offer/answer/ICE is exercised with the browser host peer.
 await viewer.getByRole("button",{name:"Audio Call",exact:true}).click();
 await host.getByTestId("host-event-log").getByText("bidirectional audio connected",{exact:true}).waitFor({timeout:30000});
 await viewer.getByRole("button",{name:"End Call",exact:true}).waitFor({timeout:20000});
 await viewer.getByRole("button",{name:"End Call",exact:true}).click();

 // Record sandbox actions; typed text in this isolated test target is included for visible replay.
 await viewer.getByRole("button",{name:"Start Recording",exact:true}).click();
 await viewer.getByRole("button",{name:"Stop Recording",exact:true}).waitFor({timeout:10000});
 await viewer.getByRole("button",{name:"Control",exact:true}).click();
 await viewer.getByLabel("Touch interaction mode").selectOption("direct");
 const point=async(x,y)=>{const bounds=await remoteCanvas.boundingBox();assert.ok(bounds&&bounds.width>100&&bounds.height>100,"Phone 2 did not receive the Phone 1 canvas stream");return {x:bounds.x+bounds.width*x,y:bounds.y+bounds.height*y};};
 const inputPoint=await point(.5,.46);
 await viewer.touchscreen.tap(inputPoint.x,inputPoint.y);
 const alphaPoint=await point(.26,.70);
 await viewer.touchscreen.tap(alphaPoint.x,alphaPoint.y);
 const betaPoint=await point(.68,.70);
 await viewer.touchscreen.tap(betaPoint.x,betaPoint.y);
 await host.waitForFunction(()=>Number(document.querySelector('[data-testid="alpha-count"]')?.textContent||0)>=1&&Number(document.querySelector('[data-testid="beta-count"]')?.textContent||0)>=1,null,{timeout:10000});
 await viewer.getByRole("button",{name:"Keyboard",exact:true}).click();
 await viewer.getByLabel("Remote keyboard input").fill("Hello from Phone 2");
 await host.getByTestId("sim-input").waitFor({timeout:10000});
 await host.waitForFunction(()=>document.querySelector('[data-testid="sim-input"]')?.value.includes("Hello from Phone 2"),null,{timeout:15000});
 await remoteCanvas.focus();
 await viewer.keyboard.press("Space");
 await host.waitForFunction(()=>document.querySelector('[data-testid="sim-input"]')?.value.endsWith(" "),null,{timeout:10000});

 await viewer.getByRole("button",{name:"Stop Recording",exact:true}).click();
 await viewer.getByRole("button",{name:"Start Recording",exact:true}).waitFor({timeout:10000});
 await viewer.getByRole("button",{name:"Recordings",exact:true}).click();
 await viewer.getByRole("button",{name:"Convert to Workflow",exact:true}).waitFor({timeout:10000});
 await viewer.getByRole("button",{name:"Convert to Workflow",exact:true}).click();
 await viewer.getByText("Workflow saved successfully",{exact:true}).waitFor({timeout:20000});
 await viewer.getByRole("button",{name:"Close recordings",exact:true}).click();
 await viewer.getByRole("button",{name:"Dismiss saved recording banner",exact:true}).click();
 await viewer.getByRole("button",{name:"Dismiss workflow success",exact:true}).click();
 const mobileWorkflowTab=viewer.getByRole("navigation",{name:"Mobile workspace navigation",exact:true}).getByRole("button",{name:"Workflow History",exact:true});
 await mobileWorkflowTab.waitFor({state:"visible",timeout:10000});
 await mobileWorkflowTab.scrollIntoViewIfNeeded();
 const workflowTabBox=await mobileWorkflowTab.boundingBox();
 assert.ok(workflowTabBox&&workflowTabBox.x>=0&&workflowTabBox.x+workflowTabBox.width<=390,"Workflow History tab is clipped outside the mobile viewport");
 await mobileWorkflowTab.click();
 await viewer.getByRole("heading",{name:"Local Workflow History",exact:true}).waitFor({timeout:10000});
 await viewer.getByRole("button",{name:"Refresh workflow library",exact:true}).click();
 await viewer.getByText("Mobile Browser Host workflow",{exact:true}).waitFor({timeout:15000});
 const play=viewer.getByRole("button",{name:"Play workflow",exact:true});
 await play.waitFor({timeout:10000});
 const before=Number(await host.getByTestId("alpha-count").innerText());
 const betaBefore=Number(await host.getByTestId("beta-count").innerText());
 const textBefore=await host.getByTestId("sim-input").inputValue();
 const textOccurrences=value=>(value.match(/Hello from Phone 2/g)||[]).length;
 const occurrencesBefore=textOccurrences(textBefore);
 const viewerFrameBefore=await remoteCanvas.evaluate(canvas=>{const data=canvas.getContext("2d").getImageData(70,250,Math.min(760,canvas.width-70),Math.min(230,canvas.height-250)).data;return data.reduce((sum,value)=>sum+value,0);});
 await play.click();
 await host.waitForFunction(value=>Number(document.querySelector('[data-testid="alpha-count"]')?.textContent||0)>value,before,{timeout:20000});
 await host.waitForFunction(value=>Number(document.querySelector('[data-testid="beta-count"]')?.textContent||0)>value,betaBefore,{timeout:20000});
 await host.waitForFunction(value=>{const text=document.querySelector('[data-testid="sim-input"]')?.value||"";return (text.match(/Hello from Phone 2/g)||[]).length>value;},occurrencesBefore,{timeout:20000});
 await viewer.getByText(/Browser Host replay complete:/).waitFor({timeout:15000});
 const finalState=await host.evaluate(()=>({
  text:document.querySelector('[data-testid="sim-input"]')?.value||"",
  alpha:Number(document.querySelector('[data-testid="alpha-count"]')?.textContent||0),
  beta:Number(document.querySelector('[data-testid="beta-count"]')?.textContent||0),
  cursor:document.querySelector('[data-testid="host-cursor"]')?.textContent||"",
  log:document.querySelector('[data-testid="host-event-log"]')?.innerText||""
 }));
 assert.ok(finalState.text.includes("Hello from Phone 2"),"Phone 1 did not receive live keyboard text");
 assert.ok(finalState.alpha>before,"Saved workflow did not visibly replay Action Alpha");
 assert.ok(finalState.beta>betaBefore,"Saved workflow did not visibly replay Action Beta");
 assert.ok(textOccurrences(finalState.text)>occurrencesBefore,"Saved workflow did not visibly replay keyboard text");
 assert.match(finalState.log,/replay · move/,"Saved workflow did not visibly replay mouse movement");
 await host.waitForTimeout(500);
 const viewerFrameAfter=await remoteCanvas.evaluate(canvas=>{const data=canvas.getContext("2d").getImageData(70,250,Math.min(760,canvas.width-70),Math.min(230,canvas.height-250)).data;return data.reduce((sum,value)=>sum+value,0);});
 assert.notEqual(viewerFrameAfter,viewerFrameBefore,"Updated simulator screen was not streamed back to Phone 2");
 assert.deepEqual(errors,[],"Browser errors: "+errors.join(" | "));
 console.log(JSON.stringify({result:"PASS",hostDevice:deviceId,viewports:{host:"390x844",viewer:"390x844"},liveText:"Hello from Phone 2",alphaClicks:finalState.alpha,betaClicks:finalState.beta,replayVisible:true,cursor:finalState.cursor,workflowKeyboardReplay:"text"}));
}finally{
 await hostContext?.close();await viewerContext?.close();await browser.close();
}
