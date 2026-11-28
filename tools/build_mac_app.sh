#!/bin/bash
# Build Kairokee.app and Kairokee-<version>.dmg for Macs with Apple Silicon. Runs on a Mac with the Xcode
# command line tools (GitHub Actions: .github/workflows/mac-app.yml). Takes about 10 minutes.
#
#   bash tools/build_mac_app.sh        ->  dist/Kairokee.app  and  dist/Kairokee-<version>.dmg
#
# Everything the old first-run setup downloaded goes inside the app: Python, all packages, PyTorch, ffmpeg,
# Deno and the voice model (Demucs). Only the lyrics and ad-lib models (about 1.4 GB) are left out; the app
# downloads them in the background the first time it opens (setup/prefetch.py).
# The versions and checksums are read from setup/launch.sh and setup/prefetch.py, so they stay the same.
#
# Signing (optional):
#   SIGN_IDENTITY="Developer ID Application: Name (TEAMID)"   sign for Gatekeeper (default "-": ad-hoc only;
#                                                              macOS then asks users to allow it once)
#   NOTARY_PROFILE=name   also notarize (a profile saved with: xcrun notarytool store-credentials name ...)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DIST="$ROOT/dist"
WORK="$DIST/work"
APPB="$DIST/Kairokee.app"
C="$APPB/Contents"
R="$C/Resources"
SIGN_IDENTITY="${SIGN_IDENTITY:--}"
NOTARY_PROFILE="${NOTARY_PROFILE:-}"

[ "$(uname -s)" = "Darwin" ] && [ "$(uname -m)" = "arm64" ] || { echo "Run this on a Mac with Apple Silicon."; exit 1; }

sh_value() { sed -n "s/^$1=\"\{0,1\}\([^\" ]*\).*/\1/p" "$ROOT/setup/launch.sh" | head -n 1; }
VERSION="$(sed -n 's/^APP_VERSION = "\(.*\)"/\1/p' "$ROOT/app/kairokee.py")"
TORCH="$(sh_value TORCH_VERSION)"; TORCHAUDIO="$(sh_value TORCHAUDIO_VERSION)"; TORCHVISION="$(sh_value TORCHVISION_VERSION)"
UV_URL="$(sh_value UV_URL)"; UV_SHA="$(sh_value UV_SHA)"
DENO_URL="$(sh_value DENO_URL)"; DENO_SHA="$(sh_value DENO_SHA)"
FFMPEG_BASE="$(sh_value FFMPEG_BASE)"; FFMPEG_SHA="$(sh_value FFMPEG_SHA)"; FFPROBE_SHA="$(sh_value FFPROBE_SHA)"
for v in VERSION TORCH TORCHAUDIO TORCHVISION UV_URL UV_SHA DENO_URL DENO_SHA FFMPEG_BASE FFMPEG_SHA FFPROBE_SHA; do
    [ -n "${!v}" ] || { echo "[!] could not read $v"; exit 1; }
done
echo "Kairokee $VERSION - PyTorch $TORCH"

step() { echo; echo "== $1"; }

# download URL to FILE and check its SHA-256
fetch() {
    curl -fL --retry 5 --retry-delay 3 -sS -o "$2" "$1"
    local got
    got="$(shasum -a 256 "$2" | awk '{print $1}')"
    [ "$got" = "$3" ] || { echo "[!] checksum mismatch for $1"; exit 1; }
}

step "Clean"
rm -rf "$DIST"
mkdir -p "$WORK" "$C/MacOS" "$R/bin" "$R/app" "$R/setup" "$R/tools"

step "uv (installer tool, only used for building)"
fetch "$UV_URL" "$WORK/uv.tar.gz" "$UV_SHA"
tar -xzf "$WORK/uv.tar.gz" -C "$WORK"
UV="$(find "$WORK" -type f -name uv | head -n 1)"
export UV_CACHE_DIR="$WORK/uv-cache" UV_PYTHON_PREFERENCE=only-managed UV_HTTP_TIMEOUT=300

