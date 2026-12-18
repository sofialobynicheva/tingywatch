#!/usr/bin/env python3
# TingyWatch app: background threads collect data, the main loop draws the current screen.
import math, os, re, subprocess, sys, threading, time
from collections import deque
from html.parser import HTMLParser
from PIL import Image, ImageDraw, ImageFont
from gpiozero import Button
import display

# Under systemd, stdout is a pipe, so Python buffers prints in 8 KB blocks and log lines
# show up minutes late (or never). Line buffering sends each line to the journal right away.
sys.stdout.reconfigure(line_buffering=True)
from texmath import tex_to_text

W, H = 320, 240
FG, DIM, ACCENT, WARN = (255, 255, 255), (130, 130, 130), (80, 220, 170), (255, 160, 40)
REPLIES = ["OK", "On my way", "Where are you?", "Need help", "All good"]
HIST_FILE = os.path.expanduser("~/tingywatch/data/pressure.csv")

def font(size):
    try:
        return ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", size)
    except OSError:
        return ImageFont.load_default(size=size)

BIG, MED, SMALL = font(64), font(26), font(18)
TINY = font(14)

# ---------- shared state: threads write it, screens read it ----------
state = {"temp": None, "hum": None, "pres": None, "heading": None, "trend": None,
         "fix": False, "sats": 0, "lat": None, "lon": None,
         "msgs": [], "unread": 0, "mesh": "connecting"}
lock = threading.Lock()
redraw = threading.Event()      # set this to wake the main loop immediately
iface = None
toast = {"text": "", "until": 0.0}

banner = {"title": "", "text": "", "until": 0.0}

def show_toast(text):
    toast["text"], toast["until"] = text, time.monotonic() + 1.5
    redraw.set()

def show_banner(title, text, secs=6):
    banner.update(title=title, text=text, until=time.monotonic() + secs)
    redraw.set()

def buzz(pattern=(0.15, 0.1, 0.15)):
    """Vibration motor goes here once it's wired (on, off, on... in seconds)."""
    pass

# ---------- pressure history -> 3-hour trend ----------
history = deque()

def load_history():
    try:
        with open(HIST_FILE) as f:
            for line in f:
                t, p = line.strip().split(",")
                if time.time() - float(t) < 6 * 3600:
                    history.append((float(t), float(p)))
    except (FileNotFoundError, ValueError):
        pass

def record_pressure(p):
    now = time.time()
    if history and now - history[-1][0] < 300:     # one sample every 5 minutes
        return
    history.append((now, p))
    while now - history[0][0] > 6 * 3600:          # keep the last 6 hours
        history.popleft()
    os.makedirs(os.path.dirname(HIST_FILE), exist_ok=True)
    with open(HIST_FILE, "w") as f:
        f.writelines(f"{t:.0f},{q:.2f}\n" for t, q in history)

def trend_3h():
    """Pressure change in hPa per 3 hours, or None until there's 30+ min of data."""
    if len(history) < 2:
        return None
    now_t, now_p = history[-1]
    old_t, old_p = min(history, key=lambda tp: abs(tp[0] - (now_t - 3 * 3600)))
    hours = (now_t - old_t) / 3600
    if hours < 0.5:
        return None
    return (now_p - old_p) * 3 / hours

def trend_words(rate):
    if rate is None:
        return "collecting data..."
    a = abs(rate)
    if a < 0.1:
        return "steady"
    way = "rising" if rate > 0 else "falling"
    if a < 1.6:
        return f"{way} slowly"
    if a < 3.6:
        return way
    if a < 6.0:
        return f"{way} quickly"
    return f"{way} very rapidly"

def storm(rate):
    return rate is not None and rate <= -3.6

# ---------- compass + waypoint math ----------
CAL_FILE = os.path.expanduser("~/tingywatch/data/mag_cal.txt")
WP_FILE = os.path.expanduser("~/tingywatch/data/waypoint.txt")
DECLINATION = 0.0     # degrees, + = east (look yours up: NOAA magnetic field calculator)
FORWARD = (1, 0, 0)   # which sensor axis points to the watch's 12 o'clock

def load_floats(path, n):
    try:
        with open(path) as f:
            vals = [float(x) for x in f.read().split(",")]
        return vals if len(vals) == n else None
    except (FileNotFoundError, ValueError):
        return None

def save_floats(path, vals):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(",".join(f"{v:.7f}" for v in vals))

mag_cal = {"offset": load_floats(CAL_FILE, 3) or [0.0, 0.0, 0.0], "on": False, "lo": None, "hi": None}

def cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])

def dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]

def tilt_heading(up, mag):
    """Heading that stays right when tilted. `up` = accelerometer (gravity reaction points up)."""
    east = cross(mag, up)             # field x up = east
    north = cross(up, east)           # up x east = level north
    ne, nn = math.sqrt(dot(east, east)) or 1, math.sqrt(dot(north, north)) or 1
    h = math.degrees(math.atan2(dot(east, FORWARD) / ne, dot(north, FORWARD) / nn))
    return (h + DECLINATION) % 360

R_EARTH = 6371000.0   # meters

def haversine(lat1, lon1, lat2, lon2):
    """Distance along Earth's surface between two GPS points, in meters."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R_EARTH * math.asin(math.sqrt(a))

def bearing(lat1, lon1, lat2, lon2):
    """Compass direction from point 1 to point 2, degrees clockwise from north."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return math.degrees(math.atan2(y, x)) % 360

def fmt_dist(m):
    return f"{m:.0f} m" if m < 1000 else f"{m / 1000:.2f} km"

def draw_arrow(d, cx, cy, r, angle):
    """Arrow pointing `angle` degrees clockwise from straight up."""
    a = math.radians(angle)
    def pt(dx, dy):                   # rotate (dx, dy); screen y points down
        return (cx + dx * math.cos(a) - dy * math.sin(a), cy + dx * math.sin(a) + dy * math.cos(a))
    d.polygon([pt(0, -r), pt(r * 0.5, r * 0.6), pt(0, r * 0.3), pt(-r * 0.5, r * 0.6)], fill=ACCENT)

# ---------- background threads ----------
def sensor_thread():
    import board, adafruit_gps, adafruit_lis2mdl, adafruit_lsm303_accel
    from adafruit_bme280 import basic as adafruit_bme280
    i2c = board.I2C()
    bme = adafruit_bme280.Adafruit_BME280_I2C(i2c)
    acc = adafruit_lsm303_accel.LSM303_Accel(i2c)
    mag = adafruit_lis2mdl.LIS2MDL(i2c)
    gps = adafruit_gps.GPS_GtopI2C(i2c)
    # Normal mode: the BME280 measures by itself in the background, so a read just
    # fetches the latest result. In the default (sleep/forced) mode every read starts a
    # measurement and waits ~40 ms for it, which held up the compass 125 ms every second.
    bme.mode = adafruit_bme280.MODE_NORMAL
    load_history()
    last_fast = last_slow = 0
    hx = hy = None
    while True:
        try:
            # The GPS makes a few sentences per second, and update() parses one.
            # Read until it has nothing new (max 10) 5 times a second, instead of
            # polling 20 times a second whether there's anything there or not.
            for _ in range(10):
                if not gps.update():
                    break
            now = time.monotonic()
            if now - last_fast >= 0.2:                 # compass: 5 times per second
                last_fast = now
                raw = mag.magnetic
                if mag_cal["on"]:                      # calibrating: track each axis's min/max
                    mag_cal["lo"] = [min(a, b) for a, b in zip(mag_cal["lo"] or raw, raw)]
                    mag_cal["hi"] = [max(a, b) for a, b in zip(mag_cal["hi"] or raw, raw)]
                m = [r - o for r, o in zip(raw, mag_cal["offset"])]
                h = math.radians(tilt_heading(acc.acceleration, m))
                if hx is None:
                    hx, hy = math.cos(h), math.sin(h)
                else:                                  # smooth on the unit circle: 359 -> 1 doesn't jump
                    hx, hy = 0.7 * hx + 0.3 * math.cos(h), 0.7 * hy + 0.3 * math.sin(h)
                with lock:
                    state["heading"] = math.degrees(math.atan2(hy, hx)) % 360
            if now - last_slow >= 1:                   # everything else: once per second
                last_slow = now
                reading = dict(temp=bme.temperature, hum=bme.relative_humidity,
                               pres=bme.pressure, fix=gps.has_fix, sats=gps.satellites or 0,
                               lat=gps.latitude, lon=gps.longitude)
                record_pressure(reading["pres"])
                reading["trend"] = trend_3h()
                with lock:
                    state.update(reading)
        except Exception as e:                         # one bad I2C read shouldn't kill the thread
            print("sensor error:", e)
        time.sleep(max(0.02, last_fast + 0.2 - time.monotonic()))   # next 0.2 s tick (min 20 ms, so errors can't spin)

