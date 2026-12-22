#!/usr/bin/env python3
"""
BAADAL LLM engine v2 — stdlib-only, OpenAI-compatible.
Sab providers ek OpenAI-compatible gateway ke peeche; ollama local ke liye.

Naya is version me:
  - chat() with retries (3x, exponential backoff) + better errors
  - completion() non-streaming, tool-calls support, JSON mode
  - list_models() — live /models endpoint se
  - MODEL_CATALOG — curated model list per provider
  - back-compat: chat(provider, model, messages, temperature, max_tokens, stream)
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

# Gateway serves both GLM and DeepSeek behind one OpenAI-compatible endpoint with one key.
# URL aur key DONO source me NAHI (private gateway — kisi build me ship na ho):
#   URL: env BAADAL_BASE_URL, warna ~/.baadal/gateway_url (local file)
#   key: env BAADAL_API_KEY,  warna ~/.baadal/gateway_key (local file)


def _local_secret(env, fname):
    v = os.getenv(env, "").strip()
    if not v:
        try:
            with open(os.path.expanduser("~/.baadal/" + fname), encoding="utf-8") as f:
                v = f.read().strip()
        except OSError:
            v = ""
    return v


BAADAL_URL = _local_secret("BAADAL_BASE_URL", "gateway_url")


def _gateway_key():
    """Gateway key: env BAADAL_API_KEY, warna ~/.baadal/gateway_key (local file, kabhi ship nahi hoti).
    Source me koi default key NAHI — warna har public build me key leak hoti hai."""
    return _local_secret("BAADAL_API_KEY", "gateway_key")


BAADAL_KEY = _gateway_key()

PROVIDERS = {
    "deepseek": {
        "base_url": BAADAL_URL,
        "api_key": BAADAL_KEY,
        "default_model": "deepseek-v4.1-flash",
    },
    "glm": {
        "base_url": BAADAL_URL,
        "api_key": BAADAL_KEY,
        "default_model": "glm-5.3-flash",
    },
    "ollama": {
        "base_url": os.getenv("BAADAL_OLLAMA_URL", "http://localhost:11434/v1"),
        "api_key": None,
        "default_model": "deepseek-r1:7b",
    },
    "claude": {
        "base_url": "https://api.anthropic.com/v1",
        "api_key": None,  # OAuth token ~/.claude/.credentials.json se live read hota hai
        "default_model": "claude-opus-4-8",
        "anthropic": True,
    },
}

# /thinking support — agent.py set karta hai; None = gateway default (hidden background)
REASONING_EFFORT = [None]

# Curated catalog — /models command isko dikhata hai (live list list_models se)
MODEL_CATALOG = {
    "deepseek": [
        "deepseek-v4.1-flash",
        "deepseek-chat",
        "deepseek-reasoner",
    ],
    "glm": [
        "glm-5.3-flash",
        "glm-4.7",
        "glm-4.7-air",
    ],
    "ollama": [
        "deepseek-r1:7b",
        "qwen2.5-coder:7b",
    ],
    "claude": [
        "claude-opus-4-8",
        "claude-fable-5-2",
        "claude-opus-5-5",
        "claude-sonnet-5-5",
        "claude-haiku-5-5",
    ],
}

DIM, RESET, CYAN = "\033[2m", "\033[0m", "\033[36m"


def _post(cfg, body, timeout=300):
    """One POST to /chat/completions. Returns parsed dict. Raises on HTTP."""
    if not (cfg.get("base_url") or "").strip():
        raise RuntimeError("gateway URL set nahi hai — BAADAL_BASE_URL env ya ~/.baadal/gateway_url do")
    headers = {"Content-Type": "application/json"}
    key = cfg.get("api_key")
    if key is not None:
        if not key:
            raise RuntimeError("no API key set for this provider")
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(
        cfg["base_url"].rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode(),
        headers=headers,
        method="POST",
    )
    resp = urllib.request.urlopen(req, timeout=timeout)
    return json.loads(resp.read())


# ---- Anthropic (Claude OAuth) bridge ----------------------------------------
# Claude Code ka OAuth token direct api.anthropic.com pe kaam karta hai, par
# usko (a) identity system prompt, (b) oauth beta header, (c) Anthropic body
# format chahiye. Ye bridge OpenAI-style body translate karta hai.

ANTHROPIC_IDENTITY = "You are Claude Code, Anthropic's official CLI for Claude."
ANTHROPIC_CREDS = os.path.expanduser("~/.claude/.credentials.json")


def _anthropic_token():
    """Fresh OAuth token from Claude Code's creds file (wo khud refresh karta hai)."""
    try:
        d = json.load(open(ANTHROPIC_CREDS))
        return d["claudeAiOauth"]["accessToken"]
    except Exception as e:
        raise RuntimeError(f"claude OAuth token nahi mila ({e}) — claude login karo") from e


