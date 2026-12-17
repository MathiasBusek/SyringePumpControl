"""Serialized pump control, readback, and elapsed-time schedule execution."""

from __future__ import annotations

import itertools
import time
from dataclasses import dataclass, field, replace
from decimal import Decimal, ROUND_HALF_UP
from queue import Empty, PriorityQueue, Queue
from threading import Event, Thread

from protocol import (
    ALARMS, ERRORS, RATE_UNITS, BasicLink, Interrupted, NoReply, PumpError,
    SimulatedSerial, counters, measurement, number, open_port, to_ml, wire_number,
)
from schedule import validate


@dataclass
class Pump:
    address: int
    state: str = "?"
    diameter: Decimal | None = None
    rate: Decimal | None = None
    rate_unit: str = ""
    volume: Decimal | None = None
    volume_unit: str = ""
    direction: str = ""
    infused: Decimal | None = None
    withdrawn: Decimal | None = None
    counter_unit: str = ""
    ready: bool = False
    fault: str = ""
    baseline: tuple | None = None  # Counter/target in mL, plus the run's direction

    def progress(self):
        if self.baseline is None or self.infused is None or self.withdrawn is None:
            return None
        initial, target, direction = self.baseline
        counter = self.infused if direction == "INF" else self.withdrawn
        delta = to_ml(counter, self.counter_unit) - initial
        return min(100, 100 * float(delta / target)) if delta >= 0 else None

    def settings(self):
        return (self.diameter, self.rate, self.rate_unit, self.volume, self.volume_unit,
                self.direction)


@dataclass
class Run:
    steps: tuple
    start: float
    native_units: dict
    index: int = 0
    attempted: set = field(default_factory=set)
    active: set = field(default_factory=set)


def legacy_rate(diameter):
    estimate = Decimal("0.035") * diameter * diameter
    places = 3 - max(0, estimate.adjusted())
    return estimate.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


