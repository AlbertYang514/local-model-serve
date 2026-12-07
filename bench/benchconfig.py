"""benchconfig.py — shared settings for the benchmark scripts.

Everything is overridable by environment variable so the scripts do not contain
hostnames, paths or keys.

  MODEL_SERVE_BASE   base URL of the OpenAI-compatible API
                     default: http://127.0.0.1:8000/v1
  MODEL_SERVE_KEY    API key string (preferred: read from a file)
  MODEL_SERVE_KEYFILE  path to the key file (read if MODEL_SERVE_KEY is unset)
  MODEL_SERVE_MODEL  model id, default qwen4-35b-a3b
  MODEL_SERVE_GPU    GPU UUID used for power/VRAM sampling (default: device 0)
  MODEL_SERVE_UNIT   systemd user unit for cgroup memory sampling
  MODEL_SERVE_OUT    output directory for raw JSON results
"""
import os

BASE = os.environ.get("MODEL_SERVE_BASE", "http://127.0.0.1:8000/v1")
MODEL = os.environ.get("MODEL_SERVE_MODEL", "qwen4-35b-a3b")
GPU = os.environ.get("MODEL_SERVE_GPU", "0")
UNIT = os.environ.get("MODEL_SERVE_UNIT", "local-model-serve")
OUT = os.environ.get("MODEL_SERVE_OUT", os.path.join(os.path.dirname(os.path.abspath(__file__)), "results"))


def api_key():
    key = os.environ.get("MODEL_SERVE_KEY")
    if key:
        return key.strip()
    path = os.environ.get("MODEL_SERVE_KEYFILE", os.path.expanduser("~/.config/model-serve/api.key"))
    with open(path) as fh:
        return fh.read().strip()


def ensure_out():
    os.makedirs(OUT, exist_ok=True)
    return OUT
