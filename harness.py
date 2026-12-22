#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
harness.py — Baadal ULTIMATE harness brain (v3.0).

Ek jagah se poora cybersec arsenal system prompt me inject hota hai:
- PayloadsAllTheThings (72 categories) — vuln-class -> folder map + CVE index
- Wordlists (operator collection + system dirs)
- Kali tools inventory (57+) + docker env (auto-setup: lab compose, pentagi, strix)
- Strix brain (pentest_prompt.SYSTEM_PENTEST) + PentAGI playbook index + HexBrain
  (read-only HackerOne KB) — teeno ki power ek hi app me

Sab kuch bounded text blocks me — model ko chahiye to run_shell se poora
folder/skill khol ke padh sakta hai (paths hamesha real hote hain).
"""
import os
import re
import threading
import time

# ---------------------------------------------------------------- paths
PATT = os.path.expanduser("~/pentest/payloads/PayloadsAllTheThings")
PATT_BUNDLE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "patt")
WORDLIST_DIRS = [
    os.path.expanduser("~/pentest/wordlists"),
    "/usr/share/wordlists",
    "/usr/share/seclists",
    os.path.expanduser("~/wordlists"),
]
if os.name == "nt":
    # Windows app: wordlists WSL Kali ke andar hote hain (env_setup wizard wahi install karta hai)
    # + user ka apna folder %APPDATA%\BaadalGUI\wordlists
    for _root in (r"\\wsl.localhost\kali-linux", r"\\wsl$\kali-linux"):
        WORDLIST_DIRS += [_root + r"\usr\share\seclists", _root + r"\usr\share\wordlists"]
    WORDLIST_DIRS.append(os.path.join(os.getenv("APPDATA") or os.path.expanduser("~"),
                                      "BaadalGUI", "wordlists"))

# ---------------------------------------------------------------- cache
# wordlist walk (2000 files; Windows pe WSL seclists ~8 s), PATT walk aur `docker info` har message
# pe dobara chalte the. Ab cache + app start pe prewarm() — message kabhi inka intezaar nahi karta.
CACHE_TTL = 3600
_CACHE = {}
_CACHE_LOCK = threading.Lock()
_INFLIGHT = {}


def _cached(key, fn, ttl=None):
    """TTL cache, stale-while-revalidate: purana result turant milta hai aur refresh background me
    hota hai (koi message walk ka intezaar nahi karta). Ek hi key do jagah se maangi jaaye to walk
    ek hi baar chalta hai (doosra uska intezaar karta hai)."""
    ttl = CACHE_TTL if ttl is None else ttl
    while True:
        with _CACHE_LOCK:
            hit = _CACHE.get(key)
            if hit:
                if time.time() - hit[0] >= ttl and key not in _INFLIGHT:
                    ev = _INFLIGHT[key] = threading.Event()
                    threading.Thread(target=_fill, args=(key, fn, ev), daemon=True).start()
                return hit[1]
            ev = _INFLIGHT.get(key)
            mine = ev is None
            if mine:
                ev = _INFLIGHT[key] = threading.Event()
        if mine:
            try:
                val = fn()
                with _CACHE_LOCK:
                    _CACHE[key] = (time.time(), val)
                return val
            finally:
                with _CACHE_LOCK:
                    _INFLIGHT.pop(key, None)
                ev.set()
        ev.wait(300)


def _fill(key, fn, ev):
    try:
        val = fn()
        with _CACHE_LOCK:
            _CACHE[key] = (time.time(), val)
    except Exception:
        pass
    finally:
        with _CACHE_LOCK:
            _INFLIGHT.pop(key, None)
        ev.set()


def clear_cache():
    with _CACHE_LOCK:
        _CACHE.clear()


def _wordlist_dirs():
    out = []
    for d in WORDLIST_DIRS:
        try:
            if os.path.isdir(d):
                out.append(d)
        except OSError:
            continue
    return out
HEXREF = os.path.expanduser("~/.baadal/skills/hexbrain-references-api.md")
HEXCAT = os.path.expanduser("~/.baadal/skills/hexbrain-references-catalog.md")
PENTAGI_DIR = os.path.expanduser("~/pentagi")
STRIX_BIN = os.path.expanduser("~/.strix/bin/strix")

# vuln-class -> PayloadsAllTheThings folder (auto-trigger map)
VULN_MAP = [
    ("SQLi", "SQL Injection"), ("XSS", "XSS Injection"), ("XXE", "XXE Injection"),
    ("SSTI", "Server Side Template Injection"), ("command exec / RCE", "Command Injection"),
    ("file read / LFI / include", "File Inclusion"), ("path traversal", "Directory Traversal"),
    ("SSRF", "Server Side Request Forgery"), ("deserialization", "Insecure Deserialization"),
    ("JWT", "JSON Web Token"), ("auth bypass / account takeover", "Account Takeover"),
    ("type juggling", "Type Juggling"), ("mass assignment", "Mass Assignment"),
    ("file upload", "Upload Insecure Files"), ("race condition", "Race Condition"),
    ("request smuggling", "Request Smuggling"), ("GraphQL", "GraphQL Injection"),
    ("LDAP", "LDAP Injection"), ("XPath", "XPATH Injection"),
    ("OAuth", "OAuth Misconfiguration"), ("SAML", "SAML Injection"), ("CORS", "CORS Misconfiguration"),
    ("open redirect", "Open Redirect"), ("cache deception", "Web Cache Deception"),
    ("CRLF", "CRLF Injection"), ("prototype pollution", "Prototype Pollution"),
    ("prompt injection (LLM)", "Prompt Injection"), ("API keys / secrets", "API Key Leaks"),
    ("IDOR", "Insecure Direct Object References"), ("rate limit / brute", "Brute Force Rate Limit"),
    ("XS-Leak", "XS-Leak"), ("CSRF", "Cross-Site Request Forgery"), ("clickjacking", "Clickjacking"),
    ("CSV injection", "CSV Injection"), ("DNS rebinding", "DNS Rebinding"),
    ("DOM clobbering", "DOM Clobbering"), ("CSP bypass", "Content Security Policy"),
    ("HTTP header", "HTTP Header Injection"), ("web cache poisoning", "Web Cache Poisoning"),
    ("privesc / shells / AD / cloud / containers", "Methodology and Resources"),
    ("known CVE (Log4Shell etc.)", "CVE Exploits"),
]


def _patt_root():
    return PATT if os.path.isdir(PATT) else (PATT_BUNDLE if os.path.isdir(PATT_BUNDLE) else None)


def _patt_categories():
    root = _patt_root()
    if not root:
        return []
    return sorted(d for d in os.listdir(root)
                  if os.path.isdir(os.path.join(root, d)) and not d.startswith("."))


def cve_index(max_chars=6000):
    """CVE Exploits folder ka index — kaunsi CVE reference files bundled hain."""
    return _cached(("cve_index", max_chars), lambda: _cve_index(max_chars))


def _cve_index(max_chars):
    root = _patt_root()
    if not root:
        return ""
    out = []
    cve_dir = os.path.join(root, "CVE Exploits")
    if os.path.isdir(cve_dir):
        for fn in sorted(os.listdir(cve_dir)):
            if fn.endswith(".md"):
                out.append(fn[:-3])
    # har category ke andar CVE-named files bhi grep karo (bounded)
    extra = []
    for cat in _patt_categories():
        d = os.path.join(root, cat)
        try:
            for fn in sorted(os.listdir(d)):
                if re.search(r"CVE-\d{4}-\d+", fn):
                    extra.append("%s/%s" % (cat, fn[:-3]))
        except OSError:
            continue
    txt = "Bundled CVE references (PayloadsAllTheThings):\n"
    txt += "- CVE Exploits/: " + (", ".join(out) if out else "(khaali)") + "\n"
    if extra:
        txt += "- Category-wise CVE files: " + ", ".join(extra[:60]) + "\n"
    txt += ("Live CVE lookup hamesha kar sakte ho: `searchsploit <term>`, "
            "`nuclei -t cve/`, ya curl se NVD/GitHub advisory.\n")
    return txt[:max_chars]


def wordlist_summary(max_chars=4000):
    """Wordlist inventory — top lists by size + total count (cached)."""
    return _cached(("wordlist_summary", max_chars), lambda: _wordlist_summary(max_chars))


def _wordlist_summary(max_chars):
    total, top = 0, []
    for d in _wordlist_dirs():
        for root, _dirs, files in os.walk(d):
            for fn in files:
                if fn.endswith((".Zone.Identifier",)):
                    continue
                try:
                    sz = os.path.getsize(os.path.join(root, fn))
                except OSError:
                    continue
                total += 1
                top.append((sz, os.path.join(root, fn)))
    top.sort(reverse=True)
    mb = sum(s for s, _ in top) / 1048576.0
    lines = ["WORDLISTS (%d files, %.0f MB) — invent mat karo, ye use karo:" % (total, mb)]
    for sz, p in top[:15]:
        lines.append("- %s (%.1f MB)" % (p, sz / 1048576.0))
    if total > 15:
        lines.append("- ...aur %d files — `find ~/pentest/wordlists /usr/share/wordlists /usr/share/seclists -type f | grep -i <topic>`" % (total - 15))
    return "\n".join(lines)[:max_chars]


def tool_summary():
    """Kali tools inventory + docker status (env_setup reuse, bounded, cached)."""
    return _cached("tool_summary", _tool_summary)


def _tool_summary():
    try:
        import env_setup
        tools = env_setup.tool_inventory()
        lines = ["KALI TOOLS ON PATH (%d): %s" % (len(tools), ", ".join(sorted(tools)))]
        return "\n".join(lines)
    except Exception:
        return ""


def hexbrain_summary(max_chars=2500):
    """HexBrain (HackerOne KB) reference ka bounded catalog block."""
    out = []
    for p, cap in ((HEXCAT, max_chars), (HEXREF, 1200)):
        if os.path.isfile(p):
            try:
                txt = open(p, encoding="utf-8").read()
            except OSError:
                continue
            out.append(txt[:cap])
            if sum(len(x) for x in out) >= max_chars:
                break
    if not out:
        return ""
    return ("HEXBRAIN — read-only index of disclosed HackerOne reports. Query: "
            "`curl -s https://hexbrainai.com/api/v1/...` (details in reference). "
            "Real-world bug patterns ke liye use karo.\n\n" + "\n\n".join(out))[:max_chars + 200]


def pentagi_playbook_index():
    """PentAGI ke agent playbook templates ka index (agar local me hain)."""
    base = os.path.expanduser("~/.baadal/skills/pentagi-agent-playbooks-index.md")
    if os.path.isfile(base):
        try:
            txt = open(base, encoding="utf-8").read()
        except OSError:
            return ""
        return txt[:3000]
    return ""


def prewarm():
    """App start pe background thread me saare mehnge hisse bana lo (pehla agent message bhi fast)."""
    def work():
        try:
            import env_setup
            env_setup.tool_inventory()
            env_setup.wordlist_summary()
        except Exception:
            pass
        try:
            cve_index()
            wordlist_summary()
            tool_summary()
        except Exception:
            pass
    t = threading.Thread(target=work, daemon=True)
    t.start()
    return t


def harness_block(max_chars=14000):
    """Poora ULTIMATE HARNESS block — system prompt me inject hone wala text."""
    parts = ["# ULTIMATE HARNESS (built-in cybersec arsenal — sab bundled hai, limits nahi)"]
    root = _patt_root()
    if root:
        cats = _patt_categories()
        parts.append("## PayloadsAllTheThings (%d categories, %s)" % (len(cats), root))
        parts.append("Vuln-class -> folder map (payload source hamesha yahin se lo, report me "
                     "'PAT <Category>' mention karo):")
        for cls, folder in VULN_MAP:
            parts.append("- %s -> %s/" % (cls, folder))
        parts.append("Kisi bhi category ka README.md = master cheatsheet; Intruder/ = wordlist payloads.")
        cve = cve_index()
        if cve:
            parts.append("\n" + cve)
    wl = wordlist_summary()
    if wl:
        parts.append("\n" + wl)
    ts = tool_summary()
    if ts:
        parts.append("\n" + ts)
    hb = hexbrain_summary()
    if hb:
        parts.append("\n" + hb)
    pb = pentagi_playbook_index()
    if pb:
        parts.append("\n[pentagi playbook index]\n" + pb)
    try:
        import threat_intel
        d = threat_intel.digest_block(2500)
        if d:
            parts.append("\n" + d)
        parts.append("SELF-LEARNING: `harness_intel(action)` — 'feed' = taaza CVE/exploit "
                     "digest, 'refresh' = abhi internet se nayi CVEs (NVD) + GitHub exploits "
                     "kheencho, 'search <q>' = feed me dhoondo. Har run start pe digest "
                     "auto-refresh hota hai. Naye attack patterns jo tu khud discover kare "
                     "unhe report.md ke saath `~/.baadal/intel/notes.md` me ek line me likh — "
                     "agl runs ko virasat milegi.")
    except Exception:
        pass
    txt = "\n".join(parts)
    return txt[:max_chars]


if __name__ == "__main__":
    import sys
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 14000
    print(harness_block(n))


# ---------------------------------------------------------------- tool impls
def tool_payloads(argv):
    cat = (argv.get("category") or "").strip()
    root = _patt_root()
    if not root:
        return "error: PayloadsAllTheThings not found (expected %s)" % PATT
    if not cat:
        return "Categories (%d):\n" % len(_patt_categories()) + ", ".join(_patt_categories())
    d = os.path.join(root, cat)
    if not os.path.isdir(d):
        # fuzzy: category me se match karo
        cands = [c for c in _patt_categories() if cat.lower() in c.lower()]
        if not cands:
            return "error: no category '%s' — harness_payloads() bina category ke chalao" % cat
        d = os.path.join(root, cands[0])
        cat = cands[0]
    files = []
    for r, _dirs, fns in os.walk(d):
        for fn in fns:
            if fn.endswith(".md"):
                files.append(os.path.relpath(os.path.join(r, fn), root))
    return "Category '%s' — %d payload files:\n" % (cat, len(files)) + "\n".join(sorted(files)[:120])


def tool_cve(argv):
    q = (argv.get("query") or "").strip().lower()
    root = _patt_root()
    if not root:
        return "error: PayloadsAllTheThings not found"
    hits, content_hits = [], []
    for r, _dirs, fns in os.walk(root):
        for fn in fns:
            if not fn.endswith(".md"):
                continue
            p = os.path.join(r, fn)
            rel = os.path.relpath(p, root)
            if q in rel.lower():
                hits.append(rel)
                continue
            try:
                if os.path.getsize(p) < 200000 and q in open(p, encoding="utf-8",
                                                                 errors="replace").read().lower():
                    content_hits.append(rel)
            except OSError:
                continue
    if not hits and not content_hits:
        return ("koi bundled file match nahi '%s'. Live lookup: searchsploit %s / "
                "nuclei cve templates / NVD API." % (q, q))
    out = []
    if hits:
        out.append("File matches (%d):\n" % len(hits) + "\n".join(hits[:100]))
    if content_hits:
        out.append("Files mentioning '%s' (%d):\n" % (q, len(content_hits))
                   + "\n".join(content_hits[:60]))
    return "\n\n".join(out)


def tool_wordlists(argv):
    q = (argv.get("query") or "").strip().lower()
    if not q:
        return "error: query do (jaise 'subdomain', 'passwords', 'api')"
    hits = []
    for d in _wordlist_dirs():
        for r, _dirs, fns in os.walk(d):
            for fn in fns:
                if fn.endswith(".Zone.Identifier"):
                    continue
                if q in fn.lower() or q in r.lower():
                    p = os.path.join(r, fn)
                    try:
                        sz = os.path.getsize(p)
                    except OSError:
                        sz = 0
                    hits.append((sz, p))
    hits.sort(reverse=True)
    if not hits:
        if not _wordlist_dirs():
            return ("koi wordlist folder nahi mila (%s). Windows pe: Settings → Environment → "
                    "'Complete setup' (WSL Kali + seclists), ya apni lists %%APPDATA%%\\BaadalGUI\\wordlists "
                    "me daalo." % ", ".join(WORDLIST_DIRS[:3]))
        return "koi wordlist match nahi '%s' — ls /usr/share/seclists se browse karo" % q
    return "Wordlist matches (%d, top 60 by size):\n" % len(hits) + "\n".join(
        "%s (%.1f MB)" % (p, s / 1048576.0) for s, p in hits[:60])


def tool_intel(argv):
    try:
        import threat_intel
        return threat_intel.intel_tool(argv)
    except Exception as e:
        return "error: %s: %s" % (type(e).__name__, e)


def harness_tool(name, argv):
    try:
        return {"harness_payloads": tool_payloads, "harness_cve": tool_cve,
                "harness_wordlists": tool_wordlists,
                "harness_intel": tool_intel}[name](argv)
    except Exception as e:
        return "error: %s: %s" % (type(e).__name__, e)
