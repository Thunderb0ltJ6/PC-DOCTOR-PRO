"""Core services: safe process execution, PowerShell helpers, elevation, logging, storage."""
import ctypes
import json
import logging
import logging.handlers
import os
import platform
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import APP_NAME

IS_WINDOWS = platform.system() == "Windows"
IS_MAC = platform.system() == "Darwin"
DATA_DIR = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / ".local" / "share")) / "PCDoctorPro"
LOG_DIR = DATA_DIR / "logs"
DEFAULT_REPORT_DIR = DATA_DIR / "reports"

# Only these executables may ever be started by the command layer.
ALLOWED_EXES = {
    "sfc", "dism", "chkdsk", "powershell", "ipconfig", "netsh", "ping", "nslookup", "tracert",
    "powercfg", "driverquery", "pnputil", "tasklist", "mdsched", "rstrui", "dxdiag", "cleanmgr",
    "schtasks", "cscript", "nvidia-smi", "perfmon", "resmon", "taskmgr", "explorer", "mmc",
    "systeminfo", "whoami", "fsutil", "msinfo32", "smartctl", "diskutil", "lsblk",
}

log = logging.getLogger("pcdoctor")


class UnsafeCommand(Exception):
    """Raised when a command does not pass validation."""


def setup_logging():
    for d in (DATA_DIR, LOG_DIR, DEFAULT_REPORT_DIR):
        d.mkdir(parents=True, exist_ok=True)
    if not log.handlers:
        h = logging.handlers.RotatingFileHandler(LOG_DIR / "pcdoctor.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(h)
        log.setLevel(logging.INFO)


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin()) if IS_WINDOWS else os.geteuid() == 0
    except Exception:
        return False


def relaunch_as_admin():
    """Ask Windows (UAC) to restart this program elevated. Returns True if the request was sent."""
    if not IS_WINDOWS:
        return False
    args = sys.argv[1:] if getattr(sys, "frozen", False) else sys.argv
    params = " ".join(f'"{a}"' for a in args)
    return ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, None, 1) > 32


def _oem_encoding():
    try:
        return f"cp{ctypes.windll.kernel32.GetOEMCP()}"
    except Exception:
        return "utf-8"


def decode_output(raw: bytes) -> str:
    """sfc.exe writes UTF-16; most other tools use the OEM code page; PowerShell is forced to UTF-8."""
    if not raw:
        return ""
    if raw.count(b"\x00") > len(raw) // 4:
        return raw.decode("utf-16-le", errors="replace").replace("\ufeff", "")
    for enc in ("utf-8", _oem_encoding()):
        try:
            return raw.decode(enc).lstrip("\ufeff")
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


@dataclass
class RunResult:
    args: list
    rc: int = -1
    out: str = ""
    seconds: float = 0.0
    cancelled: bool = False
    timed_out: bool = False
    error: str = ""

    @property
    def ok(self):
        return self.rc == 0 and not self.cancelled and not self.timed_out and not self.error


import re  # noqa: E402

# Commands that could silently erase data, damage boot configuration, change the registry or weaken security.
BLOCKED = re.compile(
    r"format-volume|clear-disk|remove-partition|initialize-disk|reset-physicaldisk|new-partition|set-disk\b|\bdiskpart\b|\bbcdedit\b|\bbootrec\b|"
    r"\breg(\.exe)?\s+(delete|add|import)|remove-item\b.*-recurse|cipher\s+/w|systemreset|reset-computer|set-executionpolicy|"
    r"advfirewall.*state\s+off|set-netfirewallprofile.*-enabled\s+(false|\$false)|stop-service.*(windefend|mpssvc|securityhealth|wscsvc|sense)|"
    r"\bsc(\.exe)?\s+(stop|config|delete)|set-mppreference.*-disable\w+\s+\$true|disable-computerrestore|vssadmin\s+delete|clear-eventlog|wevtutil\s+cl",
    re.I | re.S)


def blocked_reason(args):
    m = BLOCKED.search(" ".join(args))
    return f"Blocked for safety (matches '{m.group(0).strip()[:40]}')." if m else None


def validate_args(args):
    if not isinstance(args, (list, tuple)) or not args or not all(isinstance(a, str) for a in args):
        raise UnsafeCommand("Commands must be a list of strings (never a single shell string).")
    if any("\x00" in a for a in args):
        raise UnsafeCommand("Invalid character in command arguments.")
    name = os.path.basename(args[0]).lower()
    name = name[:-4] if name.endswith(".exe") else name
    if name not in ALLOWED_EXES:
        raise UnsafeCommand(f"Executable not allowed: {args[0]}")
    why = blocked_reason(args)
    if why:
        raise UnsafeCommand(why)
    return name


def run(args, timeout=900, cancel: threading.Event = None, on_output=None, env=None, input_text=None):
    """Run a command without a shell. Supports cancellation, live output and timeouts."""
    validate_args(args)
    log.info("RUN %s", [a if len(a) < 120 else a[:120] + "..." for a in args])
    res = RunResult(list(args))
    t0 = time.time()
    full_env = None
    if env:
        full_env = dict(os.environ)
        full_env.update({k: str(v) for k, v in env.items()})
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        p = subprocess.Popen(list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             stdin=subprocess.PIPE if input_text else subprocess.DEVNULL,
                             env=full_env, creationflags=flags, shell=False)
    except (OSError, ValueError) as e:
        res.error = f"Could not start {args[0]}: {e}"
        log.error(res.error)
        return res
    buf = bytearray()

    def reader():
        while True:
            chunk = p.stdout.read1(4096)
            if not chunk:
                break
            buf.extend(chunk)
            if on_output:
                try:
                    on_output(decode_output(bytes(buf)))
                except Exception:
                    pass
    th = threading.Thread(target=reader, daemon=True)
    th.start()
    if input_text:
        try:
            p.stdin.write(input_text.encode()); p.stdin.close()
        except OSError:
            pass
    while p.poll() is None:
        if cancel is not None and cancel.is_set():
            p.terminate(); res.cancelled = True; break
        if time.time() - t0 > timeout:
            p.kill(); res.timed_out = True; break
        time.sleep(0.1)
    try:
        p.wait(timeout=5)
    except subprocess.TimeoutExpired:
        p.kill()
    th.join(timeout=3)
    res.rc, res.out, res.seconds = p.returncode, decode_output(bytes(buf)), time.time() - t0
    return res


