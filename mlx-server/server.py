"""Tiny embedding server on Apple Silicon (MLX, runs on the GPU).

Speaks the same API as Ollama's embed endpoint, so mini-codesearch doesn't care
which one it talks to:

    POST /api/embed   {"input": ["text", ...]}  ->  {"embeddings": [[...], ...]}
    POST /api/generate {"prompt": "...", "system": "...", "max_tokens": 700}
                      -> plain text, STREAMED piece by piece (local chat model)
    POST /api/claude  {"prompt": "...", "system": "..."}
                      -> plain text, STREAMED: the same answer written by Claude through the
                         Claude Code CLI (`claude -p`) with your own Claude login (no API key)
    GET  /health      -> {"ok": true, "model": "...", "llm_loaded": bool, "claude": bool, "mem": {...}}

The Claude bridge runs `claude -p` locked down: no tools, no MCP servers, no hooks or user
settings (only "project" settings, read from an empty temp folder), no saved session, and our
own system prompt. So it can only read the text it is given and write an answer. It needs the
CLI signed in once (`claude auth login`, or CLAUDE_CODE_OAUTH_TOKEN from `claude setup-token`).
CLAUDE_CHAT=off turns it off; CLAUDE_BIN sets the CLI path; CLAUDE_CHAT_MODEL picks the model
(default sonnet; e.g. opus for deeper answers).

The chat model (default Qwen2.5-Coder-7B-Instruct, 4-bit, ~4 GB RAM) is loaded only on
the first /api/generate call and freed again after LLM_IDLE_SECONDS without use, so it
costs nothing while unused. One GPU job runs at a time (embedding waits during generation).

Memory (24 GB Macs share RAM between the GPU, apps and other local models):
  - MLX keeps freed GPU buffers in a cache for reuse -- by default up to ~2/3 of RAM. Over
    days of indexing that cache grew to 16+ GB, filled the swap and the server got stuck.
    MLX_CACHE_LIMIT_MB (default 512) keeps it small; the cache is also cleared after each answer.
  - The chat model (~4.5 GB) is only loaded when the Mac has LLM_MIN_FREE_GB (default 6) free;
    otherwise /api/generate answers 503 with a clear message instead of pushing the Mac into swap.

How Qwen3-Embedding works (it's a Qwen3 LLM trained for embeddings):
  1. tokenize the text and append the end-of-text token
  2. run the transformer, but skip the final "predict next word" layer
  3. the hidden state of that LAST token summarises the whole text -> 1024 numbers
  4. L2-normalise it, so cosine similarity == dot product

Run:  ./mlx-server/run.sh     (needs a Python with mlx-lm installed)
"""

import gc
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock

import mlx.core as mx
from mlx_lm import load, stream_generate
from mlx_lm.sample_utils import make_sampler

MODEL_ID = os.environ.get("MCS_MLX_MODEL", "mlx-community/Qwen3-Embedding-0.6B-4bit-DWQ")
HOST = os.environ.get("MCS_MLX_HOST", "127.0.0.1")  # localhost only
PORT = int(os.environ.get("MCS_MLX_PORT", "18765"))
MAX_TOKENS = 2048
CACHE_LIMIT_MB = int(os.environ.get("MLX_CACHE_LIMIT_MB", "512"))
LLM_MIN_FREE_GB = float(os.environ.get("LLM_MIN_FREE_GB", "6"))
mx.set_cache_limit(CACHE_LIMIT_MB * 1024 * 1024)  # see "Memory" above

print(f"Loading {MODEL_ID} (downloads to ~/.cache/huggingface on first run)…", flush=True)
model, tokenizer = load(MODEL_ID)
EOS_ID = tokenizer.convert_tokens_to_ids("<|endoftext|>")
PAD_ID = EOS_ID
gpu_lock = Lock()  # one GPU job at a time

# ---------------------------------------------------------------- Claude bridge (claude -p)
CLAUDE_CHAT = os.environ.get("CLAUDE_CHAT", "on").lower() != "off"
CLAUDE_BIN = (os.environ.get("CLAUDE_BIN") or shutil.which("claude")
              or os.path.expanduser("~/.local/bin/claude"))
# Sonnet by default: the CLI's own default can be a model that needs usage credits on some plans.
CLAUDE_MODEL = os.environ.get("CLAUDE_CHAT_MODEL", "sonnet")
CLAUDE_TIMEOUT_S = int(os.environ.get("CLAUDE_CHAT_TIMEOUT", "300"))


def claude_available() -> bool:
    return CLAUDE_CHAT and os.path.isfile(CLAUDE_BIN) and os.access(CLAUDE_BIN, os.X_OK)


