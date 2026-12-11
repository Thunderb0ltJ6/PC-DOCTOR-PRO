"""Rule-based diagnosis, guided repair plans, restore points and repair history."""
import os
from dataclasses import dataclass, field
from datetime import datetime

from . import diagnostics as dg
from .core import is_admin, log, ps, ps_json, repair_history, run, launch
from .core import audit
from .models import FAIL, NEEDS_ADMIN, PASS, SKIPPED, SKIPPED_BY_USER, WARN, Result, final_status


# ------------------------------------------------------------------ findings
@dataclass
class Finding:
    result_id: str
    detected: str
    possible_causes: list
    confirmed: bool          # True only when the check itself is direct evidence of the cause
    action: str
    plan_id: str = ""
    launch: str = ""
    status: str = "Detected"  # Detected -> Repair offered -> Repaired (verified)


RULES = {  # code: (possible causes, confirmed?, recommended action, plan id, launcher)
    "SFC_UNFIXABLE": (["Damaged component store", "Failed update", "Disk errors"], True, "Run DISM RestoreHealth, then run SFC again.", "dism_restore", ""),
    "SFC_VIOLATIONS": (["Damaged system files"], True, "Repair with DISM RestoreHealth, then SFC.", "dism_restore", ""),
    "SFC_REPAIRED": (["Earlier update, disk or shutdown problem"], True, "Re-verify with SFC and check drive health.", "sfc_verify", ""),
    "DISM_REPAIRABLE": (["Damaged component store"], True, "Run DISM RestoreHealth, then SFC.", "dism_restore", ""),
    "DISM_SOURCE_MISSING": (["Windows Update unreachable", "Repair files missing from this PC", "Policy blocks Windows Update"], False,
                            "Check internet/Windows Update, then retry; or choose matching Windows installation media as the repair source.", "dism_source", ""),
    "DISM_UNREPAIRABLE": (["Severely damaged Windows servicing stack"], True, "Back up files, then run an in-place repair install (Settings > System > Recovery, or setup.exe from matching media - keep files).", "", "recovery"),
    "CHKDSK_ERRORS": (["Improper shutdowns", "Failing drive"], True, "Back up data, then run CHKDSK spot fix (may need a restart).", "chkdsk_spotfix", ""),
    "DEFENDER_OFF": (["Turned off by user or another security product", "Policy"], False, "Turn real-time protection on.", "defender_rt_on", "security"),
    "DEFENDER_SIG_OLD": (["No internet access", "Windows Update disabled"], False, "Update security intelligence (needs internet).", "defender_update", ""),
    "THREAT_ACTIVE": (["Malware or unwanted software"], True, "Review the threat in Windows Security > Protection history, then choose remove/quarantine yourself.", "", "protection_history"),
    "NO_AV": (["No antivirus installed or service stopped"], True, "Open Windows Security and turn protection on.", "", "security"),
    "FIREWALL_OFF": (["Disabled by user or software"], True, "Turn the firewall back on in Windows Security.", "", "security"),
    "RAM_ERRORS": (["Faulty memory module", "Unstable XMP/overclock"], True, "Test modules one at a time and replace the faulty one. Back up your data.", "", ""),
    "RAM_UNTESTED": ([], False, "Run Windows Memory Diagnostic (restarts the PC).", "", "mdsched"),
    "STORAGE_WARN": (["Ageing/failing drive", "Overheating", "Loose cable"], False, "Back up personal files NOW, then test the drive with the manufacturer's tool. No automatic repair is offered.", "", ""),
    "LOW_SPACE": (["Large files, caches, old updates"], False, "Free space with the Cleaner.", "", ""),
    "NET_DOWN": (["Router/modem", "Adapter or driver", "ISP outage"], False, "Run the Network Repair Wizard (basic steps first).", "net_basic", ""),
    "NET_DNS": (["DNS cache or server problem"], False, "Flush the DNS cache.", "net_basic", ""),
    "NET_LOSS": (["Weak Wi-Fi", "Cable", "Router"], False, "Check signal/cable; run basic network repair.", "net_basic", ""),
    "DEVICE_ERRORS": (["Missing/corrupt driver", "Hardware fault"], False, "Open Device Manager; install the driver from the PC maker or chip vendor. PC Doctor Pro never installs unofficial drivers.", "", "devmgmt"),
    "EVENTS_SERIOUS": (["Driver or hardware fault", "Power problem", "Disk errors"], False, "Open the Error Center and follow the per-event guidance.", "", "reliability"),
    "BATTERY_WORN": (["Normal battery ageing"], True, "Replace the battery for full runtime; use the PC maker's battery test.", "", ""),
    "HIGH_CPU": (["Background apps", "Malware", "Windows Update/indexing"], False, "Open the Performance Center to see the top processes.", "", "taskmgr"),
    "HIGH_RAM": (["Too many apps", "Memory leak"], False, "Close heavy apps; review startup apps.", "", "taskmgr"),
    "SUSPICIOUS_ITEMS": (["Unwanted software", "Legitimate but unusual installers/scripts"], False, "Review each item; run a Defender scan if unsure.", "", ""),
    "POWER_PLAN": (["Power Saver plan"], True, "Switch to the Balanced power plan.", "power_balanced", ""),
    "ACTIVATION": (["Hardware change", "Licence not linked to account"], False, "Use Settings > Activation > Troubleshoot.", "", "activation"),
    "SERVICE_STOPPED": (["Service crashed or disabled"], False, "Restart the service.", "", ""),
    "SERVICES_STOPPED": (["Service crashed or was stopped", "Startup problem"], False, "Start the stopped essential services.", "start_services", ""),
    "WU_DISABLED": (["Services disabled by a tweak tool or policy"], False, "Re-enable the Windows Update services in Services (guided).", "", ""),
    "WU_PENDING_REBOOT": (["Updates waiting for a restart"], True, "Save your work and restart Windows.", "", ""),
    "WU_FAILURES": (["Corrupt update cache", "Servicing stack damage", "Low disk space"], False, "Restart update services, reset the update cache, then repair the Windows image.", "wu_services", "winupdate"),
    "WU_STALE": (["Updates paused or failing"], False, "Check for updates in Windows Update.", "", "winupdate"),
    "BSOD_RECENT": (["Faulty driver", "Faulty RAM", "Failing drive", "Overheating"], False, "Follow the stop-code hint: update/roll back drivers, run the memory test, check drive health.", "", "reliability"),
    "UNEXPECTED_SHUTDOWN": (["Power loss", "Overheating", "Driver or hardware fault"], False, "Check power supply/battery and temperatures.", "", "reliability"),
    "APP_CRASHES": (["App bug", "Missing runtime", "Corrupt system files"], False, "Update or reinstall the program; repair Windows files if many programs crash.", "sfc_verify", "reliability"),
    "GPU_DRIVER_OLD": (["Driver never updated"], False, "Download the current driver from the official vendor/PC-maker site.", "", "devmgmt"),
    "GPU_HOT": (["Dust or blocked fans", "High load", "Failing cooling"], False, "Clean vents/fans and check cooling. Stop heavy GPU work.", "", ""),
    "PERF_PROCESS": (["Heavy background task"], False, "Review the process in the Performance Center.", "", "taskmgr"),
    "PERF_STARTUP": (["Many programs set to start with Windows"], True, "Disable unneeded startup programs (reversible).", "", "startup_apps"),
    "WIN10_EOS": (["Windows 10 end of support"], True, "Upgrade to Windows 11 if eligible, or enrol in ESU.", "", "winupdate"),
}


