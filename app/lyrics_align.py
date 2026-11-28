"""
Lyrics timing: find out whether a whole LRC file is early or late compared with the singing, and fix it.

Online lyrics (LRCLIB) are often timed to a slightly different upload of the song (a longer intro, a
radio edit...). Then EVERY line is off by the same amount. This module finds that amount by itself,
without any AI model:

  1. loudness of the vocals track in short frames -> how strongly the voice "starts" in each frame
  2. try every shift from -30 s to +30 s and add up the voice-start strength at each line's start
     (each frame's strength is replaced by its rank within the song, so a line scores high when its start
     lands on one of the song's strongest voice starts, and a few very loud moments cannot dominate)
  3. accept the best shift only when it clearly stands out (songs repeat, so wrong shifts can look good too)

Everything here is plain numpy + ffmpeg, so it is the same speed with or without a graphics card
(a few seconds per song).
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np

# --------------------------------------------------------------------------- tuning (change freely)
SAMPLE_RATE = 16000          # the vocals are read as mono at this rate (plenty for loudness)
FRAME_S = 0.010              # loudness is measured every 10 ms ...
WINDOW_S = 0.025             # ... over 25 ms of audio
FLOOR_DB = 45.0              # quieter than (loud part of the song - this) counts as silence (no fake rises in the noise)
SMOOTH_FRAMES = 3            # light smoothing of the voice-start curve
MAX_SHIFT_S = 30.0           # shifts tried: -30 s ... +30 s
STEP_S = 0.020               # ... in 20 ms steps
LINE_WINDOW_S = 0.10         # a voice start within +-100 ms of a line's start counts for that line
RANK_POWER = 4               # strength -> (rank in the song, 0..1) ** this. Higher = only the strongest starts count
# Calibrated on 13 real songs (Arabic, English, French): right answers had z 4.9-5.3 and ratio 1.12-1.64;
# instrumental tracks (no voice: must be refused) never went above z 4.0.
MIN_Z = 4.5                  # best shift must be this many standard deviations above the average shift
MIN_RATIO = 1.10             # ... and beat the best shift at least FAR_S away by this ratio. Both are measured
FAR_S = 1.0                  #     ABOVE the typical (median) score, because every shift gets a similar base score
MIN_LINES = 6                # fewer timed lines than this: too little to judge
MIN_APPLY_S = 0.15           # smaller shifts are left alone (the slider is fine for that)
DURATION_CLOSE_S = 3.0       # LRCLIB entries within this many seconds of the track count as "same length"

BACKUP_NAME = "lyrics.original.lrc"
STAMP = re.compile(r"([\[<])(\d+):(\d+(?:\.\d+)?)([\]>])")   # [mm:ss.xx] line times and <mm:ss.xx> word times
LINE_STAMP = re.compile(r"^\s*((?:\[\d+:\d+(?:\.\d+)?\])+)(.*)$")


# --------------------------------------------------------------------------- LRC helpers
def line_starts(lrc_text, with_text_only=True):
    """Start times (seconds) of the lyric lines. Empty lines (instrumental breaks) are skipped by default:
    their times say when a line ENDS, not when the voice starts."""
    out = []
    for raw in (lrc_text or "").splitlines():
        m = LINE_STAMP.match(raw)
        if not m:
            continue
        text = re.sub(r"<\d+:\d+(?:\.\d+)?>", "", m.group(2)).strip()
        if with_text_only and not text:
            continue
        for st in re.findall(r"\[(\d+):(\d+(?:\.\d+)?)\]", m.group(1)):
            out.append(int(st[0]) * 60 + float(st[1]))
    return sorted(out)


def _fmt_stamp(t):
    t = max(0.0, t)
    cs = int(round(t * 100))
    return f"{cs // 6000:02d}:{(cs % 6000) / 100:05.2f}"


def shift_lrc(lrc_text, seconds):
    """Move every time in the file (line times and word times) by `seconds`. Times never go below 0.
    Everything else (words, tags like [ar:...], blank lines) is kept exactly as it was."""
    def repl(m):
        t = int(m.group(2)) * 60 + float(m.group(3)) + seconds
        return f"{m.group(1)}{_fmt_stamp(t)}{m.group(4)}"
    return STAMP.sub(repl, lrc_text)


# --------------------------------------------------------------------------- audio -> voice-start curve
def read_mono(path, sr=SAMPLE_RATE):
    """Any audio file -> mono float32 samples at `sr` (decoded by ffmpeg)."""
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(sr),
                        "-f", "f32le", "-"], capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg could not read {Path(path).name}: {r.stderr.decode(errors='replace')[:300]}")
    return np.frombuffer(r.stdout, dtype=np.float32)


def onset_curve(samples, sr=SAMPLE_RATE):
    """Voice-start strength per frame: how much louder (in dB) each frame is than the one before,
    only the rises, lightly smoothed. Returns (curve, frames_per_second)."""
    hop, win = int(sr * FRAME_S), int(sr * WINDOW_S)
    if len(samples) < win * 4:
        return np.zeros(1), 1 / FRAME_S
    n = 1 + (len(samples) - win) // hop
    # RMS of each frame from a running sum of squares (fast, no big frame matrix)
    csum = np.concatenate([[0.0], np.cumsum(samples.astype(np.float64) ** 2)])
    starts = np.arange(n) * hop
    rms = np.sqrt(np.maximum(csum[starts + win] - csum[starts], 0) / win)
    db = 20 * np.log10(rms + 1e-9)
    loud = np.percentile(db, 95)
    db = np.maximum(db, loud - FLOOR_DB)          # silence and noise are flattened to one floor
    rise = np.maximum(np.diff(db, prepend=db[0]), 0)
    if SMOOTH_FRAMES > 1:
        rise = np.convolve(rise, np.ones(SMOOTH_FRAMES) / SMOOTH_FRAMES, mode="same")
    return rise, 1 / FRAME_S


def _window_max(curve, half):
    """Largest value within +-half frames of every frame."""
    if half <= 0:
        return curve
    padded = np.pad(curve, half)
    return np.lib.stride_tricks.sliding_window_view(padded, 2 * half + 1).max(axis=1)


# --------------------------------------------------------------------------- the search
def score_shifts(curve, fps, starts):
    """Score of every candidate shift = sum over lines of the voice-start strength near (line start + shift).
    Returns (shifts, scores)."""
    near = _window_max(curve, int(round(LINE_WINDOW_S * fps)))
    rank = np.empty(len(near))
    rank[np.argsort(near, kind="stable")] = np.arange(len(near)) / max(len(near) - 1, 1)
    near = rank ** RANK_POWER
    shifts = np.round(np.arange(-MAX_SHIFT_S, MAX_SHIFT_S + STEP_S / 2, STEP_S), 3)
    t = np.asarray(starts)[:, None] + shifts[None, :]              # lines x shifts
    idx = np.round(t * fps).astype(np.int64)
    ok = (idx >= 0) & (idx < len(near))
    vals = np.where(ok, near[np.clip(idx, 0, len(near) - 1)], 0.0)
    return shifts, vals.sum(axis=0)


def find_shift(audio_path, lrc_text):
    """Measure how far off the lyrics are. Returns a dict:
       shift (s, + = lyrics should come later), z, ratio, accepted (bool), reason, lines."""
    starts = line_starts(lrc_text)
    res = {"shift": 0.0, "z": 0.0, "ratio": 0.0, "accepted": False, "lines": len(starts), "reason": ""}
    if len(starts) < MIN_LINES:
        res["reason"] = f"only {len(starts)} timed lines (need {MIN_LINES})"
        return res
    curve, fps = onset_curve(read_mono(audio_path))
    if curve.max() <= 0:
        res["reason"] = "no singing found in the vocals track"
        return res
    shifts, scores = score_shifts(curve, fps, starts)
    b = int(scores.argmax())
    best = float(scores[b])
    std = float(scores.std())
    z = (best - float(scores.mean())) / std if std > 0 else 0.0
    far = np.abs(shifts - shifts[b]) >= FAR_S
    base = float(np.median(scores))
    runner = float(scores[far].max()) if far.any() else base
    ratio = (best - base) / (runner - base) if runner > base else 99.0
    res.update(shift=round(float(shifts[b]), 2), z=round(z, 2), ratio=round(ratio, 3),
               runner_up=round(float(shifts[far][scores[far].argmax()]), 2) if far.any() else None)
    if z < MIN_Z:
        res["reason"] = f"no shift stands out (z {z:.1f} < {MIN_Z})"
    elif ratio < MIN_RATIO:
        res["reason"] = (f"another shift ({res['runner_up']:+.2f} s) scores almost as well "
                         f"(ratio {ratio:.2f} < {MIN_RATIO})")
    else:
        res["accepted"] = True
        res["reason"] = "clear match"
    return res


# --------------------------------------------------------------------------- song folders
def vocals_file(folder):
    """The track to listen to: the lead singer alone when the song was split (clearest voice starts,
    measured better than the whole vocals), else the whole vocals."""
    folder = Path(folder)
    return next((f for f in (folder / "lead.mp3", folder / "vocals.mp3") if f.exists()), None)


def _read_meta(folder):
    try:
        return json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_meta(folder, meta):
    (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def backup_original(folder):
    """Keep the lyrics as they were before the FIRST automatic change (never overwritten later)."""
    folder = Path(folder)
    cur, bak = folder / "lyrics.lrc", folder / BACKUP_NAME
    if cur.exists() and not bak.exists():
        shutil.copyfile(cur, bak)
        meta = _read_meta(folder)
        meta["original_offset"] = meta.get("offset", 0.0)
        _write_meta(folder, meta)


def forget_backup(folder):
    """The lyrics were replaced by other lyrics: the old backup and timing note no longer belong to them."""
    folder = Path(folder)
    (folder / BACKUP_NAME).unlink(missing_ok=True)
    meta = _read_meta(folder)
    meta.pop("timing", None)
    meta.pop("original_offset", None)
    _write_meta(folder, meta)


def auto_fix_timing(folder, log=print):
    """Check the song's lyrics against its vocals and shift them when the answer is clear.
    Saves the result in meta.json["timing"] and returns it:
      {"status": "shifted" | "ok" | "not_verified", "shift": s, "z": ..., "ratio": ..., "reason": ...}"""
    folder = Path(folder)
    lrc_path = folder / "lyrics.lrc"
    audio = vocals_file(folder)
    if not lrc_path.exists():
        return {"status": "not_verified", "reason": "this song has no lyrics"}
    if not audio:
        return {"status": "not_verified", "reason": "this song has no vocals track to compare with"}
    lrc = lrc_path.read_text(encoding="utf-8")
    res = find_shift(audio, lrc)
    log(f"      lyrics timing: best shift {res['shift']:+.2f} s, z {res['z']}, ratio {res['ratio']} "
        f"-> {'accepted' if res['accepted'] else 'rejected'} ({res['reason']})")
    meta = _read_meta(folder)
    previous_total = float((meta.get("timing") or {}).get("total_shift") or 0.0)
    timing = {k: res[k] for k in ("shift", "z", "ratio", "reason", "lines")}
    if not res["accepted"]:
        timing["status"] = "not_verified"
        timing["total_shift"] = previous_total
    elif abs(res["shift"]) < MIN_APPLY_S:
        timing["status"] = "ok"
        timing["total_shift"] = previous_total
    else:
        backup_original(folder)
        lrc_path.write_text(shift_lrc(lrc, res["shift"]), encoding="utf-8")
        meta = _read_meta(folder)          # backup_original may have written it
        timing["status"] = "shifted"
        timing["total_shift"] = round(previous_total + res["shift"], 2)
        # the manual slider was set for the old timing: start again from 0 (Undo brings it back)
        meta["offset"] = 0.0
    meta["timing"] = timing
    _write_meta(folder, meta)
    return timing


def restore_original(folder):
    """Undo every automatic timing change: the lyrics and the slider go back to how they were."""
    folder = Path(folder)
    bak = folder / BACKUP_NAME
    if not bak.exists():
        return False
    shutil.copyfile(bak, folder / "lyrics.lrc")
    bak.unlink()
    meta = _read_meta(folder)
    meta["offset"] = meta.pop("original_offset", meta.get("offset", 0.0))
    meta["timing"] = {"status": "restored"}
    _write_meta(folder, meta)
    return True
