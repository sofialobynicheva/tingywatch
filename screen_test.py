import time
import numpy as np
import spidev
from gpiozero import DigitalOutputDevice
from PIL import Image, ImageDraw, ImageFont

DC_PIN, RST_PIN, BL_PIN = 25, 27, 13
WIDTH, HEIGHT = 320, 240
MADCTL = 0x60
INVERT = True

dc = DigitalOutputDevice(DC_PIN)
rst = DigitalOutputDevice(RST_PIN)
bl = DigitalOutputDevice(BL_PIN)

spi = spidev.SpiDev()
spi.open(0, 0)
spi.max_speed_hz = 40_000_000
spi.mode = 0

def command(cmd, data=None):
    dc.off()
    spi.writebytes([cmd])
    if data:
        dc.on()
        spi.writebytes2(bytes(data))

def init():
    rst.on(); time.sleep(0.01)
    rst.off(); time.sleep(0.01)
    rst.on(); time.sleep(0.12)
    command(0x01); time.sleep(0.15)
    command(0x11); time.sleep(0.12)
    command(0x3A, [0x55])
    command(0x36, [MADCTL])
    command(0x21 if INVERT else 0x20)
    command(0x13)
    command(0x29); time.sleep(0.05)
    bl.on()

def show(img):
    arr = np.asarray(img.convert("RGB"), dtype=np.uint16)
    r = arr[..., 0] >> 3
    g = arr[..., 1] >> 2
    b = arr[..., 2] >> 3
    rgb565 = (r << 11) | (g << 5) | b
    command(0x2A, [0, 0, (WIDTH - 1) >> 8, (WIDTH - 1) & 0xFF])
    command(0x2B, [0, 0, (HEIGHT - 1) >> 8, (HEIGHT - 1) & 0xFF])
    command(0x2C)
    dc.on()
    spi.writebytes2(rgb565.astype(">u2").tobytes())

init()
for name, color in [("red", (255, 0, 0)), ("green", (0, 255, 0)), ("blue", (0, 0, 255))]:
    print("showing", name)
    show(Image.new("RGB", (WIDTH, HEIGHT), color))
    time.sleep(1)

img = Image.new("RGB", (WIDTH, HEIGHT), (0, 0, 0))
d = ImageDraw.Draw(img)
try:
    font = ImageFont.load_default(size=28)
except TypeError:
    font = ImageFont.load_default()
d.rectangle((0, 0, WIDTH - 1, HEIGHT - 1), outline=(255, 255, 255))
d.text((20, 100), "hello tingywatch", fill=(93, 202, 165), font=font)
t0 = time.time()
show(img)
print(f"frame took {(time.time() - t0) * 1000:.0f} ms")
input("Showing. Press Enter to quit...")
