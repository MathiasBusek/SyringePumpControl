"""Touch-sized controls and in-app editors for the pump console."""

import tkinter as tk
from tkinter import ttk

INK = "#143046"
MUTED = "#415d71"
PAPER = "#eaf0f4"
WHITE = "#ffffff"
BLUE = "#006579"
RED = "#aa263b"


def styles(root, font, height):
    family, size = font
    root.configure(background=PAPER)
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", font=font, background=PAPER, foreground=INK)
    style.configure("TFrame", background=PAPER)
    style.configure("TLabel", background=PAPER, foreground=INK)
    style.configure("Heading.TLabel", font=(family, size, "bold"))
    style.configure("Error.TLabel", foreground=RED)
    style.configure("TButton", width=1, padding=(4, 2), borderwidth=1,
                    bordercolor="#b2c4cf", lightcolor=WHITE, darkcolor="#d1dde5")
    for theme, bg, fg, pressed in (
        ("TButton", WHITE, INK, "#d5e5ee"),
        ("Primary.TButton", BLUE, WHITE, "#004b5c"),
        ("Stop.TButton", RED, WHITE, "#801327"),
        ("Tab.TButton", "#d5e1e9", INK, "#bfced7"),
        ("Field.TButton", "#f9fdff", BLUE, "#cee9f1"),
    ):
        style.configure(theme, background=bg, foreground=fg)
        style.map(theme, background=[("disabled", "#dfe6eb"), ("pressed", pressed), ("active", bg)],
                  foreground=[("disabled", "#607483"), ("!disabled", fg)])
    style.configure("Treeview", rowheight=height - 4, background=WHITE, fieldbackground=WHITE)
    style.configure("Treeview.Heading", padding=(1, 4), font=(family, size, "bold"))
    style.map("Treeview", background=[("selected", "#c5e7ee")], foreground=[("selected", INK)])
    style.configure("Vertical.TScrollbar", arrowsize=40)
    style.configure("Horizontal.TProgressbar", background=BLUE, troughcolor="#ccdae3")


def row(parent, index, weights, height, stretch=False):
    """Reserve each column independently of its current caption."""
    frame = ttk.Frame(parent, height=height)
    frame.grid(row=index, column=0, sticky="nsew")
    frame.grid_propagate(False)
    frame.rowconfigure(0, weight=1)
    parent.columnconfigure(0, weight=1)
    parent.rowconfigure(index, weight=int(stretch))
    for column, weight in enumerate(weights):
        frame.columnconfigure(column, weight=weight, uniform="cells")
    return frame


def cell(widget, column):
    widget.grid(row=0, column=column, sticky="nsew", padx=2, pady=2)
    return widget


def button(parent, column, label, action, style="TButton"):
    options = {"textvariable": label} if isinstance(label, tk.Variable) else {"text": label}
    return cell(ttk.Button(parent, command=action, style=style, **options), column)


def table(parent, columns, widths, height):
    frame = ttk.Frame(parent)
    tree = ttk.Treeview(frame, columns=columns, show="headings", selectmode="browse", height=1)
    scrollbar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scrollbar.set)
    for name, width in zip(columns, widths):
        tree.heading(name, text=name)
        tree.column(name, width=width, minwidth=40, anchor="center")
    scrollbar.pack(side="right", fill="y")
    tree.pack(side="left", fill="both", expand=True)
    # A short tap selects a row. A vertical swipe scrolls without opening a pump.
    origin = None

    def press(event):
        nonlocal origin
        origin = (event.y, tree.yview()[0]) if tree.identify_row(event.y) else None
        tree.dragged = False

    def drag(event):
        if origin is None:
            return
        delta = origin[0] - event.y
        if abs(delta) >= 12 or tree.dragged:
            tree.dragged = True
            tree.yview_moveto(origin[1] + delta / ((height - 4) * max(1, len(tree.get_children()))))
            return "break"

    tree.dragged = False
    tree.bind("<ButtonPress-1>", press)
    tree.bind("<B1-Motion>", drag)
    return frame, tree


