#!/usr/bin/env python3
"""Auto-profile supervisor for local-model-serve.

Exposes one OpenAI-compatible endpoint on 127.0.0.1:8000 and keeps one
llama-server child resident at a time:

  128k: ctx 131072, q8_0 K / q4_0 V, MTP        (default, fast short context)
  1m:   ctx 1048576, q4_0 K/V, ub256, CPU offload, MTP

A request is counted with the real tokenizer (chat template, tools, history)
plus its generation reserve. Requests whose total is <= 131072 are served by
128k; larger requests switch to 1m. A short request after a 1m request switches
back after a small dwell time. Requests wait while the child is replaced; no
request is retried or duplicated.

Only the Python standard library is used. All authentication, model IDs, ports
and limits come from the existing environment file.
"""
from __future__ import annotations

import hmac
import http.client
import json
import logging
import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import array
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG = logging.getLogger("auto")

ENV = os.environ
SERVE_HOME = ENV.get("SERVE_HOME", "/opt/model-serve")
ENV_FILE = ENV.get("MODEL_SERVE_ENV", "/etc/model-serve/model-serve.env")
API_KEY_FILE = ENV.get("API_KEY_FILE", os.path.join(SERVE_HOME, "api.key"))
PROFILE_DIR = ENV.get("PROFILE_DIR", os.path.join(SERVE_HOME, "profiles"))
STATUS_FILE = os.path.join(SERVE_HOME, "runtime.status")
LOG_DIR = ENV.get("AUTO_LOG_DIR", os.path.join(SERVE_HOME, "logs"))
CHILD_SCRIPT = os.path.join(SERVE_HOME, "auto", "child.sh")

BASE_URL = ENV.get("PUBLIC_BASE_URL", "https://api.example.com/v1")
MODEL_ALIAS = ENV.get("MODEL_ALIAS", "qwen4-35b-a3b")

CTX = {
    "128k": int(ENV.get("AUTO_128K_CTX", "131072")),
    "1m": int(ENV.get("AUTO_1M_CTX", "1048576")),
}
CAPACITY = CTX["1m"]
PORTS = {
    "128k": int(ENV.get("AUTO_PORT_128K", "8101")),
    "1m": int(ENV.get("AUTO_PORT_1M", "8102")),
}
DEFAULT_MAX_TOKENS = int(ENV.get("AUTO_DEFAULT_MAX_TOKENS", "1024"))
MIN_1M_DWELL = float(ENV.get("AUTO_MIN_1M_DWELL", "5"))
SWITCH_TIMEOUT = int(ENV.get("AUTO_SWITCH_TIMEOUT", "300"))
STOP_TIMEOUT = int(ENV.get("AUTO_STOP_TIMEOUT", "30"))
SLOT_DIR = ENV.get("AUTO_SLOT_DIR", os.path.join(SERVE_HOME, "tmpfs"))
SNAPSHOT_TTL = float(ENV.get("AUTO_SNAPSHOT_TTL", "1800"))
SNAPSHOT_MAX_BYTES = int(ENV.get("AUTO_SNAPSHOT_MAX_MB", "4096")) * 1024 * 1024
SNAPSHOT_NAME = "handover.bin"

with open(API_KEY_FILE, "r", encoding="utf-8") as fh:
    API_KEY = fh.read().strip()
AUTH = "Bearer " + API_KEY


class UpstreamGone(Exception):
    """The child closed the connection after the request was accepted."""


class ProxyError(Exception):
    def __init__(self, status: int, message: str, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code


def http_json(port: int, method: str, path: str, body: dict | None = None,
              timeout: float = 600.0) -> tuple[int, dict]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, body=data, headers={
            "Content-Type": "application/json",
            "Authorization": AUTH,
        })
        resp = conn.getresponse()
        raw = resp.read()
        try:
            parsed = json.loads(raw) if raw else {}
        except Exception:
            parsed = {"raw": raw[:400].decode("utf-8", "ignore")}
        return resp.status, parsed
    finally:
        conn.close()


