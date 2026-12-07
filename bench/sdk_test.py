#!/usr/bin/env python3
"""OpenAI Python SDK compatibility: models, chat, streaming, tools, JSON mode, multi-turn."""
import json
from openai import OpenAI

import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import benchconfig as bc
MODEL_ID = bc.MODEL
BASE = bc.BASE
KEY = bc.api_key()
c = OpenAI(base_url=BASE, api_key=KEY, timeout=300)
res = {}

m = c.models.list()
res["models"] = [x.id for x in m.data]

r = c.chat.completions.create(model=MODEL_ID, max_tokens=64,
        messages=[{"role": "user", "content": "用一个词回答：法国的首都是？"}],
        extra_body={"chat_template_kwargs": {"reasoning_effort": "low"}})
res["chat"] = {"content": (r.choices[0].message.content or "")[:80], "usage": r.usage.model_dump()}

stream = c.chat.completions.create(model=MODEL_ID, max_tokens=64, stream=True,
        messages=[{"role": "user", "content": "数到五"}],
        extra_body={"chat_template_kwargs": {"reasoning_effort": "low"}})
pieces = 0
for ch in stream:
    d = ch.choices[0].delta if ch.choices else None
    if d and (d.content or getattr(d, "reasoning_content", None)):
        pieces += 1
res["stream"] = pieces

tools = [{"type": "function", "function": {"name": "get_weather", "description": "weather",
          "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}]
r = c.chat.completions.create(model=MODEL_ID, max_tokens=300, tools=tools,
        messages=[{"role": "user", "content": "北京天气怎么样？"}],
        extra_body={"chat_template_kwargs": {"reasoning_effort": "low"}})
tc = r.choices[0].message.tool_calls or []
res["tools"] = [{"name": t.function.name, "args": t.function.arguments} for t in tc]

r = c.chat.completions.create(model=MODEL_ID, max_tokens=300,
        messages=[{"role": "user", "content": "输出一个 JSON：名称 name，版本 version(1.2.3)"}],
        response_format={"type": "json_object"},
        extra_body={"chat_template_kwargs": {"reasoning_effort": "low"}})
try:
    json.loads(r.choices[0].message.content)
    res["json"] = "parsed"
except Exception as e:
    res["json"] = "FAIL " + str(e)[:80]

r = c.chat.completions.create(model=MODEL_ID, max_tokens=200,
        messages=[{"role": "user", "content": "我叫阿明，记住这个。"},
                  {"role": "assistant", "content": "好的，阿明。"},
                  {"role": "user", "content": "我叫什么？只回答名字。"}],
        extra_body={"chat_template_kwargs": {"reasoning_effort": "low"}})
res["multiturn"] = (r.choices[0].message.content or "")[:40]
print(json.dumps(res, ensure_ascii=False, indent=1))
