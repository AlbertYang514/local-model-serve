[中文](#中文) | [English](#english)

<a id="中文"></a>

# local-model-serve

面向单张 16 GB 消费级 GPU 的轻量级大模型推理系统。以 RTX 5060 Ti 16 GB 为基准，运行 **Qwen4-35B-A3B**（35B 总参数、3B 激活的 MoE 模型），通过 **Auto Profile** 自动调度提供最高 **1,048,576 tokens** 上下文、MTP 投机解码和 OpenAI 兼容 API。

客户端只看到一个 Model ID、一个 API 地址和 1,048,576 的上下文容量。系统默认启动 128K 高性能实例；请求的“输入 tokens + 预留输出 tokens”超过 131,072 时自动切到 1M 实例，短请求再切回 128K。切换前把推理状态保存到 RAM（tmpfs），新实例恢复主 KV、QSA 索引器、Gated DeltaNet 循环状态和 MTP 草稿状态，尽量只重算新增 tokens。

## 核心特性

- **单卡 16 GB**：RTX 5060 Ti / Blackwell sm_120，第二张 GPU 始终 18 MiB。
- **35B MoE**：Qwen4-35B-A3B，Q2_K_XL，256 专家 top-8。
- **Auto Profile**：默认 128K，超过 131,072 总预算自动切 1M，5 秒驻留后短请求回切 128K。
- **统一 1M 容量**：`/v1/models` 始终返回 `n_ctx=1048576`；超过 1M 预算返回 HTTP 400。
- **真实长上下文**：1,039,856 tokens 双针召回（25%/75% 深度）全部命中。
- **128K 高性能模式**：短上下文生成 **121–159 tok/s**，106K 深度约 69 tok/s（旧 Q8_0 K/Q4_0 V 测量配置；当前 Profile 已统一 Q4_0）。
- **1M 模式**：实测显存 **15.11 GB**，prefill **300.2 tok/s**，decode **12.8 tok/s**，MTP 接受率 77.8%。
- **跨 Profile 缓存迁移**：128K→1M 命中 5,678 tokens、仅重算 19；1M→128K 命中 5,664 tokens、仅重算 19。
- **CPU/GPU 异构推理**：专家、PLE 表、1M 模式输出矩阵按需放在 CPU。
- **QSA 稀疏注意力**：量化 top-k mask 成本，用 ubatch、KV 类型和 Q4_0 统一控制预算。
- **MTP 投机解码**：1M 深度 77.8% 接受率，128K 短上下文 71–78%。
- **BF16 PLE**：40.96 GB n-gram 表按 token 触碰，不整体占显存。
- **OpenAI 兼容 API**：流式、工具调用、`reasoning_effort`、客户端取消。
- **严格隔离**：`model start/stop` 每次密码认证，cgroup 64 GiB、无 swap、GPU UUID 绑定、设备白名单。

## 实测性能

同一台机器：RTX 5060 Ti 16 GB、Ryzen 9 9950X、123 GiB RAM、Ubuntu 24.04、CUDA 13、llama.cpp `1.1.1-dev`。服务运行在 64 GiB cgroup、`MemorySwapMax=0` 下。

### 128K 高性能模式（默认启动）

配置：`ctx=131072`，**Q4_0 K / Q4_0 V**，Q4_0 draft KV，MTP n-max 2，单 slot（当前 Profile）。

> 测量配置说明：本节 121–159 tok/s、106K 69 tok/s、约 15.5 GB 的数据来自统一前的 **Q8_0 K / Q4_0 V + Q8_0 draft** 配置；当前 128K Profile 为保证跨 Profile 状态兼容已统一为 Q4_0/Q4_0，未重新跑分。

| 短上下文任务（512 tokens） | decode tok/s |
|---|---:|
| 中文问答 | 121.7 |
| 英文问答 | 120.2 |
| 代码生成 | 145.5 |
| JSON 结构 | 159.4 |

| Prompt 深度 | 无投机 | MTP n-max 2 |
|---:|---:|---:|
| 8K | 91.2 | 119.1 |
| 32K | 76.1 | 101.3 |
| 64K | 62.8 | 86.8 |
| ~106K | 49.0 | 69.3 |

约 100K prompt 的 prefill 约 2,294 tok/s；128K + MTP 显存约 15.5 GB（旧 Q8/Q4 测量配置）。

### 1M 超长上下文模式

配置：`ctx=1048576`，Q4_0 K / Q4_0 V，ubatch 256，MTP n-max 2，draft Q4_0，`--cpu-moe`，输出矩阵在 CPU，无专家缓存。

| 指标 | 实测 |
|---|---:|
| 输入 tokens | **1,039,856** |
| 双针召回（25% / 75%） | **2/2** |
| prefill | **300.2 tok/s** |
| TTFT | **3,464.8 s（57.7 分钟）** |
| 1M 深度 decode | **12.8 tok/s** |
| MTP 接受率 | **77.8%** |
| 显存 | **15.11 GB** |
| 进程 RSS / cgroup 峰值 | 17.8 GB / 3.8 GB |
| swap | 0 |

1M 模式短上下文（512 tokens）：中文 36.5、英文 40.0、代码 49.4、JSON 44.9 tok/s。**短上下文优先用 128K，1M 用于长上下文。**

### 中间档

512K + MTP + 3 GiB 专家缓存（Q8_0 K / Q4_0 V，测量配置）：64K 683.8/47.6，250K 690.9/37.2，500K 633.4/25.8 tok/s，显存 14.9 GB。

256K 无 MTP：64K 778.7/43.3，250K 753.3/24.4 tok/s，显存 6.0 GB。

### Auto Profile 切换与缓存迁移

| 场景 | 缓存命中 | 重算 | 切换耗时 | 快照 |
|---|---:|---:|---:|---:|
| 同 Profile 继续对话 | 5,664 | 20 | — | — |
| 128K → 1M | 5,678 | 19 | 1.87 s | 331 MB |
| 1M → 128K | 5,664 | 19 | 2.54 s | 331 MB |

快照写入 `tmpfs`，上限 4 GiB、TTL 30 分钟，停服时删除。恢复包含主 KV、QSA 索引器、Gated DeltaNet 状态、MTP 草稿 KV 和投机状态；检查点由上游 slot save/restore 机制一并保存。

## 系统架构

```
OpenAI client / agent / OpenCode
   │  HTTPS + Bearer
   ▼
nginx  (TLS, auth, rate limit, unbuffered SSE)
   │  127.0.0.1:18000
   ▼
reverse SSH tunnel  (systemd, Restart=always)
   │  -R 127.0.0.1:18000 → 127.0.0.1:8000
   ▼
auto/serve.py  127.0.0.1:8000   (systemd --user, MemoryMax=64G, no swap)
   ├─ 128K child  127.0.0.1:8101   (default; q4_0/q4_0, MTP)
   ├─ 1M child    127.0.0.1:8102   (on demand; q4_0/q4_0, --cpu-moe, output CPU)
   └─ tmpfs/handover.bin           (RAM slot snapshot, ≤4 GiB)
```

调度器串行化请求，同一时刻只有一个推理子实例驻留 GPU；切换时等待当前请求结束，保存状态、卸载旧实例、启动新实例、恢复状态，再服务等待中的请求。SSE、工具调用和取消请求原样透传。

## 技术实现与优化

### QSA top-k mask 成本

Qwen4 的稀疏注意力在 llama.cpp 中是 dense f16 mask `[n_kv, n_tokens]`，随上下文和 ubatch 增长。1M 下主 compute：

| ubatch | main compute |
|---:|---:|
| 512 | 4,114.8 MiB |
| 256 | 3,196.4 MiB |
| 128 | 2,736.7 MiB |
| 64 | 2,315.3 MiB |

1M + MTP 使用 ubatch 256，把 compute 压到 3.2 GiB；再配合 Q4_0 KV、输出矩阵上 CPU，才放进 16 GB。

### MTP 草稿上下文

MTP 草稿上下文有独立的单层 KV（约 720 MiB）和约 2,149 MiB compute buffer，与 draft ubatch 基本无关。1M 模式保留完整草稿 ctx；快照同时保存草稿 KV 和投机状态，恢复后接受率 77.8%。

### PLE：BF16 vs Q8_0

| 指标 | BF16 | Q8_0 |
|---|---|---|
| PPL（ctx 4096） | 3.0476 ± 0.0475 | 2.9571 ± 0.0453 |
| 64K prefill / decode | 778.7 / 43.3 | 722.5 / 32.9 |
| 250K 时 VmRSS | 16.4 GB | 18.3 GB |

BF16 没有反量化开销，常驻内存几乎相同；默认 BF16。

### 1M 显存账（q4_0 K / q4_0 V）

| 项目 | MiB |
|---|---:|
| 主 KV（10 层） | 5,760 |
| QSA indexer KV | 1,440 |
| 主 compute（ub 256） | 3,196 |
| 稠密权重 | ~2,200 |
| MTP KV + indexer | 720 |
| MTP compute | 2,149 |
| MTP 权重 | ~480 |
| **合计** | **~14.9 GB** |

### 检查点与安全回退

槽位保存文件包含主状态、上下文检查点和 MTP 草稿状态。恢复时如果快照超出目标 ctx，**拒绝截断**——Gated DeltaNet 循环状态不能回退；直接丢弃并重新 prefill。前缀匹配时只重算新增 tokens；前缀不匹配时使用上游检查点回退逻辑，找不到有效检查点才全量重算。取消生成造成的“已生成但客户端未收到”的尾部会安全回退，属于已知性能限制，不影响正确性。

## 硬件及环境要求

| 项目 | 要求 |
|---|---|
| GPU | 单张 16 GB Blackwell（RTX 5060 Ti 或同级），sm_120 |
| CPU | 16 核以上，AVX2；1M 模式依赖 CPU 专家计算 |
| 内存 | 建议 128 GB；服务 cgroup 64 GiB，无 swap；快照 tmpfs 上限 4 GiB |
| 磁盘 | 约 90 GB |
| 系统 | Ubuntu 24.04，CUDA 13.x，驱动 595.x |
| 引擎 | llama.cpp `1.1.1-dev`，`--fa on`，CUDA |

## 安装与使用

```bash
git clone https://github.com/AlbertYang514/local-model-serve
cd local-model-serve
bash scripts/build_llama.sh /opt/model-serve/llama.cpp
bash scripts/fetch-model.sh /data/models/qwen4-gsq
sudo mkdir -p /etc/model-serve
sudo cp config/model-serve.env /etc/model-serve/model-serve.env
sudo chmod 600 /etc/model-serve/model-serve.env
# 编辑 SERVE_HOME、MODEL_DIR、SERVER_BIN、GPU_UUID、PUBLIC_BASE_URL

cp scripts/serve.sh "$SERVE_HOME/"
cp -r scripts/auto scripts/profiles "$SERVE_HOME/"
cp scripts/model ~/.local/bin/model
cp config/chat-template-qwen4.jinja "$SERVE_HOME/"
cp config/systemd/local-model-serve.service ~/.config/systemd/user/
systemctl --user daemon-reload
```

启停与 Profile：

```bash
model use auto        # 默认：自动调度（128K 起步，超预算切 1M）
model start           # 每次需要登录密码
model status
model stop
model use 1m          # 固定 1M 调试
model use 128k        # 固定 128K 调试
model start 128k      # 切换并启动
```

服务默认不随系统启动，`Restart=no`。`model start/stop` 保留 `sudo -k` + `sudo -v` + `sudo -k`，root 脚本只通过 `systemctl --user` 操作。

## API 调用

```python
from openai import OpenAI
client = OpenAI(base_url="https://api.example.com/v1", api_key="YOUR_KEY")

resp = client.chat.completions.create(
    model="qwen4-35b-a3b",
    messages=[{"role": "user", "content": "用三句话解释 MoE。"}],
    max_tokens=256, temperature=0,
)
print(resp.choices[0].message.content)
```

流式、工具调用和 `reasoning_effort`（`low` / `high` / `off`）均支持。`max_tokens` 会参与 Auto Profile 的预算判断。

## 许可证

MIT License。模型权重遵循上游 Qwen4 / ISTA-DASLab 许可证；第三方组件见 `third_party/README.md`。

---

<a id="english"></a>

# local-model-serve (English)

A lightweight large-model inference system for a single 16 GB consumer GPU. The reference platform runs **Qwen4-35B-A3B** (35B total, 3B active MoE) on an RTX 5060 Ti 16 GB and exposes up to **1,048,576 tokens** of context, MTP speculative decoding, and an OpenAI-compatible API through an **Auto Profile** scheduler.

Clients see one model ID, one API endpoint, and a 1M context capacity. The service starts a 128K high-performance instance by default, switches to the 1M instance when `input tokens + reserved output tokens` exceeds 131,072, and switches back for short requests. State is saved to RAM (tmpfs) before a switch and restored afterwards: main KV, QSA indexer, Gated DeltaNet recurrent state, and MTP draft state.

## Highlights

- **One 16 GB card** — RTX 5060 Ti / Blackwell sm_120; the second GPU stays at 18 MiB.
- **35B MoE** — Qwen4-35B-A3B, Q2_K_XL, 256 experts, top-8.
- **Auto Profile** — 128K default, 1M above the 131,072 total budget, back to 128K after a 5 s dwell.
- **Unified 1M capacity** — `/v1/models` always reports `n_ctx=1048576`; over-budget requests return HTTP 400.
- **Real long context** — a 1,039,856-token prompt recalls both needles (25% / 75%).
- **128K mode** — 121–159 tok/s short-context decode, ~69 tok/s at ~106K (measured with the earlier Q8_0 K/Q4_0 V config; the current profile is Q4_0/Q4_0).
- **1M mode** — 15.11 GB VRAM, 300.2 tok/s prefill, 12.8 tok/s decode, 77.8% MTP acceptance.
- **Cross-profile cache migration** — 128K→1M reuses 5,678 tokens and recomputes 19; 1M→128K reuses 5,664 and recomputes 19.
- **CPU/GPU hybrid** — experts, PLE table, and the 1M output matrix can live on the CPU.
- **QSA sparse attention** — measured top-k mask cost; controlled with ubatch, KV type, and Q4_0.
- **MTP** — 77.8% acceptance at 1M, 71–78% in short 128K context.
- **BF16 PLE** — the 40.96 GB n-gram table is touched per token, not resident in VRAM.
- **OpenAI-compatible API** — streaming, tool calls, `reasoning_effort`, client cancellation.
- **Strict isolation** — password-gated `model start/stop`, 64 GiB cgroup, no swap, GPU UUID pinning, device allow-list.

## Measured performance

Same host: RTX 5060 Ti 16 GB, Ryzen 9 9950X, 123 GiB RAM, Ubuntu 24.04, CUDA 13, llama.cpp `1.1.1-dev`, 64 GiB cgroup, `MemorySwapMax=0`.

### 128K high-performance mode (default)

`ctx=131072`, **Q4_0 K / Q4_0 V**, Q4_0 draft KV, MTP n-max 2 (current profile).

> Measurement config: the 121–159 tok/s, 69 tok/s at ~106K, and ~15.5 GB figures below were measured with **Q8_0 K / Q4_0 V + Q8_0 draft** before the profiles were unified. The current 128K profile uses Q4_0/Q4_0 for cross-profile state compatibility and has not been re-benchmarked.

| Task (512 tokens) | decode tok/s |
|---|---:|
| Chinese Q&A | 121.7 |
| English Q&A | 120.2 |
| Code | 145.5 |
| JSON | 159.4 |

| Prompt depth | No spec | MTP |
|---:|---:|---:|
| 8K | 91.2 | 119.1 |
| 32K | 76.1 | 101.3 |
| 64K | 62.8 | 86.8 |
| ~106K | 49.0 | 69.3 |

Prefill at ~100K is ~2,294 tok/s; 128K + MTP uses ~15.5 GB (earlier Q8/Q4 measurement config).

### 1M mode

`ctx=1048576`, Q4_0 K/V, ubatch 256, MTP n-max 2, draft Q4_0, `--cpu-moe`, output matrix on CPU, no expert cache.

| Metric | Value |
|---|---:|
| Input tokens | **1,039,856** |
| Two-needle recall | **2/2** |
| Prefill | **300.2 tok/s** |
| TTFT | **3,464.8 s (57.7 min)** |
| Decode at 1M | **12.8 tok/s** |
| MTP acceptance | **77.8%** |
| VRAM | **15.11 GB** |
| RSS / cgroup peak | 17.8 GB / 3.8 GB |
| Swap | 0 |

Short-context decode in 1M mode (512 tokens): Chinese 36.5, English 40.0, code 49.4, JSON 44.9 tok/s. **Use 128K for short context, 1M for long context.**

### Intermediate settings

512K + MTP + 3 GiB expert cache (Q8_0 K / Q4_0 V, measurement config): 64K 683.8/47.6, 250K 690.9/37.2, 500K 633.4/25.8 tok/s, 14.9 GB.

256K without MTP: 64K 778.7/43.3, 250K 753.3/24.4 tok/s, 6.0 GB.

### Auto Profile switching and cache migration

| Scenario | Cached tokens | Recomputed | Switch time | Snapshot |
|---|---:|---:|---:|---:|
| Same profile continuation | 5,664 | 20 | — | — |
| 128K → 1M | 5,678 | 19 | 1.87 s | 331 MB |
| 1M → 128K | 5,664 | 19 | 2.54 s | 331 MB |

Snapshots live in tmpfs, capped at 4 GiB, TTL 30 minutes, deleted on stop. They include main KV, QSA indexer, Gated DeltaNet state, MTP draft KV, and speculative state. Context checkpoints are saved and restored through the upstream slot mechanism.

## Architecture

```
OpenAI client / agent / OpenCode
   │  HTTPS + Bearer
   ▼
nginx  (TLS, auth, rate limit, unbuffered SSE)
   │  127.0.0.1:18000
   ▼
reverse SSH tunnel  (systemd, Restart=always)
   │  -R 127.0.0.1:18000 → 127.0.0.1:8000
   ▼
auto/serve.py  127.0.0.1:8000   (systemd --user, MemoryMax=64G, no swap)
   ├─ 128K child  127.0.0.1:8101   (default; q4_0/q4_0, MTP)
   ├─ 1M child    127.0.0.1:8102   (on demand; q4_0/q4_0, --cpu-moe, output CPU)
   └─ tmpfs/handover.bin           (RAM slot snapshot, ≤4 GiB)
```

Requests are serialised; only one child is resident at a time. On a switch the supervisor waits for the active request, saves state, unloads the old child, starts the new one, restores state, and serves the waiting requests. SSE, tool calls, and cancellation pass through unchanged.

## Implementation and optimizations

### QSA top-k mask cost

The sparse attention is a dense f16 mask `[n_kv, n_tokens]` in llama.cpp, growing with context and ubatch. Main compute at 1M:

| ubatch | main compute |
|---:|---:|
| 512 | 4,114.8 MiB |
| 256 | 3,196.4 MiB |
| 128 | 2,736.7 MiB |
| 64 | 2,315.3 MiB |

The 1M profile uses ubatch 256, Q4_0 KV, and an output matrix on the CPU to fit 16 GB.

### MTP draft context

The draft context has a one-layer KV (~720 MiB) and ~2,149 MiB compute, largely independent of draft ubatch. The 1M profile keeps the full draft context; snapshots include draft KV and speculative state, with 77.8% acceptance after restore.

### PLE: BF16 vs Q8_0

| Metric | BF16 | Q8_0 |
|---|---|---|
| PPL (ctx 4096) | 3.0476 ± 0.0475 | 2.9571 ± 0.0453 |
| 64K prefill / decode | 778.7 / 43.3 | 722.5 / 32.9 |
| VmRSS at 250K | 16.4 GB | 18.3 GB |

BF16 has no dequantization overhead and nearly the same resident memory; it is the default.

### 1M VRAM budget (q4_0 K / q4_0 V)

| Item | MiB |
|---|---:|
| Main KV (10 layers) | 5,760 |
| QSA indexer KV | 1,440 |
| Main compute (ub 256) | 3,196 |
| Dense weights | ~2,200 |
| MTP KV + indexer | 720 |
| MTP compute | 2,149 |
| MTP weights | ~480 |
| **Total** | **~14.9 GB** |

### Checkpoints and safe fallback

Slot files include the main state, context checkpoints, and MTP draft state. A snapshot larger than the target context is **rejected** — a Gated DeltaNet recurrent state cannot be rewound; the state is dropped and the request is prefilled. A matching prefix recomputes only the new tokens; a mismatch uses the upstream checkpoint fallback and full prefills only when no valid checkpoint exists. Cancelled-generation tails are a known performance limitation and fall back safely.

## Hardware and environment

| Item | Requirement |
|---|---|
| GPU | One 16 GB Blackwell (RTX 5060 Ti or equivalent), sm_120 |
| CPU | 16 cores or more, AVX2; 1M depends on CPU expert compute |
| RAM | 128 GB recommended; 64 GiB cgroup, no swap; 4 GiB tmpfs cap |
| Disk | ~90 GB |
| OS | Ubuntu 24.04, CUDA 13.x, driver 595.x |
| Engine | llama.cpp `1.1.1-dev`, `--fa on`, CUDA |

## Install and use

```bash
git clone https://github.com/AlbertYang514/local-model-serve
cd local-model-serve
bash scripts/build_llama.sh /opt/model-serve/llama.cpp
bash scripts/fetch-model.sh /data/models/qwen4-gsq
sudo mkdir -p /etc/model-serve
sudo cp config/model-serve.env /etc/model-serve/model-serve.env
sudo chmod 600 /etc/model-serve/model-serve.env
# edit SERVE_HOME, MODEL_DIR, SERVER_BIN, GPU_UUID, PUBLIC_BASE_URL

cp scripts/serve.sh "$SERVE_HOME/"
cp -r scripts/auto scripts/profiles "$SERVE_HOME/"
cp scripts/model ~/.local/bin/model
cp config/chat-template-qwen4.jinja "$SERVE_HOME/"
cp config/systemd/local-model-serve.service ~/.config/systemd/user/
systemctl --user daemon-reload
```

Lifecycle:

```bash
model use auto        # default: auto schedule, 128K first
model start           # asks for the login password
model status
model stop
model use 1m          # fixed 1M for debugging
model use 128k        # fixed 128K for debugging
model start 128k      # switch and start
```

The service does not start at boot and does not restart automatically. `model start/stop` keeps the `sudo -k` + `sudo -v` + `sudo -k` password gate; the root scripts only operate the user unit.

## API

```python
from openai import OpenAI
client = OpenAI(base_url="https://api.example.com/v1", api_key="YOUR_KEY")

resp = client.chat.completions.create(
    model="qwen4-35b-a3b",
    messages=[{"role": "user", "content": "Explain MoE in three sentences."}],
    max_tokens=256, temperature=0,
)
print(resp.choices[0].message.content)
```

Streaming, tool calls, and `reasoning_effort` (`low` / `high` / `off`) are supported. `max_tokens` participates in the Auto Profile budget.

## License

MIT License. Model weights follow the upstream Qwen4 / ISTA-DASLab licenses; third-party components are listed in `third_party/README.md`.