class Scheduler:
    def __init__(self) -> None:
        self.dispatch = threading.Lock()       # serialises requests + switches
        self.child: subprocess.Popen | None = None
        self.profile: str | None = None
        self.port: int | None = None
        self.since = 0.0
        self.switches = 0
        self.last_switch = "never"
        self.log_file = None
        self.snapshot_tokens = 0
        self.snapshot_profile = None
        self.snapshot_at = 0.0
        self.snapshot_bytes = 0
        self.last_restore_tokens = 0
        self.hits = 0
        self.misses = 0
        os.makedirs(LOG_DIR, exist_ok=True)
        self.write_status()

    # ---- child lifecycle -------------------------------------------------
    def _port_free(self, port: int) -> bool:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.settimeout(1)
            return s.connect_ex(("127.0.0.1", port)) != 0
        finally:
            s.close()

    def _wait_port_free(self, port: int, timeout: float = 10.0) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._port_free(port):
                return
            time.sleep(0.2)

    def _wait_ready(self, port: int) -> None:
        deadline = time.time() + SWITCH_TIMEOUT
        last = "no response"
        while time.time() < deadline:
            if self.child is not None and self.child.poll() is not None:
                raise ProxyError(503, "inference child exited during startup")
            try:
                status, _ = http_json(port, "GET", "/health", timeout=2)
                if status == 200:
                    # /health is unauthenticated; confirm the model endpoint is
                    # ready and the key is accepted.
                    st, _ = http_json(port, "GET", "/v1/models", timeout=10)
                    if st == 200:
                        return
                    last = "models http=%s" % st
            except Exception as exc:                 # connection refused while loading
                last = type(exc).__name__
            time.sleep(0.5)
        raise ProxyError(503, "inference child did not become ready: %s" % last)

    # ---- state snapshots (RAM only) ---------------------------------------
    def _snapshot_path(self) -> str:
        return os.path.join(SLOT_DIR, SNAPSHOT_NAME)

    def clear_snapshot(self) -> None:
        try:
            size = os.path.getsize(self._snapshot_path())
        except OSError:
            size = 0
        try:
            os.unlink(self._snapshot_path())
        except FileNotFoundError:
            pass
        self.snapshot_tokens = 0
        self.snapshot_profile = None
        self.snapshot_at = 0.0
        self.snapshot_bytes = 0
        LOG.info("snapshot cleared (%d bytes)", size)

    def snapshot_valid(self) -> bool:
        try:
            st = os.stat(self._snapshot_path())
        except OSError:
            return False
        if st.st_size <= 0 or st.st_size > SNAPSHOT_MAX_BYTES:
            return False
        if self.snapshot_tokens <= 0 or not self.snapshot_profile:
            return False
        return (time.time() - self.snapshot_at) <= SNAPSHOT_TTL

    def save_snapshot(self) -> None:
        """Save the current child's slot 0 state to the RAM directory."""
        if self.port is None or self.child is None:
            return
        self.clear_snapshot()
        os.makedirs(SLOT_DIR, exist_ok=True)
        t0 = time.time()
        try:
            status, obj = self._slot_action("save", SNAPSHOT_NAME, timeout=600)
        except Exception:
            LOG.exception("snapshot save failed")
            self.clear_snapshot()
            return
        if status != 200:
            LOG.warning("snapshot save rejected: %s %s", status, str(obj)[:200])
            self.clear_snapshot()
            return
        try:
            self.snapshot_bytes = os.path.getsize(self._snapshot_path())
        except OSError:
            self.snapshot_bytes = 0
        if self.snapshot_bytes <= 0 or self.snapshot_bytes > SNAPSHOT_MAX_BYTES:
            LOG.warning("snapshot size %d outside the budget", self.snapshot_bytes)
            self.clear_snapshot()
            return
        self.snapshot_tokens = int(obj.get("n_saved") or obj.get("n_tokens") or 0)
        self.snapshot_profile = self.profile
        self.snapshot_at = time.time()
        LOG.info("snapshot saved: profile=%s tokens=%d bytes=%d in %.2fs",
                 self.profile, self.snapshot_tokens, self.snapshot_bytes, time.time() - t0)

    def _slot_action(self, action: str, filename: str, timeout: float = 300) -> tuple[int, dict]:
        assert self.port is not None
        return http_json(self.port, "POST", "/slots/0?action=" + action,
                         {"filename": filename}, timeout=timeout)

    def try_restore(self) -> bool:
        """Restore the saved state into the new child if it fits its context."""
        if not self.snapshot_valid() or self.port is None:
            return False
        if self.snapshot_tokens >= CTX.get(self.profile or "", 0):
            LOG.info("snapshot does not fit %s (%d >= %d), re-prefill",
                     self.profile, self.snapshot_tokens, CTX.get(self.profile or "", 0))
            self.clear_snapshot()
            return False
        t0 = time.time()
        try:
            status, obj = self._slot_action("restore", SNAPSHOT_NAME, timeout=600)
        except Exception:
            LOG.exception("snapshot restore failed")
            self.clear_snapshot()
            return False
        if status != 200:
            LOG.warning("snapshot restore rejected: %s %s", status, str(obj)[:200])
            self.clear_snapshot()
            return False
        self.last_restore_tokens = int(obj.get("n_restored") or obj.get("n_tokens") or 0)
        LOG.info("snapshot restored: tokens=%d in %.2fs", self.last_restore_tokens, time.time() - t0)
        self.hits += 1
        return True

    def keep_prefix(self, token_ids: list[int]) -> None:
        """Trim the restored snapshot to the prefix shared with the new request.

        The engine keeps the KV/recurrent/MTP state of the LCP tokens - 1 and
        prefills the divergent tail. If the restored state cannot be aligned with
        this request, it is erased so the request starts from an empty cache.
        """
        if self.port is None:
            return
        try:
            st, info = http_json(self.port, "GET", "/slots", timeout=30)
            slots = (info or {}).get("slots") or []
            if not slots or slots[0].get("is_processing"):
                return
            restored_text = slots[0].get("prompt") or ""
            if not restored_text:
                return
            st, tok = http_json(self.port, "POST", "/tokenize", {"content": restored_text}, timeout=120)
            restored_ids = (tok or {}).get("tokens") or []
            common = 0
            while (common < len(restored_ids) and common < len(token_ids)
                   and restored_ids[common] == token_ids[common]):
                common += 1
            if common == 0:
                LOG.info("restored state shares no prefix with the request; erasing it")
                http_json(self.port, "POST", "/slots/0?action=erase", {}, timeout=60)
                return
            http_json(self.port, "POST", "/slots/0?action=erase",
                      {"n_keep": common - 1}, timeout=60)
            LOG.info("kept %d of %d restored tokens for this request", common - 1, len(restored_ids))
        except Exception:
            LOG.exception("prefix trim failed; erasing the restored state")
            try:
                http_json(self.port, "POST", "/slots/0?action=erase", {}, timeout=60)
            except Exception:
                pass

    def stop_child(self) -> None:
        proc = self.child
        if proc is None:
            return
        port = self.port or PORTS.get(self.profile or "", 0)
        LOG.info("stopping %s child pid=%s", self.profile, proc.pid)
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=STOP_TIMEOUT)
        except subprocess.TimeoutExpired:
            LOG.warning("child did not exit in %ss, killing", STOP_TIMEOUT)
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=10)
        if port:
            self._wait_port_free(port)
        self.child = None
        self.port = None
        self.profile = None

    def start_child(self, profile: str, restore: bool = False) -> None:
        if profile not in PORTS:
            raise ProxyError(500, "unknown profile %s" % profile)
        self.stop_child()
        port = PORTS[profile]
        if not self._port_free(port):
            raise ProxyError(503, "internal port %s is already in use" % port)
        log_path = os.path.join(LOG_DIR, "auto-%s.log" % profile)
        self.log_file = open(log_path, "ab", buffering=0)
        self.log_file.write(("\n===== %s start %s =====\n" % (
            time.strftime("%Y-%m-%d %H:%M:%S"), profile)).encode())
        LOG.info("starting %s child on 127.0.0.1:%s", profile, port)
        proc = subprocess.Popen(
            [CHILD_SCRIPT, profile, str(port)],
            stdin=subprocess.DEVNULL,
            stdout=self.log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env=os.environ.copy(),
        )
        self.child = proc
        self.profile = profile
        self.port = port
        try:
            self._wait_ready(port)
        except Exception:
            LOG.exception("failed to start %s", profile)
            self.stop_child()
            raise
        if restore and self.snapshot_valid() and not self.try_restore():
            self.misses += 1
        self.since = time.time()
        self.switches += 1
        self.last_switch = time.strftime("%Y-%m-%d %H:%M:%S")
        LOG.info("%s child ready (pid=%s, VRAM profile=auto)", profile, proc.pid)
        self.write_status()

    def ensure(self, profile: str) -> None:
        if self.child is not None and self.child.poll() is None and self.profile == profile:
            return
        self.start_child(profile)

    def switch(self, profile: str) -> None:
        if self.profile == profile and self.child is not None and self.child.poll() is None:
            return
        LOG.info("switch %s -> %s", self.profile, profile)
        t0 = time.time()
        if self.child is not None and self.child.poll() is None:
            self.save_snapshot()
        try:
            self.start_child(profile, restore=True)
        except ProxyError:
            # the restore path never breaks a start: retry without it
            self.start_child(profile, restore=False)
        LOG.info("switch done in %.2fs", time.time() - t0)
        self.last_switch_dur = time.time() - t0

    # ---- token counting --------------------------------------------------
    def _count_chat(self, body: dict) -> int:
        assert self.port is not None
        st, obj = http_json(self.port, "POST", "/v1/chat/completions/input_tokens",
                            body, timeout=1800)
        if st == 200 and isinstance(obj.get("input_tokens"), int):
            return int(obj["input_tokens"])
        # Fallback for engines that reject long prompts on the counting endpoint:
        # render the template and tokenize the prompt text without a context limit.
        tmpl_body = {k: v for k, v in body.items()
                     if k in ("messages", "tools", "tool_choice", "chat_template_kwargs",
                              "add_generation_prompt", "model")}
        st2, obj2 = http_json(self.port, "POST", "/apply-template", tmpl_body, timeout=1800)
        if st2 != 200 or not isinstance(obj2.get("prompt"), str):
            raise ProxyError(400, "could not count input tokens (http=%s)" % st)
        st3, obj3 = http_json(self.port, "POST", "/tokenize",
                              {"content": obj2["prompt"]}, timeout=1800)
        if st3 != 200 or not isinstance(obj3.get("tokens"), list):
            raise ProxyError(400, "could not tokenize input (http=%s)" % st3)
        return len(obj3["tokens"])

    def _count_completion(self, body: dict) -> int:
        assert self.port is not None
        prompt = body.get("prompt")
        if isinstance(prompt, list) and prompt and all(isinstance(x, int) for x in prompt):
            return len(prompt)
        texts = prompt if isinstance(prompt, list) else [prompt]
        total = 0
        for text in texts:
            if text is None:
                continue
            if not isinstance(text, str):
                text = str(text)
            st, obj = http_json(self.port, "POST", "/tokenize", {"content": text}, timeout=1800)
            if st != 200 or not isinstance(obj.get("tokens"), list):
                raise ProxyError(400, "could not tokenize prompt (http=%s)" % st)
            total += len(obj["tokens"])
        return total

    # ---- status ----------------------------------------------------------
    def _profile_env(self, profile: str) -> dict:
        out = {}
        path = os.path.join(PROFILE_DIR, "%s.env" % profile)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, val = line.split("=", 1)
                    out[key.strip()] = val.strip().strip('"').strip("'")
        except FileNotFoundError:
            pass
        return out

    def write_status(self) -> None:
        profile = self.profile or "128k"
        env = self._profile_env(profile)
        lines = [
            "model=%s" % MODEL_ALIAS,
            "profile=auto",
            "active=%s" % profile,
            "ctx=%s" % CTX.get(profile, 0),
            "capacity=%s" % CAPACITY,
            "mtp=%s" % ("on" if env.get("SPEC_ENABLED", "1") == "1" else "off"),
            "kv=%s/%s" % (env.get("KV_TYPE_K", "?"), env.get("KV_TYPE_V", "?")),
            "ub=%s" % env.get("UB", "default"),
            "tensor_override=%s" % env.get("TENSOR_OVERRIDE", "none"),
            "base_url=%s" % BASE_URL,
            "switch_count=%s" % self.switches,
            "last_switch=%s" % self.last_switch,
            "snapshot=%s" % ("none" if not self.snapshot_valid() else
                             "%s:%d tokens:%d bytes" % (self.snapshot_profile, self.snapshot_tokens,
                                                        self.snapshot_bytes)),
            "cache_hits=%s" % self.hits,
            "cache_misses=%s" % self.misses,
        ]
        tmp = STATUS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        os.replace(tmp, STATUS_FILE)

    def shutdown(self) -> None:
        self.stop_child()
        self.clear_snapshot()
        try:
            os.unlink(STATUS_FILE)
        except FileNotFoundError:
            pass


