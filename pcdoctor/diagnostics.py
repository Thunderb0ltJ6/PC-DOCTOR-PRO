"""Real Windows diagnostics. Every check returns Result objects; unavailable checks are labelled, never faked."""
import os
import platform
import re
from datetime import datetime

from . import parsers
from .core import IS_MAC, IS_WINDOWS, is_admin, log, ps, ps_json, run
from .models import FAIL, PASS, SKIPPED, STAGES, UNSUPPORTED, WARN, Result, health_score, unsupported

try:
    import psutil
except ImportError:  # the app still starts; live checks are marked unavailable
    psutil = None

SYS_DRIVE = os.environ.get("SystemDrive", "C:")
NEEDS_WINDOWS = "Windows-only check (this computer is not running Windows)."


def _gb(n):
    return f"{(n or 0) / 1024 ** 3:.1f} GB"


def _list(v):
    return v if isinstance(v, list) else ([] if v is None else [v])


# ------------------------------------------------------------------ stage 1: system information
def gather_system_info(cancel=None):
    import platform
    info = {"os": platform.platform(), "manufacturer": "", "model": "", "cpu": platform.processor(), "ram_gb": 0.0,
            "gpus": [], "disks": [], "build": "", "edition": "", "display_version": "", "arch": platform.machine(),
            "bios": "", "uptime_hours": None, "cores": None, "threads": None, "is_windows": IS_WINDOWS}
    if psutil:
        import time
        info["uptime_hours"] = round((time.time() - psutil.boot_time()) / 3600, 1)
        info["cores"], info["threads"] = psutil.cpu_count(logical=False), psutil.cpu_count()
        info["ram_gb"] = round(psutil.virtual_memory().total / 1024 ** 3, 1)
    if not IS_WINDOWS:
        try:
            if IS_MAC:
                info["os"] = "macOS " + platform.mac_ver()[0]
            else:
                info["os"] = platform.freedesktop_os_release().get("PRETTY_NAME", info["os"])
                for k, f in (("manufacturer", "sys_vendor"), ("model", "product_name"), ("bios", "bios_version")):
                    try:
                        info[k] = open(f"/sys/devices/virtual/dmi/id/{f}").read().strip()
                    except OSError:
                        pass
        except Exception:  # noqa
            pass
        return info
    rows = ps_json(r'''$ErrorActionPreference='SilentlyContinue';
$cs=Get-CimInstance Win32_ComputerSystem; $os=Get-CimInstance Win32_OperatingSystem; $cpu=Get-CimInstance Win32_Processor | Select-Object -First 1; $b=Get-CimInstance Win32_BIOS;
[pscustomobject]@{Manufacturer=$cs.Manufacturer;Model=$cs.Model;Ram=$cs.TotalPhysicalMemory;OS=$os.Caption;Build=$os.BuildNumber;Arch=$os.OSArchitecture;
CPU=$cpu.Name;Cores=$cpu.NumberOfCores;Threads=$cpu.NumberOfLogicalProcessors;BIOS=$b.SMBIOSBIOSVersion;
GPUs=@(Get-CimInstance Win32_VideoController | ForEach-Object {[pscustomobject]@{Name=$_.Name;Driver=$_.DriverVersion;Date=$(if($_.DriverDate){$_.DriverDate.ToString('s')});Status=$_.Status;Err=$_.ConfigManagerErrorCode;VRAM=$_.AdapterRAM}});
Disks=@(Get-PhysicalDisk | ForEach-Object {[pscustomobject]@{Name=$_.FriendlyName;Media=[string]$_.MediaType;Size=$_.Size}})}''', timeout=60, cancel=cancel)
    if rows:
        r = rows[0]
        info.update(manufacturer=r.get("Manufacturer") or "", model=r.get("Model") or "", os=r.get("OS") or info["os"],
                    build=str(r.get("Build") or ""), arch=r.get("Arch") or info["arch"], cpu=r.get("CPU") or info["cpu"],
                    bios=r.get("BIOS") or "", gpus=_list(r.get("GPUs")), disks=_list(r.get("Disks")))
        if r.get("Ram"):
            info["ram_gb"] = round(r["Ram"] / 1024 ** 3, 1)
        info["cores"], info["threads"] = r.get("Cores") or info["cores"], r.get("Threads") or info["threads"]
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion")
        get = lambda n: winreg.QueryValueEx(k, n)[0]  # noqa: E731
        info["display_version"] = str(get("DisplayVersion")) if _has(k, "DisplayVersion") else ""
        info["edition"] = str(get("EditionID"))
        info["build"] = f"{get('CurrentBuild')}.{get('UBR')}"
    except Exception as e:  # noqa
        log.info("registry version read failed: %s", e)
    return info


def _has(key, name):
    import winreg
    try:
        winreg.QueryValueEx(key, name); return True
    except OSError:
        return False


def check_sysinfo(info):
    if not info.get("is_windows"):
        return Result("sysinfo", "Operating system", PASS, f"{info.get('os')} ({info.get('arch')})", stage=1)
    major = int((info.get("build") or "0").split(".")[0] or 0)
    name = f'{info["os"]} {info.get("display_version", "")} (build {info.get("build")})'.strip()
    if 0 < major < 19041:
        return Result("sysinfo", "Windows version", FAIL, f"{name}: this Windows version is no longer supported.", code="OLD_WINDOWS", stage=1,
                      recommendation="Upgrade to a supported Windows release.")
    if 19041 <= major < 22000:
        return Result("sysinfo", "Windows version", WARN, f"{name}: Windows 10.", code="WIN10_EOS", stage=1,
                      details="Microsoft ended mainstream Windows 10 support on 14 October 2025. Only devices enrolled in Extended Security Updates (ESU) keep receiving security updates.",
                      recommendation="Upgrade to Windows 11 if the PC is eligible, or enrol in ESU.")
    return Result("sysinfo", "Windows version", PASS, name, stage=1)


# ------------------------------------------------------------------ stage 2: CPU / RAM
def check_cpu_ram(info, cancel=None):
    if psutil is None:
        return unsupported("cpu_ram", "CPU and RAM", "The 'psutil' package is not installed (pip install psutil).", 2)
    cpu = psutil.cpu_percent(interval=2.0)
    vm = psutil.virtual_memory()
    f = psutil.cpu_freq()
    lines = [f"CPU: {info.get('cpu')}", f"Cores/threads: {info.get('cores')}/{info.get('threads')}",
             f"CPU load (2 s sample): {cpu:.0f}%", f"Clock: {f.current:.0f} MHz (max {f.max:.0f})" if f else "Clock: n/a",
             f"RAM: {_gb(vm.used)} used of {_gb(vm.total)} ({vm.percent:.0f}%)"]
    if IS_WINDOWS:
        mem = ps_json("Get-CimInstance Win32_PhysicalMemory | Select-Object Manufacturer,Speed,Capacity,DeviceLocator,PartNumber", cancel=cancel)
        for m in _list(mem):
            lines.append(f"  Slot {m.get('DeviceLocator')}: {_gb(m.get('Capacity'))} {m.get('Speed')} MHz {m.get('Manufacturer') or ''} {str(m.get('PartNumber') or '').strip()}")
    st, summ, code, rec = PASS, f"CPU {cpu:.0f}%, RAM {vm.percent:.0f}% in use.", "", ""
    if vm.percent >= 90:
        st, code, rec = WARN, "HIGH_RAM", "Close memory-heavy programs; check the Performance Center for the top processes."
        summ = f"Memory pressure is high ({vm.percent:.0f}% in use)."
    elif cpu >= 90:
        st, code, rec = WARN, "HIGH_CPU", "Check the Performance Center for the process using the CPU."
        summ = f"CPU load is high ({cpu:.0f}%)."
    return Result("cpu_ram", "CPU and RAM", st, summ, "\n".join(lines), code, rec, stage=2, data={"cpu": cpu, "ram": vm.percent})


