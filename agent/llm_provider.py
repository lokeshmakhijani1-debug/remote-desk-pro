"""Configurable vision adapter; Ollama is the default local provider."""
import base64,json,os,re
from io import BytesIO
from urllib.request import Request,urlopen
class VisionProviderError(RuntimeError): pass
class VisionProvider:
 def __init__(self):
  self.provider=os.getenv("RDP_VISION_PROVIDER","ollama").lower()
  self.model=os.getenv("RDP_VISION_MODEL","moondream" if self.provider=="ollama" else "gpt-4o-mini")
  self.timeout=max(2,min(int(os.getenv("RDP_VISION_TIMEOUT","18")),60))
 def capture(self):
  import mss
  from PIL import Image,ImageDraw
  with mss.mss() as s:
   m=s.monitors[1]; g=s.grab(m); im=Image.frombytes("RGB",g.size,g.rgb)
  scale=min(1,1280/max(1,im.width))
  if scale<1: im=im.resize((int(im.width*scale),int(im.height*scale)))
  d=ImageDraw.Draw(im)
  try:
   from pywinauto import Desktop
   for w in Desktop(backend="uia").windows():
    for c in w.descendants():
     try:
      n=str(c.element_info.name or "").lower()
      if c.element_info.control_type=="Edit" and any(k in n for k in ("password","token","secret","otp")):
       r=c.rectangle(); d.rectangle(tuple(int(v*scale) for v in (r.left,r.top,r.right,r.bottom)),fill="black")
     except Exception: pass
  except Exception: pass
  # OCR redaction is applied to the downscaled image before any cloud upload.
  try:
   import pytesseract
   from pytesseract import Output
   from PIL import ImageDraw
   draw=ImageDraw.Draw(im)
   data=pytesseract.image_to_data(im,output_type=Output.DICT)
   sensitive=re.compile(r"(?i)(password|passcode|secret|token|otp|api.?key|\d{6}|\d{13,19})")
   for i,word in enumerate(data.get("text",[])):
    if sensitive.search(str(word or "")):
     x,y,w,h=[int(data[k][i]) for k in ("left","top","width","height")]
     draw.rectangle((max(0,x-5),max(0,y-3),min(im.width,x+w+90),min(im.height,y+h+4)),fill="black")
  except Exception: pass
  b=BytesIO(); im.save(b,format="JPEG",quality=70)
  return base64.b64encode(b.getvalue()).decode(),(im.width,im.height)
 def analyze(self,image,prompt):
  if self.provider=="ollama":
   url=os.getenv("RDP_OLLAMA_URL","http://localhost:11434").rstrip("/")+"/api/generate"
   payload={"model":self.model,"prompt":prompt,"images":[image],"stream":False,"format":"json","options":{"temperature":0,"num_ctx":4096}}
   headers={}
  else:
   key=os.getenv({"openai":"OPENAI_API_KEY","groq":"GROQ_API_KEY","gemini":"GEMINI_API_KEY"}.get(self.provider,""))
   if not key: raise VisionProviderError("Vision API key missing")
   if self.provider=="gemini":
    url=f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
    payload={"contents":[{"parts":[{"text":prompt},{"inline_data":{"mime_type":"image/jpeg","data":image}}]}],"generationConfig":{"responseMimeType":"application/json"}}
    headers={"x-goog-api-key":key}
   else:
    base=os.getenv("OPENAI_BASE_URL","https://api.openai.com/v1") if self.provider=="openai" else os.getenv("GROQ_BASE_URL","https://api.groq.com/openai/v1")
    url=base.rstrip("/")+"/chat/completions"; headers={"Authorization":"Bearer "+key}
    payload={"model":self.model,"response_format":{"type":"json_object"},"messages":[{"role":"user","content":[{"type":"text","text":prompt},{"type":"image_url","image_url":{"url":"data:image/jpeg;base64,"+image}}]}]}
  req=Request(url,data=json.dumps(payload).encode(),headers={"Content-Type":"application/json",**headers})
  try:
   with urlopen(req,timeout=self.timeout) as r: data=json.loads(r.read(4000000))
   raw=data.get("response","") if self.provider=="ollama" else (data["candidates"][0]["content"]["parts"][0]["text"] if self.provider=="gemini" else data["choices"][0]["message"]["content"])
   result=json.loads(raw)
  except Exception as e: raise VisionProviderError(str(e)[:160]) from e
  if not isinstance(result,dict): raise VisionProviderError("Vision response must be JSON object")
  return result
 def resolve_target(self,intent):
  image,size=self.capture()
  result=self.analyze(image,'Locate '+str(intent)[:300]+'. JSON: {"target_found":true,"confidence":0.0,"bbox":[x1,y1,x2,y2],"center":[x,y]}. normalized coordinates.')
  b=result.get("bbox"); c=result.get("center")
  if isinstance(b,list) and len(b)==4: x,y=(b[0]+b[2])/2,(b[1]+b[3])/2
  elif isinstance(c,list) and len(c)==2: x,y=c
  else: return {"found":False}
  if not all(isinstance(v,(int,float)) and 0<=v<=1 for v in (x,y)): return {"found":False}
  return {"found":bool(result.get("target_found",True)),"x":x,"y":y,"confidence":float(result.get("confidence",0) or 0),"screen_size":size}
