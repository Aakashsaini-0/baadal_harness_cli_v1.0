#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
discovery.py — Baadal's discovery agent + QUARANTINE gate (v6.6 Phase 6).

Scouts the internet for new security tools / GitHub repos / shells and STAGES every find as a
PENDING proposal. Nothing is installed, updated, or fed into the agents automatically — the
owner reviews the queue and APPROVES (then it goes live) or REJECTS. This is the gate the owner
chose: discover → stage → approve → live.

The same gate guards self-learning: an INTERNET-sourced "learned" skill is routed here as a
pending proposal instead of being written straight into a live agent's brain, so a poisoned page
or repo can never silently rewrite what the agents know (the save_skill memory-poisoning concern).

Store = one JSON file (default $APP_DIR/discovery/queue.json). Pure + injectable-fetcher design
so it unit-tests with no network.
"""
import hashlib
import json
import os
import time
import urllib.parse

STATUSES = ("pending", "approved", "rejected", "installed")


def _id(kind, name, source):
    raw = "%s|%s|%s" % (kind, name, source)
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:8]


# ---------------------------------------------------------------- store (pure, JSON)
def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save(path, items):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def add(path, kind, name, source="", summary="", extra=None):
    """Add a PENDING proposal (dedup by kind|name|source). Returns (item, is_new)."""
    items = load(path)
    iid = _id(kind, name, source)
    for it in items:
        if it.get("id") == iid:
            return it, False
    it = {"id": iid, "kind": kind, "name": name, "source": source, "summary": summary,
          "status": "pending", "ts": time.time(), "extra": extra or {}}
    items.append(it)
    save(path, items)
    return it, True


def list_items(path, status=None):
    return [it for it in load(path) if (status is None or it.get("status") == status)]


def get(path, item_id):
    for it in load(path):
        if it.get("id") == item_id:
            return it
    return None


def set_status(path, item_id, status):
    if status not in STATUSES:
        return False
    items = load(path)
    hit = False
    for it in items:
        if it.get("id") == item_id:
            it["status"] = status
            hit = True
    if hit:
        save(path, items)
    return hit


def stage_learned(path, name, summary, source):
    """Internet-sourced learned skill -> pending 'skill' proposal (the self-learning gate)."""
    return add(path, "skill", name, source, summary)


def should_quarantine(source, enabled):
    """learn-gate decision: quarantine ONLY internet-sourced learns, and only when enabled.
    Locally-derived learns (no http(s) source) are trusted and skip the gate."""
    if not enabled:
        return False
    s = (source or "").strip().lower()
    return s.startswith("http://") or s.startswith("https://")


# ---------------------------------------------------------------- GitHub scout (fetcher injected)
_GITHUB_SEARCH = "https://api.github.com/search/repositories?q=%s&sort=stars&order=desc&per_page=%d"
DEFAULT_QUERIES = ("topic:security-tools", "topic:pentesting", "topic:hacking-tool")


def _q(s):
    return urllib.parse.quote(s, safe=":")


def search_urls(queries=None, per_query=8):
    """The GitHub search URLs a scan would hit (pure — lets the GUI do the actual fetch)."""
    return [_GITHUB_SEARCH % (_q(q), per_query) for q in (queries or DEFAULT_QUERIES)]


def scout_github(fetch_json, queries=None, known=None, per_query=8):
    """Query GitHub for popular security-tool repos; return NEW candidates (not already `known`).
    `fetch_json(url) -> dict` is injected (so tests need no network). Candidate dict:
    {name, full_name, source, summary, stars}. Sorted by stars desc, deduped."""
    known = {k.lower() for k in (known or [])}
    seen, out = set(), []
    for url in search_urls(queries, per_query):
        try:
            data = fetch_json(url) or {}
        except Exception:
            continue
        for repo in (data.get("items") or []):
            name = (repo.get("name") or "").strip()
            full = (repo.get("full_name") or name).strip()
            if not name or name.lower() in known or full.lower() in seen:
                continue
            seen.add(full.lower())
            out.append({"name": name, "full_name": full,
                        "source": repo.get("html_url") or ("https://github.com/" + full),
                        "summary": (repo.get("description") or "")[:200],
                        "stars": int(repo.get("stargazers_count") or 0)})
    out.sort(key=lambda r: r["stars"], reverse=True)
    return out


def stage_candidates(path, candidates, limit=10):
    """Add scout candidates as pending 'tool' proposals. Returns the count of NEW ones added."""
    n = 0
    for c in candidates[:limit]:
        _it, new = add(path, "tool", c.get("name", ""), c.get("source", ""),
                       ("★%d · %s" % (c.get("stars", 0), c.get("summary", ""))).strip(),
                       extra={"full_name": c.get("full_name", ""), "stars": c.get("stars", 0)})
        if new:
            n += 1
    return n


# ---------------------------------------------------------------- self-test
if __name__ == "__main__":
    import tempfile
    p = os.path.join(tempfile.mkdtemp(prefix="disc-"), "queue.json")
    add(p, "tool", "nuclei", "https://github.com/projectdiscovery/nuclei", "fast scanner")
    add(p, "tool", "nuclei", "https://github.com/projectdiscovery/nuclei", "dup")  # dedup
    print("pending:", len(list_items(p, "pending")))
    fake = {"items": [{"name": "newtool", "full_name": "x/newtool", "html_url": "https://github.com/x/newtool",
                       "description": "a new tool", "stargazers_count": 1234}]}
    cands = scout_github(lambda u: fake, known={"nuclei"})
    print("candidates:", [c["name"] for c in cands])
    print("staged:", stage_candidates(p, cands))
    print("quarantine http:", should_quarantine("https://x", True), "/ local:", should_quarantine("", True))
    print("discovery self-test OK")
