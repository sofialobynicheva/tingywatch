"""
ui.py: everything TingyWatch draws, with no hardware imports ("dot-matrix minimal").

watch.py calls these functions with live data; mockup.py calls the same functions with
made-up data and saves PNGs, so the mockups ARE the real drawing code.

Rules of the look:
- black background, white for main text, gray (#8a8a8a) for secondary text;
- red (#ff3b30) ONLY for things that need you: unread messages, storm warning, low
  battery, a failed self-test check;
- no boxes and no divider lines: spacing separates things;
- the big numbers (clock, compass heading) are a 5x7 dot-matrix font of round dots;
- text is Inter, with DejaVu Sans filling in any character Inter lacks (wiki math);
- icons are Tabler Icons (MIT), from a 9 KB subset in assets/.

Speed: dot-matrix characters and icons become sprites once (cached) and are only
pasted after that, so a frame stays in the ~10-20 ms range.
"""
import math, os, time
from functools import lru_cache
from PIL import Image, ImageDraw, ImageFont

W, H = 320, 240
BG = (0, 0, 0)
WHITE = (242, 242, 242)
GRAY = (138, 138, 138)        # #8a8a8a: secondary text
DARK = (70, 70, 70)           # unselected things, empty battery dots
FAINT = (13, 13, 13)          # unlit dots of the dot-matrix: barely there
RED = (255, 59, 48)           # #ff3b30: only for things that need you

HERE = os.path.dirname(os.path.abspath(__file__))
FONT_ROOT = os.environ.get("TINGY_FONTS", "/usr/share/fonts")    # mockups point this elsewhere
DEJAVU = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
DEJAVU_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
ICON_FONT = os.path.join(HERE, "assets", "tabler-icons-subset.ttf")

# ---------- fonts ----------
@lru_cache(None)
def font(size, weight="Regular"):
    """Inter (Debian package fonts-inter); DejaVu if it isn't installed, so nothing breaks."""
    try:
        return ImageFont.truetype(f"{FONT_ROOT}/opentype/inter/Inter-{weight}.otf", size)
    except OSError:
        return ImageFont.truetype(DEJAVU_BOLD if weight in ("SemiBold", "Bold") else DEJAVU, size)

@lru_cache(None)
def dejavu(size):
    return ImageFont.truetype(DEJAVU, size)

# ---------- text with per-character fallback ----------
_has, _missing_refs = {}, {}
def has_glyph(f, ch):
    """True if font f has its own glyph for ch. A missing character is drawn like a
    character no font has; fonts disagree on which one shows the 'missing' box, so
    compare against several (U+E0FFF alone made bitmap fonts look complete)."""
    key = (f.path, f.size, ch)
    if key not in _has:
        sig = lambda c: (f.getmask(c).size, bytes(f.getmask(c)))
        if (f.path, f.size) not in _missing_refs:
            _missing_refs[(f.path, f.size)] = {sig("\ue000"), sig("\U000E0FFF"), sig("\U0010FFFD")}
        _has[key] = ch.isspace() or sig(ch) not in _missing_refs[(f.path, f.size)]
    return _has[key]

def runs(text, f):
    """Split text into (piece, font) runs: the UI font where it has the glyph, else DejaVu."""
    out, cur, cur_f = [], "", f
    for ch in text:
        g = f if has_glyph(f, ch) else dejavu(f.size)
        if g is not cur_f and cur:
            out.append((cur, cur_f))
            cur = ""
        cur, cur_f = cur + ch, g
    if cur:
        out.append((cur, cur_f))
    return out

def text_width(text, f):
    return sum(r_f.getlength(r) for r, r_f in runs(text, f))

@lru_cache(1024)
def _text_mask(text, f):
    """Text as a grayscale mask, made once per (text, font). Inter is an .otf with CFF
    outlines, which FreeType is slow to rasterize; pasting a cached mask is ~free."""
    w = int(text_width(text, f)) + 2
    h = int(f.size * 1.5)
    m = Image.new("L", (max(1, w), h))
    md = ImageDraw.Draw(m)
    x = 0
    for piece, pf in runs(text, f):
        md.text((x, 0), piece, font=pf, fill=255)
        x += pf.getlength(piece)
    return m

