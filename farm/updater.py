"""Updates the farm to the newest version on GitHub. Keeps your stats and settings.

The app runs this when it opens: it asks GitHub for the newest version first and only downloads when
there is one, so most launches cost one small request. Plain Python on purpose: no PowerShell.

    python updater.py      exit 0 = already up to date, 2 = updated, 1 = couldn't check or update
"""
import fnmatch
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))     # the farm folder
ROOT = os.path.dirname(HERE)                          # the download's top folder (Autofarm.exe, Install.bat)
REPO = "ivanchows/BTD6-Autofarm"
VERSION_FILE = os.path.join(HERE, ".version")         # the commit this folder was last updated to
AGENT = {"User-Agent": "BTD6-Autofarm-updater"}
NO_WINDOW = 0x08000000

# Your own files stay as they are (settings.json holds your keybinds)
KEEP_FILES = ["state.json", "state.json.tmp", "overlay_pos.json", "bonus_map.txt", "settings.json", "gui.json",
              "skipped_maps.json", "hero.txt", "instas_got.json", "glacial_progress.json", "glacial_prices.json", "*.log", "*.log.old",
              ".version", "Autofarm.exe", "Autofarm.exe.old"]
KEEP_DIRS = {"losses", "featured", "learned", "unknown", "__pycache__", ".venv"}
# Left over from older versions
STALE = ["farm/updater.ps1"]
# The old layout (everything at the top): the player's files move into farm\, then the old code goes
OLD_USER = ["state.json", "settings.json", "overlay_pos.json", "bonus_map.txt", "skipped_maps.json",
            "farm.log", "watchdog.log", "losses", "featured", os.path.join("maps", "glacial_progress.json")]
OLD_CODE = ["core.py", "watchdog.py", "gui.py", "keys.py", "capture_spots.py", "price_scan.py", "heroes.json",
            "prices.json", "tower_costs.json", "updater.ps1", "Play.bat", "Updater.bat", "Autofarm.bat",
            "state.json.tmp", "maps", "assets", "launcher", "__pycache__"]


def _git(*args):
    return subprocess.run(["git", "-C", ROOT, *args], capture_output=True, text=True, creationflags=NO_WINDOW)


def _same(a, b):
    if os.path.getsize(a) != os.path.getsize(b):
        return False
    with open(a, "rb") as f, open(b, "rb") as g:
        return f.read() == g.read()


LOG_FILE = os.path.join(HERE, "update.log")
SKIPPED = []


def _log(text):
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text.rstrip() + "\n")
    except OSError:
        pass


def _skip(name, e):
    """A file the update couldn't write. Code (.py) can't be left out: the farm would run half old,
    half new. Anything else (Autofarm.exe, a picture) is skipped and the rest goes on."""
    if name.lower().endswith(".py"):
        raise e
    SKIPPED.append(name)
    _log(f"skipped {name}: {type(e).__name__}: {e}")


def _copy_tree(src, dst):
    for d, dirs, files in os.walk(src):
        dirs[:] = [x for x in dirs if x not in KEEP_DIRS]
        to = os.path.join(dst, os.path.relpath(d, src))
        os.makedirs(to, exist_ok=True)
        for f in files:
            if not any(fnmatch.fnmatch(f.lower(), k.lower()) for k in KEEP_FILES):
                try:
                    shutil.copy2(os.path.join(d, f), os.path.join(to, f))
                except OSError as e:
                    _skip(os.path.relpath(os.path.join(d, f), src), e)


def _swap_exe(src):
    """The exe may be open, so it can't be overwritten, but it can be renamed."""
    new, exe = os.path.join(src, "Autofarm.exe"), os.path.join(ROOT, "Autofarm.exe")
    if not os.path.exists(new) or (os.path.exists(exe) and _same(new, exe)):
        return
    try:
        os.remove(exe + ".old")
    except OSError:
        pass
    if os.path.exists(exe):
        os.replace(exe, exe + ".old")
    shutil.copy2(new, exe)


def _tidy():
    for f in STALE:
        try:
            os.remove(os.path.join(ROOT, f))
        except OSError:
            pass
    for f in OLD_USER:
        old, to = os.path.join(ROOT, f), os.path.join(HERE, f)
        if os.path.isdir(old):
            shutil.copytree(old, to, dirs_exist_ok=True)
            shutil.rmtree(old, ignore_errors=True)
        elif os.path.isfile(old):
            os.replace(old, to)
    for f in OLD_CODE:
        old = os.path.join(ROOT, f)
        if os.path.exists(old) and os.path.exists(os.path.join(HERE, f)):
            shutil.rmtree(old, ignore_errors=True) if os.path.isdir(old) else os.remove(old)