def diagnose(results):
    out = []
    for r in results:
        r = r if isinstance(r, Result) else Result(**r)
        if r.code in RULES and (r.status in (WARN, FAIL) or r.code == "RAM_UNTESTED"):
            causes, conf, action, plan, lau = RULES[r.code]
            out.append(Finding(r.id, r.summary, causes, conf, action, plan, lau))
    return out


# ------------------------------------------------------------------ plans
@dataclass
class Step:
    title: str
    args: list = None
    script: str = ""
    env: dict = field(default_factory=dict)
    input_text: str = None
    timeout: int = 3600
    keep_going: bool = False


@dataclass
class Plan:
    id: str
    title: str
    why: str
    risk: str                     # Low / Medium / High
    admin: bool
    steps: list
    verify: object = None         # callable(cancel) -> Result
    rollback: str = ""
    restart: bool = False
    min_free_gb: float = 1.0
    internet: bool = False
    long_running: bool = False
    needs_iso: bool = False


def _dism(*extra):
    return ["dism.exe", "/Online", "/Cleanup-Image", *extra]


def get_plans(drive=dg.SYS_DRIVE):
    verify_sfc = lambda c: dg.check_sfc(c)  # noqa: E731
    verify_wu = lambda c: worst(dg.check_windows_update(c))  # noqa: E731
    plans = {p.id: p for p in [
        Plan("dism_restore", "Repair Windows image (DISM RestoreHealth) then SFC", "Repairs the Windows component store from Windows Update, then re-checks system files.", "Medium", True,
             [Step("DISM RestoreHealth", _dism("/RestoreHealth"), timeout=7200), Step("SFC /scannow", ["sfc.exe", "/scannow"], timeout=7200)], verify_sfc,
             "Personal files are not touched. If something misbehaves afterwards use System Restore (rstrui.exe).", False),
        Plan("sfc_repair", "System File Checker repair", "Replaces corrupt system files from the local cache.", "Medium", True, [Step("SFC /scannow", ["sfc.exe", "/scannow"], timeout=7200)], verify_sfc,
             "Use System Restore if needed."),
        Plan("sfc_verify", "Re-verify system files (read-only)", "Checks files without changing anything.", "Low", True, [Step("SFC /verifyonly", ["sfc.exe", "/verifyonly"], timeout=7200)], verify_sfc),
        Plan("dism_cleanup", "Component cleanup", "Removes superseded update files using Windows' own tool.", "Medium", True, [Step("DISM StartComponentCleanup", _dism("/StartComponentCleanup"), timeout=7200)],
             lambda c: dg.check_component_store(c), "Removed update files cannot be uninstalled afterwards (normal Windows behaviour)."),
        Plan("chkdsk_spotfix", f"CHKDSK spot fix ({drive})", "Fixes file-system problems found by the online scan. For the system drive Windows may schedule it for the next restart.", "Medium", True,
             [Step("CHKDSK /spotfix", ["chkdsk.exe", drive, "/spotfix"], input_text="Y\n", timeout=3600)], lambda c: dg.check_chkdsk(c),
             "Back up your files first. CHKDSK may move damaged data to found.NNN folders.", True),
        Plan("defender_update", "Update Microsoft Defender definitions", "Downloads the newest security intelligence (internet required).", "Low", False,
             [Step("Update-MpSignature", script="Update-MpSignature")], lambda c: dg.check_defender(c)),
        Plan("defender_rt_on", "Turn real-time protection ON", "Re-enables Microsoft Defender real-time protection.", "Low", True,
             [Step("Enable real-time protection", script="Set-MpPreference -DisableRealtimeMonitoring $false")], lambda c: dg.check_defender(c),
             "Can be turned off again in Windows Security."),
        Plan("defender_quick", "Defender quick scan", "Scans common malware locations. Defender applies its own configured actions to anything found.", "Low", False,
             [Step("Start-MpScan QuickScan", script="Start-MpScan -ScanType QuickScan", timeout=3600)], lambda c: dg.check_defender(c)),
        Plan("net_basic", "Basic network repair (flush DNS)", "Clears the DNS resolver cache.", "Low", False, [Step("ipconfig /flushdns", ["ipconfig.exe", "/flushdns"])], lambda c: dg.check_network(c)),
        Plan("net_renew", "Renew IP address", "Releases and renews your IP address. You will be disconnected for a few seconds.", "Medium", True,
             [Step("ipconfig /release", ["ipconfig.exe", "/release"], keep_going=True), Step("ipconfig /renew", ["ipconfig.exe", "/renew"])], lambda c: dg.check_network(c)),
        Plan("net_reset", "Reset Winsock and TCP/IP stack", "Resets network components to defaults. CUSTOM network settings (static IP, VPN adapters, proxy) may be lost. Restart required.", "High", True,
             [Step("netsh winsock reset", ["netsh.exe", "winsock", "reset"]), Step("netsh int ip reset", ["netsh.exe", "int", "ip", "reset"])], None,
             "Write down any static IP/DNS settings first. Re-enter them after restart.", True),
        Plan("audio_restart", "Restart Windows audio services", "Restarts Audiosrv and AudioEndpointBuilder.", "Low", True,
             [Step("Restart audio services", script="Restart-Service -Name Audiosrv,AudioEndpointBuilder -Force")], lambda c: dg.check_service_group("audio", "Audio", ["Audiosrv", "AudioEndpointBuilder"], {"media", "audioendpoint"}, c)),
        Plan("bt_restart", "Restart Bluetooth service", "Restarts the Bluetooth Support Service.", "Low", True,
             [Step("Restart bthserv", script="Restart-Service -Name bthserv -Force")], lambda c: dg.check_service_group("bluetooth", "Bluetooth", ["bthserv"], {"bluetooth"}, c)),
        Plan("wu_services", "Restart Windows Update services", "Restarts wuauserv, bits and cryptsvc.", "Low", True,
             [Step("Restart update services", script="Restart-Service -Name wuauserv,bits,cryptsvc -Force")], None),
        Plan("wu_cache_reset", "Reset Windows Update cache (reversible)", "Renames C:\\Windows\\SoftwareDistribution so Windows rebuilds it. The old folder is kept.", "Medium", True,
             [Step("Reset update cache", script="Stop-Service -Name wuauserv,bits -Force; Rename-Item -Path \"$env:SystemRoot\\SoftwareDistribution\" -NewName 'SoftwareDistribution.bak.pcdoctor'; Start-Service -Name bits,wuauserv")], None,
             "Rollback: stop wuauserv, delete the new SoftwareDistribution folder and rename the .bak.pcdoctor folder back."),
        Plan("power_balanced", "Switch to Balanced power plan", "Activates the built-in Balanced plan.", "Low", False, [Step("powercfg /setactive", ["powercfg.exe", "/setactive", "SCHEME_BALANCED"])], lambda c: dg.check_gaming(c),
             "Change back in Control Panel > Power Options."),
        Plan("chkdsk_fix", f"CHKDSK full repair at next restart ({drive})", "Schedules a full file-system repair (/f) that runs before Windows starts. Can take a long time on large drives.", "Medium", True,
             [Step("CHKDSK /f (schedule)", ["chkdsk.exe", drive, "/f"], input_text="Y\n", timeout=600)], None, "Back up your files first. CHKDSK may move damaged data to found.NNN folders.", True),
        Plan("dism_source", "DISM RestoreHealth from matching Windows installation media", "Repairs the component store using an ISO that matches this PC's edition, build and architecture.", "Medium", True, [], verify_sfc,
             "Personal files are not touched.", needs_iso=True),
    ]}
    for pid, extra in {"dism_restore": dict(min_free_gb=5, internet=True, long_running=True), "sfc_repair": dict(min_free_gb=2, long_running=True), "dism_cleanup": dict(min_free_gb=2, long_running=True),
                       "chkdsk_spotfix": dict(long_running=True), "chkdsk_fix": dict(long_running=True), "defender_update": dict(internet=True), "dism_source": dict(min_free_gb=5, long_running=True)}.items():
        for k, v in extra.items():
            setattr(plans[pid], k, v)
    plans["wu_services"].verify, plans["wu_cache_reset"].verify = verify_wu, verify_wu
    return plans


