"""
Show what "Fix timing with AI" does to a song, line by line (the same work as the player's button).

    python tools/test_retime.py "<song folder>"            # only show, change nothing
    python tools/test_retime.py "<song folder>" --apply    # show and save (like the button)
    python tools/test_retime.py "<song folder>" --lang ar  # force the language (ar / en / fr)

<song folder> is a full path, or just the folder name of a song in your Kairokee data folder.
The first run listens to the vocals with Whisper (slow); the transcript is saved in the song folder,
so the next runs take a few seconds.
"""
import argparse
import os
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
os.environ.setdefault("KAIROKEE_DATA", str(Path(os.environ.get("LOCALAPPDATA", "")) / "Kairokee" / "data"))

import kairokee as kk  # noqa: E402
import lyrics_align as la  # noqa: E402
import lyrics_retime as rt  # noqa: E402


def mmss(t):
    return f"{int(t // 60):02d}:{t % 60:05.2f}"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    ap.add_argument("--lang", choices=["ar", "en", "fr"])
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()

    folder = Path(a.folder) if Path(a.folder).is_dir() else kk.OUT / a.folder
    if not (folder / "lyrics.lrc").exists():
        sys.exit(f"No lyrics.lrc in {folder}")
    if a.apply:
        res = kk.fix_timing_with_whisper(folder, a.lang, print)
    else:
        lrc = (folder / "lyrics.lrc").read_text(encoding="utf-8")
        lang = a.lang or rt.detect_language(lrc)
        audio = la.vocals_file(folder)
        if not audio:
            sys.exit("No vocals track in this folder.")
        data = kk.get_transcript(folder, audio, lang, print)
        res = rt.retime(lrc, data["words"])
        print(f"language: {lang}   heard words: {len(data['words'])}   Whisper model: {data.get('model')}")

    print(f"\n{'old':>9} {'new':>9} {'moved':>7} {'match':>6}  line")
    for x in res["lines"]:
        pct = f"{100 * x['matched'] / x['words']:.0f}%" if x["words"] else "  -"
        mark = "*" if x["placed"] else " "
        print(f"{mmss(x['old'])} {mmss(x['new'])} {x['new'] - x['old']:+7.2f} {pct:>5}{mark}  {x['text'][:70]}")
    print(f"\n* = placed by what Whisper heard; others are placed between their neighbours.")
    print(f"lines placed: {res['share']:.0%} (need {rt.SONG_MIN_SHARE:.0%})  compared by: {res['method']}  -> "
          f"{'ACCEPTED' if res['accepted'] else 'REJECTED (old timing kept)'}{'' if a.apply else '   (nothing saved: add --apply)'}")


if __name__ == "__main__":
    main()
