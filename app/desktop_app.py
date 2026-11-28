"""Kairokee as an installed app, in its own window: Kairokee.app on a Mac (from the .dmg) and Kairokee on
Windows (from Kairokee-Setup.exe). Started by the app's own program: mac/stub.c on a Mac, python\\Kairokee.exe
on Windows (a copy of pythonw.exe with the Kairokee icon).

Python and all packages are already inside the app, so this only:
  - prepares the data folder (the same one the folder versions use, so songs and models are shared),
  - the first time: checks the graphics; on Windows also downloads the right PyTorch for this PC (NVIDIA or
    processor) and checks AMD / Intel graphics, exactly like setup/launch.ps1 does,
  - starts the Kairokee server and shows it in the app's window (pywebview),
  - downloads the lyrics and ad-lib models in the background if they are missing (setup/prefetch.py),
  - keeps yt-dlp up to date (YouTube changes often) in the data folder, never inside the app.
Closing the window quits Kairokee.

    <app program> <this file> --check    start, check the window and the server, quit (automatic tests)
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

IS_MAC = sys.platform == "darwin"
IS_WIN = os.name == "nt"
RES = Path(__file__).resolve().parent.parent          # Kairokee.app/Contents/Resources, or the install folder
APP_DIR = RES / "app"
SETUP_DIR = RES / "setup"
BIN = RES / "bin"                                     # ffmpeg, ffprobe, deno (and uv on Windows)
BUNDLED_MODELS = RES / "models"                       # the voice model (Demucs)
CHECK = "--check" in sys.argv
NO_WINDOW = 0x08000000 if IS_WIN else 0               # Windows: helper programs get no console window


def kairokee_home():
    if os.environ.get("KAIROKEE_HOME"):
        return Path(os.environ["KAIROKEE_HOME"])
    if IS_MAC:
        return Path.home() / "Library" / "Application Support" / "Kairokee"
    base = os.environ.get("LOCALAPPDATA") or ""
    # same rule as setup/launch.ps1: some tools fail on folder names with non-English letters
    if not base or not base.isascii():
        return Path("C:/Kairokee")
    return Path(base) / "Kairokee"


HOME = kairokee_home()
DATA = HOME / "data"
MODELS = DATA / "models"
LOGS = HOME / "logs"
OVERLAY = HOME / "app-updates"                        # newer yt-dlp, used before the one inside the app
PACKAGES = HOME / "app-packages"                      # Windows: PyTorch and DirectML for this PC
STATE = HOME / "app-state.json"
FIRST_PORT, LAST_PORT = 8000, 8010

sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(SETUP_DIR))
import kairokee as kk  # noqa: E402  (only for APP_VERSION; heavy parts load lazily)
import prefetch  # noqa: E402  (downloads that continue where they stopped)


def python_exe():
    """The Python that runs the server and the helpers. Windows: python.exe (a console program, so its
    helpers share one hidden console), not Kairokee.exe / pythonw.exe."""
    if IS_WIN:
        p = Path(sys.executable).with_name("python.exe")
        if p.exists():
            return str(p)
    return sys.executable


PY = python_exe()


# --------------------------------------------------------------------------- small helpers
def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def start_log():
    LOGS.mkdir(parents=True, exist_ok=True)
    path = LOGS / f"kairokee-app-{time.strftime('%Y%m%d-%H%M%S')}.log"
    f = open(path, "a", encoding="utf-8", buffering=1)
    if not CHECK or sys.stdout is None:   # tests keep printing to the terminal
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


def run(args, env=None, timeout=None):
    """Run a helper program and capture what it prints (no console window on Windows)."""
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env=env, timeout=timeout, creationflags=NO_WINDOW)


def ram_gb():
    try:
        if IS_MAC:
            return int(run(["sysctl", "-n", "hw.memsize"]).stdout) // 2**30
        import ctypes

        class MS(ctypes.Structure):
            _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                        ("avail", ctypes.c_ulonglong), ("tp", ctypes.c_ulonglong), ("ap", ctypes.c_ulonglong),
                        ("tv", ctypes.c_ulonglong), ("av", ctypes.c_ulonglong), ("ae", ctypes.c_ulonglong)]
        m = MS()
        m.len = ctypes.sizeof(MS)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return m.total // 2**30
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


def open_thing(target):
    if IS_WIN:
        os.startfile(target)   # noqa: S606 (a folder or the app's own address)
    else:
        subprocess.run(["open", target])


def status_page(text):
    t = json.dumps(text)[1:-1].replace("<", "&lt;")
    return f"""<!doctype html><meta charset="utf-8"><body style="margin:0;height:100vh;display:grid;
