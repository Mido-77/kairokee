"""Kairokee setup: download the AI models in the background while the rest of the setup runs (mostly
while PyTorch is installing), so the first song does not stop to wait for them.

Started by the launchers (launch.ps1 / launch.sh) with a small separate Python environment that only has
huggingface_hub, so it never touches the main environment while that one is being installed.
Each model is put exactly where the app looks for it, so the app then finds it and downloads nothing:

  Demucs (voice separation, ~80 MB)   <models>/torch/hub/checkpoints/   (like torch.hub)
  Whisper (writing lyrics)            <models>/whisper or whisper-mlx   (Hugging Face cache, like the app)
  ad-lib splitter (~900 MB, optional) <models>/                         (like audio-separator)

Downloads continue where they stopped if the connection breaks, and every file is checked (SHA-256).
If a mirror is given (setup/mirror.txt), it is tried first for the files that are not on Hugging Face.
Never stops the setup: if something fails here, the app downloads that model itself when it needs it.

    python prefetch.py --models DIR [--demucs] [--whisper medium --whisper-kind faster|mlx] [--adlib] [--mirror URL]
"""
import argparse
import hashlib
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# (file name, sha256, original addresses). Kept the same as what the app's libraries download:
#  Demucs: demucs/remote/files.txt (torch.hub checks that the sha256 starts with the 8726e21a in the name)
#  ad-lib: audio_separator/model-checksums.json; the address is audio-separator's own mirror of the model
DEMUCS = ("955717e8-8726e21a.th", "8726e21a993978c7ba086d3872e7608d7d5bfca646ca4aca459ffda844faa8b4",
          ["https://dl.fbaipublicfiles.com/demucs/hybrid_transformer/955717e8-8726e21a.th"])
AS_MIRROR = "https://github.com/nomadkaraoke/python-audio-separator/releases/download/model-configs"
ADLIB = [
    ("mel_band_roformer_karaoke_gabox_v2.ckpt", "ec34be50327aeaf1a996c27977f5c30d1ac80c0076d69683d3e5184c31ea29d3",
     [f"{AS_MIRROR}/mel_band_roformer_karaoke_gabox_v2.ckpt"]),
    ("config_mel_band_roformer_karaoke_gabox.yaml", "16b726891076fd0bebab9ce038240b51afb22b04eac6026a7f0356178dcb65b7",
     [f"{AS_MIRROR}/config_mel_band_roformer_karaoke_gabox.yaml"]),
]
# Same repositories and files as faster-whisper's download_model() and the app's MLX_REPOS
FASTER_REPOS = {"small": "Systran/faster-whisper-small", "medium": "Systran/faster-whisper-medium",
                "large-v3": "Systran/faster-whisper-large-v3"}
FASTER_FILES = ["config.json", "preprocessor_config.json", "model.bin", "tokenizer.json", "vocabulary.*"]
MLX_REPOS = {"small": "mlx-community/whisper-small-mlx", "medium": "mlx-community/whisper-medium-mlx",
             "large-v3": "mlx-community/whisper-large-v3-mlx"}


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fetch(url, part):
    """Download url into part, continuing a broken earlier download. Raises on failure."""
    have = part.stat().st_size if part.exists() else 0
    req = urllib.request.Request(url, headers={"User-Agent": "Kairokee-setup"})
    if have:
        req.add_header("Range", f"bytes={have}-")
    with urllib.request.urlopen(req, timeout=60) as r:
        if have and r.status != 206:      # the server does not continue downloads: start again
            have = 0
        with open(part, "ab" if have else "wb") as f:
            while True:
                block = r.read(1 << 20)
                if not block:
                    break
                f.write(block)
                os.utime(part)            # the app sees a growing .part and waits for it


