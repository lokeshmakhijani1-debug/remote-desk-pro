import {useEffect,useRef,useState} from "react";
import {Activity,ArrowLeftRight,Bell,BookOpen,ChevronDown,Clipboard,Computer,Download,Folder,Globe2,Keyboard,Lock,LogOut,MessageSquare,Monitor,MonitorUp,MousePointer2,Plus,RefreshCw,Search,Settings,ShieldCheck,Signal,Upload,Video,X,ZoomIn,ZoomOut,Menu,SlidersHorizontal,Play,Square} from "lucide-react";
import {request,requestWithMethod,wsUrl,type Device,type User} from "./api";
import {init as initZstd,compress as zstdCompress} from "@bokuweb/zstd-wasm";
import {deleteTransfer,loadTransfer,saveTransfer,type ActiveTransfer} from "./transferStore";
import {sha256Blob} from "./sha256";
import type {PointerEvent as ReactPointerEvent} from "react";
const SESSION_STORAGE_KEY = "remote-desk-pro-session";
const SUPPORT_EMAIL = (import.meta.env.VITE_CONTACT_EMAIL || "").trim();
interface PersistedSession { sessionId: string; deviceId: string; viewerToken: string; }
interface IncomingTransfer { transfer_id: string; name: string; total_size: number; sha256: string; chunk_size: number; offset: number; chunks: Uint8Array[]; }
type Auth={access_token:string;user:User};type Pair={device_id:string;agent_secret:string;dynamic_password:string;password_expires_at:string};type Session={session_token:string;device_id:string;ice_servers:{urls:string;username?:string;credential?:string}[]};
const menu=[[ "Remote Control",Monitor],[ "Remote Management",Activity],[ "Meetings / Screen Share",Video],[ "Computers & Contacts",Computer],[ "Chat",MessageSquare],[ "File Transfer",Folder],[ "Workflow History",BookOpen],[ "Community Library",Globe2]] as const;