def mesh_thread():
    global iface
    from pubsub import pub
    import meshtastic.tcp_interface
    lost = threading.Event()

    def on_text(packet, interface):
        sender = packet.get("fromId", "?")
        user = interface.nodes.get(sender, {}).get("user", {})
        text = packet.get("decoded", {}).get("text", "")
        with lock:
            state["msgs"] = (state["msgs"] + [(user.get("shortName", sender), text)])[-20:]
            state["unread"] += 1
        redraw.set()

    def on_lost(interface):
        lost.set()

    pub.subscribe(on_text, "meshtastic.receive.text")
    pub.subscribe(on_lost, "meshtastic.connection.lost")
    while True:
        try:
            lost.clear()
            iface = meshtastic.tcp_interface.TCPInterface("localhost")
            with lock: state["mesh"] = "ok"
            lost.wait()                   # sleep until the connection drops
        except Exception as e:
            print("mesh error:", e)
        with lock: state["mesh"] = "offline"
        try: iface.close()
        except Exception: pass
        iface = None
        time.sleep(5)                     # then reconnect

# ---------- notifications from the Mac (ntfy.sh) ----------
NTFY_FILE = os.path.expanduser("~/tingywatch/data/ntfy_topic")

def ntfy_thread():
    """Keep one HTTP request open to ntfy.sh. It answers with one JSON line per event,
    and sends "keepalive" lines (about every 45 s) so we can tell the link is alive.
    If nothing arrives for 90 s the read times out, and we reconnect, asking with
    since=<last id> for whatever we missed."""
    import json, urllib.request
    try:
        with open(NTFY_FILE) as f:
            topic = f.read().strip()
    except OSError:
        print("ntfy: no topic file, notifications off")
        return
    last_id, wait = None, 2
    while True:
        url = f"https://ntfy.sh/{topic}/json" + (f"?since={last_id}" if last_id else "")
        try:
            with urllib.request.urlopen(url, timeout=90) as stream:
                for line in stream:
                    wait = 2                          # connected: reset the backoff
                    ev = json.loads(line)
                    if ev.get("event") != "message":
                        continue                      # "open" / "keepalive"
                    last_id = ev.get("id", last_id)
                    sender = ev.get("title") or "Claude"
                    text = ev.get("message", "")
                    with lock:
                        state["msgs"] = (state["msgs"] + [(sender, text)])[-20:]
                        state["unread"] += 1
                    show_banner(sender, text)
                    buzz()
        except Exception as e:
            print("ntfy:", type(e).__name__)          # never print the URL: it holds the topic
        time.sleep(wait)
        wait = min(wait * 2, 60)                      # 2, 4, 8 ... 60 s between retries

# ---------- screens ----------
def header(d, title):
    d.text((10, 8), title, font=SMALL, fill=ACCENT)
    d.text((W - 10, 8), time.strftime("%H:%M"), font=SMALL, fill=DIM, anchor="ra")

