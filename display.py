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

def show(img):
    arr = np.asarray(img.convert("RGB"), dtype=np.uint16)
    rgb565 = ((arr[..., 0] >> 3) << 11) | ((arr[..., 1] >> 2) << 5) | (arr[..., 2] >> 3)
    with _lock:
        _command(0x2A, [0, 0, (WIDTH - 1) >> 8, (WIDTH - 1) & 0xFF])
        _command(0x2B, [0, 0, (HEIGHT - 1) >> 8, (HEIGHT - 1) & 0xFF])
        _command(0x2C)
        _dc.on()
        _spi.writebytes2(rgb565.astype(">u2").tobytes())
