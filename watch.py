#!/usr/bin/env python3
# TingyWatch app: background threads collect data, the main loop draws the top screen.
#
# Screens sit on a stack, like pages you open on top of each other:
#   Face -> Grid -> an app -> its sub-screens (thread, reply picker)
# MID opens something new (push), LEFT goes back one (pop). Drawing is all in ui.py.
import itertools, json, math, os, socket, subprocess, sys, threading, time
from collections import deque
from PIL import Image, ImageDraw
from gpiozero import Button
import bt, display, ui, wifi

# Under systemd, stdout is a pipe, so Python buffers prints in 8 KB blocks and log lines
# show up minutes late (or never). Line buffering sends each line to the journal right away.
sys.stdout.reconfigure(line_buffering=True)

W, H = ui.W, ui.H
REPLIES = ["OK", "On my way", "Where are you?", "Need help", "All good"]
HIST_FILE = os.path.expanduser("~/tingywatch/data/pressure.csv")
IDLE_SECS = 60                  # no input this long: go back to the face

# ---------- shared state: threads write it, screens read it ----------
# Conversations: "mesh" is the private channel, "claude" is pings from the Mac (ntfy).
# Each message is (hh:mm, sender, text); sender "me" = sent from the watch.
state = {"temp": None, "hum": None, "pres": None, "heading": None, "trend": None,
         "fix": False, "sats": 0, "lat": None, "lon": None, "mesh": "connecting", "batt": None,
         "wifi": None,                  # name of the WiFi network we're on, or None
         # Bluetooth (bt.py fills these): "connected"/"paired"/None, the phone's name,
         # now playing (dict or None), pairing progress, and whether the adapter is up
         "bt": None, "phone": None, "music": None, "pair": {"state": None}, "bt_up": False,
         "convos": {"mesh": {"name": "#tingy", "msgs": (), "unread": 0, "seq": 0, "read_only": False},
                    "claude": {"name": "Claude", "msgs": (), "unread": 0, "seq": 0, "read_only": True}}}
lock = threading.Lock()
redraw = threading.Event()      # set this to wake the main loop immediately
iface = None
toast = {"text": "", "until": 0.0}
banner = {"title": "", "text": "", "until": 0.0}

def bt_changed(snap):
    """bt.py calls this (from its own thread) when something to show changed."""
    with lock:
        state.update(snap)
    redraw.set()

phone = bt.Bluetooth(bt_changed)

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

# ---------- battery (MAX17048 fuel gauge) ----------
BATT_EVERY = 10       # seconds between readings
BATT_LOW_PCT = 5      # % : shut down at or below this...
BATT_DRAIN = -1.0     # %/hour : ...but only if the charge is really going down
BATT_FLOOR_V = 3.2    # volts : nearly empty whatever the % says; only charging stops this one
BATT_CHARGING = 1.0   # %/hour : at or above this, it's charging
BATT_JUMP_V = 0.05    # volts : a rise this big means a charger was probably just plugged in
BATT_LOW_COUNT = 18   # low readings in a row before shutting down (18 x 10 s = 3 min)

class LowBattery:
    """Counts low readings in a row. No hardware in here, so it can be tested on the Mac."""
    def __init__(self):
        self.count, self.start_v = 0, 0.0

    def reset(self):
        self.count = 0

    def update(self, pct, volts, rate):
        """Add one reading (rate in %/hour, + = charging). True = time to shut down."""
        low = (pct <= BATT_LOW_PCT and rate <= BATT_DRAIN) or \
              (volts <= BATT_FLOOR_V and rate < BATT_CHARGING)
        if not low:
            self.reset()
            return False
        # The gauge's rate is smoothed, so it lags after plugging in, but the voltage jumps
        # right away. Start over then, to give the rate time to catch up.
        if self.count == 0 or volts - self.start_v >= BATT_JUMP_V:
            self.count, self.start_v = 0, volts
        self.count += 1
        return self.count >= BATT_LOW_COUNT

def open_gauge(i2c):
    """The fuel gauge, or None if it (or its library) is missing."""
    try:
        import adafruit_max1704x
        return adafruit_max1704x.MAX17048(i2c)
    except Exception as e:
        print("battery: no fuel gauge:", type(e).__name__, e)
        return None

