"""Bluetooth: the iPhone's Apple Media Service (AMS), for the Music app.

The phone keeps playing the music; the watch shows what's playing and sends remote
commands (play/pause, next, previous, volume). No app on the phone: AMS is built into iOS.

How the pieces fit:
- The watch advertises (BlueZ LEAdvertisingManager1) and "solicits" AMS, which is how iOS
  knows to list it under Settings > Bluetooth > Other Devices.
- The iPhone connects; BlueZ finds the phone's services, and we subscribe to AMS's Entity
  Update characteristic, then tell it which fields we want (track title/artist/album/duration,
  player state/volume). Updates arrive as notifications.
- Pairing uses numeric comparison: both screens show a 6-digit code and you confirm both.
  A matching code proves no one in the middle is relaying the connection. Pairing is only
  accepted in pair mode (Settings > Bluetooth > Pair a phone, 2 minutes).

Runs its own asyncio loop in a background thread. Song text stays in memory: the log says
what happened (connected, subscribed), never song names or the phone's name.
"""
import asyncio, threading, time
from dbus_fast import BusType, DBusError, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.service import PropertyAccess, ServiceInterface, dbus_property, method

AMS = "89d3502b-0f36-433a-8ef4-c502ad55f8dc"
RC = "9b3c81d8-57b1-4a8a-b8df-0e56f7ca51c2"      # Remote Command: write a command id
EU = "2f7cabce-808d-411f-9a0c-bb92ba96c102"      # Entity Update: subscribe + say which fields
EA = "c6b2f38c-23ab-46d8-a6ab-a3a870bbd5d7"      # Entity Attribute: read a full (untruncated) field
COMMANDS = {"play": 0, "pause": 1, "toggle": 2, "next": 3, "prev": 4, "vol_up": 5, "vol_down": 6}
PAIR_SECS = 120
POLL_SECS = 2
ADAPTER = "/org/bluez/hci0"
NAME = "TingyWatch"
TRACK_FIELDS = {0: "artist", 1: "album", 2: "title", 3: "dur"}

def log(*a):
    print("bt:", *a)

def _rejected(why):
    return DBusError("org.bluez.Error.Rejected", why)

class _Advert(ServiceInterface):
    def __init__(self):
        super().__init__("org.bluez.LEAdvertisement1")
        self.discoverable = False        # read by BlueZ when registered: re-register to change
    @method()
    def Release(self):
        pass
    @dbus_property(access=PropertyAccess.READ)
    def Type(self) -> "s":
        return "peripheral"
    @dbus_property(access=PropertyAccess.READ)
    def LocalName(self) -> "s":
        return NAME
    @dbus_property(access=PropertyAccess.READ)
    def SolicitUUIDs(self) -> "as":
        return [AMS]
    @dbus_property(access=PropertyAccess.READ)
    def Discoverable(self) -> "b":
        return self.discoverable

class _Agent(ServiceInterface):
    """BlueZ asks this how to pair. We only do numeric comparison, only in pair mode."""
    def __init__(self, bt):
        super().__init__("org.bluez.Agent1")
        self.bt = bt
    @method()
    def Release(self):
        pass
    @method()
    async def RequestConfirmation(self, device: "o", passkey: "u"):
        await self.bt._confirm(device, passkey)          # returns = yes; raises = no
    @method()
    def RequestAuthorization(self, device: "o"):
        raise _rejected("numeric comparison only")       # "just works" pairing has no code check
    @method()
    def AuthorizeService(self, device: "o", uuid: "s"):
        pass
    @method()
    def RequestPasskey(self, device: "o") -> "u":
        raise _rejected("no keyboard")
    @method()
    def RequestPinCode(self, device: "o") -> "s":
        raise _rejected("no PIN")
    @method()
    def DisplayPasskey(self, device: "o", passkey: "u", entered: "q"):
        pass
    @method()
    def DisplayPinCode(self, device: "o", pincode: "s"):
        pass
    @method()
    def Cancel(self):
        self.bt._answer(False, cancelled=True)

