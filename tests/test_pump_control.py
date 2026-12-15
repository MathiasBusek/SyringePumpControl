import csv
import tempfile
import time
import unittest
from decimal import Decimal
from pathlib import Path
from queue import Empty
from threading import Event

from controller import Controller
from protocol import BasicLink, NoReply, SimulatedSerial, counters, wire_number
from schedule import load_csv, parse_step, save_csv, validate


class ProtocolTests(unittest.TestCase):
    def test_fragmented_reply_rejects_other_address(self):
        class NoisySerial(SimulatedSerial):
            def write(self, data):
                self.buffer.extend(b"noise\x0201W\x03\x02broken")
                return super().write(data)

        link = BasicLink(NoisySerial(), 19200)
        reply = link.exchange(2, "VOL")
        self.assertEqual((reply.state, reply.data), ("S", "0.5ML"))
        self.assertEqual(counters("I.025W10.24UL"), (Decimal(".025"), Decimal("10.24"), "UL"))

    def test_timeout_blocks_writes_but_allows_unconfirmed_stop(self):
        class DelayedSerial(SimulatedSerial):
            def __init__(self):
                super().__init__()
                self.writes = []

            def write(self, data):
                self.writes.append(data)
                return len(data)

        transport = DelayedSerial()
        link = BasicLink(transport, 19200)
        link.timeout = 0.035
        with self.assertRaises(NoReply):
            link.exchange(2, "RUN")
        with self.assertRaisesRegex(NoReply, "uncertain link"):
            link.exchange(2, "RUN")
        with self.assertRaisesRegex(NoReply, "Stop sent, reply unverified"):
            link.send_unconfirmed_stop(2)
        self.assertEqual(transport.writes, [b"02RUN\r", b"02STP\r"])

    def test_validates_wire_precision_without_rounding(self):
        self.assertEqual(wire_number(Decimal("99.9900")), "99.99")
        for value in ("10000", "12.345", ".0001"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                wire_number(Decimal(value))


class ScheduleTests(unittest.TestCase):
    def test_qt_volume_semantics_and_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "schedule.csv")
            with path.open("w", newline="", encoding="utf-8-sig") as file:
                csv.writer(file).writerows([
                    ("Time", "Pump", "Volume", "Rate", "Flow Unit", "Withdraw", ""),
                    ("0", "", "", "", "", "", ""),
                    ("1m2s", "0", "50", "300", "0", "1", ""),
                ])
            steps = load_csv(path)
            self.assertEqual(len(steps), 1)
            self.assertEqual(steps[0].cells(), ("62", "00", "50 native", "300", "UM", "WDR"))
            self.assertEqual(steps[0].pump_volume("UL"), "50")
            save_csv(path, steps)
            self.assertEqual(load_csv(path), steps)

    def test_validates_timing_and_converts_millilitres(self):
        step = parse_step(("0", "02", ".05", "10", "0", "INF"))
        self.assertEqual(step.pump_volume("UL"), "50")
        self.assertEqual(step.pump_volume("ML"), "0.05")
        with self.assertRaisesRegex(ValueError, "only one row"):
            validate([step, step])
        for invalid in ("-1", "3seconds", "0.5", "1s1m"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_step((invalid, "2", "1", "1", "UM", "WDR"))


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.control = Controller()
        self.pumps = {}
        self.errors = []
        self.job("connect", "", 19200, True)
        self.job("scan", 0, 2)

    def tearDown(self):
        self.control.submit("shutdown")
        self.control.thread.join(3)

    def event(self, expected, timeout=4):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                kind, value = self.control.events.get(timeout=0.1)
            except Empty:
                continue
            if kind == "pumps":
                self.pumps = value
            if kind == "error":
                self.errors.append(value)
            if (kind, value) == expected:
                return
        self.fail(f"Timed out waiting for {expected}. Errors: {self.errors}")

    def job(self, name, *args, urgent=False):
        self.control.submit(name, *args, urgent=urgent)
        self.event(("done", name))

    def test_single_pump_stop_resume_clear_and_units(self):
        self.assertEqual(set(self.pumps), {0, 2})
        self.assertEqual(self.pumps[0].volume_unit, "UL")
        self.assertEqual(self.pumps[2].volume_unit, "ML")
        self.job("set_value", 0, "direction", "WDR")
        self.job("start_pump", 0, self.pumps[0].settings(), False)
        self.assertEqual(self.pumps[0].state, "W")
        self.assertEqual(self.pumps[2].state, "S")
        self.job("stop", 0, False, urgent=True)
        self.assertEqual(self.pumps[0].state, "P")
        self.job("start_pump", 0, self.pumps[0].settings(), False)
        self.assertEqual(self.pumps[0].state, "W")
        self.job("stop", 0, True, urgent=True)
        self.assertEqual(self.pumps[0].state, "S")
        self.job("clear_counter", 0, "WDR")
        self.assertEqual(self.pumps[0].withdrawn, 0)
        self.job("set_value", 0, "diameter", Decimal("19.05"))
        self.assertEqual(self.pumps[0].volume_unit, "ML")
        self.assertFalse(self.errors)

    def test_batch_and_schedule_execute_every_row(self):
        self.job("batch_settings", "direction", [(0, "WDR", ""), (2, "WDR", "")])
        self.assertTrue(all(pump.direction == "WDR" for pump in self.pumps.values()))
        steps = [
            parse_step(("0", "0", "0.001", "600", "UM", "INF")),
            parse_step(("0", "2", "0.01", "6", "MM", "WDR")),
        ]
        self.job("start_schedule", steps)
        self.event(("schedule", (False, "Schedule complete")))
        self.job("refresh", 0)
        self.job("refresh", 2)
        self.assertEqual(self.pumps[0].infused, Decimal(1))
        self.assertEqual(self.pumps[2].withdrawn, Decimal(".01"))
        self.assertFalse(self.errors)

    def test_cancel_stops_started_pumps_and_skips_later_rows(self):
        steps = [
            parse_step(("0", "0", "0.5", "300", "UM", "INF")),
            parse_step(("3s", "2", "0.01", "6", "MM", "WDR")),
        ]
        self.job("start_schedule", steps)
        self.event(("schedule", (True, "Next row 2 at 3 s")))
        self.job("cancel_schedule", urgent=True)
        self.assertEqual(self.pumps[0].state, "P")
        self.assertEqual(self.pumps[2].state, "S")
        self.assertFalse(self.errors)

    def test_preflight_invalid_target_prevents_first_run(self):
        steps = [
            parse_step(("0", "0", "0.001", "600", "UM", "INF")),
            parse_step(("0", "2", "0.0001", "6", "MM", "WDR")),
        ]
        self.job("start_schedule", steps)
        self.assertIn("Row 2", self.errors[-1])
        self.assertTrue(all(pump.state == "S" for pump in self.pumps.values()))

    def test_priority_stop_cancels_an_older_queued_start(self):
        entered, release = Event(), Event()

        def hold():
            entered.set()
            release.wait(2)

        self.control.hold = hold
        self.control.submit("hold")
        self.assertTrue(entered.wait(2))
        self.control.submit("start_pump", 0, self.pumps[0].settings(), False)
        self.control.submit("stop", None, False, urgent=True)
        release.set()
        self.event(("done", "start_pump"))
        self.assertEqual(self.pumps[0].state, "S")


if __name__ == "__main__":
    unittest.main()
