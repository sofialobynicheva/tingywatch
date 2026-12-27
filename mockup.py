#!/usr/bin/env python3
"""
Render every screen with made-up data, using the real drawing code in ui.py.
No hardware needed. Writes one PNG per screen plus sheet.png, and prints how long
each screen takes to draw (cold = first time, warm = with sprites cached).

    python3 mockup.py [out_dir]
    TINGY_FONTS=/path/to/fonts   use fonts that aren't installed system-wide
"""
import math, os, sys, time
from PIL import Image, ImageDraw
import ui

OUT = sys.argv[1] if len(sys.argv) > 1 else "mockups"
os.makedirs(OUT, exist_ok=True)

# Fake data only: no real messages or locations.
S = {"temp": 21.4, "pres": 1009.6, "heading": 128.0, "trend": -1.4, "storm": False,
     "fix": True, "sats": 9, "lat": 0.0, "lon": 0.0, "unread": 1, "mesh": "ok", "batt": None}
SONG = ("Holocene", "Bon Iver", "Bon Iver, Bon Iver")
CONVOS = [("TW2", "Bring the water filter, the creek looks low", "19:52", True, False),
          ("Claude", "tingywatch: needs you", "20:03", False, True)]
MESH = [("19:40", "TW2", "At the trailhead"), ("19:41", "me", "On my way"),
        ("19:52", "TW2", "Bring the water filter, the creek looks low")]
CLAUDE = [("18:57", "Claude", "tingywatch: done"), ("19:30", "Mac", "training done"),
          ("20:03", "Claude", "tingywatch: needs you")]
REPLIES = ["OK", "On my way", "Where are you?", "Need help", "All good"]
SEARCH_ROWS = ui.KB_LETTERS + [ui.SEARCH_KEYS]
PW_ROWS = ui.KB_LETTERS + [ui.PASSWORD_KEYS]
PW_SYM = ui.KB_SYMBOLS + [ui.PASSWORD_KEYS]
NETS = [("Home", 82, True, True), ("Phone hotspot", 64, True, False), ("CoffeeShop Guest", 41, False, False),
        ("NETGEAR42", 30, True, False), ("xfinitywifi", 12, False, False)]
ARTICLE = ("Ohm's law states that the current through a conductor between two points is "
           "directly proportional to the voltage across the two points:\nI = V/R\n"
           "\x01Power\nThe power dissipated is P = I²R. Math fallback test: "
           "x = (−b±√(b²−4ac))/(2a), ∑ ∫ ∂ αβγ ≤ ≈.")
BOOT = [("Display", True, "ST7789 320×240"), ("Radio", True, "meshtasticd up, RF95 ok"),
        ("BME280", True, "21.4 °C"), ("Compass", True, "LIS2MDL + accel"),
        ("GPS", True, "9 satellites, fix"), ("Mesh", True, "connected, 3 nodes"),
        ("WiFi", False, "no network")]

shots, timings = [], []
def screen(name, draw, popup=None):
    def render():
        img = Image.new("RGB", (ui.W, ui.H), ui.BG)
        d = ImageDraw.Draw(img)
        draw(img, d)
        if popup:
            popup(img, d)
        return img
    t0 = time.perf_counter(); img = render(); cold = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter(); render(); warm = (time.perf_counter() - t0) * 1000
    timings.append((name, cold, warm))
    img.save(f"{OUT}/{name}.png")
    shots.append((name, img))

screen("face", lambda i, d: ui.draw_face(i, d, dict(S, unread=0, wifi="Home")))
screen("face_no_wifi", lambda i, d: ui.draw_face(i, d, dict(S, unread=0, wifi=None)))
screen("face_music_unread", lambda i, d: ui.draw_face(i, d, S, now_playing=SONG[:2],
                                                     latest=("TW2", "bring the water filter")))
screen("face_storm_lowbatt", lambda i, d: ui.draw_face(i, d, dict(S, storm=True, trend=-4.2, batt=12),
                                                      latest=("TW2", "bring the water filter")))
screen("app_grid", lambda i, d: ui.draw_grid(i, d, S, 0))
screen("app_grid_settings", lambda i, d: ui.draw_grid(i, d, S, 4))
screen("settings", lambda i, d: ui.draw_settings(i, d, [("wifi", "WiFi", "Home"), ("bluetooth", "Bluetooth", "iPhone")], 1))
screen("bt_none", lambda i, d: ui.draw_bluetooth(i, d, None, None, [("phone", "Pair a phone")], 0))
screen("bt_connected", lambda i, d: ui.draw_bluetooth(i, d, "iPhone", "connected",
                                                      [("phone", "Pair a different phone"), ("trash", "Forget iPhone")], 1))
screen("bt_away", lambda i, d: ui.draw_bluetooth(i, d, "iPhone", "paired",
                                                 [("phone", "Pair a different phone"), ("trash", "Forget iPhone")], 0))