step "Python 3.11 (a standalone copy that can live inside the app)"
"$UV" python install 3.11 --install-dir "$WORK/python" --no-bin
PYSRC="$(find "$WORK/python" -maxdepth 1 -type d -name 'cpython-3.11*' | head -n 1)"
[ -n "$PYSRC" ] || { echo "[!] Python was not installed"; exit 1; }
ditto "$PYSRC" "$R/python"
PY="$R/python/bin/python3.11"
find "$R/python/lib" -maxdepth 2 -name EXTERNALLY-MANAGED -delete
"$PY" -c 'import sys; print(sys.version)'

step "PyTorch and the other parts"
"$UV" pip install --python "$PY" --break-system-packages \
    "torch==$TORCH" "torchaudio==$TORCHAUDIO" "torchvision==$TORCHVISION"
"$UV" pip install --python "$PY" --break-system-packages \
    -r "$ROOT/setup/requirements.txt" -c "$ROOT/setup/constraints.txt" pip pywebview
"$UV" pip freeze --python "$PY" > "$R/versions.txt"
grep -iE '^(torch|pywebview|yt-dlp|mlx-whisper)==' "$R/versions.txt"

step "Trim parts the app never uses"
SP="$R/python/lib/python3.11"
rm -rf "$SP/test" "$SP/idlelib" "$SP/tkinter" "$SP/turtledemo" "$SP/ensurepip" "$SP/lib2to3/tests" \
       "$R/python/lib/tcl"* "$R/python/lib/tk"* "$R/python/lib/itcl"* "$R/python/lib/thread"* \
       "$R/python/share" "$R/python/include/python3.11/internal"
find "$R/python" -type d -name __pycache__ -prune -exec rm -rf {} +

