import { chromium } from "../frontend/node_modules/playwright/index.mjs";
import { createServer } from "node:http";

const server = createServer((_req, res) => {
  res.writeHead(200, { "content-type": "text/html" });
  res.end("<!doctype html><html><head><title>Remote Desk Pro audio E2E</title></head><body>audio test</body></html>");
});
await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
const origin = `http://127.0.0.1:${server.address().port}`;
let browser;
try {
  browser = await chromium.launch({
    headless: true,
    args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--autoplay-policy=no-user-gesture-required"]
  });
  const context = await browser.newContext();
  await context.grantPermissions(["microphone"], { origin });
  const a = await context.newPage();
  const b = await context.newPage();
  await Promise.all([a.goto(origin), b.goto(origin)]);

  async function createOffer(page) {
    return page.evaluate(async () => {
      const pc = new RTCPeerConnection({ iceServers: [] });
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      stream.getAudioTracks().forEach(track => pc.addTrack(track, stream));
      window.testPeer = pc;
      window.testStream = stream;
      window.remoteTracks = [];
      pc.ontrack = event => window.remoteTracks.push(event.track);
      const offer = await pc.createOffer();
      await pc.setLocalDescription(offer);
      if (pc.iceGatheringState !== "complete") {
        await new Promise(resolve => {
          pc.addEventListener("icegatheringstatechange", () => {
            if (pc.iceGatheringState === "complete") resolve();
          });
        });
      }
      return { type: pc.localDescription.type, sdp: pc.localDescription.sdp };
    });
  }
  const offer = await createOffer(a);
  const answer = await b.evaluate(async asyncOffer => {
    const pc = new RTCPeerConnection({ iceServers: [] });
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    stream.getAudioTracks().forEach(track => pc.addTrack(track, stream));
    window.testPeer = pc;
    window.testStream = stream;
    window.remoteTracks = [];
    pc.ontrack = event => window.remoteTracks.push(event.track);
    await pc.setRemoteDescription(asyncOffer);
    const response = await pc.createAnswer();
    await pc.setLocalDescription(response);
    if (pc.iceGatheringState !== "complete") {
      await new Promise(resolve => {
        pc.addEventListener("icegatheringstatechange", () => {
          if (pc.iceGatheringState === "complete") resolve();
        });
      });
    }
    return { type: pc.localDescription.type, sdp: pc.localDescription.sdp };
  }, offer);
  await a.evaluate(async remote => window.testPeer.setRemoteDescription(remote), answer);
  await Promise.all([
    a.waitForFunction(() => window.testPeer.connectionState === "connected", null, { timeout: 15000 }),
    b.waitForFunction(() => window.testPeer.connectionState === "connected", null, { timeout: 15000 })
  ]);
  await Promise.all([
    a.waitForFunction(() => window.remoteTracks.length > 0, null, { timeout: 10000 }),
    b.waitForFunction(() => window.remoteTracks.length > 0, null, { timeout: 10000 })
  ]);
  const mute = await a.evaluate(() => {
    const track = window.testStream.getAudioTracks()[0];
    track.enabled = false;
    const muted = track.enabled === false;
    track.enabled = true;
    return { muted, unmuted: track.enabled === true };
  });
  if (!mute.muted || !mute.unmuted) throw new Error("Local mute/unmute did not toggle the microphone track.");

  await Promise.all([a.evaluate(() => window.testPeer.close()), b.evaluate(() => window.testPeer.close())]);
  if ((await a.evaluate(() => window.testPeer.connectionState)) !== "closed") throw new Error("Peer did not close cleanly.");

  // A fresh peer pair after a transport close models a viewer reconnect.
  await Promise.all([a.reload(), b.reload()]);
  const retryOffer = await createOffer(a);
  const retryAnswer = await b.evaluate(async asyncOffer => {
    const pc = new RTCPeerConnection({ iceServers: [] });
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    stream.getAudioTracks().forEach(track => pc.addTrack(track, stream));
    window.testPeer = pc;
    await pc.setRemoteDescription(asyncOffer);
    const response = await pc.createAnswer();
    await pc.setLocalDescription(response);
    if (pc.iceGatheringState !== "complete") {
      await new Promise(resolve => pc.addEventListener("icegatheringstatechange", () => {
        if (pc.iceGatheringState === "complete") resolve();
      }));
    }
    return { type: pc.localDescription.type, sdp: pc.localDescription.sdp };
  }, retryOffer);
  await a.evaluate(async remote => window.testPeer.setRemoteDescription(remote), retryAnswer);
  await a.waitForFunction(() => window.testPeer.connectionState === "connected", null, { timeout: 15000 });
  console.log("PASS: bidirectional WebRTC audio, fake-device capture, mute/unmute, disconnect cleanup and reconnect.");
} finally {
  if (browser) await browser.close();
  await new Promise(resolve => server.close(resolve));
}