def claude_command(system: str) -> list[str]:
    cmd = [CLAUDE_BIN, "-p", "--tools", "", "--strict-mcp-config", "--setting-sources", "project",
           "--disable-slash-commands", "--no-session-persistence", "--system-prompt", system,
           "--output-format", "stream-json", "--include-partial-messages", "--verbose"]
    return cmd + (["--model", CLAUDE_MODEL] if CLAUDE_MODEL else [])


# ---------------------------------------------------------------- local chat model (lazy)
LLM_ID = os.environ.get("MCS_LLM_MODEL", "mlx-community/Qwen2.5-Coder-7B-Instruct-4bit")
LLM_IDLE_SECONDS = int(os.environ.get("LLM_IDLE_SECONDS", "600"))
_llm = {"model": None, "tok": None, "last": 0.0}
_llm_load_lock = Lock()
_gen = {"current": 0}  # id of the newest generation request
_gen_lock = Lock()


_mac = {"at": 0.0, "v": {}}


def mac_memory() -> dict:
    """The Mac's free memory as macOS itself reports it (cached 5 s). {} if unknown."""
    if time.time() - _mac["at"] < 5:
        return _mac["v"]
    v: dict = {}
    try:
        out = subprocess.run(["/usr/bin/memory_pressure", "-Q"], capture_output=True, text=True, timeout=5).stdout
        total = int(re.search(r"has (\d+) \(", out).group(1))
        pct = int(re.search(r"free percentage: (\d+)%", out).group(1))
        v = {"total_gb": round(total / 2**30, 1), "free_pct": pct, "free_gb": round(total * pct / 100 / 2**30, 1)}
        sw = subprocess.run(["/usr/sbin/sysctl", "-n", "vm.swapusage"], capture_output=True, text=True, timeout=5).stdout
        if m := re.search(r"used = ([\d.]+)M", sw):
            v["swap_used_gb"] = round(float(m.group(1)) / 1024, 1)
    except Exception:
        pass
    _mac.update(at=time.time(), v=v)
    return v


class LowMemory(Exception):
    """Not enough free memory on the Mac to load the chat model safely."""


def get_llm():
    with _llm_load_lock:
        if _llm["model"] is None:
            m = mac_memory()
            if m and m["free_gb"] < LLM_MIN_FREE_GB:
                raise LowMemory(
                    f"Not enough free memory for the local explain model: the Mac has {m['free_gb']} GB free "
                    f"({m['free_pct']}%), it needs about {LLM_MIN_FREE_GB:g} GB. Close other local model servers "
                    "or big apps, then try again.")
            t0 = time.time()
            print(f"loading chat model {LLM_ID}…", flush=True)
            _llm["model"], _llm["tok"] = load(LLM_ID)
            print(f"chat model ready in {time.time() - t0:.1f}s", flush=True)
        _llm["last"] = time.time()
        return _llm["model"], _llm["tok"]


def _unload_when_idle():
    while True:
        time.sleep(60)
        with _llm_load_lock:
            if _llm["model"] is not None and time.time() - _llm["last"] > LLM_IDLE_SECONDS:
                with gpu_lock:
                    _llm["model"] = _llm["tok"] = None
                    gc.collect()
                    mx.clear_cache()
                print("chat model unloaded (idle) - memory freed", flush=True)


threading.Thread(target=_unload_when_idle, daemon=True).start()