def draw_text(d, xy, text, f, fill):
    """Left-aligned text (y = top) that never shows a box for a missing glyph.
    Draws through the mask cache; d._image is the Image this ImageDraw draws on."""
    if not text:
        return
    m = _text_mask(text, f)
    x, y = int(round(xy[0])), int(round(xy[1]))
    d._image.paste(fill, (x, y, x + m.width, y + m.height), m)

def txt(d, xy, text, size=16, weight="Regular", color=WHITE, anchor="l"):
    """Text at (x, top). anchor l / m / r is horizontal."""
    f = font(size, weight)
    x, y = xy
    if anchor != "l":
        w = text_width(text, f)
        x -= w / 2 if anchor == "m" else w
    draw_text(d, (x, y), text, f, color)

def wrap(text, f, width):
    """Greedy word wrap by pixel width. Lines starting with \\x01 are section headings.
    Each word is measured once and a line's width is the sum of its words + spaces
    (ignoring kerning across the space). Re-measuring the whole growing line for every
    word made long articles take seconds: that's words x line length work."""
    space = f.getlength(" ")
    widths = {}
    lines = []
    for para in text.split("\n"):
        if para.startswith("\x01"):
            lines += ["", para]                      # heading: a gap above, no wrapping
            continue
        line, w = [], 0.0
        for word in para.split():
            ww = widths.get(word)
            if ww is None:
                ww = widths[word] = text_width(word, f)
            if line and w + space + ww > width:
                lines.append(" ".join(line))
                line, w = [word], ww
            else:
                w += (space if line else 0) + ww
                line.append(word)
        lines.append(" ".join(line))
        lines.append("")
    return lines

def fit(text, f, width):
    """Cut text with … so it fits in width pixels."""
    if text_width(text, f) <= width:
        return text
    while text and text_width(text + "…", f) > width:
        text = text[:-1]
    return text + "…"

# ---------- icons (Tabler, cached as sprites) ----------
ICONS = {
    "mail": 0xEAE5, "message": 0xEAEF, "messages": 0xEB6C, "music": 0xEAFC, "compass": 0xEA79,
    "book": 0xEFC5, "battery": 0xEA34, "play": 0xED46, "pause": 0xED45, "next": 0xED4B,
    "prev": 0xED4C, "volume": 0xEB51, "pin": 0xEAE8, "location": 0xECEF, "navigation": 0xF2C8,
    "satellite": 0xEED3, "antenna": 0xF094, "broadcast": 0xF1E9, "wifi": 0xEB52, "wifi_off": 0xECFA,
    "storm": 0xEA74, "alert": 0xEA06, "robot": 0xF00B, "laptop": 0xEB64, "user": 0xEB4D,
    "search": 0xEB1C, "backspace": 0xEA2D, "x": 0xEB55, "enter": 0xEA7C, "space": 0xEC0C,
    "check": 0xEA5E, "clock": 0xEA70, "back": 0xEA19, "chevron": 0xEA61, "power": 0xEB0D,
    "headphones": 0xEABD, "send": 0xEB1E, "map": 0xEAE0,
}

@lru_cache(256)
def _icon_sprite(name, size, color):
    try:
        f = ImageFont.truetype(ICON_FONT, size)
    except OSError:
        return None
    img = Image.new("RGBA", (size + 4, size + 4), color + (0,))
    ImageDraw.Draw(img).text((size / 2 + 2, size / 2 + 2), chr(ICONS[name]), font=f, fill=color + (255,), anchor="mm")
    return img

def icon(img, center, name, size, color):
    """Paste a cached icon sprite centered at `center`."""
    s = _icon_sprite(name, size, color)
    if s is not None:
        img.paste(s, (int(center[0] - s.width / 2), int(center[1] - s.height / 2)), s)

def dot(d, center, r, color):
    x, y = center
    d.ellipse((x - r, y - r, x + r, y + r), fill=color)

