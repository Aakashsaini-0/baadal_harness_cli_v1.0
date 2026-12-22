#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
toolkit.py — Baadal ka CROSS-PLATFORM native security toolkit (no Docker, no WSL).

Idea: Kali ke sabse zyada use hone wale offensive tools me se bahut saare Go static
binaries ya Python hain jo Windows/macOS/Linux teeno pe NATIVELY chalte hain. Ye module
unhe ek bundled dir (`~/.baadal/toolkit/bin`) me on-demand download karta hai aur us dir
ko terminal/shell ke PATH me sabse aage laga deta hai — taaki `nuclei`, `httpx`, `ffuf`,
`nmap`-style kaam bina kisi container/VM ke chale.

Plan (owner): pehle ye native toolkit, Docker/WSL optional fallback; proven hote hi
Docker/WSL feature hata denge. Linux-only ELF tools (responder/aircrack/etc.) ko native
run karne ke liye baad me ek portable runtime add ho sakta hai.

Design: downloads GitHub Releases API se latest asset resolve karke hote hain (version-
agnostic). Network ke bina bhi manifest/path/installed logic tests me chalti hai.
"""
import os
import platform
import stat
import sys
import tarfile
import zipfile

# ---------------------------------------------------------------- manifest
# role -> (github "owner/repo", archive ke andar binary ka basename).
# Sab Go static binaries hain -> ek hi file, cross-platform. Asset ka naam har project me
# thoda alag hota hai, isliye _match() os/arch tokens se loosely match karta hai.
MANIFEST = {
    "nuclei":      ("projectdiscovery/nuclei", "nuclei"),
    "httpx":       ("projectdiscovery/httpx", "httpx"),
    "subfinder":   ("projectdiscovery/subfinder", "subfinder"),
    "naabu":       ("projectdiscovery/naabu", "naabu"),
    "katana":      ("projectdiscovery/katana", "katana"),
    "dnsx":        ("projectdiscovery/dnsx", "dnsx"),
    "ffuf":        ("ffuf/ffuf", "ffuf"),
    "gobuster":    ("OJ/gobuster", "gobuster"),
    "amass":       ("owasp-amass/amass", "amass"),
    "gau":         ("lc/gau", "gau"),
    "waybackurls": ("tomnomnom/waybackurls", "waybackurls"),
    "dalfox":      ("hahwul/dalfox", "dalfox"),
}

# Tools jo static binary nahi hain — message ke liye (abhi manual / fallback).
PYTHON_TOOLS = ("sqlmap",)                         # pip/clone — ensure_python()
NATIVE_INSTALLER_TOOLS = ("nmap",)                 # OS native installer (not one static file)

_OS_TOKENS = {
    "windows": ("windows", "win"),
    "darwin": ("macos", "darwin", "apple", "mac"),
    "linux": ("linux",),
}
_ARCH_TOKENS = {
    "amd64": ("amd64", "x86_64", "x64", "64bit"),
    "arm64": ("arm64", "aarch64"),
}
_BAD_TOKENS = ("sha256", "checksum", ".txt", ".sig", ".pem", ".asc", "sbom", "readme")


# ---------------------------------------------------------------- platform
def os_key():
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "darwin"
    return "linux"


def arch_key():
    m = (platform.machine() or "").lower()
    if m in ("arm64", "aarch64"):
        return "arm64"
    return "amd64"


def exe_suffix():
    return ".exe" if os_key() == "windows" else ""


# ---------------------------------------------------------------- dirs / PATH
def state_dir():
    base = os.getenv("BAADAL_STATE_DIR") or os.path.join(
        os.getenv("APPDATA") or os.path.expanduser("~"), "BaadalGUI")
    return base


def toolkit_dir():
    # ~/.baadal/toolkit  (BAADAL_TOOLKIT_DIR se override ho sakta hai — tests)
    d = os.getenv("BAADAL_TOOLKIT_DIR") or os.path.join(
        os.path.expanduser("~"), ".baadal", "toolkit")
    return d


def bin_dir():
    d = os.path.join(toolkit_dir(), "bin")
    os.makedirs(d, exist_ok=True)
    return d


def path_env(base_env=None):
    """base_env (ya os.environ) ki copy jisme PATH ke aage toolkit/bin laga ho."""
    env = dict(base_env if base_env is not None else os.environ)
    b = bin_dir()
    cur = env.get("PATH", "")
    if b not in cur.split(os.pathsep):
        env["PATH"] = b + os.pathsep + cur
    return env


def bin_path(name):
    return os.path.join(bin_dir(), name + exe_suffix())


def is_installed(name):
    return os.path.isfile(bin_path(name))


def installed():
    return sorted(n for n in MANIFEST if is_installed(n))


def missing():
    return sorted(n for n in MANIFEST if not is_installed(n))


def status():
    inst = installed()
    return {
        "dir": bin_dir(),
        "os": os_key(), "arch": arch_key(),
        "installed": inst,
        "missing": missing(),
        "total": len(MANIFEST),
        "python_tools": list(PYTHON_TOOLS),
        "native_installer_tools": list(NATIVE_INSTALLER_TOOLS),
    }


# ---------------------------------------------------------------- asset matching
def _match_asset(names, osk=None, ark=None):
    """Asset filename list me se is OS/arch ke liye best match. Pure-string logic (testable)."""
    osk = osk or os_key()
    ark = ark or arch_key()
    os_toks = _OS_TOKENS[osk]
    ar_toks = _ARCH_TOKENS[ark]
    cands = []
    for n in names:
        low = n.lower()
        if any(b in low for b in _BAD_TOKENS):
            continue
        if not any(t in low for t in os_toks):
            continue
        if not any(t in low for t in ar_toks):
            continue
        if not (low.endswith(".zip") or low.endswith(".tar.gz") or low.endswith(".tgz")):
            continue
        cands.append(n)
    if not cands:
        return None
    # prefer .zip on windows, tar.gz elsewhere; else shortest name (least extra tags)
    pref = ".zip" if osk == "windows" else ".tar.gz"
    cands.sort(key=lambda n: (0 if n.lower().endswith(pref) else 1, len(n)))
    return cands[0]


# ---------------------------------------------------------------- download / install
def _api_latest_assets(repo, timeout=30):
    """GitHub releases/latest se asset (name -> download_url) dict. Network needed."""
    import json
    import urllib.request
    url = "https://api.github.com/repos/%s/releases/latest" % repo
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json", "User-Agent": "baadal-toolkit"})
    tok = os.getenv("GITHUB_TOKEN")
    if tok:
        req.add_header("Authorization", "Bearer " + tok)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8", "replace"))
    out = {}
    for a in data.get("assets", []):
        if a.get("name") and a.get("browser_download_url"):
            out[a["name"]] = a["browser_download_url"]
    return out


def _download(url, dest, timeout=300, progress=None):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "baadal-toolkit"})
    with urllib.request.urlopen(req, timeout=timeout) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        while True:
            chunk = r.read(65536)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if progress and total:
                progress("  …%d%%" % int(got * 100 / total))
    return dest


def _extract_binary(archive, inner_basename, osk=None):
    """archive me se inner_basename (ya +.exe) nikaal ke toolkit/bin me daalo. Returns final path."""
    osk = osk or os_key()
    want = inner_basename + (".exe" if osk == "windows" else "")
    dst = os.path.join(bin_dir(), want)
    low = archive.lower()

    def _pick(members):
        # exact basename match pehle, warna jisme basename ho
        exact = [m for m in members if os.path.basename(m).lower() == want.lower()]
        if exact:
            return exact[0]
        loose = [m for m in members if os.path.basename(m).lower().startswith(inner_basename.lower())
                 and not m.endswith("/")]
        return loose[0] if loose else None

    if low.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            member = _pick(z.namelist())
            if not member:
                return None
            with z.open(member) as src, open(dst, "wb") as out:
                out.write(src.read())
    else:
        mode = "r:gz"
        with tarfile.open(archive, mode) as t:
            member = _pick(t.getnames())
            if not member:
                return None
            src = t.extractfile(member)
            if src is None:
                return None
            with open(dst, "wb") as out:
                out.write(src.read())
    if osk != "windows":
        os.chmod(dst, os.stat(dst).st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return dst


def ensure(name, progress=None, timeout=300):
    """Ek tool ko toolkit me install karo (missing ho to). Returns (ok, msg). Network needed."""
    if name not in MANIFEST:
        return False, "unknown tool: %s" % name
    if is_installed(name):
        return True, "%s already installed" % name
    repo, inner = MANIFEST[name]
    if progress:
        progress("📦 %s: resolving latest release…" % name)
    try:
        assets = _api_latest_assets(repo, timeout=min(timeout, 60))
    except Exception as e:
        return False, "%s: release lookup failed: %s" % (name, e)
    asset = _match_asset(list(assets), os_key(), arch_key())
    if not asset:
        return False, "%s: no %s/%s asset in latest release" % (name, os_key(), arch_key())
    tmp = os.path.join(bin_dir(), ".dl-" + asset)
    try:
        if progress:
            progress("⬇ %s: %s" % (name, asset))
        _download(assets[asset], tmp, timeout=timeout, progress=progress)
        path = _extract_binary(tmp, inner, os_key())
    except Exception as e:
        return False, "%s: download/extract failed: %s" % (name, e)
    finally:
        try:
            os.path.exists(tmp) and os.remove(tmp)
        except Exception:
            pass
    if not path or not os.path.isfile(path):
        return False, "%s: binary not found inside %s" % (name, asset)
    return True, "✓ %s installed (%s)" % (name, os.path.basename(path))


def ensure_all(names=None, progress=None):
    """Kai tools install karo. Returns (ok_list, fail_list)."""
    names = names or list(MANIFEST)
    ok, fail = [], []
    for n in names:
        done, msg = ensure(n, progress=progress)
        (ok if done else fail).append((n, msg))
        if progress:
            progress(msg)
    return ok, fail


# aliases: command jo dikhta hai -> toolkit tool jo install karna hai
_ALIASES = {"waybackurls": "waybackurls", "wayback": "waybackurls", "gowitness": None}


def resolve_missing(cmd):
    """Ek command name lo; agar wo (ya uska alias) toolkit se install ho sakta hai to tool-name
    lautao, warna None. 'nuclei -silent' jaise full command se pehla token bhi chalega."""
    if not cmd:
        return None
    name = str(cmd).strip().split()[0]
    name = os.path.basename(name).lower()
    if name.endswith(".exe"):
        name = name[:-4]
    if name in MANIFEST:
        return name
    a = _ALIASES.get(name)
    return a if a in MANIFEST else None


def ensure_core(progress=None, timeout=300):
    """Terminal/engagement start pe: jitne MANIFEST tools missing hain sab install karo
    (background friendly). Returns (ok_list, fail_list)."""
    miss = missing()
    if not miss:
        return [], []
    if progress:
        progress("📦 provisioning %d native tools (no docker/wsl)…" % len(miss))
    return ensure_all(miss, progress=progress)


def command_not_found_marker():
    """Bash/pwsh command_not_found hook jo Baadal ke terminal me ek parsable marker chhapta hai.
    GUI us marker ko dekh ke tool auto-install kar deti hai (so 'koi na ruke')."""
    return "__BAADAL_CNF__"


def bash_init_snippet():
    """Interactive bash me inject karne wala init: toolkit PATH + command_not_found_handle jo
    known tool ke liye marker chhapta hai (GUI install karti hai), aur ek chhota banner."""
    b = bin_dir()
    known = " ".join(MANIFEST)
    return (
        'export PATH="%s:$PATH"\n'
        'export BAADAL_TOOLKIT=1\n'
        '__baadal_known="%s"\n'
        'command_not_found_handle() {\n'
        '  local c="$1"\n'
        '  for k in $__baadal_known; do\n'
        '    if [ "$k" = "$c" ]; then\n'
        '      echo "%s install $c"; \n'
        '      echo "baadal: \'$c\' native toolkit se install ho raha hai… dobara chalao jab ✓ aaye."; \n'
        '      return 127; \n'
        '    fi; \n'
        '  done\n'
        '  echo "bash: $c: command not found (/tools install <name> ya apt install)"; return 127;\n'
        '}\n'
        % (b, known, command_not_found_marker())
    )


def ensure_system_tool(name, progress=None, python=None):
    """Non-Go tools jo OS package manager / pip se aate hain: nmap, sqlmap.
    Returns (ok, msg). Best-effort + honest (Windows pe nmap installer manual)."""
    import subprocess
    name = (name or "").lower()
    osk = os_key()
    if progress:
        progress("📦 %s install (native, no docker/wsl)…" % name)
    if name == "sqlmap":
        return _install_sqlmap(progress, python)
    if name == "nmap":
        if osk == "linux":
            for mgr in (["apt-get", "install", "-y", "nmap"], ["pacman", "-S", "--noconfirm", "nmap"],
                        ["dnf", "install", "-y", "nmap"]):
                if shutil_which(mgr[0]):
                    r = subprocess.run((["sudo"] + mgr) if os.geteuid() != 0 else mgr,
                                       capture_output=True, text=True, timeout=600)
                    if r.returncode == 0:
                        return True, "nmap installed via %s" % mgr[0]
            return False, "nmap: install with your package manager (apt/pacman/dnf install nmap)"
        if osk == "darwin":
            if shutil_which("brew"):
                r = subprocess.run(["brew", "install", "nmap"], capture_output=True, text=True, timeout=900)
                return (r.returncode == 0), ("nmap installed via brew" if r.returncode == 0 else r.stderr[-200:])
            return False, "nmap: install Homebrew then `brew install nmap`"
        # windows
        if shutil_which("winget"):
            r = subprocess.run(["winget", "install", "-e", "--id", "Insecure.Nmap",
                                "--accept-source-agreements", "--accept-package-agreements"],
                               capture_output=True, text=True, timeout=900,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return (r.returncode == 0), ("nmap installed via winget" if r.returncode == 0 else r.stdout[-200:])
        return False, "nmap on Windows: install from https://nmap.org/download (Npcap included)"
    return False, "unknown system tool: %s" % name


def shutil_which(x):
    return shutil.which(x)


def _install_sqlmap(progress=None, python=None):
    """sqlmap ko toolkit/sqlmap me download + bin me launcher (PATH pe aa jaata hai)."""
    import subprocess
    import urllib.request
    dst = os.path.join(toolkit_dir(), "sqlmap")
    py = python or sys.executable
    if not os.path.isdir(dst):
        if shutil.which("git"):
            r = subprocess.run(["git", "clone", "--depth", "1",
                                "https://github.com/sqlmapproject/sqlmap", dst],
                               capture_output=True, text=True, timeout=300,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if r.returncode != 0:
                return False, "sqlmap clone fail: %s" % r.stderr[-200:]
        else:
            # zipball fallback
            tmp = os.path.join(toolkit_dir(), "sqlmap.zip")
            try:
                req = urllib.request.Request(
                    "https://github.com/sqlmapproject/sqlmap/archive/refs/heads/master.zip",
                    headers={"User-Agent": "baadal-toolkit"})
                with urllib.request.urlopen(req, timeout=300) as r, open(tmp, "wb") as f:
                    f.write(r.read())
                with zipfile.ZipFile(tmp) as z:
                    z.extractall(toolkit_dir())
                os.rename(os.path.join(toolkit_dir(), "sqlmap-master"), dst)
            except Exception as e:
                return False, "sqlmap download fail: %s" % e
            finally:
                try:
                    os.path.exists(tmp) and os.remove(tmp)
                except Exception:
                    pass
    main = os.path.join(dst, "sqlmap.py")
    if os.name == "nt":
        launcher = os.path.join(bin_dir(), "sqlmap.cmd")
        with open(launcher, "w") as f:
            f.write('@echo off\r\n"%s" "%s" %%*\r\n' % (py, main))
    else:
        launcher = os.path.join(bin_dir(), "sqlmap")
        with open(launcher, "w") as f:
            f.write('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (py, main))
        os.chmod(launcher, 0o755)
    return True, "✓ sqlmap installed (launcher on PATH)"


def ensure_python(progress=None, python=None):
    """sqlmap jaisa python tool pip se (console script bin_dir me nahi, par PATH me aa jaata
    hai agar pip --target/scripts use karein). Yahan simple: `pip install --user sqlmap`."""
    import subprocess
    py = python or sys.executable
    if progress:
        progress("📦 pip install sqlmap (python tool)…")
    try:
        r = subprocess.run([py, "-m", "pip", "install", "--user", "sqlmap"],
                           capture_output=True, text=True, timeout=600,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return (r.returncode == 0), (r.stdout + r.stderr)[-400:]
    except Exception as e:
        return False, str(e)