def check_ram_test():
    if not IS_WINDOWS:
        return unsupported("ram_test", "Memory diagnostic result", NEEDS_WINDOWS, 2)
    rows = ps_json('''Get-WinEvent -FilterHashtable @{LogName='System';ProviderName='Microsoft-Windows-MemoryDiagnostics-Results'} -MaxEvents 1 -ErrorAction SilentlyContinue |
Select-Object @{n='Time';e={$_.TimeCreated.ToString('s')}},Id,Message''')
    if not rows:
        return Result("ram_test", "Memory diagnostic result", SKIPPED, "No Windows Memory Diagnostic result exists yet, so RAM is untested.", stage=2,
                      code="RAM_UNTESTED", recommendation="Run 'Windows Memory Diagnostic' (restarts the PC), then rescan.")
    m = (rows[0].get("Message") or "")
    if "no errors" in m.lower():
        return Result("ram_test", "Memory diagnostic result", PASS, f"Last test ({rows[0].get('Time')}) detected no errors.", m, stage=2)
    if "problem" in m.lower() or "error" in m.lower():
        return Result("ram_test", "Memory diagnostic result", FAIL, f"Last test ({rows[0].get('Time')}) reported memory errors.", m, "RAM_ERRORS", stage=2,
                      recommendation="Test each RAM module separately and replace faulty memory. Back up your data.")
    return Result("ram_test", "Memory diagnostic result", WARN, "Result not recognised.", m, stage=2, limited=True)


# ------------------------------------------------------------------ stage 3: storage
def _storage_unix(cancel=None):
    import shutil
    if IS_MAC:
        out = run(["diskutil", "info", "/"], timeout=30, cancel=cancel).out
        m = re.search(r"SMART Status:\s*(.+)", out)
        if not m:
            return Result("storage", "Drive health", PASS, "macOS did not report SMART status for the boot drive (common for Apple Silicon internal storage).", stage=3, limited=True)
        st = m.group(1).strip()
        if "fail" in st.lower():
            return Result("storage", "Drive health", FAIL, f"SMART status: {st}", out, "STORAGE_WARN", "Back up your files now and replace the drive.", stage=3)
        return Result("storage", "Drive health", PASS, f"SMART status: {st}", stage=3, limited=True)
    if not shutil.which("smartctl"):
        return Result("storage", "Drive health", UNSUPPORTED, "Drive health needs 'smartmontools' (sudo apt install smartmontools) and root rights.", stage=3)
    lines, worst = [], PASS
    for ln in run(["lsblk", "-dno", "NAME,TYPE"], timeout=15).out.splitlines():
        p = ln.split()
        if len(p) == 2 and p[1] == "disk":
            r = run(["smartctl", "-H", f"/dev/{p[0]}"], timeout=60, cancel=cancel).out
            verdict = "FAILED" if "FAILED" in r else "PASSED" if "PASSED" in r or "OK" in r else "unknown (needs root?)"
            lines.append(f"/dev/{p[0]}: SMART {verdict}")
            if verdict == "FAILED":
                worst = FAIL
    if not lines:
        return Result("storage", "Drive health", UNSUPPORTED, "No physical disks reported.", stage=3)
    limited = any("unknown" in l for l in lines)
    return Result("storage", "Drive health", worst, "A drive reports SMART failure." if worst == FAIL else "SMART overall health reported no failure.", "\n".join(lines),
                  "STORAGE_WARN" if worst == FAIL else "", "Back up now and replace the drive." if worst == FAIL else ("Run as root for full SMART results." if limited else ""), stage=3, limited=limited and worst == PASS)


def check_storage(cancel=None):
    if not IS_WINDOWS:
        return _storage_unix(cancel)
    disks = ps_json(r'''$ErrorActionPreference='SilentlyContinue';
Get-PhysicalDisk | ForEach-Object { $r = $_ | Get-StorageReliabilityCounter;
[pscustomobject]@{Name=$_.FriendlyName;Manufacturer=$_.Manufacturer;Model=$_.Model;Media=[string]$_.MediaType;Bus=[string]$_.BusType;Size=$_.Size;
Health=[string]$_.HealthStatus;Op=(@($_.OperationalStatus) -join ',');Temp=$r.Temperature;Wear=$r.Wear;PowerOn=$r.PowerOnHours;ReadErr=$r.ReadErrorsUncorrected;WriteErr=$r.WriteErrorsUncorrected}}''', cancel=cancel)
    if disks is None:
        return unsupported("storage", "Drive health", "Windows Storage module did not respond.", 3, rec="Run as administrator and retry.")
    pred = ps_json("Get-CimInstance -Namespace root/wmi -ClassName MSStorageDriver_FailurePredictStatus | Select-Object InstanceName,PredictFailure", cancel=cancel)
    predicted = any(bool(p.get("PredictFailure")) for p in _list(pred))
    smart_seen = bool(pred)
    status, lines, issues, limited = PASS, [], [], False
    for d in disks:
        counters = [d.get(k) for k in ("Temp", "Wear", "PowerOn", "ReadErr", "WriteErr")]
        no_counters = all(c is None for c in counters)
        limited = limited or (no_counters and not smart_seen)
        lines.append(f"{d.get('Name')} [{d.get('Media')}, {d.get('Bus')}] {_gb(d.get('Size'))} - Windows health: {d.get('Health')} / {d.get('Op')}")
        lines.append("   Temp {}C | Wear {}% | Power-on {} h | Uncorrected read/write errors {}/{}".format(
            *["n/a" if v is None else v for v in counters]) if not no_counters else "   Reliability counters not available for this drive (run as administrator or the drive does not expose them).")
        if d.get("Health") not in ("Healthy", ""):
            issues.append(f"{d.get('Name')}: Windows reports '{d.get('Health')}'."); status = FAIL if d.get("Health") == "Unhealthy" else max(status, WARN, key=[PASS, WARN, FAIL].index)
        if d.get("Op") not in ("OK", ""):
            issues.append(f"{d.get('Name')}: operational status '{d.get('Op')}'."); status = status if status == FAIL else WARN
        if (d.get("Wear") or 0) >= 80:
            issues.append(f"{d.get('Name')}: SSD wear {d['Wear']}%."); status = status if status == FAIL else WARN
        if (d.get("Temp") or 0) >= 70:
            issues.append(f"{d.get('Name')}: temperature {d['Temp']} C."); status = status if status == FAIL else WARN
        if (d.get("ReadErr") or 0) > 0 or (d.get("WriteErr") or 0) > 0:
            issues.append(f"{d.get('Name')}: uncorrected read/write errors recorded."); status = status if status == FAIL else WARN
    if predicted:
        issues.append("A drive reports that failure is predicted (SMART)."); status = FAIL
    lines.append("SMART failure-prediction: " + ("FAILURE PREDICTED" if predicted else "no failure predicted" if smart_seen else "not available on this system"))
    if not disks:
        return unsupported("storage", "Drive health", "No physical disks were reported by Windows.", 3)
    summ = "; ".join(issues) if issues else (f"{len(disks)} drive(s) report no problems" + (" (limited detail: Windows status only)." if limited else "."))
    return Result("storage", "Drive health", status, summ, "\n".join(lines), "STORAGE_WARN" if status != PASS else "", stage=3, limited=limited and status == PASS,
                  recommendation="Back up your files now and test the drive with the manufacturer's tool." if status != PASS else
                  ("Run as administrator for detailed reliability counters." if limited else ""), data={"disks": disks})


