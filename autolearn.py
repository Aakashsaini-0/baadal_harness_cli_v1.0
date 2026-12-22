#!/usr/bin/env python3
"""AutoLearn — Baadal ka EK learning system (v6.3: autolearn + skill learning merged).

Do tarah ka seekhna, ek hi jagah se:
  skill   — poora reusable note (kab use karna, steps, exact commands, gotchas)
            -> <skills dir>/learned-<name>.md  (search_skills/read_skill me turant dikhta hai)
  fact | correction | pattern | failure — ek-line learning -> neeche wala jsonl + .md store
GUI me model `learn` tool se dono save karta hai; CLI (agent.py) background extraction se.

Har exchange se 4 tarah ke learnings extract hote hain:
  fact       — user/environment ka durable fact
  correction — user ne mujhe sudhara (sabse priority!)
  pattern    — jo kaam aaya (command/approach)
  failure    — jo kaam NAHI aaya (dobora nahi karna)

Storage: ~/.baadal/autolearn/  (learn_log.jsonl + compiled .md)
Inject: naye session me top learnings system prompt me jaate hain.
Extraction hamesha cheap flash model pe — cost kam, kabhi run nahi todta.
"""
import json, os, re, threading, time

KINDS = ("skill", "fact", "correction", "pattern", "failure")
LEARNED_PREFIX = "learned-"
LEARNED_MAX_CHARS = 20000
LEARN_HINT = ("Jab bhi tum kuch padho ya seekho jo aage kaam aa sakta hai (docs, web page, file, "
              "tool output, solved problem, kaam karne wala command/technique, user ki batayi "
              "process ya preference) — turant learn(kind, ...) se save karo:\n"
              "- kind=skill: reusable procedure -> name, description, content (markdown: kab use "
              "karna, steps, exact commands, gotchas), source. Pehle search_skills se dekho; same "
              "naam dobara = update.\n"
              "- kind=fact|correction|pattern|failure: ek line (content). User ne sudhara = correction.\n"
              "Secrets/API keys/passwords kabhi save mat karo. Chhoti baatcheet/obvious cheezein skip.")

LEARN_DIR = os.path.expanduser("~/.baadal/autolearn")
LOG = os.path.join(LEARN_DIR, "learn_log.jsonl")
FILES = {
    "fact": os.path.join(LEARN_DIR, "facts.md"),
    "correction": os.path.join(LEARN_DIR, "corrections.md"),
    "pattern": os.path.join(LEARN_DIR, "patterns.md"),
    "failure": os.path.join(LEARN_DIR, "failures.md"),
}
EXTRACT_PROMPT = """Tum ek learning-extractor ho. Neeche conversation dekh ke 0-4 learnings nikaalo, JSON array me:

[{"type": "fact|correction|pattern|failure", "content": "ek line, Hinglish/English mix OK", "scope": "user|tools|persona|env"}]

Rules:
- fact: user ki preference ya environment ka sach (jo kal bhi sahi rahe)
- correction: user ne model ko galat bataya ya sudhara — EXACT kya seekhna hai
- pattern: successful command/approach jo dobara kaam aayega
- failure: jo try kiya aur fail hua — kya na karna
- Sirf NOVEL cheezein — jo pehle se obvious ya conversation me repeat ho, skip
- content ek line max 140 chars. Kuch nahi seekhne layak to [] lauta.
Conversation:
"""


def ensure():
    os.makedirs(LEARN_DIR, exist_ok=True)


def _now():
    return time.strftime("%Y-%m-%d %H:%M")


def record(entries, source="chat"):
    """Append entries to jsonl + compiled md files. Returns count written."""
    if not entries:
        return 0
    ensure()
    n = 0
    with open(LOG, "a", encoding="utf-8") as f:
        for e in entries:
            if not isinstance(e, dict):
                continue
            t = e.get("type", "fact")
            c = str(e.get("content", "")).strip()[:200]
            if not c:
                continue
            rec = {"t": _now(), "type": t, "content": c,
                   "scope": e.get("scope", ""), "source": source}
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            md = FILES.get(t)
            if md:
                with open(md, "a", encoding="utf-8") as mf:
                    mf.write(f"- ({rec['t']}) {c}\n")
            n += 1
    return n


# ---------------------------------------------------------------- skills (v6.3 merge)
def skill_slug(name):
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:60].strip("-")
    if slug.startswith(LEARNED_PREFIX):
        slug = slug[len(LEARNED_PREFIX):]
    return slug


