"""
Check a song's lyrics timing against its singing (the same check as the player's "Auto-fix timing").

    python tools/test_align.py "<song folder>"                   # only measure, change nothing
    python tools/test_align.py "<song folder>" --audio instrumental.mp3   # try another track (should refuse)
    python tools/test_align.py "<song folder>" --shift-file 3     # TEST: move the lyrics file 3 s later
    python tools/test_align.py "<song folder>" --apply            # measure and fix, like the button

<song folder> is a full path, or just the folder name of a song in your Kairokee data folder.
--shift-file keeps the correct lyrics first in lyrics.original.lrc, so "Restore original lyrics" brings them back.
"""
import argparse
import os
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

import lyrics_align as la  # noqa: E402


def find_folder(arg):
    p = Path(arg)
    if p.is_dir():
        return p
    data = Path(os.environ.get("KAIROKEE_DATA") or Path(os.environ.get("LOCALAPPDATA", "")) / "Kairokee" / "data")
    q = data / "output" / arg
    if q.is_dir():
        return q
    sys.exit(f"Song folder not found: {arg}\n(looked in {data / 'output'})")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    ap.add_argument("--audio", help="track to compare with, e.g. vocals.mp3 or instrumental.mp3 (default: lead, else vocals)")
    ap.add_argument("--shift-file", type=float, metavar="SECONDS", help="TEST ONLY: shift lyrics.lrc by this many seconds")
    ap.add_argument("--apply", action="store_true", help="fix the lyrics file if the answer is clear")
    a = ap.parse_args()

    folder = find_folder(a.folder)
    lrc_path = folder / "lyrics.lrc"
    if not lrc_path.exists():
        sys.exit("This song has no lyrics.lrc")

    if a.shift_file is not None:
        la.backup_original(folder)
        lrc_path.write_text(la.shift_lrc(lrc_path.read_text(encoding="utf-8"), a.shift_file), encoding="utf-8")
        print(f"lyrics.lrc moved by {a.shift_file:+.2f} s (correct copy kept in {la.BACKUP_NAME}).")
        return

    if a.apply:
        t = la.auto_fix_timing(folder)
        print(f"result: {t['status']}  (shift {t.get('shift', 0):+.2f} s, z {t.get('z')}, ratio {t.get('ratio')}, {t.get('reason')})")
        return

    audio = folder / a.audio if a.audio else la.vocals_file(folder)
    if not audio or not audio.exists():
        sys.exit("No vocals track in this folder (use --audio to choose a file).")
    r = la.find_shift(audio, lrc_path.read_text(encoding="utf-8"))
    print(f"song:       {folder.name}")
    print(f"audio:      {audio.name}   lines with text: {r['lines']}")
    print(f"best shift: {r['shift']:+.2f} s   (+ = lyrics should come later)")
    print(f"z-score:    {r['z']}   (need >= {la.MIN_Z})")
    print(f"ratio:      {r['ratio']}   (need >= {la.MIN_RATIO}; runner-up at least {la.FAR_S} s away: "
          f"{r.get('runner_up') if r.get('runner_up') is not None else '-'} s)")
    verdict = "ACCEPTED" if r["accepted"] else "REJECTED"
    if r["accepted"] and abs(r["shift"]) < la.MIN_APPLY_S:
        verdict += f" (smaller than {la.MIN_APPLY_S} s: nothing to change)"
    print(f"verdict:    {verdict} - {r['reason']}")


if __name__ == "__main__":
    main()
