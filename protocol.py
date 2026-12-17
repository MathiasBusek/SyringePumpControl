"""AL-1000 Basic Mode command/response transport and a bench simulator."""

import re
import time
from dataclasses import dataclass
from decimal import Decimal

RATE_UNITS = {"UM": "µL/min", "MM": "mL/min", "UH": "µL/h", "MH": "mL/h"}
VOLUME_UNITS = {"UL": "µL", "ML": "mL"}
DIRECTIONS = {"INF": "Infuse", "WDR": "Withdraw", "STK": "Sticky / external"}
STATES = {
    "I": "Infusing", "W": "Withdrawing", "S": "Stopped", "P": "Paused",
    "T": "Timed pause", "U": "Trigger wait", "A": "Alarm", "?": "Unknown",
}
ALARMS = {
    "R": "pump reset", "S": "motor stalled", "T": "communication timeout",
    "E": "pumping program error", "O": "phase out of range",
}
ERRORS = {
    "": "unrecognized command", "NA": "command not applicable",
    "OOR": "value out of range", "COM": "invalid packet", "IGN": "command ignored",
}
BAUD_RATES = (19200, 9600, 2400, 1200, 300)
NUMBER = r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)"
FRAME = re.compile(r"([0-9]{2})([IWSPTUA])([ -~]*)")


class PumpError(Exception):
    """An operator-visible transport, pump, or configuration failure."""


class NoReply(PumpError):
    pass


class Interrupted(PumpError):
    pass


def number(text):
    text = text.strip().replace(",", ".")
    if len(text) > 24 or not re.fullmatch(NUMBER, text):
        raise ValueError(f"{text!r} must be a non-negative decimal number.")
    return Decimal(text)


def decimal_text(value):
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def wire_number(value):
    text = decimal_text(value)
    if (value < 0 or len(text.replace(".", "")) > 4
            or len(text.partition(".")[2]) > 3):
        raise ValueError(f"{text} exceeds the pump's four-digit precision (up to three decimals).")
    return text


def measurement(payload, units):
    match = re.fullmatch(f"({NUMBER})({'|'.join(units)})", payload)
    if not match:
        raise PumpError(f"Unexpected measurement response {payload!r}.")
    return Decimal(match[1]), match[2]


def counters(payload):
    match = re.fullmatch(f"I({NUMBER})W({NUMBER})(UL|ML)", payload)
    if not match:
        raise PumpError(f"Unexpected volume counter response {payload!r}.")
    return Decimal(match[1]), Decimal(match[2]), match[3]


def to_ml(value, unit):
    return value / 1000 if unit == "UL" else value


def open_port(name, baud):
    try:
        import serial
    except ImportError as exc:
        raise PumpError("This Python cannot import pySerial. Check the Python path in Activity.") from exc
    if not hasattr(serial, "Serial"):
        raise PumpError(f"Expected pySerial but imported {getattr(serial, '__file__', 'another serial module')}.")
    try:
        return serial.Serial(
            name, baudrate=baud, bytesize=serial.EIGHTBITS, parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE, timeout=0.035, write_timeout=0.5,
            xonxoff=False, rtscts=False, dsrdtr=False,
        )
    except (OSError, ValueError) as exc:
        raise PumpError(f"Could not open {name}. {exc}") from exc


@dataclass(frozen=True)
class Reply:
    state: str
    data: str


class BasicLink:
    def __init__(self, stream, baud):
        self.stream = stream
        self.timeout = max(0.65, 420 / baud)
        self.uncertain = set()
        self.partial = None

    def close(self):
        self.stream.close()

    def _write(self, address, command):
        data = f"{address:02d}{command}\r".encode("ascii")
        if self.stream.write(data) != len(data):
            raise OSError("Incomplete serial write")

    def _frames(self, chunk):
        for value in chunk:
            if value == 2:
                self.partial = bytearray()
            elif value == 3 and self.partial is not None:
                packet, self.partial = self.partial, None
                match = FRAME.fullmatch(packet.decode("ascii", errors="replace"))
                if match:
                    yield int(match[1]), Reply(match[2], match[3].replace(" ", ""))
            elif self.partial is not None:
                self.partial.append(value)
                if len(self.partial) > 96:
                    self.partial = None

    def exchange(self, address, command="", *, probe=False):
        if address in self.uncertain:
            raise NoReply(f"Pump {address:02d} has an uncertain link. Reconnect before sending commands.")
        try:
            # Discard data already present before starting this new exchange.
            self.stream.reset_input_buffer()
            self.partial = None
            self._write(address, command)
            deadline = time.monotonic() + self.timeout
            while time.monotonic() < deadline:
                chunk = self.stream.read(max(1, min(256, self.stream.in_waiting)))
                for source, reply in self._frames(chunk):
                    if source == address:
                        return reply
        except OSError as exc:
            self.uncertain.add(address)
            raise NoReply(f"Pump {address:02d}: serial I/O failed. {exc}") from exc
        if not probe:
            self.uncertain.add(address)
        raise NoReply(f"Pump {address:02d}: no Basic Mode reply to {command or 'status query'}.")

    def send_unconfirmed_stop(self, address):
        try:
            self._write(address, "STP")
        except OSError as exc:
            raise NoReply(f"Pump {address:02d}: could not send Stop. {exc}") from exc
        raise NoReply(f"Pump {address:02d}: Stop sent, reply unverified. Check the pump locally.")