step "App files"
cp "$ROOT"/app/*.py "$R/app/"
ditto "$ROOT/app/static" "$R/app/static"
cp "$ROOT/setup/selftest.py" "$ROOT/setup/prefetch.py" "$ROOT/setup/mirror.txt" "$R/setup/"
cp "$ROOT/tools/smoke_test.py" "$R/tools/"        # for the automatic test of the finished app
cp "$ROOT/README.md" "$R/"

step "Precompile (the app never writes .pyc files, so they must be made now)"
"$PY" -m compileall -q -j 0 "$R/python/lib" "$R/app" "$R/setup" "$R/tools" > /dev/null || true

step "ffmpeg, ffprobe, Deno"
fetch "$FFMPEG_BASE/ffmpeg.zip" "$WORK/ffmpeg.zip" "$FFMPEG_SHA"
fetch "$FFMPEG_BASE/ffprobe.zip" "$WORK/ffprobe.zip" "$FFPROBE_SHA"
fetch "$DENO_URL" "$WORK/deno.zip" "$DENO_SHA"
mkdir -p "$WORK/x"
for z in ffmpeg ffprobe deno; do unzip -oq "$WORK/$z.zip" -d "$WORK/x"; done
for b in ffmpeg ffprobe deno; do
    f="$(find "$WORK/x" -type f -name "$b" | head -n 1)"
    [ -n "$f" ] || { echo "[!] $b not found"; exit 1; }
    cp "$f" "$R/bin/$b"; chmod 755 "$R/bin/$b"
done
"$R/bin/ffmpeg" -hide_banner -version | head -n 1

step "The voice model (Demucs)"
mkdir -p "$R/models/torch/hub/checkpoints"
read -r DEMUCS_NAME DEMUCS_SHA DEMUCS_URL < <("$PY" -c "
import sys; sys.path.insert(0, '$ROOT/setup'); import prefetch as p
n, s, u = p.DEMUCS; print(n, s, u[0])")
fetch "$DEMUCS_URL" "$R/models/torch/hub/checkpoints/$DEMUCS_NAME" "$DEMUCS_SHA"

step "Icon"
ICONSET="$WORK/Kairokee.iconset"
mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
    sips -z $s $s "$ROOT/app/static/icon.png" --out "$ICONSET/icon_${s}x${s}.png" > /dev/null
    d=$((s * 2))
    sips -z $d $d "$ROOT/app/static/icon.png" --out "$ICONSET/icon_${s}x${s}@2x.png" > /dev/null
done
iconutil -c icns "$ICONSET" -o "$R/Kairokee.icns"

step "Info.plist and the app's program (mac/stub.c)"
sed "s/@VERSION@/$VERSION/g" "$ROOT/mac/Info.plist" > "$C/Info.plist"
plutil -lint "$C/Info.plist"
PYINC="$R/python/include/python3.11"
LIBPY="$R/python/lib/libpython3.11.dylib"
[ -f "$LIBPY" ] || { echo "[!] $LIBPY is missing"; exit 1; }
clang -O2 -arch arm64 -mmacosx-version-min=14.0 -I"$PYINC" "$ROOT/mac/stub.c" \
    -L"$R/python/lib" -lpython3.11 -Wl,-rpath,@executable_path/../Resources/python/lib -o "$C/MacOS/Kairokee"
# make it find libpython inside the app, whatever name the library was built with
OLD="$(otool -L "$C/MacOS/Kairokee" | awk '/libpython3\.11/ {print $1}' | head -n 1)"
if [ -n "$OLD" ] && [ "$OLD" != "@rpath/libpython3.11.dylib" ]; then
    install_name_tool -change "$OLD" "@rpath/libpython3.11.dylib" "$C/MacOS/Kairokee"
fi
otool -L "$C/MacOS/Kairokee" | sed -n '2,4p'
"$C/MacOS/Kairokee" -c 'import sys, torch, webview; print("inside the app:", sys.executable, sys.prefix, "torch", torch.__version__)'

step "Sign ($SIGN_IDENTITY)"
SIGN_OPTS=(--force --sign "$SIGN_IDENTITY")
if [ "$SIGN_IDENTITY" != "-" ]; then
    SIGN_OPTS+=(--options runtime --timestamp --entitlements "$ROOT/mac/entitlements.plist")
fi
# every program and library inside first, then the app itself
find "$R" -type f \( -name '*.so' -o -name '*.dylib' -o -perm -u+x \) -print0 |
    xargs -0 file | awk -F: '/Mach-O/ {sub(/ \(for architecture .*$/, "", $1); print $1}' | sort -u > "$WORK/macho.txt"
echo "$(wc -l < "$WORK/macho.txt" | tr -d ' ') programs and libraries"
# some libraries also hold an Intel copy, which these Macs never use: keep only the Apple Silicon part
while IFS= read -r f; do
    archs="$(lipo -archs "$f" 2>/dev/null || true)"
    if [ "$archs" != "arm64" ] && echo " $archs " | grep -q " arm64 "; then
        lipo -thin arm64 "$f" -output "$f.thin" && mv -f "$f.thin" "$f"
    fi
done < "$WORK/macho.txt"
while IFS= read -r f; do codesign "${SIGN_OPTS[@]}" "$f" 2>/dev/null || codesign "${SIGN_OPTS[@]}" "$f"; done < "$WORK/macho.txt"
codesign "${SIGN_OPTS[@]}" "$APPB"
codesign --verify --strict --verbose=1 "$APPB"

step "Disk image"
STAGE="$WORK/dmg"
mkdir -p "$STAGE"
ditto "$APPB" "$STAGE/Kairokee.app"
ln -s /Applications "$STAGE/Applications"
DMG="$DIST/Kairokee-$VERSION.dmg"
hdiutil create -volname "Kairokee" -srcfolder "$STAGE" -fs HFS+ -format ULMO -ov "$DMG" > /dev/null
if [ "$SIGN_IDENTITY" != "-" ]; then codesign --force --sign "$SIGN_IDENTITY" --timestamp "$DMG"; fi
if [ -n "$NOTARY_PROFILE" ]; then
    step "Notarize"
    xcrun notarytool submit "$DMG" --keychain-profile "$NOTARY_PROFILE" --wait
    xcrun stapler staple "$DMG"
fi
rm -rf "$WORK"

echo
echo "Done:"
echo "  $APPB  ($(du -sh "$APPB" | cut -f1) on disk)"
echo "  $DMG  ($(du -h "$DMG" | cut -f1) to download)"
