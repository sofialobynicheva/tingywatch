import time, math, board
from adafruit_bme280 import basic as adafruit_bme280
import adafruit_lsm303_accel, adafruit_lis2mdl, adafruit_gps

i2c   = board.I2C()                               # bus 1: pins 3 and 5
bme   = adafruit_bme280.Adafruit_BME280_I2C(i2c)  # 0x77
accel = adafruit_lsm303_accel.LSM303_Accel(i2c)   # 0x19
mag   = adafruit_lis2mdl.LIS2MDL(i2c)             # 0x1e
gps   = adafruit_gps.GPS_GtopI2C(i2c)             # 0x10
gps.send_command(b"PMTK314,0,1,0,1,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0")  # only send the sentences we need
gps.send_command(b"PMTK220,1000")                                   # 1 update per second

last = time.monotonic()
while True:
    gps.update()                                  # must run often, or GPS data piles up
    if time.monotonic() - last >= 1.0:
        last = time.monotonic()
        ax, ay, az = accel.acceleration
        mx, my, mz = mag.magnetic
        heading = math.degrees(math.atan2(my, mx)) % 360
        fix = (f"{gps.latitude:.5f}, {gps.longitude:.5f} ({gps.satellites} sats)"
               if gps.has_fix else "no fix yet")
        print(f"{bme.temperature:5.1f} C  {bme.relative_humidity:4.1f} %  {bme.pressure:7.2f} hPa"
              f" | accel {ax:5.2f} {ay:5.2f} {az:5.2f}"
              f" | heading {heading:5.1f}"
              f" | GPS {fix}")