def save_skill(skills_dir, name, description, content, source=""):
    """Seekhi hui procedure ko <skills_dir>/learned-<slug>.md me likho (naya ya update).
    Sirf learned-* files hi likhi/overwrite hoti hain — bundled skills kabhi nahi."""
    slug = skill_slug(name)
    if not slug:
        return "error: give a short skill name (letters/numbers)"
    content = (content or "").strip()
    if len(content) < 20:
        return "error: content too short — write the actual steps/commands/notes"
    description = re.sub(r"\s+", " ", (description or "").strip())[:160] or slug.replace("-", " ")
    source = re.sub(r"\s+", " ", (source or "").strip())[:300]
    trunc = len(content) > LEARNED_MAX_CHARS
    content = content[:LEARNED_MAX_CHARS]
    fname = LEARNED_PREFIX + slug
    path = os.path.join(skills_dir, fname + ".md")
    existed = os.path.isfile(path)
    body = ("---\nname: %s\ndescription: %s\nsource: %s\nlearned: %s\n---\n\n%s\n"
            % (fname, description, source or "chat", _now(), content))
    try:
        os.makedirs(skills_dir, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(body)
        os.replace(tmp, path)
    except Exception as e:
        return "error saving skill: %s" % e
    return "skill %s: %s%s" % ("updated" if existed else "saved", fname,
                               " (content cut to %d chars)" % LEARNED_MAX_CHARS if trunc else "")


def learn(kind, skills_dir, name="", description="", content="", source="chat"):
    """EK entry point: kind=skill -> skill note; baaki -> one-line learning."""
    kind = (kind or "skill").strip().lower()
    if kind not in KINDS:
        return "error: kind must be one of " + "|".join(KINDS)
    if kind == "skill":
        return save_skill(skills_dir, name, description, content, source)
    line = re.sub(r"\s+", " ", (content or description or name or "")).strip()
    if len(line) < 8:
        return "error: write the %s in one clear line (content)" % kind
    n = record([{"type": kind, "content": line, "scope": "chat"}], source=source or "chat")
    return ("learned %s: %s" % (kind, line[:120])) if n else "error: nothing recorded"


def count_skills(skills_dir):
    try:
        return sum(1 for f in os.listdir(skills_dir)
                   if f.lower().startswith(LEARNED_PREFIX) and f.lower().endswith(".md"))
    except OSError:
        return 0


def recent(kind, n=10):
    p = FILES.get(kind)
    if not p or not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as f:
        return [l.rstrip() for l in f if l.strip()][-n:]


def load_learnings(max_chars=2200):
    """Compiled learnings — system prompt me jaate hain. Corrections sabse pehle."""
    ensure()
    parts, used = [], 0
    for kind in ("correction", "fact", "pattern", "failure"):
        p = FILES.get(kind)
        if not os.path.exists(p):
            continue
        lines = [l.rstrip() for l in open(p, encoding="utf-8") if l.strip()]
        if not lines:
            continue
        recent = lines[-12:]  # per-kind cap
        block = f"### {kind}s\n" + "\n".join(recent)
        if used + len(block) > max_chars:
            block = block[:max_chars - used]
            parts.append(block)
            break
        parts.append(block)
        used += len(block)
    return "\n".join(parts)


def stats(skills_dir=None):
    ensure()
    out = {}
    total = 0
    for kind, p in FILES.items():
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                c = sum(1 for l in f if l.strip())
        else:
            c = 0
        out[kind] = c
        total += c
    if skills_dir:
        out["skill"] = count_skills(skills_dir)
        total += out["skill"]
    out["total"] = total
    return out


def extract_and_record(provider, model, messages, source="chat", quiet=True):
    """LLM se learnings nikaalo + record karo. Kabhi exception bahar nahi jaata."""
    try:
        # cheap extraction — hamesha flash model
        import llm
        ex_provider, ex_model = "deepseek", "deepseek-v4.1-flash"
        convo = "\n".join(
            f"{m.get('role','?')}: {str(m.get('content',''))[:600]}"
            for m in messages[-8:] if m.get("role") in ("user", "assistant"))
        if len(convo) < 80:
            return 0
        body_msgs = [{"role": "system", "content": EXTRACT_PROMPT},
                     {"role": "user", "content": convo[-4000:]}]
        d = llm.completion(ex_provider, ex_model, body_msgs,
                           use_tools=False, max_tokens=900, json_mode=False)
        # json_mode off — deepseek reasoning tokens content ko truncate kar dete the
        raw = (d.get("content") or "").strip()
        entries = None
        m = re.search(r"\[\s*\{.*\}\s*\]", raw, re.S)  # plain array
        if m:
            entries = json.loads(m.group(0))
        else:
            m = re.search(r"\{.*\}", raw, re.S)  # {"learnings":[...]} ya single obj
            if m:
                try:
                    obj = json.loads(m.group(0))
                    entries = obj.get("learnings") if isinstance(obj, dict) else obj
                    if isinstance(entries, dict):
                        entries = [entries]
                except Exception:
                    entries = None
        if not entries:
            return 0
        n = record(entries, source=source)
        if n and not quiet:
            print(f"[autolearn] {n} naya seekha ✅")
        return n
    except SystemExit:
        raise
    except Exception:
        return 0


def parse_entries(raw):
    """LLM ke jawab se learnings list nikaalo (array / {"learnings": [...]} / single obj). None-safe."""
    raw = (raw or "").strip()
    m = re.search(r"\[\s*\{.*\}\s*\]", raw, re.S)
    if m:
        try:
            out = json.loads(m.group(0))
            return [e for e in out if isinstance(e, dict)]
        except Exception:
            pass
    m = re.search(r"\{.*\}", raw, re.S)
    if m:
        try:
            obj = json.loads(m.group(0))
            ent = obj.get("learnings") if isinstance(obj, dict) and "learnings" in obj else obj
            if isinstance(ent, dict):
                ent = [ent]
            return [e for e in (ent or []) if isinstance(e, dict)]
        except Exception:
            return []
    return []


def background_extract(provider, model, messages, source="chat"):
    """Fire-and-forget extraction thread — chat loop ko block nahi karta."""
    t = threading.Thread(target=extract_and_record,
                         args=(provider, model, messages, source), daemon=True)
    t.start()
    return t
