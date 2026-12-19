"""Offline fixtures for the A84 cable and the shared Smart Wireless Device receiver."""
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import _hidstub  # noqa: F401
import hid
import hid_guard
import known_ids
import server
from providers import dareu_keyboard as keyboard


QUERY = bytes.fromhex("00 04 F6") + bytes(62)


def reply(level):
    return bytes((0, 4, 0xF6, 0, 1, level)) + bytes(59)


def wired(**changes):
    return dict({
        "vendor_id": 0x260D, "product_id": 0x0022, "release_number": 0x0109,
        "manufacturer_string": "DAREU", "product_string": "A84 Keyboard",
        "physical_id": r"pnp:usb\vid_260d&pid_0022\fixture",
        "path": rb"\\?\hid#vid_260d&pid_0022&mi_00#fixture",
        "interface_number": 0, "usage_page": 1, "usage": 6,
        "input_report_length": 9, "output_report_length": 2,
        "feature_report_length": 65, "feature_report_sizes": {"0": 65},
        "feature_report_proof": "caps",
    }, **changes)


def receiver():
    base = dict(vendor_id=0x05AC, product_id=0x024F, release_number=0x0120,
                manufacturer_string="Smart", product_string="Smart Wireless Device",
                physical_id=r"pnp:usb\vid_05ac&pid_024f\fixture")
    paths = rb"\\?\hid#vid_05ac&pid_024f&mi_"
    rows = [wired(**base, path=paths + b"00#fixture")]
    for col, (page, usage, length) in enumerate(
            [(12, 1, 3), (1, 0x80, 2), (1, 6, 16), (1, 2, 8), (0xFFFF, 1, 4)], 1):
        rows.append(dict(base, path=paths + f"01&col{col:02d}#fixture".encode(),
                         interface_number=1, usage_page=page, usage=usage,
                         input_report_length=length, output_report_length=0))
    return rows


def poll(rows, replies=(), written=65):
    dev = Mock(spec=["open_path", "send_feature_report", "get_feature_report", "close",
                     "read", "write", "get_input_report", "set_output_report"])
    dev.send_feature_report.return_value = written
    dev.get_feature_report.side_effect = replies
    with patch.object(hid, "device", return_value=dev) as factory, patch("time.sleep"):
        statuses = server.scoped_poll(keyboard.DareuKeyboardProvider(), rows, rows[0]["physical_id"])
    return statuses, dev, factory


