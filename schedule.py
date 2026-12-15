"""Editable CSV schedule in the original application's six-column order."""

import csv
import re
from dataclasses import dataclass
from decimal import Decimal

from protocol import RATE_UNITS, decimal_text, number, wire_number

HEADER = ("Time", "Pump address", "Target volume", "Rate", "Rate unit", "Direction")
TIME = re.compile(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?", re.ASCII)


def seconds(text):
    text = re.sub(r"\s+", "", text.lower())
    match = TIME.fullmatch(text)
    if not match or not text or len(text) > 24:
        raise ValueError(f"{text!r} is not an elapsed time such as 0, 30s or 1h2m3s.")
    hours, minutes, secs = (int(value or 0) for value in match.groups())
    return 3600 * hours + 60 * minutes + secs


def address(text):
    text = text.strip()
    if not re.fullmatch(r"[0-9]{1,2}", text):
        raise ValueError(f"{text!r} is not a pump address (00–99).")
    return int(text)


@dataclass(frozen=True)
class Step:
    offset: int
    address: int
    volume: Decimal
    rate: Decimal
    rate_unit: str
    direction: str
    native_volume: bool = False

    def cells(self, show_ml=False):
        suffix = " native" if self.native_volume else " mL" if show_ml else ""
        return (
            str(self.offset), f"{self.address:02d}", decimal_text(self.volume) + suffix,
            decimal_text(self.rate), self.rate_unit, self.direction,
        )

    def pump_volume(self, unit):
        value = self.volume * (1000 if unit == "UL" and not self.native_volume else 1)
        return wire_number(value)


def parse_step(cells, legacy=False):
    if len(cells) != len(HEADER):
        raise ValueError("Expected six columns in the original CSV order.")
    when, target, volume, rate, unit, direction = (cell.strip() for cell in cells)
    aliases = {"0": "UM", "1": "MM", "2": "UH", "3": "MH"}
    unit = aliases.get(unit, unit.upper())
    direction = {"0": "INF", "1": "WDR", "INFUSE": "INF", "WITHDRAW": "WDR"}.get(
        direction.upper(), direction.upper()
    )
    if unit not in RATE_UNITS:
        raise ValueError("Rate unit must be UM, MM, UH or MH (legacy codes 0–3 also work).")
    if direction not in ("INF", "WDR"):
        raise ValueError("Direction must be INF or WDR (legacy codes 0 and 1 also work).")
    if volume.lower().endswith(" native"):
        volume, native = volume[:-7], True
    elif volume.lower().endswith(" ml"):
        volume, native = volume[:-3], False
    else:
        native = legacy
    volume, rate = number(volume), number(rate)
    if not volume or not rate:
        raise ValueError("Scheduled volume and rate must both be greater than zero.")
    wire_number(rate)
    return Step(seconds(when), address(target), volume, rate, unit, direction, native)


def validate(steps):
    if not steps:
        raise ValueError("Add at least one schedule row.")
    if any(current.offset < previous.offset for previous, current in zip(steps, steps[1:])):
        raise ValueError("Put schedule rows in increasing elapsed-time order.")
    keys = {(step.offset, step.address) for step in steps}
    if len(keys) != len(steps):
        raise ValueError("Each pump can have only one row at a given elapsed time.")


def load_csv(path):
    steps = []
    with open(path, newline="", encoding="utf-8-sig") as file:
        reader = csv.reader(file, strict=True)
        header = next(reader, None)
        if header is None or len(header) < len(HEADER) or any(header[len(HEADER):]):
            raise ValueError("Expected a header with six columns in the original CSV order.")
        legacy = len(header) > len(HEADER)  # Qt saveCSV appends a comma to the header.
        for line, cells in enumerate(reader, 2):
            if not any(cell.strip() for cell in cells):
                continue
            if line == 2 and cells[0].strip().lower() in ("0", "0s", "0m", "0h") and (
                not any(cell.strip() for cell in cells[1:])
            ):
                continue  # Some legacy tables use an initial time-zero marker.
            if len(cells) > len(HEADER) and not any(cells[len(HEADER):]):
                cells = cells[:len(HEADER)]
            try:
                steps.append(parse_step(cells, legacy))
            except ValueError as exc:
                raise ValueError(f"CSV line {line}. {exc}") from exc
    if steps:
        validate(steps)
    return steps


def save_csv(path, steps):
    with open(path, "w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(HEADER)
        writer.writerows(step.cells() for step in steps)
