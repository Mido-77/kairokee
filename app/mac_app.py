"""Kairokee as a Mac app (Kairokee.app, from the .dmg). Started by the app's own program (mac/stub.c), which
runs this file with the Python inside the app.

Everything the old setup installed is already inside the app (Python, all packages, PyTorch, ffmpeg, Deno and
the voice model), so this only:
  - prepares the data folder (the same one the Kairokee.command version uses, so songs and models are shared),
  - checks the Mac's graphics once per app version (setup/selftest.py),
  - starts the Kairokee server and shows it in the app's own window (pywebview),
  - downloads the two big models (lyrics, ad-libs) in the background if they are missing (setup/prefetch.py),
  - keeps yt-dlp up to date (YouTube changes often) in a folder next to the data, never inside the app.
Closing the window quits Kairokee.

    Kairokee.app/Contents/MacOS/Kairokee                      start the app
    Kairokee.app/Contents/MacOS/Kairokee .../mac_app.py --check   start, check the window and server, quit (tests)
"""
import inspect
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

RES = Path(__file__).resolve().parent.parent          # Kairokee.app/Contents/Resources
APP_DIR = RES / "app"
BIN = RES / "bin"                                     # ffmpeg, ffprobe, deno
BUNDLED_MODELS = RES / "models"                       # the voice model (Demucs)
HOME = Path(os.environ.get("KAIROKEE_HOME") or Path.home() / "Library" / "Application Support" / "Kairokee")
DATA = HOME / "data"
MODELS = DATA / "models"
LOGS = HOME / "logs"
OVERLAY = HOME / "app-updates"                        # newer yt-dlp, used before the one inside the app
STATE = HOME / "app-state.json"
FIRST_PORT, LAST_PORT = 8000, 8010
CHECK = "--check" in sys.argv

sys.path.insert(0, str(APP_DIR))
import kairokee as kk  # noqa: E402  (only for APP_VERSION; heavy parts load lazily)


# --------------------------------------------------------------------------- small helpers
def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def start_log():
    LOGS.mkdir(parents=True, exist_ok=True)
    path = LOGS / f"kairokee-app-{time.strftime('%Y%m%d-%H%M%S')}.log"
    f = open(path, "a", encoding="utf-8", buffering=1)
    if not CHECK:                      # tests keep printing to the terminal
        sys.stdout = sys.stderr = f
    for old in sorted(LOGS.glob("kairokee-app-*.log"))[:-10]:
        old.unlink(missing_ok=True)
    return f


def read_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(state):
    STATE.write_text(json.dumps(state, indent=1), encoding="utf-8")


def ram_gb():
    try:
        return int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout) // 2**30
    except Exception:
        return 8


def kairokee_on(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config", timeout=2) as r:
            return b'"perMinute"' in r.read()
    except Exception:
        return False


def port_free(port):
    with socket.socket() as s:
        try:
            s.bind(("0.0.0.0", port))
            return True
        except OSError:
            return False


def html_page(title, text):
    return f"""<!doctype html><meta charset="utf-8"><body style="margin:0;height:100vh;display:grid;
place-items:center;background:#14111c;color:#eee;font:16px -apple-system,system-ui,sans-serif;text-align:center">
<div><div style="font-size:2rem;font-weight:800;margin-bottom:.6rem">{title}</div>
<div style="opacity:.75;max-width:30rem;line-height:1.5">{text}</div></div></body>"""


# --------------------------------------------------------------------------- first run, once per app version
def prepare(state, say):
    for d in (DATA / "output", MODELS, OVERLAY):
        d.mkdir(parents=True, exist_ok=True)
    # the voice model comes with the app: copy it to where the app looks for models (once)
    for src in BUNDLED_MODELS.rglob("*"):
        dest = MODELS / src.relative_to(BUNDLED_MODELS)
        if src.is_file() and not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
    if state.get("AppVersion") != kk.APP_VERSION or state.get("Device") not in ("mps", "cpu"):
        say("Checking this Mac's graphics (first start only, about a minute)...")
        device = "cpu"
        try:
            r = subprocess.run([sys.executable, str(RES / "setup" / "selftest.py")], capture_output=True,
                               text=True, timeout=300, env=base_env())
            line = next((x for x in r.stdout.splitlines() if x.startswith("KAIROKEE_SELFTEST ")), "")
            test = json.loads(line[18:] or "{}")
            log(f"self-test: {test}")
            if test.get("mps_test") == "ok":
                device = "mps"
        except Exception as e:
            log(f"self-test failed: {e}")
        chip = ""
        try:
            chip = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True).stdout.strip()
        except Exception:
            pass
        state.update(AppVersion=kk.APP_VERSION, Device=device, GpuName=chip or "Apple Silicon",
                     Whisper="medium" if ram_gb() >= 16 else "small")
        save_state(state)
    return state


