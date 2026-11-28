"""
Fix lyrics timing line by line with Whisper, WITHOUT changing a single word.

Whisper listens to the vocals and says which words it hears and when. Its words are often wrong (above all
in Arabic), but its TIMES are good. So:

  1. lyrics words and heard words -> simple comparable tokens (no accents, no Arabic diacritics,
     one spelling for alef forms...; Arabizi "3arabi" and Arabic script both -> a rough Latin skeleton)
  2. line the two word lists up in order (dynamic programming, fuzzy word match)
  3. every lyrics line with enough matched words starts at its first matched word; the other lines are
     placed in between their neighbours
  4. only if enough of the song matched, the new times are used. The words always stay the lyrics' words.
"""
import re
import unicodedata

# --------------------------------------------------------------------------- tuning (change freely)
WORD_MATCH = 0.70            # two words "match" when their similarity (0..1, normalized Levenshtein) is at least this
LINE_MIN_SHARE = 0.40        # a line is placed by Whisper when at least this share of its words matched ...
LINE_MIN_WORDS = 2           # ... or at least this many of its words matched
SONG_MIN_SHARE = 0.50        # the new timing is used only when at least this share of the lines were placed
GAP = -0.4                   # alignment score of skipping a word (Whisper missed it, or heard an extra one)
MISMATCH = -0.9              # alignment score of pairing two words that do not match
SECONDS_PER_WORD = 0.30      # used to step back from the first matched word to the line's first word
MIN_LINE_GAP = 0.05          # a line always starts at least this long after the previous one
SECONDS_PER_CHAR = 0.09      # words without a heard time: about this long per letter (spread within the line)
LINE_TAIL_S = 0.6            # ... plus this, for a line's last word; never past the next line
MAX_DRIFT_S = 30.0           # a heard word more than this far from the line's old time is never matched to it
NEIGHBOURS = 3               # a placed line must agree with the median move of its 3 placed neighbours before
AGREE_S = 1.5                # ... or after it, within this many seconds (repeated choruses can match the wrong
                             #     repeat; such a line disagrees with both sides and is dropped)

# --------------------------------------------------------------------------- language of the lyrics
ARABIC = re.compile(r"[؀-ۿ]")
FRENCH_CHARS = re.compile(r"[àâçéèêëîïôûùüÿœæ]", re.I)
FRENCH_WORDS = {"je", "tu", "il", "elle", "nous", "vous", "les", "des", "une", "est", "pas", "que", "qui",
                "mon", "ma", "mes", "ton", "ta", "tes", "le", "la", "et", "dans", "pour", "avec", "moi",
                "toi", "c'est", "j'ai", "suis", "sur", "comme", "plus", "tout", "rien", "jamais", "quand"}
ENGLISH_WORDS = {"the", "you", "and", "i", "me", "my", "your", "is", "it", "to", "of", "in", "that", "love",
                 "on", "with", "for", "be", "this", "baby", "oh", "know", "don't", "i'm", "can", "all"}
ARABIZI_WORDS = {"ana", "enta", "inta", "enti", "inti", "ya", "habibi", "habibty", "mesh", "msh", "mish",
                 "law", "keda", "kda", "eh", "ehna", "e7na", "howa", "heya", "w", "el", "fe", "fi", "men",
                 "leh", "bas", "ma3", "3ala", "3la", "elly", "illi", "lessa", "kol", "kul", "wala", "walla",
                 "ba2a", "khalas", "5alas", "albi", "2albi", "galbi", "ahla", "yalla", "sa7", "zay", "zy"}


def detect_language(text):
    """'ar', 'fr' or 'en' for lyrics. Arabizi (Arabic in Latin letters) counts as Arabic: Whisper then
    writes Arabic script, which is compared through the Latin skeleton."""
    text = re.sub(r"[\[<]\d+:\d+(?:\.\d+)?[\]>]", " ", text or "")
    if len(ARABIC.findall(text)) > 20:
        return "ar"
    words = re.findall(r"[a-zà-ÿœ0-9']+", text.lower())
    if not words:
        return "ar" if ARABIC.search(text) else None
    n = len(words)
    arabizi = sum(1 for w in words if w in ARABIZI_WORDS or re.search(r"[a-z][2375689]|[2375689][a-z]", w))
    french = sum(1 for w in words if w in FRENCH_WORDS) + 3 * len(FRENCH_CHARS.findall(text))
    english = sum(1 for w in words if w in ENGLISH_WORDS)
    if arabizi >= 0.12 * n and arabizi > english:
        return "ar"
    return "fr" if french > english else "en"