SCHED = Scheduler()
SCHED.ensure("128k")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "auto-profile/1.0"

    # ---- plumbing --------------------------------------------------------
    def log_message(self, fmt: str, *args) -> None:
        LOG.info("%s - %s", self.address_string(), fmt % args)

    def _headers_sent(self) -> bool:
        return bool(getattr(self, "_sent", False))

    def _send_json(self, status: int, obj: dict) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)
        self.close_connection = True
        self._sent = True

    def _send_error(self, status: int, message: str, code: str | None = None) -> None:
        self._send_json(status, {"error": {
            "message": message,
            "type": "invalid_request_error" if status < 500 else "server_error",
            "param": None,
            "code": code,
        }})

    def _read_body(self) -> bytes:
        if (self.headers.get("Transfer-Encoding") or "").lower() == "chunked":
            chunks = []
            while True:
                line = self.rfile.readline(65537)
                if not line:
                    break
                size = int(line.split(b";", 1)[0].strip(), 16)
                if size == 0:
                    self.rfile.readline()
                    break
                chunks.append(self.rfile.read(size))
                self.rfile.read(2)
            return b"".join(chunks)
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _authorized(self) -> bool:
        return hmac.compare_digest(self.headers.get("Authorization", ""), AUTH)

    def _client_gone(self) -> bool:
        try:
            ready, _, _ = select.select([self.connection], [], [], 0)
            if not ready:
                return False
            data = self.connection.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
            return data == b""
        except Exception:
            return True

    # ---- HTTP verbs ------------------------------------------------------
    def do_GET(self) -> None:
        self._handle()

    def do_POST(self) -> None:
        self._handle()

    def _handle(self) -> None:
        try:
            path = urllib.parse.urlsplit(self.path).path
            if path == "/health":
                self._send_json(200, {
                    "status": "ok",
                    "profile": "auto",
                    "active": SCHED.profile,
                    "capacity": CAPACITY,
                })
                return
            if not self._authorized():
                self._send_error(401, "invalid API key")
                return
            body = self._read_body()
            if path in ("/v1/chat/completions", "/v1/completions") and self.command == "POST":
                self._handle_inference(body, path)
                return
            with SCHED.dispatch:
                if self._client_gone():
                    return
                SCHED.ensure(SCHED.profile or "128k")
                self._proxy(body, rewrite=path in ("/v1/models", "/props"))
        except UpstreamGone:
            # the child died under an accepted request; tell the client, never retry it
            LOG.error("inference child died while serving the request")
            if not self._headers_sent():
                self._send_error(502, "inference child exited while serving this request")
        except ProxyError as exc:
            if not self._headers_sent():
                self._send_error(exc.status, exc.message, exc.code)
        except (BrokenPipeError, ConnectionResetError):
            LOG.info("client disconnected")
        except (http.client.HTTPException, OSError) as exc:
            LOG.warning("upstream or client socket closed: %s", exc)
        except Exception as exc:
            LOG.exception("request failed")
            if not self._headers_sent():
                self._send_error(500, "proxy error: %s" % exc)

    def _handle_inference(self, body: bytes, path: str) -> None:
        try:
            req = json.loads(body) if body else {}
        except Exception:
            self._send_error(400, "body is not valid JSON")
            return
        with SCHED.dispatch:
            if self._client_gone():
                return
            SCHED.ensure(SCHED.profile or "128k")
            if path == "/v1/chat/completions":
                input_tokens = SCHED._count_chat(req)
            else:
                input_tokens = SCHED._count_completion(req)
            max_tokens = req.get("max_tokens", req.get("max_completion_tokens", DEFAULT_MAX_TOKENS))
            if max_tokens is None:
                max_tokens = DEFAULT_MAX_TOKENS
            try:
                max_tokens = int(max_tokens)
            except Exception:
                self._send_error(400, "max_tokens must be an integer")
                return
            if max_tokens < 0:
                self._send_error(400, "max_tokens must be >= 0")
                return
            try:
                n = max(1, int(req.get("n", 1) or 1))
            except Exception:
                n = 1
            reserve = max_tokens * n
            total = input_tokens + reserve
            if total > CAPACITY:
                self._send_error(
                    400,
                    "request exceeds the %d-token budget: input_tokens=%d, "
                    "reserved_output=%d, total=%d" % (CAPACITY, input_tokens, reserve, total),
                    code="context_length_exceeded",
                )
                return
            target = "128k" if total <= CTX["128k"] else "1m"
            if SCHED.profile == "1m" and target == "128k":
                if time.time() - SCHED.since < MIN_1M_DWELL:
                    LOG.info("keep 1m (dwell %.1fs): tokens=%d", time.time() - SCHED.since, total)
                    target = "1m"
                else:
                    LOG.info("downshift for short request: tokens=%d", total)
            LOG.info("tokens=%d reserve=%d total=%d current=%s target=%s path=%s",
                     input_tokens, reserve, total, SCHED.profile, target, path)
            if target != SCHED.profile:
                SCHED.switch(target)
            else:
                SCHED.ensure(target)
            self._proxy(body, rewrite=False)

    def _request_tokens(self, slot_body: dict) -> list[int]:
        """Tokenise the exact prompt the engine will prefills for this request."""
        tmpl = {k: v for k, v in slot_body.items()
                if k in ("messages", "tools", "tool_choice", "chat_template_kwargs")}
        st, obj = http_json(SCHED.port, "POST", "/apply-template", tmpl, timeout=1800)
        if st != 200 or not isinstance(obj.get("prompt"), str):
            return []
        st, obj = http_json(SCHED.port, "POST", "/tokenize", {"content": obj["prompt"],
                                                              "add_special": True,
                                                              "parse_special": True}, timeout=1800)
        return obj.get("tokens") or []

    # ---- forwarding ------------------------------------------------------
    def _proxy(self, body: bytes, rewrite: bool = False) -> None:
        if SCHED.port is None:
            raise ProxyError(503, "no inference child")
        headers = {}
        for key, value in self.headers.items():
            lk = key.lower()
            if lk in ("host", "content-length", "connection", "transfer-encoding"):
                continue
            headers[key] = value
        conn = http.client.HTTPConnection("127.0.0.1", SCHED.port, timeout=3600)
        try:
            try:
                conn.request(self.command, self.path, body=body if body else None, headers=headers)
                resp = conn.getresponse()
            except (ConnectionRefusedError, ConnectionResetError, http.client.RemoteDisconnected) as exc:
                raise UpstreamGone(str(exc))
            ctype = resp.getheader("Content-Type", "")
            if rewrite and "application/json" in ctype:
                raw = resp.read()
                try:
                    obj = json.loads(raw)
                    self._rewrite_capacity(obj)
                    raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                except Exception:
                    pass
                self.send_response(resp.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("X-Auto-Profile", SCHED.profile or "")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(raw)
                self.close_connection = True
                self._sent = True
                return
            self.send_response(resp.status)
            for key, value in resp.getheaders():
                lk = key.lower()
                if lk in ("transfer-encoding", "content-length", "connection"):
                    continue
                self.send_header(key, value)
            self.send_header("X-Auto-Profile", SCHED.profile or "")
            if "text/event-stream" in ctype:
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                self._sent = True
                self.close_connection = True
                while True:
                    chunk = resp.read1(65536)
                    if not chunk:
                        break
                    self.wfile.write(("%x\r\n" % len(chunk)).encode("ascii") + chunk + b"\r\n")
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            else:
                raw = resp.read()
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(raw)
                self.close_connection = True
                self._sent = True
        finally:
            conn.close()

    @staticmethod
    def _rewrite_capacity(obj) -> None:
        if isinstance(obj, dict):
            for key, value in list(obj.items()):
                if key in ("n_ctx", "n_ctx_train", "context_length") and isinstance(value, int):
                    obj[key] = CAPACITY
                elif key == "meta" and isinstance(value, dict):
                    pass  # handled below, never report a child's own context
                else:
                    Handler._rewrite_capacity(value)
            if isinstance(obj.get("data"), list):
                Handler._rewrite_capacity(obj["data"])
            elif isinstance(obj.get("models"), list):
                Handler._rewrite_capacity(obj["models"])
        elif isinstance(obj, list):
            for item in obj:
                Handler._rewrite_capacity(item)


def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(message)s")
    LOG.info("auto supervisor: 128k=%d 1m=%d capacity=%d ports=%s",
             CTX["128k"], CTX["1m"], CAPACITY, PORTS)
    server = ThreadingHTTPServer(("127.0.0.1", int(ENV.get("PORT", "8000"))), Handler)
    server.daemon_threads = True
    server.allow_reuse_address = True

    def _stop(signum, frame):
        LOG.info("signal %s: shutting down", signum)
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
        SCHED.shutdown()
        LOG.info("auto supervisor stopped")


if __name__ == "__main__":
    main()