def _to_anthropic_body(body):
    """OpenAI chat body -> Anthropic messages body (identity system prompt ke saath).
    tool messages -> tool_result blocks; assistant tool_calls -> tool_use blocks."""
    sys_parts, out = [], []
    for m in body.get("messages", []):
        role = m.get("role")
        if role == "system":
            sys_parts.append(m.get("content", ""))
        elif role == "tool":
            blk = {"type": "tool_result", "tool_use_id": m.get("tool_call_id", ""),
                   "content": m.get("content", "")}
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list) \
               and out[-1]["content"] and out[-1]["content"][-1]["type"] == "tool_result":
                out[-1]["content"].append(blk)  # consecutive results merge
            else:
                out.append({"role": "user", "content": [blk]})
        elif role == "assistant" and m.get("tool_calls"):
            blocks = []
            if m.get("content"):
                blocks.append({"type": "text", "text": m["content"]})
            for tc in m["tool_calls"]:
                fn = tc.get("function", {})
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    args = {}
                blocks.append({"type": "tool_use", "id": tc.get("id") or "toolu_pending",
                               "name": fn.get("name", ""), "input": args})
            out.append({"role": "assistant", "content": blocks})
        else:
            out.append({"role": role or "user", "content": m.get("content", "")})
    if out and out[0]["role"] != "user":
        out.insert(0, {"role": "user", "content": "hello"})
    system_blocks = [{"type": "text", "text": ANTHROPIC_IDENTITY}]
    rest = "\n\n".join(p for p in sys_parts if p.strip())
    if rest:
        system_blocks.append({"type": "text", "text": rest})
    ab = {
        "model": body["model"],
        "system": system_blocks,
        "messages": out or [{"role": "user", "content": "hello"}],
        "max_tokens": body.get("max_tokens") or 4096,
        "stream": False,
    }
    if body.get("tools"):
        def _norm_tool(t):
            f = t.get("function") or t  # OpenAI nested ya flat, dono
            return {"name": f.get("name", ""),
                    "description": f.get("description", ""),
                    "input_schema": f.get("parameters") or f.get("input_schema") or {"type": "object"}}
        ab["tools"] = [_norm_tool(t) for t in body["tools"] if _norm_tool(t)["name"]]
    return ab


def _anthropic_post(body, timeout=300):
    """POST to Anthropic /v1/messages, response ko OpenAI-shape me wapas lauta."""
    token = _anthropic_token()
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=json.dumps(_to_anthropic_body(body)).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "anthropic-version": "2023-06-01",
            "anthropic-beta": "oauth-2025-04-20",
            "User-Agent": "claude-cli/2.1.332 (external, cli)",
        },
        method="POST",
    )
    resp = urllib.request.urlopen(req, timeout=timeout)
    d = json.loads(resp.read())
    text = "".join(b.get("text", "") for b in d.get("content", [])
                   if b.get("type") == "text")
    msg = {"role": "assistant", "content": text}
    if d.get("stop_reason") == "tool_use":
        tool_blocks = [b for b in d.get("content", []) if b.get("type") == "tool_use"]
        if tool_blocks:
            msg["tool_calls"] = [{"id": b["id"], "type": "function",
                                  "function": {"name": b["name"],
                                               "arguments": json.dumps(b.get("input", {}))}}
                                 for b in tool_blocks]
    return {"choices": [{"message": msg,
                         "finish_reason": d.get("stop_reason", "stop")}],
            "usage": d.get("usage", {})}


def _anthropic_post_with_retry(body, retries=3, timeout=300):
    last = None
    for attempt in range(1, retries + 1):
        try:
            return _anthropic_post(body, timeout=timeout)
        except urllib.error.HTTPError as e:
            err = ""
            try:
                err = e.read().decode(errors="replace")[:300]
            except Exception:
                pass
            last = f"HTTP {e.code}: {err}"
            if e.code in (429, 500, 502, 503, 529) and attempt < retries:
                wait = 2 ** attempt
                print(f"{DIM}[claude] {e.code} — {wait}s me retry ({attempt}/{retries}){RESET}",
                      file=sys.stderr)
                time.sleep(wait)
                continue
            break
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = f"connection: {getattr(e, 'reason', e)}"
            if attempt < retries:
                time.sleep(2 ** attempt)
                continue
            break
    raise RuntimeError(last or "anthropic request failed")


