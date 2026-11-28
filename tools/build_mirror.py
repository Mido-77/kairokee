"""
Make (or update) the Kairokee download mirror: one place, on a fast server, with every big file the setup
downloads from servers that are not always fast (PyTorch, ffmpeg, uv, Deno, the voice and ad-lib models).

    python tools/build_mirror.py                       downloads everything into ../kairokee-mirror
    python tools/build_mirror.py --upload USER/kairokee-mirror
                                                       ... and uploads it to that Hugging Face repository
    python tools/build_mirror.py --skip-torch          without the PyTorch files (about 6 GB of the total)

Then put the mirror address in setup/mirror.txt, for example
    https://huggingface.co/USER/kairokee-mirror/resolve/main
and build the release as usual. The launchers try the mirror first and fall back to the original
addresses, and every file is checked against its SHA-256 checksum, so a wrong or missing mirror file
can never break an install: it only makes it slower.

Hugging Face is a good host for this: free for public repositories, no size limit per file (the PyTorch
file for NVIDIA cards is 2.6 GB, over the 2 GB limit of GitHub releases) and fast servers worldwide.
Upload needs `pip install huggingface_hub` and `hf auth login` once.

The file names on the mirror are the names in the original addresses (Mac ffmpeg: see MAC_FFMPEG), the same
names the launchers ask for. Run this again after changing a version in the launchers.
"""
import argparse
import hashlib
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "setup"))
import prefetch  # noqa: E402  (the model files and their checksums)

# The Mac ffmpeg addresses all end in ffmpeg.zip / ffprobe.zip, so the mirror gives them their own names
# (the same names as in setup/launch.sh)
MAC_FFMPEG = {"ffmpeg.zip": "ffmpeg-9.1-macos-arm64.zip", "ffprobe.zip": "ffprobe-9.1-macos-arm64.zip"}


def ps_value(text, name):
    m = re.search(r"^\$" + name + r"\s*=\s*'([^']+)'", text, re.M)
    if not m:
        raise SystemExit(f"[!] ${name} not found in setup/launch.ps1")
    return m.group(1)


def sh_value(text, name):
    m = re.search(r"^" + name + r'="([^"]+)"', text, re.M)
    if not m:
        raise SystemExit(f"[!] {name} not found in setup/launch.sh")
    return m.group(1)


def torch_wheels(ps):
    """(name, sha256, url) of the Windows PyTorch files for every build the launcher can install."""
    py_tag = ps_value(ps, "PyTag")
    indexes = re.findall(r"Index = '([^']+)'", ps) + [ps_value(ps, "CpuIndex")]
    pkgs = [("torch", ps_value(ps, "TorchVersion")), ("torchaudio", ps_value(ps, "TorchAudioVersion")),
            ("torchvision", ps_value(ps, "TorchVisionVersion"))]
    out = []
    for index in indexes:
        for pkg, ver in pkgs:
            page_url = f"{index}/{pkg}/"
            page = urllib.request.urlopen(page_url, timeout=60).read().decode()
            m = re.search(r'href="([^"#]*?/?(' + re.escape(pkg) + "-" + re.escape(ver) + r"(?:%2B[A-Za-z0-9.]+)?-"
                          + py_tag + "-" + py_tag + r'-win_amd64\.whl))#sha256=([0-9a-f]{64})"', page)
            if not m:
                raise SystemExit(f"[!] {pkg} {ver} not found on {page_url}")
            out.append((urllib.parse.unquote(m.group(2)), m.group(3), urllib.parse.urljoin(page_url, m.group(1))))
    return out


def all_files(skip_torch):
    ps = (ROOT / "setup" / "launch.ps1").read_text(encoding="utf-8")
    sh = (ROOT / "setup" / "launch.sh").read_text(encoding="utf-8")
    files = []
    # Windows
    ff_urls = re.search(r"\$FfmpegUrls = @\([^)]*?'([^']+)'", ps, re.S).group(1)
    for url, sha in [(ps_value(ps, "UvUrl"), ps_value(ps, "UvSha")), (ff_urls, ps_value(ps, "FfmpegSha")),
                     (ps_value(ps, "DenoUrl"), ps_value(ps, "DenoSha"))]:
        files.append((url.split("/")[-1], sha, url))
    # Mac
    for url, sha in [(sh_value(sh, "UV_URL"), sh_value(sh, "UV_SHA")), (sh_value(sh, "DENO_URL"), sh_value(sh, "DENO_SHA"))]:
        files.append((url.split("/")[-1], sha, url))
    base = sh_value(sh, "FFMPEG_BASE")
    for orig, sha in [("ffmpeg.zip", sh_value(sh, "FFMPEG_SHA")), ("ffprobe.zip", sh_value(sh, "FFPROBE_SHA"))]:
        if MAC_FFMPEG[orig] not in sh:
            raise SystemExit(f"[!] setup/launch.sh no longer asks the mirror for {MAC_FFMPEG[orig]}: update MAC_FFMPEG")
        files.append((MAC_FFMPEG[orig], sha, f"{base}/{orig}"))
    # AI models (Whisper is not here: it comes from Hugging Face already)
    for name, sha, urls in [prefetch.DEMUCS] + prefetch.ADLIB:
        files.append((name, sha, urls[0]))
    if not skip_torch:
        files += torch_wheels(ps)
    return files


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", default=str(ROOT.parent / "kairokee-mirror"))
    ap.add_argument("--skip-torch", action="store_true")
    ap.add_argument("--upload", metavar="REPO", help="Hugging Face repository to upload to, e.g. USER/kairokee-mirror")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    files = all_files(a.skip_torch)
    for name, sha, url in files:
        dest = out / name
        if dest.exists() and sha256(dest) == sha:
            print(f"  ok        {name}")
            continue
        print(f"  download  {name}  ({urllib.parse.urlparse(url).hostname})")
        prefetch.get_file(name, sha, [url], out, "")
        if not (dest.exists() and sha256(dest) == sha):
            raise SystemExit(f"[!] could not get {name}")
    print(f"\n{len(files)} files in {out}")
    if a.upload:
        from huggingface_hub import HfApi

        api = HfApi()
        api.create_repo(a.upload, repo_type="model", exist_ok=True)
        api.upload_folder(repo_id=a.upload, folder_path=str(out), repo_type="model",
                          allow_patterns=[n for n, _, _ in files], commit_message="Kairokee mirror update")
        print(f"\nUploaded. Put this line in setup/mirror.txt:\n  https://huggingface.co/{a.upload}/resolve/main")
    else:
        print("Upload it with --upload USER/REPO (Hugging Face), or copy the folder to any web server.")


if __name__ == "__main__":
    main()
