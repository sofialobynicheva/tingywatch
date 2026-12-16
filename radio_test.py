import time, spidev
from gpiozero import DigitalOutputDevice

cs  = DigitalOutputDevice(17, initial_value=True)   # CS idles HIGH = not selected
rst = DigitalOutputDevice(22, initial_value=True)

rst.off(); time.sleep(0.01); rst.on(); time.sleep(0.01)   # reset pulse

spi = spidev.SpiDev()
spi.open(1, 0)              # SPI bus 1, where the radio lives
spi.max_speed_hz = 1_000_000
spi.mode = 0

cs.off()                            # select the radio (active LOW)
resp = spi.xfer2([0x42, 0x00])      # read register 0x42 = RegVersion
cs.on()                             # deselect

print(f"RegVersion = 0x{resp[1]:02X}  (expect 0x12)")
