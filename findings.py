#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
findings.py — Baadal ka findings store.

Strix / agent / chat runs me jo bhi finding confirm hoti hai use yahan structured
save kiya jaata hai (title, severity, target, PoC, numbered repro steps, impact, fix).
GUI ke left-side "FINDINGS" panel isi store se list dikhata hai; har finding pe
click karne par uska PoC + steps card render hota hai.

Store: <APP_DIR>/findings/<id>.json  (ek file = ek finding).
APP_DIR baadal_gui jaisa hi compute hota hai (BAADAL_STATE_DIR / APPDATA), taaki
tests apne throwaway APPDATA me chalein.
"""
import json
import os
import re
import time
import uuid

SEVERITIES = ["critical", "high", "medium", "low", "info"]
_SEV_RANK = {s: i for i, s in enumerate(SEVERITIES)}


def _app_dir():
    return os.getenv("BAADAL_STATE_DIR") or os.path.join(
        os.getenv("APPDATA") or os.path.expanduser("~"), "BaadalGUI")


def findings_dir():
    d = os.path.join(_app_dir(), "findings")
    os.makedirs(d, exist_ok=True)
    return d


def _norm_sev(s):
    s = (s or "").strip().lower()
    if s in _SEV_RANK:
        return s
    for k in SEVERITIES:                       # "High (CVSS 8.1)" -> "high"
        if k in s:
            return k
    return "medium"


def _norm_steps(steps):
    """steps ko hamesha list[str] bana do (string aaye to lines pe tod do)."""
    if isinstance(steps, list):
        out = [str(x).strip() for x in steps if str(x).strip()]
    elif isinstance(steps, str):
        out = [ln.strip(" .") for ln in re.split(r"\r?\n|\s*\d+[.)]\s+", steps) if ln.strip(" .")]
    else:
        out = []
    return out


def add_finding(d):
    """Ek finding save karo. d: {title, severity, target, poc, steps, impact, fix, ...}.
    Returns saved finding dict (id + ts ke saath)."""
    fid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    rec = {
        "id": fid,
        "ts": time.time(),
        "title": str(d.get("title") or "untitled finding")[:200].strip(),
        "severity": _norm_sev(d.get("severity")),
        "target": str(d.get("target") or "").strip()[:300],
        "status": str(d.get("status") or "confirmed").strip().lower()[:40],
        "poc": str(d.get("poc") or "").strip(),
        "steps": _norm_steps(d.get("steps")),
        "impact": str(d.get("impact") or "").strip(),
        "fix": str(d.get("fix") or "").strip(),
        "evidence": str(d.get("evidence") or "").strip(),
        "screenshot": str(d.get("screenshot") or "").strip()[:500],
        "run_dir": str(d.get("run_dir") or "").strip(),
        "chat_id": str(d.get("chat_id") or "").strip()[:80],     # v6.3: har finding apni chat ki
    }
    path = os.path.join(findings_dir(), fid + ".json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return rec


def list_findings(chat_id=None):
    """Findings — severity (critical first) phir newest. v6.3: chat_id diya ho to sirf usi chat
    ki (chat_id="" -> kisi chat ki nahi = khaali). None -> saari chats ki."""
    out = []
    d = findings_dir()
    for fn in os.listdir(d):
        if not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(d, fn), "r", encoding="utf-8") as f:
                rec = json.load(f)
            if isinstance(rec, dict) and rec.get("id"):
                if chat_id is not None and (not chat_id or rec.get("chat_id", "") != chat_id):
                    continue
                out.append(rec)
        except Exception:
            continue
    out.sort(key=lambda r: (_SEV_RANK.get(r.get("severity"), 9), -float(r.get("ts") or 0)))
    return out


def get_finding(fid):
    path = os.path.join(findings_dir(), (fid or "") + ".json")
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def delete_finding(fid):
    try:
        os.remove(os.path.join(findings_dir(), (fid or "") + ".json"))
        return True
    except OSError:
        return False


def clear_all(chat_id=None):
    """None -> saari findings; chat_id -> sirf us chat ki."""
    if chat_id is not None:
        n = 0
        for r in list_findings(chat_id=chat_id):
            n += 1 if delete_finding(r.get("id")) else 0
        return n
    n = 0
    d = findings_dir()
    for fn in os.listdir(d):
        if fn.endswith(".json"):
            try:
                os.remove(os.path.join(d, fn))
                n += 1
            except OSError:
                pass
    return n


def render_card(rec):
    """Finding ko markdown-ish card bana do (chat text area me dikhane ke liye)."""
    if not rec:
        return "(finding nahi mili)"
    sev = (rec.get("severity") or "medium").upper()
    lines = ["# %s" % (rec.get("title") or "finding"),
             "**Severity:** %s   ·   **Status:** %s" % (sev, rec.get("status") or "confirmed")]
    if rec.get("target"):
        lines.append("**Target:** `%s`" % rec["target"])
    lines.append("")
    if rec.get("poc"):
        lines.append("## PoC")
        lines.append("```\n%s\n```" % rec["poc"].strip())
    steps = rec.get("steps") or []
    if steps:
        lines.append("## Repro steps")
        for i, s in enumerate(steps, 1):
            lines.append("%d. %s" % (i, s))
    if rec.get("impact"):
        lines.append("## Impact")
        lines.append(rec["impact"])
    if rec.get("fix"):
        lines.append("## Fix & verify")
        lines.append(rec["fix"])
    if rec.get("evidence"):
        lines.append("## Evidence")
        lines.append("```\n%s\n```" % rec["evidence"].strip()[:1500])
    if rec.get("run_dir"):
        lines.append("")
        lines.append("_workspace: %s_" % rec["run_dir"])
    return "\n".join(lines)


# ---------------------------------------------------------------- export (v6.3)
# PoC ki pehli line inme se kisi command se shuru ho -> repro.sh me EXECUTABLE; warna (raw HTTP
# request, notes) sirf print hota hai — kabhi galti se chalta nahi.
_SHELL_CMDS = ("curl", "wget", "http", "https", "httpie", "python", "python3", "nmap", "sqlmap",
               "ffuf", "nuclei", "nc", "ncat", "bash", "sh", "openssl", "dig", "nikto", "hydra",
               "gobuster", "feroxbuster", "dalfox", "jwt_tool", "echo", "printf", "ssh", "smbclient",
               "crackmapexec", "netexec", "impacket-", "msfconsole", "searchsploit", "whatweb", "wpscan")
_EVID_INLINE = 4000


def _is_shell_poc(poc):
    first = (poc or "").strip().splitlines()[0].strip() if (poc or "").strip() else ""
    word = re.split(r"\s+", first)[0].lower() if first else ""
    word = word.lstrip("$ ").strip()
    return any(word == c or (c.endswith("-") and word.startswith(c)) for c in _SHELL_CMDS)


def _slug(s, n=40):
    return re.sub(r"[^A-Za-z0-9]+", "-", s or "").strip("-")[:n].lower() or "finding"


def export_markdown(items, engagement="", generated=None):
    generated = generated or time.strftime("%Y-%m-%d %H:%M")
    counts = {s: 0 for s in SEVERITIES}
    for r in items:
        counts[r.get("severity", "medium")] = counts.get(r.get("severity", "medium"), 0) + 1
    L = ["# %s" % (engagement or "Security assessment — findings report"),
         "", "_Generated by Baadal · %s · %d finding(s)_" % (generated, len(items)), "",
         "## Summary", "", "| # | Severity | Title | Target | Status |", "|---|---|---|---|---|"]
    for i, r in enumerate(items, 1):
        L.append("| %d | %s | %s | %s | %s |" % (
            i, (r.get("severity") or "").upper(), (r.get("title") or "").replace("|", "\\|"),
            ("`%s`" % r["target"]) if r.get("target") else "-", r.get("status") or "confirmed"))
    L += ["", "**By severity:** " + " · ".join("%s %d" % (s.capitalize(), counts.get(s, 0))
                                               for s in SEVERITIES), ""]
    for i, r in enumerate(items, 1):
        L += ["---", "", "## %d. %s" % (i, r.get("title") or "finding"), "",
              "- **Severity:** %s" % (r.get("severity") or "").upper(),
              "- **Status:** %s" % (r.get("status") or "confirmed")]
        if r.get("target"):
            L.append("- **Target:** `%s`" % r["target"])
        L.append("- **Reproduce:** `./repro.sh %d`" % i)
        L.append("")
        if r.get("screenshot"):
            L += ["### Screenshot", "", "![screenshot](%s)" % r["screenshot"], ""]
        if r.get("poc"):
            L += ["### PoC", "", "```", r["poc"].strip(), "```", ""]
        steps = r.get("steps") or []
        if steps:
            L += ["### Repro steps", ""] + ["%d. %s" % (j, st) for j, st in enumerate(steps, 1)] + [""]
        ev = (r.get("evidence") or "").strip()
        if ev:
            L += ["### Output (verbatim)", "", "```", ev[:_EVID_INLINE], "```"]
            if len(ev) > _EVID_INLINE:
                L.append("_Truncated here — full output: `evidence/%02d-%s.txt`_" % (i, _slug(r.get("title"))))
            L.append("")
        if r.get("impact"):
            L += ["### Impact", "", r["impact"].strip(), ""]
        if r.get("fix"):
            L += ["### Fix & verify", "", r["fix"].strip(), ""]
    return "\n".join(L).rstrip() + "\n"


def export_repro_sh(items, engagement=""):
    q = lambda s: "'" + (s or "").replace("'", "'\\''") + "'"
    L = ["#!/usr/bin/env bash",
         "# repro.sh — %s" % (engagement or "Baadal findings"),
         "# Generated by Baadal %s. Usage: ./repro.sh <n>   (no arg = list findings)" % time.strftime("%Y-%m-%d"),
         "# Only PoCs that are shell commands run; raw requests/notes are printed, never executed.",
         "set -u", ""]
    for i, r in enumerate(items, 1):
        poc = (r.get("poc") or "").strip()
        L.append("finding_%d() {" % i)
        L.append("  echo %s" % q("== #%d [%s] %s" % (i, (r.get("severity") or "").upper(), r.get("title") or "")))
        if r.get("target"):
            L.append("  echo %s" % q("   target: " + r["target"]))
        if poc and _is_shell_poc(poc):
            L += ["  " + ln for ln in poc.splitlines()]
        elif poc:
            L.append("  echo '   (PoC is not a shell command — printed, not executed)'")
            L.append("  cat <<'BAADAL_POC_EOF'")
            L += poc.replace("BAADAL_POC_EOF", "BAADAL_POC_E0F").splitlines()
            L.append("BAADAL_POC_EOF")
        else:
            L.append("  echo '   (no PoC recorded)'")
        L += ["}", ""]
    L.append("list_findings() {")
    L.append("  :")
    for i, r in enumerate(items, 1):
        L.append("  echo %s" % q("%d  [%s] %s" % (i, (r.get("severity") or "").upper(), r.get("title") or "")))
    L += ["}", "",
          'if [ $# -eq 0 ]; then list_findings; exit 0; fi',
          'case "$1" in',
          "  all) " + "; ".join("finding_%d" % i for i in range(1, len(items) + 1)) + (" ;;" if items else ":;;"),
          '  *) if declare -f "finding_$1" >/dev/null; then "finding_$1"; else echo "no finding #$1"; exit 1; fi ;;',
          "esac", ""]
    return "\n".join(L)


def export_report(out_dir, items=None, engagement=""):
    """findings -> out_dir/{report.md, repro.sh, findings.json, evidence/*.txt}. Returns paths dict."""
    items = list_findings() if items is None else list(items)
    os.makedirs(out_dir, exist_ok=True)
    ev_dir = os.path.join(out_dir, "evidence")
    paths = {"dir": out_dir}

    def w(name, text, mode=None):
        p = os.path.join(out_dir, name)
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        if mode is not None:
            try:
                os.chmod(p, mode)
            except OSError:
                pass
        return p
    paths["report"] = w("report.md", export_markdown(items, engagement))
    paths["repro"] = w("repro.sh", export_repro_sh(items, engagement), 0o755)
    paths["json"] = w("findings.json", json.dumps(items, ensure_ascii=False, indent=2))
    n_ev = 0
    for i, r in enumerate(items, 1):
        ev = (r.get("evidence") or "").strip()
        if ev:
            os.makedirs(ev_dir, exist_ok=True)
            with open(os.path.join(ev_dir, "%02d-%s.txt" % (i, _slug(r.get("title")))), "w",
                      encoding="utf-8") as f:
                f.write(ev + "\n")
            n_ev += 1
    paths["evidence"] = n_ev
    paths["count"] = len(items)
    return paths


# ---------------------------------------------------------------- run ingest
_FND_ROW = re.compile(r"^\s*\|\s*(\d+|[A-Za-z0-9.-]+)\s*\|\s*(.+?)\s*\|\s*(.+?)\s*\|\s*(.+?)\s*\|\s*$")


def ingest_run(run_dir, target="", chat_id=""):
    """Strix run ke baad: run_dir/findings.json (agar model ne likhi) ya report.md ki
    findings table parse karke store me daalo. Returns kitni findings add hui."""
    added = 0
    # 1) structured findings.json (list of finding dicts) — best source
    fj = os.path.join(run_dir, "findings.json")
    if os.path.isfile(fj):
        try:
            with open(fj, "r", encoding="utf-8") as f:
                data = json.load(f)
            items = data if isinstance(data, list) else data.get("findings", [])
            for it in items:
                if isinstance(it, dict) and it.get("title"):
                    it.setdefault("target", target)
                    it.setdefault("run_dir", run_dir)
                    it.setdefault("chat_id", chat_id)
                    add_finding(it)
                    added += 1
        except Exception:
            pass
    if added:
        return added
    # 2) fallback: report.md findings table (| # | Title | Severity | Status |)
    rp = os.path.join(run_dir, "report.md")
    if os.path.isfile(rp):
        try:
            with open(rp, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
        except Exception:
            return added
        in_table = False
        for ln in lines:
            low = ln.lower()
            if "| title" in low and "severity" in low:
                in_table = True
                continue
            if in_table:
                if set(ln.strip()) <= set("|-: "):      # header separator row
                    continue
                m = _FND_ROW.match(ln)
                if not m:
                    if ln.strip() and not ln.lstrip().startswith("|"):
                        in_table = False
                    continue
                title, sev, status = m.group(2), m.group(3), m.group(4)
                if title.lower() in ("title", ""):
                    continue
                add_finding({"title": title, "severity": sev, "status": status,
                             "target": target, "run_dir": run_dir, "chat_id": chat_id,
                             "poc": "See repro.sh / evidence in workspace.",
                             "impact": "See report.md in workspace."})
                added += 1
    return added


# ---------------------------------------------------------------- tool schema
RECORD_FINDING_TOOL = {
    "type": "function",
    "function": {
        "name": "record_finding",
        "description": "Record a CONFIRMED security finding so it shows in Baadal's Findings "
                       "panel with its PoC and numbered repro steps. Call this the moment a "
                       "vulnerability is validated (not for suspicions). One call per finding.",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string", "description": "Short finding title, e.g. 'SQLi in /login id param'"},
            "severity": {"type": "string", "enum": SEVERITIES},
            "target": {"type": "string", "description": "Affected URL / host / endpoint"},
            "poc": {"type": "string", "description": "Proof-of-concept: the exact request/payload/command"},
            "steps": {"type": "array", "items": {"type": "string"},
                      "description": "Numbered reproduction steps, in order"},
            "impact": {"type": "string", "description": "What an attacker gains / business impact"},
            "fix": {"type": "string", "description": "Remediation + how to verify the fix"},
            "evidence": {"type": "string", "description": "Verbatim tool/command output proving it"},
            "screenshot": {"type": "string", "description": "Optional path to a (logged-out) screenshot proving it"}},
            "required": ["title", "severity", "steps"]}},
}
