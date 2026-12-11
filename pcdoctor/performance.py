"""Process monitor and startup manager with protection against breaking Windows, security or HP hardware services."""
import os
import re
import time

from .core import IS_WINDOWS, log

try:
    import psutil
except ImportError:
    psutil = None

CRITICAL = {"system", "system idle process", "registry", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe", "lsaiso.exe",
            "svchost.exe", "dwm.exe", "fontdrvhost.exe", "explorer.exe", "sihost.exe", "ctfmon.exe", "msmpeng.exe", "nissrv.exe", "securityhealthservice.exe",
            "securityhealthsystray.exe", "memory compression", "audiodg.exe", "spoolsv.exe", "taskhostw.exe", "runtimebroker.exe", "searchindexer.exe"}
SECURITY_HP = re.compile(r"defender|securityhealth|windows security|msmpeng|mpcmdrun|\bhp\b|hewlett|hpwmi|hpsupport|hpcommon|hpsystem|hpquick|hpnotif|hphotkey|hpaudio|hp ", re.I)


def prime():
    if psutil:
        psutil.cpu_percent(None)
        for p in psutil.process_iter():
            try:
                p.cpu_percent(None)
            except psutil.Error:
                pass


def top_processes(n=40, key="cpu"):
    if not psutil:
        return []
    rows, ncpu = [], psutil.cpu_count() or 1
    for p in psutil.process_iter(["pid", "name", "memory_info"]):
        try:
            rows.append({"pid": p.info["pid"], "name": p.info["name"] or "?", "cpu": p.cpu_percent(None) / ncpu,
                         "mem": (p.info["memory_info"].rss if p.info["memory_info"] else 0) / 1048576})
        except psutil.Error:
            continue
    rows.sort(key=lambda r: -r["cpu" if key == "cpu" else "mem"])
    return rows[:n]


def process_protection(pid):
    """Return a reason string if the process must NOT be ended, else ''."""
    if not psutil:
        return "psutil not installed"
    if pid <= 4 or pid == os.getpid():
        return "This is a core system process (or PC Doctor Pro itself)."
    try:
        p = psutil.Process(pid)
        name = (p.name() or "").lower()
        exe = (p.exe() or "").lower()
    except psutil.Error:
        return "Cannot inspect this process."
    if name in CRITICAL:
        return f"{name} is a critical Windows process."
    if SECURITY_HP.search(name) or SECURITY_HP.search(exe):
        return "Security and HP hardware services are protected."
    if "\\windows\\system32\\" in exe or "\\windows\\syswow64\\" in exe:
        return "Windows system component."
    return ""


def end_process(pid):
    reason = process_protection(pid)
    if reason:
        raise PermissionError(reason)
    p = psutil.Process(pid)
    p.terminate()
    try:
        p.wait(5)
    except psutil.TimeoutExpired:
        p.kill()
    log.info("ended process %s", pid)


# ---------------------------------------------------------------- startup manager (registry Run keys)
def _sources():
    import winreg
    ap = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved"
    return [("User", winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", ap + r"\Run"),
            ("All users", winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Run", ap + r"\Run"),
            ("All users (32-bit)", winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Run", ap + r"\Run32")]


def startup_protected(name, command):
    return bool(SECURITY_HP.search(name or "") or SECURITY_HP.search(command or ""))


def list_startup():
    if not IS_WINDOWS:
        return []
    import winreg
    out = []
    for scope, hive, run_key, ap_key in _sources():
        try:
            rk = winreg.OpenKey(hive, run_key)
        except OSError:
            continue
        try:
            ak = winreg.OpenKey(hive, ap_key)
        except OSError:
            ak = None
        for i in range(winreg.QueryInfoKey(rk)[1]):
            name, cmd, _ = winreg.EnumValue(rk, i)
            enabled = True
            if ak:
                try:
                    data = winreg.QueryValueEx(ak, name)[0]
                    enabled = not (data[0] & 1)
                except OSError:
                    pass
            out.append({"name": name, "command": str(cmd), "scope": scope, "enabled": enabled, "protected": startup_protected(name, str(cmd)),
                        "hive": hive, "ap_key": ap_key})
    return out


def set_startup_enabled(entry, enabled):
    """Uses Windows' own StartupApproved mechanism (what Task Manager does) - reversible, nothing is deleted."""
    import struct
    import winreg
    if startup_protected(entry["name"], entry["command"]):
        raise PermissionError("Security and HP hardware startup items are protected.")
    try:
        k = winreg.CreateKeyEx(entry["hive"], entry["ap_key"], 0, winreg.KEY_SET_VALUE)
    except PermissionError:
        raise PermissionError("Administrator rights are required for all-users startup items.")
    if enabled:
        data = b"\x02" + b"\x00" * 11
    else:
        ft = int((time.time() + 11644473600) * 10_000_000)
        data = b"\x03\x00\x00\x00" + struct.pack("<Q", ft)
    winreg.SetValueEx(k, entry["name"], 0, winreg.REG_BINARY, data)
    log.info("startup %s -> %s", entry["name"], enabled)
