import json,time,threading,sys
from openai import OpenAI
import os,sys,pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import benchconfig as bc
K=bc.api_key()
c=OpenAI(base_url=bc.BASE,api_key=K,timeout=600)
def one(i,out):
    t0=time.time(); first=None; n=0
    s=c.chat.completions.create(model=bc.MODEL,max_tokens=300,stream=True,
        messages=[{"role":"user","content":f"第{i}号：请写一段不少于300字的科普短文，主题是黑洞。"}],
        extra_body={"chat_template_kwargs":{"reasoning_effort":"low"}})
    for ch in s:
        d=ch.choices[0].delta if ch.choices else None
        if d and (d.content or getattr(d,"reasoning_content",None)):
            if first is None: first=time.time()
            n+=1
    t=time.time(); out[i]=dict(n=n,ttft=(first-t0) if first else None,total=t-t0)
for k in (1,2,4):
    out={}; err=[]
    def w(i):
        try: one(i,out)
        except Exception as e: err.append(str(e)[:120])
    th=[threading.Thread(target=w,args=(i,)) for i in range(k)]
    t0=time.time()
    [t.start() for t in th]; [t.join() for t in th]
    wall=time.time()-t0
    tot=sum(v["n"] for v in out.values())
    print(json.dumps(dict(clients=k,ok=len(out),errors=err,wall=round(wall,1),
        per_client_tps={i:round(v["n"]/(v["total"]-v["ttft"]),1) for i,v in out.items() if v["ttft"]},
        agg_tps=round(tot/wall,1),ttft=[round(v["ttft"],2) for v in out.values() if v["ttft"]]),ensure_ascii=False),flush=True)