screen("pair_waiting", lambda i, d: ui.draw_pairing(i, d, "waiting", left=104))
screen("pair_confirm", lambda i, d: ui.draw_pairing(i, d, "confirm", 482913, "iPhone", left=88))
screen("pair_done", lambda i, d: ui.draw_pairing(i, d, "paired", phone="iPhone"))
screen("face_bt", lambda i, d: ui.draw_face(i, d, dict(S, unread=0, wifi="Home", bt="connected"), now_playing=SONG[:2]))
screen("wifi", lambda i, d: ui.draw_wifi(i, d, ("Home", 82), NETS[1:], 0))
screen("wifi_scanning", lambda i, d: ui.draw_wifi(i, d, None, [], 0, scanning=True))
screen("wifi_none_found", lambda i, d: ui.draw_wifi(i, d, None, [], 0))
screen("wifi_options", lambda i, d: ui.draw_menu(i, d, "Home", [("wifi", "Connect"), ("trash", "Forget network")], 1))
screen("password", lambda i, d: ui.draw_keyboard(i, d, "correct-horse", PW_ROWS, 1, 4, label="Password for Phone hotspot",
                                                 go_icon="enter", prompt_icon="lock"))
screen("password_caps", lambda i, d: ui.draw_keyboard(i, d, "correct-horseB", PW_ROWS, 4, 0, label="Password for Phone hotspot",
                                                      shift=True, go_icon="enter", prompt_icon="lock"))
screen("password_symbols", lambda i, d: ui.draw_keyboard(i, d, "correct-horseB4!", PW_SYM, 0, 0, label="Password for Phone hotspot",
                                                         layer="sym", go_icon="enter", prompt_icon="lock"))
screen("password_hidden", lambda i, d: ui.draw_keyboard(i, d, "correct-horseB4!", PW_ROWS, 4, 4, label="Password for Phone hotspot",
                                                        hidden=True, go_icon="enter", prompt_icon="lock"))
screen("wifi_connecting", lambda i, d: ui.draw_connecting(i, d, "Phone hotspot", "connecting"))
screen("wifi_failed", lambda i, d: ui.draw_connecting(i, d, "Phone hotspot", "failed", "Wrong password? Nothing was saved."))
screen("conversations", lambda i, d: ui.draw_conversations(i, d, CONVOS, 0))
screen("thread_mesh", lambda i, d: ui.draw_thread(i, d, "TW2", MESH, False))
screen("reply_picker", lambda i, d: ui.draw_reply_picker(i, d, "TW2", REPLIES, 1))
screen("thread_claude", lambda i, d: ui.draw_thread(i, d, "Claude", CLAUDE, True))
screen("compass_waypoint", lambda i, d: ui.draw_compass(i, d, S, wp_dist="1.4 km", wp_brg=93))
screen("compass_nofix", lambda i, d: ui.draw_compass(i, d, dict(S, fix=False)))
screen("wiki_list", lambda i, d: ui.draw_wiki_list(i, d, "Wiki", ["First aid", "Cars", "Electronics", "Math",
                                                                 "Physics", "Survival", "Search…"], 2))
screen("wiki_keyboard", lambda i, d: ui.draw_keyboard(i, d, "ohms law", SEARCH_ROWS, 4, 3))
screen("wiki_reader", lambda i, d: ui.draw_reader(i, d, "Ohm's law", ui.wrap(ARTICLE, ui.font(15), ui.W - 32), 0))
screen("music", lambda i, d: ui.draw_music(i, d, SONG, True, 83, 337))
screen("music_volume", lambda i, d: ui.draw_music(i, d, SONG, False, 83, 337, volume=60, vol_mode=True))
screen("music_empty", lambda i, d: ui.draw_music(i, d))
screen("music_idle", lambda i, d: ui.draw_music(i, d, phone="connected"))
screen("boot_selftest", lambda i, d: ui.draw_boot(i, d, BOOT, done=True))
screen("notification", lambda i, d: ui.draw_face(i, d, dict(S, unread=0)),
       popup=lambda i, d: ui.draw_banner(i, d, "Claude", "tingywatch: done"))
screen("shutdown_hold", lambda i, d: ui.draw_grid(i, d, S, 0), popup=lambda i, d: ui.draw_mid_hold(i, d, 0.6))

for name, cold, warm in timings:
    print(f"{name:20s} cold {cold:6.1f} ms   warm {warm:5.1f} ms")

# contact sheet at 2x, 3 per row
scale, pad, cols = 2, 20, 3
w, h = ui.W * scale, ui.H * scale
rows = math.ceil(len(shots) / cols)
sheet = Image.new("RGB", (cols * (w + pad) + pad, rows * (h + pad + 26) + pad), (36, 36, 38))
sd = ImageDraw.Draw(sheet)
for i, (name, img) in enumerate(shots):
    x = pad + (i % cols) * (w + pad)
    y = pad + (i // cols) * (h + pad + 26)
    sd.text((x, y), name, font=ui.font(18, "Medium"), fill=(200, 200, 200))
    sheet.paste(img.resize((w, h), Image.LANCZOS), (x, y + 26))
sheet.save(f"{OUT}/sheet.png")
print(f"wrote {len(shots)} screens + sheet.png to {OUT}/")
