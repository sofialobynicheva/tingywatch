"""
wifi.py: WiFi through NetworkManager, for the Settings app.

Two ways in, picked by whether a password is involved:
- nmcli (the command line tool) for everything WITHOUT a secret: status, scan, the saved
  list, connecting to a saved network, forgetting one.
- NetworkManager's D-Bus API (dbus-fast) for adding a NEW network with its password. A
  command's arguments are readable by every process on the machine (`ps`, /proc/*/cmdline),
  so `nmcli ... password X` would expose it. Over D-Bus the password travels inside a
  message to NetworkManager, which stores it in /etc/NetworkManager/system-connections/
  (root-only, mode 600). This module never logs, prints or keeps it.

Permission: the app runs as a normal user. A polkit rule (polkit/50-tingywatch-wifi.rules)
lets that one user do exactly three NetworkManager actions: wifi.scan, network-control
(connect/disconnect) and settings.modify.system (add/delete saved networks).

Every function here blocks (a scan takes a few seconds, a connection up to ~30 s):
call them from a background thread, never from the drawing loop.
"""
import subprocess, time

IFACE = "wlan0"

def split_terse(line):
    """nmcli -t separates fields with ':' and escapes ':' and '\\' inside values with '\\'.
    So 'yes:My\\:Net:80' is ['yes', 'My:Net', '80']."""
    out, cur, esc = [], "", False
    for ch in line:
        if esc:
            cur += ch
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == ":":
            out.append(cur)
            cur = ""
        else:
            cur += ch
    out.append(cur)
    return out