function tokenExpiry(token:string):number{try{const payload=token.split(".")[1].replace(/-/g,"+").replace(/_/g,"/");return Number(JSON.parse(atob(payload)).exp)||0;}catch{return 0;}}
function viewerPoint(canvas:HTMLCanvasElement,clientX:number,clientY:number){
 const rect=canvas.getBoundingClientRect();
 return {x:Math.min(1,Math.max(0,(clientX-rect.left)/Math.max(1,rect.width))),y:Math.min(1,Math.max(0,(clientY-rect.top)/Math.max(1,rect.height)))};
}
function remoteKey(key:string){
 const aliases:Record<string,string>={ArrowUp:"up",ArrowDown:"down",ArrowLeft:"left",ArrowRight:"right",Escape:"esc",Control:"ctrl",Shift:"shift",Alt:"alt",Meta:"win",PageUp:"pageup",PageDown:"pagedown"," ":"space"};
 return aliases[key]||key.toLowerCase();
}
export default function App(){
 const [token,setToken]=useState(localStorage.getItem("rdp-token")||""),[user,setUser]=useState<User|null>(null);
 const [email,setEmail]=useState(""),[password,setPassword]=useState(""),[register,setRegister]=useState(false),[devices,setDevices]=useState<Device[]>([]);
 const [workflowFile,setWorkflowFile]=useState<File|null>(null),[workflowSteps,setWorkflowSteps]=useState<string[]>([]),[publishOptIn,setPublishOptIn]=useState(false),[savedWorkflows,setSavedWorkflows]=useState<any[]>([]),[communityWorkflows,setCommunityWorkflows]=useState<any[]>([]),[communityLoading,setCommunityLoading]=useState(false),[workflowMessage,setWorkflowMessage]=useState(""),[convertingRecording,setConvertingRecording]=useState<string|null>(null),[runningWorkflowId,setRunningWorkflowId]=useState<number|null>(null),[workflowVariablesText,setWorkflowVariablesText]=useState("{}"),[workflowBatchText,setWorkflowBatchText]=useState("[]"),[workflowCsvText,setWorkflowCsvText]=useState(""),[pausedWorkflow,setPausedWorkflow]=useState<{workflow_id:number;run_id:string}|null>(null);
 const [deviceName,setDeviceName]=useState("My workstation"),[pair,setPair]=useState<Pair|null>(null),[partnerId,setPartnerId]=useState(""),[partnerPassword,setPartnerPassword]=useState("");
 const [session,setSession]=useState<Session|null>(null),[status,setStatus]=useState("Ready to connect"),[error,setError]=useState(""),[active,setActive]=useState("Remote Control"),[control,setControl]=useState(false),[chatOpen,setChatOpen]=useState(false);
 const [diagnosticsOpen,setDiagnosticsOpen]=useState(false),[lastError,setLastError]=useState("None"),[latency,setLatency]=useState<number|null>(null),[toast,setToast]=useState("");
 const [telemetry,setTelemetry]=useState({fps:0,ping_ms:null as number|null,upload_kbps:0,download_kbps:0}),[telemetryHudVisible,setTelemetryHudVisible]=useState(true);
 const sessionRef=useRef<Session|null>(null);
 const socket=useRef<WebSocket|null>(null),canvas=useRef<HTMLCanvasElement>(null),screenContainer=useRef<HTMLDivElement>(null),fileInput=useRef<HTMLInputElement>(null),pendingFile=useRef<File|null>(null);
 const incomingTransfer=useRef<IncomingTransfer|null>(null);
  const [workflowRunnerOpen,setWorkflowRunnerOpen]=useState(false);
 const [recordings,setRecordings]=useState<any[]>([]),[recordingsOpen,setRecordingsOpen]=useState(false),[savedRecording,setSavedRecording]=useState<any|null>(null),[recordingReady,setRecordingReady]=useState<{filename:string;blob:Blob}|null>(null);
 const recordingDownloadRef=useRef<{filename:string;chunks:Uint8Array[];offset:number;total:number;sha256:string}|null>(null),pendingRecordingPrompt=useRef(false),recordingActiveRef=useRef(false);
 const workflowExportRef=useRef<{export_id:string;filename:string;total_bytes:number;chunks:string[]}|null>(null);
 const [convertedWorkflowId,setConvertedWorkflowId]=useState<number|null>(null);
 const viewerSocketAuthenticated=useRef(false);
 const pressedKeys=useRef<Set<string>>(new Set()),manualDisconnect=useRef(false),retryTimer=useRef<number|undefined>(undefined),heartbeatTimer=useRef<number|undefined>(undefined),resumeProbeTimer=useRef<number|undefined>(undefined),attemptRef=useRef(0),heartbeatSentAt=useRef(0);
 const [clipboardText,setClipboardText]=useState(""),[remoteClipboard,setRemoteClipboard]=useState(""),[transferStatus,setTransferStatus]=useState("");const [transferProgress,setTransferProgress]=useState(0),[transferPaused,setTransferPaused]=useState(false),[useZstd,setUseZstd]=useState(false),[transferVerified,setTransferVerified]=useState(false);const transferOffset=useRef(0),activeTransfer=useRef<ActiveTransfer|null>(null);
 const [keyboardOpen,setKeyboardOpen]=useState(false),[keyboardBuffer,setKeyboardBuffer]=useState(""),[zoom,setZoom]=useState(1),[panX,setPanX]=useState(0),[panY,setPanY]=useState(0);
 const [qualityMode,setQualityMode]=useState<"auto"|"low_data">("auto"),[monitors,setMonitors]=useState<Array<{index:number;name:string;width:number;height:number}>>([]),[selectedMonitor,setSelectedMonitor]=useState(1),[touchMode,setTouchMode]=useState<"direct"|"trackpad">("trackpad"),[localInputLocked,setLocalInputLockedState]=useState(false),[transferSpeed,setTransferSpeed]=useState(0);
 const qualityModeRef=useRef<"auto"|"low_data">("auto"),selectedMonitorRef=useRef(1);
 const transferStartedAt=useRef(0),audioReconnectWanted=useRef(false);
 const [privacyEnabled,setPrivacyEnabled]=useState(false),[autoPrivacy,setAutoPrivacy]=useState(false),[recordingActive,setRecordingActive]=useState(false),[recordingReason,setRecordingReason]=useState<string|null>(null);
 const [sidebarOpen,setSidebarOpen]=useState(()=>{if(typeof window==="undefined")return true;const saved=localStorage.getItem("rdp-sidebar-open");return saved===null?window.innerWidth>900:saved==="true";}),[devicesOpen,setDevicesOpen]=useState(false);
 const [dockOpen,setDockOpen]=useState(false),[audioCallActive,setAudioCallActive]=useState(false),[micMuted,setMicMuted]=useState(false),[hostMicMuted,setHostMicMuted]=useState(false);
 const pcRef=useRef<RTCPeerConnection|null>(null),localAudioRef=useRef<MediaStream|null>(null),remoteAudioElRef=useRef<HTMLAudioElement|null>(null),pendingAudioIceRef=useRef<RTCIceCandidateInit[]>([]),audioCallWantedRef=useRef(false),audioIceRestartAttempts=useRef(0);
 const [recordingSeconds,setRecordingSeconds]=useState(0),[recordingSettingsOpen,setRecordingSettingsOpen]=useState(false),[recordingMaxMinutes,setRecordingMaxMinutes]=useState(()=>{try{return Math.max(1,Math.min(240,Number(JSON.parse(localStorage.getItem("rdp-recording-settings")||"{}").maxMinutes)||30));}catch{return 30;}}),[recordingRetention,setRecordingRetention]=useState(()=>{try{return Math.max(1,Math.min(100,Number(JSON.parse(localStorage.getItem("rdp-recording-settings")||"{}").retention)||5));}catch{return 5;}}),[recordingStorageMb,setRecordingStorageMb]=useState(()=>{try{return Math.max(100,Math.min(20480,Number(JSON.parse(localStorage.getItem("rdp-recording-settings")||"{}").storageMb)||1024));}catch{return 1024;}}),[dockOffset,setDockOffset]=useState({x:0,y:0});
 function prepareRemoteAudioPlayback(){
  let element=remoteAudioElRef.current;
  if(!element){element=document.createElement("audio");element.autoplay=true;element.setAttribute("playsinline","");element.muted=true;element.volume=0;element.srcObject=new MediaStream();document.body.appendChild(element);remoteAudioElRef.current=element;}
  void element.play().catch(()=>{});
  return element;
 }
 function attachRemoteAudio(event:RTCTrackEvent){
  const remoteStream=event.streams?.[0]||new MediaStream([event.track]);
  const element=remoteAudioElRef.current||prepareRemoteAudioPlayback();element.srcObject=remoteStream;element.muted=false;element.volume=1;
  void element.play().catch(()=>setToast("Tap the page once to enable remote audio playback."));
 }
 function configureAudioPeerConnection(pc:RTCPeerConnection,ws:WebSocket){
  try{
   const codecs=RTCRtpSender.getCapabilities?.("audio")?.codecs||[];
   const priority={"audio/opus":0,"audio/pcmu":1,"audio/pcma":2} as Record<string,number>;
   const ordered=[...codecs].sort((a,b)=>(priority[a.mimeType.toLowerCase()]??3)-(priority[b.mimeType.toLowerCase()]??3));
   pc.getTransceivers().filter(t=>t.receiver.track.kind==="audio").forEach(t=>{try{t.setCodecPreferences(ordered);}catch{}});
  }catch{}
  pc.ontrack=event=>{
   const receiver=event.receiver as RTCRtpReceiver & {jitterBufferTarget?:number};
   try{if("jitterBufferTarget" in receiver)receiver.jitterBufferTarget=60;}catch{}
   attachRemoteAudio(event);
  };
  pc.onicecandidate=event=>{
   if(event.candidate&&ws.readyState===WebSocket.OPEN)ws.send(JSON.stringify({type:"audio_call_ice",candidate:event.candidate}));
  };
  const jitterTimer=window.setInterval(async()=>{
   if(pc.connectionState==="closed"){window.clearInterval(jitterTimer);return;}
   for(const receiver of pc.getReceivers()){
    if(receiver.track.kind!=="audio")continue;
    const adaptiveReceiver=receiver as RTCRtpReceiver & {jitterBufferTarget?:number};
    if(!("jitterBufferTarget" in adaptiveReceiver))continue;
    try{
     const stats=await receiver.getStats();
     for(const report of stats.values()){
      if(report.type!=="inbound-rtp")continue;
      const inbound=report as RTCInboundRtpStreamStats & {kind?:string;mediaType?:string};
      if(inbound.kind!=="audio"&&inbound.mediaType!=="audio")continue;
      const lost=Math.max(0,Number(inbound.packetsLost)||0),received=Math.max(0,Number(inbound.packetsReceived)||0);
      const lossRate=lost/Math.max(1,lost+received),jitterMs=Math.max(0,Number(inbound.jitter)||0)*1000;
      adaptiveReceiver.jitterBufferTarget=Math.max(40,Math.min(180,Math.round(40+jitterMs*2+lossRate*600)));
     }
    }catch{}
   }
  },5000);
  pc.onconnectionstatechange=()=>{
   if(pc.connectionState==="closed")window.clearInterval(jitterTimer);
   if(pc.connectionState==="connected"){
    audioIceRestartAttempts.current=0;
    setToast("Audio connected.");
    return;
   }
   if((pc.connectionState==="failed"||pc.connectionState==="disconnected")&&audioCallWantedRef.current){
    if(audioIceRestartAttempts.current>=1){setToast("Audio network path failed after one recovery attempt. Restart the call or check TURN connectivity.");return;}
    audioIceRestartAttempts.current+=1;
    setToast("Audio network unstable. Attempting one ICE restart...");
    window.setTimeout(async()=>{
     if(pcRef.current!==pc||!["failed","disconnected"].includes(pc.connectionState)||ws.readyState!==WebSocket.OPEN)return;
     try{
      if(typeof pc.restartIce==="function")pc.restartIce();
      const offer=await pc.createOffer({iceRestart:true});
      await pc.setLocalDescription(offer);
      ws.send(JSON.stringify({type:"audio_call_offer",sdp:pc.localDescription}));
     }catch(error){setToast(error instanceof Error?error.message:"Audio ICE restart failed.");}
    },1500);
   }
  };
 }
 async function startAudioCall(){
  prepareRemoteAudioPlayback();
  const ws=socket.current;
  const activeSession=sessionRef.current;
  // Audio signaling reuses the already-authenticated viewer WebSocket. It must never
  // open a second socket or ask for the device password again.
  if(!activeSession?.session_token||!viewerSocketAuthenticated.current||status!=="Connected (Live)"||!ws||ws!==socket.current||ws.readyState!==WebSocket.OPEN){
   setToast("Wait until the Windows host approves this authenticated session before starting audio. No second password is required.");return;
  }
  if(!navigator.mediaDevices?.getUserMedia){setToast("Microphone access requires a supported browser and a secure HTTPS connection.");return;}
  try{
   audioIceRestartAttempts.current=0;
   const iceConfig=await request<{ice_servers:{urls:string;username?:string;credential?:string}[]}>("/api/ice-servers",token);
   const dynamicIceServers=iceConfig.ice_servers?.filter(server=>server&&typeof server.urls==="string"&&server.urls.trim())||[];
   if(!dynamicIceServers.length)throw new Error("The server did not provide usable WebRTC ICE servers.");
   const updatedSession={...activeSession,ice_servers:dynamicIceServers};
   sessionRef.current=updatedSession;setSession(updatedSession);
   const stream=await acquireProcessedAudioStream();
   localAudioRef.current=stream;
   audioCallWantedRef.current=true;
   const configuredIceServers=dynamicIceServers;
   const pc=new RTCPeerConnection({iceServers:configuredIceServers.length?configuredIceServers:[{urls:"stun:stun.l.google.com:19302"}],iceCandidatePoolSize:4,bundlePolicy:"max-bundle"});
   pcRef.current=pc;
   for(const track of stream.getTracks()){
    const sender=pc.addTrack(track,stream);
    if(track.kind==="audio"&&typeof sender.getParameters==="function"&&typeof sender.setParameters==="function"){
     const parameters=sender.getParameters();
     if(parameters.encodings?.length){
      parameters.encodings[0].maxBitrate=28000;
      await sender.setParameters(parameters);
     }
    }
   }
   configureAudioPeerConnection(pc,ws); // Remote playback, codec preference and bounded ICE recovery.
   const offer=await pc.createOffer();
   await pc.setLocalDescription(offer);
   ws.send(JSON.stringify({type:"audio_call_offer",sdp:offer}));
   setAudioCallActive(true);setMicMuted(false);setToast("Audio call started.");
  }catch(error){
   localAudioRef.current?.getTracks().forEach(track=>track.stop());localAudioRef.current=null;
   pcRef.current?.close();pcRef.current=null;
   setAudioCallActive(false);
   setToast(error instanceof Error?error.message:"Microphone permission or audio call failed.");
  }
 }
 function toggleMuteAudio(){
  const stream=localAudioRef.current;if(!stream)return;
  const nextMuted=!micMuted;
  stream.getAudioTracks().forEach(track=>{track.enabled=!nextMuted;});
  setMicMuted(nextMuted);setToast(nextMuted?"Microphone muted.":"Microphone unmuted.");
 }
 function toggleHostMic(){const ws=socket.current;if(!ws||ws.readyState!==WebSocket.OPEN)return;const next=!hostMicMuted;ws.send(JSON.stringify({type:"audio_call_host_mute",muted:next}));setHostMicMuted(next);setToast(next?"Host microphone muted.":"Host microphone unmuted.");}
 function stopAudioCall(){
  const ws=socket.current;
  audioCallWantedRef.current=false;audioReconnectWanted.current=false;audioIceRestartAttempts.current=0;
  if(ws&&ws.readyState===WebSocket.OPEN)ws.send(JSON.stringify({type:"audio_call_hangup"}));
  localAudioRef.current?.getTracks().forEach(track=>track.stop());localAudioRef.current=null;
  pcRef.current?.close();pcRef.current=null;pendingAudioIceRef.current=[];
  if(remoteAudioElRef.current){remoteAudioElRef.current.srcObject=null;remoteAudioElRef.current.remove();remoteAudioElRef.current=null;}
  setAudioCallActive(false);setMicMuted(false);setHostMicMuted(false);setToast("Audio call ended.");
 }
 const dockPointer=useRef<{x:number;y:number;offsetX:number;offsetY:number}|null>(null),dockMoved=useRef(false);
 useEffect(()=>{localStorage.setItem("rdp-sidebar-open",String(sidebarOpen));},[sidebarOpen]);
 useEffect(()=>{const target=screenContainer.current;if(!target)return;const refit=()=>{setZoom(1);setPanX(0);setPanY(0);};const observer=new ResizeObserver(refit);observer.observe(target);window.addEventListener("resize",refit,{passive:true});window.addEventListener("orientationchange",refit,{passive:true});return()=>{observer.disconnect();window.removeEventListener("resize",refit);window.removeEventListener("orientationchange",refit);};},[session]);
 useEffect(()=>{if(!recordingActive){setRecordingSeconds(0);return;}const started=Date.now();const timer=window.setInterval(()=>setRecordingSeconds(Math.floor((Date.now()-started)/1000)),1000);return()=>window.clearInterval(timer);},[recordingActive]);
 const composing=useRef(false),lastInput=useRef(""),pointerPoints=useRef(new Map<number,{x:number;y:number}>()),gesture=useRef<any>(null);const [vCursor,setVCursor]=useState({x:0.5,y:0.5,visible:false});const vCursorRef=useRef({x:0.5,y:0.5});
 async function auth(){setError("");try{const r=await request<Auth>(register?"/api/auth/register":"/api/auth/login",undefined,{email,password});localStorage.setItem("rdp-token",r.access_token);setToken(r.access_token);setUser(r.user);}catch(e){setError(e instanceof Error?e.message:"Authentication failed");}}
 async function refresh(){try{setUser(await request<User>("/api/me",token));setDevices(await request<Device[]>("/api/devices",token));}catch{localStorage.removeItem("rdp-token");setToken("");setUser(null);}}
 useEffect(()=>{if(token)void refresh();},[token]);
 async function pairDevice(){try{const p=await request<Pair>("/api/devices/pair",token,{name:deviceName});setPair(p);await refresh();}catch(e){setError(e instanceof Error?e.message:"Pairing failed");}}
 async function rotate(){if(!pair)return;try{const r=await request<{dynamic_password:string;password_expires_at:string}>("/api/devices/"+pair.device_id+"/rotate-password",token,{});setPair({...pair,...r});setToast("Dynamic password rotated.");}catch(e){setError(e instanceof Error?e.message:"Rotation failed");}}
 function openViewerSocket(s:Session,attempt:number){
  if(manualDisconnect.current)return;
  const activeSession=sessionRef.current?.device_id===s.device_id?sessionRef.current:s;
  viewerSocketAuthenticated.current=false;
  attemptRef.current=attempt;setStatus(attempt?"Reconnecting (Attempt "+attempt+")...":"Connecting to relay...");
  const ws=new WebSocket(wsUrl("/ws/viewer/"+activeSession.device_id));ws.binaryType="arraybuffer";socket.current=ws;
  ws.onopen=()=>{setStatus("Connecting to relay...");};
  ws.onmessage=async e=>{
   if(typeof e.data==="string"){try{const m=JSON.parse(e.data);
    if(m.type==="relay_ready"){
     if(ws.readyState===WebSocket.OPEN)ws.send(JSON.stringify({type:"auth",session_token:activeSession.session_token}));
     if(heartbeatTimer.current)window.clearInterval(heartbeatTimer.current);
     heartbeatTimer.current=window.setInterval(()=>{if(ws.readyState===WebSocket.OPEN){heartbeatSentAt.current=Date.now();ws.send(JSON.stringify({type:"heartbeat"}));}},5000);
    }
    if(m.type==="viewer_connected"){viewerSocketAuthenticated.current=true;setStatus(m.device_online?"Waiting for host approval...":"Host offline");}
    if(m.type==="viewer_rejected"){setStatus("Another viewer is already connected");setLastError(String(m.detail||"Only one active viewer is allowed per device."));manualDisconnect.current=true;socket.current?.close(1000,"Viewer limit reached");}
    if(m.type==="host_online")setStatus("Waiting for host approval...");
    if(m.type==="host_offline"){setStatus("Host offline");setLastError("Host relay disconnected.");}
    if(m.type==="host_disconnected"){setStatus("Disconnected by host");setLastError("The host closed the Remote Desk Pro agent.");manualDisconnect.current=true;sessionStorage.removeItem(SESSION_STORAGE_KEY);setSession(null);socket.current?.close(1000,"Host disconnected");}
    if(m.type==="host_approved"){setStatus("Connected (Live)");setRecordingActive(Boolean(m.recording));setRecordingReason(m.recording_reason==="privacy"?"privacy":null);setToast("Remote session connected.");ws.send(JSON.stringify({type:"control",event:"monitor_list"}));ws.send(JSON.stringify({type:"control",event:"screen_quality",quality:qualityModeRef.current}));if(selectedMonitorRef.current!==1)ws.send(JSON.stringify({type:"control",event:"monitor_set",index:selectedMonitorRef.current}));if(autoPrivacy)ws.send(JSON.stringify({type:"control",event:"privacy_screen",enabled:true,mode:"black"}));if(activeTransfer.current)ws.send(JSON.stringify({type:"transfer_init",transfer_id:activeTransfer.current.transfer_id,name:activeTransfer.current.name,total_size:activeTransfer.current.total_size,sha256:activeTransfer.current.sha256,chunk_size:activeTransfer.current.chunk_size,compression:activeTransfer.current.compression}));if(audioReconnectWanted.current){audioReconnectWanted.current=false;window.setTimeout(()=>void startAudioCall(),350);}}
    if(m.type==="audio_call_offer"&&m.initiator==="host"&&m.sdp&&typeof m.sdp==="object"){
     try{
      // A host offer starts a new peer without sending a hangup back to its caller.
      localAudioRef.current?.getTracks().forEach(track=>track.stop());localAudioRef.current=null;
      pcRef.current?.close();pcRef.current=null;pendingAudioIceRef.current=[];
      if(remoteAudioElRef.current){remoteAudioElRef.current.srcObject=null;remoteAudioElRef.current.remove();remoteAudioElRef.current=null;}
      prepareRemoteAudioPlayback();
      const iceConfig=await request<{ice_servers:{urls:string;username?:string;credential?:string}[]}>("/api/ice-servers",token);
      const dynamicIceServers=iceConfig.ice_servers?.filter(server=>server&&typeof server.urls==="string"&&server.urls.trim())||[];
      if(!dynamicIceServers.length)throw new Error("The server did not provide usable WebRTC ICE servers.");
      const updatedSession={...activeSession,ice_servers:dynamicIceServers};
      sessionRef.current=updatedSession;setSession(updatedSession);
      const stream=await acquireProcessedAudioStream();
      localAudioRef.current=stream;audioCallWantedRef.current=true;
      const configuredIceServers=dynamicIceServers;
      const pc=new RTCPeerConnection({iceServers:configuredIceServers.length?configuredIceServers:[{urls:"stun:stun.l.google.com:19302"}],iceCandidatePoolSize:4,bundlePolicy:"max-bundle"});
      pcRef.current=pc;
      for(const track of stream.getAudioTracks())pc.addTrack(track,stream);
      configureAudioPeerConnection(pc,ws);
      await pc.setRemoteDescription(new RTCSessionDescription(m.sdp as RTCSessionDescriptionInit));
      const answer=await pc.createAnswer();await pc.setLocalDescription(answer);
      ws.send(JSON.stringify({type:"audio_call_answer",sdp:pc.localDescription}));
      const pending=pendingAudioIceRef.current.splice(0);for(const candidate of pending)await pc.addIceCandidate(new RTCIceCandidate(candidate));
      setAudioCallActive(true);setMicMuted(false);setToast("Laptop initiated an audio call.");
     }catch(error){setToast(error instanceof Error?error.message:"Could not accept the laptop audio call.");}
    }
    if(m.type==="audio_call_answer"){
     const pc=pcRef.current;
     if(pc&&m.sdp&&typeof m.sdp==="object"){
      try{
       await pc.setRemoteDescription(new RTCSessionDescription(m.sdp as RTCSessionDescriptionInit));
       const pending=pendingAudioIceRef.current.splice(0);
       for(const candidate of pending)await pc.addIceCandidate(new RTCIceCandidate(candidate));
       setToast("Audio link established.");
      }catch(error){setToast(error instanceof Error?error.message:"Audio answer could not be applied.");}
     }
    }
    if(m.type==="audio_call_ice"&&m.candidate&&typeof m.candidate==="object"){
     const candidate=m.candidate as RTCIceCandidateInit,pc=pcRef.current;
     if(pc?.remoteDescription){
      void pc.addIceCandidate(new RTCIceCandidate(candidate)).catch(error=>setToast(error instanceof Error?error.message:"Audio network candidate rejected."));
     }else{
      pendingAudioIceRef.current.push(candidate);
     }
    }
    if(m.type==="audio_call_error"||m.type==="audio_call_rejected"){
     audioCallWantedRef.current=false;
     localAudioRef.current?.getTracks().forEach(track=>track.stop());localAudioRef.current=null;
     pcRef.current?.close();pcRef.current=null;pendingAudioIceRef.current=[];
     if(remoteAudioElRef.current){remoteAudioElRef.current.srcObject=null;remoteAudioElRef.current.remove();remoteAudioElRef.current=null;}
     setAudioCallActive(false);setMicMuted(false);setHostMicMuted(false);
     setToast(String(m.detail||(m.type==="audio_call_rejected"?"The Windows host declined the audio call.":"Host audio unavailable; screen sharing is unaffected.")));
    }
    if(m.type==="audio_call_hangup"){
     audioCallWantedRef.current=false;audioReconnectWanted.current=false;
     localAudioRef.current?.getTracks().forEach(track=>track.stop());localAudioRef.current=null;
     pcRef.current?.close();pcRef.current=null;pendingAudioIceRef.current=[];
     if(remoteAudioElRef.current){remoteAudioElRef.current.srcObject=null;remoteAudioElRef.current.remove();remoteAudioElRef.current=null;}
     setAudioCallActive(false);setMicMuted(false);setHostMicMuted(false);setToast("Host ended the audio call.");
    }
    if(m.type==="transfer_init"){
     const transferId=String(m.transfer_id||""),size=Number(m.total_size||0),existing=incomingTransfer.current;
     if(!transferId||size<=0||size>5368709120){ws.send(JSON.stringify({type:"transfer_error",transfer_id:transferId,detail:"Invalid incoming file metadata"}));}
     else if(existing?.transfer_id===transferId){ws.send(JSON.stringify({type:"transfer_resume_req",transfer_id:transferId,next_offset:existing.offset}));}
     else if(window.confirm("Receive "+String(m.name||"file")+" ("+size+" bytes) from the connected host?")){
      const safeName=String(m.name||"received-file").replace(/[\\/:*?"<>|]/g,"_").slice(0,180);
      incomingTransfer.current={transfer_id:transferId,name:safeName,total_size:size,sha256:String(m.sha256||"").toLowerCase(),chunk_size:Number(m.chunk_size)||256*1024,offset:0,chunks:[]};
      ws.send(JSON.stringify({type:"transfer_resume_req",transfer_id:transferId,next_offset:0}));
      setTransferStatus("Receiving host file: "+safeName);
     }else{ws.send(JSON.stringify({type:"transfer_error",transfer_id:transferId,detail:"Viewer declined the incoming file"}));}
    }
    if(m.type==="transfer_chunk"&&incomingTransfer.current?.transfer_id===String(m.transfer_id||"")){
     const transfer=incomingTransfer.current!,offset=Number(m.offset);
     try{
      const binary=atob(String(m.data||"")),chunk=Uint8Array.from(binary,c=>c.charCodeAt(0));
      if(offset!==transfer.offset||transfer.offset+chunk.length>transfer.total_size)throw new Error("Unexpected chunk offset or size");
      transfer.chunks.push(chunk);transfer.offset+=chunk.length;
      ws.send(JSON.stringify({type:"transfer_ack",transfer_id:transfer.transfer_id,next_offset:transfer.offset}));
      setTransferStatus("Receiving host file: "+Math.floor(transfer.offset/transfer.total_size*100)+"%");
     }catch(error){ws.send(JSON.stringify({type:"transfer_error",transfer_id:transfer.transfer_id,detail:error instanceof Error?error.message:"Invalid incoming chunk"}));incomingTransfer.current=null;}
    }
    if(m.type==="transfer_resume_req"){transferOffset.current=Number(m.next_offset)||0;void uploadPendingFile(transferOffset.current);}
    if(m.type==="transfer_ack"){transferOffset.current=Number(m.next_offset)||0;setTransferProgress(Math.min(100,Math.floor(transferOffset.current/Math.max(1,activeTransfer.current?.total_size||1)*100)));if(transferStartedAt.current&&transferOffset.current)setTransferSpeed(transferOffset.current/Math.max(1,(Date.now()-transferStartedAt.current)/1000));if(activeTransfer.current)void saveTransfer({...activeTransfer.current,ackedOffset:transferOffset.current});void uploadPendingFile(transferOffset.current);}
    if(m.type==="transfer_complete"&&incomingTransfer.current?.transfer_id===String(m.transfer_id||"")){
     const incoming=incomingTransfer.current!;
     void (async()=>{
      try{
       const blob=new Blob(incoming.chunks as BlobPart[]),actual=await sha256Blob(blob);
       const verified=actual===incoming.sha256;
       if(verified){const url=URL.createObjectURL(blob),anchor=document.createElement("a");anchor.href=url;anchor.download=incoming.name;document.body.appendChild(anchor);anchor.click();anchor.remove();window.setTimeout(()=>URL.revokeObjectURL(url),1500);}
       ws.send(JSON.stringify({type:"transfer_complete",transfer_id:incoming.transfer_id,sha256:actual,verified}));
       setTransferStatus(verified?"Host file received; SHA-256 verified":"Host file failed SHA-256 verification");
      }catch(error){ws.send(JSON.stringify({type:"transfer_error",transfer_id:incoming.transfer_id,detail:error instanceof Error?error.message:"File verification failed"}));setTransferStatus("Incoming host file verification failed");}
      finally{incomingTransfer.current=null;}
     })();
    }else if(m.type==="transfer_complete"){setTransferVerified(Boolean(m.verified));setTransferStatus(m.verified?"File received and SHA-256 verified":"Receiver checksum verification failed");if(m.verified&&activeTransfer.current){void deleteTransfer(activeTransfer.current.transfer_id);activeTransfer.current=null;pendingFile.current=null;}}
    if(m.type==="transfer_error")setTransferStatus(String(m.detail||"Transfer failed"));
    if(m.type==="host_denied"){setStatus("Host denied this session");setLastError("The host denied the connection request.");}
    if(m.type==="telemetry")setTelemetry({fps:Number(m.fps)||0,ping_ms:typeof m.ping_ms==="number"?m.ping_ms:null,upload_kbps:Number(m.upload_kbps)||0,download_kbps:Number(m.download_kbps)||0});
    if(m.type==="heartbeat_ack"){if(heartbeatSentAt.current)setLatency(Date.now()-heartbeatSentAt.current);heartbeatSentAt.current=0;if(resumeProbeTimer.current)window.clearTimeout(resumeProbeTimer.current);resumeProbeTimer.current=undefined;setStatus(current=>m.device_online===false?"Host offline":m.device_online===true&&current==="Host offline"?"Waiting for host approval...":current);}
    if(m.type==="clipboard_update")setRemoteClipboard(String(m.text||""));
    if(m.type==="input_pending")setTransferStatus(String(m.detail||"Waiting for host approval"));
    if(m.type==="clipboard_ack")setTransferStatus(m.success?"Clipboard pasted successfully on host":String(m.detail||"Host clipboard paste failed"));
    if(m.type==="screen_quality_ack"){if(m.success){const nextQuality=m.quality==="low_data"?"low_data":"auto";qualityModeRef.current=nextQuality;setQualityMode(nextQuality);}setToast(m.success?"Screen quality updated":"Screen quality change rejected");}
    if(m.type==="monitor_list"){setMonitors(Array.isArray(m.monitors)?m.monitors:[]);}
    if(m.type==="monitor_set_ack"){if(m.success){selectedMonitorRef.current=Number(m.index);setSelectedMonitor(Number(m.index));}else{selectedMonitorRef.current=1;setSelectedMonitor(1);}setToast(m.success?"Display switched":"Display switch failed");}
    if(m.type==="input_lock_ack"){setLocalInputLockedState(Boolean(m.enabled));setToast(m.enabled?"Local host input locked (90-second safety timeout)":"Local host input unlocked");}
    if(m.type==="host_action_ack"){setToast(String(m.detail||"Host action completed"));if(m.action==="restart"&&m.success)setStatus("Host agent restarting…");}
    if(m.type==="privacy_screen_ack"){setPrivacyEnabled(Boolean(m.enabled));setToast(m.enabled?"Black screen enabled on host":"Black screen disabled on host");}
    if(m.type==="recording_status"){
      const wasActive=recordingActiveRef.current;
      recordingActiveRef.current=Boolean(m.active);
      setRecordingActive(Boolean(m.active));setRecordingReason(m.active&&m.reason==="privacy"?"privacy":null);
      if(m.detail)setToast(String(m.detail));
      if(wasActive&&!m.active){pendingRecordingPrompt.current=true;requestRecordings();}
     }
     if(m.type==="recording_list_result"){const rows=Array.isArray(m.recordings)?m.recordings:[];setRecordings(rows);if(pendingRecordingPrompt.current){pendingRecordingPrompt.current=false;if(rows.length)setSavedRecording(rows[0]);}}
     if(m.type==="recording_deleted"){setRecordings(Array.isArray(m.recordings)?m.recordings:[]);setSavedRecording(null);setToast("Recording deleted from the host.");}
     if(m.type==="recording_error")setToast(String(m.detail||"Recording request failed"));
     if(m.type==="recording_chunk_result"){
       const pending=recordingDownloadRef.current;
       if(pending&&m.filename===pending.filename){
         try{
           const raw=atob(String(m.data_b64||""));const chunk=new Uint8Array(raw.length);
           for(let i=0;i<raw.length;i++)chunk[i]=raw.charCodeAt(i);
           pending.chunks.push(chunk);pending.offset+=chunk.length;pending.total=Number(m.total_bytes)||pending.total;pending.sha256=String(m.sha256||pending.sha256);
           if(m.eof){
             const bytes=new Uint8Array(pending.chunks.reduce((n,x)=>n+x.length,0));let cursor=0;
             for(const part of pending.chunks){bytes.set(part,cursor);cursor+=part.length;}
             void crypto.subtle.digest("SHA-256",bytes).then(hash=>{
               const actual=Array.from(new Uint8Array(hash)).map(v=>v.toString(16).padStart(2,"0")).join("");
               if(actual!==pending.sha256){setToast("Recording SHA-256 verification failed.");return;}
               if(pending.total>0&&bytes.byteLength!==pending.total){setToast("Recording size verification failed.");return;}
               setRecordingReady({filename:pending.filename,blob:new Blob([bytes],{type:"video/mp4"})});
               setToast("Recording verified. Tap Save MP4 to download it on this device.");
             }).finally(()=>{recordingDownloadRef.current=null;});
           }else socket.current?.send(JSON.stringify({type:"recording_download_chunk",filename:pending.filename,offset:pending.offset,length:131072}));
         }catch{recordingDownloadRef.current=null;setToast("Recording download response was invalid.");}
       }
     }if(m.type==="workflow_replay_status"){const detail=String(m.detail||"Workflow replay finished");const state=String(m.state||m.status||"");if(state==="human_intervention_required"&&Number(m.workflow_id)>0&&typeof m.run_id==="string"&&m.run_id.length>=8)setPausedWorkflow({workflow_id:Number(m.workflow_id),run_id:m.run_id});if(["human_intervention_resumed","completed","failed","cancelled"].includes(state))setPausedWorkflow(null);setRunningWorkflowId(null);setToast(detail);setWorkflowMessage(detail);}
     if(m.type==="workflow_convert_error"){workflowExportRef.current=null;setConvertingRecording(null);setToast(String(m.detail||"Recording conversion failed"));}
     if(m.type==="workflow_export_start"){
      const size=Number(m.total_bytes)||0;
      workflowExportRef.current=size>0&&size<=2000000?{export_id:String(m.export_id),filename:String(m.filename||"recording-workflow.json"),total_bytes:size,chunks:[]}:null;
      if(!workflowExportRef.current){setConvertingRecording(null);setToast("Converted workflow exceeds the 2 MB upload limit.");}
      else setToast("Conversion complete. Saving workflow to your library…");
     }
     if(m.type==="workflow_export_chunk"&&workflowExportRef.current?.export_id===String(m.export_id||"")){
      const pending=workflowExportRef.current;
      if(pending.chunks.join("").length+String(m.data||"").length>2000000){workflowExportRef.current=null;setToast("Workflow export exceeded the 2 MB limit.");}
      else pending.chunks.push(String(m.data||""));
     }
     if(m.type==="workflow_export_end"&&workflowExportRef.current?.export_id===String(m.export_id||"")){
      const pending=workflowExportRef.current;workflowExportRef.current=null;
      try{
       const raw=pending.chunks.join("");
       if(new TextEncoder().encode(raw).length!==pending.total_bytes)throw new Error("Workflow export length verification failed.");
       const workflow=JSON.parse(raw);
       void request<{id:number}>("/api/workflows",token,{workflow,source_recording:workflow.source_recording?.filename||pending.filename,description:String(workflow.notes||"")})
        .then(async result=>{await loadSavedWorkflows();setConvertedWorkflowId(result.id);setToast("Workflow saved. Your Workflow Library has been refreshed. Run it now from this session.");})
        .catch(e=>setToast(e instanceof Error?e.message:"Could not save converted workflow"))
        .finally(()=>setConvertingRecording(null));
      }catch(e){setConvertingRecording(null);setToast(e instanceof Error?e.message:"The converted workflow JSON was invalid.");}
     }
    if(m.type==="file_accept")void uploadPendingFile(transferOffset.current);
    if(m.type==="file_reject"){pendingFile.current=null;setTransferStatus("Host declined the file");}
    if(m.type==="file_complete"){pendingFile.current=null;setTransferStatus("File transfer complete");}
   }catch{setLastError("Received an invalid relay message.");}}
   else{const url=URL.createObjectURL(new Blob([e.data],{type:"image/jpeg"}));const img=new Image();img.onload=()=>{const c=canvas.current;if(c){if(c.width!==img.width||c.height!==img.height){c.width=img.width;c.height=img.height;}c.getContext("2d")?.drawImage(img,0,0);}URL.revokeObjectURL(url);};img.src=url;}
  };
  ws.onerror=()=>{setStatus("Server waking up / unreachable â€” retrying...");setLastError("WebSocket transport error.");};
  ws.onclose=e=>{
   viewerSocketAuthenticated.current=false;
   if(heartbeatTimer.current)window.clearInterval(heartbeatTimer.current);
   if(socket.current!==ws||manualDisconnect.current)return;
   if(e.code===4401){setStatus("Invalid/expired password");setLastError("Authentication rejected by relay.");return;}
   if(e.code===4404){setStatus("Host offline");setLastError("Device is no longer available.");return;}
   if(e.code===4429){setStatus("Another viewer is already connected");setLastError("Only one active viewer is allowed per device.");return;}
   if(e.code===4408){setStatus("Server waking up / unreachable â€” retrying...");setLastError("Relay handshake timed out.");}
   audioReconnectWanted.current=audioReconnectWanted.current||audioCallWantedRef.current;
   localAudioRef.current?.getTracks().forEach(track=>track.stop());localAudioRef.current=null;
   pcRef.current?.close();pcRef.current=null;pendingAudioIceRef.current=[];
   if(remoteAudioElRef.current){remoteAudioElRef.current.srcObject=null;remoteAudioElRef.current.remove();remoteAudioElRef.current=null;}
   setAudioCallActive(false);setMicMuted(false);setHostMicMuted(false);
   const next=attempt+1;setStatus("Reconnecting (Attempt "+next+")...");
   const delay=Math.min(2000*Math.pow(2,Math.min(next-1,4)),30000)*(0.8+Math.random()*0.4);retryTimer.current=window.setTimeout(()=>openViewerSocket(sessionRef.current??s,next),delay);
  };
 }
 async function connect(){setError("");if(socket.current){manualDisconnect.current=true;if(retryTimer.current)window.clearTimeout(retryTimer.current);socket.current.close(1000,"Switching viewer target");socket.current=null;}manualDisconnect.current=false;attemptRef.current=0;try{const s=await request<Session>("/api/devices/connect",token,{device_id:partnerId,password:partnerPassword});const persisted:PersistedSession={sessionId:s.session_token,deviceId:s.device_id,viewerToken:s.session_token};sessionStorage.setItem(SESSION_STORAGE_KEY,JSON.stringify(persisted));sessionRef.current=s;setSession(s);openViewerSocket(s,0);}catch(e){const message=e instanceof Error?e.message:"Connection failed";setLastError(message);setStatus(message.toLowerCase().includes("offline")?"Host offline":message.toLowerCase().includes("password")?"Invalid/expired password":"Connection failed");setError(message);}}
 useEffect(()=>{if(!session||!token)return;let timer=0;let stopped=false;const schedule=()=>{if(stopped)return;const expires=tokenExpiry(session.session_token);const seconds=expires-Date.now()/1000;timer=window.setTimeout(refreshTokens,Math.max(1000,(seconds-300)*1000));};const refreshTokens=async()=>{if(stopped)return;try{const renewed=await request<{session_token:string;access_token:string}>("/api/devices/refresh-session",token,{device_id:session.device_id,session_token:session.session_token});if(stopped)return;const nextSession={...session,session_token:renewed.session_token};sessionRef.current=nextSession;setSession(nextSession);sessionStorage.setItem(SESSION_STORAGE_KEY,JSON.stringify({sessionId:renewed.session_token,deviceId:session.device_id,viewerToken:renewed.session_token}));localStorage.setItem("rdp-token",renewed.access_token);setToken(renewed.access_token);}catch(error){if(!stopped){setLastError("Secure session refresh is temporarily unavailable; retrying automatically.");timer=window.setTimeout(refreshTokens,30000);}}};schedule();return()=>{stopped=true;window.clearTimeout(timer);};},[session?.session_token,session?.device_id,token]);
 function sendControl(data:Record<string,unknown>,force=false){if((control||force)&&socket.current?.readyState===WebSocket.OPEN)socket.current.send(JSON.stringify({type:"control",...data}));}
 function sendText(value:string){if(value&&socket.current?.readyState===WebSocket.OPEN)socket.current.send(JSON.stringify({type:"text",text:value}));}
 function sendTextKey(key:string){if(socket.current?.readyState===WebSocket.OPEN)socket.current.send(JSON.stringify({type:"text",text:"",key}));}
 function sendClipboard(){if(clipboardText.length<=65536&&socket.current?.readyState===WebSocket.OPEN){socket.current.send(JSON.stringify({type:"clipboard_paste",request_id:crypto.randomUUID(),text:clipboardText}));setTransferStatus("Sending clipboard to host…");}}
 function sendWorkflowReplay(){const ws=socket.current;if(ws?.readyState!==WebSocket.OPEN||status!=="Connected (Live)"){setToast("Workflow replay requires an approved live session.");return;}ws.send(JSON.stringify({type:"control",event:"workflow_replay"}));setToast("Requesting replay of the latest host-local workflow…");}
 function togglePrivacy(){const ws=socket.current;if(status!=="Connected (Live)"){setToast("Waiting for host approval before changing host privacy settings.");return;}if(ws?.readyState===WebSocket.OPEN){ws.send(JSON.stringify({type:"control",event:"privacy_screen",enabled:!privacyEnabled,mode:"black"}));setToast("Updating host maintenance banner…");}}
 function sendHostCommand(data:Record<string,unknown>){const ws=socket.current;if(ws?.readyState===WebSocket.OPEN)ws.send(JSON.stringify({type:"control",...data}));}
 function toggleScreenQuality(){const next=qualityMode==="auto"?"low_data":"auto";qualityModeRef.current=next;sendHostCommand({event:"screen_quality",quality:next});setQualityMode(next);}
 function requestMonitors(){sendHostCommand({event:"monitor_list"});}
 function changeMonitor(index:number){selectedMonitorRef.current=index;sendHostCommand({event:"monitor_set",index});}
 function toggleLocalInputLock(){sendHostCommand({event:"input_lock",enabled:!localInputLocked,timeout_seconds:90});}
 function runMobileShortcut(name:"copy"|"paste"|"alt_tab"|"show_desktop"|"escape"){sendHostCommand({event:"shortcut",name});}
 function requestHostAction(action:"lock"|"sleep"|"restart"){const labels={lock:"Lock Windows",sleep:"Put the host to sleep",restart:"Restart the Remote Desk Pro agent"};if(!window.confirm("Confirm "+labels[action]+" on the remote Windows host?"))return;sendHostCommand({event:"host_action",action});}
 function requestRecordings(){const ws=socket.current;if(ws?.readyState===WebSocket.OPEN)ws.send(JSON.stringify({type:"recording_list"}));}
 function convertHostRecording(filename:string){
  const ws=socket.current;if(convertingRecording===filename)return;
  if(ws?.readyState!==WebSocket.OPEN||status!=="Connected (Live)"){setToast("Recording conversion requires an approved host session.");return;}
  setConvertingRecording(filename);
  ws.send(JSON.stringify({type:"recording_convert_workflow",filename}));setToast("Converting "+filename+"…");
 }
 function deleteHostRecording(filename:string){if(socket.current?.readyState===WebSocket.OPEN)socket.current.send(JSON.stringify({type:"recording_delete",filename}));}
 function downloadHostRecording(filename:string){if(socket.current?.readyState!==WebSocket.OPEN)return;setRecordingReady(null);recordingDownloadRef.current={filename,chunks:[],offset:0,total:0,sha256:""};socket.current.send(JSON.stringify({type:"recording_download_chunk",filename,offset:0,length:131072}));setToast("Downloading recording in verified chunks…");}
 function saveReadyRecording(){const ready=recordingReady;if(!ready)return;const url=URL.createObjectURL(ready.blob);const anchor=document.createElement("a");anchor.href=url;anchor.download=ready.filename;anchor.rel="noopener";anchor.style.display="none";document.body.appendChild(anchor);anchor.click();anchor.remove();window.setTimeout(()=>URL.revokeObjectURL(url),60000);setToast("MP4 download started.");}
 function toggleRecording(){const ws=socket.current;if(ws?.readyState!==WebSocket.OPEN||status!=="Connected (Live)"){setToast("Recording is available only after host approval.");return;}ws.send(JSON.stringify({type:"recording_control",action:recordingActive?"stop":"start",settings:{max_duration_seconds:Math.max(1,Math.min(240,recordingMaxMinutes))*60,retention_count:Math.max(1,Math.min(100,recordingRetention)),max_storage_mb:Math.max(100,Math.min(20480,recordingStorageMb)),save_mode:"local"}}));setToast(recordingActive?"Stopping local recording…":"Requesting explicit recording start…");}
 function handleDockPointerDown(e:ReactPointerEvent<HTMLButtonElement>){dockMoved.current=false;dockPointer.current={x:e.clientX,y:e.clientY,offsetX:dockOffset.x,offsetY:dockOffset.y};e.currentTarget.setPointerCapture(e.pointerId);}
 function handleDockPointerMove(e:ReactPointerEvent<HTMLButtonElement>){const p=dockPointer.current;if(!p)return;const dx=e.clientX-p.x,dy=e.clientY-p.y;if(Math.abs(dx)+Math.abs(dy)>6)dockMoved.current=true;if(dockMoved.current){const rect=e.currentTarget.parentElement?.getBoundingClientRect();const x=p.offsetX+dx,y=p.offsetY+dy;if(rect){setDockOffset({x:Math.max(p.offsetX-rect.left,Math.min(p.offsetX+window.innerWidth-rect.right,x)),y:Math.max(p.offsetY-rect.top,Math.min(p.offsetY+window.innerHeight-rect.bottom,y))});}else setDockOffset({x,y});}}
 function handleDockPointerUp(){if(!dockMoved.current)setDockOpen(v=>!v);dockPointer.current=null;}
 function formatRecordingTime(value:number){return String(Math.floor(value/60)).padStart(2,"0")+":"+String(value%60).padStart(2,"0");}
 function dispatchKeyboardValue(value:string){if(!value){lastInput.current="";return;}if(lastInput.current===value)return;lastInput.current=value;sendText(value);setKeyboardBuffer("");window.setTimeout(()=>{if(lastInput.current===value)lastInput.current="";},0);}
 function clampPan(x:number,y:number,z=zoom){const viewport=canvas.current?.parentElement;if(!viewport||!canvas.current)return {x:0,y:0};const maxX=Math.max(0,(canvas.current.offsetWidth*z-viewport.clientWidth)/2),maxY=Math.max(0,(canvas.current.offsetHeight*z-viewport.clientHeight)/2);return {x:Math.max(-maxX,Math.min(maxX,x)),y:Math.max(-maxY,Math.min(maxY,y))};}
 function changeZoom(value:number){const next=Math.max(1,Math.min(3,value));setZoom(next);const p=clampPan(panX,panY,next);setPanX(p.x);setPanY(p.y);}
 function updateVirtualCursor(x:number,y:number,visible=true){const cx=Math.min(1,Math.max(0,x)),cy=Math.min(1,Math.max(0,y));vCursorRef.current={x:cx,y:cy};setVCursor({x:cx,y:cy,visible});return {x:cx,y:cy};}
 function pointerDown(e:ReactPointerEvent<HTMLCanvasElement>){e.preventDefault();e.currentTarget.setPointerCapture(e.pointerId);pointerPoints.current.set(e.pointerId,{x:e.clientX,y:e.clientY});if(pointerPoints.current.size===2){if(gesture.current?.mode==="remote")sendControl({event:"mouse_up",button:0});const points=[...pointerPoints.current.values()];gesture.current={mode:"pinch",distance:Math.hypot(points[1].x-points[0].x,points[1].y-points[0].y),zoom,panX,panY,centerX:(points[0].x+points[1].x)/2,centerY:(points[0].y+points[1].y)/2};return;}if(e.pointerType==="touch"){if(!control)setControl(true);const p=viewerPoint(e.currentTarget,e.clientX,e.clientY);if(touchMode==="direct"){gesture.current={mode:"remote",moved:false};updateVirtualCursor(p.x,p.y,false);sendControl({event:"mouse_move",...p},true);sendControl({event:"mouse_down",button:0,...p},true);return;}const cur=vCursor.visible?vCursorRef.current:updateVirtualCursor(p.x,p.y,true);gesture.current={mode:"touch_trackpad",startX:e.clientX,startY:e.clientY,lastX:e.clientX,lastY:e.clientY,moved:false};if(!vCursor.visible)sendControl({event:"mouse_move",...cur},true);return;}if(zoom>1){gesture.current={mode:"pan",startX:e.clientX,startY:e.clientY,lastX:e.clientX,lastY:e.clientY,moved:false};return;}gesture.current={mode:"remote",moved:false};const p=viewerPoint(e.currentTarget,e.clientX,e.clientY);updateVirtualCursor(p.x,p.y,false);sendControl({event:"mouse_move",...p});sendControl({event:"mouse_down",button:e.button,...p});}
 function pointerMove(e:ReactPointerEvent<HTMLCanvasElement>){if(pointerPoints.current.has(e.pointerId))pointerPoints.current.set(e.pointerId,{x:e.clientX,y:e.clientY});const g=gesture.current;if(pointerPoints.current.size>=2&&g?.mode==="pinch"){const points=[...pointerPoints.current.values()],distance=Math.max(1,Math.hypot(points[1].x-points[0].x,points[1].y-points[0].y)),centerX=(points[0].x+points[1].x)/2,centerY=(points[0].y+points[1].y)/2,next=Math.max(1,Math.min(3,g.zoom*distance/Math.max(1,g.distance)));setZoom(next);const p=clampPan(g.panX+centerX-g.centerX,g.panY+centerY-g.centerY,next);setPanX(p.x);setPanY(p.y);return;}if(g?.mode==="touch_trackpad"){const rect=e.currentTarget.getBoundingClientRect();const dx=(e.clientX-g.lastX)/Math.max(1,rect.width),dy=(e.clientY-g.lastY)/Math.max(1,rect.height);g.lastX=e.clientX;g.lastY=e.clientY;if(Math.hypot(e.clientX-g.startX,e.clientY-g.startY)>=6)g.moved=true;const next=updateVirtualCursor(vCursorRef.current.x+dx,vCursorRef.current.y+dy,true);sendControl({event:"mouse_move",...next},true);return;}if(g?.mode==="pan"){const dx=e.clientX-g.lastX,dy=e.clientY-g.lastY;g.lastX=e.clientX;g.lastY=e.clientY;if(Math.hypot(e.clientX-g.startX,e.clientY-g.startY)>=8)g.moved=true;const p=clampPan(panX+dx,panY+dy);setPanX(p.x);setPanY(p.y);return;}if(g?.mode==="remote"){const p=viewerPoint(e.currentTarget,e.clientX,e.clientY);sendControl({event:"mouse_move",...p});}}
 function pointerUp(e:ReactPointerEvent<HTMLCanvasElement>){e.preventDefault();const g=gesture.current;if(g?.mode==="touch_trackpad"){if(!g.moved){const cur=vCursorRef.current;sendControl({event:"mouse_move",...cur},true);sendControl({event:"mouse_down",button:0,...cur},true);sendControl({event:"mouse_up",button:0},true);}}else if(g?.mode==="remote")sendControl({event:"mouse_up",button:e.button});else if(g?.mode==="pan"&&!g.moved){const p=viewerPoint(e.currentTarget,e.clientX,e.clientY);sendControl({event:"mouse_move",...p});sendControl({event:"mouse_down",button:0,...p});sendControl({event:"mouse_up",button:0});}pointerPoints.current.delete(e.pointerId);if(pointerPoints.current.size===0)gesture.current=null;else if(pointerPoints.current.size===1&&zoom>1){const point=[...pointerPoints.current.values()][0];gesture.current={mode:"pan",startX:point.x,startY:point.y,lastX:point.x,lastY:point.y,moved:false};}else if(pointerPoints.current.size<2)gesture.current=null;if(e.currentTarget.hasPointerCapture(e.pointerId))e.currentTarget.releasePointerCapture(e.pointerId);}
 useEffect(()=>{if(!session||!token)return;const resume=()=>{if(document.visibilityState!=="visible")return;void request<Device[]>("/api/devices",token).then(setDevices).catch(()=>{});const ws=socket.current;if(ws?.readyState===WebSocket.OPEN){heartbeatSentAt.current=Date.now();ws.send(JSON.stringify({type:"heartbeat"}));if(resumeProbeTimer.current)window.clearTimeout(resumeProbeTimer.current);resumeProbeTimer.current=window.setTimeout(()=>{if(socket.current===ws&&ws.readyState===WebSocket.OPEN&&heartbeatSentAt.current>0)ws.close(4000,"Visibility resume heartbeat timed out");},2500);}else if(!manualDisconnect.current&&(!ws||ws.readyState===WebSocket.CLOSED)){if(retryTimer.current)window.clearTimeout(retryTimer.current);openViewerSocket(session,attemptRef.current+1);}};document.addEventListener("visibilitychange",resume);return()=>document.removeEventListener("visibilitychange",resume);},[session,token]);
 async function sendSelectedFile(){
  try{const file=fileInput.current?.files?.[0],ws=socket.current;if(!file||!ws||ws.readyState!==WebSocket.OPEN)return;if(file.size<=0||file.size>5368709120)throw new Error("Choose a file between 1 byte and 5 GB");let estimate:StorageEstimate|undefined;try{if(navigator.storage?.persist)await navigator.storage.persist();estimate=await navigator.storage?.estimate();}catch{/* IndexedDB write remains the final quota authority when estimates are unavailable. */}if(typeof estimate?.quota==="number"&&typeof estimate.usage==="number"&&estimate.quota-estimate.usage<file.size)throw new Error("Insufficient browser storage for a resumable copy of this file. Free device storage and retry.");const sha256=await sha256Blob(file,(processed,total)=>setTransferStatus("Preparing SHA-256: "+Math.floor(processed/Math.max(1,total)*100)+"%"));const transfer:ActiveTransfer={transfer_id:crypto.randomUUID(),name:file.name,total_size:file.size,sha256,chunk_size:256*1024,compression:useZstd?"zstd":"none",ackedOffset:0,file,updatedAt:Date.now()};await saveTransfer(transfer);activeTransfer.current=transfer;pendingFile.current=file;transferOffset.current=0;transferStartedAt.current=Date.now();setTransferSpeed(0);setTransferProgress(0);setTransferVerified(false);ws.send(JSON.stringify({type:"transfer_init",transfer_id:transfer.transfer_id,name:transfer.name,total_size:transfer.total_size,sha256,chunk_size:transfer.chunk_size,compression:transfer.compression}));setTransferStatus("Waiting for host destination selection and resume offset…");}catch(error){setTransferStatus(error instanceof Error?error.message:"Unable to initialize transfer");}
 }
 async function uploadPendingFile(offset:number){const transfer=activeTransfer.current,file=pendingFile.current,ws=socket.current;if(!transfer||!file||!ws||ws.readyState!==WebSocket.OPEN||transferPaused)return;try{if(offset>=transfer.total_size){ws.send(JSON.stringify({type:"transfer_complete",transfer_id:transfer.transfer_id}));setTransferStatus("Awaiting receiver SHA-256 verification…");return;}const raw=new Uint8Array(await file.slice(offset,Math.min(file.size,offset+transfer.chunk_size)).arrayBuffer());let payload=raw;if(transfer.compression==="zstd"){await initZstd();payload=zstdCompress(raw,3);if(payload.byteLength>1024*1024)throw new Error("Compressed chunk exceeds relay frame limit");}let binary="";for(let i=0;i<payload.length;i+=0x8000)binary+=String.fromCharCode(...payload.subarray(i,Math.min(i+0x8000,payload.length)));ws.send(JSON.stringify({type:"transfer_chunk",transfer_id:transfer.transfer_id,offset,data:btoa(binary)}));setTransferStatus("Transferring "+Math.round(offset/transfer.total_size*100)+"% â€” awaiting chunk acknowledgement");}catch(error){setTransferStatus(error instanceof Error?error.message:"Chunk compression or send failed");}}
 useEffect(()=>{void loadTransfer().then(saved=>{if(!saved)return;activeTransfer.current=saved;pendingFile.current=new File([saved.file],saved.name);transferOffset.current=saved.ackedOffset;setTransferProgress(Math.min(100,Math.floor(saved.ackedOffset/Math.max(1,saved.total_size)*100)));setTransferStatus("Restored interrupted transfer; reconnect to resume from acknowledged offset.");}).catch(error=>setTransferStatus(error instanceof Error?error.message:"Could not restore transfer state"));},[]);

  function openWorkflowRunner(){setDockOpen(false);setWorkflowRunnerOpen(true);void loadSavedWorkflows();}
 async function loadSavedWorkflows(){
  if(!token)return;
  try{setSavedWorkflows(await request<any[]>("/api/workflows",token));}
  catch(e){setWorkflowMessage(e instanceof Error?e.message:"Could not load saved workflows");}
 }
 async function saveSelectedWorkflow(){
  if(!workflowFile||!token)return;
  try{
   if(workflowFile.size>2000000)throw new Error("Workflow JSON must be smaller than 2 MB.");
   const source=JSON.parse(await workflowFile.text());
   const result=await request<{id:number;name:string}>("/api/workflows",token,{workflow:source,source_recording:source.source_recording?.filename||null,description:String(source.notes||"")});
   if(publishOptIn)await request("/api/workflows/"+result.id+"/publish",token,{});
   setWorkflowMessage(publishOptIn?"Workflow saved and published.":"Workflow saved privately.");
   setWorkflowFile(null);setWorkflowSteps([]);setPublishOptIn(false);await loadSavedWorkflows();
  }catch(e){setWorkflowMessage(e instanceof Error?e.message:"Could not save workflow");}
 }
 async function publishSavedWorkflow(id:number){
  try{await request("/api/workflows/"+id+"/publish",token,{});await loadSavedWorkflows();setWorkflowMessage("Workflow published to the Community Library.");}
  catch(e){setWorkflowMessage(e instanceof Error?e.message:"Publishing failed");}
 }
 async function unpublishSavedWorkflow(id:number){
  try{await request("/api/workflows/"+id+"/unpublish",token,{});await loadSavedWorkflows();setWorkflowMessage("Workflow returned to private storage.");}
  catch(e){setWorkflowMessage(e instanceof Error?e.message:"Unpublishing failed");}
 }
 function runtimeWorkflowInputs(){
  const variables=JSON.parse(workflowVariablesText||"{}");
  const batch_records=JSON.parse(workflowBatchText||"[]");
  if(!variables||typeof variables!=="object"||Array.isArray(variables))throw new Error("Workflow variables must be a JSON object.");
  if(!Array.isArray(batch_records))throw new Error("Batch rows must be a JSON array.");
  if(workflowCsvText.trim()&&batch_records.length)throw new Error("Supply batch JSON or CSV, not both.");
  return {variables,batch_records,csv_data:workflowCsvText.trim()?workflowCsvText:null};
 }
  async function acquireProcessedAudioStream():Promise<MediaStream>{
   const stream=await navigator.mediaDevices.getUserMedia({
    audio:{echoCancellation:{ideal:"all"} as unknown as ConstrainBoolean,noiseSuppression:{ideal:true},autoGainControl:{ideal:true},channelCount:{ideal:1},sampleRate:{ideal:48000}},
    video:false
   });
   const track=stream.getAudioTracks()[0];
   if(track)console.info("Remote Desk Pro microphone processing",track.getSettings());
   return stream;
  }
 async function runSavedWorkflow(id:number){
  if(!token||!session||status!=="Connected (Live)"){setToast("Connect to an approved host before running a workflow.");return;}
  if(runningWorkflowId!==null)return;
  setRunningWorkflowId(id);setToast("Sending workflow to the connected Windows host.");
  try{const runtime=runtimeWorkflowInputs();const run_id=crypto.randomUUID();const result=await request<{detail:string;run_id:string}>("/api/workflows/"+id+"/run",token,{device_id:session.device_id,run_id,...runtime});setPausedWorkflow(null);setToast(result.detail||"Workflow replay started on the host.");}
  catch(e){setToast(e instanceof Error?e.message:"Workflow could not be started on the host.");}
  finally{window.setTimeout(function(){setRunningWorkflowId(function(c){return c===id?null:c;});},8000);}
 }
 async function resumePausedWorkflow(){
  if(!pausedWorkflow||!token||!session||status!=="Connected (Live)")return;
  try{const runtime=runtimeWorkflowInputs();const result=await request<{detail:string}>("/api/workflows/"+pausedWorkflow.workflow_id+"/resume",token,{device_id:session.device_id,run_id:pausedWorkflow.run_id,...runtime});setToast(result.detail||"Workflow resume requested.");}
  catch(e){setToast(e instanceof Error?e.message:"Workflow could not be resumed.");}
 }
 async function deleteSavedWorkflow(id:number){
  if(!window.confirm("Delete this saved workflow?"))return;
  try{await requestWithMethod("/api/workflows/"+id,token,"DELETE");await loadSavedWorkflows();setWorkflowMessage("Workflow deleted.");}
  catch(e){setWorkflowMessage(e instanceof Error?e.message:"Delete failed");}
 }
 async function loadCommunity(){
  if(!token)return;
  setCommunityLoading(true);setWorkflowMessage("");
  try{setCommunityWorkflows(await request<any[]>("/api/workflows/community",token));}
  catch(e){setWorkflowMessage(e instanceof Error?e.message:"Could not load community workflows");}
  finally{setCommunityLoading(false);}
 }
 async function publishSelectedWorkflow(){
  if(!workflowFile||!publishOptIn||!token)return;
  try{
   if(workflowFile.size>2000000)throw new Error("Workflow JSON must be smaller than 2 MB.");
   const source=JSON.parse(await workflowFile.text());
   if(source.privacy?.typed_text_recorded||source.privacy?.clipboard_recorded)throw new Error("This workflow contains sensitive input data and cannot be published.");
   const publicWorkflow={...source,is_public:true,privacy:{typed_text_recorded:false,clipboard_recorded:false,local_only:false}};
   const result=await request<{id:number;name:string}>("/api/workflows/publish",token,{workflow:publicWorkflow});
   setWorkflowMessage("Published to Community Library: "+result.name);
   setPublishOptIn(false);setWorkflowFile(null);
   await loadCommunity();
  }catch(e){setWorkflowMessage(e instanceof Error?e.message:"Publishing failed");}
 }
 async function importCommunityWorkflow(id:number){
  try{
   const result=await request<{workflow:Record<string,unknown>}>("/api/workflows/import/"+id,token,{});
   const blob=new Blob([JSON.stringify(result.workflow,null,2)],{type:"application/json"});
   const url=URL.createObjectURL(blob);const anchor=document.createElement("a");
   anchor.href=url;anchor.download=String(result.workflow.name||"community-workflow")+".json";
   document.body.appendChild(anchor);anchor.click();anchor.remove();URL.revokeObjectURL(url);
   setWorkflowMessage("Imported workflow JSON downloaded. Save it in the agent's local workflows folder to replay.");
  }catch(e){setWorkflowMessage(e instanceof Error?e.message:"Import failed");}
 }

 function disconnect(explicitEnd=true){if(audioCallActive)stopAudioCall();manualDisconnect.current=true;if(retryTimer.current)window.clearTimeout(retryTimer.current);if(heartbeatTimer.current)window.clearInterval(heartbeatTimer.current);if(explicitEnd){sessionStorage.removeItem(SESSION_STORAGE_KEY);if(socket.current?.readyState===WebSocket.OPEN)socket.current.send(JSON.stringify({type:"viewer_end"}));}socket.current?.close(1000,explicitEnd?"Viewer ended session":"Viewer signed out");socket.current=null;setSession(null);setControl(false);setPrivacyEnabled(false);setRecordingActive(false);setStatus("Ready to connect");setLatency(null);}
 function logout(){disconnect(false);localStorage.removeItem("rdp-token");setToken("");setUser(null);}
 useEffect(()=>()=>{manualDisconnect.current=true;if(retryTimer.current)window.clearTimeout(retryTimer.current);if(heartbeatTimer.current)window.clearInterval(heartbeatTimer.current);socket.current?.close();},[]);
 if(!token||!user)return <main className="auth-shell"><section className="auth-card" aria-labelledby="auth-title"><div className="mark"><MonitorUp size={26}/></div><small className="eyebrow">REMOTE ACCESS PLATFORM</small><h1 id="auth-title">{register?"Create your workspace":"Welcome back"}</h1><p>Connect to your computers with a secure remote session.</p><label htmlFor="auth-email">Email address</label><input id="auth-email" name="email" type="email" autoComplete="email" aria-label="Email address" value={email} onChange={e=>setEmail(e.target.value)} placeholder="Email address"/><label htmlFor="auth-password">Password</label><input id="auth-password" name="password" type="password" autoComplete={register?"new-password":"current-password"} aria-label="Password" value={password} onChange={e=>setPassword(e.target.value)} placeholder="Minimum 12 characters"/>{error&&<div className="error">{error}</div>}<button className="primary wide" onClick={()=>void auth()}>{register?"Create account":"Sign in"}</button><button className="link wide" onClick={()=>setRegister(v=>!v)}>{register?"Already have an account? Sign in":"Create an account"}</button><div className="hint"><ShieldCheck size={14}/> First account is workspace admin</div>{SUPPORT_EMAIL&&<a className="support-link" href={"mailto:"+SUPPORT_EMAIL}>Contact support</a>}</section></main>;
 return <div className={sidebarOpen?"layout":"layout sidebar-collapsed"}><aside className="sidebar"><div className="brand"><div className="brand-icon"><MonitorUp size={19}/></div><span>Remote Desk <b>Pro</b></span></div><div className="workspace"><div className="workspace-avatar">W</div><div><b>My Workspace</b><small>Personal workspace</small></div><ChevronDown size={14}/></div><nav className="workspace-nav" aria-label="Workspace navigation"><div className="nav-caption">WORKSPACE</div>{menu.map(([name,Icon])=><button key={name} className={active===name?"nav active":"nav"} onClick={()=>{setActive(name);if(window.innerWidth<=900)setSidebarOpen(false);if(name==="Community Library")void loadCommunity();if(name==="Workflow History")void loadSavedWorkflows();}}><Icon size={17}/>{name}</button>)}</nav><div className="side-bottom"><button className="nav"><Settings size={17}/> Settings</button><button className="nav" onClick={logout}><LogOut size={17}/> Sign out</button><div className="profile"><div className="avatar">{user.email[0].toUpperCase()}</div><div><b>{user.email}</b><small>{user.role}</small></div></div></div></aside>
 <main className="main"><header><div style={{display:"flex",alignItems:"center",gap:"10px"}}><button className="sidebar-toggle" onClick={()=>setSidebarOpen(v=>!v)} title="Toggle sidebar" aria-label="Toggle sidebar">{sidebarOpen?"âœ•":"â˜°"}</button><div className="breadcrumb">Workspace <span>/</span> <b>{active}</b></div></div><div className="top-right"><span className="healthy"><i/> All systems operational</span><Bell size={17}/><div className="avatar">{user.email[0].toUpperCase()}</div></div></header>{pausedWorkflow&&<div className="recording-saved-banner" role="status"><div><b>Human verification required</b><small>Complete the CAPTCHA or verification challenge on the host, then resume this run.</small></div><button className="primary" onClick={()=>void resumePausedWorkflow()}>Resume workflow</button></div>}<nav className="mobile-workspace-nav" aria-label="Mobile workspace navigation"><button type="button" onClick={openWorkflowRunner}><Play size={15}/> Run Workflow</button><button type="button" className={active==="Workflow History"?"active":""} aria-current={active==="Workflow History"?"page":undefined} onClick={()=>{setActive("Workflow History");void loadSavedWorkflows();}}> <BookOpen size={16}/> Workflow History </button><button type="button" className={active==="Community Library"?"active":""} aria-current={active==="Community Library"?"page":undefined} onClick={()=>{setActive("Community Library");void loadCommunity();}}><Globe2 size={16}/> Community Library</button></nav><section className="content"><div className="heading"><div><small className="eyebrow">REMOTE ACCESS</small><h1>{active}</h1><p>Connect to and manage your devices from anywhere.</p></div><button className="secondary" onClick={()=>void refresh()}><RefreshCw size={15}/> Refresh</button></div>
 {active==="Remote Control"?<><div className="cards"><article className="panel"><div className="panel-title"><div className="tile mint"><MonitorUp size={19}/></div><div><h2>Allow Remote Control</h2><p>Your device credentials</p></div><span className="pill">THIS DEVICE</span></div><div className="credential"><span>Your ID</span><b>{pair?.device_id||"â€” â€” â€” â€” â€” â€” â€” â€” â€”"}</b><button onClick={()=>pair&&navigator.clipboard.writeText(pair.device_id)}><Clipboard size={15}/></button></div><div className="credential"><span>Dynamic password</span><b>{pair?.dynamic_password||"â€¢â€¢â€¢â€¢â€¢â€¢"}</b><button onClick={()=>pair&&navigator.clipboard.writeText(pair.dynamic_password)}><Clipboard size={15}/></button></div>{pair&&<><button className="secondary wide" onClick={()=>void rotate()}><RefreshCw size={14}/> Rotate connection password</button><p className="hint">The agent secret is protected by Windows DPAPI in the desktop app. It is not displayed here.</p></>}<label htmlFor="device-display-name">Device display name</label><input id="device-display-name" name="deviceName" aria-label="Device display name" value={deviceName} onChange={e=>setDeviceName(e.target.value)}/><button className="primary wide" onClick={()=>void pairDevice()}><Plus size={16}/> Generate device credentials</button><div className="hint"><ShieldCheck size={14}/> Or launch RemoteDeskPro-Agent.exe to link this computer automatically.</div></article>
 <article className="panel"><div className="panel-title"><div className="tile blue"><ArrowLeftRight size={19}/></div><div><h2>Control Remote Computer</h2><p>Enter the partner's credentials</p></div></div><label htmlFor="partner-id">Partner ID</label><input id="partner-id" name="partnerId" aria-label="Partner ID" inputMode="numeric" value={partnerId} onChange={e=>setPartnerId(e.target.value)} placeholder="Enter 9-digit ID"/><label htmlFor="partner-password">Dynamic password or Trusted PIN</label><input id="partner-password" name="partnerPassword" aria-label="Dynamic password or Trusted PIN" type="password" autoComplete="off" value={partnerPassword} onChange={e=>setPartnerPassword(e.target.value)} placeholder="Enter 6-digit password or 4-8 digit Trusted PIN"/><button className="secondary wide" onClick={()=>setRecordingSettingsOpen(true)}><SlidersHorizontal size={14}/> Recording Settings</button><button className="primary wide" onClick={()=>void connect()} disabled={!partnerId||!partnerPassword}><Signal size={16}/> Connect</button><div className="hint"><Lock size={14}/> The password is valid for up to 24 hours or until rotated.</div><div className="connection-status"><span className={"connection-state "+(status.toLowerCase().includes("reconnect")?"reconnecting":status.toLowerCase().includes("offline")||status.toLowerCase().includes("disconnect")?"offline":status.toLowerCase().includes("connected")?"online":"pending")} role="status" aria-live="polite">{status}</span>{toast&&<span aria-live="polite">{toast}</span>}</div><button className="diagnostic-toggle" onClick={()=>setDiagnosticsOpen(v=>!v)}>Connection Diagnostics {diagnosticsOpen?"â–´":"â–¾"}</button>{diagnosticsOpen&&<div className="diagnostics"><div>Last error: {lastError}</div><div>Relay latency: {latency===null?"Not measured":latency+" ms"}</div><div>Reconnect attempts: {attemptRef.current}</div></div>}</article></div>
 <article className="panel devices" style={{padding:devicesOpen?"18px 21px":"12px 18px"}}><div className="panel-title" style={{marginBottom:devicesOpen?"14px":0,cursor:"pointer"}} onClick={()=>setDevicesOpen(v=>!v)}><div className="tile violet"><Computer size={18}/></div><div><h2>Computers &amp; History ({devices.length})</h2><p>{devicesOpen?"Click to collapse paired devices":"Click to expand saved computers & history"}</p></div><span style={{fontSize:"13px",fontWeight:700,color:"#53637a",padding:"4px 8px"}}>{devicesOpen?"â–´":"â–¾"}</span></div>{devicesOpen&&(devices.length===0?<div className="empty"><Computer size={24}/><b>No devices added yet</b><p>Launch the Windows agent to link a computer or generate credentials above.</p></div>:devices.map(d=><div className="device" key={d.device_id}><Monitor size={18}/><div><b>{d.name}</b><small>ID {d.device_id}</small></div><span className={d.online?"online":"offline"}>{d.online?"Online":"Offline"}</span><button className="secondary" onClick={()=>{setPartnerId(d.device_id);setDevicesOpen(false);}}>Use ID</button></div>))}</article></>:active==="Workflow History"?<article className="panel"><div className="panel-title"><div className="tile violet"><BookOpen size={19}/></div><div><h2>Local Workflow History</h2><p>Agent storage: %APPDATA%\RemoteDeskPro\workflows\.</p></div></div><p className="hint">Local agent files stay on the host until you choose a JSON file to save. Converted recordings include only consented mouse/scroll and non-printable key events; typed text and clipboard data are excluded.</p><button className="secondary" onClick={()=>void loadSavedWorkflows()}><RefreshCw size={14}/> Refresh workflow library</button><button className="secondary" onClick={sendWorkflowReplay}><Play size={14}/> Replay Latest on Host</button><label htmlFor="workflow-runtime-vars">Runtime variables (JSON object)</label><textarea id="workflow-runtime-vars" value={workflowVariablesText} onChange={e=>setWorkflowVariablesText(e.target.value)} rows={3} placeholder='{"customer":"Example"}'/><label htmlFor="workflow-batch-json">Batch rows (JSON array)</label><textarea id="workflow-batch-json" value={workflowBatchText} onChange={e=>setWorkflowBatchText(e.target.value)} rows={3} placeholder='[{"customer":"A"},{"customer":"B"}]'/><label htmlFor="workflow-csv-input">CSV batch input (alternative to batch JSON)</label><textarea id="workflow-csv-input" value={workflowCsvText} onChange={e=>setWorkflowCsvText(e.target.value)} rows={3} placeholder="customer,email&#10;A,a@example.com"/><label htmlFor="workflow-json-file">Select local workflow JSON</label><input id="workflow-json-file" name="workflowFile" type="file" accept=".json,application/json" onChange={async e=>{const file=e.target.files?.[0]||null;setWorkflowFile(file);setWorkflowSteps([]);setPublishOptIn(false);setWorkflowMessage("");if(!file)return;try{const parsed=JSON.parse(await file.text());const raw=Array.isArray(parsed)?parsed:Array.isArray(parsed.steps)?parsed.steps:Array.isArray(parsed.events)?parsed.events:[];setWorkflowSteps(raw.slice(0,100).map((step:any)=>String(step.action||step.event||step.type||step.name||"Step")));if(!raw.length)setWorkflowMessage("No step entries were found in this JSON export.");}catch{setWorkflowMessage("Invalid workflow JSON; select a valid exported workflow.");}}}/>{workflowSteps.length>0&&<div className="workflow-step-list"><b>Step preview ({workflowSteps.length})</b><ol>{workflowSteps.map((step,index)=><li key={index}>{step}</li>)}</ol></div>}<label style={{display:"flex",gap:8,alignItems:"center",marginTop:14}}><input type="checkbox" checked={publishOptIn} onChange={e=>setPublishOptIn(e.target.checked)}/> Publish after saving (explicit public opt-in)</label><button className="primary wide" disabled={!workflowFile} onClick={()=>void saveSelectedWorkflow()}><Upload size={15}/> Save to My Workflow Library</button><h3>Saved workflows</h3>{savedWorkflows.length===0?<p className="hint">No saved workflows yet. Convert a host recording or select a local workflow JSON.</p>:savedWorkflows.map(item=><div className="device" key={item.id}><BookOpen size={18}/><div><b>{item.name}</b><small>{item.step_count} steps Â· {(item.tags||[]).join(" Â· ")}</small><small>{item.source_recording||"Local workflow import"} Â· {item.is_public?"Public":"Private"}</small></div><button className="primary" aria-label={runningWorkflowId===item.id?"Workflow running":"Play workflow"} disabled={user.role==="read_only"||status!=="Connected (Live)"||runningWorkflowId!==null} onClick={()=>void runSavedWorkflow(item.id)}><Play size={14}/>{runningWorkflowId===item.id?"Running…":"Play"}</button>{item.is_public?<button className="secondary" onClick={()=>void unpublishSavedWorkflow(item.id)}>Unpublish</button>:<button className="secondary" onClick={()=>void publishSavedWorkflow(item.id)}>Publish</button>}<button className="secondary" onClick={()=>void deleteSavedWorkflow(item.id)}>Delete</button></div>)}{workflowMessage&&<p className="hint">{workflowMessage}</p>}</article>:active==="Community Library"?<article className="panel"><div className="panel-title"><div className="tile blue"><Globe2 size={19}/></div><div><h2>Community Library</h2><p>Browse workflows explicitly shared by their owners.</p></div><button className="secondary" onClick={()=>void loadCommunity()}><RefreshCw size={14}/> Refresh</button></div>{communityLoading?<p>Loading public workflows…</p>:communityWorkflows.length===0?<div className="empty"><Globe2 size={24}/><b>No public workflows yet</b><p>Workflows appear here only after their owners explicitly publish them.</p></div>:communityWorkflows.map(item=><div className="device" key={item.id}><BookOpen size={18}/><div><b>{item.name}</b><small>{(item.tags||[]).join(" Â· ")}</small><small>{item.description||"No notes provided"}</small></div><button className="secondary" onClick={()=>void importCommunityWorkflow(item.id)}><Download size={14}/> Import JSON</button></div>)}{workflowMessage&&<p className="hint">{workflowMessage}</p>}</article>:<article className="panel empty"><div className="tile violet"><Folder size={23}/></div><h2>{active}</h2><p>This module is reserved for the next delivery milestone. Remote Control is the current working feature.</p></article>}
 {session&&<article className="panel viewer"><div className="viewer-head"><div><i className="live"/> <b>Remote session Â· {session.device_id}</b><small>{status}</small>{recordingActive&&<span className="recording-indicator">REC {formatRecordingTime(recordingSeconds)}</span>}{recordingActive&&recordingReason==="privacy"&&privacyEnabled&&<span className="recording-auto-indicator">Auto-recording active while screen is blanked</span>}</div><div><button className={control?"tool selected":"tool"} onClick={()=>setControl(v=>!v)}><MousePointer2 size={15}/> Control</button><button className={privacyEnabled?"tool selected":"tool"} onClick={togglePrivacy}><ShieldCheck size={15}/> Black Screen</button><button className="tool" onClick={toggleScreenQuality} aria-label="Toggle screen quality">{qualityMode==="auto"?"Quality: Auto":"Quality: Low Data"}</button><select className="tool monitor-select" aria-label="Select remote display" value={selectedMonitor} onFocus={requestMonitors} onChange={e=>changeMonitor(Number(e.target.value))}><option value={1}>Primary display</option>{monitors.filter(m=>m.index!==1).map(m=><option key={m.index} value={m.index}>{m.name} Â· {m.width}Ã—{m.height}</option>)}</select><select className="tool touch-select" aria-label="Touch interaction mode" value={touchMode} onChange={e=>setTouchMode(e.target.value as "direct"|"trackpad")}><option value="trackpad">Touch: Trackpad</option><option value="direct">Touch: Direct</option></select><button className={localInputLocked?"tool selected":"tool"} onClick={toggleLocalInputLock}>{localInputLocked?"Unlock Host Input":"Lock Host Input"}</button><button className="tool" onClick={()=>requestHostAction("lock")}>Lock Windows</button><button className="tool" onClick={()=>requestHostAction("sleep")}>Sleep Host</button><button className="tool" onClick={()=>requestHostAction("restart")}>Restart Agent</button><label className="tool"><input type="checkbox" checked={autoPrivacy} onChange={e=>setAutoPrivacy(e.target.checked)}/> Auto banner</label><button className={keyboardOpen?"tool selected":"tool"} onClick={()=>setKeyboardOpen(v=>!v)}><Keyboard size={15}/> Keyboard</button><button className={recordingActive?"tool selected":"tool"} onClick={toggleRecording}>{recordingActive?<Square size={15}/>:<Play size={15}/>} {recordingActive?"Stop Recording":"Start Recording"}</button><button type="button" className="tool" onClick={openWorkflowRunner}><Play size={15}/> Run Workflow</button><button className="tool" onClick={()=>{setRecordingsOpen(true);requestRecordings();}}><Video size={15}/> Recordings</button><button className="tool" onClick={()=>setRecordingSettingsOpen(true)} aria-label="Recording settings"><SlidersHorizontal size={15}/></button><button className={telemetryHudVisible?"tool selected":"tool"} onClick={()=>setTelemetryHudVisible(v=>!v)} aria-pressed={telemetryHudVisible} aria-label="Toggle telemetry HUD"><Activity size={15}/> Telemetry</button><button className="tool" onClick={()=>changeZoom(zoom+0.5)} aria-label="Zoom in"><ZoomIn size={15}/></button><button className="tool" onClick={()=>changeZoom(zoom-0.5)} aria-label="Zoom out"><ZoomOut size={15}/></button><button className={audioCallActive?"tool selected":"tool"} onClick={()=>{if(audioCallActive)stopAudioCall();else void startAudioCall();}}>{audioCallActive?"End Call":"Audio Call"}</button>{audioCallActive&&<><button className="tool" onClick={toggleMuteAudio}>{micMuted?"Unmute My Mic":"Mute My Mic"}</button><button className="tool" onClick={toggleHostMic}>{hostMicMuted?"Unmute Host Mic":"Mute Host Mic"}</button></>}<button className="tool" onClick={()=>setChatOpen(v=>!v)}><MessageSquare size={15}/></button><button className="tool" onClick={() => disconnect()}><X size={15}/> End</button></div></div>{keyboardOpen&&<div className="keyboard-bar"><Keyboard size={16}/><input className="keyboard-input" aria-label="Remote keyboard input" value={keyboardBuffer} onChange={e=>{if(!composing.current)dispatchKeyboardValue(e.target.value);}} onInput={e=>{if(!composing.current)dispatchKeyboardValue(e.currentTarget.value);}} onCompositionStart={()=>{composing.current=true;lastInput.current="";}} onCompositionEnd={e=>{composing.current=false;const value=e.currentTarget.value||e.data;if(value){lastInput.current=value;sendText(value);}setKeyboardBuffer("");e.currentTarget.value="";window.setTimeout(()=>{if(lastInput.current===value)lastInput.current="";},0);}} onKeyDown={e=>{if(["Enter","Backspace","Tab","Escape"].includes(e.key)){e.preventDefault();sendTextKey(e.key);setKeyboardBuffer("");lastInput.current="";}}} placeholder="Type to send to remote PC" autoFocus autoComplete="off" autoCorrect="off" autoCapitalize="off" spellCheck={false}/></div>}<div className="quick-shortcuts" aria-label="Mobile keyboard shortcuts"><button onClick={()=>runMobileShortcut("copy")}>Ctrl+C</button><button onClick={()=>runMobileShortcut("paste")}>Ctrl+V</button><button onClick={()=>runMobileShortcut("alt_tab")}>Alt+Tab</button><button onClick={()=>runMobileShortcut("show_desktop")}>Win+D</button><button onClick={()=>runMobileShortcut("escape")}>Esc</button></div><div className={"screen"+(privacyEnabled?" privacy-enabled":"")} ref={screenContainer}>{telemetryHudVisible&&<div className="telemetry-hud" role="status" aria-live="polite">FPS {telemetry.fps} Â· Ping {telemetry.ping_ms===null?"â€”":telemetry.ping_ms+" ms"} Â· â†‘ {telemetry.upload_kbps} KB/s Â· â†“ {telemetry.download_kbps} KB/s</div>}<canvas ref={canvas} onPointerMove={pointerMove} onPointerDown={e=>{e.currentTarget.focus();pointerDown(e);}} onPointerUp={pointerUp} onPointerCancel={pointerUp} onWheel={e=>{e.preventDefault();sendControl({event:"mouse_scroll",deltaX:e.deltaX,deltaY:e.deltaY});}} onContextMenu={e=>e.preventDefault()} onKeyDown={e=>{e.preventDefault();const key=remoteKey(e.key);if(!e.repeat){pressedKeys.current.add(key);sendControl({event:"key_down",key});}}} onKeyUp={e=>{e.preventDefault();const key=remoteKey(e.key);pressedKeys.current.delete(key);sendControl({event:"key_up",key});}} onBlur={()=>{for(const key of pressedKeys.current)sendControl({event:"key_up",key});pressedKeys.current.clear();}} style={{touchAction:"none",transform:"translate("+panX+"px, "+panY+"px) scale("+zoom+")",transformOrigin:"center center"}} tabIndex={0}/>{vCursor.visible&&<div className="virtual-cursor" style={(()=>{const c=canvas.current;if(!c)return {left:(vCursor.x*100)+"%",top:(vCursor.y*100)+"%"};return {left:(c.offsetLeft+vCursor.x*c.offsetWidth)+"px",top:(c.offsetTop+vCursor.y*c.offsetHeight)+"px"};})()} aria-hidden="true"><MousePointer2 size={18}/></div>}<span>{status} Â· {zoom.toFixed(1)}x</span></div><div className="transfer-tools"><div><b>Clipboard sync</b><textarea aria-label="Text to send to host clipboard" value={clipboardText} onChange={e=>setClipboardText(e.target.value)} placeholder="Send text to the host clipboard (64 KB max)"/><button className="secondary" onClick={sendClipboard}>Send clipboard &amp; paste</button></div><div><b>Received clipboard</b><textarea aria-label="Text received from host clipboard" readOnly value={remoteClipboard} placeholder="Text copied on the host appears here"/><button className="secondary" onClick={()=>void navigator.clipboard.writeText(remoteClipboard)} disabled={!remoteClipboard}>Copy received text</button></div><div><b>Resumable file transfer to host</b><input ref={fileInput} type="file"/><label><input type="checkbox" checked={useZstd} onChange={e=>setUseZstd(e.target.checked)}/> Zstandard compression (WASM)</label><button className="secondary" onClick={()=>void sendSelectedFile()}>Send selected file</button><button className="secondary" onClick={()=>setTransferPaused(v=>{if(v&&pendingFile.current)void uploadPendingFile(transferOffset.current);return !v;})} disabled={!pendingFile.current}>{transferPaused?"Resume":"Pause"} transfer</button><progress max="100" value={transferProgress}/><small>{transferProgress}% Â· {transferVerified?"SHA-256 verified":"Awaiting SHA-256 verification"} Â· {transferSpeed>0?(transferSpeed/1024).toFixed(1)+" KB/s":"â€”"} Â· Up to 5 GB; host consent required.</small></div>{transferStatus&&<small>{transferStatus}</small>}</div>{chatOpen&&<div className="chat-placeholder">Session chat UI is reserved for the next milestone.</div>}<div className="mobile-action-dock" aria-label="Remote control actions" style={{transform:"translate("+dockOffset.x+"px, "+dockOffset.y+"px)"}}><div className={dockOpen?"dock-grid open":"dock-grid"} aria-hidden={!dockOpen}><button onClick={()=>{setControl(v=>!v);setDockOpen(false);}} aria-pressed={control}><MousePointer2 size={18}/>Mouse Mode {control?"ON Â· Trackpad + Tap":"OFF"}</button><button onClick={()=>{setControl(true);const rc=vCursorRef.current;sendControl({event:"mouse_move",...rc},true);sendControl({event:"mouse_down",button:2,...rc},true);sendControl({event:"mouse_up",button:2},true);setDockOpen(false);}}><MousePointer2 size={18}/>Right-click</button><button onClick={()=>{setControl(true);sendControl({event:"mouse_scroll",deltaX:0,deltaY:-420},true);setDockOpen(false);}}><SlidersHorizontal size={18}/>Scroll Up</button><button onClick={()=>{setControl(true);sendControl({event:"mouse_scroll",deltaX:0,deltaY:420},true);setDockOpen(false);}}><SlidersHorizontal size={18}/>Scroll Down</button><button onClick={()=>{setKeyboardOpen(v=>!v);setDockOpen(false);}} aria-pressed={keyboardOpen}><Keyboard size={18}/>{keyboardOpen?"Close Keyboard":"Virtual Keyboard"}</button><button onClick={()=>{togglePrivacy();setDockOpen(false);}} aria-pressed={privacyEnabled}><ShieldCheck size={18}/>Privacy {privacyEnabled?"ON Â· BLACK":"OFF"}</button><button onClick={()=>{runMobileShortcut("copy");setDockOpen(false);}}>Ctrl+C</button><button onClick={()=>{runMobileShortcut("paste");setDockOpen(false);}}>Ctrl+V</button><button onClick={()=>{runMobileShortcut("alt_tab");setDockOpen(false);}}>Alt+Tab</button><button onClick={()=>{runMobileShortcut("show_desktop");setDockOpen(false);}}>Win+D</button><button onClick={()=>{runMobileShortcut("escape");setDockOpen(false);}}>Esc</button><button onClick={()=>{toggleLocalInputLock();setDockOpen(false);}}>{localInputLocked?"Unlock Host Input":"Lock Host Input"}</button><button onClick={()=>{requestHostAction("lock");setDockOpen(false);}}>Lock Windows</button><button onClick={()=>{requestHostAction("sleep");setDockOpen(false);}}>Sleep Host</button><button onClick={()=>{requestHostAction("restart");setDockOpen(false);}}>Restart Agent</button><button onClick={()=>{sendClipboard();setDockOpen(false);}}><Clipboard size={18}/>Clipboard Sync</button><button onClick={()=>{document.querySelector(".transfer-tools")?.scrollIntoView({behavior:"smooth",block:"center"});setDockOpen(false);}}><Folder size={18}/>File Transfer</button><button onClick={()=>{const target=screenContainer.current;if(target&&!document.fullscreenElement)void target.requestFullscreen?.();else if(document.fullscreenElement)void document.exitFullscreen();setDockOpen(false);}}><Monitor size={18}/>Fullscreen</button><button onClick={()=>{toggleRecording();setDockOpen(false);}}>{recordingActive?<Square size={18}/>:<Play size={18}/>} {recordingActive?"Stop Recording":"Start Recording"}</button><button onClick={()=>{sendWorkflowReplay();setDockOpen(false);}}><RefreshCw size={18}/>V2 AI Replay</button><button onClick={()=>{setActive("Workflow History");setDockOpen(false);}}><BookOpen size={18}/>Workflow Steps</button><button onClick={()=>{setActive("Community Library");void loadCommunity();setDockOpen(false);}}><Globe2 size={18}/>Community Library</button><button onClick={()=>{changeZoom(zoom+0.5);setDockOpen(false);}}><ZoomIn size={18}/>Zoom In</button><button onClick={()=>{changeZoom(zoom-0.5);setDockOpen(false);}}><ZoomOut size={18}/>Zoom Out</button><button onClick={()=>{changeZoom(1);setPanX(0);setPanY(0);setDockOpen(false);}}><Monitor size={18}/>Reset Zoom</button><button type="button" onClick={openWorkflowRunner}><Play size={18}/> Run Workflow</button><button onClick={()=>{setRecordingsOpen(true);requestRecordings();setDockOpen(false);}}><Video size={18}/>Recordings</button><button onClick={()=>{setRecordingSettingsOpen(true);setDockOpen(false);}}><SlidersHorizontal size={18}/>Recording Settings</button><button onClick={()=>{disconnect();setDockOpen(false);}}><X size={18}/>Disconnect</button></div><button className="dock-fab" aria-label="Open remote controls" aria-expanded={dockOpen} onPointerDown={handleDockPointerDown} onPointerMove={handleDockPointerMove} onPointerUp={handleDockPointerUp} onPointerCancel={handleDockPointerUp}><Menu size={22}/></button></div></article>}{convertedWorkflowId!==null&&<div className="recording-saved-banner" role="status"><div><b>Workflow saved successfully</b><small>It is available in My Workflow Library.</small></div><button className="primary" disabled={status!=="Connected (Live)"||runningWorkflowId!==null} onClick={()=>void runSavedWorkflow(convertedWorkflowId)}><Play size={14}/>{runningWorkflowId===convertedWorkflowId?"Running…":"Run Workflow"}</button><button className="secondary" onClick={()=>{setActive("Workflow History");setConvertedWorkflowId(null);}}>View Library</button><button className="recording-modal-close" onClick={()=>setConvertedWorkflowId(null)} aria-label="Dismiss workflow success"><X size={16}/></button></div>}{recordingReady?<div className="recording-saved-banner" role="status"><div><b>MP4 verified and ready</b><small>{recordingReady.filename} Â· {(recordingReady.blob.size/1048576).toFixed(1)} MB Â· SHA-256 verified</small></div><button className="primary" onClick={saveReadyRecording}>Save MP4 to this device</button><button className="secondary" onClick={()=>setRecordingReady(null)}>Dismiss</button></div>:savedRecording&&<div className="recording-saved-banner" role="status"><div><b>Recording saved on host</b><small>{savedRecording.filename||"Choose Keep / Download or Delete"}</small></div><button className="primary" disabled={!savedRecording.filename} onClick={()=>downloadHostRecording(savedRecording.filename)}>Keep / Download MP4</button><button className="secondary" disabled={!savedRecording.filename} onClick={()=>deleteHostRecording(savedRecording.filename)}>Delete Recording</button><button className="recording-modal-close" onClick={()=>setSavedRecording(null)} aria-label="Dismiss saved recording banner"><X size={16}/></button></div>}
  {workflowRunnerOpen&&<div className="recording-modal-backdrop" role="presentation" onClick={()=>setWorkflowRunnerOpen(false)}><section className="recording-modal recordings-manager" role="dialog" aria-modal="true" aria-label="Run Workflow" onClick={e=>e.stopPropagation()}><button className="recording-modal-close" onClick={()=>setWorkflowRunnerOpen(false)} aria-label="Close Run Workflow"><X size={18}/></button><h2>Run Workflow</h2><p>{status==="Connected (Live)"?"Runs a saved workflow on the connected Windows host. No recording is needed.":"Connect to a host and get it approved, then press Play."}</p>{workflowMessage&&<p role="status">{workflowMessage}</p>}{savedWorkflows.length===0?<p className="hint">No saved workflows yet.</p>:savedWorkflows.map(item=><div className="device" key={item.id}><BookOpen size={18}/><div><b>{item.name}</b><small>{item.step_count} steps</small></div><button className="primary" disabled={user.role==="read_only"||status!=="Connected (Live)"||runningWorkflowId!==null} onClick={()=>void runSavedWorkflow(item.id)}><Play size={14}/>{runningWorkflowId===item.id?"Running":"Play"}</button></div>)}<button className="secondary" onClick={()=>void loadSavedWorkflows()}><RefreshCw size={14}/> Refresh list</button></section></div>}
 {recordingsOpen&&<div className="recording-modal-backdrop" role="presentation" onClick={()=>setRecordingsOpen(false)}><section className="recording-modal recordings-manager" role="dialog" aria-modal="true" aria-labelledby="recordings-title" onClick={e=>e.stopPropagation()}><button className="recording-modal-close" onClick={()=>setRecordingsOpen(false)} aria-label="Close recordings"><X size={18}/></button><h2 id="recordings-title">Host Recordings</h2><p>Completed MP4 files stored on the approved host.</p><button className="secondary" onClick={requestRecordings}><RefreshCw size={14}/> Refresh</button>{recordings.length===0?<p>No completed recordings found.</p>:recordings.map(item=><div className="recording-row" key={item.filename}><div><b>{item.filename}</b><small>{(Number(item.size_bytes)/1048576).toFixed(1)} MB Â· {new Date(Number(item.modified_at)*1000).toLocaleString()}</small><small className="recording-hash">{item.sha256}</small></div><button className="secondary" onClick={()=>downloadHostRecording(item.filename)}>Download</button><button className="secondary" title={item.has_workflow_events?"Convert recorded controls into workflow JSON":"No captured control-event sidecar"} disabled={!item.has_workflow_events||convertingRecording===item.filename} onClick={()=>convertHostRecording(item.filename)}>{convertingRecording===item.filename?"Converting…":"Convert to Workflow"}</button><button className="secondary" onClick={()=>deleteHostRecording(item.filename)}>Delete</button></div>)}</section></div>}
 {recordingSettingsOpen&&<div className="recording-modal-backdrop" role="presentation" onClick={()=>setRecordingSettingsOpen(false)}><section className="recording-modal" role="dialog" aria-modal="true" aria-labelledby="recording-settings-title" onClick={e=>e.stopPropagation()}><button className="recording-modal-close" onClick={()=>setRecordingSettingsOpen(false)} aria-label="Close settings"><X size={18}/></button><h2 id="recording-settings-title">Recording &amp; Storage Settings</h2><p>Video recording is off until you explicitly select Start Recording.</p><label htmlFor="recording-max-minutes">Maximum duration (minutes)</label><input id="recording-max-minutes" name="recordingMaxMinutes" type="number" min="1" max="240" value={recordingMaxMinutes} onChange={e=>setRecordingMaxMinutes(Math.max(1,Math.min(240,Number(e.target.value)||1)))}/><label htmlFor="recording-retention">Keep last N recordings</label><input id="recording-retention" name="recordingRetention" type="number" min="1" max="100" value={recordingRetention} onChange={e=>setRecordingRetention(Math.max(1,Math.min(100,Number(e.target.value)||1)))}/><label htmlFor="recording-storage-mb">Storage cap (MB)</label><input id="recording-storage-mb" name="recordingStorageMb" type="number" min="100" max="20480" value={recordingStorageMb} onChange={e=>setRecordingStorageMb(Math.max(100,Math.min(20480,Number(e.target.value)||100)))}/><p className="recording-local-note">Save Locally is the only available video destination. Community publishing is not enabled for MP4 files.</p><button className="primary wide" onClick={()=>{localStorage.setItem("rdp-recording-settings",JSON.stringify({maxMinutes:recordingMaxMinutes,retention:recordingRetention,storageMb:recordingStorageMb}));setRecordingSettingsOpen(false);setToast("Recording settings saved for this viewer.");}}>Save Settings</button></section></div>}
 {error&&<div className="error">{error}</div>}</section><footer>Remote Desk Pro <b>0.1.0</b><span><ShieldCheck size={13}/> Secure workspace</span></footer></main></div>;
}
