"""DAREU A84 USB battery and Smart 2.4 GHz keyboard receiver discovery.

The receiver shares its identity with at least the A100. It is presence
evidence only. The battery request is specific to the A84 cable endpoint.
"""
from __future__ import annotations

import time

import hid_guard
from . import hidlist
from .base import DeviceStatus, Provider
from .driver_queries import valid_parent

VID = 0x260D
PIDS = {0x0022: "DAREU A84 Keyboard"}
RECEIVER = (0x05AC, 0x024F)
REQUEST = b"\x00\x04\xf6" + bytes(62)
# Collection suffix -> usage page, usage, input length, output length.
SMART_LAYOUT = {
    "mi_00": (1, 6, 9, 2),
    "mi_01&col01": (0x0C, 1, 3, 0),
    "mi_01&col02": (1, 0x80, 2, 0),
    "mi_01&col03": (1, 6, 16, 0),
    "mi_01&col04": (1, 2, 8, 0),
    "mi_01&col05": (0xFFFF, 1, 4, 0),
}


def _path(info):
    path = info.get("path")
    if isinstance(path, bytes):
        path = path.decode("ascii", "replace")
    return path.lower() if isinstance(path, str) and "\0" not in path else ""


def _keyboard_feature(info):
    return (info.get("interface_number") == 0
            and info.get("usage_page") == 1 and info.get("usage") == 6
            and info.get("input_report_length") == 9 and info.get("output_report_length") == 2
            and info.get("feature_report_length") == 65
            and info.get("feature_report_sizes") == {"0": 65}
            and info.get("feature_report_proof") in ("caps", "descriptor")
            and not info.get("report_descriptor_error"))


def _smart_receiver(infos):
    if len(infos) != len(SMART_LAYOUT):
        return False
    seen = set()
    for info in infos:
        path = _path(info)
        prefix = r"\\?\hid#vid_05ac&pid_024f&"
        if (not path.startswith(prefix) or not valid_parent(info)
                or (info["vendor_id"], info["product_id"]) != RECEIVER
                or info.get("physical_id") != infos[0].get("physical_id")
                or info.get("manufacturer_string") != "Smart"
                or info.get("product_string") != "Smart Wireless Device"
                or info.get("release_number") != 0x0120):
            return False
        suffix, _, instance = path[len(prefix):].partition("#")
        shape = (info.get("usage_page"), info.get("usage"),
                 info.get("input_report_length"), info.get("output_report_length"))
        if (not instance or suffix in seen or SMART_LAYOUT.get(suffix) != shape
                or info.get("interface_number") != (0 if suffix == "mi_00" else 1)
                or suffix == "mi_00" and not _keyboard_feature(info)):
            return False
        seen.add(suffix)
    return True


def select_keyboard(infos):
    """Return a single physical group's keyboard or receiver, never a VID-only guess."""
    if _smart_receiver(infos):
        return "receiver"
    targets = [d for d in infos if d.get("interface_number") == 0
               and d.get("usage_page") == 1 and d.get("usage") == 6]
    if len(targets) != 1:
        return None
    info = targets[0]
    if (info.get("vendor_id") == VID and info.get("product_id") in PIDS
            and info.get("release_number") == 0x0109
            and info.get("manufacturer_string") == "DAREU"
            and info.get("product_string") == "A84 Keyboard"
            and valid_parent(info) and _keyboard_feature(info)
            and _path(info).startswith(r"\\?\hid#vid_260d&pid_0022&mi_00#")
            and _path(info).split("#")[2]):
        return info
    return None


def parse_reply(raw):
    """Firmware 0109 returns one percentage byte and zero padding, including byte 15."""
    if (not isinstance(raw, (bytes, bytearray, list, tuple)) or len(raw) != 65
            or any(type(b) is not int or not 0 <= b <= 255 for b in raw)):
        return None
    if bytes(raw[:5]) == b"\x00\x04\xf6\x00\x01" and raw[5] <= 100 and not any(raw[6:]):
        return raw[5]
    return None


def _read_usb(path):
    dev = hid_guard.open_device("dareu_keyboard", allowed_paths=(path,))
    try:
        dev.open_path(path)
        written = dev.send_feature_report(REQUEST)
        if type(written) is not int or written != len(REQUEST):
            return None
        # Match the driver's three settling reads before accepting a reply.
        for attempt in range(6):
            time.sleep(0.010)
            data = dev.get_feature_report(0, 65)
            if attempt >= 3:
                level = parse_reply(data)
                if level is not None:
                    return level
        return None
    finally:
        dev.close()


class DareuKeyboardProvider(Provider):
    name = "dareu_keyboard"

    def poll(self):
        target = select_keyboard(hidlist.enumerate())
        if target is None:
            return []
        if target == "receiver":
            return [DeviceStatus("dareu:smart", "Smart 2.4G 无线键盘", online=False,
                                 source=self.name, kind="keyboard", connection_known=False,
                                 charging_known=False, verification_level="D")]
        try:
            level = _read_usb(target["path"])
        except (OSError, ValueError, RuntimeError):
            level = None
        return [DeviceStatus("dareu:a84:usb", PIDS[target["product_id"]], level,
                             online=level is not None, source=self.name, kind="keyboard",
                             connection_known=level is not None, charging_known=False)]
