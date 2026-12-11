"""PC Doctor Pro - graphical interface (tkinter/ttk). Every button calls real diagnostics; nothing is simulated."""
import os
import queue
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import APP_NAME, VERSION, backup, cleaner, commands, core, performance, problems, repair, reports
from . import diagnostics as dg
from .core import IS_WINDOWS, is_admin, log
from .models import FAIL, FIXED, NEEDS_ADMIN, NEEDS_RESTART, PARTIAL, FAILED, PASS, SKIPPED, UNSUPPORTED, WARN, STAGES

try:
    import psutil
except ImportError:
    psutil = None

PALETTES = {
    "dark": {"bg": "#0b1220", "panel": "#111c33", "card": "#16233f", "fg": "#e2e8f0", "muted": "#94a3b8", "accent": "#3b82f6", "ok": "#22c55e", "warn": "#f59e0b", "bad": "#ef4444", "entry": "#0f1a30", "sel": "#1d4ed8"},
    "light": {"bg": "#f1f5f9", "panel": "#e2e8f0", "card": "#ffffff", "fg": "#0f172a", "muted": "#475569", "accent": "#2563eb", "ok": "#16a34a", "warn": "#d97706", "bad": "#dc2626", "entry": "#ffffff", "sel": "#bfdbfe"},
}
STATUS_KEY = {PASS: "ok", WARN: "warn", FAIL: "bad", UNSUPPORTED: "muted", SKIPPED: "muted"}
PAGES = ["Dashboard", "Diagnostics", "Problems", "Repair Center", "Security", "Performance", "Hardware", "Storage", "Network", "Cleaner", "Errors", "Battery & Power", "Command Center", "Reports", "Backup & Recovery", "Settings"]


def resource(rel):
    base = getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent)
    return str(Path(base) / rel)


def last_line(text):
    parts = [p.strip() for p in text.replace("\r", "\n").split("\n") if p.strip()]
    return parts[-1][:140] if parts else ""


def human(n):
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} PB"