# ------------------------------------------------------------------ restore points
def list_restore_points():
    return ps_json("Get-ComputerRestorePoint | Select-Object -Last 10 SequenceNumber,Description,@{n='Time';e={[Management.ManagementDateTimeConverter]::ToDateTime($_.CreationTime).ToString('s')}}", timeout=60)


def create_restore_point():
    r = ps("Checkpoint-Computer -Description 'PC Doctor Pro - before repair' -RestorePointType MODIFY_SETTINGS", timeout=300)
    note = "" if r.ok else ("Could not create a restore point. System Protection may be off, or Windows limits restore points to one per 24 hours. " + r.out.strip()[:300])
    return r.ok, note


# ------------------------------------------------------------------ execution
class NotAllowed(Exception):
    pass


def plan_commands(plan):
    """The exact commands a plan will run (shown to the user before approval and saved in history)."""
    return [" ".join(st.args) if st.args else st.script for st in plan.steps]


def worst(results):
    rs = results if isinstance(results, list) else [results]
    for want in (FAIL, WARN):
        for r in rs:
            if r.status == want:
                return r
    return next((r for r in rs if r.status == PASS), rs[0])


def execute_plan(plan: Plan, cancel, progress=None, on_output=None, confirmed=False, verify_override=None, problem_id="", restore_point=None):
    """Runs an APPROVED plan and VERIFIES the outcome by re-running a diagnostic. Returns a record with one of the eight final statuses."""
    if not confirmed:
        raise NotAllowed("A repair requires explicit user confirmation.")
    rec = {"plan": plan.id, "title": plan.title, "problem": problem_id, "started": datetime.now().isoformat(timespec="seconds"), "risk": plan.risk,
           "approved_by_user": True, "commands": plan_commands(plan), "restore_point": restore_point, "steps": [], "status": "", "outcome": "", "verification": None,
           "error": "", "rollback": plan.rollback}
    audit("repair_started", plan=plan.id, problem=problem_id, commands=rec["commands"])
    steps_ok, cancelled, v = True, False, None
    if plan.admin and not is_admin():
        rec["status"] = NEEDS_ADMIN
        rec["outcome"] = "Requires Administrator Permission - nothing was changed."
    else:
        for i, s in enumerate(plan.steps):
            if cancel.is_set():
                cancelled = True; break
            if progress:
                progress(int(i / max(len(plan.steps), 1) * 80), f"{s.title}...")
            r = run(s.args, s.timeout, cancel, on_output, input_text=s.input_text) if s.args else ps(s.script, s.timeout, cancel, s.env, on_output)
            rec["steps"].append({"title": s.title, "rc": r.rc, "ok": r.ok, "output": r.out[-3000:]})
            if r.cancelled:
                cancelled = True; break
            if not r.ok and not s.keep_going:
                steps_ok = False; rec["error"] = (r.error or r.out)[-1500:]; break
        restart = plan.restart and steps_ok and not cancelled
        verify = plan.verify or verify_override
        if steps_ok and not cancelled and not restart and verify:
            if progress:
                progress(85, "Verifying the result by running the diagnostic again...")
            try:
                v = verify(cancel)
                v = worst(v) if isinstance(v, list) else v
            except Exception as e:  # noqa
                log.exception("verification failed"); rec["error"] = f"Verification could not run: {e}"
        rec["status"] = final_status(cancelled=cancelled, steps_ok=steps_ok, restart=restart, verification=v)
        rec["verification"] = v.to_dict() if v is not None else None
        rec["outcome"] = rec["status"] + (f" - {v.summary}" if v is not None else (" - restart Windows, then rescan to verify." if restart else " - could not be verified automatically; rescan to confirm."))
    log.info("repair %s -> %s", plan.id, rec["status"])
    hist = repair_history.load(); hist.append(rec); repair_history.save(hist[-200:])
    audit("repair_finished", plan=plan.id, problem=problem_id, status=rec["status"], outcome=rec["outcome"])
    if progress:
        progress(100, rec["status"])
    return rec