class SimulatedPump:
    def __init__(self, diameter, rate, rate_unit, volume, unit):
        self.diameter, self.rate, self.rate_unit = diameter, rate, rate_unit
        self.volume, self.unit = volume, unit
        self.direction, self.state, self.phase = "INF", "S", 1
        self.totals = {"INF": Decimal(0), "WDR": Decimal(0)}
        self.delivered = Decimal(0)
        self.updated = time.monotonic()

    def _advance(self):
        now = time.monotonic()
        elapsed = Decimal(str(now - self.updated))
        self.updated = now
        if self.state not in ("I", "W"):
            return
        rate = to_ml(Decimal(self.rate), "UL" if self.rate_unit[0] == "U" else "ML")
        amount = rate * elapsed / (60 if self.rate_unit[-1] == "M" else 3600)
        limit = to_ml(Decimal(self.volume), self.unit)
        if limit:
            amount = min(amount, max(Decimal(0), limit - self.delivered))
        self.totals[self.direction] += amount
        self.delivered += amount
        if limit and self.delivered >= limit:
            self.state = "S"

    def _display_total(self, direction):
        volume = self.totals[direction] * (1000 if self.unit == "UL" else 1)
        places = 3 - max(0, volume.adjusted()) if volume else 3
        return decimal_text(volume.quantize(Decimal(1).scaleb(-places)))

    def process(self, command):
        self._advance()
        name, value = command[:3], command[3:]
        if not value:
            reads = {
                "": "", "DIA": self.diameter, "RAT": self.rate + self.rate_unit,
                "VOL": self.volume + self.unit, "DIR": self.direction,
                "DIS": f"I{self._display_total('INF')}W{self._display_total('WDR')}{self.unit}",
                "PHN": str(self.phase), "FUN": "RAT" if self.phase == 1 else "STP",
            }
            if name in reads:
                return self.state + reads[name]
        if name == "STP":
            self.state = "P" if self.state in ("I", "W", "T", "U") else "S"
            if self.state == "S":
                self.phase = 1
        elif name == "RUN":
            if self.state != "P" or value:
                self.delivered = Decimal(0)
                self.phase = int(value or 1)
            self.state = "I" if self.direction == "INF" else "W"
        elif self.state not in ("S", "P"):
            return self.state + "?NA"
        elif name == "DIA":
            self.diameter = value
            self.unit = "UL" if Decimal(value) <= 14 else "ML"
        elif name == "VOL":
            self.volume = value
        elif name == "RAT":
            self.rate, self.rate_unit = value[:-2], value[-2:]
        elif name == "DIR":
            self.direction = value
        elif name == "CLD":
            self.totals[value] = Decimal(0)
        elif name == "PHN":
            self.phase = int(value)
        else:
            return self.state + "?"
        return self.state


class SimulatedSerial:
    """Emits the same framed bytes used by the real serial backend."""

    def __init__(self):
        self.pumps = {
            0: SimulatedPump("4.699", "300", "UM", "50", "UL"),
            2: SimulatedPump("19.05", "6", "MM", "0.5", "ML"),
        }
        self.buffer = bytearray()

    @property
    def in_waiting(self):
        return len(self.buffer)

    def reset_input_buffer(self):
        self.buffer.clear()

    def write(self, data):
        address = int(data[:2])
        if address in self.pumps:
            result = self.pumps[address].process(data[2:-1].decode("ascii"))
            self.buffer.extend(f"\x02{address:02d}{result}\x03".encode("ascii"))
        return len(data)

    def read(self, size):
        if not self.buffer:
            time.sleep(0.02)
        # Split packets intentionally, including when multiple bytes are available.
        size = min(size, 5)
        result = bytes(self.buffer[:size])
        del self.buffer[:size]
        return result

    def close(self):
        self.buffer.clear()
