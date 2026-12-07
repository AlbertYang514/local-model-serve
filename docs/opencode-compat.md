# Real OpenCode client compatibility

Tested with **OpenCode v2.4.5** (macOS desktop bundle, `opencode-cli`) against an
isolated llama-server on the inference host, reached through a local SSH port
forward. Production nginx, the reverse tunnel and the API key were not touched.

## Provider configuration used

```json
{
  "$schema": "https://opencode.ai/config.json",
  "model": "local/qwen4-35b-a3b",
  "provider": {
    "local": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "Local Qwen4",
      "options": {
        "baseURL": "http://127.0.0.1:18090/v1",
        "apiKey": "local-test"
      },
      "models": {
        "qwen4-35b-a3b": {
          "name": "Qwen4 35B A3B local",
          "tool_call": true,
          "reasoning": true
        }
      }
    }
  }
}
```

OpenCode V2 reads the `provider` block and the model id is
`local/qwen4-35b-a3b`. The provider is OpenAI-compatible; no custom adapter is
needed. The same shape can point at the public endpoint.

## Results

| Check | Result | Evidence |
|---|---|---|
| Provider/model discovery | pass | `opencode models` lists `local/qwen4-35b-a3b` |
| API key header | pass | llama-server accepted the configured key |
| Non-streaming request | pass | `1+1 等于 2。` |
| Streaming / JSON event output | pass | `--format json` emitted `step_start`, `text`, `step_finish` |
| Tool call | pass | `read` tool called with correct `path`, result returned to model |
| Tool result round-trip | pass | model answered `BANANA-42` after reading the file |
| Multi-turn session | pass | `--continue` answered a follow-up from session history |
| Prompt cache reuse | pass | `cache.read` grew to ~5.2K tokens across turns |
| Reasoning effort | not sent by default | `reasoning: 0` in OpenCode usage; requests still work |
| `reasoning_effort=off` | **fixed** | with the patched template: HTTP 200, thinking off |

The tool test in full:

```
tool_use  read  {"path":"/private/tmp/oc-test/secret.txt"}
result    Read file ..., 1: BANANA-42
assistant BANANA-42
```

## Tool calling with reasoning disabled

OpenCode v2.4.5 did not send `reasoning_effort` in these runs (`reasoning: 0` in
the usage block), and the tool call still succeeded 1/1. This does not reproduce
the earlier "0/9 tools without reasoning" result, which came from an explicit
`enable_thinking=false` request. It means the two cases must be kept separate:

* **OpenCode default**: no `reasoning_effort`, tool call works.
* **Explicit `reasoning_effort=off`**: HTTP 200 with the patched deployment
  template; thinking is disabled.
* **Explicit `enable_thinking=false`**: API 200, but tool reliability is lower in
  the earlier capability tests.

## The `reasoning_effort=off` fix

The bare engine's embedded template raises on `reasoning_effort=off`. Production
passes `config/chat-template-qwen4.jinja`, which treats an explicit `off` as
"disable thinking" instead of an error. Verified on the same engine:

```
POST /v1/chat/completions
{"chat_template_kwargs":{"reasoning_effort":"off"}, ...}
-> HTTP 200, message.content = "391", reasoning_content = null
```

`enable_thinking=false` also returns 200 with no reasoning. `reasoning_effort=low`
still returns reasoning content. OpenCode v2.4.5 does not send the parameter by
default; both paths work.

## Notes for agent workloads

* OpenCode sends a ~5K-token system/tool prompt and then many short turns. MTP
  acceptance is high on these (68–78% measured), so they decode at 130–160 tok/s
  even though the neutral long-context benchmark is much slower.
* Prompt caching is doing real work: later turns reuse ~5.2K cached tokens, so
  TTFT stays low.
* The model is text-only in this engine build; image attachments are not
  supported.