place-items:center;background:#14111c;color:#eee;font:16px -apple-system,'Segoe UI',system-ui,sans-serif;
text-align:center"><div><div style="font-size:2rem;font-weight:800;margin-bottom:.6rem">Kairokee</div>
<div id="msg" style="opacity:.8;max-width:34rem;line-height:1.5;padding:0 1rem">{t}</div></div></body>"""


def kk_version_tuple(v):
    return tuple(int(x) for x in v.split(".") if x.isdigit())


def versions():
    """What setup/launch.ps1 installs (PyTorch versions, builds, drivers), written by the Windows build."""
    try:
        return json.loads((SETUP_DIR / "app_versions.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def mirror():
    m = os.environ.get("KAIROKEE_MIRROR") or ""
    f = SETUP_DIR / "mirror.txt"
    if not m and f.exists():
        m = next((x.strip() for x in f.read_text().splitlines() if x.strip() and not x.strip().startswith("#")), "")
    return m.rstrip("/")


# --------------------------------------------------------------------------- Windows: graphics and PyTorch
def nvidia_plan(v):
    """Same decisions as Get-GpuPlan in setup/launch.ps1. Returns a dict with Device 'cuda' or 'cpu'."""
    plan = {"Device": "cpu", "Name": "", "VramMB": 0, "Compute": 0.0, "Build": "", "Reason": ""}
    smi = shutil.which("nvidia-smi")
    for c in (Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32" / "nvidia-smi.exe",
              Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe"):
        if not smi and c.exists():
            smi = str(c)
    if not smi:
        plan["Reason"] = "No NVIDIA graphics card was found."
        return plan
    if os.environ.get("KAIROKEE_IGNORE_NVIDIA") == "1":
        plan["Reason"] = "NVIDIA card ignored (KAIROKEE_IGNORE_NVIDIA=1, for testing)."
        return plan
    r = run([smi, "--query-gpu=name,driver_version,memory.total,compute_cap", "--format=csv,noheader,nounits"])
    has_cc = r.returncode == 0
    if not has_cc:
        r = run([smi, "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader,nounits"])
    lines = [x for x in r.stdout.splitlines() if x.strip()] if r.returncode == 0 else []
    if not lines:
        plan["Reason"] = "The NVIDIA driver did not answer. It may need to be updated or reinstalled."
        return plan
    best, best_mem = None, -1
    for line in lines:   # several cards: the one with the most memory
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3:
            continue
        mem = int(parts[2]) if parts[2].isdigit() else 0
        if mem > best_mem:
            best, best_mem = parts, mem
    if not best:
        plan["Reason"] = "Could not read the NVIDIA card details."
        return plan
    plan.update(Name=best[0], VramMB=best_mem)
    driver = int(best[1].split(".")[0]) if best[1].split(".")[0].isdigit() else 0
    cc = None
    if has_cc and len(best) >= 4:
        try:
            cc = float(best[3])
            plan["Compute"] = cc
        except ValueError:
            pass
    if cc is not None and cc < v["MinCompute"]:
        plan["Reason"] = f"The graphics card ({best[0]}) is too old for GPU mode."
        return plan
    build = "cu130" if cc is not None and cc >= v["BlackwellCompute"] else "cu126"
    need = v["CudaBuilds"][build]["MinDriver"]
    if driver < need:
        plan["Reason"] = (f"The NVIDIA driver is too old for this card (version {best[1]}; version {need} or newer "
                          "is needed). Update it from nvidia.com/drivers, then use Kairokee > Repair.")
        return plan
    plan["Build"] = build
    if best_mem < 2000:
        plan["Reason"] = f"The graphics card ({best[0]}) has too little memory ({best_mem} MB) for GPU mode."
        return plan
    plan["Device"] = "cuda"
    return plan


def other_gpu():
    """An AMD or Intel graphics chip (a dedicated one if there is one), or ''. Same as Get-OtherGpu."""
    try:
        r = run(["powershell", "-NoProfile", "-Command",
                 "Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name }"], timeout=60)
        import re

        names = [n.strip() for n in r.stdout.splitlines()
                 if re.search("AMD|Radeon|Intel|Arc", n) and not re.search("NVIDIA|Microsoft Basic|Remote|Virtual", n)]
        best = next((n for n in names if re.search("Radeon RX|Radeon Pro|Arc", n)), None)
        return best or (names[0] if names else "")
    except Exception:
        return ""


def whisper_for(device, vram):
    if device == "cuda":
        if vram >= 8000:
            return "large-v3"
        if vram >= 3500:
            return "medium"
    return "small"


# --------------------------------------------------------------------------- the app
class Kairokee:
    def __init__(self):
        self.state = read_state()
        self.phone = bool(self.state.get("Phone"))
        self.server = None
        self.prefetch = None
        self.port = 0
        self.window = None
        self.window_ok = False
        self.status_shown = False
        self.ok = False

    # ---- what the window shows while starting
    def say(self, text):
        log(text)
        if not self.window:
            return
        try:
            if self.status_shown:
                self.window.evaluate_js(f"document.getElementById('msg').textContent = {json.dumps(text)}")
            else:
                self.window.load_html(status_page(text))
                self.status_shown = True
        except Exception:
            pass

    def download(self, what, name, sha, urls, folder):
        """prefetch.get_file, showing how far it is."""
        done = threading.Event()
        result = {}

        def work():
            result["ok"] = prefetch.get_file(name, sha, urls, folder, mirror())
            done.set()

        threading.Thread(target=work, daemon=True).start()
        part = folder / (name + ".part")
        while not done.wait(1.0):
            if part.exists():
                self.say(f"{what}: {part.stat().st_size // 2**20} MB downloaded... (first start only; if the internet "
                         "drops, open Kairokee again and it continues where it stopped)")
        if not result.get("ok"):
            raise RuntimeError(f"Could not download {name}. Check the internet connection and open Kairokee again.")
        return folder / name

    def env(self):
        env = dict(os.environ)
        env["PATH"] = os.pathsep.join([str(BIN), env.get("PATH", "")])
        env.update(KAIROKEE_DATA=str(DATA), PYTHONUTF8="1", PYTHONIOENCODING="utf-8", DENO_NO_UPDATE_CHECK="1",
                   HF_HUB_DISABLE_SYMLINKS_WARNING="1", KAIROKEE_APP="desktop")
        if IS_MAC:
            env["PYTORCH_ENABLE_MPS_FALLBACK"] = "1"
        paths = []
        if any(OVERLAY.glob("yt_dlp*")):
            paths.append(str(OVERLAY))
        for key in ("DmlDir", "TorchDir"):        # Windows: the parts downloaded for this PC
            if self.state.get(key):
                paths.append(self.state[key])
        if paths:
            env["PYTHONPATH"] = os.pathsep.join(paths)
        return env

    def selftest(self):
        try:
            r = run([PY, str(SETUP_DIR / "selftest.py")], env=self.env(), timeout=600)
            line = next((x for x in r.stdout.splitlines() if x.startswith("KAIROKEE_SELFTEST ")), "")
            test = json.loads(line[18:] or "{}")
        except Exception as e:
            test = {"torch_error": f"{type(e).__name__}: {e}"}
        log(f"self-test: {test}")
        return test

    def install_torch(self, v, device, build):
        """Download the three PyTorch files for this PC (continues broken downloads) and unpack them into
        the data folder, where they survive app updates. Returns the folder."""
        index = v["CudaBuilds"][build]["Index"] if device == "cuda" else v["CpuIndex"]
        tag = build if device == "cuda" else "cpu"
        target = PACKAGES / f"torch-{v['TorchVersion']}-{tag}"
        if (target / "torch" / "__init__.py").exists():
            return target
        label = "PyTorch for the NVIDIA graphics card (about 2.6 GB)" if device == "cuda" else "PyTorch (about 200 MB)"
        wheels_dir = HOME / "cache" / "wheels"
        wheels_dir.mkdir(parents=True, exist_ok=True)
        files = []
        for pkg, ver in (("torch", v["TorchVersion"]), ("torchaudio", v["TorchAudioVersion"]),
                         ("torchvision", v["TorchVisionVersion"])):
            self.say(f"Getting {label}...")
            name, sha, url = prefetch.find_wheel(index, pkg, ver, v.get("PyTag", "cp311"))
            files.append(self.download(f"Downloading {label}", name, sha, [url], wheels_dir))
        self.say(f"Installing {label}...")
        tmp = target.with_name(target.name + ".new")
        shutil.rmtree(tmp, ignore_errors=True)
        r = run([str(BIN / "uv.exe"), "pip", "install", "--python", PY, "--no-deps", "--target", str(tmp)]
                + [str(f) for f in files])
        if r.returncode != 0:
            log(r.stdout[-2000:] + r.stderr[-2000:])
            raise RuntimeError("Could not install PyTorch (see the log files).")
        shutil.rmtree(target, ignore_errors=True)
        tmp.rename(target)
        for f in files:
            f.unlink(missing_ok=True)
        return target

    def check_directml(self, v, gpu_name):
        """AMD / Intel graphics: install the DirectML version of ONNX Runtime next to PyTorch and measure whether
        separating the voice on the chip is really faster than on the processor (setup/dml_bench.py)."""
        self.say(f"Found {gpu_name}. Checking whether Kairokee can use it to separate the voice (about a minute)...")
        target = PACKAGES / ("dml-" + v["OrtDirectML"].split("==")[-1])
        try:
            if not (target / "onnxruntime").exists():
                tmp = target.with_name(target.name + ".new")
                shutil.rmtree(tmp, ignore_errors=True)
                r = run([str(BIN / "uv.exe"), "pip", "install", "--python", PY, "--no-deps", "--target", str(tmp),
                         v["OrtDirectML"]], timeout=900)
                if r.returncode != 0:
                    raise RuntimeError(r.stderr[-500:])
                shutil.rmtree(target, ignore_errors=True)
                tmp.rename(target)
            self.state["DmlDir"] = str(target)
            r = run([PY, str(SETUP_DIR / "dml_bench.py")], env=self.env(), timeout=1800)
            line = next((x for x in r.stdout.splitlines() if x.startswith("KAIROKEE_DMLBENCH ")), "")
            b = json.loads(line[18:] or "{}")
            log(f"DirectML check: {b}")
            if b.get("use"):
                return True
        except Exception as e:
            log(f"DirectML check failed: {e}")
        self.state.pop("DmlDir", None)
        return False

    def prepare_windows(self):
        v = versions()
        gpu = nvidia_plan(v)
        log(f"graphics: {gpu}")
        if gpu["Reason"]:
            self.say(gpu["Reason"] + " Kairokee will use the processor (slower).")
            time.sleep(3)
        device = gpu["Device"]
        self.state["TorchDir"] = str(self.install_torch(v, device, gpu["Build"]))
        self.say("Testing PyTorch on this PC...")
        test = self.selftest()
        if device == "cuda" and (test.get("torch_error") or not test.get("cuda_available") or test.get("gpu_test") != "ok"):
            self.say(f"The graphics card did not pass the test ({test.get('gpu_test') or test.get('torch_error')}). "
                     "Switching to the processor version...")
            device = "cpu"
            self.state["TorchDir"] = str(self.install_torch(v, "cpu", ""))
            test = self.selftest()
        if test.get("torch_error"):
            hint = ""
            if any(k in test["torch_error"] for k in ("DLL load failed", "WinError 126", "c10.dll", "VCRUNTIME", "MSVCP")):
                hint = (" Windows is missing a free Microsoft component: install the Visual C++ Redistributable from "
                        "https://aka.ms/vs/17/release/vc_redist.x64.exe, then open Kairokee again.")
            raise RuntimeError(f"PyTorch does not start on this PC: {test['torch_error']}.{hint}")
        name = gpu["Name"]
        if device == "cpu":
            other = other_gpu()
            if other and self.check_directml(v, other):
                device, name = "dml", other
        vram = gpu["VramMB"] if device == "cuda" else 0
        self.state.update(Device=device, GpuName=name, VramMB=vram, Whisper=whisper_for(device, vram),
                          Segment=4 if device == "cuda" and vram < 3500 else 0,
                          SplitPrecision="autocast" if device == "cuda" and gpu["Compute"] >= 8.0 else "fp32",
                          TorchVersion=v.get("TorchVersion"))

    def prepare_mac(self):
        self.say("Checking this Mac's graphics (first start only, about a minute)...")
        test = self.selftest()
        chip = run(["sysctl", "-n", "machdep.cpu.brand_string"]).stdout.strip()
        self.state.update(Device="mps" if test.get("mps_test") == "ok" else "cpu", GpuName=chip or "Apple Silicon",
                          Whisper="medium" if ram_gb() >= 16 else "small", SplitPrecision="fp32", Segment=0)

    def prepare(self):
        for d in (DATA / "output", MODELS, OVERLAY):
            d.mkdir(parents=True, exist_ok=True)
        # the voice model comes with the app: copy it to where the app looks for models (once)
        for src in BUNDLED_MODELS.rglob("*"):
            dest = MODELS / src.relative_to(BUNDLED_MODELS)
            if src.is_file() and not dest.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
        fresh = (self.state.get("AppVersion") != kk.APP_VERSION or self.state.get("Device") not in ("cuda", "mps", "dml", "cpu")
                 or (IS_WIN and not (Path(self.state.get("TorchDir") or "-") / "torch").exists())
                 or (IS_WIN and self.state.get("TorchVersion") != versions().get("TorchVersion")))
        if fresh:
            if IS_WIN:
                self.prepare_windows()
            else:
                self.prepare_mac()
            self.state["AppVersion"] = kk.APP_VERSION
            save_state(self.state)

    # ---- the server
    def server_env(self, port):
        env = self.env()
        env.update(KAIROKEE_PORT=str(port), KAIROKEE_DEVICE=self.state["Device"],
                   KAIROKEE_GPU_NAME=self.state.get("GpuName") or "", KAIROKEE_WHISPER_MODEL=self.state["Whisper"],
                   KAIROKEE_PHONE="1" if self.phone else "0")
        env.setdefault("KAIROKEE_SPLIT_PRECISION", self.state.get("SplitPrecision") or "fp32")
        if int(self.state.get("Segment") or 0) > 0:
            env["KAIROKEE_SEGMENT"] = str(self.state["Segment"])
        return env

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
                     "Restart the computer and open Kairokee again.")
            return False
        self.port = port
        args = [PY, str(APP_DIR / "server.py")] + (["--phone"] if self.phone else [])
        self.server = subprocess.Popen(args, cwd=str(APP_DIR), env=self.server_env(port), stdout=sys.stdout,
                                       stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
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
        args = [PY, str(SETUP_DIR / "prefetch.py"), "--models", str(MODELS), "--whisper", whisper, "--whisper-kind", kind]
        if self.state.get("Device") in ("cuda", "mps"):     # the ad-lib model only where splitting is quick
            args.append("--adlib")
        if mirror():
            args += ["--mirror", mirror()]
        out = open(LOGS / "prefetch.log", "a", encoding="utf-8")
        self.prefetch = subprocess.Popen(args, env=self.env(), stdout=out, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)

    def update_ytdlp(self):
        """At most once a day, install a newer yt-dlp (and its YouTube helper) into OVERLAY, which the server
        uses before the one inside the app (from the next start)."""
        try:
            if time.time() - float(self.state.get("LastYtdlpCheck") or 0) < 86400:
                return
            with urllib.request.urlopen("https://pypi.org/pypi/yt-dlp/json", timeout=15) as r:
                latest = json.load(r)["info"]["version"]
            have = run([PY, "-c", "import yt_dlp.version as v; print(v.__version__)"], env=self.env()).stdout.strip()
            if have and kk_version_tuple(have) >= kk_version_tuple(latest):
                log(f"yt-dlp {have} is the newest")
            else:
                log(f"installing yt-dlp {latest} (have {have or '?'})")
                tmp = OVERLAY.with_name(OVERLAY.name + ".new")
                shutil.rmtree(tmp, ignore_errors=True)
                r = run([PY, "-m", "pip", "install", "--disable-pip-version-check", "--no-deps", "--target", str(tmp),
                         "--upgrade", "yt-dlp", "yt-dlp-ejs"], env=self.env())
                if r.returncode != 0:
                    log("yt-dlp update failed: " + r.stdout[-800:] + r.stderr[-800:])
                    return
                shutil.rmtree(OVERLAY, ignore_errors=True)
                tmp.rename(OVERLAY)
            self.state["LastYtdlpCheck"] = time.time()
            save_state(self.state)
        except Exception as e:
            log(f"yt-dlp check skipped: {e}")

    def run(self):
        """Runs in the background once the window is up."""
        try:
            self.say("Starting...")
            self.prepare()
            self.say("Starting...")
            if not self.start_server():
                return
            self.ok = True
            if not CHECK:
                self.start_prefetch()
                threading.Thread(target=self.update_ytdlp, daemon=True).start()
            if self.window:
                self.status_shown = False
                self.window.load_url(f"http://127.0.0.1:{self.port}/")
            if CHECK:
                time.sleep(8)
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/config", timeout=5) as r:
                    log("CHECK server config: " + r.read().decode()[:300])
                if self.window:
                    try:
                        log(f"CHECK page title in the window: {self.window.evaluate_js('document.title')!r}")
                        self.window_ok = True
                    except Exception as e:
                        log(f"CHECK window did not answer: {e}")
                    self.window.destroy()
        except Exception as e:
            log(f"start failed: {type(e).__name__}: {e}")
            self.say(f"Kairokee could not start: {e} The details are in the log folder: {LOGS}")

    # ---- menu actions
    def restart(self, text):
        self.say(text)
        self.stop_server()
        if self.start_server() and self.window:
            self.status_shown = False
            self.window.load_url(f"http://127.0.0.1:{self.port}/")

    def toggle_phone(self):
        self.phone = not self.phone
        self.state["Phone"] = self.phone
        save_state(self.state)
        self.restart("Restarting Kairokee " + ("for phones on the same Wi-Fi..." if self.phone else "for this computer only..."))

    def repair(self):
        """Check the graphics and (Windows) get PyTorch again, then restart."""
        self.stop_server()
        if self.state.get("TorchDir"):
            shutil.rmtree(self.state["TorchDir"], ignore_errors=True)
        self.state = {k: v for k, v in self.state.items() if k in ("Phone", "LastYtdlpCheck")}
        save_state(self.state)
        self.run()

    def open_browser(self):
        open_thing(f"http://localhost:{self.port}/")

    def open_songs(self):
        open_thing(str(DATA / "output"))

    def open_logs(self):
        open_thing(str(LOGS))

    def quit(self):
        self.stop_server()
        if self.prefetch and self.prefetch.poll() is None:
            self.prefetch.terminate()     # it continues where it stopped next time


class Api:
    """Called by the page (window.pywebview.api)."""

    def __init__(self, k):
        self._k = k

    def fullscreen(self, on):
        w = self._k.window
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
        MenuSeparator(),
        MenuAction("Repair (check the graphics again" + (", get PyTorch again)" if IS_WIN else ")"), k.repair),
    ])]


def message(text):
    if IS_WIN:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, "Kairokee", 0x40)
    else:
        subprocess.run(["osascript", "-e", f'display dialog {json.dumps(text)} buttons {{"Quit Kairokee"}} '
                        'default button 1 with title "Kairokee"'])


def without_window(k):
    """No window (pywebview could not start, e.g. no WebView2 on an old Windows): use the browser."""
    k.run()
    if k.ok:
        k.open_browser()
        message("Kairokee is running in your browser. Close this message to quit Kairokee.")
    k.quit()


def main():
    start_log()
    log(f"Kairokee {kk.APP_VERSION} app, Python {platform.python_version()}, {sys.executable}, data {HOME}")
    if IS_WIN:
        try:   # the taskbar shows Kairokee (with its icon), not Python
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Kairokee.App")
        except Exception:
            pass
    k = Kairokee()
    try:
        import webview
    except Exception as e:
        log(f"no window ({e}); using the browser")
        if CHECK:
            sys.exit(1)
        return without_window(k)
    kw = dict(width=1280, height=860, min_size=(720, 560), js_api=Api(k), text_select=True)
    menu = make_menu(k)
    create_params = inspect.signature(webview.create_window).parameters
    start_params = inspect.signature(webview.start).parameters
    if menu and "menu" in create_params:
        kw["menu"] = menu
    kw = {a: b for a, b in kw.items() if a in create_params}
    k.window = webview.create_window("Kairokee", html=status_page("Starting..."), **kw)
    k.status_shown = True
    k.window.events.closed += k.quit
    skw = dict(private_mode=False, storage_path=str(HOME / "window"))   # keep the page's settings
    if menu and "menu" in start_params and "menu" not in kw:
        skw["menu"] = menu
    skw = {a: b for a, b in skw.items() if a in start_params}
    try:
        webview.start(k.run, **skw)
    except Exception as e:
        log(f"the window could not start ({type(e).__name__}: {e}); using the browser")
        if CHECK:
            sys.exit(1)
        k.window = None
        return without_window(k)
    k.quit()
    if CHECK:
        log("CHECK " + ("ok" if k.ok and k.window_ok else "FAILED"))
        sys.exit(0 if k.ok and k.window_ok else 1)


if __name__ == "__main__":
    main()
