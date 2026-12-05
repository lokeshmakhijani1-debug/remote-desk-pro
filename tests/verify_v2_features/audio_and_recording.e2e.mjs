import assert from "node:assert/strict";
import { chromium } from "../../frontend/node_modules/playwright/index.mjs";
import { resolve } from "node:path";

const baseURL = process.env.APP_BASE_URL || "http://127.0.0.1:5173";
const audioPath = resolve(process.env.AUDIO_FIXTURE || "artifacts/v2-audio/fake-microphone.wav");
const errors = [];
const api = async (path, options = {}) => {
  const response = await fetch(new URL(path, baseURL), {
    ...options,
    headers: { "content-type": "application/json", ...(options.headers || {}) }
  });
  const body = await response.json().catch(() => ({}));
  assert.ok(response.ok, (options.method || "GET") + " " + path + ": HTTP " + response.status + " " + JSON.stringify(body));
  return body;
};
const unique = "v2-e2e-" + Date.now() + "-" + Math.random().toString(16).slice(2) + "@example.com";
const password = "V2-Audio-Workflow-Test-Password-2026!";
let auth;
if (process.env.RDP_TEST_EMAIL && process.env.RDP_TEST_PASSWORD) {
  auth = await api("/api/auth/login", { method: "POST", body: JSON.stringify({
    email: process.env.RDP_TEST_EMAIL, password: process.env.RDP_TEST_PASSWORD
  }) });
} else {
  assert.ok(baseURL.includes("127.0.0.1") || baseURL.includes("localhost"),
    "For staging configure RDP_TEST_EMAIL and RDP_TEST_PASSWORD; otherwise use the isolated local stack.");
  auth = await api("/api/auth/register", { method: "POST", body: JSON.stringify({ email: unique, password }) });
}
const token = auth.access_token;
const pair = await api("/api/devices/pair", {
  method: "POST", headers: { authorization: "Bearer " + token },
  body: JSON.stringify({ name: "V2 headless host peer" })
});
const wsURL = new URL("/ws/host/" + pair.device_id, baseURL);
wsURL.protocol = wsURL.protocol === "https:" ? "wss:" : "ws:";

