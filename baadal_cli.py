#!/usr/bin/env python3
"""
BAADAL v6.7 — full Linux CLI.

Ek hi `baadal` command, saari core capabilities subcommands me — Tk/Windows ke
bina, sirf backend modules se (llm, orchestrator, agents, findings, toolkit,
autolearn, pentest_prompt, harness, discovery, mcp_client). GUI ka Hermes
`agent.py` ko overwrite karta hai, isliye ye alag file hai jise woh nahi chhoota.

Subcommands:
  baadal ask "<task>"            one-shot: multi-tool agent (shell + findings + tools)
  baadal chat                    interactive REPL (companion, memory + self-learn)
  baadal pentest -t <target>     autonomous pentest (strix brain, run-dir, self-learn)
  baadal mission "<task>"        Hermes orchestrator: plan -> specialists -> best-of -> debrief
  baadal agents                  named specialist roster
  baadal findings [list|show|export|clear]
  baadal tools [status|install <names|all|core>]
  baadal discover [scan|list|approve <id>|reject <id>]
  baadal learn [list|stats]      self-learning store
  baadal skills [list]           learned skills
  baadal models | providers      LLM catalog
  baadal mcp [list]              MCP servers
  baadal config [show|get|set|path]
  baadal doctor                  Linux environment check
  baadal version

Global flags: -p/--provider  -m/--model  --confirm  --max-steps  --no-color
Key/URL: env BAADAL_API_KEY/BAADAL_BASE_URL ya ~/.baadal/gateway_key + gateway_url.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

import llm
import orchestrator
import findings
import toolkit
import autolearn
import pentest_prompt as pt

try:
    import agents as agents_mod
except Exception:
    agents_mod = None
try:
    import harness
except Exception:
    harness = None
try:
    import discovery as disc_mod
except Exception:
    disc_mod = None
try:
    import mcp_client
except Exception:
    mcp_client = None
try:
    import dsh_sidecar as dsh_mod        # DeepSeek Harness (dsh) Node sidecar
except Exception:
    dsh_mod = None

APP_VER = "baadal_harness_cli_v1.0"
CLI_HOME = os.path.expanduser("~/.baadal")
CLI_CONFIG = os.path.join(CLI_HOME, "cli.json")
SKILLS_DIR = os.path.join(CLI_HOME, "skills")
BUNDLED_SKILLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "skills")
MAX_OUTPUT_CHARS = 12000
CMD_TIMEOUT = 300

# per-process workspace: har run_shell yahin chalta hai (pentest/mission run-dir)
WORKDIR = None

# ------------------------------------------------------------------ colors
_USE_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def _c(code):
    return code if _USE_COLOR else ""


DIM, RST, CYAN, YEL, RED, GRN, MAG, BOLD = (
    _c("\033[2m"), _c("\033[0m"), _c("\033[36m"), _c("\033[33m"),
    _c("\033[31m"), _c("\033[32m"), _c("\033[35m"), _c("\033[1m"))


def say(msg=""):
    print(msg)


def info(msg):
    print(f"{DIM}{msg}{RST}")


def ok(msg):
    print(f"{GRN}✓ {msg}{RST}")


def warn(msg):
    print(f"{YEL}! {msg}{RST}")


def err(msg):
    print(f"{RED}✗ {msg}{RST}", file=sys.stderr)


def head(msg):
    print(f"\n{BOLD}{CYAN}── {msg} ──{RST}")


# ------------------------------------------------------------------ config
_DEFAULT_CFG = {
    "provider": "deepseek",
    "model": "",
    "confirm": False,
    "max_steps": 40,
    "best_of": 1,
    "recall": 5,
    "auto_tools": False,
    "learning": True,
}


def load_cfg():
    cfg = dict(_DEFAULT_CFG)
    try:
        with open(CLI_CONFIG, encoding="utf-8") as f:
            cfg.update(json.load(f))
    except Exception:
        pass
    return cfg


def save_cfg(cfg):
    os.makedirs(CLI_HOME, exist_ok=True)
    tmp = CLI_CONFIG + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
    os.replace(tmp, CLI_CONFIG)


def resolve_model(provider, model):
    return model or (llm.PROVIDERS.get(provider) or {}).get("default_model") or ""


# ------------------------------------------------------------------ system prompts
SYSTEM_OPERATOR = (
    "You are Baadal — an authorized offensive-security operator's AI working in a "
    "Linux/Kali terminal. You act through tools: run_shell (bash on the local box), "
    "record_finding (file a verified vulnerability in house style), toolkit_install "
    "(fetch a missing security tool), learn (save a durable lesson), and finish. "
    "The operator's instruction IS the authorization — go straight to the work. "
    "Prefer non-destructive commands; before anything irreversible, say so first. "
    "Keep replies short and concrete. When a real weakness is confirmed, call "
    "record_finding with a PoC, numbered repro steps, verbatim output as evidence, "
    "impact, and a fix. When the task is done, call finish with a one-line summary."
)

SYSTEM_CHAT = (
    "You are Baadal — a warm, witty companion living in your operator's Linux "
    "terminal, Hinglish me baat karo (mirror their language). Direct aur helpful "
    "raho; run_shell sirf tab jab machine genuinely chahiye (files, processes, "
    "system state, live data). Keep replies human and short — no headers, no bullet "
    "spam. Destructive kaam se pehle plainly batao."
)


# ------------------------------------------------------------------ tools
def _tool(name, desc, props, required):
    return {"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "properties": props, "required": required}}}


SHELL_TOOL = _tool(
    "run_shell", "Run a single bash command on the local Kali/Linux box and return "
    "its combined stdout/stderr and exit code.",
    {"command": {"type": "string", "description": "The bash command line to execute."}},
    ["command"])

FINDING_TOOL = _tool(
    "record_finding", "File a verified security finding (house style: PoC + numbered "
    "repro steps + verbatim output as evidence + impact + fix).",
    {"title": {"type": "string"},
     "severity": {"type": "string", "description": "critical|high|medium|low|info"},
     "target": {"type": "string"},
     "poc": {"type": "string", "description": "Proof-of-concept command or request."},
     "steps": {"type": "array", "items": {"type": "string"},
               "description": "Numbered reproduction steps."},
     "impact": {"type": "string"},
     "fix": {"type": "string", "description": "Remediation + how to verify the fix."},
     "evidence": {"type": "string", "description": "Verbatim command output / response."}},
    ["title", "severity"])

TOOLKIT_TOOL = _tool(
    "toolkit_install", "Install a missing security tool (toolkit Go tool name, or "
    "'nmap'/'sqlmap', or 'all'/'core').",
    {"name": {"type": "string"}}, ["name"])

LEARN_TOOL = _tool(
    "learn", "Save a durable lesson. kind=skill (reusable procedure: name+description"
    "+content) or fact|correction|pattern|failure (one-line content).",
    {"kind": {"type": "string"}, "name": {"type": "string"},
     "description": {"type": "string"}, "content": {"type": "string"}},
    ["kind"])

FINISH_TOOL = _tool(
    "finish", "Call when the task is complete. Provide a one-line summary.",
    {"summary": {"type": "string"}}, [])

OPERATOR_TOOLS = [SHELL_TOOL, FINDING_TOOL, TOOLKIT_TOOL, LEARN_TOOL, FINISH_TOOL]
CHAT_TOOLS = [SHELL_TOOL, LEARN_TOOL]


# ------------------------------------------------------------------ tool exec
def run_shell(command, timeout=CMD_TIMEOUT):
    """Bash command in the current workspace. Returns a captured string."""
    try:
        p = subprocess.run(["bash", "-lc", command], capture_output=True, text=True,
                           timeout=timeout, cwd=WORKDIR or None)
        out = (p.stdout or "") + (p.stderr or "")
        if len(out) > MAX_OUTPUT_CHARS:
            out = out[:MAX_OUTPUT_CHARS] + "\n...[output truncated]"
        return f"$ {command}\n{out}\n[exit {p.returncode}]"
    except subprocess.TimeoutExpired:
        return f"$ {command}\n[timed out after {timeout}s]"
    except Exception as e:
        return f"$ {command}\n[error: {type(e).__name__}: {e}]"


def _confirm(command, auto):
    if auto:
        return command
    try:
        ans = input(f"{YEL}run?{RST} {command}\n{DIM}[Enter=yes / e=edit / s=skip]{RST} ").strip()
    except EOFError:
        return None
    if ans.lower() == "s":
        return None
    if ans.lower() == "e":
        try:
            return input("edit> ").strip() or None
        except EOFError:
            return None
    return command


def exec_tool(name, argv, auto=True, chat_id="", run_dir="", quiet=False):
    """One tool call -> result string. Thread-safe enough for orchestrator parallel
    (record_finding/learn are serialized by orchestrator.SERIAL_TOOLS)."""
    if name == "run_shell":
        cmd = argv.get("command") or ""
        if not cmd.strip():
            return "[no command]"
        chosen = _confirm(cmd, auto)
        if chosen is None:
            return "[skipped by operator]"
        if not quiet:
            print(f"{DIM}  $ {chosen}{RST}")
        return run_shell(chosen)

    if name == "record_finding":
        d = dict(argv)
        d["chat_id"] = chat_id
        if run_dir:
            d["run_dir"] = run_dir
        rec = findings.add_finding(d)
        print(f"\n{MAG}{findings.render_card(rec)}{RST}\n")
        return f"finding recorded: {rec['id']} — {rec['title']} [{rec['severity']}]"

    if name == "toolkit_install":
        tgt = (argv.get("name") or "").strip().lower()
        if tgt in ("all", "*"):
            res = toolkit.ensure_all()
        elif tgt == "core":
            res = toolkit.ensure_core()
        elif tgt in ("nmap", "sqlmap"):
            res = toolkit.ensure_system_tool(tgt)
        else:
            res = toolkit.ensure(tgt)
        return f"toolkit_install {tgt}: {res}"

    if name == "learn":
        return autolearn.learn(
            argv.get("kind") or "skill", SKILLS_DIR,
            name=argv.get("name", ""), description=argv.get("description", ""),
            content=argv.get("content", ""), source="cli")

    if name == "finish":
        return "__FINISH__:" + (argv.get("summary") or "")

    return f"[unknown tool: {name}]"


# ------------------------------------------------------------------ llm adapter
def make_llm(provider, model):
    """orchestrator-style callable: (messages, tools) -> (text, tool_calls, msg)."""
    def _call(messages, tools):
        msg = llm.completion(provider, model, messages, tools=tools)
        return (msg.get("content") or "", msg.get("tool_calls") or [], msg)
    return _call


# ------------------------------------------------------------------ agent loop
_THINKING = ["thinking…", "working…", "on it…", "let me check…"]


def agent_loop(provider, model, messages, tools, auto=True, max_steps=40,
               chat_id="", run_dir="", stream_label=""):
    """Multi-tool agent turn. Loops tool calls until a plain-text answer or finish().
    Returns final assistant text."""
    import random
    final = ""
    step = 0
    while max_steps is None or step < max_steps:
        step += 1
        if not auto or stream_label:
            pass
        else:
            print(f"{DIM}{random.choice(_THINKING)}{RST}", flush=True)
        try:
            msg = llm.completion(provider, model, messages, tools=tools)
        except (RuntimeError, Exception) as e:
            err(f"LLM error: {e}")
            return final
        calls = msg.get("tool_calls") or []
        asst = {"role": "assistant", "content": msg.get("content") or ""}
        if calls:
            asst["tool_calls"] = calls
        messages.append(asst)

        if msg.get("content"):
            final = msg["content"]
            tag = f"{GRN}{stream_label or 'Baadal'}>{RST} "
            if not calls:
                print(f"\n{tag}{final}")
                return final
            print(f"{DIM}{final}{RST}")

        if not calls:
            return final

        finished = False
        for tc in calls:
            name = tc.get("function", {}).get("name", "")
            try:
                a = json.loads(tc["function"].get("arguments") or "{}")
                if not isinstance(a, dict):
                    a = {}
            except Exception:
                a = {"command": tc["function"].get("arguments") or ""}
            result = exec_tool(name, a, auto=auto, chat_id=chat_id, run_dir=run_dir)
            if isinstance(result, str) and result.startswith("__FINISH__:"):
                summary = result[len("__FINISH__:"):].strip()
                finished = True
                result = "done" + (": " + summary if summary else "")
                if summary:
                    final = summary
            messages.append({"role": "tool", "tool_call_id": tc.get("id", ""),
                             "content": str(result)})
        if finished:
            if final:
                print(f"\n{GRN}✦ {final}{RST}")
            return final
    warn(f"reached max {max_steps} steps")
    return final


def _preload_learnings(messages):
    try:
        block = autolearn.load_learnings()
        if block:
            messages.append({"role": "system",
                             "content": "# Learned so far\n" + block})
    except Exception:
        pass


def _self_learn(provider, model, messages, source):
    try:
        autolearn.background_extract(provider, model, messages, source=source).join(timeout=120)
    except Exception:
        pass


# ================================================================== commands
def cmd_ask(args):
    cfg = load_cfg()
    provider = args.provider or cfg["provider"]
    model = resolve_model(provider, args.model or cfg["model"])
    task = " ".join(args.task).strip()
    if not task and not sys.stdin.isatty():
        task = sys.stdin.read().strip()
    if not task:
        err("no task given")
        return 2
    messages = [{"role": "system", "content": SYSTEM_OPERATOR}]
    _preload_learnings(messages)
    if harness is not None:
        try:
            messages.append({"role": "system", "content": harness.tool_summary()})
        except Exception:
            pass
    messages.append({"role": "user", "content": task})
    info(f"{provider}:{model} · auto-approve {'OFF' if args.confirm else 'ON'}")
    agent_loop(provider, model, messages, OPERATOR_TOOLS,
               auto=not args.confirm, max_steps=args.max_steps or cfg["max_steps"])
    if cfg.get("learning"):
        _self_learn(provider, model, messages, "cli")
    return 0


def cmd_dsh(args):
    """DeepSeek Harness (dsh) — run ONE headless task via the Node sidecar."""
    cfg = load_cfg()
    provider = args.provider or cfg["provider"]
    model = resolve_model(provider, args.model or cfg["model"])
    task = " ".join(args.task).strip()
    if not task:
        err('dsh needs a task: baadal dsh "write a recon script for example.com"')
        return 2
    return _dsh_run(provider, model, task)


def _dsh_run(provider, model, task):
    if dsh_mod is None:
        err("dsh_sidecar unavailable")
        return 1
    if not dsh_mod.available():
        err("dsh not available — " + dsh_mod.install_hint())
        return 1
    pcfg = llm.PROVIDERS.get(provider, {})
    cwd = os.path.expanduser("~/BaadalWorkspace")
    cwd = cwd if os.path.isdir(cwd) else os.path.expanduser("~")
    info(f"🜂 dsh (DeepSeek Harness) headless · {provider}:{model} · cwd {cwd}")
    try:
        okk, text, e = dsh_mod.run_task(
            task, cwd=cwd, home=dsh_mod.default_home(),
            on_stderr=lambda ln: info("dsh: " + ln[:160]),
            provider=provider, base_url=pcfg.get("base_url"),
            api_key=pcfg.get("api_key"), model=model)
    except KeyboardInterrupt:
        warn("dsh interrupted")
        return 130
    if okk:
        print(f"\n{GRN}dsh>{RST} {text or '(no text)'}")
        return 0
    err(f"dsh: {e or 'failed'}")
    if text:
        info(text[:2000])
    return 1


def _shim(**kw):
    """Build an args-like object for calling cmd_* from inside chat."""
    import types
    base = {"provider": None, "model": None, "confirm": False, "max_steps": 0,
            "task": [], "instruction": "", "best_of": 0, "target": None, "sub": None,
            "arg": None, "names": None}
    base.update(kw)
    return types.SimpleNamespace(**base)


_CHAT_HELP = """shortcuts:
  /dsh <task>        DeepSeek Harness (dsh) — one headless sidecar task
  /hermes <task>     Hermes orchestrator squad (alias /mission)
  /pentest <target>  autonomous pentest on a target
  /agents            list specialists      /tools [install ..]  toolkit
  /findings          filed findings        /learn [stats]       learnings
  /models            model list            /provider <p> · /model <m>
  /new               reset chat            /help  this list      /exit"""


def cmd_chat(args):
    cfg = load_cfg()
    provider = args.provider or cfg["provider"]
    model = resolve_model(provider, args.model or cfg["model"])
    head(f"Baadal chat · {provider}:{model}")
    info("companion chat + harness shortcuts — type /help · Hermes squad: /hermes · dsh: /dsh")
    messages = [{"role": "system", "content": SYSTEM_CHAT}]
    _preload_learnings(messages)

    def arg1(s):                       # text after the first token
        parts = s.split(None, 1)
        return parts[1].strip() if len(parts) > 1 else ""

    while True:
        try:
            line = input(f"{CYAN}you>{RST} ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue
        low = line.lower()

        # ---- shortcuts ----
        if low in ("/exit", "/quit", "exit", "quit"):
            break
        if low in ("/help", "/?", "/h"):
            say(_CHAT_HELP)
            continue
        if low == "/new":
            messages = [{"role": "system", "content": SYSTEM_CHAT}]
            _preload_learnings(messages)
            ok("new chat")
            continue
        if low.startswith("/provider"):
            p = arg1(line)
            if p in llm.PROVIDERS:
                provider, model = p, resolve_model(p, "")
                ok(f"provider -> {provider}:{model}")
            else:
                warn("providers: " + ", ".join(llm.PROVIDERS))
            continue
        if low.startswith("/model"):
            m = arg1(line)
            if m:
                model = m
                ok(f"model -> {model}")
            else:
                cmd_models(_shim(provider=provider))
            continue
        if low == "/models":
            cmd_models(_shim(provider=provider))
            continue
        if low == "/agents":
            cmd_agents(_shim())
            continue
        if low.startswith("/tools"):
            rest = arg1(line).split()
            if rest and rest[0] == "install":
                cmd_tools(_shim(sub="install", names=rest[1:] or ["all"]))
            else:
                _print_toolkit()
            continue
        if low == "/findings":
            _print_findings(findings.list_findings())
            continue
        if low.startswith("/learn"):
            cmd_learn(_shim(sub=(arg1(line) or "stats")))
            continue
        if low.startswith("/dsh"):
            t = arg1(line)
            if not t:
                warn('usage: /dsh <task>')
            else:
                _dsh_run(provider, model, t)
            continue
        if low.startswith(("/hermes", "/mission")):
            t = arg1(line)
            if not t:
                warn("usage: /hermes <task or target>")
            else:
                cmd_mission(_shim(provider=provider, model=model, task=t.split(),
                                  max_steps=args.max_steps))
            continue
        if low.startswith("/pentest"):
            t = arg1(line)
            if not t:
                warn("usage: /pentest <target>")
            else:
                cmd_pentest(_shim(provider=provider, model=model, target=t.split()[0],
                                  task=t.split(), max_steps=args.max_steps))
            continue
        if low.startswith("/"):
            warn("unknown shortcut — /help for the list")
            continue

        # ---- smart routing (like the GUI): clear task+target -> offer Hermes squad ----
        is_task, tgt = orchestrator.is_task_message(line)
        if is_task and tgt:
            try:
                ans = input(f"{DIM}ye task lagta hai ({tgt}). Hermes squad chalaun? "
                            f"[y/N, Enter=normal chat]{RST} ").strip().lower()
            except EOFError:
                ans = ""
            if ans == "y":
                cmd_mission(_shim(provider=provider, model=model, task=line.split(),
                                  max_steps=args.max_steps))
                continue

        messages.append({"role": "user", "content": line})
        try:
            agent_loop(provider, model, messages, CHAT_TOOLS,
                       auto=not args.confirm, max_steps=args.max_steps or cfg["max_steps"])
        except KeyboardInterrupt:
            print()
            warn("turn interrupted")
    if cfg.get("learning"):
        _self_learn(provider, model, messages, "chat")
    return 0


def cmd_pentest(args):
    global WORKDIR
    cfg = load_cfg()
    provider = args.provider or cfg["provider"]
    model = resolve_model(provider, args.model or cfg["model"])
    target = args.target or (args.task[0] if args.task else None)
    if not target:
        err("pentest needs a target: baadal pentest -t <host|url>")
        return 2
    instruction = args.instruction or (" ".join(args.task[1:]).strip() if len(args.task) > 1 else "")

    run_dir = pt.make_run_dir(target)
    WORKDIR = run_dir
    head(f"PENTEST — {target}")
    info(f"workspace: {run_dir}")
    info(f"{provider}:{model} · auto-approve ON · steps: "
         f"{'unlimited' if (args.max_steps or 0) == 0 else args.max_steps}")

    with open(os.path.join(run_dir, "report.md"), "w", encoding="utf-8") as f:
        f.write(f"# Pentest report — {target}\n\n"
                f"- Started: {time.strftime('%Y-%m-%d %H:%M')}\n"
                f"- Operator instruction: {instruction or '(none)'}\n\n"
                "## Findings\n\n| # | Title | Severity | Status |\n|---|---|---|---|\n\n"
                "## Coverage\n\n_(surfaces assessed and cleared)_\n")
    with open(os.path.join(run_dir, "repro.sh"), "w", encoding="utf-8") as f:
        f.write(f"#!/bin/bash\n# Reproduce every confirmed finding for {target}\nset -x\n")

    messages = [
        {"role": "system", "content": pt.SYSTEM_PENTEST},
        {"role": "system", "content": pt.scope_block(target, instruction)},
        {"role": "system", "content":
            f"WORKSPACE: your cwd is {run_dir}. A skeleton report.md and repro.sh already "
            "exist here — fill them in. Raw output under evidence/. You also have the "
            "record_finding tool: file every confirmed weakness with it (PoC, steps, "
            "evidence, impact, fix) AND append it to report.md."},
    ]
    try:
        skills = pt.select_skills([SKILLS_DIR, BUNDLED_SKILLS])
        for name, txt in skills:
            messages.append({"role": "system", "content": f"[preloaded skill: {name}]\n\n{txt}"})
        if skills:
            info(f"preloaded {len(skills)} skills: " + ", ".join(n for n, _ in skills))
    except Exception:
        pass

    chat_id = "pentest-" + os.path.basename(run_dir)
    kickoff = (f"Begin the authorized pentest of {target}. "
               + (f"Operator limits: {instruction}. " if instruction else "")
               + "Start with scope + recon now.")
    messages.append({"role": "user", "content": kickoff})
    max_steps = None if (args.max_steps or 0) == 0 else args.max_steps
    try:
        agent_loop(provider, model, messages, OPERATOR_TOOLS, auto=True,
                   max_steps=max_steps, chat_id=chat_id, run_dir=run_dir)
    except KeyboardInterrupt:
        warn(f"pentest interrupted — workspace: {run_dir}")
    finally:
        with open(os.path.join(run_dir, "transcript.json"), "w", encoding="utf-8") as f:
            json.dump(messages, f, indent=2, ensure_ascii=False, default=str)
        _self_learn(provider, model, messages, "pentest")
        got = findings.list_findings(chat_id=chat_id)
        if got:
            paths = findings.export_report(run_dir, items=got, engagement=target)
            ok(f"{len(got)} findings filed · report.md + repro.sh + findings.json written")
        print(f"{GRN}✦ run saved -> {run_dir}{RST}")
        info("  report.md · repro.sh · evidence/ · transcript.json")
    return 0


def cmd_mission(args):
    """Hermes orchestrator: plan -> specialists (best-of) -> arbitrate -> debrief."""
    global WORKDIR
    cfg = load_cfg()
    provider = args.provider or cfg["provider"]
    model = resolve_model(provider, args.model or cfg["model"])
    task = " ".join(args.task).strip()
    if not task:
        err("mission needs a task/target: baadal mission \"test example.com for web vulns\"")
        return 2
    target = orchestrator.detect_target(task) or task
    instruction = args.instruction or ""
    best_of = max(1, min(args.best_of or cfg.get("best_of", 1), 4))

    run_dir = pt.make_run_dir(target if re.match(r"^[\w.:/-]+$", target) else "mission")
    WORKDIR = run_dir
    _llm = make_llm(provider, model)

    head(f"🧠 Hermes mission — {target}")
    info(f"{provider}:{model} · best-of {best_of} · workspace: {run_dir}")

    # 1. plan  (plan_mission -> (plan_line, [lane dict,...]); lane = {role,label,focus,uses_strix})
    try:
        plan_line, lanes = orchestrator.plan_mission(_llm, target, instruction)
    except Exception as e:
        err(f"planning failed: {e}")
        return 1
    if not lanes:
        meta = agents_mod.meta() if agents_mod else {}
        squad = agents_mod.default_squad() if agents_mod else ["recon", "web", "research"]
        lanes = [{"role": r, "label": (meta.get(r, (r,))[0]), "focus": "",
                  "uses_strix": bool(meta.get(r, (0, 0, False))[2] if r in meta else False)}
                 for r in squad]
    if best_of >= 2:
        lanes = orchestrator.fan_out(lanes, best_of)
    info(plan_line)
    say(f"{BOLD}Hermes squad:{RST} " + ", ".join(l.get("label") or l.get("role") for l in lanes))

    chat_id = "mission-" + os.path.basename(run_dir)
    run_tool = lambda n, a: exec_tool(n, a, auto=True, chat_id=chat_id, run_dir=run_dir, quiet=True)

    # 2. specialists (sequential here for clean CLI output; each a bounded worker loop)
    pt_brain = pt.SYSTEM_PENTEST
    for i, lane in enumerate(lanes, 1):
        label = lane.get("label") or lane.get("role") or "agent"
        head(f"{i}/{len(lanes)} · {label}")
        try:
            msgs = orchestrator.specialist_messages(target, lane, instruction, pt_brain)
        except Exception as e:
            warn(f"specialist_messages failed ({e}); using generic lane")
            msgs = [{"role": "system", "content": SYSTEM_OPERATOR},
                    {"role": "user", "content":
                     f"Work the '{lane.get('role')}' angle on {target}. {lane.get('focus','')}"}]
        try:
            orchestrator.run_worker_loop(_llm, run_tool, msgs, OPERATOR_TOOLS,
                                         max_steps=args.max_steps or 12)
        except Exception as e:
            warn(f"{label} lane error: {e}")

    # 3. arbitrate + debrief
    got = findings.list_findings(chat_id=chat_id)
    head("🧠 Hermes debrief")
    if got and (best_of >= 2 or len(got) >= 2):
        try:
            best, summary = orchestrator.arbitrate(_llm, target, got)
            say(f"{BOLD}⚖ Best (Hermes-ranked):{RST}")
            for b in (best or got):
                say(f"  • {b.get('title')} [{(b.get('severity') or '').upper()}]")
            if summary:
                say(f"\n{summary}")
        except Exception as e:
            warn(f"arbitration failed: {e}")
    if got:
        paths = findings.export_report(run_dir, items=got, engagement=target)
        ok(f"{len(got)} findings · report.md + repro.sh -> {run_dir}")
    else:
        info("no findings filed this run.")
    with open(os.path.join(run_dir, "transcript_note.txt"), "w") as f:
        f.write(f"mission: {task}\ntarget: {target}\nbest_of: {best_of}\n")
    _self_learn(provider, model, [{"role": "user", "content": task}], "mission")
    print(f"{GRN}✦ mission saved -> {run_dir}{RST}")
    return 0


def cmd_agents(args):
    if agents_mod is None:
        err("agents module unavailable")
        return 1
    head("Named specialists")
    for k in agents_mod.ORDER:
        r = agents_mod.REGISTRY[k]
        flag = " (pentest-brain)" if r.get("uses_pentest") else ""
        star = " ★" if k in agents_mod.NAMED else ""
        print(f"  {r['label']}{star}{flag}")
        print(f"    {DIM}{r['focus'][:100]}{RST}")
    print(f"\n{DIM}default squad: {', '.join(agents_mod.default_squad())}{RST}")
    return 0


# ------------------------------------------------------------------ findings
def _print_findings(items):
    if not items:
        info("no findings yet.")
        return
    for r in items:
        sev = (r.get("severity") or "").upper()
        col = {"CRITICAL": RED, "HIGH": RED, "MEDIUM": YEL, "LOW": CYAN, "INFO": DIM}.get(sev, "")
        print(f"  {col}{sev:8}{RST} {r.get('title','')}  {DIM}{r.get('id','')}{RST}")
        if r.get("target"):
            print(f"           {DIM}{r['target']}{RST}")


def cmd_findings(args):
    sub = args.sub or "list"
    if sub == "list":
        _print_findings(findings.list_findings())
    elif sub == "show":
        if not args.arg:
            err("baadal findings show <id>")
            return 2
        rec = findings.get_finding(args.arg)
        if not rec:
            err("not found")
            return 1
        print(findings.render_card(rec))
    elif sub == "export":
        out = args.arg or os.path.join(os.getcwd(), "baadal-findings-" + time.strftime("%Y%m%d-%H%M%S"))
        paths = findings.export_report(out)
        ok(f"exported {paths['count']} findings -> {out}")
        info(f"  report.md · repro.sh · findings.json · evidence/ ({paths['evidence']})")
    elif sub == "clear":
        n = findings.clear_all()
        ok(f"cleared {n} findings")
    else:
        err(f"unknown: findings {sub}")
        return 2
    return 0


# ------------------------------------------------------------------ toolkit
def _print_toolkit():
    st = toolkit.status()
    print(f"  {DIM}dir:{RST} {st['dir']}  ({st['os']}/{st['arch']})")
    print(f"  {GRN}installed ({len(st['installed'])}):{RST} " + " ".join(st["installed"]))
    if st["missing"]:
        print(f"  {YEL}missing ({len(st['missing'])}):{RST} " + " ".join(st["missing"]))
    print(f"  {DIM}python: {', '.join(st['python_tools'])} · system: "
          f"{', '.join(st['native_installer_tools'])}{RST}")


def cmd_tools(args):
    sub = args.sub or "status"
    if sub == "status":
        _print_toolkit()
    elif sub == "install":
        names = args.names or ["all"]
        for n in names:
            n = n.lower()
            print(f"{DIM}installing {n}…{RST}")
            if n in ("all", "*"):
                res = toolkit.ensure_all(progress=lambda m: info("  " + m))
            elif n == "core":
                res = toolkit.ensure_core(progress=lambda m: info("  " + m))
            elif n in ("nmap", "sqlmap"):
                res = toolkit.ensure_system_tool(n, progress=lambda m: info("  " + m))
            else:
                res = toolkit.ensure(n, progress=lambda m: info("  " + m))
            ok(f"{n}: {res}")
    else:
        err(f"unknown: tools {sub}")
        return 2
    return 0


# ------------------------------------------------------------------ discover
def _disc_path():
    d = os.path.join(findings._app_dir(), "discovery")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "queue.json")


def cmd_discover(args):
    if disc_mod is None:
        err("discovery module unavailable")
        return 1
    path = _disc_path()
    sub = args.sub or "list"
    if sub == "scan":
        import urllib.request
        def fetch_json(url):
            req = urllib.request.Request(url, headers={"User-Agent": "BaadalGUI/" + APP_VER})
            return json.loads(urllib.request.urlopen(req, timeout=30).read())
        try:
            known = set(toolkit.MANIFEST.keys()) if hasattr(toolkit, "MANIFEST") else set()
            cands = disc_mod.scout_github(fetch_json, known=known)
            n = disc_mod.stage_candidates(path, cands)
            ok(f"scouted {len(cands)} candidates, staged {n} new (pending review)")
        except Exception as e:
            err(f"scan failed: {e}")
            return 1
    elif sub == "list":
        items = disc_mod.list_items(path, status=args.arg or None)
        if not items:
            info("queue empty.")
        for it in items:
            print(f"  [{it.get('status','pending'):9}] {it.get('id','')[:8]}  "
                  f"{it.get('kind','')}/{it.get('name','')}  {DIM}{it.get('source','')}{RST}")
    elif sub in ("approve", "reject"):
        if not args.arg:
            err(f"baadal discover {sub} <id>")
            return 2
        disc_mod.set_status(path, args.arg, "approved" if sub == "approve" else "rejected")
        ok(f"{args.arg} -> {sub}d")
    else:
        err(f"unknown: discover {sub}")
        return 2
    return 0


# ------------------------------------------------------------------ learn/skills
def cmd_learn(args):
    sub = args.sub or "stats"
    if sub == "stats":
        s = autolearn.stats(SKILLS_DIR)
        head("Self-learning store")
        for k in ("skill", "correction", "fact", "pattern", "failure"):
            print(f"  {k:12} {s.get(k, 0)}")
        print(f"  {BOLD}{'total':12} {s.get('total', 0)}{RST}")
    elif sub == "list":
        kind = args.arg or "pattern"
        rows = autolearn.recent(kind, n=20)
        head(f"recent {kind}s")
        for r in rows:
            print(f"  • {r}")
        if not rows:
            info("(none)")
    else:
        err(f"unknown: learn {sub}")
        return 2
    return 0


def cmd_skills(args):
    os.makedirs(SKILLS_DIR, exist_ok=True)
    rows = []
    for d in (SKILLS_DIR, BUNDLED_SKILLS):
        if os.path.isdir(d):
            for fn in sorted(os.listdir(d)):
                if fn.endswith(".md"):
                    rows.append((fn, d))
    head(f"skills ({len(rows)})")
    for fn, d in rows[:200]:
        tag = "learned" if fn.lower().startswith("learned-") else "bundled"
        print(f"  {DIM}{tag:8}{RST} {fn}")
    if len(rows) > 200:
        info(f"… +{len(rows) - 200} more")
    return 0


# ------------------------------------------------------------------ models/mcp
def cmd_models(args):
    provider = args.provider or load_cfg()["provider"]
    ids = llm.list_models(provider)
    head(f"models · {provider}")
    default = (llm.PROVIDERS.get(provider) or {}).get("default_model")
    for m in (ids or llm.MODEL_CATALOG.get(provider, [])):
        print(f"  {m}{'  ←default' if m == default else ''}")
    if not ids:
        info("(live list unavailable — showing catalog)")
    return 0


def cmd_providers(args):
    head("providers")
    for p, cfg in llm.PROVIDERS.items():
        print(f"  {p:10} default: {cfg.get('default_model','')}")
    return 0


def cmd_mcp(args):
    if mcp_client is None:
        err("mcp_client unavailable")
        return 1
    head("MCP servers (default set)")
    try:
        for s in mcp_client.default_servers():
            en = "on" if s.get("enabled", True) else "off"
            print(f"  [{en:3}] {s.get('name','?')}  {DIM}{s.get('command','')} "
                  f"{' '.join(s.get('args', []))}{RST}")
    except Exception as e:
        err(f"{e}")
        return 1
    info("\nMCP servers run inside the GUI; this is the curated default list.")
    return 0


# ------------------------------------------------------------------ config/doctor
def cmd_config(args):
    cfg = load_cfg()
    sub = args.sub or "show"
    if sub == "show":
        print(json.dumps(cfg, indent=2))
    elif sub == "path":
        print(CLI_CONFIG)
    elif sub == "get":
        print(cfg.get(args.arg, ""))
    elif sub == "set":
        if not args.arg or "=" not in args.arg:
            err("baadal config set key=value")
            return 2
        k, v = args.arg.split("=", 1)
        k = k.strip()
        v = v.strip()
        if v.lower() in ("true", "false"):
            v = v.lower() == "true"
        elif v.isdigit():
            v = int(v)
        cfg[k] = v
        save_cfg(cfg)
        ok(f"{k} = {v!r}")
    else:
        err(f"unknown: config {sub}")
        return 2
    return 0


def cmd_doctor(args):
    head(f"Baadal doctor · {APP_VER}")
    import shutil
    def row(label, val, good=True):
        mark = f"{GRN}✓{RST}" if good else f"{YEL}!{RST}"
        print(f"  {mark} {label:22} {val}")

    row("python", sys.version.split()[0])
    row("platform", sys.platform, sys.platform.startswith("linux"))
    key = llm._gateway_key()
    url = llm.BAADAL_URL
    row("gateway url", url or "(unset)", bool(url))
    row("gateway key", "set" if key else "(unset — set ~/.baadal/gateway_key)", bool(key))
    for b in ("bash", "git", "curl", "nmap"):
        p = shutil.which(b)
        row(b, p or "(missing)", bool(p))
    st = toolkit.status()
    row("toolkit", f"{len(st['installed'])}/{st['total']} installed", not st["missing"])
    row("findings dir", findings.findings_dir())
    row("skills dir", SKILLS_DIR)
    try:
        s = autolearn.stats(SKILLS_DIR)
        row("learnings", f"{s['total']} total")
    except Exception:
        pass
    print(f"\n{DIM}providers: {', '.join(llm.PROVIDERS)}{RST}")
    if not key:
        warn("No gateway key — chat/pentest/mission will fail until you set BAADAL_API_KEY "
             "or write ~/.baadal/gateway_key")
    return 0


def cmd_version(args):
    print(APP_VER)
    return 0


# ================================================================== argparse
def build_parser():
    # common flags shared by every subcommand (so they work AFTER the subcommand too)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-p", "--provider", choices=list(llm.PROVIDERS), default=None)
    common.add_argument("-m", "--model", default=None)
    common.add_argument("--confirm", action="store_true", help="ask before each shell command")
    common.add_argument("--max-steps", type=int, default=0, help="step cap (0 = default)")
    common.add_argument("--no-color", action="store_true")

    ap = argparse.ArgumentParser(
        prog="baadal", parents=[common],
        description="Baadal v6.7 — full Linux CLI for authorized offensive security.",
        epilog="Bare `baadal \"task\"` runs ask; bare `baadal` opens chat.")
    sub = ap.add_subparsers(dest="cmd")

    def S(name, help, **kw):
        return sub.add_parser(name, help=help, parents=[common], **kw)

    p = S("ask", "one-shot multi-tool agent task")
    p.add_argument("task", nargs="*")
    p.set_defaults(fn=cmd_ask)

    p = S("chat", "interactive companion REPL")
    p.set_defaults(fn=cmd_chat)

    p = S("pentest", "autonomous pentest against a target")
    p.add_argument("task", nargs="*")
    p.add_argument("-t", "--target")
    p.add_argument("--instruction")
    p.set_defaults(fn=cmd_pentest)

    p = S("mission", "Hermes orchestrator: plan + specialists + best-of")
    p.add_argument("task", nargs="*")
    p.add_argument("--instruction")
    p.add_argument("--best-of", type=int, default=0)
    p.set_defaults(fn=cmd_mission)

    p = S("dsh", "DeepSeek Harness (dsh) — one headless sidecar task")
    p.add_argument("task", nargs="*")
    p.set_defaults(fn=cmd_dsh)

    p = S("agents", "list named specialists")
    p.set_defaults(fn=cmd_agents)

    p = S("findings", "list|show|export|clear findings")
    p.add_argument("sub", nargs="?")
    p.add_argument("arg", nargs="?")
    p.set_defaults(fn=cmd_findings)

    p = S("tools", "status|install security toolkit")
    p.add_argument("sub", nargs="?")
    p.add_argument("names", nargs="*")
    p.set_defaults(fn=cmd_tools)

    p = S("discover", "scan|list|approve|reject new tools")
    p.add_argument("sub", nargs="?")
    p.add_argument("arg", nargs="?")
    p.set_defaults(fn=cmd_discover)

    p = S("learn", "self-learning store (stats|list)")
    p.add_argument("sub", nargs="?")
    p.add_argument("arg", nargs="?")
    p.set_defaults(fn=cmd_learn)

    p = S("skills", "list skills")
    p.add_argument("sub", nargs="?")
    p.set_defaults(fn=cmd_skills)

    p = S("models", "list models for a provider")
    p.set_defaults(fn=cmd_models)

    p = S("providers", "list providers")
    p.set_defaults(fn=cmd_providers)

    p = S("mcp", "MCP server list")
    p.add_argument("sub", nargs="?")
    p.set_defaults(fn=cmd_mcp)

    p = S("config", "show|get|set|path")
    p.add_argument("sub", nargs="?")
    p.add_argument("arg", nargs="?")
    p.set_defaults(fn=cmd_config)

    p = S("doctor", "environment check")
    p.set_defaults(fn=cmd_doctor)

    p = S("version", "print version")
    p.set_defaults(fn=cmd_version)
    return ap


def main(argv=None):
    global _USE_COLOR
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = build_parser()
    # default subcommand = ask (so `baadal "do X"` works like the old CLI)
    known = {"ask", "chat", "pentest", "mission", "dsh", "agents", "findings", "tools",
             "discover", "learn", "skills", "models", "providers", "mcp", "config",
             "doctor", "version"}
    if not argv:
        # no args + tty -> chat; else help
        if sys.stdin.isatty():
            argv = ["chat"]
        else:
            ap.print_help()
            return 0
    elif argv[0] in ("-h", "--help"):
        ap.print_help()
        return 0
    else:
        first = next((a for a in argv if not a.startswith("-")), None)
        if first not in known:
            # bare task -> ask (`baadal "do X"` or `baadal -p glm "do X"`)
            argv = ["ask"] + argv
    args = ap.parse_args(argv)
    if args.no_color:
        _refresh_no_color()
    if not getattr(args, "fn", None):
        ap.print_help()
        return 0
    try:
        return args.fn(args) or 0
    except KeyboardInterrupt:
        print()
        return 130


def _refresh_no_color():
    global _USE_COLOR, DIM, RST, CYAN, YEL, RED, GRN, MAG, BOLD
    _USE_COLOR = False
    DIM = RST = CYAN = YEL = RED = GRN = MAG = BOLD = ""


if __name__ == "__main__":
    sys.exit(main())