def plan_start_services(names):
    allowed = [n for n in names if n in dg.ESSENTIAL_SERVICES]       # only the fixed essential list can ever be started
    return Plan("start_services", "Start essential services: " + ", ".join(allowed), "Starts the listed Windows services that should be running automatically.", "Low", True,
                [Step("Start services", script="$env:PCD_SVC -split ',' | ForEach-Object { Start-Service -Name $_ }", env={"PCD_SVC": ",".join(allowed)})],
                lambda c: dg.check_services(c), "Services can be stopped again from the Services console if needed.")


# ------------------------------------------------------------------ matching Windows media as DISM source
def find_iso_source(iso_path):
    """Mount an ISO and pick the image that matches THIS PC (edition, build, architecture).
    Returns dict(ok, message, source_args). Incompatible media is refused, never guessed."""
    if not os.path.isfile(iso_path) or not iso_path.lower().endswith(".iso"):
        return {"ok": False, "message": "Please choose a Windows installation .iso file."}
    cur = ps_json("$p=Get-ItemProperty 'HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion'; [pscustomobject]@{Edition=$p.EditionID;Build=$p.CurrentBuild;UBR=$p.UBR;Arch=$env:PROCESSOR_ARCHITECTURE}")
    if not cur:
        return {"ok": False, "message": "Could not read this PC's Windows edition/build."}
    cur = cur[0]
    mount = ps_json("$i=Mount-DiskImage -ImagePath $env:PCD_ISO -StorageType ISO -PassThru; $v=$i | Get-Volume; [pscustomobject]@{Drive=[string]$v.DriveLetter}", env={"PCD_ISO": iso_path})
    drive = (mount or [{}])[0].get("Drive")
    if not drive:
        return {"ok": False, "message": "The ISO could not be mounted."}
    wim = next((f"{drive}:\\sources\\install.{e}" for e in ("wim", "esd") if os.path.isfile(f"{drive}:\\sources\\install.{e}")), None)
    if not wim:
        dismount(iso_path)
        return {"ok": False, "message": "No sources\\install.wim or install.esd found - this is not a Windows installation ISO."}
    imgs = ps_json("Get-WindowsImage -ImagePath $env:PCD_WIM | ForEach-Object { Get-WindowsImage -ImagePath $env:PCD_WIM -Index $_.ImageIndex | Select-Object ImageIndex,ImageName,EditionId,Version,Architecture }",
                   timeout=300, env={"PCD_WIM": wim})
    arch = {"AMD64": 9, "ARM64": 12, "X86": 0}.get(str(cur.get("Arch")).upper())
    want_build = str(cur.get("Build"))
    for im in imgs or []:
        ver = str(im.get("Version", "")).split(".")
        if str(im.get("EditionId", "")).lower() == str(cur.get("Edition", "")).lower() and len(ver) > 2 and ver[2] == want_build and im.get("Architecture") == arch:
            warn = ""
            if len(ver) > 3 and ver[3].isdigit() and cur.get("UBR") and int(ver[3]) < int(cur["UBR"]):
                warn = " Note: the ISO is older than your installed updates, so DISM may still fail."
            kind = "ESD" if wim.lower().endswith(".esd") else "WIM"
            return {"ok": True, "message": f"Matching image found: {im.get('ImageName')} (build {'.'.join(ver)}).{warn}", "iso": iso_path,
                    "source_args": [f"/Source:{kind}:{wim}:{im.get('ImageIndex')}", "/LimitAccess"]}
    dismount(iso_path)
    have = ", ".join(sorted({f"{i.get('EditionId')} {i.get('Version')}" for i in imgs or []})) or "none"
    return {"ok": False, "message": f"This ISO does not match your PC (need edition {cur.get('Edition')}, build {want_build}, {cur.get('Arch')}). ISO contains: {have}. It was NOT used."}


