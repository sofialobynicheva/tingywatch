#!/usr/bin/env python3
"""
wiki.py: the offline library, in its own process.

Why a separate process: libzim searches and long-article parsing take 0.5-3 s of CPU.
In a thread of watch.py they hold Python's GIL (only one thread runs Python at a time),
so the screen froze. A separate process has its own interpreter and GIL, and the
Pi Zero 2 W has 4 cores, so the UI keeps drawing while this works.

Protocol: one JSON object per line. watch.py writes requests to our stdin, we answer on
stdout with the same "id". Anything else we print goes to stderr (the journal).
  {"id": 1, "op": "search", "q": "ohms law"} -> {"id": 1, "results": [[title, src, ref], ...], "fixed": "ohm's law"|null}
  {"id": 2, "op": "open", "title": "Ohm's law"} -> {"id": 2, "title": ..., "src": ..., "lines": [...]}
  {"id": 3, "op": "open", "ref": "2:A/Ohm's_law"} -> same as above
  {"id": 4, "op": "sources"} -> {"id": 4, "sources": [[label, file], ...]}
"""
import glob, json, os, re, sys
from collections import OrderedDict
from html.parser import HTMLParser
from texmath import tex_to_text

WIKI_DIR = os.path.expanduser("~/wiki")
TOPICS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wiki_topics.txt")

# Archive order = priority: when two packs have the same title, the first wins.
# Full articles before the lead-sections-only Wikipedia.
PRIORITY = [
    ("wikipedia_en_mathematics", "Math"), ("wikipedia_en_physics", "Physics"),
    ("wikipedia_en_chemistry", "Chemistry"), ("wikipedia_en_medicine", "Medicine"),
    ("wikipedia_en_top_", "Wikipedia"), ("mdwiki", "WikiMed"), ("ifixit", "iFixit"),
    ("wikipedia_en_all", "Wikipedia (short)"),
]

def label_for(fname):
    for prefix, label in PRIORITY:
        if fname.startswith(prefix):
            return label
    return fname.split("_")[0]

def rank(fname):
    return next((i for i, (p, _) in enumerate(PRIORITY) if fname.startswith(p)), len(PRIORITY))

# ---------- HTML -> plain text ----------
class TextOnly(HTMLParser):
    """Turns an article's HTML into plain text: keep paragraphs, drop tables/citations.
    Section headings come out as lines starting with \\x01, which ui.wrap keeps whole."""
    SKIP = {"style", "script", "table", "sup", "figure", "head", "h1", "nav", "footer", "button", "details"}   # h1 = the title, already in the header
    BLOCK = {"p", "li", "h2", "h3", "h4", "br", "div", "dt", "dd"}
    HEAD = {"h2", "h3", "h4"}
    NOISE = {"hatnote", "shortdescription", "dablink", "navbox", "reflist", "mw-references-wrap",
             "toc", "toc-title", "page-sidebar", "sidebar-wiki-toc",          # iFixit: sidebar/contents
             "comments-container", "js-comments", "comment-row", "comment-thread"}   # iFixit: user comments
    def __init__(self):
        super().__init__()
        self.parts, self.skip = [], 0
        self.divs = []               # per open <div>: is it noise we're skipping?
        self.in_head = 0             # inside <h2>-<h4>: no line breaks, or the heading would split
        self.math_pending = False    # inside a formula wrapper that hasn't shown a <math> yet
    def formula(self, tex, block):
        text = tex_to_text(tex)
        self.parts.append(f"\n{text}\n" if block or "\n" in text else text)
    def handle_starttag(self, tag, attrs):
        # Formulas: Wikipedia sends each one as hidden MathML (<math>, whose text
        # is a jumble of tokens) + a fallback <img>. Both carry the TeX source in
        # alttext/alt, so convert that and skip the rest.
        if tag == "math":
            if not self.skip:
                a = dict(attrs)
                self.formula(a.get("alttext", ""), a.get("display") == "block")
            self.math_pending = False
            self.skip += 1               # ignore everything inside <math>
            return
        if tag == "span" and "mwe-math-element" in (dict(attrs).get("class") or ""):
            self.math_pending = True
        if tag == "img" and "mwe-math-fallback" in (dict(attrs).get("class") or ""):
            if self.math_pending and not self.skip:          # image only, no <math>
                a = dict(attrs)
                self.formula(a.get("alt", ""), "block" in a.get("class", ""))
            self.math_pending = False
            return
        step_title = False
        if tag == "div":
            a = dict(attrs)
            names = set((a.get("class") or "").split()) | {a.get("id") or ""}
            noise = bool(self.NOISE & names)
            self.divs.append(noise)
            self.skip += noise
            step_title = "step-title" in names               # iFixit "Step 1": a heading
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK and not self.skip and self.in_head and tag not in self.HEAD:
            self.parts.append(" ")                   # "Step 1" + "Remove screws": same heading line
        elif tag in self.BLOCK and not self.skip:
            self.parts.append("\n")
            if tag in self.HEAD:
                self.in_head += 1
            if tag in self.HEAD or (tag == "div" and step_title):
                self.parts.append("\x01")
            if tag == "li":
                self.parts.append("• ")
    def handle_endtag(self, tag):
        if tag == "math":
            self.skip = max(0, self.skip - 1)
            return
        if tag == "div" and self.divs and self.divs.pop():
            self.skip = max(0, self.skip - 1)
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag in self.HEAD and self.in_head and not self.skip:
            self.in_head -= 1
            self.parts.append("\n")
        elif tag in self.BLOCK and not self.skip and not self.in_head:
            self.parts.append("\n")
    def handle_data(self, data):
        if not self.skip:
            # A newline in HTML text is just whitespace (from how the file is indented);
            # real line breaks come from tags. iFixit's files are indented, so keeping them
            # split "Step 1" off its own heading.
            self.parts.append(data.replace("\n", " ").replace("\r", " "))

