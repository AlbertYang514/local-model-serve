#!/usr/bin/env python3
"""Qwen4-35B-A3B capability bench (deterministic grading) against an OpenAI-compatible endpoint."""
import json, re, sys, time, statistics, urllib.request, argparse, os
import benchconfig as bc

def post(base, key, body, timeout=900):
    req = urllib.request.Request(base.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode(), headers={"Content-Type": "application/json",
        "Authorization": "Bearer " + key})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read())
    return d, time.time() - t0

TASKS = {
 "zh_math":   dict(prompt="一个水池有甲乙两个进水管。甲管单独注满需 6 小时，乙管单独注满需 9 小时，池底有一个排水管单独排空需 18 小时。三管同时打开，几小时注满？只给出最终数值（带“小时”）。", check=lambda s: "4.5" in s or "9/2" in s, expect="4.5 小时"),
 "en_reason": dict(prompt="A train travels 120 km at 80 km/h and then 90 km at 45 km/h. What is the average speed for the whole trip in km/h? Answer with the number only.", check=lambda s: "60" in s and "65" not in s, expect="60"),
 "code_fix":  dict(prompt="Fix the bug in this Python function so it returns the n-th Fibonacci number (F(0)=0,F(1)=1) without recursion. Output ONLY the fixed function in a python code block.\n\n```python\ndef fib(n):\n    a, b = 0, 1\n    for _ in range(n):\n        a, b = b, a\n    return a\n```",
                   check=lambda s: (lambda code: ("range(n)" in code or "range(1, n+1)" in code) and "a + b" in code)(s), expect="b, a+b inside loop"),
 "json_out":  dict(prompt='Return ONLY a JSON object (no markdown fence, no prose) with keys: "name" (string), "version" (semver string like "1.2.3"), "tags" (array of 3 lowercase strings), "active" (boolean). Invent plausible values.', check=None, expect="strict JSON"),
 "tool_call": dict(prompt="Use the get_weather tool to get the weather for Tokyo and also call search_web for 'tokyo marathon date'.", tools=[
        {"type":"function","function":{"name":"get_weather","description":"Get weather","parameters":{"type":"object","properties":{"city":{"type":"string"}},"required":["city"]}}},
        {"type":"function","function":{"name":"search_web","description":"Search","parameters":{"type":"object","properties":{"query":{"type":"string"}},"required":["query"]}}}],
        check=None, expect="2 tool_calls"),
 "long_recall": dict(needle="PURPLE-ELEPHANT-7731", prompt=None, check=None, expect="needle recall at depth"),
}

PAD_SENT = ("近年来，分布式推理系统在大规模语言模型部署中扮演越来越重要的角色。工程团队需要综合考虑显存占用、计算吞吐、"
            "网络带宽与能耗成本，并在这些因素之间做出权衡。下面是一段用来填充上下文长度的说明文字，它本身不包含任何需要记忆的关键信息。")

def build_long(ctx_tokens, needle):
    # ~1.2 chinese chars/token for this text; place needle at 50% depth
    chars = int(ctx_tokens * 1.6)
    n = max(1, chars // len(PAD_SENT))
    parts = [PAD_SENT] * n
    mid = n // 2
    parts.insert(mid, f"\n【重要事实】本次会议的项目代号是 {needle}，请记住它。\n")
    parts.append(f"\n问题：上文提到的项目代号是什么？只回答代号本身。\n")
    return "".join(parts)

def grade_json(s):
    s2 = re.sub(r"^```(json)?|```$", "", s.strip(), flags=re.M).strip()
    try:
        o = json.loads(s2)
        return isinstance(o.get("name"), str) and re.fullmatch(r"\d+\.\d+\.\d+", str(o.get("version",""))) and isinstance(o.get("tags"), list) and len(o["tags"]) == 3 and isinstance(o.get("active"), bool), o
    except Exception as e:
        return False, str(e)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=bc.BASE)
    ap.add_argument("--key", default="")
    ap.add_argument("--model", default=bc.MODEL)
    ap.add_argument("--tag", default="run")
    ap.add_argument("--effort", default="off")
    ap.add_argument("--long-tokens", type=int, nargs="*", default=[])
    ap.add_argument("--max-tokens", type=int, default=1024)
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    if not a.key:
        a.key = bc.api_key()
    res = []
    for name, t in TASKS.items():
        if a.only and name not in a.only.split(","): continue
        if name == "long_recall" and not a.long_tokens: continue
        runs = a.long_tokens if name == "long_recall" else [0]
        for lt in runs:
            prompt = t["prompt"] if name != "long_recall" else build_long(lt, t["needle"])
            body = {"model": a.model, "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": a.max_tokens if name != "long_recall" else 64,
                    "temperature": 0.6, "top_p": 0.95,
                    "chat_template_kwargs": {"reasoning_effort": a.effort}}
            if "tools" in t: body["tools"] = t["tools"]; body["tool_choice"] = "auto"
            try:
                d, dt = post(a.base, a.key, body)
                ch = d["choices"][0]["message"]
                content = ch.get("content") or ""
                reasoning = ch.get("reasoning_content") or ""
                u = d.get("usage", {})
                got = ""
                if name == "json_out":
                    ok, info = grade_json(content)
                elif name == "tool_call":
                    tcs = ch.get("tool_calls") or []
                    names = sorted(x["function"]["name"] for x in tcs)
                    ok = names == ["get_weather", "search_web"]
                    info = [{"name": x["function"]["name"], "args": x["function"]["arguments"]} for x in tcs]
                elif name == "long_recall":
                    ok = t["needle"] in content
                    info = content[:120]
                else:
                    ok = t["check"](content + "\n" + reasoning if name != "zh_math" else content)
                    info = content[:160].replace("\n", " ")
                res.append(dict(task=name, ctx=lt, ok=bool(ok), sec=round(dt, 2),
                                prompt_tokens=u.get("prompt_tokens"), completion_tokens=u.get("completion_tokens"),
                                reasoning_chars=len(reasoning), expect=t["expect"], got=info))
            except Exception as e:
                res.append(dict(task=name, ctx=lt, ok=False, err=str(e)[:200]))
            print(json.dumps(res[-1], ensure_ascii=False), flush=True)
    out = os.path.join(bc.ensure_out(), f"cap-{a.tag}.json")
    json.dump(res, open(out, "w"), ensure_ascii=False, indent=1)
    passed = sum(1 for r in res if r.get("ok"))
    print(f"\nPASS {passed}/{len(res)}  -> {out}")

if __name__ == "__main__":
    main()