def dismount(iso_path):
    ps("Dismount-DiskImage -ImagePath $env:PCD_ISO", env={"PCD_ISO": iso_path})


def plan_with_source(source_args):
    return Plan("dism_source", "DISM RestoreHealth from matching Windows media", "Repairs the component store using files from installation media that matches this PC.", "Medium", True,
                [Step("DISM RestoreHealth (offline source)", _dism("/RestoreHealth", *source_args), timeout=7200), Step("SFC /scannow", ["sfc.exe", "/scannow"], timeout=7200)],
                lambda c: dg.check_sfc(c), "Personal files are not touched.")


# ------------------------------------------------------------------ repair center categories
CHECKS = {
    "sfc": lambda c, o: dg.check_sfc(c, o), "dism": lambda c, o: dg.check_dism("CheckHealth", c, o), "component": lambda c, o: dg.check_component_store(c, o),
    "chkdsk": lambda c, o: dg.check_chkdsk(c, o), "storage": lambda c, o: dg.check_storage(c), "volumes": lambda c, o: dg.check_volumes(),
    "events": lambda c, o: dg.check_events(c), "ram_test": lambda c, o: dg.check_ram_test(), "devices": lambda c, o: dg.check_devices(cancel=c),
    "cpu_ram": lambda c, o: dg.check_cpu_ram(dg.gather_system_info(c), c), "startup": lambda c, o: dg.check_startup_security(c), "network": lambda c, o: dg.check_network(c),
    "defender": lambda c, o: dg.check_defender(c), "activation": lambda c, o: dg.check_activation(c), "gaming": lambda c, o: dg.check_gaming(c),
    "audio": lambda c, o: dg.check_service_group("audio", "Audio", ["Audiosrv", "AudioEndpointBuilder"], {"media", "audioendpoint"}, c),
    "bluetooth": lambda c, o: dg.check_service_group("bluetooth", "Bluetooth", ["bthserv"], {"bluetooth"}, c),
    "usb": lambda c, o: dg.check_devices({"usb", "hidclass"}, "usb", "USB devices", 8, c),
    "display": lambda c, o: dg.check_devices({"display", "monitor"}, "display", "Display devices", 8, c),
    "wu_health": lambda c, o: dg.check_windows_update(c), "services": lambda c, o: dg.check_services(c), "crashes": lambda c, o: dg.check_crashes(c),
    "reliability": lambda c, o: dg.check_reliability(c), "gpu": lambda c, o: dg.check_gpu(dg.gather_system_info(c), c), "performance": lambda c, o: dg.check_performance(c),
    "firewall": lambda c, o: dg.check_firewall(c), "battery": lambda c, o: dg.check_battery(c),
}