class Spark(tk.Canvas):
    """Small live line chart (last 60 samples, 0-100 %)."""

    def __init__(self, parent, color_key, app):
        super().__init__(parent, height=72, highlightthickness=0)
        self.app, self.key, self.vals = app, color_key, [0.0] * 60
        self.bind("<Configure>", lambda e: self.redraw())

    def push(self, v):
        self.vals = self.vals[1:] + [v]
        self.redraw()

    def redraw(self):
        p, w, h = self.app.pal, max(self.winfo_width(), 120), 72
        self.configure(bg=p["card"])
        self.delete("all")
        for g in (25, 50, 75):
            y = h - 4 - (h - 8) * g / 100
            self.create_line(0, y, w, y, fill=p["panel"])
        pts = []
        for i, v in enumerate(self.vals):
            pts += [2 + i * (w - 4) / 59, h - 4 - (h - 8) * min(max(v, 0), 100) / 100]
        self.create_line(*pts, fill=p[self.key], width=2)
        self.create_text(w - 6, 10, anchor="e", fill=p["muted"], text=f"{self.vals[-1]:.0f}%", font=("Segoe UI", 9, "bold"))


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.settings = core.settings_store.load()
        self.pal = PALETTES.get(self.settings.get("theme"), PALETTES["dark"])
        self.title(f"{APP_NAME} {VERSION}")
        self.geometry("1320x820")
        self.minsize(1050, 680)
        self.busy, self.cancel = False, threading.Event()
        self.uiq = queue.Queue()
        self.last, self.info, self.session_repairs = None, {}, []
        self.pages, self.nav, self.page_name = {}, {}, ""
        self.gpu_text, self.def_text = "n/a", "Not checked yet"
        self.style = ttk.Style(self)
        self.style.theme_use("clam")
        try:
            self.logo = tk.PhotoImage(file=resource("assets/logo_64.png"))
            self.iconphoto(True, self.logo)
        except Exception:
            self.logo = None
        self._build_shell()
        for name in PAGES:
            f = ttk.Frame(self.content)
            self.pages[name] = f
            getattr(self, "page_" + name.lower().replace(" & ", "_").replace(" ", "_"))(f)
        self.apply_theme()
        self.show("Dashboard")
        for i, n in enumerate(PAGES[:10]):
            self.bind(f"<Control-Key-{(i + 1) % 10}>", lambda e, n=n: self.show(n))
        self.bind("<Escape>", lambda e: self.cancel_op())
        performance.prime()
        self.after(40, self._pump)
        self.after(1000, self.tick)
        self.after(500, self.startup_tasks)

    # ------------------------------------------------------------ shell
    def _build_shell(self):
        self.side = tk.Frame(self, width=210)
        self.side.pack(side="left", fill="y")
        self.side.pack_propagate(False)
        head = tk.Frame(self.side)
        head.pack(fill="x", pady=(14, 10), padx=12)
        if self.logo:
            tk.Label(head, image=self.logo, bd=0).pack(side="left")
        tk.Label(head, text="PC Doctor\nPro", font=("Segoe UI", 13, "bold"), justify="left").pack(side="left", padx=8)
        for n in PAGES:
            b = tk.Button(self.side, text="   " + n, anchor="w", bd=0, relief="flat", font=("Segoe UI", 10), cursor="hand2", command=lambda n=n: self.show(n))
            b.pack(fill="x", padx=8, pady=1, ipady=5)
            self.nav[n] = b
        self.admin_lbl = tk.Label(self.side, text="", font=("Segoe UI", 8), wraplength=190, justify="left")
        self.admin_lbl.pack(side="bottom", fill="x", padx=10, pady=10)
        right = ttk.Frame(self)
        right.pack(side="left", fill="both", expand=True)
        bar = ttk.Frame(right, padding=(10, 6))
        bar.pack(side="bottom", fill="x")
        self.status = ttk.Label(bar, text="Ready", style="Muted.TLabel")
        self.status.pack(side="left", fill="x", expand=True)
        self.progress = ttk.Progressbar(bar, length=260, mode="determinate")
        self.progress.pack(side="left", padx=8)
        self.cancel_btn = ttk.Button(bar, text="Cancel (Esc)", command=self.cancel_op, state="disabled")
        self.cancel_btn.pack(side="left")
        self.content = ttk.Frame(right, padding=14)
        self.content.pack(side="top", fill="both", expand=True)

    def show(self, name):
        for f in self.pages.values():
            f.pack_forget()
        self.pages[name].pack(fill="both", expand=True)
        self.page_name = name
        p = self.pal
        for n, b in self.nav.items():
            b.configure(bg=p["accent"] if n == name else p["panel"], fg="#ffffff" if n == name else p["fg"])
        if name == "Performance":
            self.refresh_perf()
        if name == "Reports":
            self.refresh_reports()

    def apply_theme(self):
        p, s = self.pal, self.style
        s.configure(".", background=p["bg"], foreground=p["fg"], fieldbackground=p["entry"], font=("Segoe UI", 10), bordercolor=p["panel"], lightcolor=p["panel"], darkcolor=p["panel"])
        s.configure("TFrame", background=p["bg"])
        s.configure("Card.TFrame", background=p["card"])
        s.configure("TLabel", background=p["bg"], foreground=p["fg"])
        s.configure("Card.TLabel", background=p["card"], foreground=p["fg"])
        s.configure("CardMuted.TLabel", background=p["card"], foreground=p["muted"], font=("Segoe UI", 9))
        s.configure("CardBig.TLabel", background=p["card"], foreground=p["fg"], font=("Segoe UI", 26, "bold"))
        s.configure("Muted.TLabel", foreground=p["muted"])
        s.configure("H1.TLabel", font=("Segoe UI", 20, "bold"))
        s.configure("TButton", background=p["panel"], foreground=p["fg"], padding=(12, 7), borderwidth=0, focusthickness=2, focuscolor=p["accent"])
        s.map("TButton", background=[("active", p["accent"]), ("disabled", p["panel"])], foreground=[("active", "#ffffff"), ("disabled", p["muted"])])
        s.configure("Accent.TButton", background=p["accent"], foreground="#ffffff")
        s.configure("Treeview", background=p["entry"], foreground=p["fg"], fieldbackground=p["entry"], rowheight=26, borderwidth=0)
        s.map("Treeview", background=[("selected", p["sel"])], foreground=[("selected", p["fg"])])
        s.configure("Treeview.Heading", background=p["panel"], foreground=p["fg"], relief="flat")
        s.configure("TProgressbar", troughcolor=p["panel"], background=p["accent"], borderwidth=0)
        s.configure("TNotebook", background=p["bg"], borderwidth=0)
        s.configure("TNotebook.Tab", background=p["panel"], foreground=p["fg"], padding=(14, 6))
        s.map("TNotebook.Tab", background=[("selected", p["accent"])], foreground=[("selected", "#ffffff")])
        s.configure("TCheckbutton", background=p["bg"], foreground=p["fg"])
        s.configure("TCombobox", fieldbackground=p["entry"], background=p["panel"], foreground=p["fg"], arrowcolor=p["fg"])
        s.configure("TEntry", fieldbackground=p["entry"], foreground=p["fg"])
        s.map("TCombobox", fieldbackground=[("readonly", p["entry"])], foreground=[("readonly", p["fg"])], selectbackground=[("readonly", p["entry"])], selectforeground=[("readonly", p["fg"])], background=[("readonly", p["panel"])])
        self.option_add("*TCombobox*Listbox.background", p["entry"]); self.option_add("*TCombobox*Listbox.foreground", p["fg"])
        self.configure(bg=p["bg"])
        self._recolor(self)
        self.admin_lbl.configure(text="Running as administrator" if is_admin() else "Standard user mode.\nSome scans need administrator rights (Settings).", fg=p["ok"] if is_admin() else p["warn"])
        for n, b in self.nav.items():
            b.configure(bg=p["accent"] if n == self.page_name else p["panel"], fg="#ffffff" if n == self.page_name else p["fg"], activebackground=p["accent"], activeforeground="#ffffff")

    def _recolor(self, w):
        p = self.pal
        for c in w.winfo_children():
            if isinstance(c, tk.Text):
                c.configure(bg=p["entry"], fg=p["fg"], insertbackground=p["fg"], selectbackground=p["sel"], highlightthickness=0, bd=0)
                for tag, key in (("ok", "ok"), ("warn", "warn"), ("bad", "bad"), ("muted", "muted")):
                    c.tag_configure(tag, foreground=p[key])
                c.tag_configure("h", foreground=p["accent"], font=("Segoe UI", 10, "bold"))
            elif isinstance(c, tk.Listbox):
                c.configure(bg=p["entry"], fg=p["fg"], selectbackground=p["sel"], selectforeground=p["fg"], highlightthickness=0, bd=0)
            elif isinstance(c, Spark):
                c.redraw()
            elif isinstance(c, tk.Canvas):
                c.configure(bg=p["card"])
            elif isinstance(c, tk.Frame):
                c.configure(bg=p["panel"] if c is self.side else p["panel"])
            elif isinstance(c, tk.Label):
                c.configure(bg=p["panel"], fg=p["fg"])
            elif isinstance(c, ttk.Treeview):
                for key in ("ok", "warn", "bad", "muted"):
                    c.tag_configure(key, foreground=p[key])
            self._recolor(c)

    # ------------------------------------------------------------ helpers
    def post(self, fn, *args):
        """Thread-safe: worker threads never touch Tk directly; the main thread runs queued calls."""
        self.uiq.put((fn, args))

    def _pump(self):
        try:
            while True:
                fn, args = self.uiq.get_nowait()
                try:
                    fn(*args)
                except Exception:  # noqa
                    log.exception("UI callback failed")
        except queue.Empty:
            pass
        self.after(40, self._pump)

    def set_status(self, msg):
        self.status.configure(text=msg)

    def set_progress(self, pct, msg=None):
        if pct is None:
            self.progress.configure(mode="indeterminate"); self.progress.start(12)
        else:
            self.progress.stop(); self.progress.configure(mode="determinate", value=pct)
        if msg:
            self.set_status(msg)

    def cancel_op(self):
        if self.busy:
            self.cancel.set(); self.set_status("Cancelling...")

    def bg(self, work, done=None, msg="Working...", determinate=False, lock=True):
        """work(cancel, progress, on_output) runs in a thread; done(result) runs on the UI thread."""
        if lock and self.busy:
            messagebox.showinfo("Busy", "Another operation is running. Wait for it to finish or press Cancel.")
            return
        if lock:
            self.busy, self.cancel = True, threading.Event()
            self.cancel_btn.configure(state="normal")
            self.set_progress(0 if determinate else None, msg)
        cancel, tlast = self.cancel, [0.0]

        def prog(pct, m=None):
            self.post(self.set_progress, pct, m)

        def out(text):
            if time.time() - tlast[0] > 0.25:
                tlast[0] = time.time(); self.post(self.set_status, last_line(text))

        def runner():
            try:
                res = work(cancel, prog, out)
            except Exception as e:  # noqa
                log.exception("background task failed"); res = e
            self.post(finish, res)

        def finish(res):
            if lock:
                self.busy = False
                self.progress.stop(); self.progress.configure(mode="determinate", value=0)
                self.cancel_btn.configure(state="disabled")
                self.set_status("Cancelled" if cancel.is_set() else "Ready")
            if isinstance(res, Exception):
                messagebox.showerror("Error", f"{type(res).__name__}: {res}")
            elif done:
                done(res)
        threading.Thread(target=runner, daemon=True).start()

    def text_box(self, parent, height=12):
        fr = ttk.Frame(parent)
        t = tk.Text(fr, wrap="word", height=height, font=("Consolas" if IS_WINDOWS else "Courier", 10), relief="flat")
        sb = ttk.Scrollbar(fr, command=t.yview)
        t.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y"); t.pack(side="left", fill="both", expand=True)
        return fr, t

    def put(self, txt, content, tag=None, clear=False):
        if clear:
            txt.delete("1.0", "end")
        txt.insert("end", content, tag or ())
        txt.see("end")

    def show_results(self, txt, results):
        txt.delete("1.0", "end")
        for r in results:
            self.put(txt, f"[{r.status}] {r.title}\n", STATUS_KEY[r.status] if STATUS_KEY[r.status] != "ok" else "ok")
            self.put(txt, f"   {r.summary}\n")
            if r.recommendation:
                self.put(txt, f"   Recommended: {r.recommendation}\n", "h")
            if r.details:
                self.put(txt, "".join("   " + ln + "\n" for ln in r.details.splitlines()[:40]), "muted")
            self.put(txt, "\n")

    def tree(self, parent, cols, widths, height=8, **kw):
        fr = ttk.Frame(parent)
        t = ttk.Treeview(fr, columns=cols, show="headings", height=height, **kw)
        for c, w in zip(cols, widths):
            t.heading(c, text=c.title()); t.column(c, width=w, anchor="w")
        sb = ttk.Scrollbar(fr, command=t.yview)
        t.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y"); t.pack(side="left", fill="both", expand=True)
        return fr, t

    def header(self, page, title, sub=""):
        ttk.Label(page, text=title, style="H1.TLabel").pack(anchor="w")
        if sub:
            ttk.Label(page, text=sub, style="Muted.TLabel", wraplength=1000, justify="left").pack(anchor="w", pady=(0, 8))

    def toolbar(self, page, buttons):
        bar = ttk.Frame(page)
        bar.pack(fill="x", pady=6)
        for label, fn, *accent in buttons:
            ttk.Button(bar, text=label, command=fn, style="Accent.TButton" if accent else "TButton").pack(side="left", padx=(0, 8), pady=2)
        return bar

    def ensure_admin(self, needed=True):
        if not needed or is_admin() or not IS_WINDOWS:
            return True
        if messagebox.askyesno("Administrator rights needed", "This action needs administrator rights.\n\nRestart PC Doctor Pro as administrator now?"):
            if core.relaunch_as_admin():
                self.destroy()
        return False

    def confirm_risk(self, title, text, risk="Low", rollback=""):
        """Low/Medium: confirmation. Medium also reminds about backup. High: user must type CONFIRM."""
        msg = f"{text}\n\nRisk level: {risk}" + (f"\nRollback: {rollback}" if rollback else "")
        if risk in ("Medium", "High"):
            msg += "\n\nBack up important files before continuing."
        if risk == "High":
            return (simpledialog.askstring(title, msg + "\n\nType CONFIRM to continue:", parent=self) or "").strip() == "CONFIRM"
        return messagebox.askyesno(title, msg + "\n\nContinue?")

    def restore_point_choice(self):
        """Returns True/False (create restore point?) or None to abort."""
        a = messagebox.askyesnocancel("Restore point", "Create a System Restore point first? (recommended)\n\nYes = create it, No = skip, Cancel = stop.")
        return a

    # ------------------------------------------------------------ dashboard
    def card(self, parent, title, r, c, cs=1):
        f = ttk.Frame(parent, style="Card.TFrame", padding=14)
        f.grid(row=r, column=c, columnspan=cs, sticky="nsew", padx=6, pady=6)
        ttk.Label(f, text=title, style="CardMuted.TLabel").pack(anchor="w")
        return f

    def page_dashboard(self, page):
        self.header(page, "Dashboard", "Live values come from your PC. Health scores are calculated only from real scan results.")
        g = ttk.Frame(page)
        g.pack(fill="both", expand=True)
        for i in range(3):
            g.columnconfigure(i, weight=1, uniform="c")
        h = self.card(g, "PC HEALTH SCORE", 0, 0)
        self.score_lbl = ttk.Label(h, text="--", style="CardBig.TLabel"); self.score_lbl.pack(anchor="w")
        self.score_sub = ttk.Label(h, text="No scan yet - run a Quick Scan.", style="Card.TLabel", wraplength=300, justify="left"); self.score_sub.pack(anchor="w")
        self.prob_lbl = ttk.Label(h, text="", style="Card.TLabel", wraplength=300, justify="left"); self.prob_lbl.pack(anchor="w", pady=(6, 0))
        c = self.card(g, "CPU", 0, 1)
        self.cpu_lbl = ttk.Label(c, text="--", style="Card.TLabel"); self.cpu_lbl.pack(anchor="w")
        self.cpu_spark = Spark(c, "accent", self); self.cpu_spark.pack(fill="x", pady=4)
        r = self.card(g, "MEMORY (RAM)", 0, 2)
        self.ram_lbl = ttk.Label(r, text="--", style="Card.TLabel"); self.ram_lbl.pack(anchor="w")
        self.ram_spark = Spark(r, "ok", self); self.ram_spark.pack(fill="x", pady=4)
        s = self.card(g, "STORAGE", 1, 0)
        self.disk_lbl = ttk.Label(s, text="--", style="Card.TLabel", justify="left"); self.disk_lbl.pack(anchor="w")
        gp = self.card(g, "GPU", 1, 1)
        self.gpu_lbl = ttk.Label(gp, text="--", style="Card.TLabel", justify="left", wraplength=300); self.gpu_lbl.pack(anchor="w")
        sc = self.card(g, "SECURITY", 1, 2)
        self.sec_lbl = ttk.Label(sc, text="--", style="Card.TLabel", justify="left", wraplength=300); self.sec_lbl.pack(anchor="w")
        b = self.card(g, "BATTERY AND TEMPERATURES", 2, 0)
        self.bat_lbl = ttk.Label(b, text="--", style="Card.TLabel", justify="left", wraplength=300); self.bat_lbl.pack(anchor="w")
        i = self.card(g, "THIS COMPUTER", 2, 1, 2)
        self.sys_lbl = ttk.Label(i, text="Reading system information...", style="Card.TLabel", justify="left", wraplength=700); self.sys_lbl.pack(anchor="w")
        bar = ttk.Frame(page)
        bar.pack(fill="x", pady=(6, 0))
        for label, fn, acc in (("Scan All", lambda: self.start_scan("full"), True), ("Quick Scan", lambda: self.start_scan("quick"), True), ("Problems", lambda: self.show("Problems"), True), ("Repair Center", lambda: self.show("Repair Center"), False),
                               ("Security Center", lambda: self.show("Security"), False), ("Performance Center", lambda: self.show("Performance"), False)):
            ttk.Button(bar, text=label, command=fn, style="Accent.TButton" if acc else "TButton").pack(side="left", padx=(0, 8))

    def tick(self):
        if psutil:
            cpu = psutil.cpu_percent(None); vm = psutil.virtual_memory()
            self.cpu_lbl.configure(text=f"{cpu:.0f}%  |  {self.info.get('cores', '?')} cores / {self.info.get('threads', '?')} threads")
            self.cpu_spark.push(cpu)
            self.ram_lbl.configure(text=f"{human(vm.used)} of {human(vm.total)} ({vm.percent:.0f}%)")
            self.ram_spark.push(vm.percent)
            lines = []
            for p in psutil.disk_partitions(all=False):
                if "cdrom" in p.opts or not p.fstype:
                    continue
                try:
                    u = psutil.disk_usage(p.mountpoint)
                    lines.append(f"{p.mountpoint}  {human(u.free)} free of {human(u.total)}")
                except OSError:
                    pass
            self.disk_lbl.configure(text="\n".join(lines[:6]) or "n/a")
            b = psutil.sensors_battery()
            temps = "CPU/GPU temperature: shown only when the hardware exposes it (not supported on most PCs without vendor tools)."
            self.bat_lbl.configure(text=(f"Battery {b.percent:.0f}% ({'charging' if b.power_plugged else 'on battery'})\n" if b else "No battery detected\n") + temps)
        if int(time.time()) % 5 == 0:
            threading.Thread(target=self.gpu_poll, daemon=True).start()
        self.gpu_lbl.configure(text=self.gpu_text)
        if self.page_name == "Performance":
            self.refresh_perf()
        self.after(1000, self.tick)

    def gpu_poll(self):
        names = ", ".join(g.get("Name", "?") for g in self.info.get("gpus", [])) or "Graphics adapter not detected yet"
        usage = temp = None
        import shutil
        if shutil.which("nvidia-smi"):
            r = core.run(["nvidia-smi", "--query-gpu=temperature.gpu,utilization.gpu", "--format=csv,noheader,nounits"], timeout=10)
            if r.ok and "," in r.out:
                temp, usage = [x.strip() for x in r.out.splitlines()[0].split(",")[:2]]
        elif IS_WINDOWS:
            r = core.ps(r"""(Get-Counter '\GPU Engine(*engtype_3D*)\Utilization Percentage' -ErrorAction SilentlyContinue).CounterSamples | Measure-Object CookedValue -Sum | Select-Object -ExpandProperty Sum""", timeout=20)
            try:
                usage = f"{min(float(r.out.strip()), 100):.0f}"
            except ValueError:
                pass
        self.gpu_text = f"{names}\nUsage: {usage + '%' if usage else 'not available'}\nTemperature: {temp + ' C' if temp else 'not supported / not exposed'}"

    def startup_tasks(self):
        self.admin_lbl.configure(text=self.admin_lbl.cget("text"))

        def work(c, p, o):
            info = dg.gather_system_info(c)
            d = dg.check_defender(c) if IS_WINDOWS else None
            f = dg.check_firewall(c) if IS_WINDOWS else None
            return info, d, f
        self.bg(work, self.startup_done, lock=False)
        hist = core.scan_history.load()
        unseen = [h for h in hist if h.get("scheduled") and not h.get("seen")]
        if unseen and self.settings.get("notifications"):
            h = unseen[-1]
            bad = sum(1 for r in h["results"] if r["status"] in (WARN, FAIL))
            messagebox.showinfo("Scheduled scan", f"A scheduled scan on {h['when']} found {bad} item(s) needing attention.\nOpen Reports to read it.")
            for x in unseen:
                x["seen"] = True
            core.scan_history.save(hist)

    def startup_done(self, res):
        if isinstance(res, Exception):
            return
        self.info, d, f = res
        i = self.info
        self.sys_lbl.configure(text=(f"{i.get('manufacturer', '')} {i.get('model', '')}\n{i.get('os')} {i.get('display_version', '')}  build {i.get('build')}  ({i.get('arch')})\n"
                                     f"CPU: {i.get('cpu')}\nRAM: {i.get('ram_gb')} GB   Graphics: {', '.join(g.get('Name', '') for g in i.get('gpus', [])) or 'n/a'}\n"
                                     f"Drives: {'; '.join((d_.get('Name') or '') + ' (' + (d_.get('Media') or '?') + ')' for d_ in i.get('disks', [])) or 'n/a'}\nUptime: {i.get('uptime_hours')} h   BIOS: {i.get('bios') or 'n/a'}").strip())
        if d:
            self.sec_lbl.configure(text=f"Defender: {d.status} - {d.summary}\nFirewall: {f.status if f else 'n/a'} - {f.summary if f else ''}")
        else:
            self.sec_lbl.configure(text="Security status is available on Windows only.")

    # ------------------------------------------------------------ diagnostics (scan all)
    def page_diagnostics(self, page):
        self.header(page, "Diagnostics", "Scan All runs 10 stages. Integrity scans use read-only modes (sfc /verifyonly, DISM CheckHealth) so nothing is changed during a scan.")
        self.toolbar(page, [("Scan All", lambda: self.start_scan("full"), 1), ("Quick Scan", lambda: self.start_scan("quick"), 1), ("Deep Scan (adds DISM ScanHealth)", lambda: self.start_scan("deep")), ("Export report...", lambda: self.show("Reports"))])
        pw = ttk.PanedWindow(page, orient="vertical")
        pw.pack(fill="both", expand=True)
        fr, self.scan_tree = self.tree(pw, ("status", "check", "summary"), (135, 260, 740), height=10)
        for k in ("ok", "warn", "bad", "muted"):
            self.scan_tree.tag_configure(k, foreground=self.pal[k])
        self.scan_tree.bind("<<TreeviewSelect>>", self.scan_select)
        pw.add(fr, weight=3)
        fr2, self.scan_detail = self.text_box(pw, 10)
        pw.add(fr2, weight=2)

    def start_scan(self, mode):
        if self.busy:
            return messagebox.showinfo("Busy", "A scan or repair is already running.")
        if mode in ("full", "deep") and IS_WINDOWS and not is_admin():
            a = messagebox.askyesnocancel("Administrator recommended", "Integrity, CHKDSK and component-store checks need administrator rights.\n\nYes = restart as administrator\nNo = continue (those checks will be marked unsupported)\nCancel = stop")
            if a is None:
                return
            if a:
                return self.ensure_admin() and None
        if mode in ("full", "deep") and not messagebox.askyesno("Scan", "This scan can take 10-60 minutes (system file, file system and component store checks). It only reads - nothing is repaired without your approval. You can cancel at any time.\n\nStart?"):
            return
        self.show("Diagnostics")
        core.audit("scan_started", mode=mode)
        self.bg(lambda c, p, o: dg.run_scan(mode, c, p, o), self.scan_done, "Starting scan...", determinate=True)

    def scan_done(self, rep):
        self.last = rep
        rep["scheduled"] = False
        probs = problems.build_problems(rep["results"])
        rep["problems"] = [x.to_dict() for x in probs]
        hist = core.scan_history.load(); hist.append(rep); core.scan_history.save(hist[-int(self.settings.get("keep_history", 50)):])
        core.audit("scan_finished", mode=rep.get("mode"), score=rep.get("score"), problems=len(probs), cancelled=rep.get("cancelled"))
        self.fill_scan(rep)
        self.set_problems(probs)
        sc = rep["score"]
        self.score_lbl.configure(text="--" if sc is None else f"{sc}")
        measured = len([r for r in rep["results"] if r["status"] in (PASS, WARN, FAIL)])
        note = "" if rep["complete"] else "  Incomplete: some checks did not run or had limited data, so 100% is never shown."
        self.score_sub.configure(text=(f"{rep['label']} - from {measured} measured checks.{note}" if sc is not None else f"No score: only {measured} real check(s) completed (at least 5 are needed). {note}"))
        if probs and not rep.get("cancelled"):
            crit = sum(1 for x in probs if x.severity == "Critical")
            if messagebox.askyesno("Scan finished", f"{len(probs)} problem(s) found" + (f", {crit} critical" if crit else "") + ".\n\nReview them now? Nothing will be repaired unless you approve each repair."):
                self.show("Problems")

    def fill_scan(self, rep):
        self.scan_tree.delete(*self.scan_tree.get_children())
        for i, r in enumerate(sorted(rep["results"], key=lambda r: reports.ORDER.get(r["status"], 9))):
            self.scan_tree.insert("", "end", iid=str(i), values=(r["status"], r["title"], r["summary"]), tags=(STATUS_KEY[r["status"]],))
        self._sorted = sorted(rep["results"], key=lambda r: reports.ORDER.get(r["status"], 9))

    def scan_select(self, _):
        sel = self.scan_tree.selection()
        if not sel or not self.last:
            return
        r = self._sorted[int(sel[0])]
        t = self.scan_detail
        t.delete("1.0", "end")
        self.put(t, f"{r['title']}  [{r['status']}]\n", "h")
        self.put(t, f"{r['summary']}\n\n")
        for f in repair.diagnose([r]):
            self.put(t, f"Detected issue : {f.detected}\nPossible causes: {', '.join(f.possible_causes) or 'n/a'}\nCause confirmed: {'yes' if f.confirmed else 'no - possible only'}\nRecommended    : {f.action}\n\n")
        if r.get("recommendation") and not repair.diagnose([r]):
            self.put(t, f"Recommended: {r['recommendation']}\n\n")
        self.put(t, r.get("details") or "", "muted")

    # ------------------------------------------------------------ repair center
    def page_repair_center(self, page):
        self.header(page, "Repair Center", "Pick the problem, run the relevant diagnostics, then apply the safest repair. Every repair asks permission and is verified afterwards.")
        top = ttk.Frame(page)
        top.pack(fill="both", expand=True)
        left = ttk.Frame(top)
        left.pack(side="left", fill="y", padx=(0, 10))
        self.cat_list = tk.Listbox(left, width=30, height=18, activestyle="none", exportselection=False, relief="flat", font=("Segoe UI", 10))
        for i, c in enumerate(repair.CATEGORIES):
            self.cat_list.insert("end", f"{i + 1}. {c[1]}")
        self.cat_list.pack(fill="y", expand=True)
        self.cat_list.bind("<<ListboxSelect>>", self.cat_select)
        right = ttk.Frame(top)
        right.pack(side="left", fill="both", expand=True)
        self.cat_title = ttk.Label(right, text="Choose a problem on the left", style="H1.TLabel"); self.cat_title.pack(anchor="w")
        row = ttk.Frame(right); row.pack(fill="x", pady=4)
        ttk.Label(row, text="What is happening?").pack(side="left")
        self.symptom = ttk.Combobox(row, state="readonly", width=55); self.symptom.pack(side="left", padx=8)
        ttk.Button(row, text="Run diagnostics", style="Accent.TButton", command=self.rc_diagnose).pack(side="left")
        fr, self.find_tree = self.tree(right, ("detected", "possible cause", "confirmed", "recommended action", "status"), (260, 200, 80, 330, 120), height=7)
        fr.pack(fill="both", expand=True)
        self.findings, self.rc_plans, self.rc_cat = [], {}, None
        bar = ttk.Frame(right); bar.pack(fill="x", pady=4)
        ttk.Button(bar, text="Apply selected repair", style="Accent.TButton", command=self.rc_apply).pack(side="left", padx=(0, 8))
        ttk.Button(bar, text="Use Windows ISO as DISM source...", command=self.rc_iso).pack(side="left", padx=(0, 8))
        ttk.Button(bar, text="Restore points", command=self.rc_restore).pack(side="left", padx=(0, 8))
        ttk.Button(bar, text="Repair history", command=self.rc_history).pack(side="left", padx=(0, 8))
        ttk.Button(bar, text="System Restore", command=lambda: self.launch("rstrui")).pack(side="left", padx=(0, 8))
        fr2, self.rc_out = self.text_box(right, 9)
        fr2.pack(fill="both", expand=True)

    def launch(self, key):
        try:
            core.launch(key)
        except Exception as e:  # noqa
            messagebox.showinfo("Not available", str(e))

    def cat_select(self, _):
        i = self.cat_list.curselection()
        if not i:
            return
        self.rc_cat = repair.CATEGORIES[i[0]]
        self.cat_title.configure(text=self.rc_cat[1])
        self.symptom.configure(values=self.rc_cat[2]); self.symptom.current(0)
        self.rc_out.delete("1.0", "end")
        self.put(self.rc_out, f"Checks that will run: {', '.join(self.rc_cat[3])}\n", "muted")
        if self.rc_cat[5]:
            self.put(self.rc_out, f"\nGuidance: {self.rc_cat[5]}\n")

    def rc_diagnose(self):
        if not self.rc_cat:
            return messagebox.showinfo("Choose a problem", "Select a problem category first.")
        cat = self.rc_cat

        def work(c, p, o):
            res = []
            for n, cid in enumerate(cat[3]):
                if c.is_set():
                    break
                p(int(n / len(cat[3]) * 100), f"Running check: {cid}")
                try:
                    r = repair.CHECKS[cid](c, o)
                except Exception as e:  # noqa
                    r = dg.unsupported(cid, cid, f"Check could not complete: {e}")
                res += r if isinstance(r, list) else [r]
            return res
        self.bg(work, lambda res: self.rc_show(cat, res), "Running diagnostics...", determinate=True)

    def rc_show(self, cat, results):
        self.find_tree.delete(*self.find_tree.get_children())
        probs = problems.build_problems(results)
        plans = repair.get_plans()
        rows = [(f"[{x.severity}] {x.title}: {x.summary}"[:90], ", ".join(x.causes) or "-", "yes" if x.confirmed else "possible", x.action, x.status or x.state, x) for x in probs]
        for pid in cat[4]:
            if pid in plans and not any(pid in x.alternatives for x in probs):
                pr = problems.Problem(f"optional:{pid}", "", "", plans[pid].title, "optional repair", plans[pid].why, [], False, "Low", plans[pid].title, [pid])
                rows.append(("(optional repair)", "-", "-", plans[pid].title, "Optional", pr))
        self.rc_rows = rows
        self.set_problems(probs, merge=True)
        for i, r in enumerate(rows):
            self.find_tree.insert("", "end", iid=str(i), values=r[:5])
        t = self.rc_out
        t.delete("1.0", "end")
        for r in results:
            self.put(t, f"[{r.status}] {r.title}: {r.summary}\n", STATUS_KEY[r.status])
        self.put(t, "\n" + (f"{len(probs)} problem(s) detected. Select one and choose 'Apply selected repair' - you will see the exact command and approve it first." if probs else "No problems detected by these checks. Unsupported/skipped checks (if any) mean the result is not conclusive.") + "\n")
        if cat[5]:
            self.put(t, f"\nGuidance: {cat[5]}\n", "h")
        if rows:
            self.find_tree.selection_set("0")

    def rc_selected(self):
        sel = self.find_tree.selection()
        if not sel:
            messagebox.showinfo("Select a row", "Select a problem in the table first.")
            return None
        return self.rc_rows[int(sel[0])][5]

    def rc_apply(self):
        pr = self.rc_selected()
        if pr:
            self.repair_problem(pr)

    def rc_iso(self):
        if not IS_WINDOWS:
            return messagebox.showinfo("Windows only", "DISM repair sources are available on Windows only.")
        sel = self.find_tree.selection()
        pr = self.rc_rows[int(sel[0])][5] if sel else problems.Problem("manual:dism_source", "", "", "Repair Windows image", "", "Repair Windows using installation media.", [], False, "Medium", "", ["dism_source"])
        self.pick_iso_then_repair(pr)

    def pick_iso_then_repair(self, problem):
        path = filedialog.askopenfilename(title="Choose a Windows installation ISO (same edition and version as this PC)", filetypes=[("ISO image", "*.iso")])
        if not path:
            return

        def done(res):
            self.put(self.rc_out, f"\nISO check: {res['message']}\n", "ok" if res["ok"] else "bad")
            if not res["ok"]:
                return messagebox.showwarning("ISO not suitable", res["message"])
            self.repair_problem(problem, repair.plan_with_source(res["source_args"]))
            repair.dismount(path)
        self.bg(lambda c, p, o: repair.find_iso_source(path), done, "Checking whether the ISO matches this PC...")

    def rc_restore(self):
        def done(rows):
            self.put(self.rc_out, "\nRestore points:\n" + ("\n".join(f"  #{r.get('SequenceNumber')}  {r.get('Time')}  {r.get('Description')}" for r in rows) if rows else "  none found (or administrator rights / System Protection needed)") + "\n", "h")
            if messagebox.askyesno("Restore point", "Create a new restore point now?"):
                self.bg(lambda c, p, o: repair.create_restore_point(), lambda r: messagebox.showinfo("Restore point", "Created." if r[0] else r[1]), "Creating restore point...")
        self.bg(lambda c, p, o: repair.list_restore_points(), done, "Reading restore points...")

    def rc_history(self):
        h = core.repair_history.load()
        self.put(self.rc_out, "\nRepair history:\n" + ("\n".join(f"  {r['started']}  {r['title']}  ->  {r['outcome']}" for r in h[-20:]) or "  none yet") + "\n", "h")

    # ------------------------------------------------------------ generic output pages
    def lib(self, name):
        return next(c for c in commands.LIB if c["name"] == name)

    def run_lib(self, txt, name):
        """Run a Command Center entry with the same safety gates the Command Center uses."""
        c = self.lib(name)
        if not self.gate_command(c):
            return
        if c["kind"] == "launch":
            return self.launch(c["cmd"])
        self.put(txt, f"\n> {name}\n", "h")

        def done(r):
            self.put(txt, (r.out.strip() or "(no output)") + ("\n(cancelled)" if r.cancelled else "") + (f"\n(exit code {r.rc})" if r.rc not in (0, None) else "") + "\n")
        def done2(r):
            done(r)
            self.analyze_command(txt, c, r)
        self.bg(lambda cn, p, o: commands.run_command(c, cn, o), done2, f"Running {name}...")

    def gate_command(self, c):
        if not IS_WINDOWS:
            messagebox.showinfo("Windows only", "This tool is available on Windows only.")
            return False
        if not self.ensure_admin(c["admin"]):
            return False
        if c["risk"] != "Low" and not self.confirm_risk(c["name"], c["desc"], c["risk"]):
            return False
        return True

    def run_args(self, txt, args, label):
        if not IS_WINDOWS:
            return messagebox.showinfo("Windows only", "This tool is available on Windows only.")
        self.put(txt, f"\n> {label}\n", "h")
        self.bg(lambda c, p, o: core.run(args, 600, c, o), lambda r: self.put(txt, (r.out.strip() or "(no output)") + "\n"), f"Running {label}...")

    def run_check(self, txt, fn, label):
        self.bg(lambda c, p, o: [x for r in [fn(c)] for x in (r if isinstance(r, list) else [r])], lambda rs: self.show_results(txt, rs), label)

    def run_ps(self, txt, script, label, env=None, admin=False, risk="Low", desc=""):
        if not IS_WINDOWS:
            return messagebox.showinfo("Windows only", "This tool is available on Windows only.")
        if not self.ensure_admin(admin) or (risk != "Low" and not self.confirm_risk(label, desc, risk)):
            return
        self.put(txt, f"\n> {label}\n", "h")
        self.bg(lambda c, p, o: core.ps(script, 7200, c, env, o), lambda r: self.put(txt, (r.out.strip() or "Completed (no output).") + ("\n(cancelled - Windows may finish the task in the background)" if r.cancelled else "") + "\n"), f"{label}...")

    def simple_page(self, page, title, sub, buttons):
        self.header(page, title, sub)
        self._holder = ttk.Frame(page)
        self._holder.pack(fill="x")
        if buttons:
            self.toolbar(self._holder, buttons)
        fr, t = self.text_box(page, 20)
        fr.pack(fill="both", expand=True)
        return t

    # ------------------------------------------------------------ security
    def page_security(self, page):
        t = self.simple_page(page, "Security Center", "Uses Microsoft Defender. PC Doctor Pro never disables protection and never deletes suspicious files by itself - Defender applies its own configured actions, and you review threats in Windows Security.", [])
        self.sec_txt = t
        self.toolbar(self._holder, [("Protection status", lambda: self.run_check(t, dg.check_defender, "Reading Defender status...")),
                            ("Update definitions (internet)", lambda: self.run_lib(t, "Update definitions")),
                            ("Quick scan", lambda: self.run_lib(t, "Quick scan")), ("Full scan", lambda: self.run_lib(t, "Full scan")),
                            ("Custom folder scan", self.custom_scan), ("Offline scan (restarts PC)", lambda: self.run_lib(t, "Offline scan (Start-MpWDOScan)"))])
        self.toolbar(self._holder, [("Threat history", lambda: self.run_lib(t, "Threats")), ("Detections", lambda: self.run_lib(t, "Threat detections")),
                            ("Review startup, tasks & connections", lambda: self.run_check(t, dg.check_startup_security, "Reviewing startup items, scheduled tasks and connections...")),
                            ("Firewall status", lambda: self.run_check(t, dg.check_firewall, "Reading firewall status...")),
                            ("Protection history / quarantine", lambda: self.launch("protection_history")), ("Windows Security", lambda: self.launch("security"))])

    def custom_scan(self):
        folder = filedialog.askdirectory(title="Folder to scan with Microsoft Defender")
        if folder:
            self.run_ps(self.sec_txt, "Start-MpScan -ScanType CustomScan -ScanPath $env:PCD_PATH", f"Custom scan: {folder}", env={"PCD_PATH": folder})

    # ------------------------------------------------------------ hardware (CPU / RAM / GPU / drivers)
    def page_hardware(self, page):
        t = self.simple_page(page, "CPU, RAM, GPU and Drivers", "Memory tests are never reported as passed until Windows has recorded a real result. Drivers are never installed automatically - use the PC maker's official site (for HP: support.hp.com / HP Support Assistant).", [])
        self.toolbar(self._holder, [("CPU and RAM check", lambda: self.run_check(t, lambda c: dg.check_cpu_ram(dg.gather_system_info(c), c), "Checking CPU and RAM...")),
                            ("Memory modules", lambda: self.run_lib(t, "Physical memory modules")), ("Memory test result", lambda: self.run_check(t, lambda c: dg.check_ram_test(), "Reading memory test result...")),
                            ("Run Windows Memory Diagnostic", lambda: self.run_lib(t, "Windows Memory Diagnostic")), ("Processor info", lambda: self.run_lib(t, "Processor information"))])
        self.toolbar(self._holder, [("Graphics and driver details", lambda: self.run_lib(t, "Video controllers")), ("Driver errors", lambda: self.run_check(t, lambda c: dg.check_devices(cancel=c), "Looking for device errors...")),
                            ("Driver list", lambda: self.run_lib(t, "Driver query (verbose)")), ("Driver store", lambda: self.run_lib(t, "Driver store (pnputil)")),
                            ("Device Manager", lambda: self.launch("devmgmt")), ("DirectX Diagnostic", lambda: self.launch("dxdiag"))])
        self.toolbar(self._holder, [("Driver guidance", lambda: self.put(t, DRIVER_GUIDE, "h", clear=True))])

    # ------------------------------------------------------------ storage
    def page_storage(self, page):
        t = self.simple_page(page, "Storage Health", "Windows reporting 'Healthy' does not prove a drive is fine, so reliability counters and SMART prediction are shown when available. PC Doctor Pro never formats, repartitions or erases a disk.", [])
        self.toolbar(self._holder, [("Analyze drives", lambda: self.run_check(t, lambda c: [dg.check_storage(c), dg.check_volumes()], "Analysing drives..."), 1),
                            ("File system scan (CHKDSK /scan)", lambda: self.run_lib(t, "CHKDSK online scan (C:)")), ("Dirty-volume check", lambda: self.run_lib(t, "Volume dirty flag")),
                            ("Physical disks", lambda: self.run_lib(t, "Get-PhysicalDisk")), ("Volumes", lambda: self.run_lib(t, "Get-Volume")), ("Disk Cleanup", lambda: self.launch("cleanmgr"))])

    # ------------------------------------------------------------ network
    def page_network(self, page):
        t = self.simple_page(page, "Network Diagnostics", "Ping, DNS and traceroute tests need an internet connection. Repair steps that reset network settings ask for confirmation first.", [])
        self.toolbar(self._holder, [("Connectivity test (internet)", lambda: self.run_check(t, dg.check_network, "Testing connection..."), 1), ("IP configuration", lambda: self.run_lib(t, "IP configuration")),
                            ("Wi-Fi status", lambda: self.run_args(t, ["netsh.exe", "wlan", "show", "interfaces"], "Wi-Fi status")), ("Ping 8.8.8.8", lambda: self.run_lib(t, "Ping 8.8.8.8")),
                            ("DNS test", lambda: self.run_lib(t, "nslookup google.com")), ("Trace route", lambda: self.run_lib(t, "tracert google.com"))])
        self.toolbar(self._holder, [("Flush DNS", lambda: self.run_lib(t, "Flush DNS cache")), ("Network Repair Wizard", self.net_wizard, 1)])
        self.net_txt = t

    def net_wizard(self):
        if not messagebox.askyesno("Network Repair Wizard", "The wizard tries safe steps first and tests after each one:\n1. Flush DNS\n2. Renew IP address\n3. Reset Winsock/TCP-IP (only if you confirm; custom network settings may be lost)\n\nStart?"):
            return
        self.wiz(0)

    def wiz(self, i):
        order = ["net_basic", "net_renew", "net_reset"]
        if i >= len(order):
            return self.put(self.net_txt, "\nWizard finished: the problem could not be fixed automatically. Restart the router/modem and check with your ISP.\n", "warn")
        plan = repair.get_plans()[order[i]]
        if not self.ensure_admin(plan.admin) or not self.confirm_risk(f"Step {i + 1}: {plan.title}", plan.why, plan.risk, plan.rollback):
            return
        self.put(self.net_txt, f"\n--- Step {i + 1}: {plan.title} ---\n", "h")

        def done(rec):
            self.put(self.net_txt, f"Result: {rec['outcome']}\n", "ok" if rec["status"] == FIXED else "warn")
            self.session_repairs.append(rec)
            if rec["status"] == FIXED:
                self.put(self.net_txt, "Network is working again.\n", "ok")
            elif rec["status"] == NEEDS_RESTART:
                messagebox.showinfo("Restart required", "Restart Windows, then run the connectivity test again.")
            else:
                self.wiz(i + 1)
        self.bg(lambda c, p, o: repair.execute_plan(plan, c, p, o, confirmed=True), done, plan.title, determinate=True)

    # ------------------------------------------------------------ errors
    def page_errors(self, page):
        t = self.simple_page(page, "Error Center", "Reads the last 14 days of Critical/Error events. A single warning rarely needs repair - look for repeating errors and the serious types highlighted below.", [])
        self.toolbar(self._holder, [("Analyze Windows errors", lambda: self.run_check(t, dg.check_events, "Reading event logs..."), 1), ("Event Viewer", lambda: self.launch("eventvwr")),
                            ("Reliability Monitor", lambda: self.launch("reliability")), ("System log (last 100)", lambda: self.run_lib(t, "Last 100 System events")),
                            ("Application log (last 100)", lambda: self.run_lib(t, "Last 100 Application events")), ("Installed updates", lambda: self.run_lib(t, "Installed Windows updates"))])

    # ------------------------------------------------------------ battery
    def page_battery_power(self, page):
        t = self.simple_page(page, "Battery and Power", "BIOS power settings are never modified. For the maker's own battery test on HP computers, use HP PC Hardware Diagnostics (on most HP PCs press F2 while starting).", [])
        self.toolbar(self._holder, [("Battery check", lambda: self.run_check(t, dg.check_battery, "Reading battery data..."), 1), ("Battery report", self.battery_report), ("Energy report (60 s)", lambda: self.run_lib(t, "Energy report (60 s)")),
                            ("Sleep states", lambda: self.run_lib(t, "Sleep states")), ("Power plans", lambda: self.run_args(t, ["powercfg.exe", "/list"], "Power plans"))])

    def battery_report(self):
        c = self.lib("Battery report")
        if self.gate_command(c):
            self.bg(lambda cn, p, o: commands.run_command(c, cn, o), lambda r: (os.startfile(c["cmd"][3]) if r.ok and IS_WINDOWS else messagebox.showinfo("Battery report", r.out.strip() or "Could not create the report.")), "Creating battery report...")

    # ------------------------------------------------------------ performance
    def page_performance(self, page):
        self.header(page, "Performance Center", "Live process list and startup manager. Critical Windows processes, security services and HP hardware services are protected and cannot be ended or disabled here. No FPS or speed-up is promised.")
        self.toolbar(page, [("Task Manager", lambda: self.launch("taskmgr")), ("Resource Monitor", lambda: self.launch("resmon")), ("Performance Monitor", lambda: self.launch("perfmon")),
                            ("Sort by memory/CPU", self.perf_sort), ("End selected task", self.perf_end, 1)])
        self.perf_key, self.perf_n, self.perf_warn = "cpu", 0, ttk.Label(page, text="", style="Muted.TLabel")
        self.perf_warn.pack(anchor="w")
        fr, self.proc_tree = self.tree(page, ("name", "pid", "cpu %", "memory MB"), (320, 80, 90, 110), height=11)
        fr.pack(fill="both", expand=True)
        ttk.Label(page, text="Startup applications (registry Run entries)", style="H1.TLabel", font=("Segoe UI", 13, "bold")).pack(anchor="w", pady=(8, 0))
        self.toolbar(page, [("Reload", self.refresh_startup), ("Disable selected", lambda: self.startup_toggle(False), 1), ("Enable selected", lambda: self.startup_toggle(True)), ("Startup apps settings", lambda: self.launch("startup_apps"))])
        fr2, self.start_tree = self.tree(page, ("name", "scope", "status", "command"), (200, 120, 90, 600), height=6)
        fr2.pack(fill="both", expand=True)
        self.startups = []

    def perf_sort(self):
        self.perf_key = "mem" if self.perf_key == "cpu" else "cpu"

    def refresh_perf(self):
        if not self.startups and IS_WINDOWS and not getattr(self, "_start_loaded", False):
            self._start_loaded = True
            self.refresh_startup()
        self.perf_n = (self.perf_n + 1) % 3
        if self.perf_n:
            return
        sel = self.proc_tree.selection()
        rows = performance.top_processes(30, self.perf_key)
        self.proc_tree.delete(*self.proc_tree.get_children())
        for r in rows:
            self.proc_tree.insert("", "end", iid=str(r["pid"]), values=(r["name"], r["pid"], f"{r['cpu']:.1f}", f"{r['mem']:.0f}"))
        for s in sel:
            if self.proc_tree.exists(s):
                self.proc_tree.selection_set(s)
        heavy = [r["name"] for r in rows if r["cpu"] > 50 or r["mem"] > 1500]
        self.perf_warn.configure(text=("High resource use: " + ", ".join(heavy[:5]) + ". Investigate before ending anything.") if heavy else "No process is using unusual CPU or memory.")

    def perf_end(self):
        sel = self.proc_tree.selection()
        if not sel:
            return messagebox.showinfo("Select a process", "Select a process first.")
        pid = int(sel[0])
        why = performance.process_protection(pid)
        if why:
            return messagebox.showwarning("Protected", why)
        name = self.proc_tree.item(sel[0], "values")[0]
        if messagebox.askyesno("End task", f"End '{name}' (PID {pid})?\nUnsaved data in that program will be lost."):
            try:
                performance.end_process(pid)
            except Exception as e:  # noqa
                messagebox.showerror("Could not end task", str(e))

    def refresh_startup(self):
        self.startups = performance.list_startup()
        self.start_tree.delete(*self.start_tree.get_children())
        for i, s in enumerate(self.startups):
            self.start_tree.insert("", "end", iid=str(i), values=(s["name"], s["scope"], ("Enabled" if s["enabled"] else "Disabled") + (" (protected)" if s["protected"] else ""), s["command"]))

    def startup_toggle(self, enable):
        sel = self.start_tree.selection()
        if not sel:
            return messagebox.showinfo("Select an item", "Select a startup entry first.")
        s = self.startups[int(sel[0])]
        if s["protected"]:
            return messagebox.showwarning("Protected", "Security and HP hardware startup items cannot be changed here.")
        if not messagebox.askyesno("Confirm", f"{'Enable' if enable else 'Disable'} '{s['name']}' at startup?\nThis uses Windows' own StartupApproved setting (the same as Task Manager). Nothing is deleted and you can undo it."):
            return
        try:
            performance.set_startup_enabled(s, enable)
        except PermissionError as e:
            return messagebox.showwarning("Not allowed", str(e))
        self.refresh_startup()

    # ------------------------------------------------------------ cleaner
    def page_cleaner(self, page):
        self.header(page, "Cleaner and Storage Optimizer", "You always see the files and the space first, and nothing is deleted without confirmation. Documents, Downloads, game saves, browser passwords, user profiles and Windows files are never touched.")
        nb = ttk.Notebook(page)
        nb.pack(fill="both", expand=True)
        a, b, c = ttk.Frame(nb, padding=8), ttk.Frame(nb, padding=8), ttk.Frame(nb, padding=8)
        nb.add(a, text="Temporary files and caches"); nb.add(b, text="Large file finder"); nb.add(c, text="Duplicate file finder")
        self.toolbar(a, [("Scan", self.cl_scan, 1), ("Preview selected", self.cl_preview), ("Show all files (up to 2,000)", self.cl_listall), ("Clean selected", self.cl_clean, 1), ("Component cleanup (DISM)", lambda: self.run_lib(self.cl_txt, "Component cleanup")),
                         ("Disk Cleanup", lambda: self.launch("cleanmgr")), ("Storage Sense", lambda: self.launch("storagesense"))])
        self.cl_trash = tk.BooleanVar(value=bool(cleaner.send2trash) and self.settings.get("use_recycle_bin_for_cleaning", True))
        ttk.Checkbutton(a, text="Move cleaned files to the Recycle Bin so they can be recovered (recommended; needs the send2trash package; slower)", variable=self.cl_trash).pack(anchor="w")
        self.toolbar(a, [("Open %temp%", lambda: core.open_folder(os.environ.get("TEMP", ""))), ("Open Windows temp", lambda: core.open_folder(os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "Temp"))),
                         ("View Prefetch (view only)", lambda: core.open_folder(os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "Prefetch")))])
        fr, self.cl_tree = self.tree(a, ("item", "size", "files", "note"), (300, 100, 80, 520), height=8, selectmode="extended")
        fr.pack(fill="x")
        fr2, self.cl_txt = self.text_box(a, 10)
        fr2.pack(fill="both", expand=True, pady=6)
        self.targets = []
        # large files
        self.big_dir, self.big_mb = tk.StringVar(value=str(Path.home())), tk.StringVar(value="500")
        r = ttk.Frame(b); r.pack(fill="x", pady=4)
        ttk.Entry(r, textvariable=self.big_dir, width=60).pack(side="left"); ttk.Button(r, text="Browse...", command=lambda: self.big_dir.set(filedialog.askdirectory() or self.big_dir.get())).pack(side="left", padx=6)
        ttk.Label(r, text="Min MB:").pack(side="left"); ttk.Entry(r, textvariable=self.big_mb, width=7).pack(side="left", padx=4)
        ttk.Button(r, text="Find large files", style="Accent.TButton", command=self.big_find).pack(side="left", padx=6)
        ttk.Button(r, text="Move selected to Recycle Bin", command=self.big_delete).pack(side="left")
        fr3, self.big_tree = self.tree(b, ("file", "size"), (800, 120), height=14, selectmode="extended")
        fr3.pack(fill="both", expand=True)
        # duplicates
        self.dup_dir = tk.StringVar(value=str(Path.home() / "Documents"))
        r = ttk.Frame(c); r.pack(fill="x", pady=4)
        ttk.Entry(r, textvariable=self.dup_dir, width=60).pack(side="left"); ttk.Button(r, text="Browse...", command=lambda: self.dup_dir.set(filedialog.askdirectory() or self.dup_dir.get())).pack(side="left", padx=6)
        ttk.Button(r, text="Find duplicates", style="Accent.TButton", command=self.dup_find).pack(side="left", padx=6)
        ttk.Button(r, text="Scan my personal folders", command=self.dup_find_personal).pack(side="left", padx=(0, 6))
        ttk.Button(r, text="Delete selected copies", command=self.dup_delete).pack(side="left")
        ttk.Label(c, text="ORIGINAL files and PROTECTED files (Windows, program, hidden app-data and system files) can never be deleted here, and at least one file always stays in every group. Tip: use 'Scan my personal folders' instead of scanning all of C:\\.", style="Muted.TLabel").pack(anchor="w")
        fr4, self.dup_tree = self.tree(c, ("group", "status", "file", "size", "note"), (55, 100, 560, 80, 330), height=14, selectmode="extended")
        fr4.pack(fill="both", expand=True)
        self.dup_groups = []

    def cl_scan(self):
        def work(c, p, o):
            ts = cleaner.target_defs()
            for i, t in enumerate(ts):
                p(int(i / len(ts) * 100), f"Scanning {t.name}...")
                cleaner.scan_target(t, c)
            return ts, cleaner.recycle_info()
        self.bg(work, self.cl_scanned, "Scanning...", determinate=True)

    def cl_scanned(self, res):
        self.targets, (rsize, ritems) = res
        self.cl_tree.delete(*self.cl_tree.get_children())
        for t in self.targets:
            self.cl_tree.insert("", "end", iid=t.id, values=(t.name, human(t.total), t.count, t.note))
        self.cl_tree.insert("", "end", iid="recycle", values=("Recycle Bin", human(rsize), ritems, "Emptying cannot be undone."))
        self.put(self.cl_txt, f"Found {human(sum(t.total for t in self.targets) + rsize)} that can be cleaned. Select items and choose Preview or Clean.\n", clear=True)

    def cl_preview(self):
        t = self.cl_txt
        t.delete("1.0", "end")
        for iid in self.cl_tree.selection():
            tg = next((x for x in self.targets if x.id == iid), None)
            if tg:
                self.put(t, f"{tg.name}: {tg.count} files, {human(tg.total)}\nWhy this is safe: {tg.why}\nLargest files:\n", "h")
                self.put(t, "".join(f"   {human(s):>10}  {p}\n" for p, s in tg.preview[:25]) + "\n")
            elif iid == "recycle":
                self.put(t, "Recycle Bin: contents are listed in the Windows Recycle Bin window.\n", "h")

    def cl_clean(self):
        sel = list(self.cl_tree.selection())
        if not sel:
            return messagebox.showinfo("Nothing selected", "Select one or more items first.")
        picked = [x for x in self.targets if x.id in sel]
        if any(x.needs_admin for x in picked) and not is_admin():
            messagebox.showinfo("Administrator needed", "'Windows temporary files' need administrator rights and will be skipped.")
            picked = [x for x in picked if not x.needs_admin]
        total = sum(x.total for x in picked)
        recycle = "recycle" in sel
        if not messagebox.askyesno("Confirm cleanup", f"Delete {sum(x.count for x in picked):,} files ({human(total)}) from:\n" + "\n".join("  - " + x.name for x in picked) + ("\n  - Recycle Bin (cannot be undone)" if recycle else "") + ("\n\nFiles go to the Recycle Bin and can be recovered." if self.cl_trash.get() else "\n\nFiles are deleted permanently and cannot be recovered.") + "\n\nPersonal files are not touched. Continue?"):
            return

        use_trash = self.cl_trash.get()

        def work(c, p, o):
            freed = n = failed = 0
            for x in picked:
                f, k, bad = cleaner.delete_target(x, c, lambda m: p(None, m), use_trash)
                freed += f; n += k; failed += bad
            if recycle:
                cleaner.empty_recycle_bin()
            return freed, n, failed
        self.bg(work, lambda r: (self.put(self.cl_txt, f"\nFreed {human(r[0])} ({r[1]:,} files). {r[2]} file(s) were in use and skipped.\n", "ok"), self.cl_scan()), "Cleaning...")

    def cl_listall(self):
        t = self.cl_txt
        t.delete("1.0", "end")
        for iid in self.cl_tree.selection():
            tg = next((x for x in self.targets if x.id == iid), None)
            if tg:
                files = cleaner.list_files(tg)
                self.put(t, f"{tg.name} - why it is safe: {tg.why}\nExact files (location and size), first {len(files)}:\n", "h")
                self.put(t, "".join(f"  {human(sz):>10}  {pth}\n" for pth, sz in files) + "\n")

    def big_find(self):
        try:
            mb = float(self.big_mb.get())
        except ValueError:
            return messagebox.showerror("Invalid", "Minimum size must be a number.")
        root = self.big_dir.get()
        self.bg(lambda c, p, o: cleaner.find_large_files(root, mb, 100, c, lambda m: p(None, m)), self.big_found, "Searching for large files...")

    def big_found(self, rows):
        self.big_tree.delete(*self.big_tree.get_children())
        for p, s in rows:
            self.big_tree.insert("", "end", iid=p, values=(p, human(s)))
        self.set_status(f"{len(rows)} large file(s) found")

    def big_delete(self):
        sel = list(self.big_tree.selection())
        if sel:
            self.delete_user_files(sel, lambda done: [self.big_tree.delete(d) for d in done if self.big_tree.exists(d)])

    def dup_find(self):
        roots = [x.strip() for x in self.dup_dir.get().split(";") if x.strip()]   # read Tk variables here, not inside the worker thread
        if not roots:
            return messagebox.showinfo("Choose a folder", "Choose a folder to search first.")
        if any(len(cleaner.norm(r)) <= 3 for r in roots) and not messagebox.askyesno("Whole drive", "You chose a whole drive. Most duplicates there are Windows and program files that must NOT be deleted (they will be marked PROTECTED).\n\nFor safe results use 'Scan my personal folders'.\n\nScan the whole drive anyway?"):
            return
        self.bg(lambda c, p, o: cleaner.find_duplicates(roots, 100, c, lambda m: p(None, m)), self.dup_found, "Searching for duplicates...")

    def dup_find_personal(self):
        roots = cleaner.personal_folders()
        if not roots:
            return messagebox.showinfo("No folders", "Your personal folders were not found. Use Browse to choose a folder.")
        self.dup_dir.set("; ".join(roots)[:200])
        self.bg(lambda c, p, o: cleaner.find_duplicates(roots, 100, c, lambda m: p(None, m)), self.dup_found, "Searching your personal folders...")

    def dup_found(self, groups):
        shown = [g for g in groups if any(not f["original"] and not f.get("protected") for f in g)]
        hidden = len(groups) - len(shown)
        self.dup_groups = shown
        self.dup_tree.delete(*self.dup_tree.get_children())
        for n, g in enumerate(shown, 1):
            for f in g:
                if f["original"]:
                    st, tag, note = "ORIGINAL", "ok", "kept - never deleted"
                elif f.get("protected"):
                    st, tag, note = "PROTECTED", "muted", f["protected"]
                else:
                    st, tag, note = "COPY", "warn", "safe to remove (goes to the Recycle Bin)"
                self.dup_tree.insert("", "end", iid=f["path"], values=(n, st, f["path"], human(f["size"]), note), tags=(tag,))
        copies = sum(1 for g in shown for f in g if not f["original"] and not f.get("protected"))
        self.set_status(f"{len(shown)} duplicate group(s), {copies} removable cop{'y' if copies == 1 else 'ies'}" + (f". {hidden} group(s) hidden: they only involve protected system/program files." if hidden else ""))

    def dup_delete(self):
        ok = cleaner.removable_from_selection(self.dup_groups, self.dup_tree.selection())
        if not ok:
            return messagebox.showinfo("Nothing to delete", "Select COPY rows. ORIGINAL files are protected.")
        self.delete_user_files(ok, lambda done: [self.dup_tree.delete(d) for d in done if self.dup_tree.exists(d)])

    def delete_user_files(self, paths, after):
        blocked = [p for p in paths if cleaner.protected_reason(p)]
        if blocked:
            messagebox.showwarning("Protected files skipped", f"{len(blocked)} of the selected file(s) are Windows, program or system files and will NOT be deleted, for example:\n\n" + "\n".join(f"{b}\n  ({cleaner.protected_reason(b)})" for b in blocked[:3]))
            paths = [p for p in paths if p not in blocked]
        if not paths:
            return
        perm = False
        if not cleaner.send2trash:
            if not messagebox.askyesno("Permanent delete", "Recycle Bin support (send2trash) is not installed, so these files would be deleted PERMANENTLY.\n\nInstall it with:  pip install send2trash\n\nDelete permanently anyway?"):
                return
            perm = True
        if not messagebox.askyesno("Confirm", f"{'Permanently delete' if perm else 'Move to the Recycle Bin'} {len(paths)} file(s)?\n\n" + "\n".join(paths[:8]) + ("\n..." if len(paths) > 8 else "")):
            return
        done, failed = cleaner.delete_files(paths, perm)
        after(done)
        if failed:
            messagebox.showwarning("Some files were not deleted", "\n".join(failed[:8]))

    # ------------------------------------------------------------ command center
    def page_command_center(self, page):
        self.header(page, "Command Center", "A fixed library of Windows commands. Select one to see what it does and what the result means. Dangerous commands (format, diskpart, boot configuration, registry edits, security-disabling) are blocked by design.")
        pw = ttk.PanedWindow(page, orient="horizontal")
        pw.pack(fill="both", expand=True)
        left = ttk.Frame(pw)
        self.cmd_tree = ttk.Treeview(left, show="tree", selectmode="browse")
        sb = ttk.Scrollbar(left, command=self.cmd_tree.yview); self.cmd_tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y"); self.cmd_tree.pack(fill="both", expand=True)
        for cat in commands.CATEGORIES:
            self.cmd_tree.insert("", "end", iid="cat:" + cat, text=cat, open=False)
        for i, c in enumerate(commands.LIB):
            self.cmd_tree.insert("cat:" + c["cat"], "end", iid=f"cmd:{i}", text=c["name"])
        self.cmd_tree.bind("<<TreeviewSelect>>", self.cmd_select)
        pw.add(left, weight=1)
        right = ttk.Frame(pw, padding=(10, 0))
        self.cmd_info = ttk.Label(right, text="Select a command", justify="left", wraplength=640)
        self.cmd_info.pack(anchor="w")
        self.cmd_text = tk.Text(right, height=3, wrap="word", font=("Consolas" if IS_WINDOWS else "Courier", 10)); self.cmd_text.pack(fill="x", pady=6)
        bar = ttk.Frame(right); bar.pack(fill="x")
        ttk.Button(bar, text="Copy", command=self.cmd_copy).pack(side="left", padx=(0, 8))
        ttk.Button(bar, text="Run", style="Accent.TButton", command=self.cmd_run).pack(side="left")
        fr, self.cmd_out = self.text_box(right, 14)
        fr.pack(fill="both", expand=True, pady=6)
        pw.add(right, weight=3)
        self.cmd_cur = None

    def cmd_select(self, _):
        s = self.cmd_tree.selection()
        if not s or not s[0].startswith("cmd:"):
            return
        c = self.cmd_cur = commands.LIB[int(s[0][4:])]
        self.cmd_info.configure(text=f"{c['name']}\nPurpose: {c['purpose']}\n\nAdministrator: {'required' if c['admin'] else 'not required'}     Risk: {c['risk']}     Restart required: {'yes' if c.get('restart') else 'no'}\nExpected result: {c['expected']}\nHow to read it: {c['explain'] or 'See description.'}\nIf it reveals a problem, a repair workflow is offered (you approve each repair).")
        self.cmd_text.configure(state="normal"); self.cmd_text.delete("1.0", "end"); self.cmd_text.insert("1.0", commands.display_text(c))
        self.cmd_text.configure(state="disabled")

    def cmd_copy(self):
        if self.cmd_cur:
            self.clipboard_clear(); self.clipboard_append(commands.display_text(self.cmd_cur)); self.set_status("Command copied")

    def cmd_run(self):
        if not self.cmd_cur:
            return messagebox.showinfo("Select a command", "Select a command first.")
        self.run_lib(self.cmd_out, self.cmd_cur["name"])

    # ------------------------------------------------------------ reports
    def page_reports(self, page):
        self.header(page, "Reports and History", "Eight report types in PDF, HTML, TXT or CSV. Reports include scan results, problems, your decisions, repair attempts, approvals and verification results.")
        row = ttk.Frame(page); row.pack(fill="x", pady=4)
        ttk.Label(row, text="Report type:").pack(side="left")
        self.kind_keys = list(reports.KINDS)
        self.v_kind = ttk.Combobox(row, values=list(reports.KINDS.values()), state="readonly", width=34)
        self.v_kind.current(0); self.v_kind.pack(side="left", padx=8)
        self.toolbar(page, [(f"Export {f.upper()}", lambda f=f: self.export(f), 1 if f == "pdf" else 0) for f in ("pdf", "html", "txt", "csv")] +
                     [("Activity log", self.show_activity), ("Open reports folder", lambda: core.open_folder(self.settings["report_dir"])), ("Clear history", self.clear_history)])
        fr, self.rep_tree = self.tree(page, ("date", "mode", "score", "problems"), (200, 100, 140, 120), height=14)
        fr.pack(fill="both", expand=True)
        self.rep_txt = ttk.Label(page, text="", style="Muted.TLabel"); self.rep_txt.pack(anchor="w", pady=6)
        self.hist = []

    def refresh_reports(self):
        self.hist = core.scan_history.load()
        self.rep_tree.delete(*self.rep_tree.get_children())
        for i, h in enumerate(self.hist):
            bad = sum(1 for r in h["results"] if r["status"] in (WARN, FAIL))
            self.rep_tree.insert("", "end", iid=str(i), values=(h["when"], h.get("mode"), "n/a" if h.get("score") is None else f"{h['score']} ({h['label']})" + ("" if h.get("complete") else " *"), bad))
        self.rep_txt.configure(text="* = incomplete scan (some checks did not run). Select a row to export that scan; with no selection the newest scan is exported.")

    def export(self, fmt):
        sel = self.rep_tree.selection()
        rep = self.hist[int(sel[0])] if sel else (self.hist[-1] if self.hist else self.last)
        if not rep:
            return messagebox.showinfo("No scan yet", "Run a scan first.")
        rep = dict(rep, repairs=self.session_repairs or rep.get("repairs", []))
        kind = self.kind_keys[self.v_kind.current()]
        try:
            path = reports.save_report(rep, fmt, self.settings["report_dir"], kind)
        except OSError as e:
            return messagebox.showerror("Could not save", str(e))
        messagebox.showinfo("Report saved", str(path))

    def show_activity(self):
        w = tk.Toplevel(self); w.title("Activity log"); w.geometry("900x520"); w.configure(bg=self.pal["bg"])
        fr, t = self.text_box(w, 20); fr.pack(fill="both", expand=True, padx=8, pady=8)
        for e in core.read_activity(500):
            self.put(t, f"{e['time']}  {e['event']:<18} " + ", ".join(f"{k}={v}" for k, v in e.items() if k not in ("time", "event"))[:220] + "\n")
        if not t.get("1.0", "end").strip():
            self.put(t, "No activity recorded yet.\n")
        self._recolor(w)

    def clear_history(self):
        if messagebox.askyesno("Clear history", "Delete all saved scan history? (Exported report files are kept.)"):
            core.scan_history.save([]); self.refresh_reports()

    # ------------------------------------------------------------ settings
    def page_settings(self, page):
        self.header(page, "Settings", "")
        s = self.settings
        self.v_theme, self.v_sched = tk.StringVar(value=s["theme"]), tk.StringVar(value=s["schedule"])
        self.v_notify, self.v_dir = tk.BooleanVar(value=s["notifications"]), tk.StringVar(value=s["report_dir"])
        self.v_hist, self.v_age = tk.StringVar(value=str(s["keep_history"])), tk.StringVar(value=str(s["min_file_age_minutes"]))
        self.v_bdir, self.v_trash = tk.StringVar(value=s.get("backup_dir", core.DEFAULT_SETTINGS["backup_dir"])), tk.BooleanVar(value=s.get("use_recycle_bin_for_cleaning", True))
        g = ttk.Frame(page); g.pack(anchor="w", fill="x")
        rows = [("Theme", ttk.Combobox(g, textvariable=self.v_theme, values=["dark", "light"], state="readonly", width=14)),
                ("Language", ttk.Combobox(g, values=["English"], state="readonly", width=14)),
                ("Automatic scan", ttk.Combobox(g, textvariable=self.v_sched, values=["Off", "Daily", "Weekly"], state="readonly", width=14)),
                ("Report folder", ttk.Entry(g, textvariable=self.v_dir, width=60)),
                ("Backup folder", ttk.Entry(g, textvariable=self.v_bdir, width=60)),
                ("Scans kept in history", ttk.Entry(g, textvariable=self.v_hist, width=8)),
                ("Skip temp files newer than (minutes)", ttk.Entry(g, textvariable=self.v_age, width=8))]
        for i, (lab, w) in enumerate(rows):
            ttk.Label(g, text=lab).grid(row=i, column=0, sticky="w", pady=4, padx=(0, 16)); w.grid(row=i, column=1, sticky="w")
        rows[1][1].current(0)
        ttk.Label(g, text="More languages are not included in this version.", style="Muted.TLabel").grid(row=1, column=2, padx=10)
        ttk.Checkbutton(page, text="Notify me about scheduled-scan results the next time the app opens", variable=self.v_notify).pack(anchor="w", pady=4)
        ttk.Checkbutton(page, text="Cleaner: move files to the Recycle Bin instead of deleting permanently (when available)", variable=self.v_trash).pack(anchor="w")
        self.v_start = tk.BooleanVar(value=self.startup_enabled())
        ttk.Checkbutton(page, text="Start PC Doctor Pro when I sign in to Windows", variable=self.v_start).pack(anchor="w")
        self.toolbar(page, [("Save settings", self.save_settings, 1), ("Restart as administrator", lambda: self.ensure_admin(True)), ("Open log folder", lambda: core.open_folder(str(core.LOG_DIR))), ("Open data folder", lambda: core.open_folder(str(core.DATA_DIR)))])
        ttk.Label(page, text=("Updates: unavailable - this build has no update server configured (nothing is checked online).\n\n"
                              "Privacy: scan history, repair history and settings are stored only on this PC in " + str(core.DATA_DIR) + ". PC Doctor Pro sends no data anywhere.\n"
                              "Features that use the internet: Defender definition updates (Microsoft), DISM repairs that download from Windows Update, and the ping / DNS / trace route tests.\n"
                              "Works offline: system information, drive health, file checks, event logs, battery, cleaner, reports."), style="Muted.TLabel", wraplength=1000, justify="left").pack(anchor="w", pady=14)

    def exe_command(self):
        return f'"{sys.executable}"' if getattr(sys, "frozen", False) else f'"{sys.executable}" "{Path(sys.argv[0]).resolve()}"'

    def startup_enabled(self):
        if not IS_WINDOWS:
            return False
        import winreg
        try:
            winreg.QueryValueEx(winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run"), "PCDoctorPro")
            return True
        except OSError:
            return False

    def save_settings(self):
        s = self.settings
        try:
            s.update(theme=self.v_theme.get(), notifications=self.v_notify.get(), report_dir=self.v_dir.get(), backup_dir=self.v_bdir.get(), use_recycle_bin_for_cleaning=self.v_trash.get(), keep_history=max(1, int(self.v_hist.get())), min_file_age_minutes=max(0, int(self.v_age.get())))
        except ValueError:
            return messagebox.showerror("Invalid", "History and file age must be whole numbers.")
        if self.v_sched.get() != s["schedule"] and not self.apply_schedule(self.v_sched.get()):
            self.v_sched.set(s["schedule"])
        else:
            s["schedule"] = self.v_sched.get()
        if IS_WINDOWS and self.v_start.get() != self.startup_enabled():
            if messagebox.askyesno("Windows startup", f"{'Add' if self.v_start.get() else 'Remove'} PC Doctor Pro {'to' if self.v_start.get() else 'from'} your Windows sign-in startup items?"):
                import winreg
                k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE)
                if self.v_start.get():
                    winreg.SetValueEx(k, "PCDoctorPro", 0, winreg.REG_SZ, self.exe_command())
                else:
                    winreg.DeleteValue(k, "PCDoctorPro")
        core.settings_store.save(s)
        self.pal = PALETTES[s["theme"]]
        self.apply_theme()
        messagebox.showinfo("Settings", "Settings saved.")

    def apply_schedule(self, mode):
        if not IS_WINDOWS:
            messagebox.showinfo("Windows only", "Scheduled scans use the Windows Task Scheduler."); return False
        name = "PCDoctorPro Scheduled Scan"
        if mode == "Off":
            r = core.run(["schtasks.exe", "/Delete", "/TN", name, "/F"], 60)
        else:
            if not messagebox.askyesno("Scheduled scan", f"Create a {mode.lower()} quick scan in Windows Task Scheduler?\nIt runs as your user, only reads system information and saves a report."):
                return False
            r = core.run(["schtasks.exe", "/Create", "/TN", name, "/TR", self.exe_command() + " --headless quick", "/SC", mode.upper(), "/ST", "12:00", "/F"], 60)
        if not r.ok:
            messagebox.showwarning("Scheduler", r.out.strip() or "Task Scheduler reported an error."); return False
        return True

    # ------------------------------------------------------------ problems (action center)
    def page_problems(self, page):
        self.header(page, "Problems", "Every problem found is listed with its severity, explanation, cause and exact fix. Nothing changes until YOU approve each repair individually; approving one never approves another.")
        self.toolbar(page, [("Repair Now", self.prob_repair, 1), ("Skip This Problem", self.prob_skip), ("View Details", lambda: self.prob_details(audit=True)), ("Repair Later", self.prob_later),
                            ("Open related tool", self.prob_open), ("Quick Scan", lambda: self.start_scan("quick"))])
        pw = ttk.PanedWindow(page, orient="vertical")
        pw.pack(fill="both", expand=True)
        fr, self.prob_tree = self.tree(pw, ("severity", "problem", "state", "last result", "possible cause"), (90, 330, 90, 200, 380), height=9)
        self.prob_tree.bind("<<TreeviewSelect>>", lambda e: self.prob_details())
        pw.add(fr, weight=3)
        fr2, self.prob_txt = self.text_box(pw, 12)
        pw.add(fr2, weight=3)
        self.problems = []
        later = core.later_store.load()
        self.put(self.prob_txt, "Run a Quick Scan or Scan All to find problems." + (f"\n\nYou have {len(later)} problem(s) marked 'Repair Later' from earlier - they will be flagged again when a scan finds them." if later else ""))

    def set_problems(self, probs, merge=False):
        if merge:
            have = {x.id: x for x in self.problems}
            for x in probs:
                have[x.id] = x
            probs = list(have.values())
        self.problems = sorted(probs, key=lambda x: problems.SEVERITIES.index(x.severity))
        self.prob_tree.delete(*self.prob_tree.get_children())
        tag = {"Critical": "bad", "High": "warn", "Medium": "", "Low": "muted"}
        for i, x in enumerate(self.problems):
            self.prob_tree.insert("", "end", iid=str(i), values=(x.severity, f"{x.title}: {x.summary}"[:100], x.state, x.status or "-", ", ".join(x.causes)[:70] or "-"), tags=(tag[x.severity],))
        open_ = [x for x in self.problems if x.state != "Resolved"]
        c = {sv: sum(1 for x in open_ if x.severity == sv) for sv in problems.SEVERITIES}
        self.prob_lbl.configure(text=(f"{len(open_)} open problem(s): {c['Critical']} critical, {c['High']} high, {c['Medium']} medium, {c['Low']} low" if open_ else "No open problems from the last scan."))

    def refresh_problem_row(self, pr):
        if pr in self.problems:
            i = str(self.problems.index(pr))
            if self.prob_tree.exists(i):
                self.prob_tree.set(i, "state", pr.state); self.prob_tree.set(i, "last result", pr.status or "-")
        for i, r in enumerate(getattr(self, "rc_rows", [])):
            if r[5] is pr and self.find_tree.exists(str(i)):
                self.find_tree.set(str(i), "status", pr.status or pr.state)

    def sel_problem(self):
        sel = self.prob_tree.selection()
        if not sel:
            messagebox.showinfo("Select a problem", "Select a problem in the list first.")
            return None
        return self.problems[int(sel[0])]

    def prob_details(self, audit=False):
        sel = self.prob_tree.selection()
        if not sel:
            return
        x, t = self.problems[int(sel[0])], self.prob_txt
        if audit:
            problems.decide(x, "view_details")
        t.delete("1.0", "end")
        self.put(t, f"{x.title}   [{x.severity}]   state: {x.state}   last result: {x.status or '-'}\n", "h")
        self.put(t, f"\nWHAT IS WRONG\n{x.explanation}\n{x.summary}\n\nPOSSIBLE CAUSES ({'confirmed' if x.confirmed else 'not confirmed - possibilities only'})\n  " + ("\n  ".join(x.causes) or "unknown") + f"\n\nRECOMMENDED SAFEST ACTION\n{x.action}\n")
        plans = problems.plans_for(x)
        if plans:
            self.put(t, "\nREPAIR OPTIONS (tried in this order; each needs your approval)\n", "h")
            for i, pl in enumerate(plans, 1):
                self.put(t, f"  {i}. {pl.title}   [risk: {pl.risk}{', admin' if pl.admin else ''}{', restart' if pl.restart else ''}]\n     " + problems.command_text(pl).replace("\n", "\n     ") + "\n")
            pre = problems.check_prerequisites(plans[0])
            for b in pre["blockers"]:
                self.put(t, f"  ! cannot run yet: {b}\n", "bad")
            for w in pre["warnings"]:
                self.put(t, f"  note: {w}\n", "warn")
        else:
            self.put(t, "\nNo automatic repair is offered for this problem (" + ("hardware replacement is likely" if x.hardware else "it needs manual action or tools") + "). Repair Now shows the steps.\n", "warn")
        for a in x.attempts:
            self.put(t, f"\nATTEMPT {a.get('started')}: {a.get('title')} -> {a.get('status')}\n  {a.get('outcome')}\n" + (f"  error: {a['error'][:300]}\n" if a.get("error") else ""), "muted")

    def prob_repair(self):
        x = self.sel_problem()
        if x:
            self.repair_problem(x)

    def prob_skip(self):
        x = self.sel_problem()
        if x:
            problems.decide(x, "skip"); self.refresh_problem_row(x)
            self.put(self.prob_txt, f"\nSkipped by you: {x.title}. Nothing was changed. It will show again if a later scan still finds it.\n", "muted")

    def prob_later(self):
        x = self.sel_problem()
        if x:
            problems.decide(x, "later"); self.refresh_problem_row(x)
            self.put(self.prob_txt, f"\nMarked Repair Later: {x.title}. Nothing was changed; you will be reminded after the next scan.\n", "muted")

    def prob_open(self):
        x = self.sel_problem()
        if x:
            self.open_related(x)

    def open_related(self, x):
        if x.launch.startswith("page:"):
            self.show(x.launch[5:])
        elif x.launch:
            self.launch(x.launch)
        else:
            messagebox.showinfo("No related tool", "There is no dedicated tool for this problem.")

    def analyze_command(self, txt, c, r):
        res = commands.analyze(c, r.out, r.rc)
        if res is None:
            return
        probs = problems.build_problems([res])
        if not probs:
            return self.put(txt, f"\nResult: {res.status} - {res.summary}\n", "ok" if res.status == PASS else "warn")
        self.set_problems(probs, merge=True)
        x = probs[0]
        self.put(txt, f"\nPROBLEM DETECTED [{x.severity}]: {x.summary}\n{x.explanation}\n", "bad")
        if messagebox.askyesno("Problem detected", f"[{x.severity}] {x.title}\n\n{x.summary}\n\nOpen it in Problems to review the safest repair? (Nothing is changed until you approve.)"):
            self.show("Problems")

    # ------------------------------------------------------------ repair flow (approval -> prerequisites -> restore point -> repair -> verify)
    def approval_dialog(self, problem, plan, pre):
        p = self.pal
        win = tk.Toplevel(self)
        win.title("Approve this repair"); win.configure(bg=p["bg"]); win.transient(self); win.geometry("780x700"); win.grab_set()
        res = {"approved": False, "restore_point": False}

        def label(text, style="TLabel"):
            ttk.Label(win, text=text, style=style, wraplength=730, justify="left").pack(anchor="w", padx=16, pady=(8, 0))
        label(problem.title, "H1.TLabel")
        label(f"Severity: {problem.severity}        Risk of this repair: {plan.risk}        Administrator: {'required' if plan.admin else 'not required'}")
        label("What is wrong:  " + problem.explanation)
        label("Possible cause:  " + (", ".join(problem.causes) or "unknown") + ("  (confirmed)" if problem.confirmed else "  (not confirmed)"))
        label("This repair:  " + plan.title + "\n" + plan.why)
        label("Exact command(s) that will run (nothing else will be changed):")
        box = tk.Text(win, height=6, wrap="word", font=("Consolas" if IS_WINDOWS else "Courier", 10))
        box.insert("1.0", problems.command_text(plan)); box.configure(state="disabled"); box.pack(fill="x", padx=16, pady=4)
        for b in pre["blockers"]:
            tk.Label(win, text="Cannot run yet: " + b, fg=p["bad"], bg=p["bg"], wraplength=730, justify="left").pack(anchor="w", padx=16)
        for w in pre["warnings"]:
            tk.Label(win, text="Note: " + w, fg=p["warn"], bg=p["bg"], wraplength=730, justify="left").pack(anchor="w", padx=16)
        if plan.rollback:
            label("If something goes wrong:  " + plan.rollback)
        rp = tk.BooleanVar(value=pre["restore_point"])
        ttk.Checkbutton(win, text="Create a System Restore point first (recommended). A restore point does NOT back up your personal files.", variable=rp).pack(anchor="w", padx=16, pady=8)
        typed = tk.StringVar()
        if plan.risk == "High":
            label("This is a HIGH-risk repair. Type CONFIRM to enable the Approve button:")
            ttk.Entry(win, textvariable=typed, width=20).pack(anchor="w", padx=16)
        bar = ttk.Frame(win); bar.pack(fill="x", padx=16, pady=14)

        def approve():
            res.update(approved=True, restore_point=rp.get()); win.destroy()
        ok = ttk.Button(bar, text="Approve and repair", style="Accent.TButton", command=approve)
        ok.pack(side="left")
        ttk.Button(bar, text="Cancel", command=win.destroy).pack(side="left", padx=8)
        if pre["admin_only"]:
            ttk.Button(bar, text="Restart as administrator", command=lambda: (win.destroy(), self.ensure_admin(True))).pack(side="left")

        def gate(*_):
            allowed = not pre["blockers"] and (plan.risk != "High" or typed.get().strip() == "CONFIRM")
            ok.state(["!disabled"] if allowed else ["disabled"])
        typed.trace_add("write", gate); gate()
        self._recolor(win)
        self.wait_window(win)
        return res if res["approved"] else None

    def repair_problem(self, problem, plan=None):
        if self.busy:
            return messagebox.showinfo("Busy", "Another operation is running. Wait for it to finish or press Cancel.")
        plan = plan or problems.next_plan(problem)
        problems.decide(problem, "repair_now")
        if plan is None:                                        # no safe automatic repair exists
            rec = problems.manual_outcome(problem)
            self.session_repairs.append(rec)
            self.refresh_problem_row(problem)
            messagebox.showinfo(rec["status"], f"{problem.title}\n\nNo safe automatic repair exists for this problem.\n\n{problem.action}\n\nStatus recorded: {rec['status']}.")
            if problem.launch:
                self.open_related(problem)
            return
        if plan.needs_iso:
            return self.pick_iso_then_repair(problem)
        pre = problems.check_prerequisites(plan)
        ans = self.approval_dialog(problem, plan, pre)
        if not ans:
            core.audit("decision", problem=problem.id, decision="approval_declined", plan=plan.id)
            return self.put(self.prob_txt, f"\nYou did not approve '{plan.title}'. Nothing was changed.\n", "muted")

        def go(rp):
            self.bg(lambda c, p, o: problems.run_repair(problem, plan, c, p, o, restore_point=rp), lambda rec: self.repair_finished(problem, plan, rec), f"Repairing: {plan.title}", determinate=True)
        if ans["restore_point"]:
            def rp_done(res):
                ok, note = res
                if ok:
                    go({"requested": True, "ok": True})
                elif messagebox.askyesno("Restore point not created", f"{note}\n\nContinue this approved repair without a restore point?"):
                    go({"requested": True, "ok": False, "note": note})
                else:
                    core.audit("decision", problem=problem.id, decision="cancelled_no_restore_point", plan=plan.id)
            self.bg(lambda c, p, o: repair.create_restore_point(), rp_done, "Creating restore point...")
        else:
            go(None)

    def repair_finished(self, problem, plan, rec):
        self.session_repairs.append(rec)
        if self.last:
            self.last["repairs"] = self.session_repairs
        self.refresh_problem_row(problem)
        self.prob_details()
        st = rec["status"]
        msg = f"{plan.title}\n\nFinal status: {st}\n{rec['outcome']}" + (f"\n\nError output:\n{rec['error'][:400]}" if rec.get("error") else "")
        if st == FIXED:
            messagebox.showinfo("Successfully fixed (verified)", msg)
        elif st == NEEDS_RESTART:
            messagebox.showinfo("Restart required", msg + "\n\nRestart Windows yourself, then run a scan to verify the result.")
        elif st == NEEDS_ADMIN:
            if messagebox.askyesno("Administrator permission needed", msg + "\n\nRestart PC Doctor Pro as administrator now?"):
                self.ensure_admin(True)
        elif st in (FAILED, PARTIAL):
            nxt = problems.next_plan(problem)
            if nxt and messagebox.askyesno(st, msg + f"\n\nAnother safe option exists:\n  {nxt.title}\n\nDo you want to review it? You will be asked to approve it separately."):
                self.repair_problem(problem, nxt)
            elif not nxt:
                messagebox.showwarning(st, msg + f"\n\nNo further safe automatic option is available.\n{problem.action}")
        else:
            messagebox.showinfo(st, msg)

    # ------------------------------------------------------------ backup and recovery
    def page_backup_recovery(self, page):
        self.header(page, "Backup and Recovery", "A System Restore point protects Windows, NOT your documents or photos. Back up personal files here. Every backup is saved as ONE compressed .zip file, verified with checksums, and an existing backup is never overwritten.")
        nb = ttk.Notebook(page)
        nb.pack(fill="both", expand=True)
        t1, t2, t3, t4, t5 = (ttk.Frame(nb, padding=8) for _ in range(5))
        for f, name in ((t1, "Back up files"), (t2, "Existing backups"), (t3, "Settings and history"), (t4, "Restore points"), (t5, "Recovery instructions")):
            nb.add(f, text=name)
        self.bk_sources, self.bk_dest = [], tk.StringVar(value=self.settings.get("backup_dir", ""))
        self.toolbar(t1, [("Add folder...", self.bk_add_dir), ("Add files...", self.bk_add_files), ("Remove selected", self.bk_remove), ("Estimate size (before compression)", self.bk_estimate)])
        self.bk_list = tk.Listbox(t1, height=7, selectmode="extended", relief="flat", activestyle="none")
        self.bk_list.pack(fill="x")
        row = ttk.Frame(t1); row.pack(fill="x", pady=8)
        ttk.Label(row, text="Backup to (choose a different drive if possible):").pack(side="left")
        ttk.Entry(row, textvariable=self.bk_dest, width=50).pack(side="left", padx=6)
        ttk.Button(row, text="Browse...", command=lambda: self.bk_dest.set(filedialog.askdirectory() or self.bk_dest.get())).pack(side="left")
        row2 = ttk.Frame(t1); row2.pack(fill="x", pady=(0, 8))
        ttk.Label(row2, text="Compression:").pack(side="left")
        self.bk_level = ttk.Combobox(row2, values=["Normal (faster)", "Maximum (smaller file, slower)"], state="readonly", width=30)
        self.bk_level.current(1 if str(self.settings.get("backup_compression", "Normal")).startswith("Max") else 0)
        self.bk_level.pack(side="left", padx=6)
        ttk.Label(t1, text="Photos, videos, music and zip files are already compressed, so they are stored as they are inside the archive; documents and similar files are compressed.", style="Muted.TLabel", wraplength=950, justify="left").pack(anchor="w", pady=(0, 6))
        ttk.Button(t1, text="Start backup (creates one compressed .zip)", style="Accent.TButton", command=self.bk_start).pack(anchor="w")
        fr, self.bk_txt = self.text_box(t1, 8); fr.pack(fill="both", expand=True, pady=6)
        self.toolbar(t2, [("Refresh", self.bk_refresh), ("Verify selected", self.bk_verify, 1), ("Restore selected...", self.bk_restore), ("Open backup folder", lambda: core.open_folder(self.bk_dest.get()))])
        fr2, self.bk_tree = self.tree(t2, ("created", "files", "original size", "compressed size", "complete", "location"), (150, 60, 100, 110, 80, 480), height=10)
        fr2.pack(fill="both", expand=True)
        ttk.Label(t3, text="Back up PC Doctor Pro's own settings, scan history, repair history and activity log into a zip file in your backup folder.", style="Muted.TLabel", wraplength=900).pack(anchor="w")
        self.toolbar(t3, [("Back up configuration", lambda: self.bk_config(False), 1), ("Back up repair history only", lambda: self.bk_config(True))])
        fr3, self.rp_txt = self.text_box(t4, 14)
        self.toolbar(t4, [("List restore points", self.bk_list_rp), ("Create restore point now", self.bk_create_rp, 1), ("Open System Restore", lambda: self.launch("rstrui"))])
        self.put(self.rp_txt, "Restore points protect Windows system files, drivers and settings. They are NOT a backup of your personal files.\nSystem Protection must be on, and Windows normally allows one restore point per 24 hours.\n")
        fr3.pack(fill="both", expand=True)
        fr5, tx = self.text_box(t5, 20); fr5.pack(fill="both", expand=True)
        self.put(tx, backup.RECOVERY_TEXT)

    def bk_add_dir(self):
        d = filedialog.askdirectory(title="Folder to back up")
        if d and d not in self.bk_sources:
            self.bk_sources.append(d); self.bk_list.insert("end", d)

    def bk_add_files(self):
        for f in filedialog.askopenfilenames(title="Files to back up"):
            if f not in self.bk_sources:
                self.bk_sources.append(f); self.bk_list.insert("end", f)

    def bk_remove(self):
        for i in reversed(self.bk_list.curselection()):
            self.bk_sources.pop(i); self.bk_list.delete(i)

    def bk_estimate(self):
        if not self.bk_sources:
            return messagebox.showinfo("Nothing selected", "Add folders or files first.")
        self.bg(lambda c, p, o: backup.estimate(self.bk_sources, self.bk_dest.get() or None), lambda r: self.put(self.bk_txt, f"Estimate: {r[0]:,} files, {human(r[1])}\n"), "Calculating size...")

    def bk_start(self):
        dest = self.bk_dest.get().strip()
        if not self.bk_sources or not dest:
            return messagebox.showinfo("Missing information", "Add at least one folder/file and choose where to save the backup.")
        if not messagebox.askyesno("Start backup", "Copy " + str(len(self.bk_sources)) + " item(s) to:\n" + dest + "\n\nEverything is compressed into ONE new .zip file. Nothing existing is overwritten and your original files are not changed. Continue?"):
            return
        srcs = list(self.bk_sources)
        level = "Maximum" if self.bk_level.current() == 1 else "Normal"          # read Tk values before the background thread starts
        if self.settings.get("backup_compression") != level:
            self.settings["backup_compression"] = level; core.settings_store.save(self.settings)
        self.bg(lambda c, p, o: backup.create_backup(srcs, dest, c, p, level), self.bk_done, "Compressing and backing up...", determinate=True)

    def bk_done(self, r):
        saved = f"{r['ratio'] * 100:.0f}% smaller" if r["ratio"] > 0.005 else "about the same size (the files were already compressed)"
        self.put(self.bk_txt, f"Backup {'CANCELLED (incomplete)' if r['cancelled'] else 'finished'}: {r['files']:,} files\n"
                              f"  original {human(r['bytes'])}  ->  compressed archive {human(r['archive_bytes'])}  ({saved})\n  {r['path']}\n" +
                 (f"{len(r['errors'])} file(s) could not be read:\n  " + "\n  ".join(r["errors"][:5]) + "\n" if r["errors"] else ""), "ok" if not r["errors"] and not r["cancelled"] else "warn")
        self.bk_refresh()
        if messagebox.askyesno("Verify backup", "Verify the backup now (re-reads the archive and checks every file's checksum)?"):
            self.bg(lambda c, p, o: backup.verify_backup(r["path"], c, p), self.bk_verified, "Verifying backup...", determinate=True)

    def bk_verified(self, v):
        self.put(self.bk_txt, ("VERIFIED: all " + str(v["total"]) + " files match their checksums.\n") if v["ok"] else f"VERIFICATION FAILED: {len(v['missing'])} missing, {len(v['corrupt'])} damaged, complete={v['complete']}.\n", "ok" if v["ok"] else "bad")

    def bk_refresh(self):
        self.bk_tree.delete(*self.bk_tree.get_children())
        for b in backup.list_backups(self.bk_dest.get()):
            self.bk_tree.insert("", "end", iid=b["path"], values=(b["created"], b["files"], human(b["bytes"]), human(b["archive_bytes"]) + ("" if b["format"] == "zip" else " (folder)"), "yes" if b["complete"] else "NO", b["path"]))

    def bk_selected(self):
        s = self.bk_tree.selection()
        if not s:
            messagebox.showinfo("Select a backup", "Select a backup in the list first (use Refresh).")
            return None
        return s[0]

    def bk_verify(self):
        path = self.bk_selected()
        if path:
            self.bg(lambda c, p, o: backup.verify_backup(path, c, p), self.bk_verified, "Verifying backup...", determinate=True)

    def bk_restore(self):
        path = self.bk_selected()
        if not path:
            return
        target = filedialog.askdirectory(title="Restore into this folder (a new empty folder is safest)")
        if not target:
            return
        over = messagebox.askyesno("Existing files", "If a file already exists in that folder, should it be OVERWRITTEN?\n\nNo (recommended) = existing files are kept and skipped.")
        if over and not messagebox.askyesno("Confirm overwrite", "Existing files with the same name will be replaced by the backup copies. Continue?"):
            return
        self.bg(lambda c, p, o: backup.restore_backup(path, target, over, c, p), lambda r: self.put(self.bk_txt, f"Restore finished: {r['restored']} restored, {len(r['skipped_existing'])} skipped (already existed), {len(r['failed'])} failed.\n" + "\n".join(r["failed"][:5]) + "\n", "ok" if not r["failed"] else "warn"), "Restoring...", determinate=True)

    def bk_config(self, only_history):
        dest = self.bk_dest.get().strip()
        if not dest:
            return messagebox.showinfo("Choose a folder", "Choose a backup folder on the 'Back up files' tab first.")
        try:
            out, n = backup.backup_config(dest, only_history)
            messagebox.showinfo("Backup created", f"{n} file(s) saved to:\n{out}")
        except Exception as e:  # noqa
            messagebox.showerror("Backup failed", str(e))

    def bk_list_rp(self):
        def done(rows):
            self.put(self.rp_txt, "\nRestore points:\n" + ("\n".join(f"  #{r.get('SequenceNumber')}  {r.get('Time')}  {r.get('Description')}" for r in rows) if rows else "  none found (needs administrator rights / System Protection on)") + "\n", "h")
        self.bg(lambda c, p, o: repair.list_restore_points(), done, "Reading restore points...")

    def bk_create_rp(self):
        if not self.ensure_admin(True):
            return
        self.bg(lambda c, p, o: repair.create_restore_point(), lambda r: self.put(self.rp_txt, ("\nRestore point created.\n" if r[0] else "\n" + r[1] + "\n"), "ok" if r[0] else "warn"), "Creating restore point...")


DRIVER_GUIDE = """DRIVER GUIDANCE
- Install drivers only from the official source: your PC maker (HP: support.hp.com or HP Support Assistant) or the chip vendor (NVIDIA, AMD, Intel).
- PC Doctor Pro never downloads or installs drivers, and never uses third-party 'driver updater' sites.
- Before updating: create a restore point (Repair Center > Restore points). Note the current driver version shown in 'Graphics and driver details'.
- Backup: use Settings > Windows Update > Advanced options > Optional updates, or the maker's tool; Windows keeps the previous driver for rollback.
- Roll back: Device Manager > the device > Properties > Driver > Roll Back Driver.
- HP firmware/BIOS: use HP Support Assistant or HP Image Assistant. Keep the PC plugged in and never interrupt a BIOS update.
"""
