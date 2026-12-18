#!/usr/bin/env python3
# TingyWatch app: background threads collect data, the main loop draws the top screen.
#
# Screens sit on a stack, like pages you open on top of each other:
#   Face -> Grid -> an app -> its sub-screens (thread, reply picker)
# MID opens something new (push), LEFT goes back one (pop). Drawing is all in ui.py.
import itertools, math, os, re, socket, subprocess, sys, threading, time
from collections import deque
from html.parser import HTMLParser
from PIL import Image, ImageDraw
from gpiozero import Button
import display, ui

# Under systemd, stdout is a pipe, so Python buffers prints in 8 KB blocks and log lines
# show up minutes late (or never). Line buffering sends each line to the journal right away.
sys.stdout.reconfigure(line_buffering=True)
from texmath import tex_to_text

W, H = ui.W, ui.H
REPLIES = ["OK", "On my way", "Where are you?", "Need help", "All good"]
HIST_FILE = os.path.expanduser("~/tingywatch/data/pressure.csv")
IDLE_SECS = 60                  # no input this long: go back to the face

# ---------- shared state: threads write it, screens read it ----------
# Conversations: "mesh" is the private channel, "claude" is pings from the Mac (ntfy).
# Each message is (hh:mm, sender, text); sender "me" = sent from the watch.
state = {"temp": None, "hum": None, "pres": None, "heading": None, "trend": None,
         "fix": False, "sats": 0, "lat": None, "lon": None, "mesh": "connecting", "batt": None,
         "convos": {"mesh": {"name": "#tingy", "msgs": (), "unread": 0, "seq": 0, "read_only": False},
                    "claude": {"name": "Claude", "msgs": (), "unread": 0, "seq": 0, "read_only": True}}}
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

msg_seq = itertools.count(1)

def add_msg(convo, sender, text, unread=True):
    """Append a message. Builds new dicts/tuples instead of changing the old ones, so a
    snapshot the main loop is drawing from can never change under it."""
    with lock:
        c = dict(state["convos"][convo])
        c["msgs"] = (c["msgs"] + ((time.strftime("%H:%M"), sender, text),))[-30:]
        c["unread"] += unread
        c["seq"] = next(msg_seq)                 # order across conversations (hh:mm ties)
        state["convos"] = dict(state["convos"], **{convo: c})
    redraw.set()

def mark_read(convo):
    with lock:
        if state["convos"][convo]["unread"]:
            state["convos"] = dict(state["convos"], **{convo: dict(state["convos"][convo], unread=0)})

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
        name = user.get("shortName", sender)
        text = packet.get("decoded", {}).get("text", "")
        add_msg("mesh", name, text)
        show_banner(name, text)
        buzz()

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
                    add_msg("claude", sender, text)
                    show_banner(sender, text)
                    buzz()
        except Exception as e:
            print("ntfy:", type(e).__name__)          # never print the URL: it holds the topic
        time.sleep(wait)
        wait = min(wait * 2, 60)                      # 2, 4, 8 ... 60 s between retries

# ---------- screen stack ----------
# Every screen has draw(img, d, s) and press(btn). press returns True if it used the
# button; an unused LEFT means "back", so the stack pops.
stack = []

def push(screen):
    stack.append(screen)

def pop():
    if len(stack) > 1:
        stack.pop()

def newest_unread(s):
    """(convo id, sender, text) of the newest unread message, or None."""
    best = None
    for cid, c in s["convos"].items():
        if c["unread"] and c["msgs"] and (best is None or c["seq"] > best[0]):
            best = (c["seq"], cid) + c["msgs"][-1][1:]
    return best and best[1:]

class Face:
    def draw(self, img, d, s):
        u = newest_unread(s)
        ui.draw_face(img, d, dict(s, storm=storm(s["trend"])), now_playing=None,
                     latest=u and (u[1], u[2]))
    def press(self, btn):
        if btn == "mid":
            push(Grid())
        elif btn == "right":                         # jump to the newest unread conversation
            with lock:
                u = newest_unread(state)
            if u:
                push(Conversations(select=u[0]))
                push(Thread(u[0]))
        return btn != "left"