CATEGORIES = [  # (id, title, "what is happening?" options, checks, extra optional plans, guidance, launcher)
    ("corrupt", "Corrupted Windows files", ["Windows features crash or say files are corrupt", "Apps fail with system errors", "Not sure"], ["sfc", "dism", "component"], ["dism_restore"], "", "")
    , ("winupdate", "Windows Update problems", ["Updates fail to install", "Update stuck/downloading forever"], ["wu_health", "events", "dism", "volumes"], ["wu_services", "wu_cache_reset", "dism_restore"], "Make sure you have free disk space and internet access.", "winupdate")
    , ("bsod", "Blue screen errors", ["Random blue screens", "Blue screen after installing a driver"], ["crashes", "events", "ram_test", "storage", "devices"], [], "Note the stop code. Roll back the latest driver in Device Manager, test RAM and the drive.", "reliability")
    , ("dll", "Missing DLL errors", ["An app says a .dll is missing"], ["sfc", "dism"], ["dism_restore"], "Reinstall the affected program, or install the Microsoft Visual C++ Redistributable from microsoft.com. Never download single DLL files from websites.", "")
    , ("appcrash", "Application crashes", ["One app crashes", "Many apps crash"], ["reliability", "events", "sfc", "devices"], ["sfc_repair"], "Update or reinstall the affected app. If many apps crash, check drive health and RAM.", "reliability")
    , ("startup", "Startup problems", ["Slow to start", "Does not start normally"], ["startup", "volumes", "events", "chkdsk", "services"], ["chkdsk_spotfix"], "If Windows does not start at all, use Windows Recovery (Settings > Recovery > Advanced startup). PC Doctor Pro never edits boot configuration.", "recovery")
    , ("disk", "Disk errors", ["Files corrupt or drive makes noise", "Slow disk"], ["storage", "chkdsk", "volumes", "events"], ["chkdsk_spotfix"], "Back up your data before any disk repair.", "")
    , ("internet", "Internet problems", ["No internet", "Slow/unstable internet", "Websites do not load"], ["network"], ["net_basic", "net_renew", "net_reset"], "Restart your router first.", "")
    , ("driver", "Driver problems", ["A device does not work", "Graphics glitches"], ["devices", "gpu"], [], "Install drivers only from the PC maker (for HP: HP Support Assistant / support.hp.com) or the chip vendor. Back up the current driver before updating; roll back via Device Manager > Driver > Roll Back Driver.", "devmgmt")
    , ("highcpu", "High CPU usage", ["Fan loud and PC slow"], ["cpu_ram", "performance", "startup"], [], "Open Task Manager, sort by CPU and investigate the top process. Run a Defender scan if it is unknown.", "taskmgr")
    , ("highram", "High RAM usage", ["Memory always near full"], ["cpu_ram", "ram_test"], [], "Close memory-heavy apps and reduce startup apps.", "taskmgr")
    , ("slow", "Slow Windows performance", ["Slow everywhere", "Slow only at startup"], ["cpu_ram", "performance", "volumes", "storage", "startup"], [], "Free disk space and reduce startup apps. No exact speed gain can be promised.", "")
    , ("activation", "Windows activation problems", ["Windows says it is not activated"], ["activation"], [], "Use Settings > Activation > Troubleshoot. PC Doctor Pro does not use activation bypass tools.", "activation")
    , ("audio", "Audio problems", ["No sound", "Crackling sound"], ["audio"], ["audio_restart"], "Check the output device in Sound settings.", "sound")
    , ("bluetooth", "Bluetooth problems", ["Cannot pair", "Device keeps disconnecting"], ["bluetooth"], ["bt_restart"], "Remove and re-pair the device in Bluetooth settings.", "bluetooth")
    , ("usb", "USB device problems", ["USB device not recognised"], ["usb"], [], "Try another port/cable; disable USB selective suspend only if advised by your PC maker.", "devmgmt")
    , ("display", "Display problems", ["No signal or flicker", "Wrong resolution"], ["display"], [], "Reseat the cable, update the graphics driver from the official source.", "display")
    , ("gaming", "Gaming performance problems", ["Low FPS", "Stuttering"], ["gaming", "cpu_ram", "storage"], ["power_balanced"], "Update the graphics driver, close background apps, make sure Game Mode is on. No FPS gain is guaranteed.", "gamemode"),
]