def embed(texts: list[str]) -> list[list[float]]:
    # 1. tokenize + append end-of-text token
    seqs = [tokenizer.encode(t)[: MAX_TOKENS - 1] + [EOS_ID] for t in texts]
    lengths = [len(s) for s in seqs]

    # Batch with RIGHT padding. The model uses causal attention (each token only
    # sees tokens before it), so padding added AFTER a sequence can't change
    # its last real token — no attention mask needed.
    width = max(lengths)
    batch = mx.array([s + [PAD_ID] * (width - len(s)) for s in seqs])

    # 2. model.model = transformer without the next-word head -> hidden states
    with gpu_lock:
        hidden = model.model(batch)  # (batch, tokens, 1024)
        # 3. pick the hidden state of each sequence's last real token
        last = hidden[mx.arange(len(seqs)), mx.array(lengths) - 1].astype(mx.float32)
        # 4. L2-normalise (in float32 — the model computes in 16-bit, which is
        #    too imprecise for the norm)
        last = last / mx.linalg.norm(last, axis=-1, keepdims=True)
        mx.eval(last)
    return last.tolist()


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send(200, {"ok": True, "model": MODEL_ID, "llm": LLM_ID, "llm_loaded": _llm["model"] is not None,
                             "claude": claude_available(),
                             "mem": {"active_mb": round(mx.get_active_memory() / 2**20),
                                     "cache_mb": round(mx.get_cache_memory() / 2**20),
                                     "cache_limit_mb": CACHE_LIMIT_MB, "mac": mac_memory()}})
        else:
            self._send(404, {"error": "not found"})

    def generate(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        model, tok = get_llm()
        messages = ([{"role": "system", "content": body["system"]}] if body.get("system") else []) + \
                   [{"role": "user", "content": body["prompt"]}]
        prompt = tok.apply_chat_template(messages, add_generation_prompt=True, tokenize=False)
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        # Newest request wins: a new explanation makes any older one still running stop,
        # so abandoned requests never queue up on the GPU.
        with _gen_lock:
            _gen["current"] += 1
            my_turn = _gen["current"]
        t0, n, why = time.time(), 0, "done"
        tokens = stream_generate(model, tok, prompt, max_tokens=int(body.get("max_tokens", 700)),
                                 sampler=make_sampler(temp=float(body.get("temperature", 0.2))))
        while True:
            if _gen["current"] != my_turn:
                why = "replaced by a newer request"
                break
            # Hold the GPU for ONE token at a time, so embeddings (code search, indexing)
            # get their turn in between instead of waiting for the whole answer.
            with gpu_lock:
                try:
                    r = next(tokens)
                except StopIteration:
                    break
            try:
                self.wfile.write(r.text.encode())
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                why = "client closed"  # page closed / Stop pressed: stop generating
                break
            n += 1
        _llm["last"] = time.time()
        with gpu_lock:
            mx.clear_cache()  # give the answer's working memory back right away
        print(f"generated {n} tokens in {time.time() - t0:.1f}s ({why})", flush=True)

    def claude(self) -> None:
        """Stream Claude's answer (text deltas from `claude -p --output-format stream-json`)."""
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        if not claude_available():
            self._send(503, {"error": "Claude is not available here: the claude CLI was not found "
                                      "or CLAUDE_CHAT=off."})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        t0, sent, why = time.time(), 0, "done"
        with tempfile.TemporaryDirectory(prefix="aimem-claude-") as cwd:
            proc = subprocess.Popen(claude_command(body.get("system", "")), cwd=cwd, stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            killer = threading.Timer(CLAUDE_TIMEOUT_S, proc.kill)
            killer.start()
            try:
                proc.stdin.write(body.get("prompt", "").encode())
                proc.stdin.close()
                for line in proc.stdout:
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    text = ""
                    if ev.get("type") == "stream_event":
                        e = ev.get("event") or {}
                        if e.get("type") == "content_block_delta" and (e.get("delta") or {}).get("type") == "text_delta":
                            text = e["delta"]["text"]
                    elif ev.get("type") == "result" and ev.get("is_error") and not sent:
                        # e.g. "Failed to authenticate ... run `claude auth login`"
                        text = f"_Claude: {ev.get('result') or ev.get('subtype') or 'error'}_"
                    if text:
                        try:
                            self.wfile.write(text.encode())
                            self.wfile.flush()
                        except (BrokenPipeError, ConnectionResetError):
                            why = "client closed"  # Stop pressed / window closed: stop Claude too
                            break
                        sent += len(text)
            finally:
                killer.cancel()
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
        if not sent and why == "done":
            try:
                self.wfile.write(b"_Claude gave no answer (timed out or the CLI failed)._")
            except (BrokenPipeError, ConnectionResetError):
                pass
        print(f"claude answered {sent} chars in {time.time() - t0:.1f}s ({why})", flush=True)

    def do_POST(self) -> None:
        if self.path == "/api/claude":
            try:
                self.claude()
            except Exception as err:
                try:
                    self._send(500, {"error": str(err)})
                except Exception:
                    pass
            return
        if self.path == "/api/generate":
            try:
                self.generate()
            except LowMemory as err:  # nothing was sent yet: answer with a clear reason
                print(f"generate refused: {err}", flush=True)
                self._send(503, {"error": str(err)})
            except Exception as err:
                try:
                    self._send(500, {"error": str(err)})
                except Exception:
                    pass
            return
        if self.path != "/api/embed":
            self._send(404, {"error": "not found"})
            return
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            texts = body["input"] if isinstance(body["input"], list) else [body["input"]]
            t0 = time.time()
            vectors = embed(texts)
            print(f"embedded {len(texts)} texts in {time.time() - t0:.2f}s", flush=True)
            self._send(200, {"model": MODEL_ID, "embeddings": vectors})
        except Exception as err:  # report the error to the client instead of crashing
            self._send(500, {"error": str(err)})

    def log_message(self, *_args) -> None:  # silence default per-request logging
        pass


if __name__ == "__main__":
    print(f"MLX embedding server on http://{HOST}:{PORT}  (device: {mx.default_device()})", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