class TouchPanels:
    """Stack editors over the current tab while keeping the global stop accessible."""

    def __init__(self, parent, font, height):
        self.parent = parent
        self.font = font
        self.height = height
        self.stack = []

    def open(self):
        panel = ttk.Frame(self.parent)
        panel.columnconfigure(0, weight=1)
        panel.place(x=0, y=0, relwidth=1, relheight=1)
        panel.lift()
        panel.focus_set()
        if self.stack:
            self.stack[-1].place_forget()
        self.stack.append(panel)
        return panel

    def close(self):
        if self.stack:
            self.stack.pop().destroy()
            if self.stack:
                self.stack[-1].place(x=0, y=0, relwidth=1, relheight=1)
                self.stack[-1].lift()
            (self.stack[-1] if self.stack else self.parent).focus_set()

    def dismiss(self):
        while self.stack:
            self.close()

    def choose(self, title, choices, action):
        panel = self.open()
        top = row(panel, 0, (3, 1), self.height)
        cell(ttk.Label(top, text=title, style="Heading.TLabel", width=1), 0)
        button(top, 1, "Cancel", self.close)

        def finish(value):
            self.close()
            action(value)

        # A paged picker also fits long lists of USB adapters.
        options = list(choices.items())
        page = 0
        items = ttk.Frame(panel)
        items.grid(row=1, column=0, sticky="nsew")
        panel.rowconfigure(1, weight=1)

        def render(start):
            nonlocal page
            page = start
            for child in items.winfo_children():
                child.destroy()
            for i, (value, label) in enumerate(options[start:start + 4]):
                line = row(items, i, (1,), self.height, stretch=True)
                button(line, 0, label, lambda v=value: finish(v))
            if len(options) > 4:
                previous.configure(state="normal" if start else "disabled")
                following.configure(state="normal" if start + 4 < len(options) else "disabled")

        if len(options) > 4:
            nav = row(panel, 2, (1, 1), self.height)
            previous = button(nav, 0, "Previous", lambda: render(page - 4))
            following = button(nav, 1, "Next", lambda: render(page + 4))
        render(0)

    def keyboard(self, title, variable, kind="number"):
        panel = self.open()
        value = tk.StringVar(value=variable.get())
        top = row(panel, 0, (4, 5, 2), self.height)
        cell(ttk.Label(top, text=title, width=1, style="Heading.TLabel"), 0)
        entry = cell(ttk.Entry(top, textvariable=value, width=1, font=self.font, exportselection=False), 1)
        button(top, 2, "Cancel", self.close)
        entry.focus_set()
        entry.selection_range(0, "end")
        entry.icursor("end")

        def finish():
            variable.set(value.get().strip())
            self.close()

        def key(text):
            if entry.selection_present():
                entry.delete("sel.first", "sel.last")
            elif text == "Delete" and entry.index("insert"):
                entry.delete(entry.index("insert") - 1)
            if text == "Clear":
                entry.delete(0, "end")
            elif text not in ("Delete", "Clear"):
                entry.insert("insert", text)
            entry.focus_set()

        entry.bind("<Return>", lambda _: finish())
        if kind == "text":
            groups = ["1234567890", "qwertyuiop", "asdfghjkl/", "zxcvbnm.-_"]
        else:
            groups = ["789", "456", "123", "0." if kind != "address" else "0"]
            if kind == "time":
                groups = ["789h", "456m", "123s", "0"]
        letters = []
        for i, group in enumerate(groups, 1):
            line = row(panel, i, [1] * len(group), self.height, stretch=True)
            for j, char in enumerate(group):
                label = tk.StringVar(value=char)
                button(line, j, label, lambda v=label: key(v.get()))
                if char.isalpha():
                    letters.append(label)

        def shift():
            for letter in letters:
                letter.set(letter.get().swapcase())

        actions = row(panel, 5, (1, 1, 1, 1) if kind == "text" else (1, 1, 1), self.height)
        button(actions, 0, "Clear", lambda: key("Clear"))
        button(actions, 1, "Delete", lambda: key("Delete"))
        if kind == "text":
            button(actions, 2, "Shift", shift)
        button(actions, 3 if kind == "text" else 2, "Done", finish, "Primary.TButton")
