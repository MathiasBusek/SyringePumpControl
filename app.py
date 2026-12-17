"""Desktop entry point for Syringe Pump Control."""

import csv
import tkinter as tk
from datetime import datetime
from queue import Empty
from tkinter import filedialog, messagebox, ttk

from controller import Controller, legacy_rate
from protocol import BAUD_RATES, DIRECTIONS, RATE_UNITS, STATES, VOLUME_UNITS, decimal_text, number
from schedule import HEADER, address, load_csv, parse_step, save_csv, validate

INK = "#162a3d"
MUTED = "#536777"
PAPER = "#edf2f6"
WHITE = "#ffffff"
BLUE = "#005d74"
RED = "#a12639"


def styles(root, font, compact):
    root.configure(background=PAPER)
    root.option_add("*TEntry.font", font)
    root.option_add("*TCombobox.font", font)
    root.option_add("*TCombobox*Listbox.font", font)
    style = ttk.Style(root)
    style.theme_use("clam")
    family, size = font
    style.configure(".", font=font, background=PAPER, foreground=INK)
    style.configure("TFrame", background=PAPER)
    style.configure("TLabel", background=PAPER, foreground=INK)
    style.configure("Muted.TLabel", foreground=MUTED)
    style.configure("Title.TLabel", font=(family, int(size * 1.55), "bold"))
    style.configure("Panel.TFrame", background=WHITE)
    style.configure("Panel.TLabel", background=WHITE)
    style.configure("Section.TLabel", background=WHITE, font=(family, size - 3, "bold"))
    style.configure("Error.TLabel", background=WHITE, foreground=RED)
    style.configure("TButton", padding=(5, 4) if compact else (10, 7), width=0, background="#e3eaf0",
                    bordercolor="#bacbd5", lightcolor="#bacbd5", darkcolor="#bacbd5")
    style.configure("Primary.TButton", background=BLUE, foreground=WHITE)
    style.configure("Stop.TButton", background=RED, foreground=WHITE)
    for theme, active in (("TButton", "#cddce6"), ("Primary.TButton", "#08758b"),
                          ("Stop.TButton", "#b7394b")):
        style.map(theme, background=[("disabled", "#e7ebee"), ("active", active)],
                  foreground=[("disabled", "#677680")])
    style.configure("Treeview", rowheight=abs(size) * 2 + 4, background=WHITE, fieldbackground=WHITE)
    style.configure("Treeview.Heading", padding=(2, 5), font=(family, size, "bold"))
    style.map("Treeview", background=[("selected", "#d4e8ef")],
              foreground=[("selected", INK)])
    style.configure("TNotebook", background=PAPER, borderwidth=0)
    tab_padding = (18, 5 if compact else 9)
    style.configure("TNotebook.Tab", padding=tab_padding, font=(family, size, "bold"))
    style.map("TNotebook.Tab", padding=[("selected", tab_padding)],
              background=[("selected", BLUE), ("!selected", "#dce6ee")],
              foreground=[("selected", WHITE), ("!selected", INK)])
    style.configure("Horizontal.TProgressbar", background=BLUE, troughcolor="#e6edf2")


def show_value(value):
    return decimal_text(value) if value is not None else "—"


def table(parent, columns, widths, height):
    frame = ttk.Frame(parent, style="Panel.TFrame")
    tree = ttk.Treeview(frame, columns=columns, show="headings", selectmode="browse", height=height)
    scrollbar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scrollbar.set)
    for name, width in zip(columns, widths):
        tree.heading(name, text=name)
        tree.column(name, width=width, minwidth=width - 15, anchor="w")
    tree.pack(side="left", fill="both", expand=True)
    scrollbar.pack(side="right", fill="y")
    return frame, tree


