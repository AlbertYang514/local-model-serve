#!/usr/bin/env python3
"""Soak test: N sequential requests, 4-client bursts, cancellations; sample RSS/VRAM."""
import json, time, threading, subprocess
from openai import OpenAI
import os, sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import benchconfig as bc
K = bc.api_key()
c = OpenAI(base_url=bc.BASE, api_key=K, timeout=300)
UUID = bc.GPU

def sample(tag):
    vram = subprocess.run(["nvidia-smi", "-i", UUID, "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                          capture_output=True, text=True).stdout.strip()
    rss = subprocess.run(f"systemctl --user show {bc.UNIT} -p MemoryCurrent --value", shell=True,
                         capture_output=True, text=True).stdout.strip()
    return dict(tag=tag, vram_mib=int(vram or 0), cgroup_mib=round(int(rss or 0) / 1048576, 1), t=round(time.time()))

def call(i, out):
    try:
        r = c.chat.completions.create(model=bc.MODEL, max_tokens=160,
            messages=[{"role": "user", "content": f"[{i}] 用两句话解释什么是 TCP 拥塞控制。"}],
            extra_body={"chat_template_kwargs": {"reasoning_effort": "low"}})
        out[i] = len(r.choices[0].message.content or "")
    except Exception as e:
        out[i] = "ERR:" + str(e)[:60]

def cancel_test():
    """Open a stream and drop it mid-way, then verify the server still serves."""
    s = c.chat.completions.create(model=bc.MODEL, max_tokens=2000, stream=True,
        messages=[{"role": "user", "content": "写一篇很长的文章。"}])
    n = 0
    for ch in s:
        n += 1
        if n > 20:
            s.close()
            break
    return n

log = [sample("start")]
t0 = time.time()
ok = bad = 0
for i in range(40):
    o = {}
    call(i, o)
    if str(o.get(i, "")).isdigit(): ok += 1
    else: bad += 1
    if i % 10 == 9: log.append(sample(f"seq{i+1}"))
# 4-client bursts
for b in range(5):
    o = {}; th = [threading.Thread(target=call, args=(1000 * b + j, o)) for j in range(4)]
    [t.start() for t in th]; [t.join() for t in th]
    ok += sum(1 for v in o.values() if str(v).isdigit()); bad += sum(1 for v in o.values() if not str(v).isdigit())
    log.append(sample(f"burst{b+1}"))
# cancellations
cancelled = []
for _ in range(3):
    cancelled.append(cancel_test())
log.append(sample("after_cancel"))
o = {}; call(9999, o)
log.append(sample("end"))
print(json.dumps(dict(ok=ok, bad=bad, cancelled=cancelled, wall_s=round(time.time() - t0, 1),
                      final_call_ok=str(o.get(9999, "")).isdigit(), samples=log), indent=1))
