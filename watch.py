#!/usr/bin/env python3
# TingyWatch app: background threads collect data, the main loop draws the current screen.
import math, os, subprocess, threading, time
from collections import deque
from PIL import Image, ImageDraw, ImageFont
from gpiozero import Button
import display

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

# ---------- shared state: threads write it, screens read it ----------
state = {"temp": None, "hum": None, "pres": None, "heading": None, "trend": None,
         "fix": False, "sats": 0, "lat": None, "lon": None,
         "msgs": [], "unread": 0, "mesh": "connecting"}
lock = threading.Lock()
redraw = threading.Event()      # set this to wake the main loop immediately
iface = None
toast = {"text": "", "until": 0.0}

def show_toast(text):
    toast["text"], toast["until"] = text, time.monotonic() + 1.5
    redraw.set()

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

# ---------- background threads ----------
def sensor_thread():
    import board, adafruit_gps, adafruit_lis2mdl
    from adafruit_bme280 import basic as adafruit_bme280
    i2c = board.I2C()
    bme = adafruit_bme280.Adafruit_BME280_I2C(i2c)
    mag = adafruit_lis2mdl.LIS2MDL(i2c)
    gps = adafruit_gps.GPS_GtopI2C(i2c)
    load_history()
    last = 0
    while True:
        try:
            gps.update()
            if time.monotonic() - last >= 1:
                last = time.monotonic()
                mx, my, _ = mag.magnetic
                reading = dict(temp=bme.temperature, hum=bme.relative_humidity,
                               pres=bme.pressure,
                               heading=math.degrees(math.atan2(my, mx)) % 360,
                               fix=gps.has_fix, sats=gps.satellites or 0,
                               lat=gps.latitude, lon=gps.longitude)
                record_pressure(reading["pres"])
                reading["trend"] = trend_3h()
                with lock:
                    state.update(reading)
        except Exception as e:            # one bad I2C read shouldn't kill the thread
            print("sensor error:", e)
        time.sleep(0.1)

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
    show_coords = False
    def draw(self, d, s):
        header(d, "Navigation")
        hd = s["heading"]
        d.text((W // 2, 40), "--" if hd is None else f"{hd:.0f}°", font=BIG, fill=FG, anchor="ma")
        d.text((W // 2, 115), "heading (not calibrated yet)", font=SMALL, fill=DIM, anchor="ma")
        if not s["fix"]:
            gps = "GPS: no fix yet"
        elif self.show_coords:
            gps = f"{s['lat']:.5f}, {s['lon']:.5f}"
        else:
            gps = f"GPS fix, {s['sats']} sats (hidden)"
        d.text((W // 2, 150), gps, font=SMALL, fill=FG, anchor="ma")
        footer(d, "MID: show/hide location")
    def press(self, btn):
        if btn == "mid":
            self.show_coords = not self.show_coords
            show_toast("location shown" if self.show_coords else "location hidden")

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

screens = [Home(), Messages(), Nav(), Weather()]
current = 0

def move(step):
    global current
    current = (current + step) % len(screens)
    redraw.set()

def press(btn):
    try:
        screens[current].press(btn)
    except Exception as e:
        print("button error:", e)
    redraw.set()

btns = []
for pin, name in {5: "up", 6: "down", 12: "left", 26: "right"}.items():
    b = Button(pin, bounce_time=0.05)
    if name == "left":
        b.when_pressed = lambda: move(-1)
    elif name == "right":
        b.when_pressed = lambda: move(1)
    else:
        b.when_pressed = lambda n=name: press(n)
    btns.append(b)

# MID: short press = this screen's action, hold 3 s = safe shutdown
shutting_down = False
mid_was_held = False
mid = Button(24, bounce_time=0.05, hold_time=3)

def mid_held():
    global mid_was_held, shutting_down
    mid_was_held = True
    shutting_down = True
    redraw.set()
    time.sleep(1.5)                   # let the main loop draw the goodbye screen
    subprocess.run(["sudo", "shutdown", "-h", "now"])

def mid_released():
    global mid_was_held
    if mid_was_held:
        mid_was_held = False
    else:
        press("mid")

mid.when_held = mid_held
mid.when_released = mid_released

# ---------- main loop ----------
display.init()
threading.Thread(target=sensor_thread, daemon=True).start()
threading.Thread(target=mesh_thread, daemon=True).start()
try:
    while True:
        img = Image.new("RGB", (W, H), (0, 0, 0))
        d = ImageDraw.Draw(img)
        with lock:
            if isinstance(screens[current], Messages):
                state["unread"] = 0
            snapshot = dict(state)
        if shutting_down:
            d.text((W // 2, 90), "shutting down...", font=MED, fill=WARN, anchor="ma")
            d.text((W // 2, 130), "wait 15 s before unplugging", font=SMALL, fill=DIM, anchor="ma")
            display.show(img)
            redraw.wait(1)
            redraw.clear()
            continue
        screens[current].draw(d, snapshot)
        if time.monotonic() < toast["until"]:            # feedback popup
            d.rounded_rectangle((30, 194, W - 30, 224), radius=10, fill=(45, 45, 45))
            d.text((W // 2, 209), toast["text"], font=SMALL, fill=FG, anchor="mm")
        for i in range(len(screens)):                      # page dots
            x = W // 2 + (i - (len(screens) - 1) / 2) * 16
            d.ellipse((x - 3, 229, x + 3, 235), fill=FG if i == current else DIM)
        display.show(img)
        redraw.wait(0.5)        # sleep 0.5 s, or wake early on a button press
        redraw.clear()
except KeyboardInterrupt:
    pass