def is_arabizi(text):
    return detect_language(text) == "ar" and not ARABIC.search(text or "")


# --------------------------------------------------------------------------- word normalization
AR_MARKS = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭـ]")   # tashkeel, Quranic marks, tatweel
AR_FOLD = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي",
                         "ک": "ك", "ی": "ي", "گ": "ك"})


def norm_word(w):
    """One word -> comparable form: lower case, no punctuation, no accents (é -> e);
    Arabic without diacritics / tatweel and with one spelling for alef, ya, ta marbuta, hamza seats."""
    w = AR_MARKS.sub("", w.lower()).translate(AR_FOLD)
    w = "".join(c for c in unicodedata.normalize("NFKD", w) if not unicodedata.combining(c))
    return re.sub(r"[^\w]", "", w).replace("_", "")


def strip_ar_prefix(w):
    """'والحب' and 'الحب' and 'حب' compare alike: the joined 'و' (and) and 'ال' (the) are dropped."""
    if len(w) > 3 and w.startswith("و") and ARABIC.match(w):
        w = w[1:]
    if len(w) > 3 and w.startswith("ال"):
        w = w[2:]
    return w


# Arabic letter -> Latin, the way Egyptian/Levantine Arabizi writes it. Vowel letters (ا و ي) become vowels,
# which the skeleton drops anyway. Edit freely.
AR_TO_LATIN = {
    "ا": "a", "أ": "a", "إ": "e", "آ": "a", "ٱ": "a", "ء": "2", "ؤ": "2", "ئ": "2",
    "ب": "b", "ت": "t", "ث": "t", "ج": "g", "ح": "7", "خ": "5", "د": "d", "ذ": "d", "ر": "r", "ز": "z",
    "س": "s", "ش": "$", "ص": "s", "ض": "d", "ط": "t", "ظ": "z", "ع": "3", "غ": "8", "ف": "f", "ق": "2",
    "ك": "k", "ل": "l", "م": "m", "ن": "n", "ه": "h", "ة": "", "و": "w", "ي": "y", "ى": "a",
}
# Latin spellings (Arabizi) -> the same symbols as above. Longest first. Edit freely.
LATIN_TO_SKEL = [("kh", "5"), ("gh", "8"), ("sh", "$"), ("ch", "$"), ("th", "t"), ("dh", "d"),
                 ("ou", "w"), ("oo", "w"), ("ee", "y"), ("q", "2"), ("j", "g"), ("x", "ks"), ("c", "k"),
                 ("9", "2"), ("6", "t"), ("v", "f"), ("p", "b"), ("'", "")]
SKEL_DROP = set("aeiouyw")    # vowels (and the long-vowel letters و ي) are left out of the skeleton


def skeleton(w):
    """Rough consonant skeleton shared by Arabic script and Arabizi: 'حبيبي' and '7abibi' -> '7bb'."""
    w = AR_MARKS.sub("", w.lower())
    if ARABIC.search(w):
        w = "".join(("" if k == 0 and c in "ءأإآ" else AR_TO_LATIN.get(c, "")) for k, c in enumerate(w))
    else:
        w = "".join(c for c in unicodedata.normalize("NFKD", w) if not unicodedata.combining(c))
        for a, b in LATIN_TO_SKEL:
            w = w.replace(a, b)
    w = re.sub(r"[^a-z0-9$]", "", w)
    w = "".join(c for c in w if c not in SKEL_DROP)
    return re.sub(r"(.)\1+", r"\1", w)        # doubled letters once (shadda, "habibbi")


def skeleton_key(w):
    s = skeleton(w)
    if len(s) > 2 and s.startswith("l") and (w.lower().startswith(("el", "al", "il")) or w.startswith("ال")):
        s = s[1:]                              # the article: "el 7ob" ~ "الحب" ~ "حب"
    return s


# --------------------------------------------------------------------------- similarity
try:
    from rapidfuzz.distance import Levenshtein as _lev

    def similarity(a, b):
        if not a or not b:
            return 0.0
        return _lev.normalized_similarity(a, b)
except Exception:    # rapidfuzz is normally installed with the other parts; this is the slow spare
    def similarity(a, b):
        if not a or not b:
            return 0.0
        if a == b:
            return 1.0
        prev = list(range(len(b) + 1))
        for i, ca in enumerate(a, 1):
            cur = [i]
            for j, cb in enumerate(b, 1):
                cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
            prev = cur
        return 1.0 - prev[-1] / max(len(a), len(b))