def base_env():
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join([str(BIN), env.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")])
    env.update(KAIROKEE_DATA=str(DATA), PYTORCH_ENABLE_MPS_FALLBACK="1", PYTHONUTF8="1",
               PYTHONIOENCODING="utf-8", DENO_NO_UPDATE_CHECK="1", HF_HUB_DISABLE_SYMLINKS_WARNING="1",
               KAIROKEE_APP="mac")
    if any(OVERLAY.glob("yt_dlp*")):
        env["PYTHONPATH"] = str(OVERLAY)
    return env


def server_env(state, port, phone):
    env = base_env()
    env.update(KAIROKEE_PORT=str(port), KAIROKEE_DEVICE=state["Device"], KAIROKEE_GPU_NAME=state["GpuName"],
               KAIROKEE_WHISPER_MODEL=state["Whisper"])
    env.setdefault("KAIROKEE_SPLIT_PRECISION", "fp32")
    env["KAIROKEE_PHONE"] = "1" if phone else "0"
    return env


def update_ytdlp(state):
    """YouTube changes often and yt-dlp must follow: at most once a day, install a newer yt-dlp (and its
    YouTube helper) into OVERLAY, which the server then uses before the one inside the app."""
    try:
        if time.time() - float(state.get("LastYtdlpCheck") or 0) < 86400:
            return
        with urllib.request.urlopen("https://pypi.org/pypi/yt-dlp/json", timeout=15) as r:
            latest = json.load(r)["info"]["version"]
        have = subprocess.run([sys.executable, "-c", "import yt_dlp.version as v; print(v.__version__)"],
                              capture_output=True, text=True, env=base_env()).stdout.strip()
        if have and kk_version_tuple(have) >= kk_version_tuple(latest):
            log(f"yt-dlp {have} is the newest")
        else:
            log(f"installing yt-dlp {latest} (have {have or '?'})")
            tmp = OVERLAY.with_name(OVERLAY.name + ".new")
            shutil.rmtree(tmp, ignore_errors=True)
            r = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-deps",
                                "--target", str(tmp), "--upgrade", "yt-dlp", "yt-dlp-ejs"],
                               capture_output=True, text=True, env=base_env())
            if r.returncode != 0:
                log("yt-dlp update failed: " + r.stdout[-800:] + r.stderr[-800:])
                return
            shutil.rmtree(OVERLAY, ignore_errors=True)
            tmp.rename(OVERLAY)            # used from the next start
        state["LastYtdlpCheck"] = time.time()
        save_state(state)
    except Exception as e:
        log(f"yt-dlp check skipped: {e}")


def kk_version_tuple(v):
    return tuple(int(x) for x in v.split(".") if x.isdigit())