const browser = await chromium.launch({ headless: true, args: [
  "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
  "--use-file-for-fake-audio-capture=" + audioPath, "--autoplay-policy=no-user-gesture-required"
]});
let viewerContext, hostContext;
try {
  viewerContext = await browser.newContext({ permissions: ["microphone"] });
  hostContext = await browser.newContext({ permissions: ["microphone"] });
  const viewer = await viewerContext.newPage();
  const host = await hostContext.newPage();
  for (const page of [viewer, host]) {
    page.on("pageerror", error => errors.push("pageerror: " + error.message));
    page.on("console", message => { if (message.type() === "error") errors.push("console: " + message.text()); });
    page.on("websocket", socket => socket.on("socketerror", error => errors.push("websocket: " + socket.url() + " " + error)));
  }
  await viewer.addInitScript(value => {
    localStorage.setItem("rdp-token", value);
    const NativePeer = window.RTCPeerConnection; window.__rdpPeers = [];
    function TrackedPeer(...args) { const peer = new NativePeer(...args); window.__rdpPeers.push(peer); return peer; }
    TrackedPeer.prototype = NativePeer.prototype; Object.setPrototypeOf(TrackedPeer, NativePeer);
    window.RTCPeerConnection = TrackedPeer;
  }, token);
  await Promise.all([viewer.goto(baseURL), host.goto(baseURL)]);
  await host.setContent("<!doctype html><title>V2 host peer harness</title><body>Host peer connected</body>");

  await host.evaluate(async ({ wsURL, secret }) => {
    const state = window.__hostState = {
      socket: null, pc: null, stream: null, pendingIce: [], controlEvents: [],
      signalsReceived: [], signalsSent: [], replay: null, audioClosed: false, recording: false,
      localTrackIds: [], remoteTrackIds: []
    };
    const ws = new WebSocket(wsURL); state.socket = ws;
    const send = value => {
      if (value.type && value.type.startsWith("audio_call_")) state.signalsSent.push(value.type);
      if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(value));
    };
    const closeCall = () => {
      state.stream?.getTracks().forEach(track => track.stop());
      state.stream = null;
      if (state.pc) state.pc.close();
      state.pc = null; state.audioClosed = true;
    };
    ws.onopen = () => send({ type: "auth", secret });
    ws.onmessage = async event => {
      const message = JSON.parse(event.data);
      if (message.type && message.type.startsWith("audio_call_")) state.signalsReceived.push(message.type);
      if (message.type === "connected") state.connected = true;
      if (message.type === "viewer_joined") send({ type: "host_approved" });
      if (message.type === "audio_call_offer") {
        try {
          const pc = new RTCPeerConnection({ iceServers: [] }); state.pc = pc;
          const stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
          state.stream = stream;
          state.localTrackIds = stream.getAudioTracks().map(track => track.id);
          pc.ontrack = event => { state.remoteTrackIds.push(...(event.streams?.[0]?.getAudioTracks() || [event.track]).map(track => track.id)); };
          for (const track of stream.getAudioTracks()) pc.addTrack(track, stream);
          pc.onicecandidate = e => { if (e.candidate) send({ type: "audio_call_ice", candidate: e.candidate }); };
          await pc.setRemoteDescription(message.sdp);
          const answer = await pc.createAnswer();
          await pc.setLocalDescription(answer);
          send({ type: "audio_call_answer", sdp: pc.localDescription });
          for (const candidate of state.pendingIce.splice(0)) await pc.addIceCandidate(candidate);
        } catch (error) { state.audioError = String(error); send({ type: "audio_call_error", detail: String(error) }); }
      }
      if (message.type === "audio_call_ice" && message.candidate) {
        if (state.pc?.remoteDescription) await state.pc.addIceCandidate(message.candidate);
        else state.pendingIce.push(message.candidate);
      }
      if (message.type === "audio_call_hangup") closeCall();
      if (message.type === "recording_control") {
        state.recording = message.action === "start";
        send({ type: "recording_status", active: state.recording, reason: null });
      }
      if (message.type === "control") state.controlEvents.push(message);
      if (message.type === "recording_list") send({ type: "recording_list_result", recordings: [{
        filename: "session_v2_headless_20261205_120000.mp4", size_bytes: 4096,
        modified_at: Math.floor(Date.now() / 1000), sha256: "a".repeat(64), has_workflow_events: true
      }]});
      if (message.type === "recording_convert_workflow") {
        const controls = state.controlEvents.filter(item => ["mouse_down", "key_down", "key_up"].includes(item.event));
        const steps = controls.map((item, index) => ({
          action: item.event, delay_ms: index ? 20 : 0,
          ...(item.event === "mouse_down" ? { x: item.x, y: item.y, coordinate_mode: "screen", button: "left" } : { key: String(item.key).toLowerCase() })
        }));
        state.convertedSteps = steps;
        const workflow = {
          schema_version: 1, coordinate_space: "normalized_0_to_1",
          name: "Headless control recording", tags: ["recording-conversion"], notes: "",
          steps, source_recording: { filename: message.filename, sha256: "a".repeat(64) },
          privacy: { typed_text_recorded: false, clipboard_recorded: false, local_only: true }
        };
        const raw = JSON.stringify(workflow), exportId = "0123456789abcdef01234567";
        send({ type: "workflow_export_start", export_id: exportId,
          filename: "workflow_20261205T120000000000Z.json", total_bytes: new TextEncoder().encode(raw).length });
        for (let i = 0; i < raw.length; i += 8000)
          send({ type: "workflow_export_chunk", export_id: exportId, data: raw.slice(i, i + 8000) });
        send({ type: "workflow_export_end", export_id: exportId });
      }
      if (message.type === "workflow_run") {
        state.replay = { workflow_id: message.workflow_id, steps: message.workflow.steps };
        send({ type: "workflow_replay_status", detail:
          "Workflow replayed: " + message.workflow.steps.length + "/" + message.workflow.steps.length + " steps." });
      }
    };
    ws.onerror = () => { state.socketError = true; };
  }, { wsURL: wsURL.toString(), secret: pair.agent_secret });

  await viewer.getByLabel("Partner ID").fill(pair.device_id);
  await viewer.getByLabel("Dynamic password or Trusted PIN").fill(pair.dynamic_password);
  await viewer.getByRole("button", { name: "Connect", exact: true }).click();
  await viewer.getByRole("status").filter({ hasText: "Connected (Live)" }).waitFor({ timeout: 30000 });

  // Feature A: real Audio Call UI -> authenticated WebSocket relay -> host WebRTC peer.
  await viewer.getByRole("button", { name: "Audio Call", exact: true }).click();
  await host.waitForFunction(() => window.__hostState?.pc?.connectionState === "connected", null, { timeout: 30000 });
  await host.waitForFunction(() => window.__hostState.signalsReceived.includes("audio_call_offer")
    && window.__hostState.signalsSent.includes("audio_call_answer"), null, { timeout: 10000 });
  await viewer.waitForTimeout(2500);
  const signalTrace = await host.evaluate(() => ({
    received: window.__hostState.signalsReceived, sent: window.__hostState.signalsSent
  }));
  assert.ok(signalTrace.received.includes("audio_call_offer"), "Host did not receive the WebRTC offer");
  assert.ok(signalTrace.sent.includes("audio_call_answer"), "Host did not send the WebRTC answer");
  assert.ok(signalTrace.received.includes("audio_call_ice") || signalTrace.sent.includes("audio_call_ice"),
    "No ICE candidates were exchanged through the authenticated signaling relay");
  const hostStats = await host.evaluate(async () => {
    const stats = await window.__hostState.pc.getStats();
    const rows = [...stats.values()];
    return {
      ice: window.__hostState.pc.iceConnectionState,
      state: window.__hostState.pc.connectionState,
      sent: Math.max(0, ...rows.filter(x => x.type === "outbound-rtp" && x.kind === "audio").map(x => x.bytesSent || 0)),
      received: Math.max(0, ...rows.filter(x => x.type === "inbound-rtp" && x.kind === "audio").map(x => x.bytesReceived || 0))
    };
  });
  assert.ok(["connected", "completed"].includes(hostStats.ice), "Host ICE state: " + hostStats.ice);
  assert.ok(hostStats.sent > 0 && hostStats.received > 0, "Host audio RTP counters were zero: " + JSON.stringify(hostStats));
  const viewerStats = await viewer.evaluate(async () => {
    const pc = window.__rdpPeers?.[0]; if (!pc) throw new Error("Viewer WebRTC peer was not created");
    const rows = [...(await pc.getStats()).values()];
    const localIds = pc.getSenders().map(sender => sender.track?.id).filter(Boolean);
    const remoteIds = pc.getReceivers().map(receiver => receiver.track?.id).filter(Boolean);
    const playableTrackIds = [...document.querySelectorAll("audio")].flatMap(audio => audio.srcObject?.getTracks?.().map(track => track.id) || []);
    return {ice:pc.iceConnectionState,
      sent:Math.max(0,...rows.filter(x=>x.type==="outbound-rtp"&&(x.kind==="audio"||x.mediaType==="audio")).map(x=>x.bytesSent||0)),
      received:Math.max(0,...rows.filter(x=>x.type==="inbound-rtp"&&(x.kind==="audio"||x.mediaType==="audio")).map(x=>x.bytesReceived||0)),
      localIds,remoteIds,playableTrackIds};
  });
  assert.ok(viewerStats.sent>0&&viewerStats.received>0,"Viewer must transmit and receive audio RTP: "+JSON.stringify(viewerStats));
  assert.ok(viewerStats.localIds.length>0&&viewerStats.remoteIds.length>0,"Both viewer audio directions must have tracks");
  assert.equal(viewerStats.localIds.some(id=>viewerStats.remoteIds.includes(id)),false,"Viewer local microphone track was reflected as remote audio");
  assert.equal(viewerStats.localIds.some(id=>viewerStats.playableTrackIds.includes(id)),false,"Viewer local microphone track was attached to a playable audio element");
  assert.ok(viewerStats.remoteIds.some(id=>viewerStats.playableTrackIds.includes(id)),"Only remote viewer audio should be playable");
  const hostTrackIds=await host.evaluate(()=>({local:window.__hostState.localTrackIds,remote:window.__hostState.remoteTrackIds}));
  assert.ok(hostTrackIds.local.length>0&&hostTrackIds.remote.length>0,"Host must capture and receive audio tracks");
  assert.equal(hostTrackIds.local.some(id=>hostTrackIds.remote.includes(id)),false,"Host local microphone track was reflected as remote audio");
  await viewer.getByRole("button", { name: "End Call", exact: true }).click();
  await host.waitForFunction(() => window.__hostState.audioClosed === true, null, { timeout: 15000 });
  assert.equal(await host.evaluate(() => window.__hostState.pc), null);
  await viewer.getByText("Audio call ended.").waitFor({ timeout: 10000 });

  // Feature B: real recording UI and mouse/keyboard controls.
  await viewer.getByRole("button", { name: "Start Recording", exact: true }).click();
  await viewer.getByRole("button", { name: "Stop Recording", exact: true }).waitFor({ timeout: 10000 });
  await viewer.getByRole("button", { name: "Control", exact: true }).click();
  const canvas = viewer.locator("canvas").last();
  const bounds = await canvas.boundingBox();
  assert.ok(bounds && bounds.width > 20 && bounds.height > 20, "Remote control canvas was not rendered");
  await viewer.mouse.move(bounds.x + bounds.width * 0.3, bounds.y + bounds.height * 0.4);
  await viewer.mouse.down(); await viewer.mouse.up();
  await canvas.focus();
  await viewer.keyboard.press("Enter");
  await viewer.getByRole("button", { name: "Stop Recording", exact: true }).click();
  await viewer.getByRole("button", { name: "Start Recording", exact: true }).waitFor({ timeout: 10000 });
  await viewer.getByRole("button", { name: "Recordings", exact: true }).click();
  const convert = viewer.getByRole("button", { name: "Convert to Workflow", exact: true });
  await convert.waitFor({ timeout: 10000 });
  await convert.click();
  await viewer.getByText("Workflow saved successfully").waitFor({ timeout: 15000 });

  const captured = await host.evaluate(() => window.__hostState.controlEvents.map(x => x.event));
  assert.ok(captured.includes("mouse_move"), "Mouse move not relayed: " + captured);
  assert.ok(captured.includes("mouse_down"), "Mouse click not relayed: " + captured);
  assert.ok(captured.includes("key_down"), "Keyboard event not relayed: " + captured);
  const expectedSteps = await host.evaluate(() => window.__hostState.convertedSteps);
  assert.ok(expectedSteps.length >= 2, "Control-event recording converted to an empty workflow");

  await viewer.getByRole("button", { name: "Close recordings", exact: true }).click();
  await viewer.getByRole("button", { name: "Workflow History", exact: true }).click();
  await viewer.getByRole("button", { name: "Refresh workflow library", exact: true }).click();
  await viewer.getByText("Headless control recording", { exact: true }).waitFor({ timeout: 10000 });
  const play = viewer.getByRole("button", { name: "Play workflow", exact: true });
  await play.waitFor({ timeout: 5000 });
  await play.click();
  await host.waitForFunction(() => Boolean(window.__hostState.replay), null, { timeout: 15000 });
  const replay = await host.evaluate(() => window.__hostState.replay);
  assert.deepEqual(replay.steps, expectedSteps, "Replay dispatch did not preserve exact saved step order");
  await viewer.getByText(new RegExp("Workflow replayed: " + expectedSteps.length + "/" + expectedSteps.length + " steps")).waitFor({ timeout: 10000 });
  assert.deepEqual(errors, [], "Browser/socket errors: " + errors.join(" | "));
  console.log(JSON.stringify({
    result: "PASS", featureA: { signaling: signalTrace, ice: hostStats.ice, bytesSent: hostStats.sent, bytesReceived: hostStats.received },
    viewerAudio: { ice: viewerStats.ice, bytesSent: viewerStats.sent, bytesReceived: viewerStats.received },
    hostAudioTrackDirection: { localTrackCount: hostTrackIds.local.length, remoteTrackCount: hostTrackIds.remote.length },
    featureB: { controlEvents: captured, savedSteps: expectedSteps.length, replayedSteps: replay.steps.length }
  }));
} finally {
  await viewerContext?.close();
  await hostContext?.close();
  await browser.close();
}