class App:
    def __init__(self, root):
        self.root = root
        self.controller = Controller()
        self.pumps = {}
        self.steps = []
        self.connection = ""
        self.pending = None
        self.urgent = None
        self.running_schedule = False
        self.closing = False
        self.active_address = None
        self.loaded_settings = None
        self.controls = {}
        self.root.title("Syringe Pump Control")
        screen_width = root.winfo_screenwidth()
        screen_height = root.winfo_screenheight()
        # Choose a layout once. Telemetry and tab changes never change the window size.
        self.compact = screen_width < 1050 or screen_height < 650
        self.gap = 6 if self.compact else 14
        pixels = max(12, min(20, screen_width // 76, screen_height // 45))
        family = "Segoe UI" if root.tk.call("tk", "windowingsystem") == "win32" else "DejaVu Sans"
        self.font = (family, -pixels)
        self.window_size = f"{min(1600, screen_width - 24)}x{min(950, screen_height - 82)}"
        root.geometry(self.window_size)
        root.attributes("-fullscreen", True)
        root.bind("<Escape>", lambda _: self._fullscreen(False))
        root.bind("<F11>", lambda _: self._fullscreen(not root.attributes("-fullscreen")))
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        styles(root, self.font, self.compact)
        self._build()
        self._mode_changed()
        self._update_controls()
        self.root.after(60, self._drain)

    def _fullscreen(self, enabled):
        if enabled:
            self.root.resizable(True, True)
            self.root.attributes("-fullscreen", True)
        else:
            self.root.attributes("-fullscreen", False)
            self.root.geometry(self.window_size)
            self.root.resizable(False, False)

    def _button(self, parent, key, label, action, style="TButton"):
        button = ttk.Button(parent, text=label, command=action, style=style)
        self.controls[key] = button
        return button

    def _build(self):
        body = ttk.Frame(self.root, padding=self.gap)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(1, weight=1)
        header = ttk.Frame(body)
        header.grid(row=0, column=0, sticky="ew", pady=(0, self.gap))
        header.columnconfigure(1, weight=1)
        ttk.Label(header, text="Syringe Pump Control", style="Title.TLabel").grid(row=0, column=0)
        self.link_label = tk.StringVar(value="Disconnected")
        ttk.Label(header, textvariable=self.link_label, style="Muted.TLabel", width=1,
                  anchor="e").grid(row=0, column=1, sticky="ew", padx=self.gap)
        self._button(header, "stop_all", "Stop all", self._stop, "Stop.TButton").grid(row=0, column=2)
        ttk.Button(header, text="Activity", command=self._show_activity).grid(row=0, column=3, padx=self.gap)
        ttk.Button(header, text="Exit", command=self.close).grid(row=0, column=4)

        self.tabs = ttk.Notebook(body)
        self.tabs.grid(row=1, column=0, sticky="nsew")
        overview = ttk.Frame(self.tabs, padding=(0, self.gap, 0, 0))
        scheduler = ttk.Frame(self.tabs, padding=self.gap, style="Panel.TFrame")
        self.tabs.add(overview, text="Overview")
        self.tabs.add(scheduler, text="Scheduler")
        overview.columnconfigure(0, weight=1)
        overview.rowconfigure(1, weight=1)
        self._build_connection(overview)
        self._build_pumps(overview)
        self._build_scheduler(scheduler)
        self._build_activity()

        footer = ttk.Frame(body)
        footer.grid(row=2, column=0, sticky="ew", pady=(self.gap, 0))
        # Give long notices two fixed lines and a scrollbar instead of moving the controls.
        self.notice = tk.Text(footer, height=2, width=1, wrap="word", borderwidth=0,
                              highlightthickness=0, font=self.font, background=PAPER,
                              foreground=MUTED, takefocus=False)
        scroll = ttk.Scrollbar(footer, orient="vertical", command=self.notice.yview)
        self.notice.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.notice.pack(side="left", fill="x", expand=True)
        self._notice("Simulation mode is selected. Connect and scan to try the controls.")

    def _build_connection(self, parent):
        conn = ttk.Frame(parent, style="Panel.TFrame", padding=self.gap)
        conn.grid(row=0, column=0, sticky="ew", pady=(0, self.gap))
        self.mode = tk.StringVar(value="Simulation")
        self.port = tk.StringVar(value="COM3")
        self.baud = tk.StringVar(value="19200")
        self.first = tk.StringVar(value="00")
        self.last = tk.StringVar(value="09")
        self.mode_box = ttk.Combobox(conn, textvariable=self.mode, values=("Simulation", "Serial"),
                                     width=10, state="readonly")
        self.mode_box.bind("<<ComboboxSelected>>", self._mode_changed)
        self.mode_box.pack(side="left", padx=(0, 8))
        self.port_box = ttk.Combobox(conn, textvariable=self.port, width=13)
        self.port_box.pack(side="left")
        self._button(conn, "ports", "Ports", self._ports).pack(side="left", padx=5)
        self.baud_box = ttk.Combobox(conn, textvariable=self.baud, values=BAUD_RATES, width=6)
        self.baud_box.pack(side="left")
        ttk.Label(conn, text="baud", style="Panel.TLabel").pack(side="left", padx=(4, 8))
        connect = self._button(conn, "connect", "Connect", self._connection_action, "Primary.TButton")
        connect.configure(width=10)
        connect.pack(side="left")
        self._button(conn, "scan", "Scan", self._scan).pack(side="right")
        self.last_entry = ttk.Entry(conn, width=3, textvariable=self.last)
        self.last_entry.pack(side="right", padx=(5, 8))
        ttk.Label(conn, text="to", style="Panel.TLabel").pack(side="right")
        self.first_entry = ttk.Entry(conn, width=3, textvariable=self.first)
        self.first_entry.pack(side="right", padx=5)
        ttk.Label(conn, text="Addresses", style="Panel.TLabel").pack(side="right")

    def _build_pumps(self, parent):
        pumps = ttk.Frame(parent)
        pumps.grid(row=1, column=0, sticky="nsew")
        pumps.rowconfigure(0, weight=1)
        pumps.columnconfigure(0, weight=46, uniform="panes")
        pumps.columnconfigure(1, weight=54, uniform="panes")
        overview = ttk.Frame(pumps, padding=self.gap, style="Panel.TFrame")
        overview.grid(row=0, column=0, sticky="nsew", padx=(0, self.gap))
        overview.columnconfigure(0, weight=1)
        overview.rowconfigure(1, weight=1)
        ttk.Label(overview, text="Pump network", style="Section.TLabel").grid(
            row=0, column=0, sticky="w", pady=(0, self.gap)
        )
        frame, self.pump_list = table(overview, ("Address", "Status", "Infused", "Withdrawn"),
                                      (58, 95, 78, 82), 2)
        frame.grid(row=1, column=0, sticky="nsew")
        self.pump_list.bind("<<TreeviewSelect>>", lambda _: self._show_selected())
        batch = ttk.Frame(overview, style="Panel.TFrame")
        batch.grid(row=2, column=0, sticky="ew", pady=(self.gap, 0))
        for key, label, action, style in (
            ("start_all", "Start all", self._start_all, "TButton"),
            ("direction_all", "Set direction…", self._direction_all, "TButton"),
            ("legacy", "Legacy rate…", self._legacy, "TButton"),
        ):
            self._button(batch, key, label, action, style).pack(side="left", padx=(0, 5))

        panel = ttk.Frame(pumps, padding=self.gap, style="Panel.TFrame")
        panel.grid(row=0, column=1, sticky="nsew")
        panel.columnconfigure(1, weight=1)
        for row in range(2, 6):
            panel.rowconfigure(row, weight=1, uniform="settings")
        self.selected_label = tk.StringVar(value="Pump settings")
        self.pump_info = tk.StringVar(value="Select an address after scanning.")
        ttk.Label(panel, textvariable=self.selected_label, style="Section.TLabel", width=1).grid(
            row=0, column=0, columnspan=4, sticky="ew"
        )
        self.pump_status = ttk.Label(panel, textvariable=self.pump_info, style="Panel.TLabel", width=1)
        self.pump_status.grid(
            row=1, column=0, columnspan=4, sticky="ew", pady=(0, 3)
        )
        self.fields = {}
        self.field_widgets = {}
        self.rate_unit = tk.StringVar()
        self.volume_unit = tk.StringVar()
        for row, key, label in ((2, "diameter", "Inside diameter"), (3, "rate", "Flow rate"),
                                (4, "volume", "Target volume"), (5, "direction", "Direction")):
            ttk.Label(panel, text=label, style="Panel.TLabel").grid(row=row, column=0, sticky="w")
            value = self.fields[key] = tk.StringVar()
            if key == "direction":
                widget = ttk.Combobox(panel, width=6, textvariable=value, values=tuple(DIRECTIONS.values()))
            else:
                widget = ttk.Entry(panel, width=6, textvariable=value)
            self.field_widgets[key] = widget
            widget.grid(row=row, column=1, sticky="ew", padx=(8, 4), pady=2)
            if key == "diameter":
                ttk.Label(panel, text="mm", style="Panel.TLabel").grid(row=row, column=2, sticky="w")
            elif key == "rate":
                self.unit_box = ttk.Combobox(panel, textvariable=self.rate_unit, width=7,
                                             values=tuple(RATE_UNITS.values()))
                self.unit_box.grid(row=row, column=2, sticky="ew")
            elif key == "volume":
                ttk.Label(panel, textvariable=self.volume_unit, style="Panel.TLabel", width=4).grid(
                    row=row, column=2, sticky="w"
                )
            self._button(panel, key, "Apply", lambda field=key: self._apply(field)).grid(
                row=row, column=3, sticky="e", padx=(4, 0)
            )
        progress_row = ttk.Frame(panel, style="Panel.TFrame")
        progress_row.grid(row=6, column=0, columnspan=4, sticky="ew", pady=(3, self.gap))
        self.progress = ttk.Progressbar(progress_row, mode="determinate", maximum=100)
        self.progress.pack(side="left", fill="x", expand=True)
        self.progress_label = tk.StringVar(value="No run progress")
        ttk.Label(progress_row, textvariable=self.progress_label, style="Panel.TLabel", width=24,
                  anchor="e").pack(side="right", padx=(5, 0))
        actions = ttk.Frame(panel, style="Panel.TFrame")
        actions.grid(row=7, column=0, columnspan=4, sticky="ew")
        for key, label, action, style in (
            ("start", "Start", self._start, "Primary.TButton"),
            ("stop", "Stop", lambda: self._stop(self.active_address), "Stop.TButton"),
            ("reset", "Reset pause", lambda: self._stop(self.active_address, True), "TButton"),
            ("refresh", "Read", self._refresh, "TButton"),
            ("clear", "Clear counter…", self._clear, "TButton"),
        ):
            button = self._button(actions, key, label, action, style)
            if key == "start":
                button.configure(width=7)
            button.pack(side="left", padx=(0, 4))

    def _build_scheduler(self, schedule):
        self.schedule_status = tk.StringVar(value="Ready")
        bar = ttk.Frame(schedule, style="Panel.TFrame")
        bar.pack(fill="x", pady=(0, 7))
        for key, label, action in (
            ("load", "Load CSV", self._load), ("save", "Save CSV", self._save),
            ("add", "Add row", self._edit), ("edit", "Edit row", lambda: self._edit(True)),
            ("remove", "Remove", self._remove),
        ):
            self._button(bar, key, label, action).pack(side="left", padx=(0, 5))
        self._button(bar, "cancel", "Cancel schedule", self._cancel, "Stop.TButton").pack(side="right")
        self._button(bar, "run", "Run schedule", self._run, "Primary.TButton").pack(side="right", padx=5)
        frame, self.schedule_list = table(schedule, HEADER, (85, 121, 130, 90, 90, 100), 3)
        frame.pack(fill="both", expand=True)
        self.schedule_list.bind("<<TreeviewSelect>>", lambda _: self._update_controls())
        self.schedule_list.bind("<Double-1>", self._edit_event)
        ttk.Label(schedule, textvariable=self.schedule_status, style="Panel.TLabel", width=1).pack(
            fill="x", pady=(self.gap, 0)
        )

    def _build_activity(self):
        self.activity_window = tk.Toplevel(self.root)
        self.activity_window.withdraw()
        self.activity_window.title("Pump activity")
        self.activity_window.transient(self.root)
        self.activity_window.protocol("WM_DELETE_WINDOW", self.activity_window.withdraw)
        self.activity_window.bind("<Escape>", lambda _: self.activity_window.withdraw())
        activity = ttk.Frame(self.activity_window, padding=8, style="Panel.TFrame")
        activity.pack(fill="both", expand=True)
        ttk.Button(activity, text="Close", command=self.activity_window.withdraw).pack(
            side="bottom", anchor="e", pady=(6, 0)
        )
        scroll = ttk.Scrollbar(activity, orient="vertical")
        self.activity = tk.Text(activity, height=14, width=72, wrap="word", borderwidth=0, font=self.font,
                                padx=7, pady=5, foreground=INK, yscrollcommand=scroll.set)
        self.activity.configure(state="disabled")
        scroll.configure(command=self.activity.yview)
        scroll.pack(side="right", fill="y")
        self.activity.pack(side="left", fill="both", expand=True)

    def _show_activity(self):
        self.activity_window.deiconify()
        self.activity_window.lift()
        self.activity.focus_set()

    def _notice(self, text, error=False):
        self.notice.configure(state="normal", foreground=RED if error else MUTED)
        self.notice.delete("1.0", "end")
        self.notice.insert("1.0", text)
        self.notice.yview_moveto(0)
        self.notice.configure(state="disabled")

    def _log(self, text):
        self.activity.configure(state="normal")
        self.activity.insert("end", f"{datetime.now():%H:%M:%S}   {text}\n")
        lines = int(self.activity.index("end-1c").split(".")[0])
        if lines > 700:
            self.activity.delete("1.0", "100.0")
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
                    self.link_label.set(value or "Disconnected")
                elif kind == "pumps":
                    self.pumps = value
                    self._show_pumps()
                elif kind == "schedule":
                    self.running_schedule, text = value
                    self.schedule_status.set(text)
                elif kind == "log":
                    self._log(value)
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

    def _mode_changed(self, _=None):
        self._update_controls()

    def _ports(self):
        try:
            from serial.tools.list_ports import comports
            ports = [port.device for port in sorted(comports())]
        except (ImportError, OSError) as exc:
            self._notice(f"Could not list ports. Install pyserial or type the port manually. {exc}", True)
            return
        self.port_box.configure(values=ports)
        if ports and self.port.get() not in ports:
            self.port.set(ports[0])
        self._notice("Ports found: " + ", ".join(ports) if ports else "No serial ports found.")

    def _connection_action(self):
        if self.connection:
            if self._possibly_running() and not messagebox.askyesno(
                "Disconnect", "Some pump states are active or unknown. Disconnecting leaves them under "
                "local control. Disconnect anyway?", parent=self.root
            ):
                return
            self._job("disconnect")
            return
        self._job("connect", self.port.get().strip(), int(self.baud.get()), self.mode.get() == "Simulation")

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
        for key in tree.get_children():
            if int(key) not in self.pumps:
                tree.delete(key)
        for key, pump in sorted(self.pumps.items()):
            unit = VOLUME_UNITS.get(pump.counter_unit, "")
            status = "Check pump" if pump.fault and pump.state not in ("A", "?") else STATES[pump.state]
            values = (
                f"{key:02d}", status,
                f"{show_value(pump.infused)} {unit}" if not pump.fault else "—",
                f"{show_value(pump.withdrawn)} {unit}" if not pump.fault else "—",
            )
            if tree.exists(str(key)):
                tree.item(str(key), values=values)
            else:
                tree.insert("", "end", iid=str(key), values=values)
        for index, key in enumerate(sorted(self.pumps)):
            tree.move(str(key), "", index)
        if not tree.selection() and self.pumps:
            tree.selection_set(str(min(self.pumps)))
        self._show_selected()

    def _pump(self):
        return self.pumps.get(self.active_address)

    def _show_selected(self):
        selection = self.pump_list.selection()
        address = int(selection[0]) if selection else None
        if address != self.active_address:
            self.loaded_settings = None
        self.active_address = address
        pump = self._pump()
        state = "Select an address after scanning."
        progress = None
        if pump:
            state = f"{STATES[pump.state]} · Check Activity for details" if pump.fault else STATES[pump.state]
            if not pump.fault and pump.volume == 0:
                state += " · Continuous volume setting"
            progress = pump.progress() if pump.state != "?" and not pump.fault else None
        self.selected_label.set(f"Pump {address:02d}" if pump else "Pump settings")
        self.pump_info.set(state)
        self.pump_status.configure(style="Error.TLabel" if pump and pump.fault else "Panel.TLabel")
        self.progress.configure(value=progress or 0)
        self.progress_label.set(f"{progress:.0f}% of target (estimate)" if progress is not None else "No run progress")
        settings = pump.settings() if pump else ()
        if self.loaded_settings != settings:
            self._load_fields(pump, changed_only=self.loaded_settings not in (None, ()))
        self._update_controls()

    def _load_fields(self, pump, changed_only=False):
        previous = self.loaded_settings
        current = self.loaded_settings = pump.settings() if pump else ()
        updates = (
            (self.fields["diameter"], (0,), show_value(pump.diameter) if pump else ""),
            (self.fields["rate"], (1, 2), show_value(pump.rate) if pump else ""),
            (self.rate_unit, (2,), RATE_UNITS.get(pump.rate_unit, "") if pump else ""),
            (self.fields["volume"], (3, 4), show_value(pump.volume) if pump else ""),
            (self.volume_unit, (4,), VOLUME_UNITS.get(pump.volume_unit, "") if pump else ""),
            (self.fields["direction"], (5,), DIRECTIONS.get(pump.direction, "") if pump else ""),
        )
        for field, indexes, value in updates:
            if not changed_only or not current or any(current[i] != previous[i] for i in indexes):
                field.set(value)

    def _refresh(self):
        if self._pump():
            self._load_fields(self._pump())
            self._job("refresh", self.active_address)

    def _apply(self, field):
        pump = self._pump()
        value = self.fields[field].get()
        unit = ""
        try:
            if field == "direction":
                value = self._code(DIRECTIONS, value)
            else:
                value = number(value)
                if field == "volume":
                    unit = pump.volume_unit
                elif field == "rate":
                    unit = self._code(RATE_UNITS, self.rate_unit.get())
        except ValueError as exc:
            self._notice(str(exc), True)
            return
        self._job("set_value", pump.address, field, value, unit)

    @staticmethod
    def _code(mapping, label):
        for code, text in mapping.items():
            if label == text:
                return code
        raise ValueError("Select an option from the list.")

    def _has_draft(self, pump):
        try:
            numeric_draft = any(number(self.fields[key].get()) != getattr(pump, key)
                                for key in ("diameter", "rate", "volume"))
        except ValueError:
            return True
        return (numeric_draft or self.fields["direction"].get() != DIRECTIONS.get(pump.direction, "")
                or self.rate_unit.get() != RATE_UNITS.get(pump.rate_unit, ""))

    def _start(self):
        pump = self._pump()
        if self._has_draft(pump):
            self._notice("Apply the edited settings or use Read to reload them before starting.", True)
            return
        continuous = pump.volume == 0
        if continuous and not messagebox.askyesno(
            "Continuous pumping", f"Pump {pump.address:02d} has zero target volume. Start its "
            "stored program with continuous pumping configured for this phase?", parent=self.root
        ):
            return
        self._job("start_pump", pump.address, pump.settings(), continuous)

    def _start_all(self):
        if self._pump() and self._has_draft(self._pump()):
            self._notice("Apply the edited settings or use Read before starting the pump network.", True)
            return
        continuous = [f"{pump.address:02d}" for pump in self.pumps.values() if pump.volume == 0]
        text = f"Start or resume the stored programs on all {len(self.pumps)} discovered pumps?"
        if continuous:
            text += "\n\nContinuous volume is set on pumps " + ", ".join(continuous) + "."
        if messagebox.askyesno("Start all", text, parent=self.root):
            expected = {pump.address: pump.settings() for pump in self.pumps.values()}
            self._job("start_all", expected, bool(continuous))

    def _stop(self, address=None, reset=False):
        self._job("stop", address, reset, urgent=True)

    def _clear(self):
        pump = self._pump()
        self._direction_dialog(
            f"Clear pump {pump.address:02d} counter", "Clear infused", "Clear withdrawn",
            lambda direction: self._job("clear_counter", pump.address, direction),
        )

    def _direction_all(self):
        self._direction_dialog(
            "Set direction on all pumps", "Set infuse", "Set withdraw",
            lambda direction: self._job("batch_settings", "direction",
                                        [(a, direction, "") for a in self.pumps]),
        )

    def _direction_dialog(self, title, infusion_label, withdrawal_label, action):
        dialog = tk.Toplevel(self.root)
        dialog.title(title)
        dialog.transient(self.root)
        dialog.grab_set()
        frame = ttk.Frame(dialog, padding=14)
        frame.pack(fill="both", expand=True)

        def finish(direction):
            dialog.destroy()
            action(direction)

        ttk.Button(frame, text=infusion_label, command=lambda: finish("INF")).pack(side="left")
        ttk.Button(frame, text=withdrawal_label, command=lambda: finish("WDR")).pack(side="left", padx=8)
        ttk.Button(frame, text="Cancel", command=dialog.destroy).pack(side="left")
        dialog.bind("<Escape>", lambda _: dialog.destroy())

    def _legacy(self):
        rates = [(pump.address, legacy_rate(pump.diameter), "MM") for pump in self.pumps.values()]
        preview = "\n".join(f"Pump {a:02d}    {decimal_text(rate)} mL/min" for a, rate, _ in rates)
        self._choice(
            "Apply legacy rate estimates",
            "These targets use the original diameter formula. Check syringe-specific limits before applying.",
            preview, "Apply rates", lambda: self._job("batch_settings", "rate", rates),
        )

    def _choice(self, title, explanation, preview, confirm, action):
        dialog = tk.Toplevel(self.root)
        dialog.title(title)
        dialog.transient(self.root)
        dialog.grab_set()
        ttk.Label(dialog, text=explanation, wraplength=440, padding=(14, 12)).pack(fill="x")
        content = tk.Text(dialog, height=min(12, preview.count("\n") + 1), width=57)
        content.insert("1.0", preview)
        content.configure(state="disabled")
        content.pack(fill="both", expand=True, padx=14)
        buttons = ttk.Frame(dialog, padding=12)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Cancel", command=dialog.destroy).pack(side="right")

        def finish():
            dialog.destroy()
            action()

        ttk.Button(buttons, text=confirm, command=finish, style="Primary.TButton").pack(side="right", padx=6)
        dialog.bind("<Escape>", lambda _: dialog.destroy())

    def _show_steps(self, index=None):
        tree = self.schedule_list
        tree.delete(*tree.get_children())
        for i, step in enumerate(self.steps):
            tree.insert("", "end", iid=str(i), values=step.cells(show_ml=True))
        if index is not None and self.steps:
            tree.selection_set(str(index))
            tree.see(str(index))
        self.schedule_status.set(f"{len(self.steps)} row(s) · elapsed time from schedule start")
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
        dialog = tk.Toplevel(self.root)
        dialog.title("Edit schedule row" if editing else "Add schedule row")
        dialog.transient(self.root)
        dialog.grab_set()
        form = ttk.Frame(dialog, padding=14)
        form.pack(fill="both", expand=True)
        fields = [tk.StringVar(value=value) for value in defaults]
        entries = []
        for row, name in enumerate(HEADER):
            ttk.Label(form, text=name).grid(row=row, column=0, sticky="w", padx=(0, 9), pady=4)
            options = tuple(RATE_UNITS) if row == 4 else ("INF", "WDR") if row == 5 else ()
            widget = (
                ttk.Combobox(form, textvariable=fields[row], values=options, state="readonly")
                if options else ttk.Entry(form, textvariable=fields[row], width=22)
            )
            widget.grid(row=row, column=1, sticky="ew")
            entries.append(widget)
        notice = ttk.Label(form, text="Time examples   0, 45s, 2m30s\nBare target volumes are in mL.", wraplength=330)
        notice.grid(row=6, column=0, columnspan=2, sticky="w", pady=(5, 8))

        def save():
            try:
                step = parse_step([field.get() for field in fields])
                proposed = self.steps.copy()
                if index is None:
                    proposed.append(step)
                else:
                    proposed[index] = step
                proposed.sort(key=lambda item: item.offset)
                validate(proposed)
            except ValueError as exc:
                notice.configure(text=str(exc), style="Error.TLabel")
                return
            self.steps = proposed
            self._show_steps(proposed.index(step))
            dialog.destroy()

        ttk.Button(form, text="Cancel", command=dialog.destroy).grid(row=7, column=0, sticky="w")
        ttk.Button(form, text="Save row", command=save, style="Primary.TButton").grid(
            row=7, column=1, sticky="e"
        )
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        dialog.bind("<Return>", lambda _: save())
        entries[0].focus_set()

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
        if not simulation and not messagebox.askyesno(
            "Run schedule", f"Run {len(self.steps)} scheduled row(s) on pumps {addresses}? "
            "The first row can start immediately after the pump checks." + units, parent=self.root
        ):
            return
        self.schedule_status.set("Checking pump programs and volume units…")
        self._job("start_schedule", tuple(self.steps), expected_native)

    def _cancel(self):
        self._job("cancel_schedule", urgent=True)

    def close(self):
        if self.pending or self.urgent or self.closing:
            self._notice("Wait for the current command, or use Stop all to interrupt it.")
            return
        if self._possibly_running() or self.running_schedule:
            choice = messagebox.askyesnocancel(
                "Close Syringe Pump Control",
                "Pump motion or a schedule may still be active. Choose Yes to stop and then close, "
                "or No to close and leave the pumps under local control.", parent=self.root,
            )
            if choice is None:
                return
            if choice:
                self.closing = True
                self._stop()
                return
        self._job("shutdown")

    def _update_controls(self):
        busy = bool(self.pending or self.urgent)
        scheduled = self.running_schedule or self.pending == "start_schedule"
        linked = bool(self.connection)
        serial_setup = self.mode.get() == "Serial" and not linked and not busy
        editable = not busy and not scheduled
        pump = self._pump()
        settings = bool(editable and pump and pump.ready and not pump.fault and pump.state == "S")
        all_stopped = bool(self.pumps and all(
            p.ready and not p.fault and p.state == "S" for p in self.pumps.values()
        ))
        ready_all = bool(self.pumps and all(
            p.ready and not p.fault and p.state in ("S", "P") for p in self.pumps.values()
        ))
        active = pump and pump.state in ("I", "W", "T", "U", "?", "A")
        enabled = {
            "ports": serial_setup, "connect": not busy and not scheduled,
            "scan": linked and editable, "start_all": editable and ready_all,
            "stop_all": bool(self.pumps and not self.urgent),
            "direction_all": editable and all_stopped, "legacy": editable and all_stopped,
            "start": bool(editable and pump and pump.ready and not pump.fault and pump.state in ("S", "P")),
            "stop": bool(active and not scheduled and not self.urgent),
            "reset": bool(editable and pump and pump.state == "P"),
            "refresh": bool(editable and pump),
            "clear": settings, "load": editable, "save": editable,
            "add": editable, "edit": editable and self._step_index() is not None,
            "remove": editable and self._step_index() is not None,
            "run": bool(editable and linked and self.pumps and self.steps),
            "cancel": bool(scheduled and not self.urgent),
        }
        for key in self.fields:
            enabled[key] = settings
            state = "readonly" if key == "direction" else "normal"
            self.field_widgets[key].configure(state=state if settings else "disabled")
        self.unit_box.configure(state="readonly" if settings else "disabled")
        self.controls["start"].configure(text="Resume" if pump and pump.state == "P" else "Start")
        self.controls["connect"].configure(text="Disconnect" if linked else "Connect")
        for key, allowed in enabled.items():
            self.controls[key].configure(state="normal" if allowed else "disabled")
        self.mode_box.configure(state="readonly" if not linked and not busy else "disabled")
        self.port_box.configure(state="normal" if serial_setup else "disabled")
        self.baud_box.configure(state="readonly" if serial_setup else "disabled")
        for entry in (self.first_entry, self.last_entry):
            entry.configure(state="normal" if editable else "disabled")


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
