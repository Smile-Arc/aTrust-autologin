# -*- coding: utf-8 -*-
"""Shared desktop branding and dependency-free Tk wizard components."""
from pathlib import Path
import hashlib
import ctypes
import sys
import tkinter as tk
from tkinter import ttk
from app_metadata import APP_NAME


BG = "#F6F8FA"
CARD = "#FFFFFF"
PRIMARY = "#087F72"
PRIMARY_HOVER = "#06665C"
SOFT = "#E2F2ED"
TEXT = "#182B35"
SUB = "#5C707C"
BORDER = "#E3E9ED"
DANGER = "#C24140"
FONT = "Microsoft YaHei UI"


def _checkbox_element(root, style, px):
    """Keep ttk's native variable/keyboard behavior with a legible DPI-sized mark."""
    owner = root._root()
    cache = getattr(owner, "_suite_checkbox_images", {})
    size = px(20)
    name = "Suite.Checkbox%d.indicator" % size
    if name not in cache:
        images = []
        for selected, disabled, active in ((False, False, False), (True, False, False),
                                            (False, False, True), (True, False, True),
                                            (False, True, False), (True, True, False)):
            fill = ("#839A96" if disabled else PRIMARY_HOVER if active else PRIMARY) if selected else CARD
            edge = "#A6B4BC" if disabled else PRIMARY if active else "#637985"
            image = tk.PhotoImage(master=owner, width=px(30), height=px(24))
            # Keep the high-contrast tick, with a 10 px gap after the box.
            def segment_distance(x, y, a, b):
                dx, dy = b[0] - a[0], b[1] - a[1]
                t = min(1, max(0, ((x-a[0])*dx + (y-a[1])*dy) / (dx*dx+dy*dy)))
                return ((x-a[0]-t*dx)**2 + (y-a[1]-t*dy)**2)**0.5
            scale = size / 24
            for y in range(size):
                row = []
                for x in range(size):
                    lx, ly = (x + 0.5) / scale, (y + 0.5) / scale
                    color = fill
                    if min(lx, ly, 24-lx, 24-ly) < 2:
                        color = fill if selected else edge
                    if selected and min(segment_distance(lx, ly, (5, 12), (10, 17)),
                                        segment_distance(lx, ly, (10, 17), (19, 7))) < 1.7:
                        color = CARD
                    row.append(color)
                image.put("{" + " ".join(row) + "}", to=(0, y + px(2)))
            images.append(image)
        style.element_create(name, "image", images[0],
                             ("disabled", "selected", images[5]), ("disabled", images[4]),
                             ("selected", "active", images[3]), ("selected", images[1]),
                             ("active", images[2]), sticky="")
        cache[name] = images
        owner._suite_checkbox_images = cache
    style.layout("Suite.TCheckbutton", [("Checkbutton.padding", {"sticky": "nswe", "children": [
        (name, {"side": "left", "sticky": ""}),
        ("Checkbutton.focus", {"side": "left", "sticky": "w", "children": [
            ("Checkbutton.label", {"sticky": "nswe"})]})]})])


def asset_path(name):
    folder = Path(getattr(sys, "_MEIPASS", "")) / "assets" if getattr(
        sys, "frozen", False) else Path(__file__).resolve().parent / "build"
    path = folder / name
    return str(path) if path.is_file() else None


def installed_icon_name():
    """Give each distinct app icon a distinct shell-cache path."""
    path = asset_path("app_icon.ico")
    if not path:
        return None
    digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]
    return "aTrustAutoLogin_" + digest + ".ico"


def prepare_process(kind="app", manage_dpi=True):
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "SmileArc.aTrustAutoLogin." + kind)
    except (AttributeError, OSError):
        pass
    if not manage_dpi:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass


def set_window_icon(window, kind="app"):
    path = asset_path(kind + "_icon.ico") or asset_path("app_icon.ico")
    if path:
        try:
            window.iconbitmap(path)
        except tk.TclError:
            pass