def get_file(name, sha, urls, folder, mirror):
    dest = folder / name
    if dest.exists() and dest.stat().st_size > 0:
        log(f"{name}: already there")
        return True
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / (name + ".part")
    if mirror:
        urls = [f"{mirror}/{urllib.parse.quote(name)}"] + urls
    for url in urls:
        for attempt in range(1, 5):
            size_before = part.stat().st_size if part.exists() else 0
            try:
                log(f"{name}: downloading from {urllib.parse.urlparse(url).hostname} (try {attempt})")
                fetch(url, part)
                if sha256(part) == sha:
                    part.replace(dest)
                    log(f"{name}: done")
                    return True
                log(f"{name}: the download was damaged (checksum does not match), starting again")
                part.unlink()
            except Exception as e:
                log(f"{name}: {e}")
                if part.exists() and sha256(part) == sha:   # it was complete already (server says 416)
                    part.replace(dest)
                    log(f"{name}: done")
                    return True
                if part.exists() and part.stat().st_size <= size_before:
                    part.unlink()         # no progress at all: do not keep continuing a bad file
                if isinstance(e, urllib.error.HTTPError) and e.code in (403, 404):
                    break                 # not on this server: try the next one
                time.sleep(3)
    log(f"{name}: could not download it now; the app will download it when it is needed")
    return False


def find_wheel(index, pkg, version, py_tag="cp311", platform="win_amd64"):
    """(file name, sha256, address) of one PyTorch file on a PyTorch package index, for example
    find_wheel("https://download.pytorch.org/whl/cu126", "torch", "2.14.1"). The checksum is the index's own."""
    import re

    page_url = f"{index.rstrip('/')}/{pkg}/"
    req = urllib.request.Request(page_url, headers={"User-Agent": "Kairokee-setup"})
    page = urllib.request.urlopen(req, timeout=60).read().decode()
    m = re.search(r'href="([^"#]*?/?(' + re.escape(pkg) + "-" + re.escape(version) + r"(?:%2B[A-Za-z0-9.]+)?-"
                  + py_tag + "-" + py_tag + "-" + platform + r'\.whl))#sha256=([0-9a-f]{64})"', page)
    if not m:
        raise RuntimeError(f"{pkg} {version} is not on {page_url}")
    return urllib.parse.unquote(m.group(2)), m.group(3), urllib.parse.urljoin(page_url, m.group(1))


def get_whisper(models, size, kind):
    try:
        from huggingface_hub import snapshot_download
    except ImportError as e:
        log(f"Whisper: huggingface_hub is missing ({e}); the app will download the model when it is needed")
        return False
    if kind == "mlx":
        repo, cache, patterns = MLX_REPOS.get(size, MLX_REPOS["medium"]), models / "whisper-mlx", None
    else:
        repo, cache, patterns = FASTER_REPOS.get(size, FASTER_REPOS["medium"]), models / "whisper", FASTER_FILES
    for attempt in range(1, 5):
        try:
            log(f"Whisper {size}: downloading {repo} (try {attempt})")
            snapshot_download(repo, cache_dir=str(cache), allow_patterns=patterns)
            log(f"Whisper {size}: done")
            return True
        except Exception as e:
            log(f"Whisper {size}: {e}")
            time.sleep(5)
    log("Whisper: could not download it now; the app will download it when it is needed")
    return False


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--models", required=True)
    p.add_argument("--demucs", action="store_true")
    p.add_argument("--whisper", default="")
    p.add_argument("--whisper-kind", default="faster", choices=["faster", "mlx"])
    p.add_argument("--adlib", action="store_true")
    p.add_argument("--mirror", default="")
    a = p.parse_args()
    models = Path(a.models)
    mirror = a.mirror.strip().rstrip("/")
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    ok = True
    # in the order the app needs them: the voice model for the first song, then lyrics, then ad-libs
    if a.demucs:
        name, sha, urls = DEMUCS
        ok &= get_file(name, sha, urls, models / "torch" / "hub" / "checkpoints", mirror)
    if a.whisper:
        ok &= get_whisper(models, a.whisper, a.whisper_kind)
    if a.adlib:
        for name, sha, urls in ADLIB:
            ok &= get_file(name, sha, urls, models, mirror)
    log("all models are ready" if ok else "finished (some models will be downloaded by the app later)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