def check_volumes():
    if psutil is None:
        return unsupported("volumes", "Free space", "The 'psutil' package is not installed.", 3)
    lines, worst = [], PASS
    for p in psutil.disk_partitions(all=False):
        if "cdrom" in p.opts or not p.fstype:
            continue
        try:
            u = psutil.disk_usage(p.mountpoint)
        except OSError:
            lines.append(f"{p.mountpoint} cannot be read."); worst = WARN; continue
        free = 100 - u.percent
        lines.append(f"{p.mountpoint:<6} {_gb(u.total)} total, {_gb(u.free)} free ({free:.0f}%)")
        if free < 5:
            worst = FAIL
        elif free < 10 and worst != FAIL:
            worst = WARN
    return Result("volumes", "Free space", worst, "Low free space detected." if worst != PASS else "Free space is adequate.", "\n".join(lines),
                  "LOW_SPACE" if worst != PASS else "", "Use the Cleaner to free space." if worst != PASS else "", stage=3)


def _need_admin(rid, title, stage):
    return unsupported(rid, title, "Needs administrator rights.", stage, rec="Restart PC Doctor Pro as administrator.")


def check_chkdsk(cancel=None, on_output=None):
    if not IS_WINDOWS:
        return unsupported("chkdsk", "File system check", NEEDS_WINDOWS, 3)
    if not is_admin():
        return _need_admin("chkdsk", f"File system check ({SYS_DRIVE})", 3)
    r = run(["chkdsk.exe", SYS_DRIVE, "/scan"], timeout=3600, cancel=cancel, on_output=on_output)
    if r.cancelled:
        return Result("chkdsk", "File system check", SKIPPED, "Cancelled.", stage=3)
    return parsers.parse_chkdsk(r.out, r.rc, SYS_DRIVE)


# ------------------------------------------------------------------ stages 4 & 5: Windows integrity
def check_sfc(cancel=None, on_output=None, repair=False):
    if not IS_WINDOWS:
        return unsupported("sfc", "System File Checker", NEEDS_WINDOWS, 4)
    if not is_admin():
        return _need_admin("sfc", "System File Checker", 4)
    r = run(["sfc.exe", "/scannow" if repair else "/verifyonly"], timeout=7200, cancel=cancel, on_output=on_output)
    if r.cancelled:
        return Result("sfc", "System File Checker", SKIPPED, "Cancelled.", stage=4)
    return parsers.parse_sfc(r.out, r.rc, verify_only=not repair)


def check_dism(mode="CheckHealth", cancel=None, on_output=None):
    if not IS_WINDOWS:
        return unsupported("dism_check", "DISM", NEEDS_WINDOWS, 5)
    if not is_admin():
        return _need_admin("dism_check", f"DISM {mode}", 5)
    r = run(["dism.exe", "/Online", "/Cleanup-Image", f"/{mode}"], timeout=7200, cancel=cancel, on_output=on_output)
    if r.cancelled:
        return Result("dism_check", f"DISM {mode}", SKIPPED, "Cancelled.", stage=5)
    return parsers.parse_dism(r.out, r.rc, title=f"Component store health (DISM {mode})")


def check_component_store(cancel=None, on_output=None):
    if not IS_WINDOWS:
        return unsupported("component_store", "Component store analysis", NEEDS_WINDOWS, 5)
    if not is_admin():
        return _need_admin("component_store", "Component store analysis", 5)
    r = run(["dism.exe", "/Online", "/Cleanup-Image", "/AnalyzeComponentStore"], timeout=1800, cancel=cancel, on_output=on_output)
    return parsers.parse_component_store(r.out)


# ------------------------------------------------------------------ stage 6: security
def check_defender(cancel=None):
    if not IS_WINDOWS:
        return unsupported("defender", "Microsoft Defender", NEEDS_WINDOWS, 6)
    rows = ps_json("Get-MpComputerStatus | Select-Object AntivirusEnabled,AMServiceEnabled,RealTimeProtectionEnabled,BehaviorMonitorEnabled,AntivirusSignatureAge,QuickScanAge,FullScanAge,IsTamperProtected,AMProductVersion", cancel=cancel)
    if not rows:
        av = ps_json("Get-CimInstance -Namespace root/SecurityCenter2 -ClassName AntiVirusProduct | Select-Object displayName,productState", cancel=cancel)
        if av:
            names = ", ".join(a.get("displayName", "?") for a in av)
            return Result("defender", "Antivirus protection", PASS, f"Microsoft Defender is not reporting; registered antivirus: {names}.", stage=6, limited=True,
                          details="PC Doctor Pro can only read detailed status from Microsoft Defender.")
        return Result("defender", "Antivirus protection", FAIL, "No antivirus product is reporting protection.", stage=6, code="NO_AV",
                      recommendation="Turn on Microsoft Defender or install a reputable antivirus.")
    d = rows[0]
    issues = []
    if not d.get("RealTimeProtectionEnabled"):
        issues.append("Real-time protection is OFF.")
    if (d.get("AntivirusSignatureAge") or 0) > 7:
        issues.append(f"Virus definitions are {d['AntivirusSignatureAge']} days old.")
    qs = d.get("QuickScanAge")
    if qs is not None and 30 < qs < 4294967295:
        issues.append(f"Last quick scan was {qs} days ago.")
    threats = ps_json("Get-MpThreat | Select-Object ThreatName,SeverityID,IsActive", cancel=cancel)
    active = [t for t in _list(threats) if t.get("IsActive")]
    if active:
        issues.append(f"{len(active)} ACTIVE threat(s): " + ", ".join(str(t.get("ThreatName")) for t in active[:5]))
    det = "\n".join(f"{k}: {v}" for k, v in d.items())
    code = "THREAT_ACTIVE" if active else "DEFENDER_OFF" if not d.get("RealTimeProtectionEnabled") else "DEFENDER_SIG_OLD" if (d.get("AntivirusSignatureAge") or 0) > 7 else ""
    st = FAIL if (active or not d.get("RealTimeProtectionEnabled")) else WARN if issues else PASS
    return Result("defender", "Microsoft Defender", st, " ".join(issues) or "Real-time protection is on and definitions are current.", det, code, stage=6,
                  recommendation={"THREAT_ACTIVE": "Open Security Center and review threat details.", "DEFENDER_OFF": "Turn real-time protection on.",
                                  "DEFENDER_SIG_OLD": "Update security intelligence (needs internet)."}.get(code, ""))


def check_firewall(cancel=None):
    if not IS_WINDOWS:
        return unsupported("firewall", "Windows Firewall", NEEDS_WINDOWS, 6)
    rows = ps_json("Get-NetFirewallProfile | Select-Object Name,Enabled", cancel=cancel)
    if rows is None:
        return unsupported("firewall", "Windows Firewall", "Firewall status could not be read.", 6)
    off = [r["Name"] for r in rows if not r.get("Enabled")]
    return Result("firewall", "Windows Firewall", WARN if off else PASS, f"Firewall is OFF for: {', '.join(off)}." if off else "Firewall is on for all profiles.",
                  "\n".join(f"{r['Name']}: {'on' if r.get('Enabled') else 'OFF'}" for r in rows), "FIREWALL_OFF" if off else "", stage=6,
                  recommendation="Turn the firewall back on in Windows Security (PC Doctor Pro never disables it)." if off else "")