def read_gauge(gauge):
    """(percent, volts, %/hour). Raises if the read fails or makes no sense."""
    pct, volts, rate = gauge.cell_percent, gauge.cell_voltage, gauge.charge_rate
    if not 2.5 <= volts <= 4.5:                        # not a LiPo voltage: a garbled read
        raise ValueError(f"impossible voltage {volts:.2f}")
    return min(100.0, max(0.0, pct)), volts, rate      # the gauge can go a bit over 100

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
    gauge = open_gauge(i2c)
    low_batt = LowBattery()
    last_batt = last_batt_log = -math.inf
    last_fast = last_slow = 0
    hx = hy = None
    while True:
        # Battery first, in its own try: a broken compass can't block the low-battery
        # shutdown, and a broken gauge can't block the compass.
        if gauge and time.monotonic() - last_batt >= BATT_EVERY:
            last_batt = time.monotonic()
            try:
                pct, volts, rate = read_gauge(gauge)
                batt, empty = round(pct), low_batt.update(pct, volts, rate)
                if last_batt - last_batt_log >= 60:
                    last_batt_log = last_batt
                    print(f"battery: {pct:.1f}% {volts:.2f} V {rate:+.1f} %/h, low count {low_batt.count}")
            except Exception as e:
                batt, empty = None, False
                low_batt.reset()                       # "in a row" means no gaps
                print("battery error:", type(e).__name__, e)
            with lock:
                state["batt"] = batt
            if empty and not shutting_down:
                print("battery: empty, shutting down")
                safe_shutdown()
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

    class TCP(meshtastic.tcp_interface.TCPInterface):
        """Fix for a bug in meshtastic 2.6.0: when meshtasticd closes the connection
        (it allows ONE API client and drops the old one when a new one connects, or it
        restarted), recv() returns b"" forever. The library's reader loop treats that as
        "no data yet" and spins at 100% CPU without ever reporting the connection lost.
        Empty bytes from a blocking socket can only mean the other side hung up, so turn
        it into an error: the library then cleans up and publishes connection.lost."""
        def _readBytes(self, length):
            b = super()._readBytes(length)
            if b == b"":
                raise ConnectionResetError("meshtasticd closed the connection")
            return b

    pub.subscribe(on_text, "meshtastic.receive.text")
    pub.subscribe(on_lost, "meshtastic.connection.lost")
    while True:
        try:
            lost.clear()
            iface = TCP("localhost")
            with lock: state["mesh"] = "ok"
            lost.wait()                   # sleep until the connection drops
        except Exception as e:
            print("mesh error:", e)
        print("mesh: disconnected, reconnecting in 5 s")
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
        m = s["music"]
        ui.draw_face(img, d, dict(s, storm=storm(s["trend"])),
                     now_playing=(m["title"], m["artist"]) if m and m["title"] else None,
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
        cols, n = ui.GRID_COLS, len(ui.APPS)
        r, c = divmod(self.sel, cols)
        if btn == "left":
            if c == 0:
                return False                         # left column: back to the face
            c -= 1
        elif btn == "right":
            c = min(c + 1, cols - 1)
        elif btn == "up":
            r = max(0, r - 1)
        elif btn == "down":
            r = min(r + 1, (n - 1) // cols)
        elif btn == "mid":
            push([Conversations, Music, Compass, Wiki, Settings][self.sel]())
            return True
        self.sel = min(r * cols + c, n - 1)          # the empty 6th slot snaps to the last app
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
    """Now playing on the iPhone (Apple Media Service, bt.py). MID play/pause, UP previous,
    DOWN next, RIGHT volume (then UP/DOWN, and LEFT/RIGHT/MID to leave volume)."""
    stays = True                                     # idle timeout leaves it open
    def __init__(self):
        self.vol_mode = False

    def tick(self):
        """Part of the redraw key: the whole second we're at, so the progress bar and
        times move once a second while playing (and not at all when paused)."""
        with lock:
            m = state["music"]
        return int(phone.position(m)) if m and m["playing"] else None

    def draw(self, img, d, s):
        m = s["music"]
        if not (m and m["title"]):
            self.vol_mode = False
            ui.draw_music(img, d, phone=s["bt"])
            return
        ui.draw_music(img, d, (m["title"], m["artist"], m["album"]), m["playing"],
                      phone.position(m), m["dur"], volume=m["volume"], vol_mode=self.vol_mode, phone=s["bt"])

    def press(self, btn):
        with lock:
            m = state["music"]
        if not (m and m["title"]):
            return btn != "left"
        if self.vol_mode:
            if btn in ("up", "down"):
                phone.command("vol_up" if btn == "up" else "vol_down")
            else:
                self.vol_mode = False                # LEFT, RIGHT or MID: back to the controls
            return True
        if btn == "mid":
            phone.command("toggle")
        elif btn == "up":
            phone.command("prev")
        elif btn == "down":
            phone.command("next")
        elif btn == "right":
            self.vol_mode = True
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

# ---------- settings: WiFi ----------
def wifi_status_thread():
    """Every 10 s: which network are we on? For the face's WiFi icon and the Settings row."""
    while True:
        cur = wifi.current()
        with lock:
            changed = state["wifi"] != (cur and cur[0])
            state["wifi"] = cur and cur[0]
        if changed:
            redraw.set()
        time.sleep(10)

class Settings:
    def __init__(self):
        self.sel = 0
    def draw(self, img, d, s):
        bt_value = s["phone"] if s["phone"] else ("Not paired" if s["bt_up"] else "Off")
        ui.draw_settings(img, d, [("wifi", "WiFi", s["wifi"] or "Not connected"),
                                  ("bluetooth", "Bluetooth", bt_value)], self.sel)
    def press(self, btn):
        if btn == "up":
            self.sel = max(0, self.sel - 1)
        elif btn == "down":
            self.sel = min(1, self.sel + 1)
        elif btn == "mid":
            push(WifiScreen() if self.sel == 0 else BluetoothScreen())
        return btn != "left"

# ---------- settings: Bluetooth ----------
class BluetoothScreen:
    """The paired phone (if any), then: pair a phone / forget it."""
    def __init__(self):
        self.sel = 0
    def options(self, s):
        if s["phone"]:
            return [("phone", "Pair a different phone"), ("trash", "Forget this phone")]
        return [("phone", "Pair a phone")]
    def draw(self, img, d, s):
        opts = self.options(s)
        self.sel = min(self.sel, len(opts) - 1)
        ui.draw_bluetooth(img, d, s["phone"], s["bt"], opts, self.sel)
    def press(self, btn):
        with lock:
            s = dict(state)
        n = len(self.options(s))
        if btn == "up":
            self.sel = max(0, self.sel - 1)
        elif btn == "down":
            self.sel = min(n - 1, self.sel + 1)
        elif btn == "mid":
            if not s["bt_up"]:
                show_toast("Bluetooth isn't ready")
            elif self.sel == 0:
                phone.start_pairing()
                push(PairScreen())
            else:
                phone.forget()
                show_toast("Phone forgotten")
        return btn != "left"

class PairScreen:
    """Pair mode (2 minutes): wait for the iPhone, then show the 6-digit code to compare.
    MID = the codes match. LEFT = no / cancel. Leaving turns pair mode off."""
    stays = True
    def tick(self):
        with lock:
            p = state["pair"]
        return int(p.get("until", 0) - time.monotonic()) if p["state"] in ("waiting", "confirm") else None
    def draw(self, img, d, s):
        p = s["pair"]
        st = p["state"] or "failed"                  # None here = pair mode ran out
        left = max(0, int(p["until"] - time.monotonic())) if st in ("waiting", "confirm") else None
        ui.draw_pairing(img, d, st, p.get("passkey"), p.get("phone") or "", left)
    def press(self, btn):
        with lock:
            st = state["pair"]["state"]
        if st == "confirm" and btn in ("mid", "left"):
            phone.answer(btn == "mid")
            return True
        if btn == "left":
            phone.stop_pairing()
            return False
        return True

class WifiScreen:
    """The network you're on (sel = -1), then networks in range (sel 0..), strongest first.
    Scans in a background thread every 15 s while this screen is on top of the stack."""
    def __init__(self):
        self.current, self.nets, self.saved = None, [], {}
        self.sel, self.scanning = 0, True             # "Scanning…" until the first list is in
        threading.Thread(target=self.scan_loop, daemon=True).start()

    def scan_loop(self):
        self.scan(rescan=False)                      # NetworkManager's last scan: instant
        for _ in range(20):                          # the thread starts before push(); wait for it
            if self in stack:
                break
            time.sleep(0.05)
        while self in stack:                         # stops once you leave the WiFi screen
            if stack[-1] is self:                    # not while a password or menu is on top
                self.scan(rescan=True)
            for _ in range(15):
                time.sleep(1)
                if self not in stack:
                    return

    def scan(self, rescan=True):
        self.scanning = rescan
        redraw.set()
        try:
            saved, cur = wifi.saved(), wifi.current()
            nets = wifi.scan(rescan)
            self.saved, self.current = saved, cur
            self.nets = [n for n in nets if not cur or n[0] != cur[0]]
            self.sel = max(-1 if cur else 0, min(self.sel, len(self.nets) - 1))
            with lock:
                state["wifi"] = cur and cur[0]
        except Exception as e:
            print("wifi scan error:", type(e).__name__)
        finally:
            self.scanning = False
            redraw.set()

    def draw(self, img, d, s):
        rows = [(ssid, sig, secured, ssid in self.saved) for ssid, sig, secured, _ in self.nets]
        ui.draw_wifi(img, d, self.current, rows, self.sel, scanning=self.scanning)

    def press(self, btn):
        if btn == "up":
            self.sel = max(-1 if self.current else 0, self.sel - 1)
        elif btn == "down":
            self.sel = min(len(self.nets) - 1, self.sel + 1) if self.nets else self.sel
        elif btn in ("mid", "right"):
            if self.sel == -1 and self.current:      # the network you're on: options only
                ssid = self.current[0]
                if ssid in self.saved:
                    push(NetworkMenu(self, ssid, self.saved[ssid], current=True))
            elif 0 <= self.sel < len(self.nets):
                ssid, _, secured, security = self.nets[self.sel]
                if btn == "right":
                    if ssid in self.saved:
                        push(NetworkMenu(self, ssid, self.saved[ssid]))
                    else:
                        show_toast("Not saved yet")
                elif ssid in self.saved:             # known: connect right away
                    uuid = self.saved[ssid]
                    push(Connecting(self, ssid, lambda: (wifi.up(uuid), "")))
                elif secured:
                    push(PasswordEntry(self, ssid, security))
                else:
                    push(Connecting(self, ssid, lambda: wifi.connect_new(ssid, "", security)))
        return btn != "left"

class NetworkMenu:
    def __init__(self, home, ssid, uuid, current=False):
        self.home, self.ssid, self.uuid = home, ssid, uuid
        self.options = ([] if current else [("wifi", "Connect")]) + [("trash", "Forget network")]
        self.sel = 0
    def draw(self, img, d, s):
        ui.draw_menu(img, d, self.ssid, self.options, self.sel)
    def press(self, btn):
        if btn == "up":
            self.sel = max(0, self.sel - 1)
        elif btn == "down":
            self.sel = min(len(self.options) - 1, self.sel + 1)
        elif btn == "mid":
            label = self.options[self.sel][1]
            if label == "Connect":
                uuid = self.uuid
                stack[-1] = Connecting(self.home, self.ssid, lambda: (wifi.up(uuid), ""))
            else:
                def forget(uuid=self.uuid, home=self.home):
                    show_toast("Forgotten" if wifi.forget(uuid) else "Couldn't forget it")
                    home.scan(rescan=False)
                threading.Thread(target=forget, daemon=True).start()
                pop()
        return btn != "left"

class PasswordEntry:
    """Password for a new network. Shown while you type; the eye key hides it.
    The text lives only in this object and is cleared as soon as it's handed over."""
    def __init__(self, home, ssid, security):
        self.home, self.ssid, self.security = home, ssid, security
        self.kb = Keyboard(ui.PASSWORD_KEYS, max_len=63)       # WPA passwords: 8-63 characters
    def wants_lr(self):
        return True
    def draw(self, img, d, s):
        self.kb.draw(img, d, label=f"Password for {self.ssid}", go_icon="enter", prompt_icon="lock")
    def press(self, btn):
        key = self.kb.press(btn)
        if key == "esc":
            self.kb.text = ""
            pop()
        elif key == "go":
            if len(self.kb.text) < 8:
                show_toast("At least 8 characters")
                return True
            pw, self.kb.text = self.kb.text, ""
            ssid, sec = self.ssid, self.security
            push(Connecting(self.home, ssid, lambda: wifi.connect_new(ssid, pw, sec)))
        return True

class Connecting:
    """Runs a connect job in a thread. Success: back to the WiFi list. Failure: shows why;
    LEFT goes back (to the password screen, empty, if it came from there)."""
    def __init__(self, home, ssid, job):
        self.home, self.ssid, self.status, self.detail = home, ssid, "connecting", ""
        def run():
            try:
                ok, msg = job()
            except Exception as e:
                ok, msg = False, type(e).__name__
            self.status, self.detail = ("connected" if ok else "failed"), ("" if ok else msg or "")
            redraw.set()
            if ok:
                cur = wifi.current()
                with lock:
                    state["wifi"] = cur and cur[0]
                time.sleep(1.5)
                if self in stack and self.home in stack:          # back to the list
                    del stack[stack.index(self.home) + 1:]
                    self.home.sel = -1
                    threading.Thread(target=self.home.scan, args=(False,), daemon=True).start()
                redraw.set()
        threading.Thread(target=run, daemon=True).start()
    def draw(self, img, d, s):
        ui.draw_connecting(img, d, self.ssid, self.status, self.detail)
    def press(self, btn):
        if btn == "left" and self.status == "connecting":
            show_toast("Still trying in the background")
        return btn != "left"

# ---------- offline library (the work happens in wiki.py, a separate process) ----------
TOPICS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wiki_topics.txt")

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

class WikiClient:
    """Talks to the wiki.py worker over pipes: one JSON line out, one JSON line back.
    ask() returns at once; the answer arrives later on the reader thread, which calls
    the callback and wakes the main loop. Starts (or restarts) the worker as needed."""
    def __init__(self):
        self.proc, self.ids, self.waiting = None, itertools.count(1), {}
        self.ready = threading.Event()
        self.sources = []
        self.wlock = threading.Lock()

    def start(self):
        with self.wlock:
            if self.proc and self.proc.poll() is None:
                return
            self.ready.clear()
            here = os.path.dirname(os.path.abspath(__file__))
            self.proc = subprocess.Popen([sys.executable, os.path.join(here, "wiki.py")],
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         text=True, bufsize=1, cwd=here)
            threading.Thread(target=self.read, args=(self.proc,), daemon=True).start()

    def read(self, proc):
        for line in proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("ready"):
                self.sources = msg.get("sources", [])
                self.ready.set()
                continue
            cb = self.waiting.pop(msg.get("id"), None)
            if cb:
                try:
                    cb(msg)
                except Exception as e:
                    print("wiki callback error:", type(e).__name__, e)
                redraw.set()
        print("wiki worker exited")                  # it'll be restarted on the next ask()
        for cb in list(self.waiting.values()):
            cb({"error": "Library restarted"})
        self.waiting.clear()
        redraw.set()

    def ask(self, callback, **req):
        self.start()
        rid = next(self.ids)
        self.waiting[rid] = callback
        try:
            with self.wlock:
                self.proc.stdin.write(json.dumps(dict(req, id=rid)) + "\n")
                self.proc.stdin.flush()
        except OSError:
            self.waiting.pop(rid, None)
            callback({"error": "Library not running"})
        return rid

library = WikiClient()

class Keyboard:
    """On-screen keyboard: rows of keys (layouts in ui.py), the last row special keys.
    press() returns "go" or "esc" when one of those is pressed, otherwise None."""
    def __init__(self, specials, max_len=None):
        self.specials, self.max_len = specials, max_len
        self.text, self.layer, self.shift, self.hidden = "", "abc", False, False
        self.r = self.c = 0

    def rows(self):
        return (ui.KB_SYMBOLS if self.layer == "sym" else ui.KB_LETTERS) + [self.specials]

    def press(self, btn):
        rows = self.rows()
        if btn in ("left", "right"):                 # wraps around within the row
            self.c = (self.c + (1 if btn == "right" else -1)) % len(rows[self.r])
        elif btn in ("up", "down"):
            # Rows have different lengths (10, 11, 5, 7 keys), so "straight up" means
            # the key in the next row whose center is closest to this key's center.
            x = ui.key_x(rows, self.r, self.c)
            self.r = (self.r + (1 if btn == "down" else -1)) % len(rows)
            self.c = min(range(len(rows[self.r])), key=lambda c: abs(ui.key_x(rows, self.r, c) - x))
        elif btn == "mid":
            key = rows[self.r][self.c]
            if key in ("go", "esc"):
                return key
            if key == "spc":
                self.type(" ")
            elif key == "del":
                self.text = self.text[:-1]
            elif key == "shift":
                self.shift = not self.shift           # caps lock: stays on until pressed again
            elif key == "eye":
                self.hidden = not self.hidden
            elif key == "sym":
                self.layer = "abc" if self.layer == "sym" else "sym"
                self.c = min(self.c, len(self.rows()[self.r]) - 1)
            else:
                self.type(key.upper() if self.shift and key.isalpha() else key)
        return None

    def type(self, ch):
        if self.max_len is None or len(self.text) < self.max_len:
            self.text += ch

    def draw(self, img, d, **kw):
        ui.draw_keyboard(img, d, self.text, self.rows(), self.r, self.c, hidden=self.hidden,
                         shift=self.shift, layer=self.layer, **kw)

READER_LINES = 8                  # lines per screen in the reader

class Wiki:
    """One screen with its own levels: topics -> articles -> reading, and
    topics -> keyboard -> results -> reading. LEFT goes up one level
    (and cancels a search or article that's still loading)."""
    def __init__(self):
        self.mode = "topics"       # topics/articles/keyboard/results/reading
        self.sel, self.top = 0, 0
        self.topic, self.title, self.src, self.lines = None, "", "", []
        self.kb, self.shown_query, self.results = Keyboard(ui.SEARCH_KEYS, max_len=60), "", []
        self.back = "articles"     # where LEFT goes from an article
        self.pending = None        # id of the request we're waiting for (None = not loading)

    @property
    def loading(self):
        return self.pending is not None

    @property
    def stays(self):               # idle timeout leaves an open article alone
        return self.mode == "reading"

    def wants_lr(self):
        return self.mode == "keyboard" and not self.loading   # keyboard takes over left/right

    def items(self):
        if self.mode == "topics":
            return list(TOPICS) + ["Search…"]
        if self.mode == "results":
            return [(t, src) for t, src, _ in self.results]
        return TOPICS[self.topic]

    # ---------- drawing ----------
    def draw(self, img, d, s):
        if self.loading:
            ui.draw_wiki_list(img, d, "Wiki", [], 0, loading=True,
                              loading_text="Loading…" if library.ready.is_set() else "Opening library…")
        elif self.mode == "reading":
            ui.draw_reader(img, d, self.title, self.lines, self.top, READER_LINES)
        elif self.mode == "keyboard":
            self.kb.draw(img, d)
        else:
            heading = {"topics": "Wiki", "articles": self.topic, "results": f"“{self.shown_query}”"}[self.mode]
            ui.draw_wiki_list(img, d, heading, self.items(), self.sel, empty="No results")

    # ---------- buttons ----------
    def press(self, btn):
        if self.loading:
            if btn == "left":
                self.pending = None                  # cancel: its answer will be ignored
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
            key = self.kb.press(btn)
            if key == "esc":
                self.mode, self.sel = "topics", len(TOPICS)
            elif key == "go":
                self.run_search()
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
                    self.mode = "keyboard"
                else:
                    self.topic, self.mode, self.sel = choice, "articles", 0
            elif self.mode == "results":
                self.open(back="results", ref=self.results[self.sel][2])
            else:
                self.open(back="articles", title=choice)
        return True

    def run_search(self):
        q = self.kb.text.lower()
        if not q.strip():
            show_toast("Type something first")
            return
        def done(msg, rid=None):
            if self.pending != rid:
                return                               # cancelled, or an older request
            self.pending = None
            if "error" in msg:
                show_toast(msg["error"])
                return
            self.results = msg["results"]
            self.shown_query = msg.get("fixed") or q
            if msg.get("fixed"):
                show_toast("Did you mean: " + msg["fixed"])
            self.mode, self.sel = "results", 0
        rid = library.ask(lambda m: done(m, rid), op="search", q=q)
        self.pending = rid

    def open(self, back, **req):
        def done(msg, rid=None):
            if self.pending != rid:
                return
            self.pending = None
            if "error" in msg:
                show_toast(msg["error"])
                return
            self.title, self.src, self.lines = msg["title"], msg["src"], msg["lines"]
            self.top, self.mode, self.back = 0, "reading", back
        rid = library.ask(lambda m: done(m, rid), op="open", **req)
        self.pending = rid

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

def safe_shutdown():
    """Goodbye screen, then power off. Used by the MID hold and the low-battery check."""
    global shutting_down
    shutting_down = True
    redraw.set()
    time.sleep(1.5)                   # let the main loop draw the goodbye screen
    subprocess.run(["sudo", "shutdown", "-h", "now"])

def mid_held():
    global mid_was_held
    mid_was_held = True
    safe_shutdown()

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
    """meshtasticd is listening for the app. Don't connect to test it: it allows one
    API client and would kick whoever is connected (e.g. a running copy of this app)."""
    out = subprocess.run(["ss", "-Hltn", "sport = :4403"], capture_output=True, text=True, timeout=3).stdout
    return bool(out.strip()), "listening on 4403" if out.strip() else "not listening on 4403"

def check_library():
    """Packs are in ~/wiki and the wiki.py worker is running. Don't wait for it to finish
    opening them: libzim reads ~130 MB of index per big pack, 10-15 s in the background."""
    import glob
    n = len(glob.glob(os.path.expanduser("~/wiki/*.zim")))
    if not n:
        return False, "no .zim files in ~/wiki"
    if library.proc.poll() is not None:
        return False, "worker crashed"
    return True, f"{n} pack{'s' if n != 1 else ''}, opening in background"

def check_wifi():
    ip = subprocess.run(["ip", "-4", "-o", "addr", "show", "wlan0"], capture_output=True, text=True).stdout
    if "inet " not in ip:
        return False, "no network"
    with socket.create_connection(("ntfy.sh", 443), timeout=3):
        return True, "online"

def check_bluetooth():
    if not os.path.exists("/sys/class/bluetooth/hci0"):
        return False, "no adapter (miniuart-bt in config.txt?)"
    return True, "adapter on"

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
              ("BME280", lambda: check_bme(i2c) if i2c else (False, "I2C unavailable")),
              ("Compass", lambda: check_compass(i2c) if i2c else (False, "I2C unavailable")),
              ("GPS", lambda: check_gps(i2c) if i2c else (False, "I2C unavailable")),
              ("Mesh", check_mesh),
              ("Library", check_library),
              ("WiFi", check_wifi),
              ("Bluetooth", check_bluetooth)]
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
library.start()                   # opens the packs while the self-test runs
phone.start()                     # Bluetooth: reconnects to a paired iPhone on its own
push(Face())
boot_selftest()
threading.Thread(target=sensor_thread, daemon=True).start()
threading.Thread(target=mesh_thread, daemon=True).start()
threading.Thread(target=ntfy_thread, daemon=True).start()
threading.Thread(target=wifi_status_thread, daemon=True).start()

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
    return (len(stack), id(stack[-1]), getattr(stack[-1], "tick", lambda: None)(),
            tuple(sorted((k, repr(v)) for k, v in s.items())),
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