INVISIBLE = dict.fromkeys(map(ord, "\u00ad\u200b\u200c\u200d\u2060\ufeff"))  # zero-width chars: fonts draw them as boxes
NAV_LINES = {"Go to step 1 ↓", "Introduction", "Load more comments", "Featured Guide"}
JUNK_HEADINGS = {"References", "External links", "See also", "Notes", "Further reading", "Sources", "Bibliography"}

def html_to_text(html):
    p = TextOnly()
    p.feed(html)
    text = "".join(p.parts).translate(INVISIBLE)
    out = []
    for chunk in text.split("\n"):
        x = " ".join(chunk.split()).replace("\x01 ", "\x01")
        if not x or x == "\x01":
            continue
        if x.startswith("\x01") and x[1:] in JUNK_HEADINGS:
            break                        # the rest is reference lists: nothing to read on a watch
        if x in NAV_LINES or x.startswith("Comments:"):
            continue
        if out and out[-1] == "•":       # a bullet whose text landed in its own block
            out[-1] = x if x.startswith("\x01") else "• " + x     # (a step heading needs no bullet)
            continue
        if out and out[-1].endswith(":") and len(out[-1]) <= 25 and len(x) <= 40 \
                and not out[-1].startswith("\x01") and "=" not in x:    # not "where:" + a formula
            out[-1] += " " + x           # "Time Required:" + "5 - 10 minutes" on one line
            continue
        if out and out[-1] == "Last updated on":
            out[-1] += " " + x
            continue
        out.append(x)
    # drop a heading with nothing under it (e.g. sections that were only a table)
    return "\n".join(x for i, x in enumerate(out)
                     if not (x.startswith("\x01") and (i + 1 == len(out) or out[i + 1].startswith("\x01"))))

# ---------- typo fixing ("did you mean") ----------
_vocab = None                     # word length -> set of known words

def vocab():
    global _vocab
    if _vocab is None:
        words = set()
        for path in ("/usr/share/dict/words", TOPICS_FILE):
            try:
                with open(path) as f:
                    for line in f:
                        words.update(re.findall(r"[a-z0-9]+", line.lower()))
            except FileNotFoundError:
                pass
        _vocab = {}
        for w in words:
            _vocab.setdefault(len(w), set()).add(w)
    return _vocab