class Bluetooth:
    """Public, thread-safe API for the UI: start(), snapshot(), command(), start_pairing(),
    stop_pairing(), answer(), forget(). on_change(snapshot) runs (in the BT thread) when
    something on screen should change."""

    def __init__(self, on_change=lambda snap: None):
        self.on_change = on_change
        self.loop = None
        self.up = False                    # adapter found and set up
        self.phone = None                  # paired phone's name (its Bluetooth alias)
        self.dev = None                    # its D-Bus path
        self.connected = False
        self.music = None                  # dict, see _music_update; None = nothing from the phone
        self.pair = {"state": None, "passkey": None, "phone": "", "until": 0.0}
        self._fut = None                   # waiting for answer() during a pairing
        self._sub = None                   # Entity Update characteristic path we're subscribed to
        self._chars = {}                   # uuid -> characteristic interface, for the connected phone

    # ---------- called from the UI thread ----------
    def start(self):
        threading.Thread(target=self._run, daemon=True, name="bt").start()

    def snapshot(self):
        state = "connected" if self.connected else ("paired" if self.phone else None)
        return {"bt": state, "phone": self.phone, "music": dict(self.music) if self.music else None,
                "pair": dict(self.pair), "bt_up": self.up}

    def command(self, name):
        """Send a remote command to the phone. False if there's no phone to send it to."""
        if not (self.loop and self.connected and RC in self._chars):
            return False
        asyncio.run_coroutine_threadsafe(self._write(RC, bytes([COMMANDS[name]])), self.loop)
        return True

    def start_pairing(self):
        self._call(self._pair_mode, True)

    def stop_pairing(self):
        self._call(self._pair_mode, False)

    def answer(self, yes):
        """The person's answer to "same code on your iPhone?"."""
        self._call(self._answer, yes)

    def forget(self):
        self._call(self._forget_async)

    def _call(self, fn, *args):
        if not self.loop:
            return
        if asyncio.iscoroutinefunction(fn):
            asyncio.run_coroutine_threadsafe(fn(*args), self.loop)
        else:
            self.loop.call_soon_threadsafe(fn, *args)

    # ---------- the BT thread ----------
    def _changed(self):
        try:
            self.on_change(self.snapshot())
        except Exception as e:
            log("on_change failed:", type(e).__name__)

    def _run(self):
        delay = 5
        while True:
            try:
                asyncio.run(self._main())
            except Exception as e:
                log(f"stopped ({type(e).__name__}: {str(e)[:80]}), retrying in {delay} s")
            self.up = self.connected = False
            self.music, self._sub, self._chars = None, None, {}
            self._changed()
            time.sleep(delay)
            delay = min(delay * 2, 60)

    async def _iface(self, path, name):
        node = await self.bus.introspect("org.bluez", path)
        return self.bus.get_proxy_object("org.bluez", path, node).get_interface(name)

    async def _main(self):
        self.loop = asyncio.get_running_loop()
        self.bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        self.advert, self.agent = _Advert(), _Agent(self)
        self.bus.export("/tingy/advert", self.advert)
        self.bus.export("/tingy/agent", self.agent)
        self.adapter_props = await self._iface(ADAPTER, "org.freedesktop.DBus.Properties")
        for key, val in (("Alias", Variant("s", NAME)), ("Powered", Variant("b", True)),
                         ("Pairable", Variant("b", False))):
            await self.adapter_props.call_set("org.bluez.Adapter1", key, val)
        self.adapter = await self._iface(ADAPTER, "org.bluez.Adapter1")
        agents = await self._iface("/org/bluez", "org.bluez.AgentManager1")
        await agents.call_register_agent("/tingy/agent", "DisplayYesNo")
        await agents.call_request_default_agent("/tingy/agent")
        self.adverts = await self._iface(ADAPTER, "org.bluez.LEAdvertisingManager1")
        await self.adverts.call_register_advertisement("/tingy/advert", {})
        self.objects = await self._iface("/", "org.freedesktop.DBus.ObjectManager")
        self.up = True
        log("ready, advertising")
        self._changed()
        while True:
            await self._poll()
            await asyncio.sleep(POLL_SECS)

    async def _poll(self):
        """Every 2 s: which phone is paired, is it connected, is AMS there to subscribe to?
        (Polling is simpler than following every BlueZ signal, and cheap at this rate.)"""
        objs = await self.objects.call_get_managed_objects()
        devs = {p: i["org.bluez.Device1"] for p, i in objs.items() if "org.bluez.Device1" in i}
        paired = [p for p, d in devs.items() if d["Paired"].value]
        changed = False

        # pairing finished? one phone at a time: forget the others
        if self.pair["state"] == "confirm" and self.pair.get("dev") in paired:
            new = self.pair["dev"]
            for p in paired:
                if p != new:
                    await self.adapter.call_remove_device(p)
            paired = [new]
            await (await self._iface(new, "org.freedesktop.DBus.Properties")).call_set(
                "org.bluez.Device1", "Trusted", Variant("b", True))     # reconnect without asking
            self.pair.update(state="paired")
            await self._pair_mode(False, keep_state=True)
            log("paired a phone")
            changed = True
        if self.pair["state"] in ("waiting", "confirm") and time.monotonic() > self.pair["until"]:
            await self._pair_mode(False)
            changed = True

        dev = paired[0] if paired else None
        phone = devs[dev].get("Alias", Variant("s", "iPhone")).value if dev else None
        connected = bool(dev and devs[dev]["Connected"].value)
        if (dev, phone, connected) != (self.dev, self.phone, self.connected):
            if connected != self.connected:
                log("phone connected" if connected else "phone disconnected")
            self.dev, self.phone, self.connected = dev, phone, connected
            changed = True
        if not connected and (self.music or self._sub):
            self.music, self._sub, self._chars = None, None, {}
            changed = True

        if connected and not self._sub:
            chars = {i["org.bluez.GattCharacteristic1"]["UUID"].value: p for p, i in objs.items()
                     if p.startswith(dev + "/") and "org.bluez.GattCharacteristic1" in i}
            if EU in chars:
                try:
                    await self._subscribe(chars)
                    changed = True
                except DBusError as e:
                    log("AMS subscribe failed:", e.text[:80])
        if changed:
            self._changed()

    async def _subscribe(self, chars):
        self._chars = {u: await self._iface(chars[u], "org.bluez.GattCharacteristic1")
                       for u in (RC, EU, EA) if u in chars}
        props = await self._iface(chars[EU], "org.freedesktop.DBus.Properties")
        props.on_properties_changed(lambda _i, ch, _x: "Value" in ch and self._update(bytes(ch["Value"].value)))
        await self._chars[EU].call_start_notify()
        self.music = {"player": "", "playing": False, "rate": 0.0, "elapsed": 0.0, "at": time.monotonic(),
                      "volume": None, "title": "", "artist": "", "album": "", "dur": 0.0}
        await self._write(EU, bytes([0, 0, 1, 2]))       # player: name, playback info, volume
        await self._write(EU, bytes([2, 0, 1, 2, 3]))    # track: artist, album, title, duration
        self._sub = chars[EU]
        log("subscribed to now playing")

    async def _write(self, uuid, data):
        try:
            await self._chars[uuid].call_write_value(data, {"type": Variant("s", "request")})
        except (DBusError, KeyError) as e:
            log("write failed:", getattr(e, "text", type(e).__name__)[:80])

    def _update(self, raw):
        """One AMS Entity Update: [entity, attribute, flags, UTF-8 value...]."""
        if len(raw) < 3 or self.music is None:
            return
        ent, attr, flags = raw[0], raw[1], raw[2]
        val = raw[3:].decode("utf-8", "replace")
        m = dict(self.music)
        if ent == 0 and attr == 0:
            m["player"] = val
        elif ent == 0 and attr == 1:
            # "state,rate,elapsed": the phone sends where it was at that moment and how fast
            # it's moving; we work out the position ourselves (see position()).
            parts = val.split(",")
            try:
                m["playing"] = parts[0] == "1"
                m["rate"] = float(parts[1]) if len(parts) > 1 and parts[1] else 0.0
                m["elapsed"] = float(parts[2]) if len(parts) > 2 and parts[2] else 0.0
            except ValueError:
                return
            m["at"] = time.monotonic()
        elif ent == 0 and attr == 2:
            try:
                m["volume"] = round(float(val) * 100) if val else None
            except ValueError:
                pass
        elif ent == 2 and attr in TRACK_FIELDS:
            key = TRACK_FIELDS[attr]
            if key == "dur":
                try:
                    m["dur"] = float(val) if val else 0.0
                except ValueError:
                    pass
            else:
                m[key] = val
                if flags & 1:            # truncated to fit one packet: fetch the whole thing
                    asyncio.ensure_future(self._read_full(ent, attr, key))
        self.music = m
        self._changed()

    async def _read_full(self, ent, attr, key):
        try:
            await self._write(EA, bytes([ent, attr]))
            full = bytes(await self._chars[EA].call_read_value({})).decode("utf-8", "replace")
        except (DBusError, KeyError):
            return
        if self.music is not None and full:
            self.music = dict(self.music, **{key: full})
            self._changed()

    # ---------- pairing ----------
    async def _pair_mode(self, on, keep_state=False):
        """Pair mode: Pairable on + a discoverable advertisement, for PAIR_SECS."""
        if not self.up:
            return
        try:
            await self.adapter_props.call_set("org.bluez.Adapter1", "Pairable", Variant("b", on))
            await self.adverts.call_unregister_advertisement("/tingy/advert")
            self.advert.discoverable = on
            await self.adverts.call_register_advertisement("/tingy/advert", {})
        except DBusError as e:
            log("pair mode:", e.text[:80])
        if on:
            self.pair = {"state": "waiting", "passkey": None, "phone": "", "until": time.monotonic() + PAIR_SECS}
            log("pair mode on")
        else:
            if self._fut and not self._fut.done():
                self._fut.set_result(False)
            if not keep_state:
                self.pair = {"state": None, "passkey": None, "phone": "", "until": 0.0}
        self._changed()

    async def _confirm(self, device, passkey):
        if self.pair["state"] not in ("waiting", "confirm"):
            raise _rejected("not in pair mode")
        try:
            props = await self._iface(device, "org.freedesktop.DBus.Properties")
            name = (await props.call_get("org.bluez.Device1", "Alias")).value
        except DBusError:
            name = ""
        self._fut = self.loop.create_future()
        self.pair.update(state="confirm", passkey=passkey, phone=name, dev=device)
        self._changed()
        try:
            yes = await asyncio.wait_for(self._fut, max(1.0, self.pair["until"] - time.monotonic()))
        except asyncio.TimeoutError:
            yes = False
        if not yes:
            if self.pair["state"] == "confirm":
                self.pair.update(state="failed")
                self._changed()
            raise _rejected("codes not confirmed")

    def _answer(self, yes, cancelled=False):
        if self._fut and not self._fut.done():
            self._fut.set_result(yes)
        elif cancelled and self.pair["state"] == "confirm":
            self.pair.update(state="failed")
            self._changed()

    async def _forget_async(self):
        if self.dev:
            try:
                await self.adapter.call_remove_device(self.dev)
                log("forgot the phone")
            except DBusError as e:
                log("forget:", e.text[:80])
        self.dev = self.phone = None
        self.connected, self.music, self._sub, self._chars = False, None, None, {}
        self._changed()

    def position(self, music=None):
        """Where the song is now: where it was when the phone last told us, plus how long
        it's been since then times the playback rate (1.0 playing, 0 paused)."""
        m = music or self.music
        if not m:
            return 0.0
        pos = m["elapsed"] + (m["rate"] * (time.monotonic() - m["at"]) if m["playing"] else 0.0)
        return max(0.0, min(pos, m["dur"])) if m["dur"] else max(0.0, pos)