# --------------------------------------------------------------------------- LRC in and out
LINE_RE = re.compile(r"^\s*((?:\[\d+:\d+(?:\.\d+)?\])+)(.*)$")
STAMP_RE = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
WORD_STAMP = re.compile(r"<(\d+):(\d+(?:\.\d+)?)>")


def parse_lrc(text):
    """[{t, raw_text, words}] sorted by time. A line with several times (a repeated chorus written once)
    becomes one line per time. Other lines of the file (tags like [ar:...]) are kept in `extra`."""
    lines, extra = [], []
    for raw in (text or "").splitlines():
        m = LINE_RE.match(raw)
        if not m:
            if raw.strip():
                extra.append(raw)
            continue
        body = m.group(2)
        words = WORD_STAMP.sub("", body).split()
        for st in STAMP_RE.findall(m.group(1)):
            lines.append({"t": int(st[0]) * 60 + float(st[1]), "body": body, "words": words})
    lines.sort(key=lambda x: x["t"])
    return lines, extra


def _stamp(t):
    cs = int(round(max(0.0, t) * 100))
    return f"{cs // 6000:02d}:{(cs % 6000) / 100:05.2f}"


def write_lrc(lines, extra):
    """Enhanced LRC: [mm:ss.xx] <mm:ss.xx>word <mm:ss.xx>word ... The words are the lyrics' own words;
    lines without words (breaks) stay plain."""
    out = list(extra)
    for ln in lines:
        if ln.get("wt") and len(ln["wt"]) == len(ln["words"]):
            body = " " + " ".join(f"<{_stamp(t)}>{w}" for t, w in zip(ln["wt"], ln["words"]))
        else:
            body = ln["body"]
            if "delta" in ln and WORD_STAMP.search(body):   # word times (if any) move with their line
                body = WORD_STAMP.sub(lambda m: "<" + _stamp(int(m.group(1)) * 60 + float(m.group(2)) + ln["delta"]) + ">", body)
        out.append(f"[{_stamp(ln['new'])}]{body}")
    return "\n".join(out) + "\n"


def word_times(words, start, next_start, anchors, end=None):
    """Start time of every word of a line. anchors: {word index: heard time} for the matched words.
    The others are spread by their number of letters between the anchors (and the line's start / end)."""
    n = len(words)
    if not n:
        return []
    lens = [len(w) + 1 for w in words]
    if end is None:
        end = start + SECONDS_PER_CHAR * sum(lens) + LINE_TAIL_S
    end = max(start + 0.1 * n, min(end, next_start - 0.05))
    # anchors that go forward in time and stay inside the line
    pts, last = [(0, start)], start
    for k in sorted(anchors):
        t = anchors[k]
        if k > 0 and last + 0.04 * (k - pts[-1][0]) < t < end:
            pts.append((k, t))
            last = t
    pts.append((n, end))
    out = []
    for (k0, t0), (k1, t1) in zip(pts, pts[1:]):
        total = sum(lens[k0:k1]) or 1
        acc = 0
        for k in range(k0, k1):
            out.append(round(t0 + (t1 - t0) * acc / total, 2))
            acc += lens[k]
    return out


# --------------------------------------------------------------------------- alignment
def make_key(w, arabic_skeleton):
    """Comparable form of a word: (normal spelling, consonant skeleton or "")."""
    n = strip_ar_prefix(norm_word(w))
    return (n, skeleton(n) if arabic_skeleton and ARABIC.search(n) else "")


def join_keys(a, b):
    return (a[0] + b[0], a[1] + b[1] if a[1] and b[1] else "")


def key_similarity(a, b):
    """Spelling similarity; for Arabic also the consonant skeleton (Egyptian spellings vary a lot)."""
    s = similarity(a[0], b[0])
    if a[1] and b[1] and min(len(a[1]), len(b[1])) >= 3:
        s = max(s, similarity(a[1], b[1]))
    return s


