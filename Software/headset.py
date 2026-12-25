"""Headphone buttons (AirPods stem presses etc.) via Bluetooth AVRCP.

Two sources, both delivering into the same queue:
- We register as a media player with BlueZ (D-Bus, via libsystemd/ctypes - no
  extra package) and report playing/paused. Without that the AirPods sent a
  bare "play" for every gesture, double press included (live log, 15.12.2026).
  BlueZ then calls Play/Pause/Next/Previous on us.
- Whatever BlueZ doesn't route to a player arrives as key presses on a virtual
  input device "<headset> (AVRCP)" (needs the "input" group, pkenner has it).
Must never wake the display: presses happen in the pocket.

Ear detection: AirPods don't send a pause when taken out, they only report the
state of each bud over Apple's own L2CAP channel (undocumented protocol, bytes
verified live with AirPods Pro, 15.12.2026). See HeadsetButtons.ears.
"""
import ctypes
import glob
import os
import queue
import socket
import struct
import threading
import time

import connectivity

_EVENT = struct.Struct("llHHi")  # struct input_event: time (2 longs), type, code, value
_EV_KEY = 1
_RESCAN_S = 2

# linux/input-event-codes.h
KEYS = {
    164: "play_pause",
    200: "play", 207: "play",
    201: "pause", 119: "pause", 166: "pause",  # 166 = STOPCD
    163: "next", 165: "previous",
    208: "forward", 168: "rewind",
}

METHODS = {b"PlayPause": "play_pause", b"Play": "play", b"Pause": "pause", b"Stop": "pause",
           b"Next": "next", b"Previous": "previous"}

_PLAYER_PATH = b"/mp3player"
_REGISTER_S = 10  # re-register this often: survives a bluetoothd restart, else just "AlreadyExists"

_APPLE_VENDOR = "004c"
_APPLE_PSM = 0x1001
_APPLE_RETRY_S = 10
_APPLE_HELLO = bytes.fromhex("00000400010002000000000000000000")
_APPLE_SUBSCRIBE = bytes.fromhex("040004000f00ffffffff")
_APPLE_EARS = bytes.fromhex("040004000600")  # + 1 byte per bud: 0 = in ear, 1 = out, 2 = in case


def parse_ears(packet):
    """Number of buds in an ear, None if the packet is about something else."""
    if len(packet) < 8 or not packet.startswith(_APPLE_EARS):
        return None
    return packet[6:8].count(0)


def is_apple(device, sysfs="/sys/class/input"):
    try:
        with open(f"{sysfs}/{os.path.basename(device)}/device/id/vendor") as f:
            return f.read().strip() == _APPLE_VENDOR
    except OSError:
        return False


def parse(data):
    """Action name for one raw input_event, None for releases/other events."""
    _, _, ev_type, code, value = _EVENT.unpack(data)
    return KEYS.get(code) if ev_type == _EV_KEY and value == 1 else None


def find_device(sysfs="/sys/class/input"):
    for path in glob.glob(f"{sysfs}/event*/device/name"):
        try:
            with open(path) as f:
                if f.read().strip().endswith("(AVRCP)"):
                    return "/dev/input/" + os.path.basename(os.path.dirname(os.path.dirname(path)))
        except OSError:
            pass  # headset disconnected between glob and open
    return None


class _BusError(ctypes.Structure):
    _fields_ = [("name", ctypes.c_char_p), ("message", ctypes.c_char_p), ("need_free", ctypes.c_int)]