# ---------- dot-matrix font: 5x7 characters made of round dots ----------
MATRIX = {
    "0": [" ### ", "#   #", "#   #", "#   #", "#   #", "#   #", " ### "],
    "1": ["  #  ", " ##  ", "  #  ", "  #  ", "  #  ", "  #  ", " ### "],
    "2": [" ### ", "#   #", "    #", "   # ", "  #  ", " #   ", "#####"],
    "3": ["#####", "   # ", "  #  ", "   # ", "    #", "#   #", " ### "],
    "4": ["   # ", "  ## ", " # # ", "#  # ", "#####", "   # ", "   # "],
    "5": ["#####", "#    ", "#### ", "    #", "    #", "#   #", " ### "],
    "6": ["  ## ", " #   ", "#    ", "#### ", "#   #", "#   #", " ### "],
    "7": ["#####", "    #", "   # ", "  #  ", " #   ", " #   ", " #   "],
    "8": [" ### ", "#   #", "#   #", " ### ", "#   #", "#   #", " ### "],
    "9": [" ### ", "#   #", "#   #", " ####", "    #", "   # ", " ##  "],
    ":": [" ", " ", "#", " ", "#", " ", " "],
    "-": ["     ", "     ", "     ", "#####", "     ", "     ", "     "],
    "°": [" # ", "# #", " # ", "   ", "   ", "   ", "   "],
    " ": ["  ", "  ", "  ", "  ", "  ", "  ", "  "],
}

@lru_cache(128)
def _matrix_sprite(ch, pitch, color, off):
    """One character as an RGBA sprite. Dots are drawn at 4x and shrunk with a
    high-quality filter: that's what makes them round and smooth (antialiased)."""
    rows = MATRIX[ch]
    cols = len(rows[0])
    S = 4
    w, h = cols * pitch, 7 * pitch
    big = Image.new("RGBA", (w * S, h * S), (0, 0, 0, 0))
    bd = ImageDraw.Draw(big)
    r = pitch * S * 0.35                              # dot diameter = 70% of the pitch: dots stay separate
    for y, row in enumerate(rows):
        for x, c in enumerate(row):
            cx, cy = (x + 0.5) * pitch * S, (y + 0.5) * pitch * S
            fill = color if c == "#" else off
            if fill:
                bd.ellipse((cx - r, cy - r, cx + r, cy + r), fill=fill + (255,))
    return big.resize((w, h), Image.LANCZOS)

def matrix(img, xy, text, pitch=8, color=WHITE, off=FAINT):
    """Draw text in the dot-matrix font with its top-left at xy. Returns the width."""
    x, y = xy
    for i, ch in enumerate(text):
        s = _matrix_sprite(ch, pitch, color, off)
        img.paste(s, (int(x), int(y)), s)
        x += s.width + (pitch if i < len(text) - 1 else 0)     # one dot of space between characters
    return x - xy[0]

def matrix_width(text, pitch=8):
    return sum(len(MATRIX[c][0]) for c in text) * pitch + pitch * (len(text) - 1)

# ---------- shared pieces ----------
def battery_dots(img, d, right, y, pct):
    """10 small dots + % at the top-right. pct None = no fuel gauge yet ("--")."""
    low = pct is not None and pct < 15
    label = "--" if pct is None else f"{pct:.0f}%"
    f = font(13, "Medium")
    lw = text_width(label, f)
    txt(d, (right - lw, y - 8), label, 13, "Medium", RED if low else GRAY)
    x0 = right - lw - 8 - 10 * 7
    lit = 0 if pct is None else math.ceil(pct / 10)
    for i in range(10):
        dot(d, (x0 + i * 7 + 2, y), 2, (RED if low else WHITE) if i < lit else DARK)

def title(img, d, text, right=None):
    """App title top-left, time (or something else) top-right in gray."""
    txt(d, (16, 12), text, 18, "SemiBold", WHITE)
    txt(d, (W - 16, 15), right if right is not None else time.strftime("%H:%M"), 14, "Medium", GRAY, "r")

def hint(d, text):
    """Button hints at the bottom, in dark gray so they stay out of the way."""
    txt(d, (16, H - 24), text, 12, "Medium", DARK)