class DareuKeyboardTests(unittest.TestCase):
    def test_reply_requires_exact_status_and_padding(self):
        for level in (0, 1, 73, 100):
            self.assertEqual(keyboard.parse_reply(reply(level)), level)
            self.assertEqual(keyboard.parse_reply(list(reply(level))), level)
        good = reply(73)
        for raw in (None, b"", QUERY, good[:-1], good + b"\0", reply(101), reply(255),
                    list(good[:5]) + [True] + list(good[6:])):
            self.assertIsNone(keyboard.parse_reply(raw), raw)
        for index in (0, 1, 2, 3, 4, 6, 64):
            bad = bytearray(good)
            bad[index] ^= 1
            self.assertIsNone(keyboard.parse_reply(bytes(bad)), index)

    def test_only_fixed_feature_query_and_first_three_reads_discarded(self):
        info = wired()
        statuses, dev, _ = poll([info], [reply(88)] * 3 + [reply(47)] * 3)
        status, = statuses
        self.assertEqual((status.kind, status.level, status.online), ("keyboard", 47, True))
        self.assertIn("A84", status.name)
        self.assertFalse(status.charging_known)
        self.assertEqual(status.physical_id, info["physical_id"])
        self.assertEqual(dev.method_calls, [
            call.open_path(info["path"]), call.send_feature_report(QUERY),
            *[call.get_feature_report(0, 65)] * 4, call.close(),
        ])

    def test_echo_never_becomes_zero_and_reads_are_bounded(self):
        statuses, dev, _ = poll([wired()], [reply(88)] * 3 + [QUERY] * 3 + [reply(75)])
        status, = statuses
        self.assertIsNone(status.level)
        self.assertFalse(status.online)
        dev.send_feature_report.assert_called_once_with(QUERY)
        self.assertEqual(dev.get_feature_report.call_args_list, [call(0, 65)] * 6)
        dev.close.assert_called_once_with()

    def test_short_write_and_read_error_close_without_retry(self):
        for written, reads in ((64, 0), (-1, 0), (65, 1)):
            with self.subTest(written=written):
                statuses, dev, _ = poll([wired()], [OSError("read failed")], written)
                status, = statuses
                self.assertIsNone(status.level)
                self.assertFalse(status.online)
                dev.send_feature_report.assert_called_once_with(QUERY)
                self.assertEqual(dev.get_feature_report.call_count, reads)
                dev.close.assert_called_once_with()

    def assert_rejected(self, rows):
        statuses, _, factory = poll(rows)
        factory.assert_not_called()
        self.assertEqual(statuses, [])

    def test_unproven_or_ambiguous_wired_endpoint_never_opens(self):
        info = wired()
        for change in (
            dict(vendor_id=0x05AC), dict(product_id=0x0023), dict(release_number=0x0110),
            dict(product_string="A100 Keyboard"), dict(manufacturer_string="Smart"),
            dict(interface_number=1), dict(usage_page=12), dict(usage=2),
            dict(input_report_length=8), dict(output_report_length=0),
            dict(feature_report_length=64), dict(feature_report_proof="failed"),
            dict(report_descriptor_error="invalid report descriptor"),
            dict(feature_report_sizes=None), dict(feature_report_sizes={"1": 65}),
            dict(feature_report_sizes={"0": 65, "1": 4}),
            dict(physical_id="collection:1"), dict(physical_id=receiver()[0]["physical_id"]),
            dict(path=receiver()[0]["path"]), dict(path=info["path"].replace(b"mi_00", b"mi_01")),
            dict(path=info["path"].removesuffix(b"fixture")), dict(path=info["path"] + b"\0junk"),
        ):
            with self.subTest(change=change):
                self.assert_rejected([dict(info, **change)])
        self.assert_rejected([info, dict(info, path=info["path"] + b"2")])

    def test_shared_receiver_has_one_neutral_card_and_no_hid_io(self):
        rows = receiver()
        statuses, _, factory = poll(rows[::-1])
        factory.assert_not_called()
        status, = statuses
        self.assertEqual(status.kind, "keyboard")
        self.assertNotIn("A84", status.name.upper())
        self.assertFalse(status.online)
        self.assertIs(status.connection_known, False)
        self.assertIsNone(status.level)
        record = server.normalise(status, None, server.utcnow())
        self.assertEqual((record["percent"], record["charging"], record["connectionState"],
                          record["measurementState"]), (None, None, "unconfirmed", "unknown"))
        self.assertEqual(record["verificationLevel"], "D")
        self.assertFalse(record["fresh"])

    def test_shared_receiver_requires_same_parent_and_complete_layout(self):
        rows = receiver()
        for index in range(len(rows)):
            with self.subTest(missing=index):
                self.assert_rejected(rows[:index] + rows[index + 1:])
        for change in (dict(physical_id=rows[-1]["physical_id"] + "2"),
                       dict(path=rows[1]["path"]), dict(usage_page=0xFF60),
                       dict(input_report_length=32), dict(output_report_length=4)):
            with self.subTest(change=change):
                self.assert_rejected(rows[:-1] + [dict(rows[-1], **change)])
        for change in (dict(product_string="2.4G Wireless Receiver"),
                       dict(manufacturer_string="DAREU"), dict(release_number=0x0121)):
            self.assert_rejected([dict(row, **change) for row in rows])
        self.assert_rejected([dict(rows[0], feature_report_proof="failed")] + rows[1:])

    def test_layout_cannot_mix_two_physical_receivers(self):
        rows = receiver()
        rows[-1]["physical_id"] += "2"
        with patch.object(hid, "device") as factory, patch.object(keyboard.hidlist, "enumerate", return_value=rows):
            self.assertEqual(keyboard.DareuKeyboardProvider().poll(), [])
        factory.assert_not_called()

    def test_guard_rejects_output_and_altered_feature_frames(self):
        path = wired()["path"]
        dev = Mock()
        wireless = receiver()[0]["path"]
        policy = hid_guard.policy_for("dareu_keyboard", allowed_paths=[path, wireless])
        guard = hid_guard.GuardedHidDevice(dev, policy)
        with self.assertLogs("halo_battery", level="WARNING"):
            with self.assertRaises(hid_guard.HidWriteBlockedError):
                guard.open_path(wireless)
            guard.open_path(path)
            for bad in (QUERY[:-1], QUERY + b"\0", QUERY[:-1] + b"\1", reply(1), bytes(65)):
                with self.assertRaises(hid_guard.HidWriteBlockedError):
                    guard.send_feature_report(bad)
            with self.assertRaises(hid_guard.HidWriteBlockedError):
                guard.write(QUERY)
            guard.send_feature_report(QUERY)
            with self.assertRaises(hid_guard.HidWriteBlockedError):
                guard.send_feature_report(QUERY)
        self.assertEqual(dev.method_calls, [call.open_path(path), call.send_feature_report(QUERY)])

    def test_routing_and_shared_receiver_exclusion_from_index(self):
        name = keyboard.DareuKeyboardProvider.name
        self.assertIs(server.provider_class(name), keyboard.DareuKeyboardProvider)
        self.assertIn(name, server.CANDIDATE_GATED_PROVIDERS)
        for rows in ([wired()], receiver()):
            self.assertIn(rows[0]["vendor_id"], server.PROVIDER_VIDS[name])
            self.assertEqual(server.recognized_candidate_count(name, rows), 1)
        self.assertEqual(server.recognized_candidate_count(name, [wired(product_string="Other")]), 0)
        devices = known_ids.build_index()["devices"]
        self.assertEqual([(d["vendorId"], d["productId"], d["kind"]) for d in devices
                          if d["provider"] == name], [(0x260D, 0x0022, "keyboard")])
        self.assertFalse(any((d["vendorId"], d["productId"]) == (0x05AC, 0x024F) for d in devices))


if __name__ == "__main__":
    unittest.main()