class HeadsetButtons:
    def __init__(self):
        self.status = "Stopped"  # main.py keeps this at "Playing"/"Paused"/"Stopped"
        self.ears = None  # buds currently in an ear, None = unknown (not connected, not AirPods)
        self._actions = queue.SimpleQueue()
        threading.Thread(target=self._read_keys, daemon=True).start()
        threading.Thread(target=self._run_player, daemon=True).start()
        threading.Thread(target=self._watch_ears, daemon=True).start()

    def _run_player(self):
        while True:
            try:
                self._serve_player()
            except OSError as e:
                print(f"headset: D-Bus-Fehler, neuer Versuch: {e}", flush=True)
            time.sleep(_REGISTER_S)

    def _serve_player(self):
        sd = ctypes.CDLL("libsystemd.so.0")
        sd.sd_bus_message_get_member.argtypes = [ctypes.c_void_p]
        sd.sd_bus_message_get_member.restype = ctypes.c_char_p
        sd.sd_bus_reply_method_return.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        sd.sd_bus_wait.argtypes = [ctypes.c_void_p, ctypes.c_uint64]

        def check(result):
            if result < 0:
                raise OSError(-result, os.strerror(-result))
            return result

        @ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
        def on_message(message, _userdata, _error):
            action = METHODS.get(sd.sd_bus_message_get_member(message))
            if action is None:
                return 0  # sd-bus answers "unknown method"
            self._actions.put(action)
            return sd.sd_bus_reply_method_return(message, None)

        bus = ctypes.c_void_p()
        check(sd.sd_bus_open_system(ctypes.byref(bus)))
        try:
            check(sd.sd_bus_add_object(bus, None, _PLAYER_PATH, on_message, None))
            sent = None
            next_register = 0
            while True:
                while check(sd.sd_bus_process(bus, None)):
                    pass
                status = self.status.encode()
                if time.monotonic() >= next_register:
                    next_register = time.monotonic() + _REGISTER_S
                    error = _BusError()
                    result = sd.sd_bus_call_method(
                        bus, b"org.bluez", b"/org/bluez/hci0", b"org.bluez.Media1", b"RegisterPlayer",
                        ctypes.byref(error), None, b"oa{sv}", _PLAYER_PATH, 6,
                        b"PlaybackStatus", b"s", status, b"CanControl", b"b", 1,
                        b"CanPlay", b"b", 1, b"CanPause", b"b", 1,
                        b"CanGoNext", b"b", 1, b"CanGoPrevious", b"b", 1)
                    sd.sd_bus_error_free(ctypes.byref(error))
                    if result >= 0:  # otherwise already registered, or bluetoothd is away
                        print("headset: als Player bei BlueZ angemeldet", flush=True)
                        sent = status
                if status != sent:
                    check(sd.sd_bus_emit_signal(
                        bus, _PLAYER_PATH, b"org.freedesktop.DBus.Properties", b"PropertiesChanged",
                        b"sa{sv}as", b"org.mpris.MediaPlayer2.Player", 1,
                        b"PlaybackStatus", b"s", status, 0))
                    sent = status
                check(sd.sd_bus_wait(bus, 100_000))  # us - also the delay for status changes
        finally:
            sd.sd_bus_flush_close_unref(bus)

    def _watch_ears(self):
        while True:
            device = find_device()
            if device and is_apple(device):
                for known in connectivity.bluetooth_known_devices():
                    if known["connected"]:
                        try:
                            self._read_ears(known["mac"])
                        except OSError as e:
                            print(f"headset: Ohr-Erkennung getrennt: {e}", flush=True)
                        self.ears = None
            time.sleep(_APPLE_RETRY_S)

    def _read_ears(self, mac):
        with socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, socket.BTPROTO_L2CAP) as s:
            s.settimeout(10)
            s.connect((mac, _APPLE_PSM))
            s.send(_APPLE_HELLO)
            s.recv(1024)
            s.send(_APPLE_SUBSCRIBE)
            s.settimeout(None)
            while packet := s.recv(1024):
                ears = parse_ears(packet)
                if ears is not None and ears != self.ears:
                    print(f"headset: {ears} im Ohr", flush=True)
                    self.ears = ears

    def _read_keys(self):
        while True:
            device = find_device()
            if device:
                try:
                    with open(device, "rb", buffering=0) as f:
                        while data := f.read(_EVENT.size):
                            action = parse(data)
                            if action:
                                self._actions.put(action)
                except OSError:
                    pass  # disconnected (ENODEV), or udev hasn't set permissions yet
            time.sleep(_RESCAN_S)

    def poll(self):
        actions = []
        while not self._actions.empty():
            actions.append(self._actions.get())
        return actions