SUSP_PATHS = ("\\appdata\\local\\temp", "\\windows\\temp", "\\users\\public\\", "\\downloads\\", "\\$recycle.bin")
SUSP_TOKENS = ("mshta", "wscript", "regsvr32", "-enc ", "-encodedcommand", "frombase64string", "bitsadmin", "certutil -urlcache", "http://", "https://", "iex(", "downloadstring")
SCRIPT_EXT = (".vbs", ".vbe", ".js", ".jse", ".wsf", ".hta", ".ps1", ".bat", ".cmd")
PUA_WORDS = ("driver updater", "registry cleaner", "registry optimizer", "pc optimizer", "pc booster", "toolbar", "search protect", "web companion", "coupon")


def suspicious_reasons(command):
    c = (command or "").lower()
    out = [f"runs from {p.strip(chr(92))}" for p in SUSP_PATHS if p in c]
    out += [f"uses '{t.strip()}'" for t in SUSP_TOKENS if t in c]
    out += [f"launches a {e} script" for e in SCRIPT_EXT if c.rstrip('" ').endswith(e)]
    return out


def exe_from_command(cmd):
    cmd = (cmd or "").strip()
    if cmd.startswith('"'):
        return cmd[1:].split('"')[0]
    m = re.match(r"(.+?\.(?:exe|bat|cmd|com|ps1|vbs))", cmd, re.I)
    return m.group(1) if m else cmd.split(" ")[0]


def check_startup_security(cancel=None):
    if not IS_WINDOWS:
        return unsupported("startup_sec", "Startup and scheduled task review", NEEDS_WINDOWS, 6)
    startup = _list(ps_json("Get-CimInstance Win32_StartupCommand | Select-Object Name,Command,Location,User", cancel=cancel))
    tasks = _list(ps_json(r'''Get-ScheduledTask | Where-Object { $_.TaskPath -notlike '\Microsoft\*' -and $_.State -ne 'Disabled' } | ForEach-Object {
$a=$_.Actions | Select-Object -First 1; [pscustomobject]@{Name=$_.TaskName;Command=(($a.Execute + ' ' + $a.Arguments).Trim())}}''', cancel=cancel))
    items = [("Startup", s.get("Name"), s.get("Command")) for s in startup] + [("Task", t.get("Name"), t.get("Command")) for t in tasks]
    exes = sorted({exe_from_command(c) for _, _, c in items if c})
    sigs = {s["Path"]: s for s in _list(ps_json(
        r'''$env:PCD_PATHS -split "`n" | Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Leaf) } | ForEach-Object {
$s=Get-AuthenticodeSignature -LiteralPath $_; [pscustomobject]@{Path=$_;Status=[string]$s.Status;Signer=[string]$s.SignerCertificate.Subject}}''',
        timeout=180, cancel=cancel, env={"PCD_PATHS": "\n".join(exes)})) if s.get("Path")}
    flagged, lines = [], []
    for kind, name, cmd in items:
        why = suspicious_reasons(cmd)
        sig = sigs.get(exe_from_command(cmd))
        if sig and sig.get("Status") not in ("Valid",) and ("\\users\\" in (cmd or "").lower() or "\\programdata\\" in (cmd or "").lower()):
            why.append("program is not digitally signed")
        if why:
            flagged.append((kind, name, cmd, why))
    for k, n, c, w in flagged:
        lines.append(f"[{k}] {n}\n    {c}\n    needs review: {', '.join(w)}")
    # unknown/PUA by name (heuristic) from installed-programs registry keys
    pua = []
    try:
        import winreg
        for hive, sub in ((winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"), (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall")):
            root = winreg.OpenKey(hive, sub)
            for i in range(winreg.QueryInfoKey(root)[0]):
                try:
                    nm = winreg.QueryValueEx(winreg.OpenKey(root, winreg.EnumKey(root, i)), "DisplayName")[0]
                except OSError:
                    continue
                if any(w in nm.lower() for w in PUA_WORDS):
                    pua.append(nm)
    except Exception:
        pass
    if pua:
        lines.append("Possibly unwanted programs (name-based heuristic, review manually): " + "; ".join(sorted(set(pua))))
    ext = []
    conns = []
    try:
        conns = psutil.net_connections(kind="inet") if psutil else []
    except Exception:  # access denied on some systems
        pass
    if conns:
        for c in conns:
            if c.status == "ESTABLISHED" and c.raddr and not c.raddr.ip.startswith(("127.", "10.", "192.168.", "::1", "fe80")) and c.pid:
                try:
                    exe = psutil.Process(c.pid).exe()
                except (psutil.Error, OSError):
                    continue
                if suspicious_reasons(exe):
                    ext.append(f"{os.path.basename(exe)} -> {c.raddr.ip}:{c.raddr.port} ({', '.join(suspicious_reasons(exe))})")
    if ext:
        lines.append("Unusual network connections:\n  " + "\n  ".join(ext[:10]))
    st = WARN if (flagged or pua or ext) else PASS
    return Result("startup_sec", "Startup, task and connection review", st,
                  f"{len(flagged)} startup/task item(s), {len(pua)} possibly unwanted program(s), {len(ext)} unusual connection(s) need review." if st == WARN
                  else f"Reviewed {len(items)} startup/task items - nothing suspicious found.", "\n".join(lines), "SUSPICIOUS_ITEMS" if st == WARN else "", stage=6,
                  recommendation="These are heuristics, not proof of malware. Review each item; run a Defender scan if unsure." if st == WARN else "")


# ------------------------------------------------------------------ stage 7: network
def _network_unix(cancel=None):
    import socket
    p = run(["ping", "-c", "4", "-W", "2", "8.8.8.8"], timeout=30, cancel=cancel)
    if p.error:
        return Result("network", "Network", SKIPPED, "The 'ping' tool is not available, so the connection test could not run.", p.error, stage=7, data={"needs_internet": True})
    ping = parsers.parse_ping(p.out, p.rc)
    try:
        socket.setdefaulttimeout(5); socket.gethostbyname("google.com"); dns = True
    except OSError:
        dns = False
    det = [f"Ping 8.8.8.8: loss {ping['loss']}%, avg {ping['avg']} ms" if ping["loss"] is not None else f"Ping 8.8.8.8: {'reply' if ping['reachable'] else 'no reply'}", f"DNS lookup google.com: {'OK' if dns else 'FAILED'}"]
    if not ping["reachable"] and not dns:
        return Result("network", "Network", SKIPPED if "unreachable" in p.out.lower() else FAIL, "No internet connectivity detected (offline?).", "\n".join(det), "NET_DOWN", stage=7, data={"needs_internet": True})
    if ping["loss"]:
        return Result("network", "Network", WARN, f"Packet loss detected ({ping['loss']}%).", "\n".join(det), "NET_LOSS", stage=7, data={"needs_internet": True})
    if not dns:
        return Result("network", "Network", WARN, "Internet reachable but DNS lookups fail.", "\n".join(det), "NET_DNS", stage=7, data={"needs_internet": True})
    return Result("network", "Network", PASS, "Internet and DNS are working.", "\n".join(det), stage=7, data={"needs_internet": True})