class Grid:
    def __init__(self):
        self.sel = 0
    def draw(self, img, d, s):
        ui.draw_grid(img, d, dict(s, unread=sum(c["unread"] for c in s["convos"].values())), self.sel)
    def press(self, btn):
        r, c = divmod(self.sel, 2)
        if btn == "left":
            if c == 0:
                return False                         # left column: back to the face
            c = 0
        elif btn == "right":
            c = 1
        elif btn == "up":
            r = 0
        elif btn == "down":
            r = 1
        elif btn == "mid":
            push([Conversations, Music, Compass, Wiki][self.sel]())
            return True
        self.sel = r * 2 + c
        return True

class Conversations:
    ORDER = ("mesh", "claude")
    def __init__(self, select=None):
        self.sel = self.ORDER.index(select) if select in self.ORDER else 0
    def rows(self, s):
        out = []
        for cid in self.ORDER:
            c = s["convos"][cid]
            t, sender, text = c["msgs"][-1] if c["msgs"] else ("", "", "No messages yet")
            last = text if not sender or cid == "claude" else f"{'You' if sender == 'me' else sender}: {text}"
            out.append((c["name"], last, t, c["unread"] > 0, c["read_only"]))
        return out
    def draw(self, img, d, s):
        ui.draw_conversations(img, d, self.rows(s), self.sel)
    def press(self, btn):
        if btn == "up":
            self.sel = max(0, self.sel - 1)
        elif btn == "down":
            self.sel = min(len(self.ORDER) - 1, self.sel + 1)
        elif btn == "mid":
            push(Thread(self.ORDER[self.sel]))
        return btn != "left"