class Controller:
    """Runs on a single worker thread and publishes immutable snapshots to Tk."""

    def __init__(self):
        self.events = Queue()
        self.jobs = PriorityQueue()
        self.sequence = itertools.count()
        self.interrupt = Event()
        self.link = None
        self.pumps = {}
        self.run = None
        self.connected = ""
        self.poll_index = 0
        self.next_poll = 0.0
        self.thread = Thread(target=self._work, name="pump-serial", daemon=True)
        self.thread.start()

    def emit(self, kind, value):
        self.events.put((kind, value))

    def log(self, message):
        self.emit("log", message)

    def publish(self):
        self.emit("pumps", {address: replace(pump) for address, pump in self.pumps.items()})

    def submit(self, name, *args, urgent=False):
        if urgent:
            self.interrupt.set()
        self.jobs.put((0 if urgent else 1, next(self.sequence), name, args))

    def _work(self):
        cancelled_through = -1
        while True:
            try:
                priority, ticket, name, args = self.jobs.get(timeout=0.06)
            except Empty:
                self._tick()
                continue
            if priority == 0:
                cancelled_through = ticket
                self.interrupt.clear()
            try:
                if priority != 0 and ticket < cancelled_through:
                    raise Interrupted("Queued operation cancelled by Stop.")
                if name == "shutdown":
                    self.disconnect()
                    return
                if priority != 0:
                    self.guard()
                getattr(self, name)(*args)
            except Interrupted as exc:
                self.log(str(exc))
            except (PumpError, OSError, ValueError) as exc:
                self.log(str(exc))
                self.emit("error", str(exc))
            finally:
                self.publish()
                self.emit("done", name)

    def guard(self):
        if self.interrupt.is_set():
            raise Interrupted("Operation cancelled by Stop.")

    def connect(self, name, baud, simulation):
        self.disconnect()
        transport = SimulatedSerial() if simulation else open_port(name, baud)
        self.link = BasicLink(transport, baud)
        if simulation:
            self.link.timeout = 0.09
        self.connected = "Simulation" if simulation else f"{name} · {baud} baud"
        self.emit("connection", self.connected)
        self.log(f"Connected to {self.connected}. Scan for pumps to begin.")

    def disconnect(self):
        link, self.link = self.link, None
        self.run = None
        self.pumps.clear()
        self.connected = ""
        if link:
            try:
                link.close()
            except OSError as exc:
                self.log(f"Closing serial port: {exc}")
        self.emit("connection", "")
        self.emit("schedule", (False, "Ready"))

    def request(self, pump, command="", **kwargs):
        if self.link is None:
            raise PumpError("Connect to a serial port first.")
        try:
            reply = self.link.exchange(pump.address, command, **kwargs)
        except NoReply as exc:
            pump.state, pump.fault, pump.ready = "?", str(exc), False
            raise
        pump.state = reply.state
        if reply.state == "A":
            code = reply.data.removeprefix("?")
            pump.fault = f"Pump {pump.address:02d}: {ALARMS.get(code, f'alarm {code!r}')}."
            pump.ready = False
            raise PumpError(pump.fault)
        if reply.data.startswith("?"):
            code = reply.data[1:]
            reason = ERRORS.get(code, f"error {code!r}")
            raise PumpError(f"Pump {pump.address:02d} rejected {command or 'status query'} ({reason}).")
        return reply.data

    def read_counters(self, pump):
        pump.infused, pump.withdrawn, pump.counter_unit = counters(self.request(pump, "DIS"))

    def refresh(self, address):
        pump = self.pumps[address]
        self._refresh(pump)

    def _refresh(self, pump):
        pump.ready = False
        try:
            pump.diameter = number(self.request(pump, "DIA"))
            pump.rate, pump.rate_unit = measurement(self.request(pump, "RAT"), RATE_UNITS)
            pump.volume, pump.volume_unit = measurement(self.request(pump, "VOL"), ("UL", "ML"))
            direction = self.request(pump, "DIR")
            if direction not in ("INF", "WDR", "STK"):
                raise PumpError(f"Unexpected direction response {direction!r}.")
            pump.direction = direction
            self.read_counters(pump)
        except (PumpError, ValueError) as exc:
            pump.fault = str(exc)
            raise
        pump.fault = ""
        pump.ready = True

    def scan(self, first, last):
        if self.link is None:
            raise PumpError("Connect to a port first.")
        self.log(f"Scanning addresses {first:02d}–{last:02d} with status queries.")
        found = []
        for address in range(first, last + 1):
            self.guard()
            pump = self.pumps.get(address, Pump(address))
            try:
                self.request(pump, probe=address not in self.pumps)
            except NoReply as exc:
                if address in self.pumps:
                    self.log(str(exc))
                continue
            except PumpError as exc:
                self.pumps[address] = pump
                self.log(str(exc))
            else:
                self.pumps[address] = pump
                try:
                    self._refresh(pump)
                except (PumpError, ValueError) as exc:
                    self.log(f"Pump {address:02d}: {exc}")
            found.append(f"{address:02d}")
            self.publish()
        result = ", ".join(found) or "none"
        self.log(f"Scan complete. Responding addresses: {result}.")
        if not found and not self.pumps:
            raise PumpError("No pump answered. Check the port, baud rate, address range, and Basic Mode.")

    def _prepare_write(self, pump):
        self.guard()
        if pump.fault:
            raise PumpError(f"Pump {pump.address:02d}: {pump.fault} Refresh the pump before editing.")
        self.request(pump)
        if pump.state != "S":
            raise PumpError(f"Pump {pump.address:02d}: settings require a stopped program. Stop or reset the pause first.")

    def _set(self, pump, command, query, expected, decode):
        self.guard()
        self.request(pump, command)
        try:
            actual = decode(self.request(pump, query))
            if actual != expected:
                raise PumpError(
                    f"Pump {pump.address:02d}: readback differs after {command} ({actual})."
                )
        except (PumpError, ValueError) as exc:
            pump.ready = False
            pump.fault = str(exc)
            raise

    def set_value(self, address, field, value, unit=""):
        pump = self.pumps[address]
        previous_volume_unit = pump.volume_unit
        self._prepare_write(pump)
        pump.baseline = None
        if field == "diameter":
            if not Decimal("0.1") <= value <= Decimal("50.0"):
                raise ValueError("Syringe inside diameter must be 0.1–50.0 mm.")
            self._set(pump, "DIA" + wire_number(value), "DIA", value, number)
        elif field == "rate":
            if value <= 0 or unit not in RATE_UNITS:
                raise ValueError("Choose a positive rate and a rate unit.")
            self._set(pump, f"RAT{wire_number(value)}{unit}", "RAT", (value, unit),
                      lambda data: measurement(data, RATE_UNITS))
        elif field == "volume":
            current = measurement(self.request(pump, "VOL"), ("UL", "ML"))
            if current[1] != unit:
                self._refresh(pump)
                raise PumpError("The pump's volume unit changed. Review the refreshed values and apply again.")
            self._set(pump, "VOL" + wire_number(value), "VOL", (value, unit),
                      lambda data: measurement(data, ("UL", "ML")))
        elif field == "direction":
            if value not in ("INF", "WDR"):
                raise ValueError("Choose Infuse or Withdraw.")
            self._set(pump, "DIR" + value, "DIR", value, str)
        self._refresh(pump)
        self.log(f"Pump {address:02d}: {field} applied and verified.")
        if field == "diameter" and previous_volume_unit != pump.volume_unit:
            self.log(f"Pump {address:02d}: diameter changed the volume unit. Review the target volume.")

    def clear_counter(self, address, direction):
        pump = self.pumps[address]
        self._prepare_write(pump)
        self.guard()
        self.request(pump, "CLD" + direction)
        self.read_counters(pump)
        if (pump.infused if direction == "INF" else pump.withdrawn) != 0:
            raise PumpError(f"Pump {address:02d}: counter did not read back as zero.")
        pump.baseline = None
        self.log(f"Pump {address:02d}: {direction} counter cleared.")

    def _check_start(self, pump, expected, allow_continuous):
        if pump.fault:
            raise PumpError(f"Pump {pump.address:02d}: refresh the pump before starting. {pump.fault}")
        self._refresh(pump)
        if pump.settings() != expected:
            raise PumpError(f"Pump {pump.address:02d}: settings changed. Review the current readback before starting.")
        if pump.state not in ("S", "P"):
            raise PumpError(f"Pump {pump.address:02d} is already operating or waiting.")
        if pump.state == "S" and self.request(pump, "PHN") not in ("1", "01"):
            raise PumpError(f"Pump {pump.address:02d}: select phase 1 before starting its stored program.")
        if pump.rate <= 0:
            raise PumpError(f"Pump {pump.address:02d}: set a positive rate before starting.")
        if pump.volume == 0 and not allow_continuous:
            raise PumpError(f"Pump {pump.address:02d} is set to continuous pumping. Review the setting before starting.")

    def _start(self, pump, command="RUN"):
        self.guard()
        if pump.state != "P":
            pump.baseline = None
            if pump.volume and pump.direction in ("INF", "WDR"):
                initial = pump.infused if pump.direction == "INF" else pump.withdrawn
                pump.baseline = (to_ml(initial, pump.counter_unit),
                                 to_ml(pump.volume, pump.volume_unit), pump.direction)
        self.request(pump, command)
        self.log(f"Pump {pump.address:02d}: {command} acknowledged (status {pump.state}).")

    def start_pump(self, address, expected, allow_continuous):
        pump = self.pumps[address]
        self._check_start(pump, expected, allow_continuous)
        self._start(pump)

    def start_all(self, expected, allow_continuous):
        targets = tuple(self.pumps.values())
        attempted = []
        for pump in targets:
            self.guard()
            self._check_start(pump, expected[pump.address], allow_continuous)
        try:
            for pump in targets:
                self.guard()
                attempted.append(pump.address)
                self._start(pump)
        except PumpError:
            self._stop_many(attempted)
            raise

    def _stop(self, pump, reset=False):
        if pump.address in self.link.uncertain:
            self.link.send_unconfirmed_stop(pump.address)
        if pump.state in ("S", "P"):
            self.request(pump)
        if pump.state not in ("S", "P") or (reset and pump.state == "P"):
            self.request(pump, "STP")
        if reset and pump.state == "P":
            self.request(pump, "STP")
        if pump.state not in ("P", "S") or (reset and pump.state != "S"):
            raise PumpError(f"Pump {pump.address:02d}: Stop could not be verified (status {pump.state}).")
        if reset:
            pump.baseline = None
        self.log(f"Pump {pump.address:02d}: {'paused' if pump.state == 'P' else 'stopped'}.")

    def _stop_many(self, addresses):
        failures = []
        for address in addresses:
            try:
                self._stop(self.pumps[address])
            except PumpError as exc:
                failures.append(str(exc))
                self.log(str(exc))
        return failures

    def stop(self, address=None, reset=False):
        if self.run:
            self.cancel_schedule()
        if address is not None:
            self._stop(self.pumps[address], reset)
        elif self._stop_many(tuple(self.pumps)):
            raise PumpError("Stop could not be confirmed for every pump. Check Activity and the pumps locally.")

    def batch_settings(self, field, targets):
        failed = []
        for address, value, unit in targets:
            self.guard()
            try:
                self.set_value(address, field, value, unit)
            except (PumpError, ValueError) as exc:
                failed.append(f"{address:02d}")
                self.log(f"Pump {address:02d}: {exc}")
        if failed:
            raise PumpError(f"Batch change failed for pumps {', '.join(failed)}. Check Activity for details.")

    def _verify_schedule_program(self, pump):
        self._prepare_write(pump)
        try:
            self._set(pump, "PHN2", "PHN", 2, int)
            if self.request(pump, "FUN") != "STP":
                raise PumpError(f"Pump {pump.address:02d}: schedule requires STOP in phase 2.")
        finally:
            if pump.state == "S" and pump.address not in self.link.uncertain:
                self._set(pump, "PHN1", "PHN", 1, int)
        if self.request(pump, "FUN") != "RAT":
            raise PumpError(f"Pump {pump.address:02d}: schedule requires RATE in phase 1.")
        self._refresh(pump)

    def start_schedule(self, steps, expected_native=None):
        validate(steps)
        addresses = sorted({step.address for step in steps})
        missing = [f"{address:02d}" for address in addresses if address not in self.pumps]
        if missing:
            raise PumpError(f"Scan for the scheduled pumps first. Missing: {', '.join(missing)}.")
        for address in addresses:
            self._verify_schedule_program(self.pumps[address])
        native_units = {
            step.address: self.pumps[step.address].volume_unit for step in steps if step.native_volume
        }
        if expected_native is not None and native_units != expected_native:
            raise PumpError("A native volume unit changed. Review the refreshed pump units and run again.")
        for index, step in enumerate(steps, 1):
            try:
                step.pump_volume(self.pumps[step.address].volume_unit)
            except ValueError as exc:
                raise PumpError(f"Row {index}, pump {step.address:02d}: {exc}") from exc
        self.guard()
        self.run = Run(tuple(steps), time.monotonic(), native_units)
        self.emit("schedule", (True, f"Waiting for row 1 at {steps[0].offset} s"))
        self.log(f"Schedule started with {len(steps)} row(s).")

    def cancel_schedule(self):
        if self.run is not None:
            self._finish_schedule("Schedule cancelled", stop=True)

    def _finish_schedule(self, message, *, stop=False):
        run, self.run = self.run, None
        failures = self._stop_many(sorted(run.attempted)) if stop else []
        if failures:
            message += ". Stop unverified on one or more pumps"
        self.log(message + ".")
        self.emit("schedule", (False, message))
        if failures:
            self.emit("error", message + ". Check the pumps locally.")

    def _run_row(self, run, step):
        pump = self.pumps[step.address]
        self._prepare_write(pump)
        if self.request(pump, "PHN") not in ("1", "01"):
            self._set(pump, "PHN1", "PHN", 1, int)
        _, volume_unit = measurement(self.request(pump, "VOL"), ("UL", "ML"))
        if step.native_volume and volume_unit != run.native_units[step.address]:
            raise PumpError(f"Pump {pump.address:02d}: native volume unit changed after preflight.")
        volume = step.pump_volume(volume_unit)
        self._set(pump, "VOL" + volume, "VOL", (Decimal(volume), volume_unit),
                  lambda data: measurement(data, ("UL", "ML")))
        self._set(pump, f"RAT{wire_number(step.rate)}{step.rate_unit}", "RAT",
                  (step.rate, step.rate_unit), lambda data: measurement(data, RATE_UNITS))
        self._set(pump, "DIR" + step.direction, "DIR", step.direction, str)
        self._refresh(pump)
        if (pump.state, pump.rate, pump.rate_unit, pump.volume, pump.volume_unit, pump.direction) != (
            "S", step.rate, step.rate_unit, Decimal(volume), volume_unit, step.direction
        ):
            raise PumpError(f"Pump {pump.address:02d}: settings changed before scheduled start.")
        run.attempted.add(pump.address)
        self._start(pump, "RUN1")
        run.active.add(pump.address)

    def _check_active(self, run, pump):
        if pump.address not in run.active:
            return
        if pump.state == "S":
            run.active.remove(pump.address)
            self.log(f"Pump {pump.address:02d}: scheduled program reports stopped.")
        elif pump.state not in ("I", "W"):
            raise PumpError(f"Pump {pump.address:02d}: scheduled run changed to status {pump.state}.")

    def _tick(self):
        if self.link is None or self.interrupt.is_set():
            return
        run = self.run
        now = time.monotonic()
        try:
            if run and run.index < len(run.steps):
                step = run.steps[run.index]
                if now >= run.start + step.offset:
                    self._run_row(run, step)
                    run.index += 1
                    if run.index < len(run.steps):
                        message = f"Next row {run.index + 1} at {run.steps[run.index].offset} s"
                    else:
                        message = "Waiting for scheduled pump programs to stop"
                    self.emit("schedule", (True, message))
                    self.publish()
                    return
            if self.pumps and now >= self.next_poll:
                addresses = tuple(self.pumps)
                address = addresses[self.poll_index % len(addresses)]
                self.poll_index += 1
                self.next_poll = now + min(0.5, 1.0 / len(addresses))
                pump = self.pumps[address]
                if not pump.fault:
                    try:
                        self.read_counters(pump)
                        if run:
                            self._check_active(run, pump)
                    except PumpError as exc:
                        pump.ready = False
                        pump.fault = str(exc)
                        if run and address in run.active:
                            raise
                        self.log(str(exc))
                    self.publish()
            if run and run.index == len(run.steps) and not run.active:
                self._finish_schedule("Schedule complete")
        except Interrupted:
            self.publish()  # The queued Stop or Cancel job owns cleanup.
        except (PumpError, ValueError) as exc:
            self._finish_schedule(f"Schedule aborted. {exc}", stop=True)
            self.emit("error", str(exc))
            self.publish()
