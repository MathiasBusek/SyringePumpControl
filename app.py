"""Touchscreen desktop entry point for Syringe Pump Control."""

import argparse
import csv
import os
import sys
import time
import tkinter as tk
from datetime import datetime
from queue import Empty
from tkinter import filedialog, font as tkfont, ttk

from controller import Controller, legacy_rate
from protocol import BAUD_RATES, DIRECTIONS, RATE_UNITS, STATES, VOLUME_UNITS, decimal_text, number
from schedule import address, load_csv, parse_step, save_csv, validate
from touch import INK, MUTED, PAPER, RED, TouchPanels, button, cell, row, styles, table


def show_value(value):
    return decimal_text(value) if value is not None else "—"


def volumes(pump):
    if pump.fault:
        return "—", "—"
    unit = VOLUME_UNITS.get(pump.counter_unit, "")
    return tuple(f"{show_value(v)} {unit}" for v in (pump.infused, pump.withdrawn))


class PumpPage(ttk.Frame):
    """One pump's editable draft and its last confirmed settings."""

    def __init__(self, app, address):
        super().__init__(app.pages)
        self.app = app
        self.address = address
        self.loaded = None
        self.control_state = None
        self.fields = {}
        self.editors = []
        self.actions = {}
        self.rate_unit = tk.StringVar()
        self.volume_unit = tk.StringVar()
        self.summary = tk.StringVar()
        self.columnconfigure(0, weight=1)
        status = ttk.Frame(self, height=abs(app.font[1]) + 20)
        status.grid(row=0, column=0, sticky="nsew")
        status.pack_propagate(False)
        self.status = ttk.Label(status, textvariable=self.summary, width=1, anchor="center")
        self.status.pack(fill="both", expand=True)
        self.progress = ttk.Progressbar(status, maximum=100, length=1)
        self.progress.pack(fill="x")
        for index, (field, title) in enumerate((
            ("diameter", "Inside diameter"), ("rate", "Flow rate"),
            ("volume", "Target volume"), ("direction", "Direction"),
        ), 1):
            line = row(self, index, (31, 31, 19, 19), app.height, stretch=True)
            cell(ttk.Label(line, text=title, width=1), 0)
            value = self.fields[field] = tk.StringVar()
            if field == "direction":
                choices = {label: label for label in ("Infuse", "Withdraw")}
                editor = button(line, 1, value, lambda: app.ui.choose("Direction", choices, value.set),
                                "Field.TButton")
                editor.grid_configure(columnspan=2)
            else:
                editor = button(line, 1, value,
                                lambda v=value, name=title: app.ui.keyboard(name, v), "Field.TButton")
            self.editors.append(editor)
            if field == "rate":
                units = {unit: unit for unit in RATE_UNITS.values()}
                self.editors.append(button(line, 2, self.rate_unit, lambda: app.ui.choose(
                    "Flow rate unit", units, self.rate_unit.set), "Field.TButton"))
            elif field == "diameter":
                cell(ttk.Label(line, text="mm", anchor="center"), 2)
            elif field == "volume":
                cell(ttk.Label(line, textvariable=self.volume_unit, anchor="center", width=1), 2)
            self.editors.append(button(line, 3, "Apply", lambda k=field: self.apply(k), "Primary.TButton"))
        line = row(self, 5, (20, 16, 20, 16, 28), app.height)
        self.actions["start"] = button(line, 0, "Start", lambda: app._start(address), "Primary.TButton")
        self.actions["stop"] = button(line, 1, "Stop", lambda: app._stop(address), "Stop.TButton")
        self.actions["reset"] = button(line, 2, "End pause", lambda: app._stop(address, True))
        self.actions["read"] = button(line, 3, "Read", self.read)
        self.actions["clear"] = button(line, 4, "Clear counter", lambda: app._clear(address))

    def load(self, pump):
        settings = pump.settings()
        for target, indexes, value in (
            (self.fields["diameter"], (0,), show_value(pump.diameter)),
            (self.fields["rate"], (1, 2), show_value(pump.rate)),
            (self.rate_unit, (2,), RATE_UNITS.get(pump.rate_unit, "")),
            (self.fields["volume"], (3, 4), show_value(pump.volume)),
            (self.volume_unit, (4,), VOLUME_UNITS.get(pump.volume_unit, "")),
            (self.fields["direction"], (5,), DIRECTIONS.get(pump.direction, "")),
        ):
            if self.loaded is None or any(self.loaded[i] != settings[i] for i in indexes):
                target.set(value)
        self.loaded = settings

    def display(self, pump):
        if pump.settings() != self.loaded:
            self.load(pump)
        progress = pump.progress() if not pump.fault else None
        self.progress.configure(value=progress or 0)
        state = STATES[pump.state]
        if pump.fault:
            text = f"Pump {self.address:02d}   {state} · Check Activity"
        else:
            infused, withdrawn = volumes(pump)
            suffix = " · Continuous" if pump.volume == 0 else ""
            if progress is not None:
                suffix = f" · {progress:.0f}%"
            text = f"{self.address:02d} · {state}{suffix}    In {infused}    Out {withdrawn}"
        self.status.configure(style="Error.TLabel" if pump.fault else "TLabel")
        self.summary.set(text)

    def enable(self, pump, editable, allow_stop):
        state = (pump.state, pump.ready, bool(pump.fault), editable, allow_stop)
        if self.control_state == state:
            return
        self.control_state = state
        stopped = bool(editable and pump.ready and not pump.fault and pump.state == "S")
        for editor in self.editors:
            editor.configure(state="normal" if stopped else "disabled")
        self.actions["start"].configure(text="Resume" if pump.state == "P" else "Start")
        enabled = {
            "start": editable and pump.ready and not pump.fault and pump.state in ("S", "P"),
            "stop": allow_stop and pump.state not in ("S", "P"),
            "reset": editable and pump.state == "P",
            "read": editable,
            "clear": stopped,
        }
        for key, allowed in enabled.items():
            self.actions[key].configure(state="normal" if allowed else "disabled")

    def read(self):
        self.loaded = None
        self.load(self.app.pumps[self.address])
        self.app._job("refresh", self.address)

    def apply(self, field):
        value = self.fields[field].get()
        unit = ""
        try:
            if field == "direction":
                value = self.app._code(DIRECTIONS, value)
            else:
                value = number(value)
                if field == "volume":
                    unit = self.app.pumps[self.address].volume_unit
                elif field == "rate":
                    unit = self.app._code(RATE_UNITS, self.rate_unit.get())
        except ValueError as exc:
            self.app._notice(str(exc), True)
            return
        self.app._job("set_value", self.address, field, value, unit)

    def has_draft(self, pump):
        try:
            numeric = any(number(self.fields[key].get()) != getattr(pump, key)
                          for key in ("diameter", "rate", "volume"))
        except ValueError:
            return True
        return (numeric or self.fields["direction"].get() != DIRECTIONS.get(pump.direction, "")
                or self.rate_unit.get() != RATE_UNITS.get(pump.rate_unit, ""))