class Thread:
    def __init__(self, cid):
        self.cid, self.back = cid, 0                 # back = how many newest messages are scrolled off
    def draw(self, img, d, s):
        c = s["convos"][self.cid]
        mark_read(self.cid)                          # you're looking at it
        msgs = c["msgs"][:len(c["msgs"]) - self.back]
        if not msgs:
            ui.title(img, d, c["name"])
            ui.txt(d, (W // 2, 104), "No messages yet", 16, "Medium", ui.GRAY, "m")
            ui.hint(d, "◂ back" + ("" if c["read_only"] else "     MID send"))
            return
        ui.draw_thread(img, d, c["name"], msgs, c["read_only"])
    def press(self, btn):
        with lock:
            c = state["convos"][self.cid]
        if btn == "up":
            self.back = min(max(0, len(c["msgs"]) - 1), self.back + 1)
        elif btn == "down":
            self.back = max(0, self.back - 1)
        elif btn == "mid":
            if c["read_only"]:
                show_toast("read-only")
            else:
                push(ReplyPicker(self.cid))
        return btn != "left"

class ReplyPicker:
    def __init__(self, cid):
        self.cid, self.sel = cid, 0
    def draw(self, img, d, s):
        ui.draw_reply_picker(img, d, s["convos"][self.cid]["name"], REPLIES, self.sel)
    def press(self, btn):
        if btn == "up":
            self.sel = max(0, self.sel - 1)
        elif btn == "down":
            self.sel = min(len(REPLIES) - 1, self.sel + 1)
        elif btn == "mid":
            self.send(REPLIES[self.sel])
        return btn != "left"
    def send(self, text):
        # Only the mesh conversation can send. The Claude thread never gets here
        # (Thread doesn't open a picker for it), and this check makes sure of it.
        if self.cid != "mesh":
            return
        if not iface:
            show_toast("Mesh offline")
            return
        try:
            iface.sendText(text)
            add_msg("mesh", "me", text, unread=False)
            show_toast("Sent")
            pop()                                    # back to the thread
        except Exception as e:
            print("send error:", e)
            show_toast("Send failed")

class Music:
    """Empty until Bluetooth (step 6, Apple Media Service) gives it something to show."""
    stays = True                                     # idle timeout leaves it open
    def draw(self, img, d, s):
        ui.draw_music(img, d)
    def press(self, btn):
        return btn != "left"

class Compass:
    @property
    def stays(self):               # idle timeout mustn't leave calibration running
        return mag_cal["on"]

    def __init__(self):
        self.show_coords = False
        self.wp = load_floats(WP_FILE, 2)            # saved spot [lat, lon], or None

    def draw(self, img, d, s):
        dist = brg = None
        if self.wp and s["fix"] and s["lat"] is not None:
            dist = fmt_dist(haversine(s["lat"], s["lon"], *self.wp))
            brg = bearing(s["lat"], s["lon"], *self.wp)
        ui.draw_compass(img, d, s, wp_dist=dist, wp_brg=brg, show_coords=self.show_coords,
                        calibrating=mag_cal["on"], wp_saved=bool(self.wp))

    def press(self, btn):
        if mag_cal["on"]:
            if btn == "up":
                self.finish_calibration()
            elif btn == "left":                      # leave calibration without saving
                mag_cal["on"] = False
                show_toast("Calibration cancelled")
            return True
        if btn == "mid":
            self.show_coords = not self.show_coords
        elif btn == "down":
            with lock:
                fix, lat, lon = state["fix"], state["lat"], state["lon"]
            if not fix:
                show_toast("Need a GPS fix first")
            else:
                self.wp = [lat, lon]
                save_floats(WP_FILE, self.wp)
                show_toast("Spot saved")
        elif btn == "up":
            mag_cal.update(on=True, lo=None, hi=None)
        return btn != "left"

    def finish_calibration(self):
        mag_cal["on"] = False
        lo, hi = mag_cal["lo"], mag_cal["hi"]
        if lo and hi:
            mag_cal["offset"] = [(a + b) / 2 for a, b in zip(lo, hi)]   # center of the sphere
            save_floats(CAL_FILE, mag_cal["offset"])
            show_toast("Compass calibrated")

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
    """Turns an article's HTML into plain text: keep paragraphs, drop tables/citations.
    Section headings come out as lines starting with \\x01, which ui.wrap keeps whole."""
    SKIP = {"style", "script", "table", "sup", "figure", "head", "h1"}   # h1 = the title, already in the header
    BLOCK = {"p", "li", "h2", "h3", "h4", "br", "div"}
    NOISE = {"hatnote", "shortdescription", "dablink"}   # "X redirects here", "For other uses..."
    HEAD = {"h2", "h3", "h4"}
    def __init__(self):
        super().__init__()
        self.parts, self.skip = [], 0
        self.divs = []               # per open <div>: is it a hatnote we're skipping?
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
        if tag == "div":
            noise = bool(self.NOISE & set((dict(attrs).get("class") or "").split()))
            self.divs.append(noise)
            self.skip += noise
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK and not self.skip:
            self.parts.append("\n")
            if tag in self.HEAD:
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
        elif tag in self.BLOCK and not self.skip:
            self.parts.append("\n")
    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)

INVISIBLE = dict.fromkeys(map(ord, "\u00ad\u200b\u200c\u200d\u2060\ufeff"))  # zero-width chars: fonts draw them as boxes

def html_to_text(html):
    p = TextOnly()
    p.feed(html)
    text = "".join(p.parts).translate(INVISIBLE)
    paras = [" ".join(chunk.split()).replace("\x01 ", "\x01") for chunk in text.split("\n")]
    return "\n".join(x for x in paras if x and x != "\x01")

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
READER_LINES = 8                  # lines per screen in the reader

class Wiki:
    """One screen with its own levels: topics -> articles -> reading, and
    topics -> keyboard -> results -> reading. LEFT goes up one level."""
    def __init__(self):
        self.zim = None
        self.mode = "topics"       # topics/articles/keyboard/results/reading
        self.sel, self.top = 0, 0
        self.topic, self.title, self.lines = None, "", []
        self.query, self.shown_query, self.kr, self.kc, self.results = "", "", 0, 0, []
        self.back = "articles"     # where LEFT goes from an article
        self.loading = False

    @property
    def stays(self):               # idle timeout leaves an open article alone
        return self.mode == "reading"

    def wants_lr(self):
        return self.mode == "keyboard"   # keyboard takes over left/right (and repeats them)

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
            return list(TOPICS) + ["Search…"]
        if self.mode == "results":
            return [t for t, _ in self.results]
        return TOPICS[self.topic]

    # ---------- drawing ----------
    def draw(self, img, d, s):
        if self.loading:
            ui.draw_wiki_list(img, d, "Wiki", [], 0, loading=True)
        elif self.mode == "reading":
            ui.draw_reader(img, d, self.title, self.lines, self.top, READER_LINES)
        elif self.mode == "keyboard":
            ui.draw_keyboard(img, d, self.query, KEYS, self.kr, self.kc)
        else:
            heading = {"topics": "Wiki", "articles": self.topic, "results": f"“{self.shown_query}”"}[self.mode]
            ui.draw_wiki_list(img, d, heading, self.items(), self.sel, empty="No results")

    # ---------- buttons ----------
    def press(self, btn):
        if self.loading:
            return True
        if self.mode == "reading":
            if btn == "up":
                self.top = max(0, self.top - 6)
            elif btn == "down":
                self.top = min(max(0, len(self.lines) - READER_LINES), self.top + 6)
            elif btn == "left":
                self.mode = self.back
            return True
        if self.mode == "keyboard":
            self.press_key(btn)
            return True
        n = len(self.items())
        if btn == "left":
            if self.mode == "topics":
                return False                         # leave the wiki
            if self.mode == "results":
                self.mode = "keyboard"
            else:
                self.mode, self.sel = "topics", list(TOPICS).index(self.topic)
        elif btn == "up" and n:
            self.sel = (self.sel - 1) % n
        elif btn == "down" and n:
            self.sel = (self.sel + 1) % n
        elif btn == "mid" and n:
            choice = self.items()[self.sel]
            if self.mode == "topics":
                if choice == "Search…":
                    self.mode, self.kr, self.kc = "keyboard", 0, 0
                else:
                    self.topic, self.mode, self.sel = choice, "articles", 0
            elif self.mode == "results":
                path = self.results[self.sel][1]
                self.open(lambda: self.archive().get_entry_by_path(path), back="results")
            else:
                self.open(lambda: self.find(choice), back="articles")
        return True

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
            show_toast("Type something first")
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
                show_toast("Did you mean: " + fixed)
            self.results = results[:20]
            self.mode, self.sel = "results", 0
        except Exception as e:
            print("search error:", e)
            show_toast("Search error")
        finally:
            self.loading = False
            redraw.set()

    def open(self, get_entry, back):
        self.loading = True
        redraw.set()
        try:
            entry = get_entry()
            if entry is None:
                show_toast("Not found")
                return
            while entry.is_redirect:          # e.g. "CPR" -> "Cardiopulmonary resuscitation"
                entry = entry.get_redirect_entry()
            html = bytes(entry.get_item().content).decode("utf-8", "replace")
            self.title = entry.title
            self.lines = ui.wrap(html_to_text(html), ui.font(15), W - 32)
            self.top, self.mode, self.back = 0, "reading", back
        except Exception as e:
            print("wiki error:", e)
            show_toast("Wiki error")
        finally:
            self.loading = False
            redraw.set()

# ---------- buttons ----------
perf = {"press_t": 0.0, "lat": [], "t0": time.monotonic(), "cpu0": time.process_time(), "drawn": 0, "sent": 0,
        "bytes": 0, "draw_ms": 0.0, "show_ms": 0.0, "worst_ms": 0.0}
last_input = time.monotonic()
booting = threading.Event()       # set while the self-test screen is up
boot_skip = threading.Event()     # a button during the self-test

def mark_press():
    global last_input
    last_input = time.monotonic()
    if not perf.get("press_t"):
        perf["press_t"] = time.perf_counter()     # the next frame sent will close this

def press(btn):
    """Give the button to the top screen. An unused LEFT = back."""
    mark_press()
    if booting.is_set():
        boot_skip.set()
        return
    try:
        used = stack[-1].press(btn)
        if btn == "left" and not used:
            pop()
    except Exception as e:
        print("button error:", e)
    redraw.set()

def side(btn):
    """Left/right. Returns True if holding should keep repeating: only on the keyboard,
    so holding LEFT can't fly back through several screens."""
    press(btn)
    return bool(stack and getattr(stack[-1], "wants_lr", lambda: False)())

def repeating(button, action, delay=0.4, rate=0.12):
    """Hold to repeat: one step now, then after `delay` s keep stepping every `rate` s."""
    def run():
        if not action():
            return
        t0 = time.monotonic()
        while button.is_pressed and time.monotonic() - t0 < delay:
            time.sleep(0.01)
        while button.is_pressed and action():
            time.sleep(rate)
    button.when_pressed = lambda: threading.Thread(target=run, daemon=True).start()

# bounce_time is a "must stay steady this long" filter in lgpio: it delays EVERY
# press and release by that much. Joystick contacts settle in well under 5 ms.
btns = {pin: Button(pin, bounce_time=0.01) for pin in (5, 6, 12, 26)}
repeating(btns[5], lambda: press("up") or True)
repeating(btns[6], lambda: press("down") or True)
repeating(btns[12], lambda: side("left"))
repeating(btns[26], lambda: side("right"))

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

# ---------- boot self-test ----------
def i2c_reg(i2c, addr, reg):
    """Read one register byte from an I2C chip (for WHO_AM_I / chip id checks)."""
    buf = bytearray(1)
    while not i2c.try_lock():
        time.sleep(0.001)
    try:
        i2c.writeto_then_readfrom(addr, bytes([reg]), buf)
    finally:
        i2c.unlock()
    return buf[0]

def check_radio():
    """meshtasticd owns SPI1, so don't touch the radio: ask the service and its log."""
    if subprocess.run(["systemctl", "is-active", "--quiet", "meshtasticd"]).returncode:
        return False, "meshtasticd not running"
    log = subprocess.run(["journalctl", "-u", "meshtasticd", "-b", "--no-pager", "-o", "cat"],
                         capture_output=True, text=True, timeout=5).stdout
    return ("RF95 init success" in log), ("RF95 ok" if "RF95 init success" in log else "no RF95 init in log")

def check_bme(i2c):
    if i2c_reg(i2c, 0x77, 0xD0) != 0x60:
        return False, "wrong chip id"
    from adafruit_bme280 import basic as adafruit_bme280
    return True, f"{adafruit_bme280.Adafruit_BME280_I2C(i2c).temperature:.1f} °C"

def check_compass(i2c):
    mag_ok = i2c_reg(i2c, 0x1E, 0x4F) == 0x40         # LIS2MDL WHO_AM_I
    acc_ok = i2c_reg(i2c, 0x19, 0x0F) == 0x33         # LSM303AGR accel WHO_AM_I
    return mag_ok and acc_ok, "magnetometer + accel" if mag_ok and acc_ok else \
        ("no magnetometer" if not mag_ok else "no accelerometer")

def check_gps(i2c):
    while not i2c.try_lock():
        time.sleep(0.001)
    try:
        found = 0x10 in i2c.scan()
    finally:
        i2c.unlock()
    return found, "found at 0x10" if found else "not found at 0x10"

def check_mesh():
    with socket.create_connection(("localhost", 4403), timeout=2):
        return True, "port 4403 open"

def check_wifi():
    ip = subprocess.run(["ip", "-4", "-o", "addr", "show", "wlan0"], capture_output=True, text=True).stdout
    if "inet " not in ip:
        return False, "no network"
    with socket.create_connection(("ntfy.sh", 443), timeout=3):
        return True, "online"

def boot_selftest():
    """Run each check and redraw after each one, so you watch it go down the list."""
    booting.set()
    results = []
    def draw(done=False):
        img = Image.new("RGB", (W, H), ui.BG)
        ui.draw_boot(img, ImageDraw.Draw(img), results, done)
        display.show(img)
    i2c = None
    checks = [("Display", lambda: (True, "ST7789 320×240")),
              ("Radio", check_radio),
              ("BME280", lambda: check_bme(i2c)),
              ("Compass", lambda: check_compass(i2c)),
              ("GPS", lambda: check_gps(i2c)),
              ("Mesh", check_mesh),
              ("WiFi", check_wifi)]
    try:
        import board
        i2c = board.I2C()
    except Exception as e:
        print("selftest: no I2C:", e)
    draw()
    for name, fn in checks:
        try:
            ok, detail = fn()
        except Exception as e:
            ok, detail = False, type(e).__name__
        results.append((name, ok, detail))
        print(f"selftest: {name} {'ok' if ok else 'FAIL'} ({detail})")
        draw()
    draw(done=True)
    # Draw the main screens once off-screen: fills the glyph, text and sprite caches,
    # so the first real frames are fast (a cold face takes ~190 ms, a warm one ~4 ms).
    t0 = time.perf_counter()
    kb = Wiki()
    kb.mode = "keyboard"
    for scr in (Face(), Grid(), Conversations(), Compass(), kb):
        img = Image.new("RGB", (W, H), ui.BG)
        try:
            with lock:
                s = dict(state)
            scr.draw(img, ImageDraw.Draw(img), s)
        except Exception as e:
            print("warmup:", type(e).__name__, e)
    print(f"selftest: caches warmed in {(time.perf_counter() - t0) * 1000:.0f} ms")
    fails = sum(not ok for _, ok, _ in results)
    boot_skip.wait(15 if fails else 3)           # any button continues; longer if something failed
    booting.clear()

# ---------- main loop ----------
display.init()
push(Face())
boot_selftest()
threading.Thread(target=sensor_thread, daemon=True).start()
threading.Thread(target=mesh_thread, daemon=True).start()
threading.Thread(target=ntfy_thread, daemon=True).start()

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
    return (len(stack), id(stack[-1]), tuple(sorted((k, repr(v)) for k, v in s.items())),
            time.strftime("%H:%M"), now < toast["until"] and toast["text"],
            now < banner["until"] and banner["text"])

last_key, forced = None, True
try:
    while True:
        # Idle: after a minute without input, go back to the face, unless you're
        # reading an article or on the music screen.
        if len(stack) > 1 and time.monotonic() - last_input > IDLE_SECS \
                and not getattr(stack[-1], "stays", False):
            del stack[1:]
            forced = True
        with lock:
            snapshot = dict(state)
        if shutting_down:
            img = Image.new("RGB", (W, H), ui.BG)
            ui.draw_shutdown(img, ImageDraw.Draw(img))
            display.show(img)
            redraw.wait(1)
            redraw.clear()
            continue
        key = screen_key(snapshot)
        if forced or key != last_key or mid_down_at:     # something changed: draw
            last_key = key
            t0 = time.perf_counter()
            img = Image.new("RGB", (W, H), ui.BG)
            d = ImageDraw.Draw(img)
            try:
                stack[-1].draw(img, d, snapshot)
            except Exception as e:                        # a drawing bug shouldn't kill the watch
                print("draw error:", type(e).__name__, e)
            now = time.monotonic()
            if now < toast["until"]:
                ui.draw_toast(img, d, toast["text"])
            if now < banner["until"]:
                ui.draw_banner(img, d, banner["title"], banner["text"])
            if mid_down_at:
                ui.draw_mid_hold(img, d, min(1.0, (now - mid_down_at) / 3))
            t1 = time.perf_counter()
            nbytes = display.show(img)
            if perf["press_t"]:                               # button -> pixels on the glass
                perf["lat"].append((time.perf_counter() - perf["press_t"]) * 1000)
                perf["press_t"] = 0.0
            perf_log((t1 - t0) * 1000, (time.perf_counter() - t1) * 1000, nbytes)
        # Sleep until a button/event wakes us, or 0.5 s to look for state changes.
        # While MID is down, tick fast so the hold dots fill smoothly.
        forced = redraw.wait(0.05 if mid_down_at else 0.5)
        redraw.clear()
except KeyboardInterrupt:
    pass
