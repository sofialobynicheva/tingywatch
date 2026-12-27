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
DEJAVU = f"{FONT_ROOT}/truetype/dejavu/DejaVuSans.ttf"
DEJAVU_BOLD = f"{FONT_ROOT}/truetype/dejavu/DejaVuSans-Bold.ttf"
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
    "settings": 0xEB20, "lock": 0xEAE2, "eye": 0xEA9A, "eye_off": 0xECF0, "shift": 0xEDDD,
    "caps": 0xEFEF, "refresh": 0xEB13, "trash": 0xEB41, "connected": 0xEA67,
    "bluetooth": 0xEA37, "bt_connected": 0xECEA, "bt_off": 0xECEB, "phone": 0xEA8A,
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
    return x0                                         # left edge, so the WiFi icon can sit next to it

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
    x = battery_dots(img, d, W - 16, 16, s.get("batt"))
    icon(img, (x - 16, 16), "wifi" if s.get("wifi") else "wifi_off", 16, WHITE if s.get("wifi") else DARK)
    if s.get("bt"):                                   # a phone is paired: white when it's connected
        icon(img, (x - 38, 16), "bluetooth", 16, WHITE if s["bt"] == "connected" else DARK)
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
APPS = [("messages", "Messages"), ("music", "Music"), ("compass", "Compass"),
        ("book", "Wiki"), ("settings", "Settings")]
GRID_COLS = 3

def draw_grid(img, d, s, sel):
    """3 x 2: room for one more app later."""
    for i, (ic, name) in enumerate(APPS):
        r, c = divmod(i, GRID_COLS)
        cx, cy = 58 + c * 102, 70 + r * 104
        color = WHITE if i == sel else DARK
        icon(img, (cx, cy), ic, 40, color)
        txt(d, (cx, cy + 28), name, 15, "SemiBold" if i == sel else "Medium", color, "m")
        if ic == "messages" and s.get("unread"):
            dot(d, (cx + 21, cy - 18), 5, RED)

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

# Keyboard: rows of keys; the last row holds the special keys. Rows can have different
# lengths (10, 11, 7...), so each key gets its own width: (screen width) / (keys in the row).
KEY_ICONS = {"spc": "space", "del": "backspace", "esc": "x"}
KB_X0, KB_Y0, KB_KH = 10, 62, 34

def key_x(rows, r, c):
    """Center x of key c in row r. The stick uses this to go up/down to the nearest key."""
    kw = (W - 2 * KB_X0) / len(rows[r])
    return KB_X0 + c * kw + kw / 2

def draw_keyboard(img, d, text, rows, kr, kc, label=None, hidden=False, shift=False,
                  layer="abc", go_icon="search", prompt_icon="search"):
    """label: small gray line above the text (e.g. "Password for Home").
    hidden: show the text as dots. shift: letters are uppercase (caps lock)."""
    # text line
    y = 10
    if label:
        txt(d, (16, 8), fit(label, font(13, "Medium"), W - 32), 13, "Medium", GRAY)
        y = 26
    icon(img, (26, y + 12), prompt_icon, 18, GRAY)
    shown = "•" * len(text) if hidden else text
    f = font(20, "Medium")
    while shown and text_width(shown, f) > W - 64:      # keep the end in view
        shown = shown[1:]
    txt(d, (44, y), shown, 20, "Medium", WHITE)
    cx = 44 + text_width(shown, f) + 2
    d.rectangle((cx, y + 2, cx + 1, y + 24), fill=WHITE)          # text cursor
    # keys
    for r, row in enumerate(rows):
        for c, key in enumerate(row):
            x, yy = key_x(rows, r, c), KB_Y0 + r * KB_KH + KB_KH / 2
            on = (r, c) == (kr, kc)
            color = WHITE if on else DARK
            if key in KEY_ICONS:
                icon(img, (x, yy), KEY_ICONS[key], 22 if on else 18, color)
            elif key == "go":
                icon(img, (x, yy), go_icon, 22 if on else 18, color)
            elif key == "shift":                                  # lit while caps lock is on
                icon(img, (x, yy), "caps" if shift else "shift", 22 if on else 18,
                     color if not shift else WHITE)
            elif key == "eye":
                icon(img, (x, yy), "eye_off" if hidden else "eye", 22 if on else 18, color)
            elif key == "sym":
                lab = "abc" if layer == "sym" else "#+="
                txt(d, (x, yy - (9 if on else 8)), lab, 15 if on else 13, "SemiBold", color, "m")
            else:
                ch = key.upper() if shift and key.isalpha() else key
                txt(d, (x, yy - (12 if on else 10)), ch, 22 if on else 18,
                    "SemiBold" if on else "Medium", color, "m")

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