def nmcli(*args, timeout=15):
    """Run nmcli; returns (ok, stdout lines). Never pass a secret through here."""
    try:
        r = subprocess.run(["nmcli", *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        print("wifi: nmcli", args[0] if args else "", type(e).__name__)
        return False, []
    if r.returncode:
        # nmcli's error text names the network at most, never the password
        print(f"wifi: nmcli {' '.join(args[:3])} failed ({r.returncode}): {r.stderr.strip()[:120]}")
    return r.returncode == 0, [l for l in r.stdout.splitlines() if l]

def current():
    """(ssid, signal 0-100) of the network wlan0 is on, or None. Uses the last scan
    (--rescan no), so it's cheap enough to call every few seconds."""
    ok, lines = nmcli("-t", "-f", "ACTIVE,SSID,SIGNAL", "device", "wifi", "list", "--rescan", "no")
    for line in lines:
        f = split_terse(line)
        if len(f) >= 3 and f[0] == "yes" and f[1]:
            return f[1], int(f[2] or 0)
    return None

def saved():
    """{ssid: uuid} of saved WiFi networks. A saved network's name isn't always its SSID
    (Raspberry Pi Imager calls it "preconfigured"), so read the SSID of each."""
    ok, lines = nmcli("-t", "-f", "UUID,TYPE", "connection", "show")
    out = {}
    for line in lines:
        uuid, typ = (split_terse(line) + ["", ""])[:2]
        if typ != "802-11-wireless":
            continue
        ok, ssid = nmcli("-g", "802-11-wireless.ssid", "connection", "show", "uuid", uuid)
        if ok and ssid:
            out[ssid[0]] = uuid
    return out

def scan(rescan=True):
    """Networks in range: [(ssid, signal, secured, security)], strongest first, one entry
    per SSID (a network with several access points shows up once, with the best signal).
    Hidden networks (no SSID) are skipped."""
    ok, lines = nmcli("-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list",
                      "--rescan", "yes" if rescan else "no", timeout=30)
    best = {}
    for line in lines:
        f = split_terse(line)
        if len(f) < 3 or not f[0]:
            continue
        ssid, signal, sec = f[0], int(f[1] or 0), f[2].strip()
        if ssid not in best or signal > best[ssid][1]:
            best[ssid] = (ssid, signal, bool(sec) and sec != "--", sec)
    return sorted(best.values(), key=lambda n: -n[1])

def up(uuid):
    """Connect to a saved network. Waits up to 30 s. True if it connected."""
    ok, _ = nmcli("-w", "30", "connection", "up", "uuid", uuid, timeout=40)
    return ok

def forget(uuid):
    """Delete a saved network (its stored password goes with it)."""
    ok, _ = nmcli("connection", "delete", "uuid", uuid)
    return ok

def key_mgmt(security):
    """nmcli's SECURITY column -> NetworkManager's key-mgmt. 'WPA3' alone needs SAE;
    mixed 'WPA2 WPA3' networks accept the WPA2 way (wpa-psk). None = open network.
    WEP and enterprise (802.1X) networks aren't supported here."""
    sec = security.split()
    if not sec or sec == ["--"]:
        return None
    if "802.1X" in sec or any(s.startswith("WEP") for s in sec):
        raise ValueError("Enterprise or WEP networks aren't supported")
    return "sae" if sec == ["WPA3"] else "wpa-psk"

def connect_new(ssid, password, security, timeout=40):
    """Add a new network with its password and connect. Returns (ok, message).
    If it doesn't connect (wrong password, out of range), the new profile is deleted
    again, so a wrong password is never kept."""
    import asyncio
    try:
        km = key_mgmt(security)
    except ValueError as e:
        return False, str(e)
    if km and not 8 <= len(password) <= 63:
        return False, "WiFi passwords are 8 to 63 characters"
    try:
        conn_path = asyncio.run(_add_and_activate(ssid, password if km else None, km))
    except Exception as e:
        text = getattr(e, "text", "") or type(e).__name__        # D-Bus error text, never the request
        print("wifi: add failed:", text[:120])
        if "ermission" in text or "uthoriz" in text or "privilege" in text.lower():
            return False, "No permission (is the polkit rule installed?)"
        return False, "NetworkManager refused it"
    # NetworkManager is connecting now; watch wlan0 until it's on this network or gives up
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        time.sleep(1)
        ok, lines = nmcli("-g", "GENERAL.STATE,GENERAL.CONNECTION", "device", "show", IFACE)
        state = lines[0] if lines else ""
        if state.startswith("100") and len(lines) > 1 and lines[1] == ssid:
            return True, "Connected"
        if time.monotonic() - t0 > 5 and state.startswith(("20", "30")):   # back to disconnected: it failed
            break
    try:
        asyncio.run(_delete(conn_path))
    except Exception as e:
        print("wifi: cleanup failed:", type(e).__name__)
    return False, "Wrong password? Nothing was saved." if km else "Couldn't connect"

NM = "org.freedesktop.NetworkManager"

async def _bus():
    from dbus_fast.aio import MessageBus
    from dbus_fast import BusType
    return await MessageBus(bus_type=BusType.SYSTEM).connect()

async def _iface(bus, path, name):
    intro = await bus.introspect(NM, path)
    return bus.get_proxy_object(NM, path, intro).get_interface(name)

async def _add_and_activate(ssid, password, km):
    """AddAndActivateConnection: NetworkManager saves the profile (system-wide, so it
    reconnects at boot without anyone logged in) and starts connecting."""
    from dbus_fast import Variant
    settings = {
        "connection": {"id": Variant("s", ssid), "type": Variant("s", "802-11-wireless"),
                       "autoconnect": Variant("b", True)},
        "802-11-wireless": {"ssid": Variant("ay", ssid.encode()), "mode": Variant("s", "infrastructure")},
    }
    if km:
        settings["802-11-wireless-security"] = {"key-mgmt": Variant("s", km), "psk": Variant("s", password)}
    bus = await _bus()
    try:
        nm = await _iface(bus, "/org/freedesktop/NetworkManager", NM)
        dev = await nm.call_get_device_by_ip_iface(IFACE)
        conn_path, _active = await nm.call_add_and_activate_connection(settings, dev, "/")
        return conn_path
    finally:
        bus.disconnect()

async def _delete(conn_path):
    bus = await _bus()
    try:
        c = await _iface(bus, conn_path, NM + ".Settings.Connection")
        await c.call_delete()
    finally:
        bus.disconnect()