def edit_distance(a, b, limit=2):
    """Levenshtein distance by dynamic programming; gives up early past `limit`."""
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1,                 # delete a letter
                           cur[j - 1] + 1,              # insert a letter
                           prev[j - 1] + (ca != cb)))   # swap a letter (free if they match)
        if min(cur) > limit:
            return limit + 1
        prev = cur
    return prev[-1]

def correct_word(w):
    v = vocab()
    if len(w) <= 2 or w in v.get(len(w), ()):
        return w                                    # short, or already a real word
    limit = 1 if len(w) <= 4 else 2
    best, best_d = w, limit + 1
    for n in range(len(w) - limit, len(w) + limit + 1):
        for cand in v.get(n, ()):
            d = edit_distance(w, cand, limit)
            if d < best_d:
                best, best_d = cand, d
                if d == 1:
                    return best                     # can't beat 1 for a non-word
    return best

def correct_query(q):
    return " ".join(correct_word(w) for w in q.split())

# ---------- the library: every .zim in ~/wiki ----------
class Library:
    def __init__(self, folder=WIKI_DIR):
        from libzim.reader import Archive
        self.zims = []                               # [(label, filename, Archive)], by priority
        for path in sorted(glob.glob(os.path.join(folder, "*.zim")), key=lambda p: rank(os.path.basename(p))):
            name = os.path.basename(path)
            try:
                self.zims.append((label_for(name), name, Archive(path)))
            except Exception as e:
                print(f"wiki: can't open {name}: {type(e).__name__}", file=sys.stderr)
        self.searchers = {}                          # archive index -> Searcher (reused)
        self.suggesters = {}                         # archive index -> SuggestionSearcher (titles)
        self.layouts = OrderedDict()                 # (ref, width) -> wrapped lines, newest last

    def search(self, q, n=10):
        """Search every pack and rank all hits together. libzim gives no scores we could
        compare across packs, so: does the title contain the words you typed (most weight),
        where the hit sat in its own pack's list, and how many pages in that pack match at
        all (a pack with thousands of matches is more "about" this than one with three).
        Same title in two packs: the higher-priority pack's copy wins."""
        import math
        from libzim.search import Query, Searcher
        from libzim.suggestion import SuggestionSearcher
        words = [w for w in re.findall(r"[a-z0-9]+", q.lower()) if len(w) > 1]
        qjoined = "".join(re.findall(r"[a-z0-9]+", q.lower()))
        def title_match(title):
            """1 per query word found in the title (prefixes count: "ohms" ~ "ohm"), as a
            share; +1 if the title IS the query (spaces ignored: "snake bite" = "Snakebite");
            a little off for each extra title word ("Snake Bite Love" < "Snakebite")."""
            tw = re.findall(r"[a-z0-9]+", title.lower())
            hit = sum(any(t.startswith(w) or (len(t) > 2 and w.startswith(t)) for t in tw) for w in words)
            if "".join(tw) == qjoined:
                return 2
            extra = max(0, len(tw) - len(words))
            return (hit / len(words) if words else 0) - 0.08 * extra
        scored = []
        for i, (label, _, z) in enumerate(self.zims):
            if not z.has_fulltext_index:
                continue
            try:
                if i not in self.searchers:
                    self.searchers[i] = Searcher(z)
                found = self.searchers[i].search(Query().set_query(q))
                est = found.get_estimated_matches()
                for pos, h in enumerate(found.get_results(0, n)):
                    score = 3 * title_match(h.title) + 0.15 * math.log10(est + 1) - 0.1 * pos
                    scored.append((-score, i, h.title, label, f"{i}:{h.path}"))
                # Title search too: a pack's full-text index can bury a page that's named
                # exactly what you typed (iFixit's ranks tools above "iPhone 8 Battery Replacement").
                if i not in self.suggesters:
                    self.suggesters[i] = SuggestionSearcher(z)
                for pos, path in enumerate(self.suggesters[i].suggest(q).get_results(0, 5)):
                    e = z.get_entry_by_path(path)
                    hops = 0
                    while e.is_redirect and hops < 5:     # "Snake Bite" -> "Snakebite": one hit, real page
                        e, hops = e.get_redirect_entry(), hops + 1
                    title, path = e.title, e.path
                    score = 3 * title_match(title) + 0.15 * math.log10(est + 1) - 0.1 * pos
                    scored.append((-score, i, title, label, f"{i}:{path}"))
            except Exception as e:
                print(f"wiki: search failed in {label}: {type(e).__name__}", file=sys.stderr)
        self.best_title_match = max((title_match(t) for _, _, t, _, _ in scored), default=0)
        out, seen = [], set()
        for _, _, title, label, ref in sorted(scored):
            if title.lower() not in seen:
                seen.add(title.lower())
                out.append((title, label, ref))
        return out[:30]

    def entry(self, ref):
        i, path = ref.split(":", 1)
        return int(i), self.zims[int(i)][2].get_entry_by_path(path)

    def find(self, title):
        """A curated topic: the first pack (by priority) with that exact title, else the best search hit."""
        for i, (_, _, z) in enumerate(self.zims):
            try:
                return i, z.get_entry_by_title(title)
            except KeyError:
                continue
            except Exception:
                continue
        hits = self.search(title, 5)
        hit = next((h for h in hits if h[0].lower() == title.lower()), hits[0] if hits else None)
        return self.entry(hit[2]) if hit else (None, None)

    def article(self, i, entry, width, wrap):
        while entry.is_redirect:          # e.g. "CPR" -> "Cardiopulmonary resuscitation"
            entry = entry.get_redirect_entry()
        key = (i, entry.path, width)
        if key not in self.layouts:       # wrapping a long article takes a while: keep the last few
            html = bytes(entry.get_item().content).decode("utf-8", "replace")
            self.layouts[key] = wrap(html_to_text(html))
            while len(self.layouts) > 8:
                self.layouts.popitem(last=False)
        self.layouts.move_to_end(key)
        return entry.title, self.zims[i][0], self.layouts[key]

