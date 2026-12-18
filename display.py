import time
import threading
import numpy as np
import spidev
from gpiozero import DigitalOutputDevice

DC_PIN, RST_PIN, BL_PIN = 25, 27, 13
WIDTH, HEIGHT = 320, 240
MADCTL = 0x60
INVERT = True

_dc = DigitalOutputDevice(DC_PIN)
_rst = DigitalOutputDevice(RST_PIN)
_bl = DigitalOutputDevice(BL_PIN)
_spi = spidev.SpiDev()
_spi.open(0, 0)
_spi.max_speed_hz = 40_000_000
_spi.mode = 0
_lock = threading.Lock()

def _command(cmd, data=None):
    _dc.off()
    _spi.writebytes([cmd])
    if data:
        _dc.on()
        _spi.writebytes2(bytes(data))

def init():
    _rst.on(); time.sleep(0.01)
    _rst.off(); time.sleep(0.01)
    _rst.on(); time.sleep(0.12)
    _command(0x01); time.sleep(0.15)
    _command(0x11); time.sleep(0.12)
    _command(0x3A, [0x55])
    _command(0x36, [MADCTL])
    _command(0x21 if INVERT else 0x20)
    _command(0x13)
    _command(0x29); time.sleep(0.05)
    _bl.on()

_last = None          # the frame that is on the glass right now (RGB565, HxW)

def _window(x0, y0, x1, y1):
    _command(0x2A, [x0 >> 8, x0 & 0xFF, x1 >> 8, x1 & 0xFF])   # columns x0..x1
    _command(0x2B, [y0 >> 8, y0 & 0xFF, y1 >> 8, y1 & 0xFF])   # rows y0..y1
    _command(0x2C)                                              # then pixel data

def show(img, full=False):
    """Send only the rectangle that changed since the last frame.
    SPI time is proportional to bytes sent: the full screen is 153,600 bytes
    (~52 ms), a clock digit is a few thousand (~1-2 ms), no change is 0.
    Returns the number of bytes sent."""
    global _last
    arr = np.asarray(img.convert("RGB"), dtype=np.uint16)
    rgb565 = ((arr[..., 0] >> 3) << 11) | ((arr[..., 1] >> 2) << 5) | (arr[..., 2] >> 3)
    if _last is None or full:
        y0, y1, x0, x1 = 0, HEIGHT - 1, 0, WIDTH - 1
    else:
        diff = rgb565 != _last
        rows = np.flatnonzero(diff.any(axis=1))
        if rows.size == 0:
            return 0                              # identical frame: nothing to send
        cols = np.flatnonzero(diff.any(axis=0))
        y0, y1, x0, x1 = int(rows[0]), int(rows[-1]), int(cols[0]), int(cols[-1])
    box = rgb565[y0:y1 + 1, x0:x1 + 1].astype(">u2").tobytes()
    with _lock:
        _window(x0, y0, x1, y1)
        _dc.on()
        _spi.writebytes2(box)
    _last = rgb565
    return len(box)