def align(lyr_keys, heard_keys, lyr_times=None, heard_times=None):
    """In-order alignment of two token lists (Needleman-Wunsch with free ends). Besides 1 word <-> 1 word,
    1 lyrics word may match 2 heard words joined, and 2 lyrics words may match 1 heard word
    ("ومش دين" / "ومشدين", "gonna" / "gon na"). Returns [(i, j, sim)] for the matched lyrics words."""
    n, m = len(lyr_keys), len(heard_keys)
    sim_cache = {}

    def sim(a, b):
        if not a[0] or not b[0]:
            return 0.0
        k = (a, b)
        if k not in sim_cache:
            sim_cache[k] = key_similarity(a, b)
        return sim_cache[k]

    def pair_score(s):
        return 1.0 + s if s >= WORD_MATCH else None

    def near(i, j):
        return lyr_times is None or abs(heard_times[j] - lyr_times[i]) <= MAX_DRIFT_S
    # score[i][j]: best score for lyr[:i] vs heard[:j]; skipping at the very start costs nothing
    score = [[0.0] * (m + 1) for _ in range(n + 1)]
    move = [[0] * (m + 1) for _ in range(n + 1)]       # 1 diag, 2 up (skip lyric word), 3 left (skip heard word)
    for i in range(1, n + 1):
        score[i][0] = score[i - 1][0] + GAP
        move[i][0] = 2
    for j in range(1, m + 1):
        move[0][j] = 3                                   # heard words before the first lyric: free
    for i in range(1, n + 1):
        a = lyr_keys[i - 1]
        a2 = join_keys(lyr_keys[i - 2], a) if i >= 2 else None
        row, prow, mrow = score[i], score[i - 1], move[i]
        pprow = score[i - 2] if i >= 2 else None
        for j in range(1, m + 1):
            h = heard_keys[j - 1]
            if not near(i - 1, j - 1):                    # too far in time: only skips are possible
                u, l = prow[j] + GAP, row[j - 1] + (GAP if i < n else 0.0)
                row[j], mrow[j] = (u, 2) if u >= l else (l, 3)
                continue
            ps = pair_score(sim(a, h))
            best, mv = prow[j - 1] + (ps if ps is not None else MISMATCH), 1
            u = prow[j] + GAP
            if u > best:
                best, mv = u, 2
            l = row[j - 1] + (GAP if i < n else 0.0)     # heard words after the last lyric: free
            if l > best:
                best, mv = l, 3
            if j >= 2:                                    # 1 lyrics word = 2 heard words
                ps = pair_score(sim(a, join_keys(heard_keys[j - 2], h)))
                if ps is not None and prow[j - 2] + ps + 0.3 > best:
                    best, mv = prow[j - 2] + ps + 0.3, 4
            if a2 is not None:                            # 2 lyrics words = 1 heard word
                ps = pair_score(sim(a2, h))
                if ps is not None and pprow[j - 1] + ps + 0.3 > best:
                    best, mv = pprow[j - 1] + ps + 0.3, 5
            row[j], mrow[j] = best, mv
    pairs = []
    i, j = n, m
    while i > 0 and j > 0:
        mv = move[i][j]
        if mv == 1:
            s = sim(lyr_keys[i - 1], heard_keys[j - 1])
            if s >= WORD_MATCH:
                pairs.append((i - 1, j - 1, s))
            i, j = i - 1, j - 1
        elif mv == 2:
            i -= 1
        elif mv == 3:
            j -= 1
        elif mv == 4:
            pairs.append((i - 1, j - 2, 1.0))
            i, j = i - 1, j - 2
        else:
            pairs.append((i - 1, j - 1, 1.0))
            pairs.append((i - 2, j - 1, 1.0))
            i, j = i - 2, j - 1
    return sorted(pairs)