class App:
    def __init__(self, root, port=None, baud=19200):
        self.root = root
        self.controller = Controller()
        self.pumps = {}
        self.pump_pages = {}
        self.steps = []
        self.connection = ""
        self.pending = None
        self.urgent = None
        self.running_schedule = False
        self.closing = False
        self.startup_timer = None
        self.active_address = None
        self.current_tab = "overview"
        self.tab_offset = 0
        self.controls = {}
        self.root.title("Syringe Pump Control")
        width, height = root.winfo_screenwidth(), root.winfo_screenheight()
        pixels = max(24, min(36, width // 34, height // 20))
        self.font = ("Segoe UI" if root.tk.call("tk", "windowingsystem") == "win32" else "DejaVu Sans",
                     -pixels)
        self.height = max(62, min(90, height // 8 + 2))
        self.window_size = f"{min(1600, width - 24)}x{min(950, height - 82)}"
        self.tab_count = max(2, (min(width - 24, 1600) - 16 * pixels - 132) // (5 * pixels))
        styles(root, self.font, self.height)
        root.geometry(self.window_size)
        root.attributes("-fullscreen", True)
        root.bind("<Escape>", self._escape)
        root.bind("<F11>", lambda _: self._fullscreen(not root.attributes("-fullscreen")))
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.mode = tk.StringVar(value="Serial" if port else "Simulation")
        default_port = "COM3" if root.tk.call("tk", "windowingsystem") == "win32" else "/dev/ttyUSB0"
        self.port = tk.StringVar(value=port or default_port)
        self.baud = tk.StringVar(value=str(baud))
        self.first = tk.StringVar(value="00")
        self.last = tk.StringVar(value="09")
        self._build()
        self._show_tab("overview")
        self._log(f"Python {sys.version.split()[0]} · {sys.executable}")
        if sys.platform.startswith("linux"):
            import pwd
            uid = os.geteuid()
            try:
                user = pwd.getpwuid(uid).pw_name
            except KeyError:
                user = str(uid)
            self._log(f"Linux user {user} · {os.path.realpath(__file__)}")
        if port:
            self._wait_for_port(time.monotonic() + 30)
        else:
            self._notice("Simulation · Connect, then scan.")
        self._update_controls()
        root.after(60, self._drain)

    def _wait_for_port(self, deadline):
        self.startup_timer = None
        port = self.port.get()
        if sys.platform.startswith("linux") and not os.path.exists(port):
            if time.monotonic() >= deadline:
                self._notice(f"{port} missing after 30 s. Check Setup → List ports, then Connect.", True)
                self._update_controls()
                return
            self._notice(f"Waiting for {port}…")
            self.startup_timer = self.root.after(500, self._wait_for_port, deadline)
            return
        self._connection_action()

    def _cancel_startup(self):
        if self.startup_timer is not None:
            self.root.after_cancel(self.startup_timer)
            self.startup_timer = None
            self._notice("Automatic connection cancelled.")
            self._update_controls()

    def _escape(self, _):
        if self.ui.stack:
            self.ui.close()
        else:
            self._fullscreen(False)

    def _fullscreen(self, enabled):
        if enabled:
            self.root.resizable(True, True)
            self.root.attributes("-fullscreen", True)
        else:
            self.root.attributes("-fullscreen", False)
            self.root.geometry(self.window_size)
            self.root.resizable(False, False)

    def _action(self, line, index, key, label, action, style="TButton"):
        self.controls[key] = button(line, index, label, action, style)

    def _build(self):
        body = ttk.Frame(self.root)
        body.pack(fill="both", expand=True)
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)
        workspace = ttk.Frame(body)
        workspace.grid(row=0, column=0, sticky="nsew")
        self.ui = TouchPanels(workspace, self.font, self.height)
        self.nav = ttk.Frame(workspace, height=self.height)
        self.nav.pack(fill="x")
        self.nav.grid_propagate(False)
        self.nav.rowconfigure(0, weight=1)
        self.pages = ttk.Frame(workspace)
        self.pages.pack(fill="both", expand=True)
        self.overview = ttk.Frame(self.pages)
        self.scheduler = ttk.Frame(self.pages)
        self._build_overview()
        self._build_scheduler()
        footer = row(body, 1, (52, 16, 19, 13), self.height)
        # Fit two whole lines even on platforms with taller default font metrics.
        notice_font = tkfont.Font(root=self.root, family=self.font[0], size=self.font[1])
        for size in range(self.font[1], -15):
            notice_font.configure(size=size)
            if notice_font.metrics("linespace") * 2 <= self.height - 4:
                break
        self.notice_font = notice_font
        self.notice = tk.Text(footer, height=2, width=1, wrap="word", borderwidth=0, pady=0,
                              highlightthickness=0, font=notice_font, background=PAPER,
                              foreground=MUTED, takefocus=False, cursor="hand2")
        cell(self.notice, 0)
        self.notice.bind("<Button-1>", lambda _: self._show_activity())
        button(footer, 1, "Activity", self._show_activity)
        self._action(footer, 2, "stop_all", "Stop all", self._stop_all, "Stop.TButton")
        button(footer, 3, "Exit", self.close)
        self.logs = []
        self.activity = None

    def _build_overview(self):
        top = row(self.overview, 0, (20, 35, 25, 20), self.height)
        self._action(top, 0, "setup", "Setup", self._setup)
        self.link_label = tk.StringVar(value=self.mode.get())
        cell(ttk.Label(top, textvariable=self.link_label, width=1, anchor="center"), 1)
        self._action(top, 2, "connect", "Connect", self._connection_action, "Primary.TButton")
        self._action(top, 3, "scan", "Scan", self._scan)
        self.overview.rowconfigure(1, weight=1)
        frame, self.pump_list = table(self.overview, ("Pump", "Status", "Infused", "Withdrawn"),
                                      (100, 215, 185, 190), self.height)
        frame.grid(row=1, column=0, sticky="nsew")
        self.pump_list.bind("<ButtonRelease-1>", self._open_row)
        self.pump_list.bind("<Return>", self._open_row)
        batch = row(self.overview, 2, (1, 1, 1), self.height)
        self._action(batch, 0, "start_all", "Start all", self._start_all)
        self._action(batch, 1, "direction_all", "Set direction", self._direction_all)
        self._action(batch, 2, "legacy", "Legacy rate", self._legacy)

    def _open_row(self, event):
        if event.keysym == "Return":
            key = self.pump_list.focus()
        else:
            if self.pump_list.dragged:
                return
            key = self.pump_list.identify_row(event.y)
        if key and int(key) in self.pumps:
            self._show_tab(int(key))

    def _draw_tabs(self):
        for widget in self.nav.winfo_children():
            widget.destroy()
        for col in range(self.nav.grid_size()[0]):
            self.nav.columnconfigure(col, weight=0, minsize=0, uniform="")
        keys = sorted(self.pump_pages)
        paging = len(keys) > self.tab_count
        if not paging:
            self.tab_offset = 0
        visible = keys[self.tab_offset:self.tab_offset + self.tab_count]
        items = [("overview", "Overview", 16)]
        if paging:
            items.append(("back", "‹", 6))
        for key in visible:
            items.append((key, f"Pump {key:02d}", 13))
        if paging:
            items.append(("next", "›", 6))
        items.append(("scheduler", "Scheduler", 17))
        for col, (key, title, weight) in enumerate(items):
            self.nav.columnconfigure(col, weight=weight, uniform="tabs")
            style = "Primary.TButton" if key == self.current_tab else "Tab.TButton"
            tab = button(self.nav, col, title, lambda k=key: self._show_tab(k), style)
            if ((key == "back" and self.tab_offset == 0)
                    or (key == "next" and self.tab_offset + len(visible) >= len(keys))):
                tab.configure(state="disabled")

    def _show_tab(self, key):
        keys = sorted(self.pump_pages)
        if key in ("back", "next"):
            direction = 1 if key == "next" else -1
            self.tab_offset = max(0, self.tab_offset + direction * self.tab_count)
            if isinstance(self.current_tab, int):
                self._show_tab(keys[self.tab_offset])
                return
            self._draw_tabs()
            return
        if key == "overview":
            page = self.overview
        elif key == "scheduler":
            page = self.scheduler
        else:
            page = self.pump_pages[key]
            self.active_address = key
            self.pump_list.selection_set(str(key))
            self.pump_list.focus(str(key))
            self.pump_list.see(str(key))
            self.tab_offset = keys.index(key) // self.tab_count * self.tab_count
        self.current_tab = key
        for child in self.pages.place_slaves():
            child.place_forget()
        page.place(x=0, y=0, relwidth=1, relheight=1)
        page.focus_set()
        self._draw_tabs()

    def _setup(self):
        panel = self.ui.open()
        line = row(panel, 0, (3, 1), self.height)
        cell(ttk.Label(line, text="Connection settings", style="Heading.TLabel"), 0)
        button(line, 1, "Done", self.ui.close, "Primary.TButton")
        line = row(panel, 1, (2, 3, 2, 3), self.height, True)
        cell(ttk.Label(line, text="Mode"), 0)
        mode = button(line, 1, self.mode, lambda: self.ui.choose(
            "Mode", {"Simulation": "Simulation", "Serial": "Serial"}, change_mode), "Field.TButton")
        cell(ttk.Label(line, text="Baud", anchor="center"), 2)
        baud = button(line, 3, self.baud, lambda: self.ui.choose(
            "Baud rate", {str(b): str(b) for b in BAUD_RATES}, self.baud.set), "Field.TButton")
        line = row(panel, 2, (2, 5, 3), self.height, True)
        cell(ttk.Label(line, text="Port"), 0)
        port = button(line, 1, self.port, lambda: self.ui.keyboard("Serial port", self.port, "text"),
                      "Field.TButton")
        ports = button(line, 2, "List ports", self._ports)
        line = row(panel, 3, (3, 2, 3, 2), self.height, True)
        for col, label, var in ((0, "Scan from", self.first), (2, "Scan to", self.last)):
            cell(ttk.Label(line, text=label, anchor="center"), col)
            button(line, col + 1, var, lambda v=var, t=label: self.ui.keyboard(t, v, "address"),
                   "Field.TButton")
        mode.configure(state="disabled" if self.connection else "normal")

        def change_mode(value):
            self.mode.set(value)
            state = "normal" if value == "Serial" and not self.connection else "disabled"
            for control in (port, ports, baud):
                control.configure(state=state)
            self.link_label.set(self.port.get() if self.connection and value == "Serial" else value)

        change_mode(self.mode.get())

    def _ports(self):
        try:
            from serial.tools.list_ports import comports
            ports = [port.device for port in sorted(comports())]
        except (ImportError, OSError) as exc:
            self._notice(f"Could not list ports. Install pyserial or type the port manually. {exc}", True)
            return
        if ports:
            self.ui.choose("Serial port", {name: name for name in ports}, self.port.set)
        else:
            self._notice("No serial ports found.", True)

    def _build_scheduler(self):
        self.schedule_status = tk.StringVar(value="Ready")
        bar = row(self.scheduler, 0, (1, 1, 1, 1, 1), self.height)
        for i, (key, label, action) in enumerate((
            ("load", "Load CSV", self._load), ("save", "Save CSV", self._save),
            ("add", "Add", self._edit), ("edit", "Edit", lambda: self._edit(True)),
            ("remove", "Remove", self._remove),
        )):
            self._action(bar, i, key, label, action)
        self.scheduler.rowconfigure(1, weight=1)
        frame, self.schedule_list = table(self.scheduler, ("Time (s)", "Pump", "Target", "Rate", "Unit", "Dir."),
                                          (118, 90, 174, 104, 100, 88), self.height)
        frame.grid(row=1, column=0, sticky="nsew")
        self.schedule_list.bind("<<TreeviewSelect>>", lambda _: self._update_controls())
        self.schedule_list.bind("<Double-1>", self._edit_event)
        actions = row(self.scheduler, 2, (48, 23, 29), self.height)
        self.status_label = cell(ttk.Label(actions, textvariable=self.schedule_status, width=1), 0)
        self.status_label.bind("<Configure>", lambda event: self.status_label.configure(
            wraplength=max(1, event.width - 6)))
        self._action(actions, 1, "run", "Run", self._run, "Primary.TButton")
        self._action(actions, 2, "cancel", "Cancel run", self._cancel, "Stop.TButton")

    def _show_activity(self):
        if self.activity is not None and self.activity.winfo_exists():
            self.ui.close()
            return
        panel = self.ui.open()
        top = row(panel, 0, (3, 1), self.height)
        cell(ttk.Label(top, text="Activity", style="Heading.TLabel"), 0)
        button(top, 1, "Close", self.ui.close)
        panel.rowconfigure(1, weight=1)
        frame = ttk.Frame(panel)
        frame.grid(row=1, column=0, sticky="nsew")
        self.activity = tk.Text(frame, height=1, width=1, wrap="word", font=self.font, foreground=INK)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.activity.yview)
        scroll.pack(side="right", fill="y")
        self.activity.configure(yscrollcommand=scroll.set)
        self.activity.pack(fill="both", expand=True)
        self.activity.insert("end", "".join(self.logs))
        self.activity.see("end")
        self.activity.configure(state="disabled")

    def _notice(self, text, error=False):
        self.notice.configure(state="normal", foreground=RED if error else MUTED)
        self.notice.delete("1.0", "end")
        self.notice.insert("1.0", text)
        self.notice.yview_moveto(0)
        self.notice.configure(state="disabled")
        if not self.logs or self.logs[-1][11:] != text + "\n":
            self._log(text)

    def _log(self, text):
        line = f"{datetime.now():%H:%M:%S}   {text}\n"
        self.logs.append(line)
        if len(self.logs) > 700:
            del self.logs[0]
        if self.activity is not None and self.activity.winfo_exists():
            self.activity.configure(state="normal")
            self.activity.insert("end", line)
            if int(self.activity.index("end-1c").split(".")[0]) > 701:
                self.activity.delete("1.0", "2.0")
            self.activity.see("end")
            self.activity.configure(state="disabled")

    def _job(self, name, *args, urgent=False):
        if urgent:
            if self.urgent:
                return
            self.urgent = name
        else:
            if self.pending or self.urgent:
                return
            self.pending = name
        self.controller.submit(name, *args, urgent=urgent)
        self._update_controls()

    def _drain(self):
        try:
            while True:
                kind, value = self.controller.events.get_nowait()
                if kind == "connection":
                    self.connection = value
                    connected_port = value and self.mode.get() == "Serial"
                    self.link_label.set(self.port.get() if connected_port else self.mode.get())
                elif kind == "pumps":
                    self.pumps = value
                    self._show_pumps()
                elif kind == "schedule":
                    self.running_schedule, text = value
                    self.schedule_status.set(text)
                elif kind == "log":
                    self._notice(value)
                elif kind == "error":
                    self._notice(value, True)
                    if self.closing and self.urgent == "stop":
                        self.closing = False
                elif kind == "done":
                    if value == self.pending:
                        self.pending = None
                    if value == self.urgent:
                        self.urgent = None
                    if value == "stop" and self.closing:
                        self._job("shutdown")
                    if value == "start_schedule" and not self.running_schedule:
                        if self.schedule_status.get().startswith("Checking"):
                            self.schedule_status.set("Schedule did not start")
                    if value == "shutdown":
                        self.root.destroy()
                        return
                self._update_controls()
        except Empty:
            self.root.after(60, self._drain)

    def _scan(self):
        try:
            first, last = address(self.first.get()), address(self.last.get())
            if first > last:
                raise ValueError("The first address must be at or below the last address.")
        except ValueError as exc:
            self._notice(str(exc), True)
            return
        self._job("scan", first, last)

    def _possibly_running(self):
        return any(pump.state not in ("S", "P") for pump in self.pumps.values())

    def _show_pumps(self):
        tree = self.pump_list
        changed = self.pump_pages.keys() != self.pumps.keys()
        for key in self.pump_pages.keys() - self.pumps.keys():
            tree.delete(str(key))
            self.pump_pages.pop(key).destroy()
        for index, (key, pump) in enumerate(sorted(self.pumps.items())):
            status = "Check pump" if pump.fault and pump.state not in ("A", "?") else STATES[pump.state]
            values = (f"{key:02d}", status, *volumes(pump))
            if key not in self.pump_pages:
                self.pump_pages[key] = PumpPage(self, key)
                tree.insert("", index, iid=str(key), values=values)
            else:
                tree.item(str(key), values=values)
            self.pump_pages[key].display(pump)
        if changed:
            if self.active_address not in self.pumps:
                self.active_address = min(self.pumps, default=None)
            if isinstance(self.current_tab, int) and self.current_tab not in self.pumps:
                self._show_tab("overview")
            else:
                self._draw_tabs()

    @staticmethod
    def _code(mapping, label):
        for code, text in mapping.items():
            if label == text:
                return code
        raise ValueError("Select an option from the list.")

    def _confirm(self, title, text, label, action, alternative=None):
        panel = self.ui.open()
        top = row(panel, 0, (1,), self.height)
        cell(ttk.Label(top, text=title, style="Heading.TLabel"), 0)
        panel.rowconfigure(1, weight=1)
        frame = ttk.Frame(panel)
        frame.grid(row=1, column=0, sticky="nsew")
        content = tk.Text(frame, height=1, width=1, font=self.font, wrap="word", borderwidth=0,
                          padx=10, pady=8, foreground=INK)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=content.yview)
        scroll.pack(side="right", fill="y")
        content.configure(yscrollcommand=scroll.set)
        content.insert("1.0", text)
        content.configure(state="disabled")
        content.pack(fill="both", expand=True)
        actions = row(panel, 2, (1, 1, 1) if alternative else (1, 1), self.height)

        def finish(callback):
            self.ui.close()
            callback()

        button(actions, 0, "Cancel", self.ui.close)
        if alternative:
            button(actions, 1, alternative[0], lambda: finish(alternative[1]))
        button(actions, 2 if alternative else 1, label, lambda: finish(action), "Primary.TButton")

    def _connection_action(self):
        if self.startup_timer is not None:
            self._cancel_startup()
            return
        if self.connection:
            if self._possibly_running():
                self._confirm("Disconnect", "Some pump states are active or unknown. Disconnecting "
                              "leaves them under local control.", "Disconnect", lambda: self._job("disconnect"))
            else:
                self._job("disconnect")
            return
        port = self.port.get().strip()
        simulation = self.mode.get() == "Simulation"
        if not simulation:
            if not port:
                self._notice("Choose a serial port in Setup.", True)
                return
            self._notice(f"Opening {port} at {self.baud.get()} baud…")
        self._job("connect", port, int(self.baud.get()), simulation)

    def _start(self, address):
        pump = self.pumps[address]
        if self.pump_pages[address].has_draft(pump):
            self._notice("Apply the edited settings or use Read to reload them before starting.", True)
            return
        if pump.volume == 0:
            self._confirm("Continuous pumping", f"Pump {address:02d} has zero target volume. "
                          "Start its stored program with continuous pumping configured for this phase?",
                          "Start", lambda: self._job("start_pump", address, pump.settings(), True))
        else:
            self._job("start_pump", address, pump.settings(), False)

    def _start_all(self):
        for key, pump in self.pumps.items():
            if self.pump_pages[key].has_draft(pump):
                self._notice(f"Pump {key:02d} has edits. Apply them or use Read before starting all pumps.", True)
                return
        continuous = [f"{pump.address:02d}" for pump in self.pumps.values() if pump.volume == 0]
        text = f"Start or resume the stored programs on all {len(self.pumps)} discovered pumps?"
        if continuous:
            text += "\n\nContinuous volume is set on pumps " + ", ".join(continuous) + "."
        expected = {pump.address: pump.settings() for pump in self.pumps.values()}
        self._confirm("Start all", text, "Start all",
                      lambda: self._job("start_all", expected, bool(continuous)))

    def _stop_all(self):
        self.ui.dismiss()
        self._stop()

    def _stop(self, address=None, reset=False):
        self._job("stop", address, reset, urgent=True)

    def _clear(self, address):
        self.ui.choose(f"Clear pump {address:02d} counter", {"INF": "Clear infused", "WDR": "Clear withdrawn"},
                       lambda direction: self._job("clear_counter", address, direction))

    def _direction_all(self):
        self.ui.choose("Set direction on all pumps", {"INF": "Set infuse", "WDR": "Set withdraw"},
                       lambda direction: self._job("batch_settings", "direction",
                                                   [(a, direction, "") for a in self.pumps]))

    def _legacy(self):
        rates = [(pump.address, legacy_rate(pump.diameter), "MM") for pump in self.pumps.values()]
        preview = "\n".join(f"Pump {a:02d}    {decimal_text(rate)} mL/min" for a, rate, _ in rates)
        self._confirm("Apply legacy rate estimates",
                      "These targets use the original diameter formula. Check syringe-specific limits "
                      "before applying.\n\n" + preview, "Apply rates",
                      lambda: self._job("batch_settings", "rate", rates))

    def _show_steps(self, index=None):
        tree = self.schedule_list
        tree.delete(*tree.get_children())
        for i, step in enumerate(self.steps):
            tree.insert("", "end", iid=str(i), values=step.cells(show_ml=True))
        if index is not None and self.steps:
            tree.selection_set(str(index))
            tree.see(str(index))
        self.schedule_status.set(f"{len(self.steps)} row(s) · elapsed time")
        self._update_controls()

    def _load(self):
        path = filedialog.askopenfilename(parent=self.root, filetypes=[("CSV schedule", "*.csv")])
        if path:
            try:
                self.steps = load_csv(path)
            except (OSError, ValueError, csv.Error) as exc:
                self._notice(f"Could not load the schedule. {exc}", True)
                return
            self._show_steps()
            self._log(f"Loaded schedule from {path}.")
            if any(step.native_volume for step in self.steps):
                self._notice("Native volumes use each pump's reported unit. Review every row, including the first.")

    def _save(self):
        path = filedialog.asksaveasfilename(parent=self.root, defaultextension=".csv",
                                            filetypes=[("CSV schedule", "*.csv")])
        if path:
            try:
                save_csv(path, self.steps)
            except OSError as exc:
                self._notice(f"Could not save schedule. {exc}", True)
                return
            self._log(f"Saved schedule to {path}.")
            self._notice("Schedule saved.")

    def _step_index(self):
        selection = self.schedule_list.selection()
        return int(selection[0]) if selection else None

    def _edit_event(self, event):
        if self.schedule_list.identify_row(event.y) and not self.controls["edit"].instate(("disabled",)):
            self._edit(True)

    def _edit(self, editing=False):
        index = self._step_index() if editing else None
        if editing and index is None:
            return
        defaults = self.steps[index].cells() if editing else (
            str(self.steps[-1].offset + 10) if self.steps else "0",
            f"{self.active_address or 0:02d}", "", "", "UM", "INF",
        )
        panel = self.ui.open()
        fields = [tk.StringVar(value=v) for v in defaults]
        native = tk.StringVar(value="Native" if defaults[2].endswith(" native") else "mL")
        fields[2].set(defaults[2].removesuffix(" native"))
        fields[4].set(RATE_UNITS[defaults[4]])
        fields[5].set(DIRECTIONS[defaults[5]])
        line = row(panel, 0, (3, 1), self.height)
        cell(ttk.Label(line, text="Edit schedule row" if editing else "Add schedule row",
                       style="Heading.TLabel"), 0)
        button(line, 1, "Cancel", self.ui.close)
        line = row(panel, 1, (18, 35, 22, 25), self.height, True)
        cell(ttk.Label(line, text="Time"), 0)
        button(line, 1, fields[0], lambda: self.ui.keyboard("Time · h m s", fields[0], "time"), "Field.TButton")
        cell(ttk.Label(line, text="Pump", anchor="center"), 2)
        button(line, 3, fields[1], lambda: self.ui.keyboard("Pump address", fields[1], "address"), "Field.TButton")
        for i, label in ((2, "Target volume"), (3, "Flow rate")):
            line = row(panel, i, (32, 38, 30), self.height, True)
            cell(ttk.Label(line, text=label), 0)
            button(line, 1, fields[i], lambda k=i, t=label: self.ui.keyboard(t, fields[k]), "Field.TButton")
            if i == 2:
                button(line, 2, native, lambda: self.ui.choose(
                    "Target volume unit", {"mL": "mL", "Native": "Native pump unit"}, native.set),
                    "Field.TButton")
            else:
                button(line, 2, fields[4], lambda: self.ui.choose(
                    "Flow rate unit", {u: u for u in RATE_UNITS.values()}, fields[4].set), "Field.TButton")
        line = row(panel, 4, (32, 68), self.height, True)
        cell(ttk.Label(line, text="Direction"), 0)
        button(line, 1, fields[5], lambda: self.ui.choose(
            "Direction", {"Infuse": "Infuse", "Withdraw": "Withdraw"}, fields[5].set), "Field.TButton")

        def save():
            try:
                values = [field.get() for field in fields]
                if native.get() == "Native":
                    values[2] += " native"
                values[4] = self._code(RATE_UNITS, values[4])
                values[5] = self._code(DIRECTIONS, values[5])
                step = parse_step(values)
                proposed = self.steps.copy()
                if index is None:
                    proposed.append(step)
                else:
                    proposed[index] = step
                proposed.sort(key=lambda item: item.offset)
                validate(proposed)
            except ValueError as exc:
                self._notice(str(exc), True)
                return
            self.steps = proposed
            self._show_steps(proposed.index(step))
            self.ui.close()
            self._notice("Schedule row saved.")

        line = row(panel, 5, (2, 1), self.height)
        cell(ttk.Label(line, text="Time in seconds or h, m, s"), 0)
        button(line, 1, "Save row", save, "Primary.TButton")

    def _remove(self):
        index = self._step_index()
        if index is not None:
            del self.steps[index]
            self._show_steps(min(index, len(self.steps) - 1))

    def _run(self):
        addresses = ", ".join(f"{a:02d}" for a in sorted({step.address for step in self.steps}))
        simulation = self.mode.get() == "Simulation"
        units = ""
        expected_native = {}
        native_addresses = sorted({step.address for step in self.steps if step.native_volume})
        if native_addresses:
            volumes = []
            for address in native_addresses:
                pump = self.pumps.get(address)
                expected_native[address] = pump.volume_unit if pump else ""
                unit = VOLUME_UNITS.get(pump.volume_unit, "unit unknown") if pump else "undiscovered"
                volumes.append(f"{address:02d} ({unit})")
            units = "\n\nNative volume rows use the pump units shown here. " + ", ".join(volumes)
        def start():
            self.schedule_status.set("Checking pumps…")
            self._job("start_schedule", tuple(self.steps), expected_native)

        if simulation:
            start()
        else:
            self._confirm("Run schedule", f"Run {len(self.steps)} scheduled row(s) on pumps {addresses}? "
                          "The first row can start immediately after the pump checks." + units, "Run", start)

    def _cancel(self):
        self._job("cancel_schedule", urgent=True)

    def close(self):
        self._cancel_startup()
        if self.pending or self.urgent or self.closing:
            self._notice("Wait for the current command, or use Stop all to interrupt it.")
            return
        self.ui.dismiss()
        if self._possibly_running() or self.running_schedule:
            def stop_and_close():
                self.closing = True
                self._stop()

            self._confirm("Close Syringe Pump Control", "Pump motion or a schedule may still be active. "
                          "Exiting without stopping leaves the pumps under local control.",
                          "Stop and exit", stop_and_close, ("Exit only", lambda: self._job("shutdown")))
        else:
            self._job("shutdown")

    def _update_controls(self):
        busy = bool(self.pending or self.urgent)
        scheduled = self.running_schedule or self.pending == "start_schedule"
        linked = bool(self.connection)
        editable = not busy and not scheduled
        all_stopped = bool(self.pumps and all(
            p.ready and not p.fault and p.state == "S" for p in self.pumps.values()
        ))
        ready_all = bool(self.pumps and all(
            p.ready and not p.fault and p.state in ("S", "P") for p in self.pumps.values()
        ))
        enabled = {
            "setup": editable and self.startup_timer is None, "connect": editable, "scan": linked and editable,
            "start_all": editable and ready_all, "stop_all": bool(self.pumps and not self.urgent),
            "direction_all": editable and all_stopped, "legacy": editable and all_stopped,
            "load": editable, "save": editable, "add": editable,
            "edit": editable and self._step_index() is not None,
            "remove": editable and self._step_index() is not None,
            "run": bool(editable and linked and self.pumps and self.steps),
            "cancel": bool(scheduled and not self.urgent),
        }
        for key, page in self.pump_pages.items():
            page.enable(self.pumps[key], editable, not scheduled and not self.urgent)
        connect_label = "Disconnect" if linked else "Connect"
        if self.startup_timer is not None:
            connect_label = "Cancel"
        self.controls["connect"].configure(text=connect_label)
        for key, allowed in enabled.items():
            self.controls[key].configure(state="normal" if allowed else "disabled")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Syringe Pump Control")
    parser.add_argument("--port", help="Open this serial port on startup, e.g. /dev/ttyUSB0")
    parser.add_argument("--baud", type=int, default=19200, choices=BAUD_RATES)
    options = parser.parse_args()
    root = tk.Tk()
    App(root, port=options.port, baud=options.baud)
    root.mainloop()
