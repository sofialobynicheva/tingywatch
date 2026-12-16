import sys
import textwrap
from signal import pause
from gpiozero import Button
from PIL import Image, ImageDraw, ImageFont
from pubsub import pub
import meshtastic.tcp_interface
import display

RADIO_HOST = sys.argv[1] if len(sys.argv) > 1 else "localhost"

def font(size):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()

F_SMALL, F_BIG = font(18), font(24)
messages = []

def draw(status=""):
    img = Image.new("RGB", (display.WIDTH, display.HEIGHT), (0, 0, 0))
    d = ImageDraw.Draw(img)
    d.text((10, 6), "Messages", fill=(93, 202, 165), font=F_SMALL)
    d.text((220, 6), status, fill=(180, 178, 169), font=F_SMALL)
    y = 36
    for sender, text in messages[-2:]:
        d.text((10, y), sender, fill=(180, 178, 169), font=F_SMALL)
        y += 22
        for line in textwrap.wrap(text, 20)[:2]:
            d.text((10, y), line, fill=(241, 239, 232), font=F_BIG)
            y += 28
        y += 6
    display.show(img)

def on_receive(packet, interface):
    text = packet.get("decoded", {}).get("text")
    if not text:
        return
    sender = packet.get("fromId", "?")
    node = (interface.nodes or {}).get(sender, {})
    name = node.get("user", {}).get("longName", sender)
    messages.append((name, text))
    print(f"{name}: {text}")
    draw("new!")

def reply():
    iface.sendText("Got it - sent from tingywatch")
    messages.append(("me", "Got it - sent from tingywatch"))
    draw("sent")

pub.subscribe(on_receive, "meshtastic.receive.text")
display.init()
draw("connecting")
iface = meshtastic.tcp_interface.TCPInterface(hostname=RADIO_HOST)
draw("ready")

btn_mid = Button(24, bounce_time=0.05)
btn_mid.when_pressed = reply
print("listening... Ctrl+C to quit")
pause()