PS_PREFIX = "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; $ProgressPreference='SilentlyContinue'; $ErrorActionPreference='Stop'; "


def ps(script, timeout=120, cancel=None, env=None, on_output=None):
    """Run a *fixed* PowerShell script. Variable data must be passed through `env`, never interpolated."""
    return run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", PS_PREFIX + script],
               timeout=timeout, cancel=cancel, env=env, on_output=on_output)


def ps_json(script, timeout=120, cancel=None, env=None):
    """Run a PowerShell pipeline and parse its JSON output into a list of dicts (None on failure)."""
    r = ps(script + " | ConvertTo-Json -Depth 4 -Compress", timeout, cancel, env)
    if not r.ok:
        return None
    txt = r.out.strip()
    if not txt:
        return []
    try:
        data = json.loads(txt)
    except ValueError:
        return None
    return data if isinstance(data, list) else [data]


# ---- launchers for built-in Windows tools (fixed allow-list; no user-supplied input) ----
LAUNCHERS = {
    "taskmgr": ("exe", ["taskmgr.exe"]), "resmon": ("exe", ["resmon.exe"]), "perfmon": ("exe", ["perfmon.exe"]),
    "reliability": ("exe", ["perfmon.exe", "/rel"]), "eventvwr": ("uri", "eventvwr.msc"),
    "devmgmt": ("uri", "devmgmt.msc"), "mdsched": ("exe", ["mdsched.exe"]), "rstrui": ("exe", ["rstrui.exe"]),
    "dxdiag": ("exe", ["dxdiag.exe"]), "cleanmgr": ("exe", ["cleanmgr.exe"]), "msinfo": ("exe", ["msinfo32.exe"]),
    "recovery": ("uri", "ms-settings:recovery"), "storagesense": ("uri", "ms-settings:storagesense"),
    "winupdate": ("uri", "ms-settings:windowsupdate"), "troubleshoot": ("uri", "ms-settings:troubleshoot"),
    "security": ("uri", "windowsdefender:"), "protection_history": ("uri", "windowsdefender://threat"),
    "activation": ("uri", "ms-settings:activation"), "sound": ("uri", "ms-settings:sound"),
    "bluetooth": ("uri", "ms-settings:bluetooth"), "display": ("uri", "ms-settings:display"),
    "startup_apps": ("uri", "ms-settings:startupapps"), "gamemode": ("uri", "ms-settings:gaming-gamemode"),
}


def launch(key):
    kind, target = LAUNCHERS[key]
    if not IS_WINDOWS:
        raise OSError("This tool is only available on Windows.")
    if kind == "exe":
        validate_args(target)
        subprocess.Popen(target, shell=False)
    else:
        os.startfile(target)  # noqa: S606 - fixed allow-listed targets only


def open_folder(path):
    if IS_WINDOWS and os.path.isdir(path):
        os.startfile(path)  # noqa: S606
        return True
    return False


class JsonStore:
    def __init__(self, filename, default):
        self.path, self.default = DATA_DIR / filename, default

    def load(self):
        """Load saved data. Files written by an OLDER version may lack newer keys, so for dictionaries every
        missing key is filled in from the defaults (this is what makes upgrading 1.0 -> 2.x safe)."""
        fresh = json.loads(json.dumps(self.default))
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return fresh
        if isinstance(fresh, dict):
            if not isinstance(data, dict):
                return fresh
            fresh.update(data)
            return fresh
        if isinstance(fresh, list) and not isinstance(data, list):
            return fresh
        return data

    def save(self, data):
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
        except OSError as e:
            log.error("save %s failed: %s", self.path, e)


ACTIVITY_LOG = DATA_DIR / "activity.jsonl"


def audit(event, **data):
    """Append-only activity log: every scan, decision, approval, repair and backup is recorded."""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if ACTIVITY_LOG.exists() and ACTIVITY_LOG.stat().st_size > 5_000_000:
            ACTIVITY_LOG.replace(ACTIVITY_LOG.with_suffix(".1.jsonl"))
        with open(ACTIVITY_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event, **data}, default=str) + "\n")
    except OSError as e:
        log.error("audit failed: %s", e)


def read_activity(limit=500):
    try:
        lines = ACTIVITY_LOG.read_text(encoding="utf-8").splitlines()[-limit:]
        return [json.loads(l) for l in lines if l.strip()]
    except (OSError, ValueError):
        return []


DEFAULT_SETTINGS = {"theme": "dark", "language": "English", "schedule": "Off", "notifications": True,
                    "share_nothing": True, "report_dir": str(DEFAULT_REPORT_DIR), "keep_history": 50,
                    "min_file_age_minutes": 60,
                    "backup_dir": str(Path.home() / "PCDoctorBackups"), "use_recycle_bin_for_cleaning": True}
settings_store = JsonStore("settings.json", DEFAULT_SETTINGS)
scan_history = JsonStore("scan_history.json", [])
repair_history = JsonStore("repair_history.json", [])
later_store = JsonStore("repair_later.json", [])