def check_network(cancel=None):
    if not IS_WINDOWS:
        return _network_unix(cancel)
    up = ps_json("Get-NetAdapter | Where-Object Status -eq 'Up' | Select-Object Name,InterfaceDescription,LinkSpeed", cancel=cancel)
    if not up:
        return Result("network", "Network", SKIPPED, "No active network adapter - internet tests skipped (offline).", stage=7, data={"needs_internet": True})
    ping = parsers.parse_ping((p := run(["ping.exe", "-n", "4", "8.8.8.8"], timeout=30, cancel=cancel)).out, p.rc)
    dns = parsers.parse_nslookup(run(["nslookup.exe", "google.com"], timeout=30, cancel=cancel).out)
    det = [f"Adapter: {a.get('Name')} - {a.get('InterfaceDescription')} ({a.get('LinkSpeed')})" for a in up]
    det.append(f"Ping 8.8.8.8: loss {ping['loss']}%, avg {ping['avg']} ms" if ping["loss"] is not None else f"Ping 8.8.8.8: {'reply received' if ping['reachable'] else 'no reply'}")
    det.append(f"DNS lookup google.com: {'OK' if dns else 'FAILED'}")
    if not ping["reachable"] and not dns:
        st, code, summ, rec = FAIL, "NET_DOWN", "No internet connectivity detected.", "Restart router/modem, then run the Network Repair Wizard."
    elif not ping["reachable"]:
        st, code, summ, rec = WARN, "NET_ICMP", "DNS works but ping is blocked (often normal on some networks).", ""
    elif ping["loss"]:
        st, code, summ, rec = WARN, "NET_LOSS", f"Packet loss detected ({ping['loss']}%).", "Move closer to the router or check the cable; test another network."
    elif not dns:
        st, code, summ, rec = WARN, "NET_DNS", "Internet reachable but DNS lookups fail.", "Flush the DNS cache or switch DNS servers."
    else:
        st, code, summ, rec = PASS, "", "Internet and DNS are working.", ""
    return Result("network", "Network", st, summ, "\n".join(det), code, rec, stage=7, data={"needs_internet": True})


# ------------------------------------------------------------------ stage 8: devices / drivers
CM_ERRORS = {1: "not configured correctly", 10: "cannot start", 12: "cannot find free resources", 14: "needs a restart", 18: "reinstall the drivers",
             19: "registry problem", 21: "being removed", 24: "not present/working", 28: "drivers not installed", 31: "not working properly",
             32: "driver disabled", 33: "cannot determine resources", 34: "needs manual configuration", 35: "BIOS problem", 37: "driver returned failure",
             39: "driver corrupt or missing", 40: "registry access problem", 41: "driver loaded but device not found", 43: "Windows stopped it (reported problems)",
             44: "stopped by an application", 45: "not connected", 52: "driver signature cannot be verified"}


def check_devices(classes=None, rid="devices", title="Devices and drivers", stage=8, cancel=None):
    if not IS_WINDOWS:
        return unsupported(rid, title, NEEDS_WINDOWS, stage)
    rows = ps_json("Get-CimInstance Win32_PnPEntity | Where-Object { $_.ConfigManagerErrorCode -ne 0 -and $_.ConfigManagerErrorCode -ne 22 } | Select-Object Name,PNPClass,ConfigManagerErrorCode", cancel=cancel)
    if rows is None:
        return unsupported(rid, title, "Device list could not be read.", stage)
    if classes:
        rows = [r for r in rows if str(r.get("PNPClass", "")).lower() in classes]
    det = [f"{r.get('Name') or 'Unknown device'} [{r.get('PNPClass')}] code {r.get('ConfigManagerErrorCode')}: {CM_ERRORS.get(r.get('ConfigManagerErrorCode'), 'problem reported')}" for r in rows]
    return Result(rid, title, WARN if rows else PASS, f"{len(rows)} device(s) report a problem." if rows else "No device errors reported.", "\n".join(det),
                  "DEVICE_ERRORS" if rows else "", "Open Device Manager, check each device and install the driver from the PC maker (HP Support for HP PCs)." if rows else "", stage=stage)


# ------------------------------------------------------------------ stage 9: event log
EVENT_KB = [  # (provider contains, id, kind, meaning, cause, solution, serious)
    ("kernel-power", 41, "Unexpected shutdown", "The PC restarted without a clean shutdown.", "Power loss, overheating, driver/hardware fault.", "Check power supply/battery, temperatures and recent driver updates.", True),
    ("wer-systemerrorreporting", 1001, "Blue screen", "Windows recovered from a blue-screen crash (BugCheck).", "Driver or hardware fault.", "Note the stop code, update/rollback the latest driver, test RAM and disk.", True),
    ("eventlog", 6008, "Unexpected shutdown", "The previous shutdown was unexpected.", "Power loss or crash.", "See Kernel-Power 41 / BugCheck events near the same time.", True),
    ("ntfs", 55, "File system corruption", "NTFS found corruption on a volume.", "Improper shutdown or failing drive.", "Back up data, run chkdsk, check drive health.", True),
    ("disk", 7, "Disk error", "A bad block was found on a disk.", "Failing drive or cable.", "Back up data immediately and test the drive.", True),
    ("disk", 11, "Disk error", "The driver detected a controller error.", "Failing drive, cable or controller.", "Back up data and test the drive/cable.", True),
    ("disk", 51, "Disk error", "An error occurred during a paging operation.", "Failing drive or cable.", "Back up data and test the drive.", True),
    ("disk", 153, "Disk retry", "A disk I/O operation was retried.", "Drive or connection issue.", "Check cables/drive health.", True),
    ("whea-logger", 18, "Hardware error", "A fatal hardware error was reported.", "CPU/RAM/PCIe hardware fault.", "Check temperatures, reseat RAM, update BIOS.", True),
    ("whea-logger", 17, "Hardware error", "A corrected hardware error occurred.", "Hardware or driver instability.", "Update BIOS/chipset drivers; monitor.", False),
    ("windowsupdateclient", 20, "Windows Update failure", "An update failed to install.", "Corrupt update files or servicing problem.", "Run the 'Windows Update problems' repair.", True),
    ("service control manager", 7000, "Service failure", "A service failed to start.", "Missing/corrupt files or dependency.", "Check the named service; reinstall the related app.", False),
    ("service control manager", 7023, "Service failure", "A service terminated with an error.", "App or driver fault.", "Check the named service.", False),
    ("service control manager", 7034, "Service crash", "A service crashed unexpectedly.", "App or driver fault.", "Update or reinstall the related app.", False),
    ("application error", 1000, "Application crash", "An application crashed.", "App bug, missing DLL or incompatible driver.", "Update/reinstall the app; run SFC/DISM if many apps crash.", False),
    ("application hang", 1002, "Application hang", "An application stopped responding.", "App bug or slow disk.", "Update the app; check disk health.", False),
    ("distributedcom", 10016, "Benign DCOM warning", "A DCOM permission warning.", "Normal Windows behaviour.", "Ignore - Microsoft documents this as harmless.", False),
]


def classify_event(provider, eid):
    p = (provider or "").lower()
    for prov, i, *rest in EVENT_KB:
        if prov in p and i == eid:
            return rest
    return ["Other", "Informational entry.", "Unknown", "No action needed unless you notice problems.", False]


def check_events(cancel=None):
    if not IS_WINDOWS:
        return unsupported("events", "Windows error history", NEEDS_WINDOWS, 9)
    allrows = []
    for log_name in ("System", "Application"):
        rows = ps_json(f'''Get-WinEvent -FilterHashtable @{{LogName='{log_name}';Level=1,2;StartTime=(Get-Date).AddDays(-14)}} -MaxEvents 100 -ErrorAction SilentlyContinue |
Select-Object @{{n='Time';e={{$_.TimeCreated.ToString('s')}}}},Id,ProviderName,LevelDisplayName,@{{n='Msg';e={{($_.Message -split "`n")[0]}}}}''', cancel=cancel)
        if rows is None:
            return unsupported("events", "Windows error history", f"The {log_name} event log could not be read.", 9, rec="Run as administrator and retry.")
        allrows += [dict(r, Log=log_name) for r in rows]
    groups = {}
    for r in allrows:
        g = groups.setdefault((r.get("ProviderName"), r.get("Id")), {"n": 0, "last": "", "msg": r.get("Msg")})
        g["n"] += 1; g["last"] = max(g["last"], r.get("Time") or "")
    lines, serious = [], []
    for (prov, eid), g in sorted(groups.items(), key=lambda kv: -kv[1]["n"]):
        kind, meaning, cause, fix, ser = classify_event(prov, eid)
        lines.append(f"{g['last']}  {prov} ID {eid} x{g['n']} - {kind}\n    {meaning} Possible cause: {cause} Suggested action: {fix}")
        if ser:
            serious.append((prov, eid, kind))
    st = WARN if serious else PASS
    summ = (f"{len(allrows)} error event(s) in 14 days; {len(serious)} serious type(s): " + ", ".join(sorted({k for _, _, k in serious}))) if serious else \
        (f"{len(allrows)} error event(s) in 14 days - none of the known serious types." if allrows else "No error events in the last 14 days.")
    return Result("events", "Windows error history", st, summ, "\n".join(lines[:25]), "EVENTS_SERIOUS" if serious else "", stage=9,
                  recommendation="Open the Error Center for per-event guidance. Most single warnings need no repair." if allrows else "")


