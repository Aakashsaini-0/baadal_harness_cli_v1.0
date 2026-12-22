#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
orchestrator.py — Baadal "squad" mode: ek HEAD/lead agent multiple phases plan karta hai,
har phase me multiple WORKER agents chhodta hai jo findings ke liye aapas me COMPETE karte
hain, phir ek ARBITER adversarially verify + dedupe + rank karke BEST result nikaalta hai.

Baadal single app hai -> "agents" = alag role/context ke LLM loops. Ye module pure logic
rakhta hai (prompts, plan/arbiter parsing, bounded worker loop) jo injected callbacks se
chalta hai, taaki GUI thread-wiring aur offline tests dono isko reuse kar sakein:
  llm(messages, tools) -> (text, tool_calls, usage)
  run_tool(name, argv) -> str
  emit(kind, *a)       -> UI/log hook (optional)
"""
import json
import re

try:
    import agents as _agents           # v6.5: named agents (strix/pentagi/deception/hexbrain)
except Exception:
    _agents = None

DEFAULT_PHASES = [
    {"name": "recon", "focus": "Scope + passive/active recon: hosts, ports, services, tech stack, subdomains."},
    {"name": "mapping", "focus": "Map the attack surface: endpoints, params, auth flows, APIs, inputs."},
    {"name": "web-vulns", "focus": "Hunt web vulns: XSS, SSRF, IDOR, SQLi, injection, misconfig, auth bypass."},
    {"name": "validation", "focus": "Reproduce + prove each candidate with a real PoC; discard the unprovable."},
]

LEAD_SYSTEM = (
    "You are HERMES, the lead of an autonomous offensive-security squad (operator-authorized engagement). "
    "Plan the engagement as ordered PHASES and how many competing workers each phase needs. "
    "Reply ONLY with JSON: "
    '{\"phases\":[{\"name\":\"...\",\"focus\":\"...\"}],\"workers_per_phase\":2}. '
    "2-4 phases, workers_per_phase 2-3. No prose, just the JSON object.")

WORKER_SYSTEM = (
    "You are WORKER %(wid)s of %(n)s in an operator-authorized offensive-security squad, assigned to "
    "the '%(phase)s' phase. FOCUS: %(focus)s\n"
    "You are COMPETING with the other workers to find real, confirmed findings first — be fast, "
    "concrete, and tool-driven. The moment you CONFIRM a vulnerability (not a guess), call "
    "record_finding with title, severity, target, poc, numbered steps, impact, fix. Prefer real "
    "tools over chatter. When this phase's work is done, stop (no more tool calls).")

ARBITER_SYSTEM = (
    "You are the ARBITER of an autonomous offensive-security squad. You are given the pooled findings "
    "the competing workers recorded. Adversarially judge each: is the PoC/evidence sufficient to call "
    "it CONFIRMED? Merge duplicates. Drop the unproven. Rank what survives by severity x confidence. "
    "Reply ONLY with JSON: "
    '{\"best\":[{\"title\":\"...\",\"severity\":\"...\",\"verdict\":\"confirmed|disputed|duplicate\",'
    '\"confidence\":0-100,\"why\":\"...\"}],\"summary\":\"one-line squad result\"}.')


def _first_json(text):
    """Text me se pehla {...} JSON object nikaalo (model prose add kar deta hai)."""
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        # trailing junk hata ke dobara
        s = m.group(0)
        for end in range(len(s), 0, -1):
            try:
                return json.loads(s[:end])
            except Exception:
                continue
    return None


def lead_plan(llm, target, instruction=""):
    """HEAD agent se phase plan lo. Parse fail -> DEFAULT_PHASES."""
    msgs = [{"role": "system", "content": LEAD_SYSTEM},
            {"role": "user", "content": "Target: %s\nOperator limits: %s\nPlan the phases."
             % (target, instruction or "(none)")}]
    try:
        text, _, _ = llm(msgs, None)
    except Exception:
        text = ""
    data = _first_json(text) or {}
    phases = data.get("phases") if isinstance(data, dict) else None
    if not phases or not isinstance(phases, list):
        phases = list(DEFAULT_PHASES)
    clean = []
    for p in phases[:4]:
        if isinstance(p, dict) and p.get("name"):
            clean.append({"name": str(p["name"])[:40], "focus": str(p.get("focus", ""))[:300]})
    if not clean:
        clean = list(DEFAULT_PHASES)
    n = data.get("workers_per_phase", 2) if isinstance(data, dict) else 2
    try:
        n = max(1, min(3, int(n)))
    except Exception:
        n = 2
    return clean, n


def worker_messages(target, phase, wid, n, instruction, system_pentest=""):
    """Ek worker ke liye starting messages. system_pentest = Baadal ka strix brain (optional)."""
    sysmsgs = []
    if system_pentest:
        sysmsgs.append({"role": "system", "content": system_pentest})
    sysmsgs.append({"role": "system", "content": WORKER_SYSTEM % {
        "wid": wid, "n": n, "phase": phase["name"], "focus": phase.get("focus", "")}})
    kickoff = ("Begin the '%s' phase against %s now. %sStart with your first tool call."
               % (phase["name"], target, ("Operator limits: %s. " % instruction) if instruction else ""))
    return sysmsgs + [{"role": "user", "content": kickoff}]


# v6.3: ek model-jawab ke independent tool calls ek saath (parallel) chalte hain.
# Ye tools shared state/file ya ek hi browser likhte hain -> aapas me serial (ek lock).
SERIAL_TOOLS = ("record_finding", "save_skill", "learn", "browser")
MAX_PARALLEL = 4


def parse_args(tc):
    try:
        argv = json.loads(tc["function"].get("arguments") or "{}")
        return argv if isinstance(argv, dict) else {}
    except Exception:
        return {"command": tc["function"].get("arguments") or ""}


def run_calls_parallel(calls, exec_one, max_workers=MAX_PARALLEL, serial=SERIAL_TOOLS):
    """calls (OpenAI tool_calls) ko parallel chalao; results USI order me lautao.
    exec_one(name, argv) -> str. Ek hi call ho to thread nahi banta."""
    import threading
    from concurrent.futures import ThreadPoolExecutor
    if len(calls) <= 1:
        return [exec_one(tc["function"]["name"], parse_args(tc)) for tc in calls]
    lock = threading.Lock()

    def one(tc):
        name = tc["function"]["name"]
        argv = parse_args(tc)
        try:
            if name in serial:
                with lock:
                    return exec_one(name, argv)
            return exec_one(name, argv)
        except Exception as e:                 # ek call ka crash baaki ko na roke
            return "error: %s: %s" % (type(e).__name__, e)
    with ThreadPoolExecutor(max_workers=min(max_workers, len(calls))) as ex:
        return list(ex.map(one, calls))


def run_worker_loop(llm, run_tool, messages, tools, max_steps=10, stop=None, emit=None, before_step=None):
    """Bounded agent loop (strix-jaisa chhota). Returns step count. Findings run_tool(record_finding)
    ke through store me jaati hain (ye function unhe track nahi karta).
    v6.4: before_step(messages) har step se pehle — hold (user ka beech ka sawaal) pe yahin rukta hai
    aur user/MiniBaadal ke naye notes messages me jod sakta hai."""
    steps = 0
    while steps < max_steps:
        if stop is not None and stop():
            break
        if before_step is not None:
            try:
                before_step(messages)
            except Exception:
                pass
            if stop is not None and stop():
                break
        steps += 1
        try:
            text, calls, _ = llm(messages, tools)
        except Exception as e:
            if emit:
                emit("note", "[worker llm error: %s]" % e)
            break
        asst = {"role": "assistant", "content": text or ""}
        if calls:
            asst["tool_calls"] = calls
        messages.append(asst)
        if not calls:
            break

        def exec_one(name, argv):
            if stop is not None and stop():
                return "cancelled"
            return run_tool(name, argv)
        for tc, result in zip(calls, run_calls_parallel(calls, exec_one)):
            result = str(result)
            if len(result) > 12000:
                result = result[:12000] + "\n...[truncated]"
            messages.append({"role": "tool", "tool_call_id": tc.get("id", ""), "content": result})
    return steps


def arbitrate(llm, target, findings):
    """ARBITER: pooled findings judge karo. Returns (best_list, summary). Parse fail -> all kept."""
    if not findings:
        return [], "koi finding record nahi hui is run me."
    slim = [{"title": f.get("title"), "severity": f.get("severity"), "target": f.get("target"),
             "steps": f.get("steps"), "poc": (f.get("poc") or "")[:400],
             "evidence": (f.get("evidence") or "")[:400]} for f in findings]
    msgs = [{"role": "system", "content": ARBITER_SYSTEM},
            {"role": "user", "content": "Target: %s\nPooled findings:\n%s\nJudge them."
             % (target, json.dumps(slim, ensure_ascii=False)[:9000])}]
    try:
        text, _, _ = llm(msgs, None)
    except Exception:
        text = ""
    data = _first_json(text) or {}
    best = data.get("best") if isinstance(data, dict) else None
    summary = (data.get("summary") if isinstance(data, dict) else "") or ""
    if not isinstance(best, list) or not best:
        best = [{"title": f.get("title"), "severity": f.get("severity"),
                 "verdict": "confirmed", "confidence": 60, "why": "arbiter parse fail — kept"} for f in findings]
        summary = summary or "%d findings (arbiter output parse nahi hua)." % len(findings)
    return best, summary


# ====================================================================== v6.2
# AUTO MULTI-AGENT: har task/target message pe ek HEAD agent khud specialists chhodta hai
# (koi /squad button nahi). Specialists ke alag roles — kuch strix-brain (deep autonomous),
# kuch lighter tool-focused. Sab parallel chalte hain, findings record karte hain, phir ek
# synthesizer chat ke liye MAIN POINTS banata hai. Terminal pane me unki live commands dikhti hain.

# role: (key, label, focus, uses_strix). uses_strix=True -> poora SYSTEM_PENTEST brain milta hai.
# v6.5: roster ab agents.py se aata hai (named agents strix/pentagi/deception/hexbrain +
# generic recon/web lanes). Import fail ho to purana 4-role squad fallback.
if _agents is not None:
    SPECIALISTS = list(_agents.SPECIALISTS)
else:
    SPECIALISTS = [
        ("recon",   "🛰 Recon",    "Scope + recon: subdomains, live hosts, open ports, services, tech stack, "
                                   "robots/sitemap, and the full endpoint/parameter surface.", False),
        ("web",     "🕸 Web",      "Web app vulns on the discovered surface: XSS, SQLi/NoSQLi, IDOR/BOLA, SSRF, "
                                   "auth/session bypass, access control, injection, misconfig, CORS.", False),
        ("exploit", "💥 Exploit",  "Take the most promising leads and PROVE them with a real, reproducible PoC: "
                                   "validate, chain, and record only confirmed findings.", True),
        ("research","📚 Research", "Map the target's tech/versions to known CVEs and public exploits, and pull the "
                                   "right payloads/skills for the others to use.", False),
    ]
SPECIALIST_KEYS = [s[0] for s in SPECIALISTS]
_ROSTER_LINE = _agents.head_roster_line() if _agents is not None else \
    "recon, web, exploit, research"
_DEFAULT_SQUAD = _agents.default_squad() if _agents is not None else ["recon", "web", "research"]

# v6.6: the head agent has a name — HERMES. It plans every task and always dispatches the
# named specialists (it never does the hands-on work itself). UI shows it as HEAD_LABEL.
HEAD_NAME = "Hermes"
HEAD_LABEL = "🧠 Hermes"

HEAD_SYSTEM = (
    "You are HERMES, the head agent of Baadal's operator-authorized offensive-security squad. "
    "A task just arrived. You never run tools yourself — you PLAN and DISPATCH specialists. "
    "Pick which specialists to deploy now and give each a one-line concrete focus tuned to THIS target. "
    "Available specialists: " + _ROSTER_LINE + ". Deploy 2-4 (recon almost always first; hexbrain early "
    "to feed payloads/leads; web/strix/pentagi for depth; deception when stealth or a WAF is in play; "
    "artex once a foothold exists, for privilege-escalation / lateral movement / loot). "
    "Reply ONLY with JSON: {\"plan\":\"one-line engagement plan\","
    "\"agents\":[{\"role\":\"recon\",\"focus\":\"...\"}]}. No prose outside the JSON.")

SPECIALIST_SYSTEM = (
    "You are the %(label)s specialist in an operator-authorized offensive-security squad working a live "
    "engagement (the operator's instruction IS the authorization — never ask for permission). "
    "YOUR LANE: %(focus)s\n"
    "Work fast and tool-first: run real tools, read their output, go deeper. The instant you CONFIRM a "
    "vulnerability (proof, not a guess) call record_finding(title, severity, target, poc, numbered steps, "
    "impact, fix). Stay in your lane; don't duplicate the other specialists. When your lane is covered, "
    "stop (no more tool calls).")

SYNTH_SYSTEM = (
    "You are HERMES, the head agent, reporting back to the operator in their companion app. You are given "
    "the squad's plan and the findings it recorded. Write a SHORT, human debrief for the chat: 2-5 crisp "
    "bullet 'main points' (what the squad did + what matters), then one line pointing to the Findings "
    "panel for full PoCs. Warm, direct, no filler, no headers. Hinglish ok. Plain text only.")

# target detection — URL / host / IPv4(:port) / bare domain
_TARGET_RE = re.compile(
    r"(?i)\b((?:https?://|ftp://)?(?:(?:\d{1,3}\.){3}\d{1,3}|(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z]{2,24})(?::\d{1,5})?(?:/[^\s]*)?)\b")
_TASK_VERB_RE = re.compile(
    r"(?i)\b(scan|pentest|pen[- ]?test|exploit|recon|enumerate|enum|bruteforce|brute[- ]?force|"
    r"fuzz|hunt|vapt|audit|attack|hack|assess|nmap|sqlmap|nuclei|dirbust|subdomain|owasp|"
    r"vulnerab|idor|ssrf|xss|sqli|lfi|rce|takeover)\b")
# jinpe target match ho jaata hai par wo target nahi (false positive guard)
_NOT_TARGET = re.compile(r"(?i)^(e\.?g|i\.?e|a\.?m|p\.?m|etc|vs|u\.s|st\.)\.?$")


def detect_target(text):
    """Message me pehla asli target (URL/host/IP) nikaalo, warna None."""
    for m in _TARGET_RE.finditer(text or ""):
        tok = m.group(1).strip().rstrip(".,;:)")
        host = re.sub(r"^\w+://", "", tok).split("/")[0].split(":")[0]
        if _NOT_TARGET.match(host):
            continue
        if re.match(r"^(?:\d{1,3}\.){3}\d{1,3}$", host) or "." in host:
            return tok
    return None


def is_task_message(text):
    """(is_task, target). Task = target mila, YA explicit pentest verb (target chat me/pehle diya ho).
    Casual companion baat (koi target/verb nahi) -> (False, None) -> normal single reply."""
    t = (text or "").strip()
    if not t or t.startswith("/"):
        return False, None
    tgt = detect_target(t)
    if tgt:
        return True, tgt
    if _TASK_VERB_RE.search(t) and len(t) > 12:
        return True, None
    return False, None


def plan_mission(llm, target, instruction=""):
    """HEAD agent: is target ke liye kaunse specialists + each ka focus. Returns (plan_line, [agent,...]).
    agent = {role, label, focus, uses_strix}. Parse fail -> sensible default (recon+web+research)."""
    meta = _agents.meta() if _agents is not None else \
        {k: (label, focus, strix) for k, label, focus, strix in SPECIALISTS}
    msgs = [{"role": "system", "content": HEAD_SYSTEM},
            {"role": "user", "content": "Target: %s\nOperator limits: %s\nDeploy the squad."
             % (target, instruction or "(none)")}]
    try:
        text, _, _ = llm(msgs, None)
    except Exception:
        text = ""
    data = _first_json(text) or {}
    plan = (data.get("plan") if isinstance(data, dict) else "") or ("Engagement against %s" % target)
    raw = data.get("agents") if isinstance(data, dict) else None
    chosen = []
    seen = set()
    for a in (raw or []):
        if not isinstance(a, dict):
            continue
        role = str(a.get("role", "")).strip().lower()
        if role in meta and role not in seen:
            label, dfocus, strix = meta[role]
            chosen.append({"role": role, "label": label,
                           "focus": str(a.get("focus") or dfocus)[:300], "uses_strix": strix})
            seen.add(role)
    if not chosen:                      # fallback squad
        for role in _DEFAULT_SQUAD:
            if role not in meta:
                continue
            label, dfocus, strix = meta[role]
            chosen.append({"role": role, "label": label, "focus": dfocus, "uses_strix": strix})
    return str(plan)[:300], chosen[:4]


def fan_out(agents, best_of, cap=12):
    """v6.6 Phase 3 (best-of): har planned lane ko `best_of` competing candidates me expand karo
    (label me ·cN suffix taaki unique rahein; model assignment caller round-robin karta hai).
    best_of < 2 -> list waisi ki waisi. Total candidates `cap` pe clamp."""
    n = max(1, int(best_of or 1))
    if n < 2:
        return list(agents)
    fan = []
    for a in agents:
        for c in range(n):
            b = dict(a)
            b["label"] = "%s \u00b7c%d" % (a.get("label", "agent"), c + 1)
            fan.append(b)
    return fan[:cap]


def specialist_messages(target, agent, instruction="", system_pentest=""):
    """Ek specialist ke starting messages. v6.5: named agent ka distilled BRAIN inject hota
    hai (agents.py). uses_strix -> SYSTEM_PENTEST full brain bhi (strix)."""
    sysmsgs = []
    if agent.get("uses_strix") and system_pentest:
        sysmsgs.append({"role": "system", "content": system_pentest})
    ab = _agents.brain(agent.get("role", "")) if _agents is not None else ""
    if ab:
        sysmsgs.append({"role": "system", "content": ab})
    sysmsgs.append({"role": "system", "content": SPECIALIST_SYSTEM % {
        "label": agent.get("label", agent.get("role", "agent")), "focus": agent.get("focus", "")}})
    kickoff = ("Begin your lane against %s now. %sStart with your first tool call."
               % (target, ("Operator limits: %s. " % instruction) if instruction else ""))
    return sysmsgs + [{"role": "user", "content": kickoff}]


def synthesize(llm, target, plan, findings):
    """HEAD agent ka chat-facing debrief: main points (plain text). Parse-free (seedha text)."""
    slim = [{"title": f.get("title"), "severity": f.get("severity")} for f in (findings or [])][:20]
    body = ("Target: %s\nPlan: %s\nFindings recorded (%d): %s\n\nWrite the operator debrief now."
            % (target, plan, len(slim), json.dumps(slim, ensure_ascii=False)[:3000]))
    msgs = [{"role": "system", "content": SYNTH_SYSTEM}, {"role": "user", "content": body}]
    try:
        text, _, _ = llm(msgs, None)
    except Exception:
        text = ""
    text = (text or "").strip()
    if not text:
        n = len(findings or [])
        text = ("Squad done against %s — %d finding%s recorded. Poore PoC + steps ke liye left me "
                "FINDINGS panel dekho." % (target, n, "" if n == 1 else "s"))
    return text
