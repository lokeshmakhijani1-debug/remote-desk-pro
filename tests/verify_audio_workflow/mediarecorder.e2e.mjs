import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { resolve } from "node:path";
const require = createRequire(resolve("frontend/package.json"));
const { chromium } = require("playwright");
const baseUrl = process.env.APP_BASE_URL;
const audioPath = resolve(process.env.AUDIO_FIXTURE || "artifacts/audio/workflow_instruction.wav");
const startLabel = process.env.VOICE_RECORD_START_LABEL || "Start Voice Recording";
const stopLabel = process.env.VOICE_RECORD_STOP_LABEL || "Stop Recording";
const uploadPath = process.env.VOICE_AUDIO_UPLOAD_PATH || "/api/voice/transcribe";
assert.ok(baseUrl, "APP_BASE_URL is required");
assert.ok(process.env.VOICE_TEST_EMAIL && process.env.VOICE_TEST_PASSWORD, "VOICE_TEST_EMAIL and VOICE_TEST_PASSWORD are required");
const browser = await chromium.launch({headless:true,args:[
 "--use-fake-ui-for-media-stream","--use-fake-device-for-media-stream",
 `--use-file-for-fake-audio-capture=${audioPath}`,"--autoplay-policy=no-user-gesture-required"
]});
try {
 const context = await browser.newContext({permissions:["microphone"]});
 const page = await context.newPage();
 const uploads=[];
 page.on("request", request => {
  if(request.url().includes(uploadPath) && request.method()==="POST") {
   const body=request.postDataBuffer();
   uploads.push({size:body?.length||0,mime:request.headers()["content-type"]||"",body});
  }
 });
 await page.goto(baseUrl,{waitUntil:"domcontentloaded",timeout:60000});
 const email=page.locator('input[type="email"]').first();
 if(await email.isVisible().catch(()=>false)) {
  await email.fill(process.env.VOICE_TEST_EMAIL);
  await page.locator('input[type="password"]').first().fill(process.env.VOICE_TEST_PASSWORD);
  await page.getByRole("button",{name:/sign in|log in/i}).click();
  await page.waitForTimeout(1500);
 }
 const start=page.getByRole("button",{name:startLabel,exact:true});
 assert.ok(await start.count(),`Recording UI button missing: ${startLabel}. Current app may not implement MediaRecorder voice capture.`);
 await start.click();
 await page.waitForTimeout(4000);
 const stop=page.getByRole("button",{name:stopLabel,exact:true});
 assert.ok(await stop.count(),`Recording stop button missing: ${stopLabel}`);
 const uploadRequest=page.waitForRequest(request=>request.url().includes(uploadPath)&&request.method()==="POST",{timeout:15000}).catch(()=>null);
 await stop.click();
 await uploadRequest;
 await page.waitForTimeout(250);
 assert.ok(uploads.length>0,`No audio upload observed at ${uploadPath}`);
 const upload=uploads.at(-1);
 assert.ok(upload.size>5000,`Audio upload too small: ${upload.size} bytes`);
 assert.match(upload.mime,/audio\/(wav|webm|ogg|mpeg)|multipart\/form-data/i,`Invalid audio MIME header: ${upload.mime}`);
 if(upload.mime.includes("multipart/form-data")) {
  const bodyText=upload.body.toString("latin1");
  assert.ok(["audio/wav","audio/webm","audio/ogg","audio/mpeg"].some(type=>bodyText.includes("Content-Type: "+type)),"Multipart body must include a valid audio file MIME header");
 }
 if(/audio\/wav/i.test(upload.mime)) {
  assert.equal(upload.body.subarray(0,4).toString("ascii"),"RIFF");
  assert.equal(upload.body.subarray(8,12).toString("ascii"),"WAVE");
 }
 console.log(JSON.stringify({result:"PASS",bytes:upload.size,mime:upload.mime}));
 await context.close();
} finally { await browser.close(); }