# --------------------------------------------------------------------------- the server and the window
class Kairokee:
    def __init__(self):
        self.state = read_state()
        self.phone = bool(self.state.get("Phone"))
        self.server = None
        self.prefetch = None
        self.port = 0
        self.window = None
        self.ok = False

    def say(self, text):
        log(text)
        if self.window:
            try:
                self.window.load_html(html_page("Kairokee", text))
            except Exception:
                pass

    def start_server(self):
        port = 0
        for p in range(FIRST_PORT, LAST_PORT + 1):
            if port_free(p):
                port = p
                break
            if kairokee_on(p):
                log(f"another Kairokee is already running on port {p}: using it")
                self.port = p
                return True
        if not port:
            self.say(f"Other programs are using all the ports Kairokee can use ({FIRST_PORT} to {LAST_PORT}). "
                     "Restart the Mac and open Kairokee again.")
            return False
        self.port = port
        args = [sys.executable, str(APP_DIR / "server.py")] + (["--phone"] if self.phone else [])
        self.server = subprocess.Popen(args, cwd=str(APP_DIR), env=server_env(self.state, port, self.phone),
                                       stdout=sys.stdout, stderr=subprocess.STDOUT)
        for _ in range(240):
            if self.server.poll() is not None:
                self.say(f"Kairokee stopped right after starting (code {self.server.returncode}). "
                         f"The details are in the log folder: {LOGS}")
                return False
            if kairokee_on(port):
                return True
            time.sleep(0.5)
        self.say("Kairokee is taking very long to start. Close it and open it again.")
        return False

    def stop_server(self):
        if self.server and self.server.poll() is None:
            self.server.terminate()
            try:
                self.server.wait(10)
            except subprocess.TimeoutExpired:
                self.server.kill()
        self.server = None

    def start_prefetch(self):
        whisper = self.state.get("Whisper", "small")
        kind = "mlx" if self.state.get("Device") == "mps" else "faster"
        args = [sys.executable, str(RES / "setup" / "prefetch.py"), "--models", str(MODELS),
                "--whisper", whisper, "--whisper-kind", kind, "--adlib"]
        mirror = os.environ.get("KAIROKEE_MIRROR") or ""
        mfile = RES / "setup" / "mirror.txt"
        if not mirror and mfile.exists():
            mirror = next((x.strip() for x in mfile.read_text().splitlines() if x.strip() and not x.strip().startswith("#")), "")
        if mirror:
            args += ["--mirror", mirror]
        out = open(LOGS / "prefetch.log", "a", encoding="utf-8")
        self.prefetch = subprocess.Popen(args, env=base_env(), stdout=out, stderr=subprocess.STDOUT)

    def run(self):
        """Runs in the background once the window is up."""
        try:
            self.state = prepare(self.state, self.say)
            self.say("Starting...")
            if not self.start_server():
                return
            self.ok = True
            if not CHECK:
                self.start_prefetch()
                threading.Thread(target=update_ytdlp, args=(self.state,), daemon=True).start()
            if self.window:
                self.window.load_url(f"http://127.0.0.1:{self.port}/")
            if CHECK:
                time.sleep(5)
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/config", timeout=5) as r:
                    log("CHECK server config: " + r.read().decode()[:300])
                if self.window:
                    self.window.destroy()
        except Exception as e:
            log(f"start failed: {type(e).__name__}: {e}")
            self.say(f"Kairokee could not start: {e}. The details are in the log folder: {LOGS}")

    # ---- menu actions
    def toggle_phone(self):
        self.phone = not self.phone
        self.state["Phone"] = self.phone
        save_state(self.state)
        self.say("Restarting Kairokee " + ("for phones on the same Wi-Fi..." if self.phone else "for this Mac only..."))
        self.stop_server()
        if self.start_server() and self.window:
            self.window.load_url(f"http://127.0.0.1:{self.port}/")

    def open_browser(self):
        subprocess.run(["open", f"http://localhost:{self.port}/"])

    def open_songs(self):
        subprocess.run(["open", str(DATA / "output")])

    def open_logs(self):
        subprocess.run(["open", str(LOGS)])

    def quit(self):
        self.stop_server()
        if self.prefetch and self.prefetch.poll() is None:
            self.prefetch.terminate()     # it continues where it stopped next time


class Api:
    """Called by the page (window.pywebview.api)."""

    def __init__(self, k):
        self.k = k

    def fullscreen(self, on):
        w = self.k.window
        if w and bool(getattr(w, "fullscreen", False)) != bool(on):
            w.toggle_fullscreen()


def make_menu(k):
    try:
        from webview.menu import Menu, MenuAction, MenuSeparator
    except Exception:
        return None
    return [Menu("Kairokee", [
        MenuAction("Phone mode on / off (phones on the same Wi-Fi)", k.toggle_phone),
        MenuSeparator(),
        MenuAction("Open in the browser", k.open_browser),
        MenuAction("Show my songs folder", k.open_songs),
        MenuAction("Show the log files", k.open_logs),
    ])]


def without_window(k):
    """pywebview did not start: run with the browser and a small dialog to quit."""
    k.run()
    if k.ok:
        k.open_browser()
        subprocess.run(["osascript", "-e", 'display dialog "Kairokee is running in your browser." '
                        'buttons {"Quit Kairokee"} default button 1 with title "Kairokee"'])
    k.quit()


def main():
    start_log()
    log(f"Kairokee {kk.APP_VERSION} app, Python {platform.python_version()}, {sys.executable}")
    k = Kairokee()
    try:
        import webview
    except Exception as e:
        log(f"no window ({e}); using the browser")
        return without_window(k)
    kw = dict(width=1280, height=860, min_size=(720, 560), js_api=Api(k), text_select=True)
    menu = make_menu(k)
    create_params = inspect.signature(webview.create_window).parameters
    start_params = inspect.signature(webview.start).parameters
    if menu and "menu" in create_params:
        kw["menu"] = menu
    kw = {a: b for a, b in kw.items() if a in create_params}
    k.window = webview.create_window("Kairokee", html=html_page("Kairokee", "Starting..."), **kw)
    k.window.events.closed += k.quit
    skw = dict(private_mode=False, storage_path=str(HOME / "window"))   # keep the page's settings
    if menu and "menu" in start_params and "menu" not in kw:
        skw["menu"] = menu
    skw = {a: b for a, b in skw.items() if a in start_params}
    webview.start(k.run, **skw)
    k.quit()
    if CHECK:
        log("CHECK " + ("ok" if k.ok else "FAILED"))
        sys.exit(0 if k.ok else 1)


if __name__ == "__main__":
    main()
