import {useCallback,useEffect,useRef,useState} from "react";
import {request,wsUrl,type User} from "./api";

type Pair={device_id:string;agent_secret:string;dynamic_password:string;password_expires_at:string};
type Auth={access_token:string;user:User};
type Step=Record<string,unknown>&{action:string;delay_ms?:number};
const SAFE_KEYS=new Set(["ctrl","alt","shift","win","enter","tab","esc","backspace","delete","up","down","left","right","home","end","pageup","pagedown","space"]);
const clamp=(value:number)=>Math.max(0,Math.min(1,value));
const wait=(ms:number)=>new Promise(resolve=>window.setTimeout(resolve,ms));

export default function BrowserHostSimulator(){
 const [token,setToken]=useState(localStorage.getItem("rdp-token")||"");
 const [user,setUser]=useState<User|null>(null),[email,setEmail]=useState(""),[password,setPassword]=useState("");
 const [register,setRegister]=useState(false),[deviceName,setDeviceName]=useState("Mobile Web Host");
 const [pair,setPair]=useState<Pair|null>(null),[status,setStatus]=useState("Sign in to register this phone as a host");
 const [error,setError]=useState(""),[approved,setApproved]=useState(false),[inputText,setInputText]=useState("");
 const [inputFocused,setInputFocused]=useState(false),[cursor,setCursor]=useState({x:.5,y:.2});
 const [clicks,setClicks]=useState([0,0]),[events,setEvents]=useState<string[]>([]);
 const [recording,setRecording]=useState(false),[recordingEvents,setRecordingEvents]=useState<any[]>([]);
 const [audioEnabled,setAudioEnabled]=useState(false),[audioActive,setAudioActive]=useState(false);
 const socket=useRef<WebSocket|null>(null),canvas=useRef<HTMLCanvasElement|null>(null);
 const pairRef=useRef<Pair|null>(null),approvedRef=useRef(false),recordingRef=useRef(false),recordingEventsRef=useRef<any[]>([]);
 const cursorRef=useRef(cursor),inputRef=useRef(inputText),focusedRef=useRef(false),clicksRef=useRef(clicks);
 const lastDown=useRef<{x:number;y:number}|null>(null),frameTimer=useRef<number|undefined>(undefined),heartbeatTimer=useRef<number|undefined>(undefined);
 const audioStream=useRef<MediaStream|null>(null),pc=useRef<RTCPeerConnection|null>(null),remoteAudio=useRef<HTMLAudioElement|null>(null),pendingIce=useRef<RTCIceCandidateInit[]>([]),iceServers=useRef<RTCIceServer[]>([]),reconnectTimer=useRef<number|undefined>(undefined),manualDisconnect=useRef(false);
 const pushEvent=useCallback((label:string)=>setEvents(current=>[label,...current].slice(0,6)),[]);
 useEffect(()=>{pairRef.current=pair;},[pair]);
 useEffect(()=>{approvedRef.current=approved;},[approved]);
 useEffect(()=>{recordingRef.current=recording;},[recording]);
 useEffect(()=>{recordingEventsRef.current=recordingEvents;},[recordingEvents]);
 useEffect(()=>{cursorRef.current=cursor;},[cursor]);
 useEffect(()=>{inputRef.current=inputText;},[inputText]);
 useEffect(()=>{focusedRef.current=inputFocused;},[inputFocused]);
 useEffect(()=>{clicksRef.current=clicks;},[clicks]);

 useEffect(()=>{if(!token)return;let alive=true;void request<User>("/api/me",token).then(value=>{if(alive)setUser(value);}).catch(()=>{localStorage.removeItem("rdp-token");setToken("");setUser(null);});return()=>{alive=false;};},[token]);
 async function authenticate(){
  setError("");
  try{const result=await request<Auth>(register?"/api/auth/register":"/api/auth/login",undefined,{email,password});localStorage.setItem("rdp-token",result.access_token);setToken(result.access_token);setUser(result.user);}
  catch(reason){setError(reason instanceof Error?reason.message:"Authentication failed");}
 }
 function send(message:Record<string,unknown>){
  const ws=socket.current;if(ws?.readyState===WebSocket.OPEN)ws.send(JSON.stringify(message));
 }
 function captureEvent(message:any){
  if(recordingRef.current){const next=[...recordingEventsRef.current,message].slice(-1000);recordingEventsRef.current=next;setRecordingEvents(next);}
 }
 function appendText(value:string,recordText=true){
  if(!value)return;
  setInputText(current=>(current+value).slice(0,2000));setInputFocused(true);
  if(recordText)captureEvent({event:"text",text:value.slice(0,512)});
  pushEvent("keyboard text · "+value.slice(0,32));
 }
 function applyKey(keyValue:string){
  const key=String(keyValue||"").toLowerCase();
  if(key==="space"){appendText(" ",false);return;}
  if(key==="backspace"||key==="delete"){setInputText(current=>current.slice(0,-1));setInputFocused(true);pushEvent("keyboard · "+key);return;}
  if(key==="enter"){pushEvent("keyboard · enter");return;}
  if(key==="tab"){setInputFocused(true);pushEvent("keyboard · tab");}
 }
 function applyClick(x:number,y:number){
  if(y>=.37&&y<=.54&&x>=.07&&x<=.93){setInputFocused(true);pushEvent("input focused");return;}
  if(y>=.62&&y<=.79&&x>=.08&&x<=.45){setClicks(current=>[current[0]+1,current[1]]);pushEvent("Action Alpha clicked");return;}
  if(y>=.62&&y<=.79&&x>=.51&&x<=.9){setClicks(current=>[current[0],current[1]+1]);pushEvent("Action Beta clicked");return;}
  setInputFocused(false);
 }
 function handleControl(message:any){
  const kind=String(message.event||"");
  if(kind==="mouse_move"){const point={x:clamp(Number(message.x)||0),y:clamp(Number(message.y)||0)};setCursor(point);pushEvent("mouse move · "+point.x.toFixed(2)+", "+point.y.toFixed(2));captureEvent({event:kind,...point});return;}
  if(kind==="mouse_down"){const point={x:clamp(Number(message.x??cursorRef.current.x)),y:clamp(Number(message.y??cursorRef.current.y))};setCursor(point);lastDown.current=point;applyClick(point.x,point.y);captureEvent({event:kind,...point,button:message.button??0});pushEvent("mouse down");return;}
  if(kind==="mouse_up"){lastDown.current=null;captureEvent({event:kind,button:message.button??0});pushEvent("mouse up");return;}
  if(kind==="key_down"||kind==="key_up"){const key=String(message.key||"").toLowerCase();captureEvent({event:kind,key});if(kind==="key_down")applyKey(key);pushEvent(kind+" · "+key);return;}
  if(kind==="mouse_scroll"){captureEvent({event:kind,delta_x:message.deltaX||0,delta_y:message.deltaY||0});pushEvent("scroll event");}
 }
 function prepareRemoteAudioPlayback(){
  let element=remoteAudio.current;
  if(!element){element=document.createElement("audio");element.autoplay=true;element.playsInline=true;element.setAttribute("playsinline","");element.muted=true;element.volume=0;element.srcObject=new MediaStream();document.body.appendChild(element);remoteAudio.current=element;}
  void element.play().catch(()=>{});
 }
 async function enableMicrophone(){
  prepareRemoteAudioPlayback();
  try{audioStream.current=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true,noiseSuppression:true,autoGainControl:true},video:false});setAudioEnabled(true);setStatus("Host microphone enabled");}
  catch(reason){setError(reason instanceof Error?reason.message:"Microphone permission was denied");}
 }
 function closeAudio(){
  audioStream.current?.getTracks().forEach(track=>track.stop());audioStream.current=null;
  pc.current?.close();pc.current=null;pendingIce.current=[];if(remoteAudio.current){remoteAudio.current.srcObject=null;remoteAudio.current.remove();remoteAudio.current=null;}setAudioActive(false);setAudioEnabled(false);
 }
 async function acceptAudioOffer(sdp:RTCSessionDescriptionInit){
  try{
   if(!audioStream.current)audioStream.current=await navigator.mediaDevices.getUserMedia({audio:true,video:false});
   const peer=new RTCPeerConnection({iceServers:iceServers.current.length?iceServers.current:[{urls:"stun:stun.l.google.com:19302"}]});pc.current=peer;
   for(const track of audioStream.current.getAudioTracks())peer.addTrack(track,audioStream.current);
   peer.ontrack=event=>{const stream=event.streams?.[0];if(!stream)return;const element=remoteAudio.current||(()=>{const audio=document.createElement("audio");audio.autoplay=true;audio.playsInline=true;audio.setAttribute("playsinline","");document.body.appendChild(audio);remoteAudio.current=audio;return audio;})();element.srcObject=stream;element.muted=false;element.volume=1;void element.play().catch(()=>setError("Tap Enable Host Microphone to unlock remote audio playback"));};
   peer.onicecandidate=event=>{if(event.candidate)send({type:"audio_call_ice",candidate:event.candidate});};
   peer.onconnectionstatechange=()=>setAudioActive(peer.connectionState==="connected");
   await peer.setRemoteDescription(sdp);
   const answer=await peer.createAnswer();await peer.setLocalDescription(answer);
   send({type:"audio_call_answer",sdp:peer.localDescription});
   for(const candidate of pendingIce.current.splice(0))await peer.addIceCandidate(candidate);
   setAudioActive(true);pushEvent("bidirectional audio connected");
  }catch(reason){send({type:"audio_call_error",detail:reason instanceof Error?reason.message:"Host simulator audio unavailable"});setError(reason instanceof Error?reason.message:"Audio call failed");}
 }
 async function replayWorkflow(workflowId:number,workflow:any){
  const steps=Array.isArray(workflow?.steps)?workflow.steps as Step[]:[];
  let completed=0;
  for(const step of steps){
   await wait(Math.max(0,Math.min(3000,Number(step.delay_ms)||0)));
   if(step.action==="mouse_move"&&typeof step.x==="number"&&typeof step.y==="number"){
    const point={x:clamp(step.x),y:clamp(step.y)};setCursor(point);pushEvent("replay · move "+point.x.toFixed(2)+", "+point.y.toFixed(2));
   }else if(step.action==="mouse_down"&&typeof step.x==="number"&&typeof step.y==="number"){
    const point={x:clamp(step.x),y:clamp(step.y)};setCursor(point);applyClick(point.x,point.y);pushEvent("replay · click "+(completed+1));
   }else if(step.action==="text"&&typeof step.text==="string"){
    appendText(step.text,false);pushEvent("replay · text "+step.text.slice(0,24));
   }else if(step.action==="key_down"&&SAFE_KEYS.has(String(step.key||""))){
    applyKey(String(step.key));pushEvent("replay · key "+String(step.key));
   }else if(step.action==="key_up"){pushEvent("replay · key release "+String(step.key||""));}
   else if(step.action==="mouse_scroll"){pushEvent("replay · scroll");}
   completed++;
  }
  const detail="Browser Host replay complete: "+completed+"/"+steps.length+" steps.";
  send({type:"workflow_replay_status",detail,workflow_id:workflowId});
  pushEvent(detail);setStatus(detail);
 }
 async function exportWorkflow(filename:string){
  const source=recordingEventsRef.current;
  const steps:Step[]=[];
  for(const item of source){
   if(item.event==="mouse_move"&&typeof item.x==="number"&&typeof item.y==="number"){
    steps.push({action:"mouse_move",delay_ms:0,x:clamp(item.x),y:clamp(item.y)});
   }else if(item.event==="mouse_down"&&typeof item.x==="number"&&typeof item.y==="number"){
    steps.push({action:"mouse_down",delay_ms:0,x:clamp(item.x),y:clamp(item.y),coordinate_mode:"screen",button:"left"});
   }else if(item.event==="text"&&typeof item.text==="string"&&item.text.length>0){
    steps.push({action:"text",text:item.text.slice(0,512),delay_ms:0});
   }else if((item.event==="key_down"||item.event==="key_up")&&SAFE_KEYS.has(String(item.key||"").toLowerCase())){
    steps.push({action:item.event,key:String(item.key).toLowerCase(),delay_ms:0});
   }else if(item.event==="mouse_scroll"){
    steps.push({action:"mouse_scroll",delta_x:Number(item.delta_x)||0,delta_y:Number(item.delta_y)||0,delay_ms:0});
   }
  }
  if(!steps.length){send({type:"workflow_convert_error",detail:"No replay-safe pointer or keyboard actions were recorded."});return;}
  const workflow={schema_version:1,coordinate_space:"normalized_0_to_1",name:"Mobile Browser Host workflow",tags:["browser-host","control-events"],notes:"Generated by the isolated Browser Host Simulator. Text entered in this test sandbox is included so it can be replayed; clipboard data and credentials are not captured.",steps,privacy:{typed_text_recorded:steps.some(step=>step.action==="text"),clipboard_recorded:false,local_only:true}};
  const raw=JSON.stringify(workflow),bytes=new TextEncoder().encode(raw),exportId=crypto.randomUUID().replace(/-/g,"").slice(0,24);
  send({type:"workflow_export_start",export_id:exportId,filename:"workflow_"+new Date().toISOString().replace(/[-:.]/g,"").replace("T","T").replace("Z","Z")+".json",total_bytes:bytes.length});
  for(let offset=0;offset<raw.length;offset+=12000)send({type:"workflow_export_chunk",export_id:exportId,data:raw.slice(offset,offset+12000)});
  send({type:"workflow_export_end",export_id:exportId});
  pushEvent("workflow exported · "+steps.length+" safe steps");
 }
 function onHostMessage(message:any){
  if(message.type==="connected"){iceServers.current=Array.isArray(message.ice_servers)?message.ice_servers.filter((item:any)=>item&&typeof item.urls==="string") as RTCIceServer[]:[];setStatus("Host online · waiting for Phone 2");send({type:"host_heartbeat"});return;}
  if(message.type==="viewer_joined"){setApproved(true);approvedRef.current=true;send({type:"host_approved"});setStatus("Phone 2 connected · host approved");pushEvent("viewer approved");return;}
  if(message.type==="viewer_left"){setApproved(false);approvedRef.current=false;setStatus("Host online · waiting for Phone 2");pushEvent("viewer disconnected");return;}
  if(message.type==="control"){handleControl(message);return;}
  if(message.type==="text"){if(typeof message.text==="string")appendText(message.text);else if(message.key)applyKey(message.key);return;}
  if(message.type==="recording_control"){
   const active=message.action==="start";setRecording(active);recordingRef.current=active;
   if(active){setRecordingEvents([]);recordingEventsRef.current=[];pushEvent("recording started");}
   else pushEvent("recording stopped");
   send({type:"recording_status",active,reason:null,detail:active?"Browser Host sandbox recording started":"Browser Host sandbox recording stopped"});return;
  }
  if(message.type==="recording_list"){send({type:"recording_list_result",recordings:[{filename:"session_browser_host_simulator.mp4",size_bytes:1,modified_at:Math.floor(Date.now()/1000),sha256:"0".repeat(64),has_workflow_events:recordingEventsRef.current.length>0}]});return;}
  if(message.type==="recording_convert_workflow"){void exportWorkflow(String(message.filename||"session_browser_host_simulator.mp4"));return;}
  if(message.type==="workflow_run"){void replayWorkflow(Number(message.workflow_id)||0,message.workflow);return;}
  if(message.type==="audio_call_offer"&&message.sdp){void acceptAudioOffer(message.sdp);return;}
  if(message.type==="audio_call_ice"&&message.candidate){
   if(pc.current?.remoteDescription)void pc.current.addIceCandidate(message.candidate).catch(()=>{});
   else pendingIce.current.push(message.candidate);return;
  }
  if(message.type==="audio_call_hangup"){closeAudio();return;}
  if(message.type==="audio_call_host_mute"){audioStream.current?.getAudioTracks().forEach(track=>{track.enabled=!Boolean(message.muted);});return;}
 }
 function connectHost(value:Pair){
  manualDisconnect.current=false;
  if(heartbeatTimer.current)window.clearInterval(heartbeatTimer.current);
  const url=wsUrl("/ws/host/"+value.device_id),ws=new WebSocket(url);socket.current=ws;
  ws.onopen=()=>ws.send(JSON.stringify({type:"auth",secret:value.agent_secret}));
  ws.onmessage=event=>{
   if(typeof event.data!=="string")return;
   try{onHostMessage(JSON.parse(event.data));}catch(reason){console.error("Browser Host simulator message failed",reason);}
  };
  ws.onerror=()=>setStatus("Host WebSocket transport error");
  ws.onclose=()=>{setApproved(false);approvedRef.current=false;if(heartbeatTimer.current)window.clearInterval(heartbeatTimer.current);if(socket.current===ws)socket.current=null;if(!manualDisconnect.current&&pairRef.current?.device_id===value.device_id){setStatus("Host connection interrupted · reconnecting");if(reconnectTimer.current)window.clearTimeout(reconnectTimer.current);reconnectTimer.current=window.setTimeout(()=>connectHost(value),2000);}else setStatus("Host disconnected");};
  heartbeatTimer.current=window.setInterval(()=>{if(ws.readyState===WebSocket.OPEN)ws.send(JSON.stringify({type:"host_heartbeat"}));},15000);
 }
 async function registerHost(){
  if(!token)return;
  setError("");
  try{
   const value=await request<Pair>("/api/devices/pair",token,{name:deviceName.trim()||"Mobile Web Host"});
   setPair(value);pairRef.current=value;setStatus("Registering host WebSocket…");connectHost(value);
  }catch(reason){setError(reason instanceof Error?reason.message:"Could not register this phone as a host");}
 }
 function logout(){manualDisconnect.current=true;if(reconnectTimer.current)window.clearTimeout(reconnectTimer.current);socket.current?.close(1000,"Host simulator logout");socket.current=null;closeAudio();localStorage.removeItem("rdp-token");setToken("");setUser(null);setPair(null);setApproved(false);}
 const draw=useCallback(()=>{
  const target=canvas.current;if(!target)return;
  const ctx=target.getContext("2d");if(!ctx)return;
  const w=900,h=620;target.width=w;target.height=h;
  const gradient=ctx.createLinearGradient(0,0,w,h);gradient.addColorStop(0,"#10243a");gradient.addColorStop(1,"#173b4a");
  ctx.fillStyle=gradient;ctx.fillRect(0,0,w,h);
  ctx.fillStyle="#9ce8ce";ctx.font="700 27px system-ui";ctx.fillText("Browser Host Simulator",54,66);
  ctx.fillStyle="#c1d2df";ctx.font="16px system-ui";ctx.fillText(approved?"Phone 2 is connected · live control enabled":"Waiting for Phone 2 to connect",54,100);
  ctx.fillStyle="#1c3148";ctx.fillRect(54,138,792,64);ctx.fillStyle="#d6e4ef";ctx.font="15px system-ui";ctx.fillText("SANDBOX WORKSPACE",76,178);
  ctx.fillStyle="#dbe8f2";ctx.font="600 17px system-ui";ctx.fillText("Test input · remote keyboard target",78,238);
  ctx.fillStyle=inputFocused?"#f1fff9":"#ffffff";ctx.fillRect(72,256,756,70);ctx.strokeStyle=inputFocused?"#53d6ad":"#b9c8d6";ctx.lineWidth=3;ctx.strokeRect(72,256,756,70);
  ctx.fillStyle="#17243a";ctx.font="20px system-ui";const visible=inputText.length>54?"…"+inputText.slice(-54):inputText;ctx.fillText(visible||"Tap here and type from Phone 2",92,299);
  const buttons=[{x:82,label:"Action Alpha",count:clicks[0]},{x:470,label:"Action Beta",count:clicks[1]}];
  for(const button of buttons){ctx.fillStyle="#e3fff4";ctx.fillRect(button.x,388,330,86);ctx.fillStyle="#075f50";ctx.font="700 20px system-ui";ctx.fillText(button.label,button.x+20,423);ctx.fillStyle="#d1f4e7";ctx.fillRect(button.x+20,438,120,24);ctx.fillStyle="#075f50";ctx.font="700 14px system-ui";ctx.fillText("Clicks: "+button.count,button.x+28,456);}
  ctx.fillStyle="#c3d4df";ctx.font="600 14px system-ui";ctx.fillText("EVENT FEED",56,526);
  ctx.font="13px ui-monospace,monospace";events.slice(0,3).forEach((item,index)=>{ctx.fillStyle="#d6e4ef";ctx.fillText("› "+item.slice(0,88),58,552+index*20);});
  if(approved){const x=cursor.x*w,y=cursor.y*h;ctx.save();ctx.translate(x,y);ctx.fillStyle="#fff";ctx.strokeStyle="#071421";ctx.lineWidth=4;ctx.beginPath();ctx.moveTo(0,0);ctx.lineTo(0,28);ctx.lineTo(8,21);ctx.lineTo(15,34);ctx.lineTo(21,31);ctx.lineTo(14,18);ctx.lineTo(25,17);ctx.closePath();ctx.fill();ctx.stroke();ctx.restore();}
 },[approved,cursor,inputFocused,inputText,clicks,events]);
 useEffect(()=>{draw();},[draw]);
 useEffect(()=>{
  if(!pair)return;
  let busy=false;
  frameTimer.current=window.setInterval(()=>{
   const ws=socket.current,target=canvas.current;
   if(!approvedRef.current||!ws||ws.readyState!==WebSocket.OPEN||ws.bufferedAmount>500000||!target||busy)return;
   busy=true;
   target.toBlob(blob=>{if(blob&&ws.readyState===WebSocket.OPEN&&approvedRef.current){void blob.arrayBuffer().then(buffer=>{if(ws.readyState===WebSocket.OPEN&&ws.bufferedAmount<500000)ws.send(buffer);}).finally(()=>{busy=false;});}else busy=false;},"image/jpeg",.72);
  },180);
  return()=>{if(frameTimer.current)window.clearInterval(frameTimer.current);frameTimer.current=undefined;};
 },[pair]);
 useEffect(()=>()=>{manualDisconnect.current=true;if(reconnectTimer.current)window.clearTimeout(reconnectTimer.current);if(frameTimer.current)window.clearInterval(frameTimer.current);if(heartbeatTimer.current)window.clearInterval(heartbeatTimer.current);socket.current?.close(1000,"Browser Host simulator unmounted");closeAudio();},[]);
 return <main className="browser-host-page">
  <header className="browser-host-header"><div><b>Remote Desk Pro</b><span>Browser Host Simulator</span></div><a href="/">Open Viewer</a></header>
  {!user?<section className="browser-host-auth"><div className="browser-host-card"><div className="browser-host-mark">RDP</div><h1>Phone 1 · Host Mode</h1><p>Sign in with the same account used by Phone 2, then register this phone as a temporary browser host.</p><label>Email<input aria-label="Email" type="email" value={email} onChange={e=>setEmail(e.target.value)} autoComplete="username"/></label><label>Password<input aria-label="Password" type="password" value={password} onChange={e=>setPassword(e.target.value)} autoComplete={register?"new-password":"current-password"}/></label><button className="primary wide" onClick={()=>void authenticate()}>{register?"Create account":"Sign in"}</button><button className="link" onClick={()=>setRegister(value=>!value)}>{register?"Already have an account? Sign in":"Need an account? Register"}</button>{error&&<p className="error">{error}</p>}</div></section>:<section className="browser-host-content">
   <div className="browser-host-toolbar"><div><span className={approved?"host-online-dot":"host-pending-dot"}/><b data-testid="host-status">{status}</b><small>{user.email} · {pair?.device_id||"Not registered"}</small></div><div><button className="secondary" onClick={()=>void enableMicrophone()} disabled={audioEnabled}>Enable Host Microphone</button><button className="secondary" onClick={logout}>Sign out</button></div></div>
   {!pair?<section className="browser-host-card"><h2>Register this phone as a host device</h2><label>Host device name<input aria-label="Host device name" value={deviceName} onChange={e=>setDeviceName(e.target.value)}/></label><button className="primary wide" onClick={()=>void registerHost()}>Register Mobile Web Host</button>{error&&<p className="error">{error}</p>}</section>:<><section className="browser-host-card browser-host-credentials"><h2>Connect Phone 2 as Viewer</h2><p>Enter these credentials on Phone 2. The host secret stays in this browser and is never displayed.</p><div><small>Device ID</small><b data-testid="host-device-id">{pair.device_id}</b></div><div><small>Dynamic password</small><b data-testid="host-device-password">{pair.dynamic_password}</b></div><p className="browser-host-note">Keep this page open while Phone 2 is connected. This browser session owns the host relay.</p></section>
    <section className="browser-host-card"><div className="browser-host-stage-head"><div><h2>Interactive sandbox canvas</h2><small>{approved?"Live viewer input is being mirrored":"Canvas frames start after host approval"}</small></div><span>{recording?"REC ●":"Sandbox"}</span></div><div className="browser-host-stage"><canvas ref={canvas} aria-label="Mirrored host sandbox canvas" data-testid="sim-canvas"/><input aria-label="Simulator text input" data-testid="sim-input" className="browser-host-overlay-input" value={inputText} onFocus={()=>setInputFocused(true)} onChange={e=>{setInputText(e.target.value);setInputFocused(true);}} placeholder="Tap here and type from Phone 2"/><button className="browser-host-overlay-button alpha" onClick={()=>setClicks(value=>[value[0]+1,value[1]])}>Action Alpha</button><button className="browser-host-overlay-button beta" onClick={()=>setClicks(value=>[value[0],value[1]+1])}>Action Beta</button></div><div className="browser-host-stats"><span>Alpha clicks <b data-testid="alpha-count">{clicks[0]}</b></span><span>Beta clicks <b data-testid="beta-count">{clicks[1]}</b></span><span>Cursor <b data-testid="host-cursor">{cursor.x.toFixed(2)}, {cursor.y.toFixed(2)}</b></span></div></section>
    <section className="browser-host-card"><h2>Incoming event log</h2><ol className="browser-host-events" data-testid="host-event-log">{events.map((item,index)=><li key={index}>{item}</li>)}</ol></section>
   </>}
  </section>}
 </main>;
}