# ------------------------------------------------------------------ stage 10: battery / power
def check_battery(cancel=None):
    if not IS_WINDOWS:
        b = psutil.sensors_battery() if psutil else None
        if b is None:
            return unsupported("battery", "Battery", "No battery detected - not applicable.", 10)
        return Result("battery", "Battery", PASS, f"Charge {b.percent:.0f}% ({'charging' if b.power_plugged else 'on battery'}). Wear data is not available on this OS.", stage=10, limited=True)
    if psutil and psutil.sensors_battery() is None:
        return unsupported("battery", "Battery", "No battery detected (desktop PC) - not applicable.", 10)
    rows = ps_json('''$ErrorActionPreference='SilentlyContinue'; $s=Get-CimInstance -Namespace root/wmi -ClassName BatteryStaticData | Select-Object -First 1;
$f=Get-CimInstance -Namespace root/wmi -ClassName BatteryFullChargedCapacity | Select-Object -First 1;
[pscustomobject]@{Design=$s.DesignedCapacity;Full=$f.FullChargedCapacity}''', cancel=cancel)
    d = (rows or [{}])[0]
    pa = run(["powercfg.exe", "/a"], timeout=30, cancel=cancel).out
    sleep = [l.strip() for l in pa.splitlines() if "Standby" in l or "Hibernate" in l]
    if not d.get("Design") or not d.get("Full"):
        return Result("battery", "Battery", WARN, "A battery exists but Windows did not report its capacity.", "\n".join(sleep), stage=10, limited=True,
                      recommendation="Generate a battery report in Battery & Power, or use the PC maker's battery test (HP PC Hardware Diagnostics).")
    wear = max(0, round(100 - d["Full"] / d["Design"] * 100))
    det = f"Design capacity {d['Design']} mWh, full-charge capacity {d['Full']} mWh, estimated wear {wear}%.\n" + "\n".join(sleep)
    st = FAIL if wear >= 60 else WARN if wear >= 30 else PASS
    return Result("battery", "Battery", st, f"Estimated battery wear {wear}%.", det, "BATTERY_WORN" if st != PASS else "", stage=10,
                  recommendation="Battery capacity is reduced; consider replacement." if st != PASS else "", data={"wear": wear})


# ------------------------------------------------------------------ extra checks used by the Repair Center
def check_service_group(rid, title, services, classes, cancel=None):
    if not IS_WINDOWS:
        return unsupported(rid, title, NEEDS_WINDOWS)
    svc = ps_json("Get-Service -Name " + ",".join(services) + " | Select-Object Name,Status", cancel=cancel) or []
    stopped = [s["Name"] for s in svc if str(s.get("Status")) not in ("4", "Running")]
    dev = check_devices(classes, rid, title)
    if stopped:
        return Result(rid, title, WARN, f"Service(s) not running: {', '.join(stopped)}. " + dev.summary, dev.details, "SERVICE_STOPPED", dev.recommendation or "Restart the service.")
    return dev


def check_activation(cancel=None):
    if not IS_WINDOWS:
        return unsupported("activation", "Windows activation", NEEDS_WINDOWS)
    rows = ps_json("Get-CimInstance SoftwareLicensingProduct | Where-Object { $_.PartialProductKey -and $_.Name -like 'Windows*' } | Select-Object Name,LicenseStatus", cancel=cancel)
    if not rows:
        return unsupported("activation", "Windows activation", "Licence status could not be read.")
    names = {0: "Unlicensed", 1: "Licensed", 2: "Out-of-box grace", 3: "Out-of-tolerance grace", 4: "Non-genuine grace", 5: "Notification", 6: "Extended grace"}
    s = rows[0].get("LicenseStatus")
    return Result("activation", "Windows activation", PASS if s == 1 else WARN, f"Licence status: {names.get(s, s)}.", rows[0].get("Name", ""), "" if s == 1 else "ACTIVATION",
                  "" if s == 1 else "Open Settings > Activation and use the troubleshooter or sign in with the Microsoft account linked to your licence.")


def check_gaming(cancel=None):
    if not IS_WINDOWS or psutil is None:
        return unsupported("gaming", "Gaming performance factors", NEEDS_WINDOWS)
    plan = run(["powercfg.exe", "/getactivescheme"], timeout=15).out.strip()
    top = sorted(psutil.process_iter(["name", "cpu_percent", "memory_percent"]), key=lambda p: p.info["memory_percent"] or 0, reverse=True)[:5]
    notes, st = [f"Active power plan: {plan}"], PASS
    if "power saver" in plan.lower():
        notes.append("Power Saver plan limits performance - choose Balanced or High performance."); st = WARN
    notes.append("Top memory users: " + ", ".join(f"{p.info['name']} ({p.info['memory_percent'] or 0:.1f}%)" for p in top))
    return Result("gaming", "Gaming performance factors", st, "Advisory checks only - no FPS gain is promised.", "\n".join(notes), "POWER_PLAN" if st == WARN else "")


# ------------------------------------------------------------------ v2: Windows Update, services, crashes, GPU, performance
ESSENTIAL_SERVICES = ("EventLog", "Winmgmt", "Dnscache", "MpsSvc", "BFE", "Schedule", "CryptSvc", "Dhcp")
BUGCHECKS = {0x0A: ("IRQL_NOT_LESS_OR_EQUAL", "a driver touched memory it should not (usually a faulty or outdated driver)"),
             0x1A: ("MEMORY_MANAGEMENT", "memory (RAM) problem or a driver - run the Windows Memory Diagnostic"),
             0x1E: ("KMODE_EXCEPTION_NOT_HANDLED", "a kernel-mode driver crashed"),
             0x3B: ("SYSTEM_SERVICE_EXCEPTION", "a driver or system service crashed"),
             0x50: ("PAGE_FAULT_IN_NONPAGED_AREA", "faulty RAM or a driver"),
             0x7A: ("KERNEL_DATA_INPAGE_ERROR", "disk or cable problem while reading memory pages - check the drive"),
             0x7E: ("SYSTEM_THREAD_EXCEPTION_NOT_HANDLED", "a driver crashed"),
             0x9F: ("DRIVER_POWER_STATE_FAILURE", "a driver failed during sleep/wake"),
             0xD1: ("DRIVER_IRQL_NOT_LESS_OR_EQUAL", "a driver (often network or graphics) - update or roll back"),
             0xF4: ("CRITICAL_OBJECT_TERMINATION", "a critical process ended - often a failing drive"),
             0x124: ("WHEA_UNCORRECTABLE_ERROR", "a hardware error (CPU, RAM, PCIe or overheating)"),
             0x133: ("DPC_WATCHDOG_VIOLATION", "a driver or firmware (often SSD firmware or storage driver) stalled")}