# ---------- watch face ----------
def draw_face(img, d, s, now_playing=None, latest=None):
    """now_playing: (song, artist) or None. latest: (sender, text) of the newest unread, or None."""
    battery_dots(img, d, W - 16, 16, s.get("batt"))
    matrix(img, (14, 30), time.strftime("%H:%M"), pitch=9)
    txt(d, (17, 102), time.strftime("%A, %-d %B"), 17, "Medium", GRAY)
    # lower half: two lines with small icons
    y = 146
    if now_playing:
        icon(img, (26, y + 10), "music", 20, WHITE)
        txt(d, (46, y), fit(now_playing[0], font(16, "SemiBold"), W - 62), 16, "SemiBold", WHITE)
        txt(d, (46, y + 21), fit(now_playing[1], font(14), W - 62), 14, "Regular", GRAY)
    else:
        icon(img, (26, y + 10), "music", 20, DARK)
        txt(d, (46, y + 1), "Nothing playing", 16, "Medium", GRAY)
    y = 196
    if s.get("storm"):
        icon(img, (26, y + 10), "storm", 20, RED)
        rate = s.get("trend")
        msg = "Storm likely" + (f" · {rate:+.1f} hPa in 3 h" if rate is not None else "")
        txt(d, (46, y + 1), msg, 16, "SemiBold", RED)
    elif latest:
        icon(img, (26, y + 10), "message", 20, WHITE)
        dot(d, (34, y + 2), 4, RED)
        sender, text = latest
        sw = text_width(sender + ": ", font(16, "SemiBold"))
        txt(d, (46, y + 1), sender + ":", 16, "SemiBold", WHITE)
        txt(d, (46 + sw, y + 1), fit(text, font(16), W - 62 - sw), 16, "Regular", WHITE)
    else:
        icon(img, (26, y + 10), "message", 20, DARK)
        txt(d, (46, y + 1), "No new messages", 16, "Medium", GRAY)

# ---------- app grid ----------
APPS = [("messages", "Messages"), ("music", "Music"), ("compass", "Compass"), ("book", "Wiki")]

def draw_grid(img, d, s, sel):
    for i, (ic, name) in enumerate(APPS):
        r, c = divmod(i, 2)
        cx, cy = 88 + c * 144, 66 + r * 106
        color = WHITE if i == sel else DARK
        icon(img, (cx, cy), ic, 46, color)
        txt(d, (cx, cy + 32), name, 16, "SemiBold" if i == sel else "Medium", color, "m")
        if ic == "messages" and s.get("unread"):
            dot(d, (cx + 24, cy - 20), 5, RED)

# ---------- messages ----------
def draw_conversations(img, d, convos, sel):
    """convos: [(name, last_text, hh:mm, unread, read_only)]"""
    title(img, d, "Messages")
    for i, (name, last, when, unread, ro) in enumerate(convos):
        y = 54 + i * 58
        on = i == sel
        if unread:
            dot(d, (10, y + 10), 4, RED)
        txt(d, (22, y), name, 17, "SemiBold", WHITE if on else GRAY)
        txt(d, (W - 16, y + 2), when, 13, "Medium", GRAY if on else DARK, "r")
        txt(d, (22, y + 23), fit(last, font(14), W - 44), 14, "Regular", GRAY if on else DARK)
    hint(d, "◂ back     MID open")

def draw_thread(img, d, name, msgs, read_only):
    """msgs: [(hh:mm, sender, text)], newest last. 'me' = sent from the watch."""
    title(img, d, name, "read-only" if read_only else None)
    f = font(15)
    y = H - 34
    for hhmm, sender, text in reversed(msgs):
        mine = sender == "me"
        lines = [l for l in wrap(text, f, 250) if l][:3]
        y -= 18 * len(lines) + 20
        if y < 44:
            break
        if mine:
            txt(d, (W - 16, y), f"You · {hhmm}", 12, "Medium", DARK, "r")
            for k, l in enumerate(lines):
                txt(d, (W - 16, y + 16 + 18 * k), l, 15, "Regular", GRAY, "r")
        else:
            txt(d, (16, y), f"{sender} · {hhmm}", 12, "Medium", GRAY)
            for k, l in enumerate(lines):
                txt(d, (16, y + 16 + 18 * k), l, 15, "Regular", WHITE)
        y -= 8
    hint(d, "◂ back     ▴▾ scroll" + ("" if read_only else "     MID reply"))