def footer(d, hint):
    d.text((W // 2, 205), hint, font=SMALL, fill=DIM, anchor="ma")

class Home:
    def draw(self, d, s):
        d.text((W // 2, 20), time.strftime("%H:%M"), font=BIG, fill=FG, anchor="ma")
        if storm(s["trend"]):
            d.text((W // 2, 95), "STORM WARNING", font=MED, fill=WARN, anchor="ma")
        else:
            d.text((W // 2, 95), time.strftime("%a %b %d"), font=MED, fill=DIM, anchor="ma")
        temp = "--" if s["temp"] is None else f"{s['temp'] * 9 / 5 + 32:.0f}°F"
        d.text((20, 145), temp, font=MED, fill=FG)
        d.text((W - 20, 145), f"{s['unread']} new", font=MED,
               fill=ACCENT if s["unread"] else DIM, anchor="ra")
        d.text((20, 190), f"mesh: {s['mesh']}", font=SMALL, fill=DIM)
        d.text((W - 20, 190), "batt --%", font=SMALL, fill=DIM, anchor="ra")
    def press(self, btn): pass

class Messages:
    sel = 0
    def draw(self, d, s):
        header(d, "Messages")
        msgs = s["msgs"][-3:]
        if not msgs:
            d.text((W // 2, 80), "no messages yet", font=MED, fill=DIM, anchor="ma")
        for i, (sender, text) in enumerate(msgs):
            y = 36 + i * 42
            d.text((10, y), sender, font=SMALL, fill=ACCENT)
            d.text((10, y + 20), text[:30], font=SMALL, fill=FG)
        d.text((W // 2, 166), f"reply: {REPLIES[self.sel]}", font=MED, fill=ACCENT, anchor="ma")
        footer(d, "UP/DOWN pick, MID send")
    def press(self, btn):
        if btn == "up":
            self.sel = (self.sel - 1) % len(REPLIES)
        elif btn == "down":
            self.sel = (self.sel + 1) % len(REPLIES)
        elif btn == "mid":
            text = REPLIES[self.sel]
            if not iface:
                show_toast("mesh offline")
                return
            try:
                iface.sendText(text)
                with lock:
                    state["msgs"] = (state["msgs"] + [("me", text)])[-20:]
                show_toast(f"sent: {text}")
            except Exception as e:
                print("send error:", e)
                show_toast("send failed")

class Nav:
    def __init__(self):
        self.show_coords = False
        self.wp = load_floats(WP_FILE, 2)      # saved spot [lat, lon], or None

    def draw(self, d, s):
        hd = s["heading"]
        if mag_cal["on"]:
            header(d, "Compass calibration")
            d.text((W // 2, 70), "turn the watch slowly", font=MED, fill=FG, anchor="ma")
            d.text((W // 2, 105), "in every direction (figure 8)", font=SMALL, fill=DIM, anchor="ma")
            footer(d, "UP when done")
            return
        header(d, "Navigation")
        if self.wp and s["fix"] and hd is not None:
            dist = haversine(s["lat"], s["lon"], *self.wp)
            rel = bearing(s["lat"], s["lon"], *self.wp) - hd   # relative to where you're facing
            draw_arrow(d, 90, 112, 60, rel)
            d.text((175, 70), fmt_dist(dist), font=MED, fill=FG)
            d.text((175, 105), "to saved spot", font=SMALL, fill=DIM)
            d.text((175, 135), f"heading {hd:.0f}°", font=SMALL, fill=DIM)
        else:
            d.text((W // 2, 36), "--" if hd is None else f"{hd:.0f}°", font=BIG, fill=FG, anchor="ma")
            if not s["fix"]:
                gps = "GPS: no fix yet"
            elif self.show_coords:
                gps = f"{s['lat']:.5f}, {s['lon']:.5f}"
            else:
                gps = f"GPS fix, {s['sats']} sats (MID shows)"
            d.text((W // 2, 115), gps, font=SMALL, fill=FG, anchor="ma")
            d.text((W // 2, 145), "spot saved, waiting for fix" if self.wp else "no spot saved",
                   font=SMALL, fill=DIM, anchor="ma")
        footer(d, "DOWN save spot, UP calibrate")

    def press(self, btn):
        if btn == "mid":
            self.show_coords = not self.show_coords
            show_toast("location shown" if self.show_coords else "location hidden")
        elif btn == "down":
            with lock:
                fix, lat, lon = state["fix"], state["lat"], state["lon"]
            if not fix:
                show_toast("need a GPS fix first")
                return
            self.wp = [lat, lon]
            save_floats(WP_FILE, self.wp)
            show_toast("spot saved")
        elif btn == "up":
            if not mag_cal["on"]:
                mag_cal.update(on=True, lo=None, hi=None)
                show_toast("calibrating...")
            else:
                mag_cal["on"] = False
                lo, hi = mag_cal["lo"], mag_cal["hi"]
                if lo and hi:
                    mag_cal["offset"] = [(a + b) / 2 for a, b in zip(lo, hi)]   # center of the sphere
                    save_floats(CAL_FILE, mag_cal["offset"])
                    show_toast("compass calibrated")

class Weather:
    def draw(self, d, s):
        header(d, "Weather")
        if s["temp"] is None:
            d.text((W // 2, 100), "reading sensors...", font=MED, fill=DIM, anchor="ma")
            return
        rate = s["trend"]
        rows = [(f"{s['temp'] * 9 / 5 + 32:.1f}°F  ({s['temp']:.1f}°C)", MED, FG),
                (f"humidity  {s['hum']:.0f}%", SMALL, FG),
                (f"pressure  {s['pres']:.1f} hPa", SMALL, FG),
                (f"3h trend  {trend_words(rate)}", SMALL, FG),
                ("" if rate is None else f"({rate:+.1f} hPa per 3 h)", SMALL, DIM)]
        for i, (text, f, color) in enumerate(rows):
            d.text((20, 42 + i * 32), text, font=f, fill=color)
        if storm(rate):
            d.text((W // 2, 198), "STORM WARNING", font=MED, fill=WARN, anchor="ma")
    def press(self, btn): pass

# ---------- offline Wikipedia ----------
WIKI_FILE = os.path.expanduser("~/wiki/wikipedia_en_all_mini_2026-09.zim")
TOPICS_FILE = os.path.expanduser("~/tingywatch/wiki_topics.txt")

def load_topics():
    """'# Category' lines start a section; every other line is an article title."""
    topics, current = {}, None
    with open(TOPICS_FILE) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            if line.startswith("#"):
                current = line.lstrip("#").strip()
                topics[current] = []
            elif current:
                topics[current].append(line)
    return topics

TOPICS = load_topics()

class TextOnly(HTMLParser):
    """Turns an article's HTML into plain text: keep paragraphs, drop tables/citations."""
    SKIP = {"style", "script", "table", "sup", "figure", "head"}
    BLOCK = {"p", "li", "h1", "h2", "h3", "h4", "br", "div"}
    def __init__(self):
        super().__init__()
        self.parts, self.skip = [], 0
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
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK and not self.skip:
            self.parts.append("\n")
            if tag == "li":
                self.parts.append("• ")
    def handle_endtag(self, tag):
        if tag == "math":
            self.skip = max(0, self.skip - 1)
            return
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag in self.BLOCK and not self.skip:
            self.parts.append("\n")
    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)

INVISIBLE = dict.fromkeys(map(ord, "\u00ad\u200b\u200c\u200d\u2060\ufeff"))  # zero-width chars: DejaVu draws them as boxes

def html_to_text(html):
    p = TextOnly()
    p.feed(html)
    text = "".join(p.parts).translate(INVISIBLE)
    paras = [" ".join(chunk.split()) for chunk in text.split("\n")]
    return "\n".join(x for x in paras if x)

def wrap(text, fnt, width):
    """Greedy word wrap by pixel width (proportional font: W is wider than i)."""
    lines = []
    for para in text.split("\n"):
        line = ""
        for word in para.split():
            test = (line + " " + word).strip()
            if fnt.getlength(test) <= width:
                line = test
            else:
                if line:
                    lines.append(line)
                line = word
        lines.append(line)
        lines.append("")                      # blank line between paragraphs
    return lines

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

KEYS = [list("ABCDEFGHIJ"), list("KLMNOPQRST"), list("UVWXYZ0123"),
        ["4", "5", "6", "7", "8", "9", "spc", "del", "go", "esc"]]

class Wiki:
    def __init__(self):
        self.zim = None
        self.mode = "topics"       # topics/articles/keyboard/results/reading
        self.sel, self.top = 0, 0
        self.topic, self.title, self.lines = None, "", []
        self.query, self.kr, self.kc, self.results = "", 0, 0, []
        self.back = "articles"     # where MID goes back to from an article
        self.loading = False

    def wants_lr(self):
        return self.mode == "keyboard"   # keyboard takes over left/right

    def archive(self):
        if self.zim is None:
            from libzim.reader import Archive
            self.zim = Archive(WIKI_FILE)
        return self.zim

    def search(self, q, n=20):
        from libzim.search import Query, Searcher
        hits = Searcher(self.archive()).search(Query().set_query(q)).get_results(0, n)
        return [(h.title, h.path) for h in hits]

    def find(self, title):
        try:
            return self.archive().get_entry_by_title(title)   # binary search on sorted titles
        except Exception:
            hits = self.search(title, 10)
            if not hits:
                return None
            t, p = next((h for h in hits if h[0].lower() == title.lower()), hits[0])
            return self.archive().get_entry_by_path(p)

    def items(self):
        if self.mode == "topics":
            return list(TOPICS) + ["Search..."]
        if self.mode == "results":
            return ["< back"] + [t for t, _ in self.results]
        return ["< back"] + TOPICS[self.topic]

    # ---------- drawing ----------
    def draw(self, d, s):
        if self.loading:
            header(d, "Wiki")
            d.text((W // 2, 100), "loading...", font=MED, fill=DIM, anchor="ma")
            return
        if self.mode == "reading":
            header(d, self.title[:24])
            for i, line in enumerate(self.lines[self.top:self.top + 8]):
                d.text((10, 36 + i * 21), line, font=SMALL, fill=FG)
            footer(d, "UP/DOWN scroll, MID back")
            return
        if self.mode == "keyboard":
            self.draw_keyboard(d)
            return
        title = {"topics": "Wiki", "articles": self.topic,
                 "results": "results: " + getattr(self, "shown_query", self.query)}[self.mode]
        header(d, title[:26])
        if self.mode == "results" and not self.results:
            d.text((W // 2, 100), "no results", font=MED, fill=DIM, anchor="ma")
        items = self.items()
        start = max(0, self.sel - 5)
        for i, name in enumerate(items[start:start + 7]):
            idx, y = start + i, 36 + i * 24
            if idx == self.sel:
                d.rounded_rectangle((6, y - 2, W - 6, y + 21), radius=5, fill=(40, 40, 40))
            d.text((14, y), name[:30], font=SMALL, fill=ACCENT if idx == self.sel else FG)
        footer(d, "UP/DOWN pick, MID open")

    def draw_keyboard(self, d):
        header(d, "Search")
        d.rounded_rectangle((10, 34, W - 10, 64), radius=6, outline=DIM)
        d.text((18, 49), self.query[-24:] + "_", font=SMALL, fill=FG, anchor="lm")
        kw, kh = (W - 20) / 10, 28
        for r, row in enumerate(KEYS):
            for c, key in enumerate(row):
                x0, y0 = 10 + c * kw, 74 + r * kh
                on = (r, c) == (self.kr, self.kc)
                d.rounded_rectangle((x0 + 1, y0 + 1, x0 + kw - 1, y0 + kh - 1), radius=4,
                                    fill=ACCENT if on else (35, 35, 35))
                d.text((x0 + kw / 2, y0 + kh / 2), key, font=SMALL if len(key) == 1 else TINY,
                       fill=(0, 0, 0) if on else FG, anchor="mm")
        footer(d, "MID types the key, go = search")

    # ---------- buttons ----------
    def press(self, btn):
        if self.loading:
            return
        if self.mode == "reading":
            if btn == "up":
                self.top = max(0, self.top - 6)
            elif btn == "down":
                self.top = min(max(0, len(self.lines) - 8), self.top + 6)
            elif btn == "mid":
                self.mode = self.back
            return
        if self.mode == "keyboard":
            self.press_key(btn)
            return
        n = len(self.items())
        if btn == "up":
            self.sel = (self.sel - 1) % n
        elif btn == "down":
            self.sel = (self.sel + 1) % n
        elif btn == "mid":
            choice = self.items()[self.sel]
            if self.mode == "topics":
                if choice == "Search...":
                    self.mode, self.kr, self.kc = "keyboard", 0, 0
                else:
                    self.topic, self.mode, self.sel = choice, "articles", 0
            elif self.sel == 0:                      # "< back"
                if self.mode == "results":
                    self.mode = "keyboard"
                else:
                    self.mode, self.sel = "topics", list(TOPICS).index(self.topic)
            elif self.mode == "results":
                path = self.results[self.sel - 1][1]
                self.open(lambda: self.archive().get_entry_by_path(path), back="results")
            else:
                self.open(lambda: self.find(choice), back="articles")

    def press_key(self, btn):
        if btn == "up":
            self.kr = (self.kr - 1) % len(KEYS)
        elif btn == "down":
            self.kr = (self.kr + 1) % len(KEYS)
        elif btn == "left":
            self.kc = (self.kc - 1) % 10
        elif btn == "right":
            self.kc = (self.kc + 1) % 10
        elif btn == "mid":
            key = KEYS[self.kr][self.kc]
            if key == "spc":
                self.query += " "
            elif key == "del":
                self.query = self.query[:-1]
            elif key == "esc":
                self.mode, self.sel = "topics", len(TOPICS)
            elif key == "go":
                self.run_search()
            else:
                self.query += key.lower()

    def run_search(self):
        if not self.query.strip():
            show_toast("type something first")
            return
        self.loading = True
        redraw.set()
        try:
            self.shown_query = self.query
            results = self.search(self.query)
            fixed = correct_query(self.query)
            if fixed != self.query:                  # likely typo: search the fix too
                better = self.search(fixed)
                seen = {p for _, p in better}
                results = better + [r for r in results if r[1] not in seen]
                self.shown_query = fixed
                show_toast("did you mean: " + fixed)
            self.results = results[:20]
            self.mode, self.sel = "results", (1 if self.results else 0)
        except Exception as e:
            print("search error:", e)
            show_toast("search error")
        finally:
            self.loading = False
            redraw.set()

    def open(self, get_entry, back):
        self.loading = True
        redraw.set()
        try:
            entry = get_entry()
            if entry is None:
                show_toast("not found")
                return
            while entry.is_redirect:          # e.g. "CPR" -> "Cardiopulmonary resuscitation"
                entry = entry.get_redirect_entry()
            html = bytes(entry.get_item().content).decode("utf-8", "replace")
            self.title = entry.title
            self.lines = wrap(html_to_text(html), SMALL, W - 20)
            self.top, self.mode, self.back = 0, "reading", back
        except Exception as e:
            print("wiki error:", e)
            show_toast("wiki error")
        finally:
            self.loading = False
            redraw.set()

screens = [Home(), Messages(), Nav(), Weather(), Wiki()]
current = 0

def mark_press():
    if not perf.get("press_t"):
        perf["press_t"] = time.perf_counter()     # the next frame sent will close this

def move(step):
    global current
    mark_press()
    current = (current + step) % len(screens)
    redraw.set()

def press(btn):
    mark_press()
    try:
        screens[current].press(btn)
    except Exception as e:
        print("button error:", e)
    redraw.set()

def side(btn, step):
    """Left/right go to the screen if it wants them (keyboard), otherwise switch screens.
    Returns True if holding should keep repeating."""
    if getattr(screens[current], "wants_lr", lambda: False)():
        press(btn)
        return True
    move(step)
    return False                      # don't fly through screens while holding

def repeating(button, action, delay=0.4, rate=0.12):
    """Hold to repeat: one step now, then after `delay` s keep stepping every `rate` s."""
    def run():
        if not action():
            return
        t0 = time.monotonic()
        while button.is_pressed and time.monotonic() - t0 < delay:
            time.sleep(0.01)
        while button.is_pressed:
            action()
            time.sleep(rate)
    button.when_pressed = lambda: threading.Thread(target=run, daemon=True).start()

# bounce_time is a "must stay steady this long" filter in lgpio: it delays EVERY
# press and release by that much. Joystick contacts settle in well under 5 ms.
btns = {pin: Button(pin, bounce_time=0.01) for pin in (5, 6, 12, 26)}
repeating(btns[5], lambda: press("up") or True)
repeating(btns[6], lambda: press("down") or True)
repeating(btns[12], lambda: side("left", -1))
repeating(btns[26], lambda: side("right", 1))

# MID: short press = this screen's action, hold 3 s = safe shutdown
shutting_down = False
mid_was_held = False
mid = Button(24, bounce_time=0.01, hold_time=3)

mid_down_at = 0.0               # when MID went down (0 = it's up)

def mid_pressed():
    global mid_down_at
    mid_down_at = time.monotonic()
    mark_press()
    redraw.set()                      # show the press NOW, even though we act on release

def draw_mid_feedback(d):
    """While MID is down: a bar along the bottom that fills over the 3 s hold.
    A tap shows a sliver of it, which says 'got it' right away."""
    if not mid_down_at or shutting_down:
        return
    frac = min(1.0, (time.monotonic() - mid_down_at) / 3)
    d.rectangle((0, H - 4, W, H - 1), fill=(40, 40, 40))
    d.rectangle((0, H - 4, max(8, int(W * frac)), H - 1), fill=WARN if frac > 0.33 else ACCENT)
    if frac > 0.33:
        d.text((W // 2, H - 8), "keep holding to shut down", font=TINY, fill=WARN, anchor="mb")

def mid_held():
    global mid_was_held, shutting_down
    mid_was_held = True
    shutting_down = True
    redraw.set()
    time.sleep(1.5)                   # let the main loop draw the goodbye screen
    subprocess.run(["sudo", "shutdown", "-h", "now"])

def mid_released():
    global mid_was_held, mid_down_at
    mid_down_at = 0.0
    redraw.set()
    if mid_was_held:
        mid_was_held = False
    else:
        press("mid")

mid.when_pressed = mid_pressed
mid.when_held = mid_held
mid.when_released = mid_released

# ---------- main loop ----------
display.init()
threading.Thread(target=sensor_thread, daemon=True).start()
threading.Thread(target=mesh_thread, daemon=True).start()
threading.Thread(target=ntfy_thread, daemon=True).start()
perf = {"press_t": 0.0, "lat": [], "t0": time.monotonic(), "cpu0": time.process_time(), "drawn": 0, "sent": 0,
        "bytes": 0, "draw_ms": 0.0, "show_ms": 0.0, "worst_ms": 0.0}

def perf_log(draw_ms, show_ms, nbytes):
    """Once a minute, one journal line: how many frames, how long they took, CPU use.
    Any single frame over 150 ms gets its own line."""
    p = perf
    p["drawn"] += 1
    p["sent"] += nbytes > 0
    p["bytes"] += nbytes
    p["draw_ms"] += draw_ms
    p["show_ms"] += show_ms
    p["worst_ms"] = max(p["worst_ms"], draw_ms + show_ms)
    if draw_ms + show_ms > 150:
        print(f"slow frame: draw {draw_ms:.0f} ms, show {show_ms:.0f} ms ({nbytes} B)")
    secs = time.monotonic() - p["t0"]
    if secs >= 60:
        n = p["drawn"]
        cpu = 100 * (time.process_time() - p["cpu0"]) / secs
        print(f"perf: {n} frames drawn, {p['sent']} sent, {p['bytes'] / 1e3 / max(p['sent'], 1):.0f} kB/frame, "
              f"draw {p['draw_ms'] / n:.0f} ms, show {p['show_ms'] / n:.0f} ms, "
              f"worst {p['worst_ms']:.0f} ms, app CPU {cpu:.0f}%")
        if p["lat"]:
            lat = sorted(p["lat"])
            print(f"perf: {len(lat)} presses, press->screen median {lat[len(lat) // 2]:.0f} ms, "
                  f"worst {lat[-1]:.0f} ms (+10 ms debounce)")
        perf.update(lat=[], t0=time.monotonic(), cpu0=time.process_time(), drawn=0, sent=0, bytes=0,
                    draw_ms=0.0, show_ms=0.0, worst_ms=0.0)

def screen_key(snapshot):
    """Everything that can change what's on screen. Same key = same picture, so skip drawing.
    The heading is rounded to the 1° the screen shows; otherwise sensor noise
    would change the key every 0.2 s."""
    s = dict(snapshot)
    if s["heading"] is not None:
        s["heading"] = round(s["heading"])
    now = time.monotonic()
    return (current, tuple(sorted((k, repr(v)) for k, v in s.items())), time.strftime("%H:%M"),
            now < toast["until"] and toast["text"], now < banner["until"] and banner["text"])

last_key, forced = None, True
try:
    while True:
        with lock:
            if isinstance(screens[current], Messages):
                state["unread"] = 0
            snapshot = dict(state)
        if shutting_down:
            img = Image.new("RGB", (W, H), (0, 0, 0))
            d = ImageDraw.Draw(img)
            d.text((W // 2, 90), "shutting down...", font=MED, fill=WARN, anchor="ma")
            d.text((W // 2, 130), "wait 15 s before unplugging", font=SMALL, fill=DIM, anchor="ma")
            display.show(img)
            redraw.wait(1)
            redraw.clear()
            continue
        key = screen_key(snapshot)
        if forced or key != last_key or mid_down_at:     # something changed: draw
            last_key = key
            t0 = time.perf_counter()
            img = Image.new("RGB", (W, H), (0, 0, 0))
            d = ImageDraw.Draw(img)
            screens[current].draw(d, snapshot)
            if time.monotonic() < toast["until"]:            # feedback popup
                d.rounded_rectangle((30, 194, W - 30, 224), radius=10, fill=(45, 45, 45))
                d.text((W // 2, 209), toast["text"], font=SMALL, fill=FG, anchor="mm")
            if time.monotonic() < banner["until"]:           # notification banner
                d.rounded_rectangle((8, 6, W - 8, 62), radius=12, fill=(30, 40, 60),
                                    outline=ACCENT, width=2)
                d.text((20, 12), banner["title"], font=SMALL, fill=ACCENT)
                d.text((20, 36), banner["text"][:32], font=SMALL, fill=FG)
            for i in range(len(screens)):                      # page dots
                x = W // 2 + (i - (len(screens) - 1) / 2) * 16
                d.ellipse((x - 3, 229, x + 3, 235), fill=FG if i == current else DIM)
            draw_mid_feedback(d)
            t1 = time.perf_counter()
            nbytes = display.show(img)
            if perf["press_t"]:                               # button -> pixels on the glass
                perf["lat"].append((time.perf_counter() - perf["press_t"]) * 1000)
                perf["press_t"] = 0.0
            perf_log((t1 - t0) * 1000, (time.perf_counter() - t1) * 1000, nbytes)
        # Sleep until a button/event wakes us, or 0.5 s to look for state changes.
        # While MID is down, tick fast so the hold bar fills smoothly.
        forced = redraw.wait(0.05 if mid_down_at else 0.5)
        redraw.clear()
except KeyboardInterrupt:
    pass
