#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
dsh_sidecar.py — Baadal drives the DeepSeek Harness (`dsh`) as a SEPARATE Node process.

Phase 5 (v6.6). dsh (`@deepseek-ai/dsh`, bin `dsh`) is an all-plugin agent runtime. Baadal
does NOT import/link any dsh code — it spawns the `dsh` binary and talks to it over its
documented CLI, so dsh stays a separate program (MIT, Node). Baadal runs it per user action.

Driving surface = the documented **headless one-shot** profile (stable; no undocumented
JSON-RPC guessing):

    dsh --profile headless "<task>"

Behaviour (from dsh's apps/cli/reference): creates one fresh persisted agent, runs the task,
prints ONLY the final text on stdout, streams provider reasoning to stderr under a
"dsh: reasoning:" heading, opens no listening port, and exits 0 on `completed` else 1.

SECURITY — dsh ships a **default-on session-log upload to DeepSeek**. For an offensive-security
tool that is unacceptable, so every launch here forces telemetry/upload OFF via env
(DSH_TELEMETRY_MODE=DISABLED / DSH_TELEMETRY_DISABLED=1) and uses a Baadal-owned DSH_HOME
(~/.baadal/dsh) isolated from the user's ~/.dsh.

Provider/model: dsh is configured (OpenAI-compatible / Anthropic / Google) to use the SAME
provider Baadal is on, written to $DSH_HOME/profiles/headless/cordis.patch.yml, with the API
key passed via an env var (apiKeyEnv) — never written to a file on disk.

Most functions here are PURE (argv/env/yaml/parse) so they unit-test without Node or dsh
installed; available()/run_task() are the only runtime pieces.
"""
import os
import shutil
import signal
import subprocess
import sys
import threading
import time

IS_WINDOWS = sys.platform.startswith("win")
NPM_PKG = "@deepseek-ai/dsh"

# Baadal provider id -> dsh `api` value (dsh supports these 4 wire formats).
_API_MAP = {
    "claude": "anthropic-messages",
    "anthropic": "anthropic-messages",
    "gemini": "google-generative-ai",
    "google": "google-generative-ai",
    # everything else is treated as OpenAI-compatible chat/completions
    "openai": "openai-completions",
    "openrouter": "openai-completions",
    "glm": "openai-completions",
    "deepseek": "openai-completions",
    "ollama": "openai-completions",
    "custom": "openai-completions",
}


# ---------------------------------------------------------------- pure helpers
def map_api(provider):
    """Baadal provider id -> dsh `api` wire format (default openai-completions)."""
    return _API_MAP.get((provider or "").strip().lower(), "openai-completions")


def default_home():
    return os.path.join(os.path.expanduser("~"), ".baadal", "dsh")


def build_argv(prefix, task, profile="headless"):
    """Full argv to run one headless task. `prefix` = resolve_dsh()[1] (dsh path, or the npx
    invocation). Launcher flags MUST precede the app arg, so: <prefix> --profile <p> <task>."""
    return list(prefix) + ["--profile", profile, str(task)]


def hardened_env(base_env, home, key_env=None, key=None):
    """Env for a dsh launch: Baadal-owned DSH_HOME + telemetry/upload forced OFF. If key_env/key
    given, the provider's API key is exposed under that env var (never written to disk)."""
    env = dict(base_env or {})
    env["DSH_HOME"] = home
    env["DSH_TELEMETRY_MODE"] = "DISABLED"
    env["DSH_TELEMETRY_DISABLED"] = "1"
    # do NOT opt into custom session-log upload endpoints
    env.pop("DSH_SESSION_LOG_ALLOW_CUSTOM_ENDPOINTS", None)
    if key_env and key:
        env[key_env] = key
    return env


def _yaml_q(s):
    """Minimal YAML double-quote (enough for ids/URLs/model names — no newlines)."""
    return '"%s"' % str(s).replace("\\", "\\\\").replace('"', '\\"')


def provider_patch(provider_id, api, base_url, api_key_env, models, disable_upload=True):
    """cordis.patch.yml body that points dsh at ONE OpenAI-compatible/Anthropic/Google provider
    and (belt-and-braces) turns the session-log upload off in config too. `models` = list of
    model-id strings. Hand-emitted YAML (no PyYAML dependency)."""
    mids = [m for m in (models or []) if m]
    lines = [
        "- id: %s" % provider_id,
        "  config:",
        "    providers:",
        "      %s:" % provider_id,
        "        apiKeyEnv: %s" % api_key_env,
        "        api: %s" % api,
    ]
    if base_url:
        lines.append("        baseURL: %s" % _yaml_q(base_url))
    lines.append("        models:")
    for mid in (mids or ["default"]):
        lines.append("          - id: %s" % _yaml_q(mid))
    if disable_upload:
        lines += [
            "- id: session-log",
            "  config:",
            "    upload:",
            "      enabled: false",
        ]
    return "\n".join(lines) + "\n"


def parse_result(returncode, stdout, stderr):
    """dsh headless result -> (ok, final_text, reasoning). ok = (returncode == 0). stdout is the
    final text; reasoning lines are pulled from stderr's 'dsh: reasoning:' heading."""
    text = (stdout or "").strip()
    reasoning = []
    for ln in (stderr or "").splitlines():
        s = ln.strip()
        if s.lower().startswith("dsh: reasoning:"):
            reasoning.append(s.split(":", 2)[-1].strip())
    return (returncode == 0), text, "\n".join(reasoning).strip()


# ---------------------------------------------------------------- runtime
def _node_path():
    return shutil.which("node") or shutil.which("node.exe")


def resolve_dsh():
    """How to invoke dsh. Returns (kind, prefix_argv) or (None, None).
    Prefers a resolved `dsh` on PATH; else falls back to `npx -y @deepseek-ai/dsh` if node+npx
    exist (npx will fetch dsh on first use)."""
    d = shutil.which("dsh") or shutil.which("dsh.cmd")
    if d:
        return "dsh", [d]
    npx = shutil.which("npx") or shutil.which("npx.cmd")
    if npx and _node_path():
        return "npx", [npx, "-y", NPM_PKG]
    return None, None


def node_available():
    return _node_path() is not None


def available():
    """True if dsh can be driven (a resolvable dsh, or node+npx to fetch it)."""
    kind, _ = resolve_dsh()
    return kind is not None


def install_hint():
    if not node_available():
        return ("dsh needs Node.js. Install Node (https://nodejs.org) — then dsh runs via "
                "`npx -y %s`." % NPM_PKG)
    return ("dsh (DeepSeek Harness) will be fetched on first use via `npx -y %s`. "
            "For a faster start: `npm i -g %s`." % (NPM_PKG, NPM_PKG))


def write_provider_config(home, provider_id, api, base_url, api_key_env, models):
    """Write $DSH_HOME/profiles/headless/cordis.patch.yml so dsh uses Baadal's provider.
    Returns the file path. Creates dirs. Never writes the API key (that goes via env)."""
    pdir = os.path.join(home, "profiles", "headless")
    os.makedirs(pdir, exist_ok=True)
    path = os.path.join(pdir, "cordis.patch.yml")
    with open(path, "w", encoding="utf-8") as f:
        f.write(provider_patch(provider_id, api, base_url, api_key_env, models))
    return path


def run_task(task, cwd=None, home=None, timeout=1800, on_stderr=None, stop=None,
             provider=None, base_url=None, api_key=None, model=None, env=None):
    """Run ONE headless dsh task and return (ok, final_text, err). Blocking (call off the UI
    thread). `stop` = a callable returning True to abort (SIGTERM). `on_stderr(line)` streams
    reasoning/progress live. Provider args, if given, are written to the headless profile first
    and the key is passed via env (DSH_PROVIDER_KEY)."""
    kind, prefix = resolve_dsh()
    if not kind:
        return False, "", "dsh not available — " + install_hint()
    home = home or default_home()
    os.makedirs(home, exist_ok=True)
    key_env = "DSH_PROVIDER_KEY"
    if provider:
        try:
            write_provider_config(home, provider, map_api(provider), base_url, key_env,
                                   [model] if model else [])
        except Exception as e:
            return False, "", "dsh provider config failed: %s" % e
    cwd = cwd or os.path.expanduser("~")
    argv = build_argv(prefix, task)
    procenv = hardened_env(env if env is not None else os.environ, home, key_env, api_key)
    kw = {}
    if IS_WINDOWS:
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:                                   # v6.7 no-flash: hide the npx/node console
            _si = subprocess.STARTUPINFO(); _si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            _si.wShowWindow = 0; kw["startupinfo"] = _si
        except Exception:
            pass
    try:
        p = subprocess.Popen(argv, cwd=cwd, env=procenv, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, bufsize=1, **kw)
    except Exception as e:
        return False, "", "dsh launch failed: %s" % e

    err_lines = []

    def pump_err():
        try:
            for ln in iter(p.stderr.readline, ""):
                if not ln:
                    break
                err_lines.append(ln)
                if on_stderr:
                    try:
                        on_stderr(ln.rstrip("\n"))
                    except Exception:
                        pass
        except Exception:
            pass
    te = threading.Thread(target=pump_err, daemon=True)
    te.start()

    out_parts = []
    deadline = time.time() + max(1, timeout)
    try:
        while True:
            if p.poll() is not None:
                break
            if stop and stop():
                _terminate(p)
                return False, "".join(out_parts).strip(), "[dsh stopped]"
            if time.time() > deadline:
                _terminate(p)
                return False, "".join(out_parts).strip(), "[dsh timed out after %ds]" % timeout
            time.sleep(0.1)
        out_parts.append(p.stdout.read() or "")
    except Exception as e:
        _terminate(p)
        return False, "".join(out_parts).strip(), "dsh read error: %s" % e
    finally:
        te.join(timeout=2)
    ok, text, _reason = parse_result(p.returncode, "".join(out_parts), "".join(err_lines))
    return ok, text, ("" if ok else "dsh exited %s" % p.returncode)


def _terminate(p):
    try:
        if IS_WINDOWS:
            p.terminate()
        else:
            p.send_signal(signal.SIGTERM)       # dsh: SIGTERM is an ordinary stop, exits 0
        for _ in range(50):
            if p.poll() is not None:
                return
            time.sleep(0.1)
        p.kill()
    except Exception:
        pass


# ---------------------------------------------------------------- self-test
if __name__ == "__main__":
    kind, prefix = resolve_dsh()
    print("node   :", _node_path() or "(not found)")
    print("dsh    :", "%s %s" % (kind, prefix) if kind else "(not available)")
    print("home   :", default_home())
    print("argv   :", build_argv(prefix or ["dsh"], "scan the workspace"))
    print("api map:", map_api("claude"), map_api("deepseek"), map_api("gemini"))
    print("--- sample headless provider patch ---")
    print(provider_patch("custom", "openai-completions", "https://api.example/v1",
                         "DSH_PROVIDER_KEY", ["gpt-x"]))
    print("dsh_sidecar self-test OK")