def draw_reply_picker(img, d, name, replies, sel):
    title(img, d, f"Reply to {name}")
    for i, r in enumerate(replies):
        on = i == sel
        y = 56 + i * 30
        txt(d, (22, y), r, 18 if on else 16, "SemiBold" if on else "Medium", WHITE if on else DARK)
        if on:
            icon(img, (W - 28, y + 11), "send", 18, WHITE)
    hint(d, "◂ cancel     ▴▾ choose     MID send")

# ---------- compass + waypoint ----------
WORDS = ["North", "Northeast", "East", "Southeast", "South", "Southwest", "West", "Northwest"]

def draw_compass(img, d, s, wp_dist=None, wp_brg=None, show_coords=False, calibrating=False, wp_saved=False):
    title(img, d, "Compass")
    hd = s.get("heading")
    if calibrating:
        icon(img, (W // 2, 92), "compass", 44, WHITE)
        txt(d, (W // 2, 128), "Turn the watch slowly", 17, "SemiBold", WHITE, "m")
        txt(d, (W // 2, 150), "in a figure 8", 15, "Medium", GRAY, "m")
        hint(d, "▴ done")
        return
    # heading in the dot-matrix font, direction in words below
    matrix(img, (16, 50), "---" if hd is None else f"{hd:03.0f}°", pitch=6)
    txt(d, (17, 100), "" if hd is None else WORDS[round(hd / 45) % 8], 17, "Medium", GRAY)
    # ring of dots: the top is where you face, N and the saved spot are marked on it
    cx, cy, r = 250, 82, 44
    for k in range(36):
        a = math.radians(k * 10)
        dot(d, (cx + r * math.sin(a), cy - r * math.cos(a)), 1.5, DARK)
    dot(d, (cx, cy - r), 3, WHITE)                                  # you face here
    if hd is not None:
        a = math.radians(-hd)                                       # where north is, relative to you
        txt(d, (cx + (r - 14) * math.sin(a), cy - (r - 14) * math.cos(a) - 8), "N", 13, "SemiBold", GRAY, "m")
        if wp_brg is not None:
            a = math.radians(wp_brg - hd)
            dot(d, (cx + r * math.sin(a), cy - r * math.cos(a)), 6, WHITE)
            icon(img, (cx, cy), "pin", 18, WHITE)
    # details
    y = 140
    if wp_dist is not None and hd is not None:
        rel = (wp_brg - hd + 540) % 360 - 180
        side = "straight ahead" if abs(rel) < 5 else f"{abs(rel):.0f}° to your {'left' if rel < 0 else 'right'}"
        icon(img, (26, y + 10), "pin", 18, WHITE)
        txt(d, (46, y + 1), f"Saved spot  {wp_dist}", 16, "SemiBold", WHITE)
        txt(d, (46, y + 21), side, 14, "Regular", GRAY)
    else:
        icon(img, (26, y + 10), "pin", 18, DARK)
        txt(d, (46, y + 1), "Spot saved, waiting for GPS" if wp_saved else "No saved spot", 16, "Medium", GRAY)
    y = 186
    if not s.get("fix"):
        icon(img, (26, y + 10), "satellite", 18, DARK)
        txt(d, (46, y + 1), "No GPS fix yet", 15, "Medium", GRAY)
    elif show_coords:
        icon(img, (26, y + 10), "location", 18, WHITE)
        txt(d, (46, y + 1), f"{s['lat']:.5f}, {s['lon']:.5f}", 15, "Medium", WHITE)
    else:
        icon(img, (26, y + 10), "satellite", 18, GRAY)
        txt(d, (46, y + 1), f"{s.get('sats', 0)} satellites", 15, "Medium", GRAY)
    hint(d, "◂ back   ▴ calibrate   ▾ save spot   MID coordinates")

# ---------- wiki ----------
def page_dots(d, x, y0, y1, n, start, total):
    """Scroll position as a column of dots: one per screenful, the current one white."""
    pages = max(1, math.ceil(total / n))
    if pages < 2:
        return
    cur = min(pages - 1, round(start / n))
    step = min(10, (y1 - y0) / pages)
    for k in range(pages):
        dot(d, (x, y0 + k * step), 2, WHITE if k == cur else DARK)

def draw_wiki_list(img, d, heading, items, sel, loading=False, empty="Nothing here", loading_text="Loading…"):
    title(img, d, fit(heading, font(18, "SemiBold"), W - 90))
    if loading:
        icon(img, (W // 2, 108), "search", 36, GRAY)
        txt(d, (W // 2, 134), loading_text, 16, "Medium", GRAY, "m")
        return
    if not items:
        txt(d, (W // 2, 104), empty, 16, "Medium", GRAY, "m")
        hint(d, "◂ back")
        return
    n = 6
    start = max(0, min(sel - 2, len(items) - n))
    for i, item in enumerate(items[start:start + n]):
        name, tag = item if isinstance(item, (tuple, list)) else (item, "")
        idx, y = start + i, 50 + i * 28
        on = idx == sel
        f = font(17 if on else 16, "SemiBold" if on else "Medium")
        tw = 0
        if tag:                                       # which pack it's from, right-aligned
            tw = text_width(tag, font(12, "Medium")) + 10
            txt(d, (W - 26, y + 4), tag, 12, "Medium", GRAY if on else DARK, "r")
        draw_text(d, (16, y), fit(name, f, W - 50 - tw), f, WHITE if on else DARK)
    page_dots(d, W - 12, 56, 200, n, start, len(items))
    hint(d, "◂ back     ▴▾ choose     MID open")

KEY_ICONS = {"spc": "space", "del": "backspace", "go": "search", "esc": "x"}

def draw_keyboard(img, d, query, keys, kr, kc):
    icon(img, (26, 26), "search", 18, GRAY)
    q = query[-24:]
    txt(d, (44, 15), q, 20, "Medium", WHITE)
    cx = 44 + text_width(q, font(20, "Medium")) + 2
    d.rectangle((cx, 17, cx + 1, 39), fill=WHITE)                      # text cursor
    kw, kh, x0, y0 = (W - 24) / 10, 38, 12, 58
    for r, row in enumerate(keys):
        for c, key in enumerate(row):
            cx, cy = x0 + c * kw + kw / 2, y0 + r * kh + kh / 2
            on = (r, c) == (kr, kc)
            color = WHITE if on else DARK
            if key in KEY_ICONS:
                icon(img, (cx, cy), KEY_ICONS[key], 22 if on else 18, color)
            else:
                txt(d, (cx, cy - (12 if on else 10)), key, 22 if on else 18, "SemiBold" if on else "Medium", color, "m")
    hint(d, "stick move     MID type     ✕ exit")

def draw_reader(img, d, heading, lines, top, per_page=8):
    pct = min(100, 100 * (top + per_page) // max(1, len(lines)))
    title(img, d, fit(heading, font(18, "SemiBold"), W - 80), f"{pct}%")
    body, head = font(15), font(15, "SemiBold")
    for i, line in enumerate(lines[top:top + per_page]):
        y = 46 + i * 20
        if line.startswith("\x01"):
            draw_text(d, (16, y), line[1:], head, WHITE)
        else:
            draw_text(d, (16, y), line, body, (210, 210, 210))
    hint(d, "◂ back     ▴▾ scroll")

# ---------- music ----------
def fmt_time(t):
    return f"{int(t) // 60}:{int(t) % 60:02d}"

def draw_music(img, d, track=None, playing=False, pos=0, dur=0, volume=None, vol_mode=False):
    """track: (title, artist, album) or None when no phone is connected."""
    title(img, d, "Music")
    if not track:
        icon(img, (W // 2, 96), "headphones", 46, DARK)
        txt(d, (W // 2, 132), "Nothing playing", 17, "SemiBold", WHITE, "m")
        txt(d, (W // 2, 156), "Connect your iPhone over Bluetooth", 14, "Regular", GRAY, "m")
        hint(d, "◂ back")
        return
    song, artist, album = track
    txt(d, (16, 48), fit(song, font(22, "SemiBold"), W - 32), 22, "SemiBold", WHITE)
    txt(d, (16, 78), fit(artist, font(16, "Medium"), W - 32), 16, "Medium", GRAY)
    txt(d, (16, 99), fit(album, font(14), W - 32), 14, "Regular", DARK)
    # progress: a row of dots, played ones white
    n, x0, x1, y = 36, 18, W - 18, 134
    played = round(n * pos / dur) if dur else 0
    for k in range(n):
        dot(d, (x0 + k * (x1 - x0) / (n - 1), y), 2, WHITE if k < played else DARK)
    txt(d, (16, 144), fmt_time(pos), 13, "Medium", GRAY)
    txt(d, (W - 16, 144), "−" + fmt_time(max(0, dur - pos)), 13, "Medium", GRAY, "r")
    if vol_mode:
        icon(img, (26, 186), "volume", 20, WHITE)
        n, x0, x1 = 20, 48, W - 20
        lit = round(n * (volume or 0) / 100)
        for k in range(n):
            dot(d, (x0 + k * (x1 - x0) / (n - 1), 186), 3, WHITE if k < lit else DARK)
        hint(d, "▴▾ volume     ◂ or ▸ done")
    else:
        icon(img, (W // 2 - 70, 186), "prev", 24, GRAY)
        icon(img, (W // 2, 186), "pause" if playing else "play", 34, WHITE)
        icon(img, (W // 2 + 70, 186), "next", 24, GRAY)
        hint(d, "◂ back   ▴ previous   ▾ next   ▸ volume")

# ---------- boot self-test ----------
def draw_boot(img, d, results, done=False):
    """results: [(name, ok, detail)], one per check finished so far."""
    txt(d, (16, 12), "Self-test", 18, "SemiBold", WHITE)
    for i, (name, ok, detail) in enumerate(results):
        y = 42 + i * 20
        if ok:
            icon(img, (24, y + 9), "check", 16, GRAY)
        else:
            dot(d, (24, y + 9), 4, RED)
        txt(d, (42, y), name, 15, "SemiBold", WHITE if ok else RED)
        txt(d, (124, y + 1), fit(detail, font(14), W - 140), 14, "Regular", GRAY if ok else RED)
    if done:
        fails = sum(not ok for _, ok, _ in results)
        y = 42 + len(results) * 20 + 6
        txt(d, (16, y), "Ready" if not fails else f"Ready, {fails} problem{'s' if fails > 1 else ''}",
            16, "SemiBold", WHITE if not fails else RED)

# ---------- overlays ----------
def draw_banner(img, d, sender, text):
    """New notification: drawn over the top of any screen (black behind it, no box)."""
    d.rectangle((0, 0, W, 128), fill=BG)                       # covers the whole clock area
    icon(img, (28, 48), "robot" if sender == "Claude" else "laptop" if sender == "Mac" else "message", 26, WHITE)
    dot(d, (40, 35), 5, RED)
    txt(d, (56, 28), sender, 14, "SemiBold", GRAY)
    txt(d, (56, 48), fit(text, font(20, "SemiBold"), W - 72), 20, "SemiBold", WHITE)

def draw_toast(img, d, text):
    """Short feedback ("Sent", "Spot saved"): takes over the hint line for 1.5 s."""
    d.rectangle((0, H - 26, W, H), fill=BG)
    txt(d, (16, H - 24), text, 14, "SemiBold", WHITE)

def draw_mid_hold(img, d, frac):
    """While MID is down: a dot row fills over the 3 s; after 1 s the screen clears to a warning."""
    if frac < 0.33:                                      # a tap: a thin row of dots at the very bottom
        d.rectangle((0, H - 9, W, H), fill=BG)
        n = 10
        for k in range(n):
            dot(d, (W / 2 - 45 + k * 10, H - 4), 2, WHITE if k < frac * 3 * n else DARK)
        return
    d.rectangle((0, 0, W, H), fill=BG)
    icon(img, (W // 2, 82), "power", 40, WHITE)
    txt(d, (W // 2, 112), "Keep holding to shut down", 17, "SemiBold", WHITE, "m")
    n = 10
    for k in range(n):
        dot(d, (W / 2 - 45 + k * 10, 150), 3, WHITE if k < frac * n else DARK)
    txt(d, (W // 2, 166), f"{max(0.0, 3 * (1 - frac)):.1f} s", 14, "Medium", GRAY, "m")

def draw_shutdown(img, d):
    txt(d, (W // 2, 96), "Shutting down", 18, "SemiBold", WHITE, "m")
    txt(d, (W // 2, 122), "Wait 15 s before unplugging", 14, "Regular", GRAY, "m")
