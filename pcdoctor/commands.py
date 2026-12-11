"""Command Center library. Only these fixed commands can be run - there is no free-text command box."""
from . import core, parsers
from .core import DEFAULT_REPORT_DIR

def X(cat, name, cmd, desc, expected, explain, admin=False, risk="Low", kind="exe"):
    return {"cat": cat, "name": name, "kind": kind, "cmd": cmd, "desc": desc, "admin": admin, "risk": risk, "expected": expected, "explain": explain}

def P(cat, name, script, desc, expected, explain, admin=False, risk="Low"):
    return X(cat, name, script, desc, expected, explain, admin, risk, "ps")

def L(cat, name, key, desc, admin=False, risk="Low"):
    return X(cat, name, key, desc, "Opens a Windows tool.", "Use the tool's own interface.", admin, risk, "launch")

DISM = ["dism.exe", "/Online", "/Cleanup-Image"]
LIB = [
    X("Windows repair", "DISM CheckHealth", DISM + ["/CheckHealth"], "Quick check for component store corruption.", "'No component store corruption detected.'", "If corruption is reported, run ScanHealth then RestoreHealth.", True),
    X("Windows repair", "DISM ScanHealth", DISM + ["/ScanHealth"], "Deep scan of the component store (10-30 min).", "'No component store corruption detected.'", "Repairable = run RestoreHealth.", True),
    X("Windows repair", "DISM RestoreHealth", DISM + ["/RestoreHealth"], "Repairs the Windows image using Windows Update.", "'The restore operation completed successfully.'", "Error 0x800f081f = repair source missing; use matching media in the Repair Center.", True, "Medium"),
    X("Windows repair", "SFC verify only", ["sfc.exe", "/verifyonly"], "Checks system files without changing them.", "'did not find any integrity violations'", "Violations = run DISM RestoreHealth, then sfc /scannow.", True),
    X("Windows repair", "SFC scannow", ["sfc.exe", "/scannow"], "Scans and repairs protected system files.", "'did not find any integrity violations' or 'successfully repaired'", "Unfixable files = DISM RestoreHealth first, then SFC again. Log: CBS.log.", True, "Medium"),
    X("Windows repair", "Analyze component store", DISM + ["/AnalyzeComponentStore"], "Shows component store size and whether cleanup is recommended.", "Sizes and 'Cleanup Recommended'", "'Yes' is optional housekeeping, not an error.", True),
    X("Windows repair", "Component cleanup", DISM + ["/StartComponentCleanup"], "Removes superseded update files.", "'The operation completed successfully.'", "Old updates can no longer be uninstalled afterwards.", True, "Medium"),
    X("System diagnostics", "System information", ["systeminfo.exe"], "Windows and hardware summary.", "Table of system facts", "Useful when contacting support."),
    L("System diagnostics", "System Information (msinfo32)", "msinfo", "Opens System Information."),
    L("System diagnostics", "DirectX Diagnostic (dxdiag)", "dxdiag", "Graphics/sound diagnostics."),
    P("System diagnostics", "Last 100 System events", "Get-WinEvent -LogName System -MaxEvents 100 | Select-Object TimeCreated,Id,ProviderName,LevelDisplayName | Format-Table -AutoSize | Out-String -Width 200", "Recent System log entries.", "Table of events", "One warning is rarely a problem; look for repeats."),
    P("System diagnostics", "Last 100 Application events", "Get-WinEvent -LogName Application -MaxEvents 100 | Select-Object TimeCreated,Id,ProviderName,LevelDisplayName | Format-Table -AutoSize | Out-String -Width 200", "Recent Application log entries.", "Table of events", "Look for repeating Application Error entries."),
    L("System diagnostics", "Reliability Monitor", "reliability", "Opens perfmon /rel."),
    L("System diagnostics", "Event Viewer", "eventvwr", "Opens eventvwr.msc."),
    X("Disk health", "CHKDSK online scan (C:)", ["chkdsk.exe", "C:", "/scan"], "Scans the file system without taking it offline.", "'found no problems'", "Problems found = back up, then spot fix.", True),
    P("Disk health", "Get-PhysicalDisk", "Get-PhysicalDisk | Format-List FriendlyName,MediaType,BusType,HealthStatus,OperationalStatus,Size | Out-String", "Physical drives and Windows health status.", "Health: Healthy", "'Healthy' alone does not prove a drive is fine; check reliability counters."),
    P("Disk health", "Get-Disk", "Get-Disk | Format-Table -AutoSize | Out-String", "Disk list.", "Disks", ""),
    P("Disk health", "Get-Partition", "Get-Partition | Format-Table -AutoSize | Out-String", "Partition list.", "Partitions", ""),
    P("Disk health", "Get-Volume", "Get-Volume | Format-Table -AutoSize | Out-String", "Volumes and free space.", "Volumes", "Under 10% free slows Windows."),
    P("Disk health", "Storage reliability counters", "Get-PhysicalDisk | Get-StorageReliabilityCounter | Format-List * | Out-String", "Temperature, wear, error counters.", "Counters (may need admin)", "Non-zero uncorrected errors = back up and test the drive.", True),
    P("RAM", "Physical memory modules", "Get-CimInstance Win32_PhysicalMemory | Format-Table DeviceLocator,Manufacturer,PartNumber,Speed,Capacity -AutoSize | Out-String -Width 200", "RAM slots and modules.", "Module list", ""),
    P("RAM", "Operating system memory", "Get-CimInstance Win32_OperatingSystem | Format-List TotalVisibleMemorySize,FreePhysicalMemory,TotalVirtualMemorySize | Out-String", "Memory totals (KB).", "Numbers", ""),
    L("RAM", "Windows Memory Diagnostic", "mdsched", "Schedules a RAM test. The PC restarts; results appear after logging in.", True, "Medium"),
    P("CPU", "Processor information", "Get-CimInstance Win32_Processor | Format-List Name,NumberOfCores,NumberOfLogicalProcessors,MaxClockSpeed,CurrentClockSpeed,LoadPercentage | Out-String", "CPU facts.", "CPU details", ""),
    P("CPU", "Top processes by CPU time", "Get-Process | Sort-Object CPU -Descending | Select-Object -First 15 Name,Id,CPU,WS | Format-Table -AutoSize | Out-String", "Busiest processes.", "Table", ""),
    X("CPU", "Task list", ["tasklist.exe"], "All running processes.", "Process list", ""),
    X("GPU and drivers", "Driver query (verbose)", ["driverquery.exe", "/v"], "All installed drivers.", "Driver table", "Look for old dates on graphics/network drivers."),
    X("GPU and drivers", "Driver store (pnputil)", ["pnputil.exe", "/enum-drivers"], "Third-party driver packages.", "Published names, versions", "Use official sources to update."),
    P("GPU and drivers", "Video controllers", "Get-CimInstance Win32_VideoController | Format-List Name,DriverVersion,DriverDate,Status,ConfigManagerErrorCode | Out-String", "GPU and driver version.", "GPU details", "Status OK and error code 0 = driver loaded."),
    L("GPU and drivers", "Device Manager", "devmgmt", "Opens devmgmt.msc."),
    X("Network", "IP configuration", ["ipconfig.exe", "/all"], "Adapters, IPs, DNS.", "Adapter list", ""),
    X("Network", "Flush DNS cache", ["ipconfig.exe", "/flushdns"], "Clears the DNS cache.", "'Successfully flushed'", "Safe."),
    X("Network", "Release IP", ["ipconfig.exe", "/release"], "Releases the IP address (disconnects).", "Adapters without IP", "Follow with renew.", True, "Medium"),
    X("Network", "Renew IP", ["ipconfig.exe", "/renew"], "Requests a new IP address.", "New IP shown", "", True, "Medium"),
    X("Network", "Winsock reset", ["netsh.exe", "winsock", "reset"], "Resets Winsock catalog. RESTART REQUIRED; may remove custom network software hooks.", "'Successfully reset the Winsock Catalog.'", "Use only after basic repairs failed.", True, "High"),
    X("Network", "TCP/IP reset", ["netsh.exe", "int", "ip", "reset"], "Resets TCP/IP. Custom IP settings may be lost.", "Reset lines", "Write down static settings first.", True, "High"),
    X("Network", "Ping 8.8.8.8", ["ping.exe", "8.8.8.8"], "Tests internet reachability.", "Replies, 0% loss", "Loss means unstable link."),
    X("Network", "nslookup google.com", ["nslookup.exe", "google.com"], "Tests DNS.", "Addresses", "Failure = DNS problem."),
    X("Network", "tracert google.com", ["tracert.exe", "google.com"], "Shows the route to a server.", "Hops", "Timeouts at one hop are often normal."),
    P("Virus scanning", "Update definitions", "Update-MpSignature", "Updates Defender (internet).", "No error", "", False),
    P("Virus scanning", "Quick scan", "Start-MpScan -ScanType QuickScan", "Defender quick scan.", "Completes silently", "Defender applies its own configured actions."),
    P("Virus scanning", "Full scan", "Start-MpScan -ScanType FullScan", "Full scan (can take hours).", "Completes silently", "Defender applies its own configured actions.", False, "Low"),
    P("Virus scanning", "Computer status", "Get-MpComputerStatus | Format-List | Out-String", "Defender status.", "Enabled flags", ""),
    P("Virus scanning", "Threats", "Get-MpThreat | Format-List | Out-String", "Known threats.", "Empty = none", ""),
    P("Virus scanning", "Threat detections", "Get-MpThreatDetection | Format-List | Out-String", "Detection history.", "List", ""),
    P("Virus scanning", "Offline scan (Start-MpWDOScan)", "Start-MpWDOScan", "RESTARTS THE PC into Microsoft Defender Offline.", "PC restarts", "Save your work first.", True, "High"),
    L("Cleanup", "Disk Cleanup", "cleanmgr", "Opens cleanmgr."),
    L("Cleanup", "Storage Sense settings", "storagesense", "Opens Storage settings."),
    P("Startup", "Startup commands", "Get-CimInstance Win32_StartupCommand | Format-Table Name,Command,Location -AutoSize | Out-String -Width 220", "Programs that start with Windows.", "List", ""),
    P("Startup", "Services", "Get-Service | Sort-Object Status,Name | Format-Table -AutoSize | Out-String", "All services.", "List", "Do not disable services unless you know why."),
    P("Startup", "Processes", "Get-Process | Sort-Object WS -Descending | Select-Object -First 25 Name,Id,WS | Format-Table -AutoSize | Out-String", "Top memory users.", "List", ""),
    L("Startup", "Task Manager", "taskmgr", "Opens Task Manager."), L("Startup", "Resource Monitor", "resmon", "Opens resmon."), L("Startup", "Performance Monitor", "perfmon", "Opens perfmon."),
    X("Battery", "Battery report", ["powercfg.exe", "/batteryreport", "/output", str(DEFAULT_REPORT_DIR / "battery-report.html")], "Writes an HTML battery report.", "Report saved", "Compare design vs full-charge capacity."),
    X("Battery", "Energy report (60 s)", ["powercfg.exe", "/energy", "/output", str(DEFAULT_REPORT_DIR / "energy-report.html"), "/duration", "60"], "Power-efficiency analysis. Keep the PC idle.", "Report saved", "", True),
    X("Battery", "Sleep states", ["powercfg.exe", "/a"], "Which sleep modes are available.", "Standby/Hibernate list", "Unavailable states list the reason."),
    L("Windows recovery", "System Restore", "rstrui", "Opens System Restore."),
    L("Windows recovery", "Recovery settings", "recovery", "Opens Settings > Recovery."),
    P("Windows recovery", "Restore points", "Get-ComputerRestorePoint | Format-Table SequenceNumber,Description,CreationTime -AutoSize | Out-String", "Existing restore points.", "List", "", True),
    P("Windows repair", "Stopped automatic services", "Get-CimInstance Win32_Service | Where-Object { $_.StartMode -eq 'Auto' -and $_.State -ne 'Running' } | Format-Table Name,DisplayName,State,ExitCode -AutoSize | Out-String -Width 200", "Automatic services that are not running (many are normal trigger-start services).", "List", "Only essential services (EventLog, Winmgmt, Dnscache, MpsSvc, BFE, Schedule, CryptSvc, Dhcp) matter for repair."),
    P("Windows repair", "Windows Update client errors (30 days)", "Get-WinEvent -FilterHashtable @{LogName='Microsoft-Windows-WindowsUpdateClient/Operational';Level=2,3;StartTime=(Get-Date).AddDays(-30)} -MaxEvents 50 -ErrorAction SilentlyContinue | Format-Table TimeCreated,Id,Message -Wrap | Out-String -Width 200", "Recent update failures.", "List or nothing", "Look for 0x8024xxxx error codes."),
    P("System diagnostics", "Reliability records (14 days)", "Get-CimInstance Win32_ReliabilityRecords | Where-Object { $_.TimeGenerated -gt (Get-Date).AddDays(-14) } | Select-Object -First 100 TimeGenerated,SourceName,ProductName,EventIdentifier | Format-Table -AutoSize | Out-String -Width 200", "Same data as Reliability Monitor.", "List", "Repeated crashes of one product = update or reinstall it."),
    X("GPU and drivers", "NVIDIA GPU details", ["nvidia-smi.exe"], "Driver version, temperature, load and memory for NVIDIA graphics.", "Table", "Only available when an NVIDIA driver is installed."),
    X("Advanced", "Volume dirty flag", ["fsutil.exe", "dirty", "query", "C:"], "Is the volume marked for repair?", "'NOT Dirty'", "Dirty = run chkdsk spot fix.", True),
    P("Advanced", "Installed Windows updates", "Get-HotFix | Sort-Object InstalledOn -Descending | Format-Table HotFixID,Description,InstalledOn -AutoSize | Out-String", "Installed updates.", "List", ""),
]
CATEGORIES = list(dict.fromkeys(c["cat"] for c in LIB))
RESTART_NAMES = {"Winsock reset", "TCP/IP reset", "Windows Memory Diagnostic", "Offline scan (Start-MpWDOScan)"}
for _c in LIB:
    _c["restart"] = _c["name"] in RESTART_NAMES
    _c["purpose"] = f"{_c['cat']}: {_c['desc']}"


def analyze(c, out, rc):
    """If a command's output reveals a problem, return a Result so the problem engine can offer a repair."""
    n = c["name"]
    if n == "SFC verify only":
        return parsers.parse_sfc(out, rc, True)
    if n == "SFC scannow":
        return parsers.parse_sfc(out, rc)
    if n in ("DISM CheckHealth", "DISM ScanHealth", "DISM RestoreHealth"):
        return parsers.parse_dism(out, rc)
    if n == "CHKDSK online scan (C:)":
        return parsers.parse_chkdsk(out, rc)
    return None


def display_text(c):
    return " ".join(c["cmd"]) if c["kind"] == "exe" else c["cmd"] if c["kind"] == "ps" else f"(opens '{c['cmd']}')"


def run_command(c, cancel=None, on_output=None):
    """Execute a library command through the safe runner. Raises UnsafeCommand if blocked."""
    if c["kind"] == "launch":
        core.launch(c["cmd"]); return None
    DEFAULT_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    return core.run(c["cmd"], 7200, cancel, on_output) if c["kind"] == "exe" else core.ps(c["cmd"], 7200, cancel, on_output=on_output)
