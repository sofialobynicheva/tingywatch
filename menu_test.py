from signal import pause
from gpiozero import Button
from PIL import Image, ImageDraw, ImageFont
import display

items = ["Messages", "Compass", "Weather", "Camera", "Wiki", "Settings"]
sel = 0
try:
    font = ImageFont.load_default(size=26)
except TypeError:
    font = ImageFont.load_default()

def draw():
    img = Image.new("RGB", (display.WIDTH, display.HEIGHT), (0, 0, 0))
    d = ImageDraw.Draw(img)
    for i, name in enumerate(items):
        y = 10 + i * 37
        if i == sel:
            d.rectangle((6, y - 2, display.WIDTH - 7, y + 32), fill=(93, 202, 165))
            d.text((16, y), name, fill=(4, 52, 44), font=font)
        else:
            d.text((16, y), name, fill=(241, 239, 232), font=font)
    display.show(img)

def up():
    global sel
    sel = (sel - 1) % len(items)
    draw()

def down():
    global sel
    sel = (sel + 1) % len(items)
    draw()

def pick():
    print("selected:", items[sel])

btn_up = Button(5, bounce_time=0.05)
btn_down = Button(6, bounce_time=0.05)
btn_mid = Button(24, bounce_time=0.05)
btn_up.when_pressed = up
btn_down.when_pressed = down
btn_mid.when_pressed = pick

display.init()
draw()
print("menu running. Ctrl+C to quit")
pause()