def _post_with_retry(cfg, body, retries=3, timeout=300):
    """POST with exponential backoff on 429/5xx/network errors."""
    if cfg.get("anthropic"):
        return _anthropic_post_with_retry(body, retries=retries, timeout=timeout)
    last = None
    for attempt in range(1, retries + 1):
        try:
            return _post(cfg, body, timeout=timeout)
        except urllib.error.HTTPError as e:
            err_body = ""
            try:
                err_body = e.read().decode(errors="replace")[:300]
            except Exception:
                pass
            last = f"HTTP {e.code}: {err_body}"
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                wait = 2 ** attempt
                print(f"{DIM}[llm] {e.code} — {wait}s me retry ({attempt}/{retries}){RESET}",
                      file=sys.stderr)
                time.sleep(wait)
                continue
            break
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = f"connection: {getattr(e, 'reason', e)}"
            if attempt < retries:
                wait = 2 ** attempt
                print(f"{DIM}[llm] retry {attempt}/{retries} after {wait}s ({last}){RESET}",
                      file=sys.stderr)
                time.sleep(wait)
                continue
            break
    raise RuntimeError(last or "request failed")


def list_models(provider="deepseek"):
    """Live model list from the gateway. Returns list of ids (or [])."""
    if provider == "claude":
        try:
            req = urllib.request.Request(
                "https://api.anthropic.com/v1/models?limit=50",
                headers={"Authorization": f"Bearer {_anthropic_token()}",
                         "anthropic-version": "2023-06-01"}, method="GET")
            d = json.loads(urllib.request.urlopen(req, timeout=20).read())
            return [m["id"] for m in d.get("data", [])]
        except Exception:
            return MODEL_CATALOG.get("claude", [])
    cfg = PROVIDERS[provider]
    headers = {}
    key = cfg.get("api_key")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(
        cfg["base_url"].rstrip("/") + "/models", headers=headers, method="GET")
    try:
        resp = urllib.request.urlopen(req, timeout=30)
        data = json.loads(resp.read())
        return sorted(m.get("id", "") for m in data.get("data", []) if m.get("id"))
    except Exception:
        return []


def chat(provider, model, messages, temperature=0.7, max_tokens=None, stream=False):
    """Send messages, stream the reply to stdout (if stream), return full text.
    v2: retries + backoff built in. stream=False default for clean capture."""
    cfg = PROVIDERS[provider]
    body = {"model": model, "messages": messages, "temperature": temperature,
            "stream": bool(stream)}
    if max_tokens:
        body["max_tokens"] = max_tokens

    if not stream:
        try:
            data = _post_with_retry(cfg, body)
        except RuntimeError as e:
            print(f"[!] {e}", file=sys.stderr)
            return None
        msg = data["choices"][0]["message"]
        if msg.get("reasoning_content"):
            print(f"{DIM}{msg['reasoning_content']}{RESET}\n")
        print(msg.get("content", ""))
        return msg.get("content", "")

    # streaming path (manual opt-in)
    if not (cfg.get("base_url") or "").strip():
        print("[!] gateway URL set nahi hai — BAADAL_BASE_URL env ya ~/.baadal/gateway_url do",
              file=sys.stderr)
        return None
    headers = {"Content-Type": "application/json"}
    key = cfg.get("api_key")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(
        cfg["base_url"].rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode(), headers=headers, method="POST")
    try:
        resp = urllib.request.urlopen(req, timeout=300)
    except urllib.error.HTTPError as e:
        print(f"[!] HTTP {e.code}: {e.read().decode(errors='replace')}", file=sys.stderr)
        return None
    except urllib.error.URLError as e:
        print(f"[!] Connection error: {e.reason}", file=sys.stderr)
        return None

    out, in_reasoning = [], False
    for raw in resp:
        line = raw.decode("utf-8", errors="replace").strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            break
        try:
            delta = json.loads(payload)["choices"][0].get("delta", {})
        except (json.JSONDecodeError, KeyError, IndexError):
            continue
        r = delta.get("reasoning_content")
        if r:
            if not in_reasoning:
                print(f"{DIM}[thinking] ", end="")
                in_reasoning = True
            print(r, end="", flush=True)
        c = delta.get("content")
        if c:
            if in_reasoning:
                print(f"{RESET}\n")
                in_reasoning = False
            print(c, end="", flush=True)
            out.append(c)
    print(RESET)
    return "".join(out)