def configure_styles(root):
    scale = max(1, root.winfo_fpixels("1i") / 96)
    px = lambda value: round(value * scale)
    style = ttk.Style(root)
    if style.theme_use() != "clam":
        style.theme_use("clam")
    style.configure("Suite.TFrame", background=BG)
    style.configure("Card.TFrame", background=CARD)
    style.configure("Suite.TLabel", background=BG, foreground=TEXT, font=(FONT, 11))
    style.configure("Title.Suite.TLabel", font=(FONT, 20, "bold"))
    style.configure("Heading.Suite.TLabel", font=(FONT, 15, "bold"))
    style.configure("Muted.Suite.TLabel", foreground=SUB)
    style.configure("Card.TLabel", background=CARD, foreground=TEXT, font=(FONT, 11))
    style.configure("Heading.Card.TLabel", font=(FONT, 12, "bold"))
    style.configure("Muted.Card.TLabel", foreground="#465D69", font=(FONT, 10))
    style.configure("Suite.TEntry", font=(FONT, 11), padding=px(8),
                    fieldbackground=CARD, foreground=TEXT, bordercolor=BORDER,
                    lightcolor=BORDER, darkcolor=BORDER, insertcolor=TEXT)
    style.map("Suite.TEntry", bordercolor=[("focus", PRIMARY)])
    style.configure("Suite.TCheckbutton", background=CARD, foreground=TEXT,
                    font=(FONT, 11, "bold"), padding=(px(2), px(4)))
    style.map("Suite.TCheckbutton", background=[("active", CARD)],
              foreground=[("disabled", "#7C8B94")])
    _checkbox_element(root, style, px)
    for name, color, foreground, active in (
            ("Primary", PRIMARY, CARD, PRIMARY_HOVER),
            ("Secondary", CARD, TEXT, "#E9F0F2"),
            ("Danger", DANGER, CARD, "#A83232")):
        style.configure(name + ".TButton", font=(FONT, 11),
                        padding=(px(16), px(8)), background=color,
                        foreground=foreground, borderwidth=0, focusthickness=1,
                        focuscolor=PRIMARY, anchor="center")
        style.map(name + ".TButton", background=[("disabled", "#E5ECEF"),
                  ("pressed", active), ("active", active)],
                  foreground=[("disabled", "#7C8B94")])
    style.configure("Suite.Horizontal.TProgressbar", background=PRIMARY,
                    troughcolor="#E5ECEF", borderwidth=0,
                    lightcolor=PRIMARY, darkcolor=PRIMARY, thickness=px(8))
    return px


