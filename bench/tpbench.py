#!/usr/bin/env python3
"""Throughput + sustained decode bench over the OpenAI API (SSE), single user.

Measures: TTFT, prefill, sustained decode tok/s (excluding TTFT), total time, usage.
Outputs raw JSONL + medians.
"""
import json, sys, time, statistics, argparse, urllib.request, os
import benchconfig as bc

def stream_chat(base, key, body, timeout=1800):
    req = urllib.request.Request(base.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode(), headers={"Content-Type": "application/json",
        "Authorization": "Bearer " + key, "Accept": "text/event-stream"})
    t0 = time.time(); t_first = None; n = 0; last_t = t0; gaps = []
    with urllib.request.urlopen(req, timeout=timeout) as r:
        for raw in r:
            line = raw.decode("utf-8", "ignore").strip()
            if not line.startswith("data: "): continue
            payload = line[6:]
            if payload == "[DONE]": break
            try: d = json.loads(payload)
            except Exception: continue
            ch = d.get("choices") or [{}]
            delta = ch[0].get("delta") or {}
            piece = (delta.get("content") or "") + (delta.get("reasoning_content") or "")
            if piece:
                now = time.time()
                if t_first is None: t_first = now
                else: gaps.append(now - last_t)
                last_t = now; n += 1
            if d.get("usage"): usage = d["usage"]
    t_end = time.time()
    return dict(n_chunks=n, ttft=None if t_first is None else t_first - t0,
                decode_span=None if t_first is None else last_t - t_first,
                total=t_end - t0, usage=locals().get("usage"))

PROMPTS = {
 "zh_qa":   "请从多个角度详细论述：为什么分布式训练大语言模型时，通信开销会成为主要瓶颈？请展开分析，不少于 800 字。",
 "en_qa":   "Write a detailed essay (at least 700 words) on how speculative decoding affects GPU utilization and memory traffic in LLM serving, covering drafter choice, acceptance rates and verification batching.",
 "code_gen": "Write a production-quality Python module implementing a thread-safe LRU cache with TTL, async support, metrics hooks, and 25+ unit tests using pytest. Output only code.",
 "json_struct": "Generate a JSON array of 40 realistic but distinct 'orders', each with id, sku, qty, price, currency, status, created_at, and nested customer {name, email, tier}. Output only valid JSON.",
}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=bc.BASE)
    ap.add_argument("--key", default="")
    ap.add_argument("--model", default=bc.MODEL)
    ap.add_argument("--tag", default="run")
    ap.add_argument("--effort", default="off")
    ap.add_argument("--max-tokens", type=int, default=512)
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--long-tokens", default="")   # comma list, e.g. 8192,32768,65536,120000
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    if not a.key:
        a.key = bc.api_key()
    out = []
    names = [n for n in PROMPTS if not a.only or n in a.only.split(",")]
    def run_one(name, prompt, ctx):
        body = {"model": a.model, "messages": [{"role": "user", "content": prompt}],
                "max_tokens": a.max_tokens, "temperature": 0.6, "top_p": 0.95,
                "chat_template_kwargs": {"reasoning_effort": a.effort},
                "stream": True, "stream_options": {"include_usage": True}}
        r = dict(task=name, ctx=ctx, **stream_chat(a.base, a.key, body))
        r["decode_tps"] = None if not r["decode_span"] or r["n_chunks"] < 3 else (r["n_chunks"] - 1) / r["decode_span"]
        pt = (r["usage"] or {}).get("prompt_tokens")
        r["prefill_tps"] = None if not pt or not r["ttft"] else pt / r["ttft"]
        return r
    for name in names:
        for _ in range(a.repeat):
            out.append(run_one(name, PROMPTS[name], 0))
    # long-context variants: pad to approximate token count using a fact + question at the end
    if a.long_tokens:
        pad = ("分布式推理系统需要在显存、算力、带宽与能耗之间权衡。工程质量体现在可复现的基准、稳定的吞吐和对长上下文的可靠支持上。")
        for lt in [int(x) for x in a.long_tokens.split(",")]:
            n = int(lt * 1.55 / len(pad))
            ctx = "".join([pad] * n)
            prompt = ctx + "\n\n请用不少于 400 字，总结上面这段材料的主旨，并给出三条工程建议。"
            for _ in range(a.repeat):
                out.append(run_one(f"long_{lt}", prompt, lt))
    path = os.path.join(bc.ensure_out(), f"tp-{a.tag}.json")
    json.dump(out, open(path, "w"), ensure_ascii=False, indent=1)
    keys = sorted({(r["task"]) for r in out})
    for k in keys:
        rs = [r for r in out if r["task"] == k]
        tp = [r["decode_tps"] for r in rs if r.get("decode_tps")]
        tt = [r["ttft"] for r in rs if r.get("ttft") is not None]
        pf = [r["prefill_tps"] for r in rs if r.get("prefill_tps")]
        print(f"{k:14s} n={len(rs)} decode_med={statistics.median(tp):7.2f} (min {min(tp):7.2f}) "
              f"ttft_med={statistics.median(tt):7.2f}s prefill_med={statistics.median(pf) if pf else float('nan'):7.0f}tok/s "
              f"chunks={[r['n_chunks'] for r in rs]}")
    print("saved", path)

if __name__ == "__main__":
    main()