def draw_music(img, d, track=None, playing=False, pos=0, dur=0, volume=None, vol_mode=False, phone=None):
    """track: (title, artist, album) or None. phone: None (not paired), "paired" or "connected"."""
    title(img, d, "Music")
    if not track:
        if phone == "connected":
            icon(img, (W // 2, 96), "headphones", 46, GRAY)
            txt(d, (W // 2, 132), "Nothing playing", 17, "SemiBold", WHITE, "m")
            txt(d, (W // 2, 156), "Play something on your iPhone", 14, "Regular", GRAY, "m")
        else:
            icon(img, (W // 2, 96), "bt_off", 46, DARK)
            txt(d, (W // 2, 132), "iPhone not connected", 17, "SemiBold", WHITE, "m")
            txt(d, (W // 2, 156), "Settings → Bluetooth to pair" if phone is None
                else "Turn on Bluetooth on your iPhone", 14, "Regular", GRAY, "m")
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

# ---------- settings ----------
def signal_bars(d, right, mid_y, signal, color=WHITE):
    """Signal strength as 4 columns of dots, 1 to 4 dots high (dot-matrix style)."""
    lit = 0 if signal is None else min(4, max(1, (signal + 24) // 25))
    for k in range(4):
        x = right - (3 - k) * 7
        for j in range(k + 1):
            dot(d, (x, mid_y + 7 - j * 5), 2, color if k < lit else DARK)

def draw_settings(img, d, rows, sel):
    """rows: [(icon, label, value)]"""
    title(img, d, "Settings")
    for i, (ic, label, value) in enumerate(rows):
        y, on = 56 + i * 40, i == sel
        icon(img, (26, y + 11), ic, 20, WHITE if on else DARK)
        txt(d, (46, y), label, 17, "SemiBold" if on else "Medium", WHITE if on else GRAY)
        if value:
            txt(d, (W - 16, y + 2), fit(value, font(14, "Medium"), 150), 14, "Medium", GRAY if on else DARK, "r")
    hint(d, "◂ back     MID open")

def draw_wifi(img, d, current, nets, sel, scanning=False):
    """current: (ssid, signal) or None. nets: [(ssid, signal, secured, saved)], best signal first.
    sel indexes nets."""
    title(img, d, "WiFi", "Scanning…" if scanning else None)
    # the network you're on
    if current:
        icon(img, (26, 58), "connected", 20, WHITE)
        on = sel == -1                                # the current network can be selected too (UP)
        txt(d, (46, 48), fit(current[0], font(17, "SemiBold"), W - 100), 17, "SemiBold", WHITE if on else GRAY)
        txt(d, (46, 69), "Connected", 13, "Medium", GRAY)
        signal_bars(d, W - 18, 58, current[1])
    else:
        icon(img, (26, 58), "wifi_off", 20, DARK)
        txt(d, (46, 49), "Not connected", 17, "Medium", GRAY)
    # what's around
    y0, rh, n = 98, 24, 4
    if not nets:
        if not scanning:
            txt(d, (16, y0), "No networks found", 16, "SemiBold", WHITE)
            txt(d, (16, y0 + 24), "The watch only sees 2.4 GHz WiFi.", 13, "Regular", GRAY)
            txt(d, (16, y0 + 42), "iPhone hotspot: turn on", 13, "Regular", GRAY)
            txt(d, (16, y0 + 60), "Maximize Compatibility.", 13, "Regular", GRAY)
        hint(d, "◂ back     (scans every 15 s)")
        return
    start = max(0, min(sel - 1, len(nets) - n))
    for i, (ssid, signal, secured, saved) in enumerate(nets[start:start + n]):
        idx, y = start + i, y0 + i * rh
        on = idx == sel
        f = font(16, "SemiBold" if on else "Medium")
        tag_w = text_width("Saved", font(12, "Medium")) + 8 if saved else 0
        draw_text(d, (16, y), fit(ssid, f, W - 90 - tag_w), f, WHITE if on else GRAY)
        if saved:
            txt(d, (16 + text_width(fit(ssid, f, W - 90 - tag_w), f) + 8, y + 3), "Saved", 12, "Medium", GRAY if on else DARK)
        if secured:
            icon(img, (W - 56, y + 10), "lock", 14, WHITE if on else DARK)
        signal_bars(d, W - 18, y + 9, signal, WHITE if on else GRAY)
    page_dots(d, W - 6, y0 + 4, y0 + 4 * rh, n, start, len(nets))
    hint(d, "◂ back     MID connect     ▸ options")

def draw_menu(img, d, heading, options, sel):
    """options: [(icon, label)]"""
    title(img, d, fit(heading, font(18, "SemiBold"), W - 90))
    for i, (ic, label) in enumerate(options):
        y, on = 60 + i * 36, i == sel
        icon(img, (26, y + 11), ic, 20, WHITE if on else DARK)
        txt(d, (46, y), label, 18 if on else 17, "SemiBold" if on else "Medium", WHITE if on else DARK)
    hint(d, "◂ back     ▴▾ choose     MID ok")

def draw_connecting(img, d, ssid, state, detail=""):
    """state: "connecting" / "failed" / "connected"."""
    title(img, d, "WiFi")
    ic = {"connecting": "wifi", "failed": "wifi_off", "connected": "connected"}[state]
    icon(img, (W // 2, 90), ic, 40, WHITE if state != "failed" else GRAY)
    head = {"connecting": "Connecting…", "failed": "Couldn't connect", "connected": "Connected"}[state]
    txt(d, (W // 2, 122), head, 18, "SemiBold", WHITE, "m")
    txt(d, (W // 2, 148), fit(ssid, font(15, "Medium"), W - 40), 15, "Medium", GRAY, "m")
    if detail:
        txt(d, (W // 2, 170), fit(detail, font(13), W - 40), 13, "Regular", GRAY, "m")
    if state != "connecting":
        hint(d, "◂ back")

# ---------- settings: Bluetooth ----------
def draw_bluetooth(img, d, phone, state, options, sel):
    """phone: the paired phone's name or None. state: "connected" / "paired".
    options: [(icon, label)] below it."""
    title(img, d, "Bluetooth")
    if phone:
        on = state == "connected"
        icon(img, (26, 58), "bt_connected" if on else "bluetooth", 20, WHITE if on else GRAY)
        txt(d, (46, 48), fit(phone, font(17, "SemiBold"), W - 70), 17, "SemiBold", WHITE)
        txt(d, (46, 69), "Connected" if on else "Paired, not in range", 13, "Medium", GRAY)
    else:
        icon(img, (26, 58), "bt_off", 20, DARK)
        txt(d, (46, 49), "No phone paired", 17, "Medium", GRAY)
    d.line((16, 94, W - 16, 94), fill=FAINT)
    for i, (ic, label) in enumerate(options):
        y, on = 106 + i * 36, i == sel
        icon(img, (26, y + 11), ic, 20, WHITE if on else DARK)
        txt(d, (46, y), label, 17, "SemiBold" if on else "Medium", WHITE if on else DARK)
    hint(d, "◂ back     ▴▾ choose     MID ok")

def draw_pairing(img, d, state, passkey=None, phone="", left=None):
    """state: "waiting" (pair mode on), "confirm" (passkey shown), "paired", "failed".
    left: seconds of pair mode left, shown top-right."""
    title(img, d, "Pair a phone", f"{left // 60}:{left % 60:02d}" if left is not None else None)
    if state == "waiting":
        icon(img, (W // 2, 84), "bluetooth", 40, WHITE)
        txt(d, (W // 2, 116), "Waiting for your iPhone", 17, "SemiBold", WHITE, "m")
        txt(d, (W // 2, 142), "On the iPhone: Settings → Bluetooth,", 14, "Regular", GRAY, "m")
        txt(d, (W // 2, 161), "then tap TingyWatch under Other Devices", 14, "Regular", GRAY, "m")
        hint(d, "◂ cancel")
    elif state == "confirm":
        txt(d, (W // 2, 50), fit(f"Pair with {phone}?" if phone else "Pair with this iPhone?",
                                 font(16, "SemiBold"), W - 32), 16, "SemiBold", WHITE, "m")
        code = f"{passkey:06d}"
        pitch = 6
        wd = matrix_width(code, pitch)
        matrix(img, ((W - wd) // 2, 82), code, pitch)
        txt(d, (W // 2, 134), "Same code on your iPhone?", 15, "Medium", GRAY, "m")
        txt(d, (W // 2, 154), "Tap Pair there, then MID here.", 14, "Regular", GRAY, "m")
        hint(d, "◂ no, cancel     MID yes, pair")
    else:
        ok = state == "paired"
        icon(img, (W // 2, 90), "check" if ok else "x", 40, WHITE if ok else GRAY)
        txt(d, (W // 2, 122), "Paired" if ok else "Pairing failed", 18, "SemiBold", WHITE, "m")
        txt(d, (W // 2, 148), fit(phone if ok else "Codes didn't match, or it was cancelled",
                                  font(14, "Medium"), W - 40), 14, "Medium", GRAY, "m")
        hint(d, "◂ back")

# ---------- keyboard layouts ----------
# Letters layer: a-z plus the symbols passwords use most, and digits.
# Symbols layer: all 32 printable ASCII symbols (everything a WPA password can contain).
KB_LETTERS = [list("abcdefghij"), list("klmnopqrst"), list("uvwxyz.-_@"), list("0123456789")]
KB_SYMBOLS = [list("!@#$%^&*()"), list("-_=+[]{}\\|~"), list(";:'\",.<>/?`"), list("0123456789")]
PASSWORD_KEYS = ["shift", "sym", "spc", "del", "eye", "go", "esc"]
SEARCH_KEYS = ["sym", "spc", "del", "go", "esc"]