class ScrollArea(ttk.Frame):
    def __init__(self, parent, px):
        super().__init__(parent, style="Suite.TFrame")
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(self, bg=BG, highlightthickness=0,
                                borderwidth=0, width=1, height=1)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.scrollbar = ttk.Scrollbar(self, command=self.canvas.yview)
        self.scrollbar.grid(row=0, column=1, sticky="ns", padx=(px(6), 0))
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.content = ttk.Frame(self.canvas, style="Suite.TFrame")
        self.content.grid_columnconfigure(0, weight=1)
        self.item = self.canvas.create_window(0, 0, window=self.content, anchor="nw")
        self.content.bind("<Configure>", self._sync)
        self.canvas.bind("<Configure>", self._resize)
        self.winfo_toplevel().bind("<MouseWheel>", self._wheel, add="+")

    def _sync(self, _event=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        if self.content.winfo_reqheight() <= self.canvas.winfo_height():
            self.canvas.yview_moveto(0)

    def _resize(self, event):
        self.canvas.itemconfigure(self.item, width=event.width)
        self._sync()

    def _wheel(self, event):
        widget = event.widget
        while widget is not None and widget is not self:
            widget = getattr(widget, "master", None)
        if widget is self and self.content.winfo_height() > self.canvas.winfo_height():
            self.canvas.yview_scroll(-int(event.delta / 120), "units")


class WizardShell:
    def __init__(self, root, title, subtitle, steps, version, kind="setup"):
        self.root = root
        self.px = configure_styles(root)
        px = self.px
        root.configure(bg=BG)
        root.title(APP_NAME + " · " + ("安装向导" if kind == "setup" else "卸载向导"))
        set_window_icon(root, kind)
        available_w = max(1, root.winfo_screenwidth() - px(40))
        available_h = max(1, root.winfo_screenheight() - px(85))
        root.geometry("%dx%d" % (min(px(850), available_w), min(px(620), available_h)))
        root.minsize(min(px(760), available_w), min(px(520), available_h))
        root.grid_columnconfigure(1, weight=1)
        root.grid_rowconfigure(0, weight=1)
        sidebar = tk.Frame(root, bg="#123F3D", width=px(218))
        sidebar.grid(row=0, column=0, sticky="nsew")
        sidebar.grid_propagate(False)
        sidebar.grid_columnconfigure(0, weight=1)
        sidebar.grid_rowconfigure(4, weight=1)
        size = min((64, 96, 128), key=lambda value: abs(value - px(64)))
        logo = asset_path("app_icon_%d.png" % size)
        if logo:
            self.logo = tk.PhotoImage(master=root, file=logo)
            tk.Label(sidebar, image=self.logo, bg="#123F3D").grid(
                row=0, column=0, sticky="w", padx=px(26), pady=(px(32), px(16)))
        tk.Label(sidebar, text="aTrust\n登录助手", bg="#123F3D", fg=CARD,
                 font=(FONT, 17, "bold"), justify="left", anchor="w").grid(
            row=1, column=0, sticky="w", padx=px(28), pady=(0, px(10)))
        tk.Label(sidebar, text="让登录自动完成", bg="#123F3D", fg="#A8CBC3",
                 font=(FONT, 11)).grid(row=2, column=0, sticky="w", padx=px(28))
        step_frame = tk.Frame(sidebar, bg="#123F3D")
        step_frame.grid(row=3, column=0, sticky="ew", padx=px(18), pady=px(36))
        self.step_labels = []
        for index, text in enumerate(steps):
            label = tk.Label(step_frame, text="%02d   %s" % (index + 1, text),
                             anchor="w", font=(FONT, 11), padx=px(12), pady=px(9),
                             bg="#123F3D", fg="#A8CBC3")
            label.pack(fill="x", pady=px(3))
            self.step_labels.append(label)
        tk.Label(sidebar, text="aTrust AutoLogin\nv%s" % version,
                 bg="#123F3D", fg="#A8CBC3", justify="left", font=(FONT, 10)).grid(
            row=5, column=0, sticky="w", padx=px(28), pady=px(25))
        self.workspace = ttk.Frame(root, style="Suite.TFrame", padding=(px(24), px(20)))
        self.workspace.grid(row=0, column=1, sticky="nsew")
        self.workspace.grid_columnconfigure(0, weight=1)
        self.workspace.grid_rowconfigure(2, weight=1)
        self.title = ttk.Label(self.workspace, text=title, style="Title.Suite.TLabel")
        self.title.grid(row=0, column=0, sticky="w")
        self.subtitle = ttk.Label(self.workspace, text=subtitle, style="Muted.Suite.TLabel",
                                  wraplength=px(530), justify="left")
        self.subtitle.grid(row=1, column=0, sticky="w", pady=(px(4), px(16)))
        self.page_host = ttk.Frame(self.workspace, style="Suite.TFrame")
        self.page_host.grid(row=2, column=0, sticky="nsew")
        self.page_host.grid_columnconfigure(0, weight=1)
        self.page_host.grid_rowconfigure(0, weight=1)
        self.footer = ttk.Frame(self.workspace, style="Suite.TFrame")
        self.footer.grid(row=3, column=0, sticky="ew", pady=(px(14), 0))
        self.footer.grid_columnconfigure(0, weight=1)
        self.status = tk.StringVar(master=root, value="")
        ttk.Label(self.footer, textvariable=self.status, style="Muted.Suite.TLabel",
                  wraplength=px(200)).grid(row=0, column=0, sticky="w", padx=(0, px(10)))
        self.actions = ttk.Frame(self.footer, style="Suite.TFrame")
        self.actions.grid(row=0, column=1, sticky="e")
        self.actions.grid_columnconfigure(0, weight=1)
        self.set_step(0)

    def set_step(self, current):
        for index, label in enumerate(self.step_labels):
            label.configure(bg="#235E56" if index == current else "#123F3D",
                            fg=CARD if index <= current else "#A8CBC3")

    def card(self, parent, title, row=0):
        px = self.px
        card = ttk.Frame(parent, style="Card.TFrame", padding=px(14))
        card.grid(row=row, column=0, sticky="ew", pady=(0, px(10)))
        card.grid_columnconfigure(0, weight=1)
        ttk.Label(card, text=title, style="Heading.Card.TLabel").grid(
            row=0, column=0, sticky="w", pady=(0, px(8)))
        return card

    def show_page(self, page, step):
        for child in self.page_host.winfo_children():
            child.grid_forget()
        page.grid(row=0, column=0, sticky="nsew")
        self.set_step(step)


class SuiteDialogs:
    """Messagebox-compatible, parented dialogs with the same desktop branding."""
    def _show(self, title, message, choices, parent=None, danger=False, **_kwargs):
        parent = parent or tk._default_root
        if parent is None:
            from tkinter import messagebox
            method = "askyesnocancel" if len(choices) == 3 else (
                "askyesno" if len(choices) == 2 else "showinfo")
            return getattr(messagebox, method)(title, message)
        dialog = tk.Toplevel(parent)
        dialog.withdraw()
        px = configure_styles(dialog)
        dialog.title(title)
        dialog.configure(bg=BG)
        dialog.resizable(False, False)
        set_window_icon(dialog)
        dialog.transient(parent)
        result = [None]
        content = ttk.Frame(dialog, style="Suite.TFrame", padding=px(25))
        content.pack(fill="both", expand=True)
        ttk.Label(content, text=title, style="Heading.Suite.TLabel").pack(anchor="w")
        ttk.Label(content, text=str(message), style="Muted.Suite.TLabel",
                  wraplength=px(430), justify="left").pack(anchor="w", pady=(px(12), px(22)))
        actions = ttk.Frame(content, style="Suite.TFrame")
        actions.pack(fill="x")
        def finish(value):
            result[0] = value
            dialog.destroy()
        for index, (text, value) in enumerate(choices):
            button = ttk.Button(actions, text=text, style=(
                ("Danger.TButton" if danger else "Primary.TButton") if index == 0
                else "Secondary.TButton"),
                command=lambda selection=value: finish(selection))
            button.pack(side="right", padx=(px(8), 0))
        dialog.protocol("WM_DELETE_WINDOW", lambda: finish(None))
        dialog.bind("<Escape>", lambda _event: finish(None))
        dialog.update_idletasks()
        x = parent.winfo_rootx() + max(0, (parent.winfo_width() - dialog.winfo_reqwidth()) // 2)
        y = parent.winfo_rooty() + max(0, (parent.winfo_height() - dialog.winfo_reqheight()) // 2)
        dialog.geometry("+%d+%d" % (x, y))
        dialog.deiconify()
        dialog.grab_set()
        dialog.focus_set()
        parent.wait_window(dialog)
        return result[0]

    def showinfo(self, title, message, **kwargs):
        return self._show(title, message, (("知道了", True),), **kwargs)

    showerror = showwarning = showinfo

    def askyesno(self, title, message, yes_label="继续", **kwargs):
        return self._show(title, message, ((yes_label, True), ("取消", False)), **kwargs)

    def askyesnocancel(self, title, message, **kwargs):
        return self._show(title, message, (("保存并关闭", True),
                                         ("放弃修改", False), ("取消", None)), **kwargs)


dialogs = SuiteDialogs()