def check_services(cancel=None):
    if not IS_WINDOWS:
        return unsupported("services", "Essential Windows services", NEEDS_WINDOWS, 11)
    names = ",".join(f"'{n}'" for n in ESSENTIAL_SERVICES)  # fixed constants, never user input
    rows = ps_json(f"Get-CimInstance Win32_Service | Where-Object {{ $_.Name -in {names} }} | Select-Object Name,DisplayName,StartMode,State", cancel=cancel)
    if rows is None:
        return unsupported("services", "Essential Windows services", "Service list could not be read.", 11)
    down = [r for r in rows if r.get("StartMode") == "Auto" and r.get("State") != "Running"]
    det = "\n".join(f"{r.get('Name')} ({r.get('DisplayName')}): {r.get('StartMode')} / {r.get('State')}" for r in rows)
    if down:
        return Result("services", "Essential Windows services", WARN, "Not running: " + ", ".join(r["Name"] for r in down) + ".", det, "SERVICES_STOPPED", stage=11,
                      recommendation="Start the stopped services (repair available).", data={"names": [r["Name"] for r in down]})
    return Result("services", "Essential Windows services", PASS, f"All {len(rows)} essential services are running.", det, stage=11)


def check_windows_update(cancel=None):
    """Returns one Result per distinct problem so each can be approved/repaired on its own."""
    if not IS_WINDOWS:
        return [unsupported("wu_health", "Windows Update health", NEEDS_WINDOWS, 11)]
    out, det = [], []
    svc = ps_json("Get-CimInstance Win32_Service | Where-Object { $_.Name -in 'wuauserv','bits','cryptsvc','UsoSvc' } | Select-Object Name,StartMode,State", cancel=cancel) or []
    det += [f"{x.get('Name')}: {x.get('StartMode')} / {x.get('State')}" for x in svc]
    disabled = [x["Name"] for x in svc if x.get("StartMode") == "Disabled"]
    if disabled:
        out.append(Result("wu_disabled", "Windows Update services", WARN, f"Disabled: {', '.join(disabled)}.", "\n".join(det), "WU_DISABLED", stage=11,
                          recommendation="Re-enable them in Services (guided)."))
    pending = []
    try:
        import winreg
        for sub in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending", r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired"):
            try:
                winreg.CloseKey(winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, sub)); pending.append(sub.rsplit("\\", 1)[-1])
            except OSError:
                pass
    except ImportError:
        pass
    if pending:
        out.append(Result("wu_pending", "Pending restart", WARN, "Windows is waiting for a restart to finish installing updates.", ", ".join(pending), "WU_PENDING_REBOOT", stage=11,
                          recommendation="Save your work and restart Windows."))
    fails = ps_json('''Get-WinEvent -FilterHashtable @{LogName='Microsoft-Windows-WindowsUpdateClient/Operational';Id=20;StartTime=(Get-Date).AddDays(-30)} -MaxEvents 20 -ErrorAction SilentlyContinue |
Select-Object @{n='Time';e={$_.TimeCreated.ToString('s')}},@{n='Msg';e={($_.Message -split "`n")[0]}}''', cancel=cancel) or []
    if fails:
        codes = sorted({c for f in fails for c in re.findall(r"0x[0-9A-Fa-f]{8}", f.get("Msg") or "")})
        out.append(Result("wu_failures", "Windows Update failures", WARN, f"{len(fails)} update installation failure(s) in the last 30 days" + (f" (error codes: {', '.join(codes)})." if codes else "."),
                          "\n".join(f"{f.get('Time')}  {f.get('Msg')}" for f in fails[:10]), "WU_FAILURES", stage=11, data={"codes": codes},
                          recommendation="Restart update services, reset the update cache, then repair the Windows image if needed."))
    last = ps_json("$h=Get-HotFix | Sort-Object InstalledOn -Descending | Select-Object -First 1; [pscustomobject]@{Id=$h.HotFixID;Date=$h.InstalledOn.ToString('s')}", cancel=cancel)
    if last and last[0].get("Date"):
        try:
            age = (datetime.now() - datetime.fromisoformat(last[0]["Date"][:19])).days
            det.append(f"Newest installed update: {last[0].get('Id')} ({age} days ago)")
            if age > 90:
                out.append(Result("wu_stale", "Windows Update age", WARN, f"The newest installed update is {age} days old.", "\n".join(det), "WU_STALE", stage=11,
                                  recommendation="Open Windows Update and check for updates (needs internet)."))
        except ValueError:
            pass
    return out or [Result("wu_health", "Windows Update health", PASS, "Update services, restart state and recent update history look normal.", "\n".join(det), stage=11)]


def check_crashes(cancel=None):
    if not IS_WINDOWS:
        return unsupported("crashes", "Crash history", NEEDS_WINDOWS, 12)
    rows = ps_json('''Get-WinEvent -FilterHashtable @{LogName='System';Id=1001,41;StartTime=(Get-Date).AddDays(-30)} -MaxEvents 200 -ErrorAction SilentlyContinue |
Select-Object @{n='Time';e={$_.TimeCreated.ToString('s')}},Id,ProviderName,@{n='Msg';e={($_.Message -split "`n")[0]}}''', cancel=cancel)
    if rows is None:
        return unsupported("crashes", "Crash history", "The System event log could not be read.", 12, rec="Run as administrator and retry.")
    dumps = []
    try:
        dump_dir = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "Minidump")
        dumps = [f for f in os.listdir(dump_dir) if f.lower().endswith(".dmp")]
    except OSError:
        pass
    bug, k41, lines = [], 0, []
    for r in rows:
        if r.get("Id") == 1001 and "SystemErrorReporting" in (r.get("ProviderName") or ""):
            m = re.search(r"bugcheck was:\s*(0x[0-9a-fA-F]+)", r.get("Msg") or "", re.I)
            code = int(m.group(1), 16) if m else None
            name, hint = BUGCHECKS.get(code, ("unknown stop code", "see the stop code in Microsoft's bug check reference"))
            bug.append({"time": r.get("Time"), "code": hex(code) if code is not None else "?", "name": name, "hint": hint})
        elif r.get("Id") == 41:
            k41 += 1
    lines += [f"{b['time']}  BLUE SCREEN {b['code']} {b['name']}: {b['hint']}" for b in bug]
    lines.append(f"Unexpected-shutdown events (Kernel-Power 41): {k41}; crash dump files found: {len(dumps)}")
    if bug:
        return Result("crashes", "Blue screens and crashes", WARN, f"{len(bug)} blue screen(s) in the last 30 days; latest stop code {bug[0]['code']} ({bug[0]['name']}).", "\n".join(lines), "BSOD_RECENT", stage=12,
                      recommendation="Follow the cause hint for the stop code (driver, RAM or disk).", data={"bugchecks": bug})
    if k41 >= 2:
        return Result("crashes", "Unexpected shutdowns", WARN, f"{k41} unexpected shutdowns/restarts in the last 30 days.", "\n".join(lines), "UNEXPECTED_SHUTDOWN", stage=12,
                      recommendation="Check power supply/battery, temperatures and recent driver or update changes.")
    return Result("crashes", "Blue screens and crashes", PASS, "No blue screens and no repeated unexpected shutdowns in the last 30 days.", "\n".join(lines), stage=12)