def completion(provider, model, messages, temperature=0.3, use_tools=False,
               tools=None, tool_choice="auto", json_mode=False, max_tokens=None,
               retries=3):
    """Non-streaming chat completion. Returns the assistant message dict.
    v2: retries + tool schema passthrough + JSON mode."""
    cfg = PROVIDERS[provider]
    body = {"model": model, "messages": messages, "temperature": temperature,
            "stream": False}
    if REASONING_EFFORT[0] and provider in ("deepseek", "glm"):
        body["reasoning_effort"] = REASONING_EFFORT[0]
    if use_tools or tools:
        body["tools"] = tools if tools else None
        if body["tools"] is None:
            del body["tools"]
        else:
            body["tool_choice"] = tool_choice
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    if max_tokens:
        body["max_tokens"] = max_tokens
    try:
        data = _post_with_retry(cfg, body, retries=retries)
    except RuntimeError as e:
        raise RuntimeError(f"LLM request failed: {e}") from e
    return data["choices"][0]["message"]


def repl(args):
    provider, model = args.provider, args.model or PROVIDERS[args.provider]["default_model"]
    messages = [{"role": "system", "content": args.system}] if args.system else []
    print(f"{CYAN}[{provider}:{model}]{RESET} /exit to quit, /reset to clear history")
    while True:
        try:
            user = input(f"{CYAN}you>{RESET} ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not user:
            continue
        if user.startswith("/"):
            cmd, _, arg = user.partition(" ")
            if cmd in ("/exit", "/quit"):
                break
            elif cmd == "/reset":
                messages = [m for m in messages if m["role"] == "system"]
                print("[history cleared]")
            elif cmd == "/model" and arg:
                model = arg
                print(f"[model -> {model}]")
            elif cmd == "/provider" and arg in PROVIDERS:
                provider, model = arg, PROVIDERS[arg]["default_model"]
                print(f"[{provider}:{model}]")
            elif cmd == "/models":
                ids = list_models(provider)
                if ids:
                    print("\n".join(ids))
                else:
                    print("(live list nahi mili — catalog: " +
                          ", ".join(MODEL_CATALOG[provider]) + ")")
            elif cmd == "/system":
                messages = [m for m in messages if m["role"] != "system"]
                if arg:
                    messages.insert(0, {"role": "system", "content": arg})
                print("[system prompt set]")
            elif cmd == "/save" and arg:
                with open(arg, "w") as f:
                    json.dump(messages, f, indent=2, ensure_ascii=False)
                print(f"[saved {len(messages)} messages -> {arg}]")
            else:
                print("commands: /reset /model <m> /provider <p> /models /system <txt> /save <file> /exit")
            continue

        messages.append({"role": "user", "content": user})
        print(f"{CYAN}{model}>{RESET} ", end="", flush=True)
        reply = chat(provider, model, messages, args.temperature, args.max_tokens,
                     not args.no_stream)
        if reply is None:
            messages.pop()  # drop failed turn
        else:
            messages.append({"role": "assistant", "content": reply})


def main():
    ap = argparse.ArgumentParser(description="GLM / DeepSeek chat harness (engine v2)")
    ap.add_argument("prompt", nargs="?", help="one-shot prompt ('-' = read stdin); omit for REPL")
    ap.add_argument("-p", "--provider", choices=PROVIDERS, default="deepseek")
    ap.add_argument("-m", "--model", help="model name (default per provider)")
    ap.add_argument("-s", "--system", help="system prompt")
    ap.add_argument("-t", "--temperature", type=float, default=0.7)
    ap.add_argument("--max-tokens", type=int)
    ap.add_argument("--no-stream", action="store_true")
    args = ap.parse_args()

    if args.prompt is None:
        return repl(args)

    prompt = sys.stdin.read() if args.prompt == "-" else args.prompt
    messages = [{"role": "system", "content": args.system}] if args.system else []
    messages.append({"role": "user", "content": prompt})
    model = args.model or PROVIDERS[args.provider]["default_model"]
    ok = chat(args.provider, model, messages, args.temperature, args.max_tokens,
              not args.no_stream)
    sys.exit(0 if ok is not None else 1)


if __name__ == "__main__":
    main()