def latest_sha():
    """The newest commit on main. GitHub's API allows 60 asks an hour per internet connection, which a
    shared one (school, VPN) runs out of: then git's own ref list, which has no such limit."""
    try:
        req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/commits/main",
                                     headers={**AGENT, "Accept": "application/vnd.github.sha"})
        sha = urllib.request.urlopen(req, timeout=10).read().decode().strip()
        if len(sha) == 40:
            return sha
    except Exception:
        pass
    req = urllib.request.Request(f"https://github.com/{REPO}.git/info/refs?service=git-upload-pack", headers=AGENT)
    body = urllib.request.urlopen(req, timeout=15).read().decode("latin-1")
    for line in body.splitlines():
        if line.rstrip().endswith("refs/heads/main"):
            return line.split()[0][-40:]
    raise ValueError("GitHub sent no version")


def _why(e):
    """A short reason a player can act on."""
    t = f"{type(e).__name__}: {e}"
    if "CERTIFICATE" in t.upper() or "SSL" in t.upper():
        return "your antivirus or network blocks GitHub's secure connection"
    if "403" in t or "429" in t:
        return "GitHub says too many checks from this internet, try again in an hour"
    if "getaddrinfo" in t or "URLError" in t or "timed out" in t:
        return "can't reach GitHub, check your internet"
    return t[:120]


def check():
    """Is there a newer version? Downloads nothing. (code, message): 3 yes, 0 no, 1 couldn't check."""
    if os.path.isdir(os.path.join(ROOT, ".git")) and shutil.which("git"):
        if _git("fetch", "-q").returncode:
            return 1, "Couldn't check for updates (offline?)."
        n = _git("rev-list", "--count", "HEAD..@{u}").stdout.strip()
        return (3, "Update ready.") if n.isdigit() and int(n) > 0 else (0, "Up to date.")
    try:
        sha = latest_sha()
    except Exception as e:
        return 1, f"Couldn't check for updates ({_why(e)})."
    try:
        have = open(VERSION_FILE, encoding="utf-8").read().strip()
    except OSError:
        have = ""
    return (0, "Up to date.") if sha and sha == have else (3, "Update ready.")


def update():
    """Returns (code, message): 0 up to date, 2 updated, 1 couldn't."""
    if os.path.isdir(os.path.join(ROOT, ".git")) and shutil.which("git"):     # downloaded with git: just pull
        before = _git("rev-parse", "HEAD").stdout.strip()
        if _git("pull", "--ff-only", "-q").returncode:
            return 1, "git pull failed (files changed here?). Nothing was updated."
        return (2, "Updated.") if _git("rev-parse", "HEAD").stdout.strip() != before else (0, "Up to date.")
    try:
        sha = latest_sha()
    except Exception as e:
        return 1, f"Couldn't check for updates ({_why(e)})."
    try:
        have = open(VERSION_FILE, encoding="utf-8").read().strip()
    except OSError:
        have = ""
    if sha and sha == have:
        return 0, "Up to date."
    SKIPPED.clear()
    tmp = tempfile.mkdtemp(prefix="btd6farm_update_")
    try:
        z = os.path.join(tmp, "update.zip")
        req = urllib.request.Request(f"https://github.com/{REPO}/archive/{sha}.zip", headers=AGENT)
        with urllib.request.urlopen(req, timeout=120) as r, open(z, "wb") as f:
            shutil.copyfileobj(r, f)
        # One file at a time: antivirus often blocks Autofarm.exe while it unpacks, and that one
        # file used to fail the whole update as "check your internet" (players, 2026-12-04).
        with zipfile.ZipFile(z) as zf:
            for m in zf.infolist():
                try:
                    zf.extract(m, os.path.join(tmp, "x"))
                except OSError as e:
                    _skip(m.filename, e)
        tops = os.listdir(os.path.join(tmp, "x"))
        src = os.path.join(tmp, "x", tops[0]) if len(tops) == 1 else ""
        if not os.path.isfile(os.path.join(src, "farm", "watchdog.py")):
            return 1, "The download looks wrong. Nothing was updated."
        _copy_tree(src, ROOT)
        try:
            _swap_exe(src)
        except OSError as e:
            _skip("Autofarm.exe", e)
        _tidy()
        with open(VERSION_FILE, "w", encoding="utf-8") as f:
            f.write(sha)
        _log(f"updated to {sha}")
        if SKIPPED:
            return 2, f"Updated. {len(SKIPPED)} file(s) were blocked (antivirus?): see farm\\update.log."
        return 2, "Updated. Your stats and settings were kept."
    except PermissionError as e:
        _log(traceback.format_exc())
        return 1, f"Copying failed: {os.path.basename(str(e.filename or e))}. Stop the farm, close other windows on that file, try again."
    except Exception as e:
        _log(traceback.format_exc())
        return 1, f"Update failed: {_why(e)}. Details: farm\\update.log."
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    code, msg = update()
    print(msg)
    sys.exit(code)