def check_reliability(cancel=None):
    if not IS_WINDOWS:
        return unsupported("reliability", "Reliability history", NEEDS_WINDOWS, 12)
    rows = ps_json("Get-CimInstance Win32_ReliabilityRecords | Where-Object { $_.TimeGenerated -gt (Get-Date).AddDays(-14) } | Select-Object -First 400 SourceName,ProductName", cancel=cancel)
    if rows is None:
        return unsupported("reliability", "Reliability history", "Reliability data is not available (service disabled or no access).", 12)
    counts = {}
    for r in rows:
        if (r.get("SourceName") or "") in ("Application Error", "Application Hang"):
            counts[r.get("ProductName") or "unknown"] = counts.get(r.get("ProductName") or "unknown", 0) + 1
    bad = {k: v for k, v in counts.items() if v >= 3}
    det = "\n".join(f"{k}: {v} crash/hang record(s)" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])[:10]) or "No application crash records."
    if bad:
        return Result("reliability", "Application crashes", WARN, "Repeated crashes: " + ", ".join(f"{k} (x{v})" for k, v in bad.items()) + ".", det, "APP_CRASHES", stage=12,
                      recommendation="Update or reinstall the affected program. If many programs crash, repair Windows files.", data={"apps": bad})
    return Result("reliability", "Application crashes", PASS, "No program crashed repeatedly in the last 14 days.", det, stage=12)


def check_gpu(info, cancel=None):
    import shutil
    gpus = info.get("gpus") or []
    if not IS_WINDOWS:
        return unsupported("gpu", "Graphics adapter", NEEDS_WINDOWS, 8)
    if not gpus:
        return unsupported("gpu", "Graphics adapter", "Windows reported no graphics adapter.", 8)
    nv = []
    if shutil.which("nvidia-smi"):
        r = run(["nvidia-smi", "--query-gpu=name,driver_version,temperature.gpu,utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"], timeout=15, cancel=cancel)
        if r.ok:
            nv = [[x.strip() for x in l.split(",")] for l in r.out.splitlines() if l.count(",") >= 5]
    lines, issues, code = [], [], ""
    for g in gpus:
        lines.append(f"{g.get('Name')}: driver {g.get('Driver')} ({str(g.get('Date') or 'date unknown')[:10]}), status {g.get('Status')}")
        try:
            age = (datetime.now() - datetime.fromisoformat(str(g["Date"])[:10])).days if g.get("Date") else 0
            if age > 730 and "Microsoft Basic" not in str(g.get("Name")):
                issues.append(f"{g.get('Name')} driver is about {age // 365} years old."); code = code or "GPU_DRIVER_OLD"
        except ValueError:
            pass
        if g.get("Err") not in (0, None):
            issues.append(f"{g.get('Name')} reports device error code {g.get('Err')}."); code = "DEVICE_ERRORS"
    for n in nv:
        lines.append(f"NVIDIA {n[0]}: driver {n[1]}, {n[2]} C, load {n[3]}%, memory {n[4]}/{n[5]} MiB")
        if n[2].isdigit() and int(n[2]) >= 85:
            issues.append(f"{n[0]} is very hot ({n[2]} C)."); code = "GPU_HOT"
    if not nv:
        lines.append("Temperature/usage: not exposed by this graphics driver (shown for NVIDIA only).")
    return Result("gpu", "Graphics adapter", WARN if issues else PASS, " ".join(issues) or f"{len(gpus)} graphics adapter(s) detected, no errors.", "\n".join(lines), code, stage=8,
                  recommendation="Get drivers only from the official source (NVIDIA / Intel / AMD or your PC maker, e.g. HP Support)." if issues else "")


def check_performance(cancel=None):
    from . import performance
    out = []
    if not psutil:
        return [unsupported("performance", "Performance review", "The 'psutil' package is not installed.", 2)]
    performance.prime()
    import time as _t
    _t.sleep(1.5)
    heavy = [r for r in performance.top_processes(5, "cpu") if r["cpu"] >= 40]
    if heavy:
        out.append(Result("perf_process", "Resource-intensive process", WARN, "Using a lot of CPU: " + ", ".join(f"{r['name']} ({r['cpu']:.0f}%)" for r in heavy) + ".", stage=2, code="PERF_PROCESS",
                          recommendation="Check if you started it. Close it normally, or investigate it in the Performance Center."))
    if IS_WINDOWS:
        try:
            enabled = [e for e in performance.list_startup() if e["enabled"]]
        except Exception:  # noqa
            enabled = []
        if len(enabled) > 10:
            out.append(Result("perf_startup", "Many startup programs", WARN, f"{len(enabled)} programs start with Windows, which slows sign-in.", "\n".join(e["name"] for e in enabled), "PERF_STARTUP", stage=2,
                              recommendation="Disable the ones you do not need (reversible) in the Performance Center."))
    return out or [Result("performance", "Performance review", PASS, "No resource-hungry process and no excessive startup programs.", stage=2)]


# ------------------------------------------------------------------ orchestration
def _safe(fn, rid, title, stage, *a, **kw):
    try:
        out = fn(*a, **kw)
        return out if isinstance(out, list) else [out]
    except Exception as e:  # noqa - a crashed check must never look like a pass
        log.exception("check %s crashed", rid)
        return [unsupported(rid, title, f"Check could not complete: {e}", stage)]


def scan_plan(mode, info, cancel, on_output=None):
    """List of (stage, label, callable). 'quick' skips long integrity scans; 'full' includes them (read-only)."""
    p = [(1, "Windows version", lambda: check_sysinfo(info)), (2, "CPU and RAM", lambda: check_cpu_ram(info, cancel)), (2, "Memory test result", check_ram_test),
         (3, "Drive health", lambda: check_storage(cancel)), (3, "Free space", check_volumes)]
    p += [(8, "Graphics adapter", lambda: check_gpu(info, cancel)), (11, "Essential services", lambda: check_services(cancel)), (11, "Windows Update health", lambda: check_windows_update(cancel)),
          (12, "Crash history", lambda: check_crashes(cancel)), (2, "Performance review", lambda: check_performance(cancel))]
    if mode in ("full", "deep"):
        p += [(3, "File system check", lambda: check_chkdsk(cancel, on_output)), (4, "System file integrity (SFC verify)", lambda: check_sfc(cancel, on_output)),
              (5, "Component store (DISM CheckHealth)", lambda: check_dism("CheckHealth", cancel, on_output)), (5, "Component store analysis", lambda: check_component_store(cancel, on_output))]
    p += [(6, "Microsoft Defender", lambda: check_defender(cancel)), (6, "Firewall", lambda: check_firewall(cancel)),
          (7, "Network", lambda: check_network(cancel)), (8, "Devices and drivers", lambda: check_devices(cancel=cancel)),
          (9, "Windows error history", lambda: check_events(cancel)), (10, "Battery and power", lambda: check_battery(cancel))]
    if mode in ("full", "deep"):
        p += [(6, "Startup and task review", lambda: check_startup_security(cancel)), (12, "Reliability history", lambda: check_reliability(cancel))]
    if mode == "deep":
        p.append((5, "Component store deep scan (DISM ScanHealth)", lambda: check_dism("ScanHealth", cancel, on_output)))
    return p


def run_scan(mode, cancel, progress=None, on_output=None):
    info = gather_system_info(cancel)
    plan = scan_plan(mode, info, cancel, on_output)
    results = []
    for i, (stage, label, fn) in enumerate(plan):
        if cancel.is_set():
            break
        if progress:
            progress(int(i / len(plan) * 100), f"Stage {stage}: {STAGES[stage]} - {label}")
        results += _safe(fn, label, label, stage)
    if progress:
        progress(100, "Cancelled" if cancel.is_set() else "Scan finished")
    score, label, complete = health_score(results)
    return {"when": datetime.now().isoformat(timespec="seconds"), "mode": mode, "computer": info, "results": [r.to_dict() for r in results],
            "score": score, "label": label, "complete": complete and not cancel.is_set(), "cancelled": cancel.is_set(), "repairs": []}
