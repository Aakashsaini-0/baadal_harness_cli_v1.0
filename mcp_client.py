#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
mcp_client.py — Baadal ka MCP (Model Context Protocol) client.

Stdlib-only JSON-RPC 2.0 client over stdio. Ek curated set of MCP servers
(filesystem, memory, sequential-thinking, fetch, git, playwright…) jinhe Baadal
background me launch karke unke tools model ko de deta hai — "mcp_<server>_<tool>"
naam se. Node missing ho to auto-install (Windows: winget), npx se servers chalte
hain. User Settings me apne servers bhi add kar sakta hai (cfg["mcp_servers"]).

Design:
- koi install apne-aap nahi; ensure_node() tabhi install karta hai jab user MCP enable kare.
- har server apne subprocess me; ek reader thread id->response map karta hai.
- server crash ho to us server ke tools gayab, baaki chalte rehte hain (graceful).
"""
import json
import os
import shutil
import subprocess
import threading
import time
import uuid

IS_WINDOWS = (os.name == "nt")
NO_WINDOW = 0x08000000 if IS_WINDOWS else 0
PROTOCOL = "2024-11-05"


def _si():
    """v6.7 no-flash: STARTUPINFO with SW_HIDE. CREATE_NO_WINDOW alone can still flash a console
    for .cmd shims (npx/npm/uvx) and their children; SW_HIDE makes it bulletproof on Windows."""
    if not IS_WINDOWS:
        return None
    try:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0          # SW_HIDE
        return si
    except Exception:
        return None

# ---------------------------------------------------------------- curated registry
# command: launcher ("npx" node-based, ya "uvx" python-based). args me package + extra.
# enabled: default on/off. root ki jagah {home} placeholder user home se bharta hai.
def workspace_dir():
    """filesystem MCP ka root: poora home nahi, sirf ek dedicated Baadal workspace."""
    d = os.path.join(os.path.expanduser("~"), "BaadalWorkspace")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return d


def default_servers():
    ws = workspace_dir()
    return [
        {"name": "filesystem", "command": "npx",
         "args": ["-y", "@modelcontextprotocol/server-filesystem", ws],
         "desc": "Read/write/search files in ~/BaadalWorkspace", "enabled": True, "kind": "node"},
        {"name": "memory", "command": "npx",
         "args": ["-y", "@modelcontextprotocol/server-memory"],
         "desc": "Persistent knowledge-graph memory", "enabled": True, "kind": "node"},
        {"name": "sequential-thinking", "command": "npx",
         "args": ["-y", "@modelcontextprotocol/server-sequential-thinking"],
         "desc": "Structured step-by-step reasoning", "enabled": True, "kind": "node"},
        {"name": "fetch", "command": "uvx", "args": ["mcp-server-fetch"],
         "desc": "Fetch a URL and return its content as markdown", "enabled": True, "kind": "python"},
        {"name": "git", "command": "uvx", "args": ["mcp-server-git"],
         "desc": "Inspect and operate on git repositories", "enabled": False, "kind": "python"},
        {"name": "time", "command": "uvx", "args": ["mcp-server-time"],
         "desc": "Time and timezone conversions", "enabled": False, "kind": "python"},
        {"name": "everything", "command": "npx",
         "args": ["-y", "@modelcontextprotocol/server-everything"],
         "desc": "Reference/demo server (all MCP features)", "enabled": False, "kind": "node"},
        {"name": "playwright", "command": "npx", "args": ["-y", "@playwright/mcp@latest"],
         "desc": "Browser automation via Playwright (alt to Baadal's own browser)",
         "enabled": False, "kind": "node"},
    ]


def _which(name):
    return shutil.which(name) or (shutil.which(name + ".cmd") if IS_WINDOWS else None) \
        or (shutil.which(name + ".exe") if IS_WINDOWS else None)


def node_present():
    return bool(_which("node") and _which("npx"))


def uvx_present():
    return bool(_which("uvx"))


def ensure_node(progress=None):
    """Node missing ho to install (Windows: winget). Returns (ok, msg)."""
    if node_present():
        return True, "node present"
    if progress:
        progress("📦 Installing Node.js (for npx MCP servers)…")
    if IS_WINDOWS:
        if not _which("winget"):
            return False, "winget nahi — Node manually install karo: https://nodejs.org"
        try:
            p = subprocess.run(["powershell", "-NoProfile", "-Command",
                                "winget install -e --id OpenJS.NodeJS.LTS "
                                "--accept-package-agreements --accept-source-agreements"],
                               capture_output=True, text=True, timeout=1200, creationflags=NO_WINDOW,
                               startupinfo=_si())
            ok = p.returncode == 0 or "already installed" in (p.stdout + p.stderr).lower()
            return ok, (p.stdout + p.stderr)[-800:]
        except Exception as e:
            return False, str(e)
    # Linux: apt/pacman — install apne-aap nahi, bas bata do
    return False, "Node nahi mila — `sudo apt install nodejs npm` ya nvm se install karo."


def _resolve_argv(server):
    """Launcher ko real path pe resolve karo; Windows pe npx/.cmd ke liye cmd /c."""
    cmd = server.get("command", "")
    args = list(server.get("args", []))
    exe = _which(cmd) or cmd
    if IS_WINDOWS and (exe.lower().endswith(".cmd") or cmd in ("npx", "npm")):
        return ["cmd", "/c", cmd] + args
    return [exe] + args


# ---------------------------------------------------------------- one server
class McpServer:
    def __init__(self, spec):
        self.spec = spec
        self.name = spec["name"]
        self.proc = None
        self.tools = []                 # [{name, description, inputSchema}]
        self.alive = False
        self.error = ""
        self._id = 0
        self._pending = {}              # id -> [event, result]
        self._lock = threading.Lock()
        self._reader = None

    def _next_id(self):
        with self._lock:
            self._id += 1
            return self._id

    def start(self, timeout=60):
        argv = _resolve_argv(self.spec)
        env = dict(os.environ)
        env.update(self.spec.get("env") or {})
        try:
            self.proc = subprocess.Popen(
                argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, bufsize=1, env=env,
                creationflags=NO_WINDOW if IS_WINDOWS else 0, startupinfo=_si())
        except Exception as e:
            self.error = "launch fail: %s" % e
            return False
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        try:
            init = self._request("initialize", {
                "protocolVersion": PROTOCOL, "capabilities": {},
                "clientInfo": {"name": "Baadal", "version": "6.0"}}, timeout=timeout)
            if init is None:
                self.error = "initialize timeout/crash"
                self.stop()
                return False
            self._notify("notifications/initialized", {})
            res = self._request("tools/list", {}, timeout=timeout)
            self.tools = (res or {}).get("tools", []) if isinstance(res, dict) else []
            self.alive = True
            return True
        except Exception as e:
            self.error = str(e)
            self.stop()
            return False

    def _read_loop(self):
        try:
            for line in self.proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except Exception:
                    continue
                mid = msg.get("id")
                if mid is not None and mid in self._pending:
                    slot = self._pending[mid]
                    slot[1] = msg
                    slot[0].set()
        except Exception:
            pass
        self.alive = False

    def _send(self, obj):
        if not self.proc or self.proc.poll() is not None:
            raise RuntimeError("server %s not running" % self.name)
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()

    def _notify(self, method, params):
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def _request(self, method, params, timeout=60):
        mid = self._next_id()
        ev = threading.Event()
        self._pending[mid] = [ev, None]
        try:
            self._send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params})
        except Exception:
            self._pending.pop(mid, None)
            raise
        got = ev.wait(timeout)
        slot = self._pending.pop(mid, None)
        if not got or not slot or slot[1] is None:
            return None
        msg = slot[1]
        if "error" in msg:
            return {"__error__": msg["error"]}
        return msg.get("result")

    def call_tool(self, tool_name, arguments, timeout=180):
        res = self._request("tools/call", {"name": tool_name, "arguments": arguments or {}},
                            timeout=timeout)
        if res is None:
            return "error: no response from MCP server '%s' (timeout)" % self.name
        if isinstance(res, dict) and "__error__" in res:
            return "error: " + json.dumps(res["__error__"])[:500]
        # result.content = [{type:text,text}] usually
        out = []
        for blk in (res.get("content") or []) if isinstance(res, dict) else []:
            if blk.get("type") == "text":
                out.append(blk.get("text", ""))
            else:
                out.append(json.dumps(blk)[:500])
        if isinstance(res, dict) and res.get("isError"):
            return "tool error: " + ("\n".join(out) or json.dumps(res)[:500])
        return "\n".join(out) if out else json.dumps(res)[:2000]

    def stop(self):
        self.alive = False
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=5)
                except Exception:
                    self.proc.kill()
        except Exception:
            pass


# ---------------------------------------------------------------- manager
def _sanitize(s):
    return "".join(c if c.isalnum() else "_" for c in str(s)).strip("_")[:48]


class McpManager:
    def __init__(self, servers=None):
        self.specs = servers if servers is not None else default_servers()
        self.servers = {}               # name -> McpServer
        self.tool_map = {}              # exposed_name -> (server_name, real_tool_name)
        self.status = {}                # name -> "up"/"down: reason"/"skipped: reason"
        self._started = False

    def enabled_specs(self):
        return [s for s in self.specs if s.get("enabled")]

    def start_all(self, progress=None, per_timeout=60, max_tools_per_server=40, install_node=True):
        """Enabled servers launch karo (background se call karna). Node/uvx missing ko gracefully skip.
        install_node=False (background autostart) -> Node missing ho to install NAHI karte, bas skip
        (warna app launch pe winget Node install trigger ho ke sab laggy ho jaata hai)."""
        self._started = True
        specs = self.enabled_specs()
        need_node = any(s.get("kind") == "node" for s in specs)
        if need_node and not node_present() and install_node:
            ensure_node(progress)
        for spec in specs:
            name = spec["name"]
            kind = spec.get("kind")
            if kind == "node" and not node_present():
                self.status[name] = "skipped: node nahi hai"
                continue
            if kind == "python" and not uvx_present():
                self.status[name] = "skipped: uvx/uv nahi hai (pip install uv)"
                continue
            if progress:
                progress("🔌 Starting MCP '%s'…" % name)
            srv = McpServer(spec)
            try:
                ok = srv.start(timeout=per_timeout)
            except Exception as e:
                ok, srv.error = False, str(e)
            if ok:
                self.servers[name] = srv
                for t in srv.tools[:max_tools_per_server]:
                    exposed = "mcp_%s_%s" % (_sanitize(name), _sanitize(t.get("name")))
                    self.tool_map[exposed] = (name, t.get("name"))
                self.status[name] = "up (%d tools)" % len(srv.tools)
            else:
                self.status[name] = "down: " + (srv.error or "unknown")[:120]
        return self.status

    def tool_schemas(self):
        """OpenAI-function schemas for every exposed MCP tool."""
        out = []
        for exposed, (sname, rtool) in self.tool_map.items():
            srv = self.servers.get(sname)
            if not srv:
                continue
            meta = next((t for t in srv.tools if t.get("name") == rtool), {})
            schema = meta.get("inputSchema") or {"type": "object", "properties": {}}
            if not isinstance(schema, dict) or schema.get("type") != "object":
                schema = {"type": "object", "properties": {}}
            desc = ("[MCP:%s] %s" % (sname, meta.get("description") or rtool))[:900]
            out.append({"type": "function", "function": {
                "name": exposed, "description": desc, "parameters": schema}})
        return out

    def is_mcp_tool(self, name):
        return name in self.tool_map

    def call(self, exposed_name, arguments):
        if exposed_name not in self.tool_map:
            return "error: unknown MCP tool %s" % exposed_name
        sname, rtool = self.tool_map[exposed_name]
        srv = self.servers.get(sname)
        if not srv or not srv.alive:
            return "error: MCP server '%s' is down" % sname
        try:
            return srv.call_tool(rtool, arguments)
        except Exception as e:
            return "error: %s: %s" % (type(e).__name__, e)

    def status_report(self):
        lines = []
        for s in self.specs:
            nm = s["name"]
            if not s.get("enabled"):
                lines.append("○ %s — off" % nm)
            else:
                lines.append("● %s — %s" % (nm, self.status.get(nm, "pending")))
        lines.append("Total exposed MCP tools: %d" % len(self.tool_map))
        return "\n".join(lines)

    def stop_all(self):
        for srv in self.servers.values():
            srv.stop()
        self.servers.clear()
        self.tool_map.clear()