def serve():
    """Worker loop: read requests on stdin, answer on stdout."""
    out = sys.stdout
    sys.stdout = sys.stderr                          # stray prints must not break the protocol
    try:
        os.nice(5)                                   # the UI wins when both want the CPU
    except OSError:
        pass
    import ui
    body = ui.font(15)
    wrap = lambda text: ui.wrap(text, body, ui.W - 32)
    lib = Library()
    print("wiki: " + ", ".join(f"{label} ({name})" for label, name, _ in lib.zims), file=sys.stderr)

    def reply(msg):
        out.write(json.dumps(msg) + "\n")
        out.flush()

    reply({"id": 0, "ready": True, "sources": [[l, n] for l, n, _ in lib.zims]})
    for line in sys.stdin:
        try:
            req = json.loads(line)
        except ValueError:
            continue
        rid, op = req.get("id"), req.get("op")
        try:
            if op == "search":
                q = req["q"]
                results = lib.search(q)
                # "Did you mean": only if no title already has every word you typed
                # (a 2nd search costs 2-3 s, and "iphone" isn't in the dictionary).
                fixed = q if lib.best_title_match >= 1 else correct_query(q)
                if fixed != q:                       # likely typo: search the fix too, its hits first
                    better = lib.search(fixed)
                    seen = {r[0].lower() for r in better}
                    results = (better + [r for r in results if r[0].lower() not in seen])[:30]
                reply({"id": rid, "results": results, "fixed": fixed if fixed != q else None})
            elif op == "open":
                i, entry = lib.entry(req["ref"]) if "ref" in req else lib.find(req["title"])
                if entry is None:
                    reply({"id": rid, "error": "Not found"})
                else:
                    title, src, lines = lib.article(i, entry, ui.W - 32, wrap)
                    reply({"id": rid, "title": title, "src": src, "lines": lines})
            elif op == "sources":
                reply({"id": rid, "sources": [[l, n] for l, n, _ in lib.zims]})
        except Exception as e:
            print(f"wiki: {op} failed: {type(e).__name__}: {e}", file=sys.stderr)
            reply({"id": rid, "error": f"{type(e).__name__}"})

if __name__ == "__main__":
    serve()