# --------------------------------------------------------------------------- the whole job
def retime(lrc_text, heard_words):
    """lrc_text + Whisper words [{w, s, e}] -> result dict:
       lrc (new text, or None if not good enough), accepted, share, lines: [{old, new, matched, words, placed}]"""
    lines, extra = parse_lrc(lrc_text)
    all_text = " ".join(" ".join(ln["words"]) for ln in lines)
    cross = not ARABIC.search(all_text) and any(ARABIC.search(w["w"]) for w in heard_words[:200])
    if cross or (ARABIC.search(all_text) and not any(ARABIC.search(w["w"]) for w in heard_words[:200])):
        method = "skeleton"                        # Arabizi lyrics vs Arabic-script Whisper (or the other way)
        key = lambda w: (skeleton_key(w), "")      # noqa: E731
    else:
        method = "words"
        key = lambda w: make_key(w, True)          # noqa: E731

    lyr_keys, lyr_line = [], []
    for li, ln in enumerate(lines):
        for w in ln["words"]:
            lyr_keys.append(key(w))
            lyr_line.append(li)
    heard_keys = [key(w["w"]) for w in heard_words]
    pairs = align(lyr_keys, heard_keys, [lines[li]["t"] for li in lyr_line], [w["s"] for w in heard_words])

    # matched words per line: (word index in line, heard start time)
    first_word_of_line = {}
    for idx, li in enumerate(lyr_line):
        first_word_of_line.setdefault(li, idx)
    matched, heard_end = {}, {}
    for i, j, s in pairs:
        li = lyr_line[i]
        k = i - first_word_of_line[li]
        if matched.get(li) and matched[li][-1][0] == k:
            continue                                   # one lyrics word matched to two heard words: keep the first
        matched.setdefault(li, []).append((k, heard_words[j]["s"]))
        heard_end[(li, k)] = heard_words[j]["e"]

    placed = {}
    for li, ln in enumerate(lines):
        n = len(ln["words"])
        hits = matched.get(li, [])
        if not n or not hits:
            continue
        if len(hits) / n >= LINE_MIN_SHARE or len(hits) >= LINE_MIN_WORDS:
            k, t = hits[0]
            if k and len(hits) >= 2 and hits[-1][0] > k:   # step back to the line's first word
                per = max(0.12, min(0.6, (hits[-1][1] - t) / (hits[-1][0] - k)))
            else:
                per = SECONDS_PER_WORD
            placed[li] = max(0.0, t - k * per)

    # a placed line must move like its placed neighbours on at least one side (else it matched a wrong repeat)
    for _ in range(10):                  # repeat: wrong lines next to each other can vouch for each other
        order = sorted(placed)
        moves = [placed[li] - lines[li]["t"] for li in order]
        keep = {}
        for k, li in enumerate(order):
            sides = [moves[max(0, k - NEIGHBOURS):k], moves[k + 1:k + 1 + NEIGHBOURS]]
            sides = [sorted(x)[len(x) // 2] for x in sides if x]
            if not sides or any(abs(moves[k] - med) <= AGREE_S for med in sides):
                keep[li] = placed[li]
        if len(keep) == len(placed):
            break
        placed = keep

    # keep only placed lines that go forward in time (a backwards one is a bad match)
    good, last = [], -1.0
    for li in sorted(placed):
        if placed[li] > last + MIN_LINE_GAP:
            good.append(li)
            last = placed[li]
    good_set = set(good)

    # every other line (and the empty "break" lines) goes between its placed neighbours
    new = [None] * len(lines)
    for li in good:
        new[li] = placed[li]
    for li in range(len(lines)):
        if new[li] is not None:
            continue
        before = max((g for g in good if g < li), default=None)
        after = min((g for g in good if g > li), default=None)
        old = lines[li]["t"]
        if before is not None and after is not None and lines[after]["t"] > lines[before]["t"]:
            a_old, b_old = lines[before]["t"], lines[after]["t"]
            frac = (old - a_old) / (b_old - a_old)
            new[li] = new[before] + frac * (new[after] - new[before])
        elif before is not None:
            new[li] = old + (new[before] - lines[before]["t"])
        elif after is not None:
            new[li] = old + (new[after] - lines[after]["t"])
        else:
            new[li] = old
    # never before the previous line
    for li in range(1, len(lines)):
        if new[li] < new[li - 1] + (MIN_LINE_GAP if lines[li]["words"] else 0.0):
            new[li] = new[li - 1] + (MIN_LINE_GAP if lines[li]["words"] else 0.0)

    text_lines = [li for li, ln in enumerate(lines) if ln["words"]]
    share = len([li for li in text_lines if li in good_set]) / len(text_lines) if text_lines else 0.0
    report = []
    for li, ln in enumerate(lines):
        ln["new"] = round(new[li], 2)
        ln["delta"] = ln["new"] - ln["t"]
    for li, ln in enumerate(lines):
        nxt = lines[li + 1]["new"] if li + 1 < len(lines) else ln["new"] + 8.0
        if li in good_set:      # this line's matched words are trusted: use the times they were heard
            anchors = dict(matched.get(li, []))
            end = heard_end.get((li, len(ln["words"]) - 1))
        else:                   # placed between neighbours: only spread its words over the line
            anchors, end = {}, None
        ln["wt"] = word_times(ln["words"], ln["new"], nxt, anchors, end)
        report.append({"old": ln["t"], "new": ln["new"], "text": " ".join(ln["words"]),
                       "matched": len(matched.get(li, [])), "words": len(ln["words"]), "placed": li in good_set})
    accepted = share >= SONG_MIN_SHARE
    return {"accepted": accepted, "share": round(share, 3), "lines": report,
            "method": method,
            "lrc": write_lrc(lines, extra) if accepted else None}
