"""Problem engine: SCAN -> DETECT -> EXPLAIN -> ASK PERMISSION -> REPAIR -> VERIFY -> REPORT.
Nothing here changes the computer by itself: run_repair() is only called after the user approved that exact repair."""
import shutil
import socket
from dataclasses import asdict, dataclass, field

from . import diagnostics as dg
from . import repair
from .core import IS_WINDOWS, audit, is_admin, later_store, validate_args, UnsafeCommand
from .models import FAIL, FIXED, NEEDS_HARDWARE, NEEDS_MANUAL, PASS, SKIPPED_BY_USER, WARN, Result

SEVERITIES = ["Critical", "High", "Medium", "Low"]

# code -> severity, plain-language explanation, ordered list of safe repair alternatives, hardware?, re-check used to verify, optional launcher override
INFO = {
    "SFC_UNFIXABLE": dict(sev="High", why="Windows found damaged system files and could not repair them itself. This can cause crashes, failed updates and odd errors.", alts=["dism_restore", "dism_source"], recheck="sfc"),
    "SFC_VIOLATIONS": dict(sev="High", why="System files do not match the originals (the scan was read-only, so nothing was changed yet).", alts=["dism_restore", "dism_source"], recheck="sfc"),
    "SFC_REPAIRED": dict(sev="Low", why="Windows found damaged files and already repaired them. Worth re-checking and looking for the underlying cause (disk or shutdown problems).", alts=["sfc_verify"], recheck="sfc"),
    "SFC_NOT_RUN": dict(sev="Medium", why="System File Checker could not run, often because a repair or restart is pending.", alts=[], recheck="sfc"),
    "DISM_REPAIRABLE": dict(sev="High", why="The Windows component store (the source Windows repairs itself from) is damaged but can be repaired.", alts=["dism_restore", "dism_source"], recheck="dism"),
    "DISM_SOURCE_MISSING": dict(sev="High", why="DISM could not find the files it needs to repair Windows - usually Windows Update cannot be reached or the files are missing.", alts=["wu_services", "dism_source"], recheck="dism"),
    "DISM_UNREPAIRABLE": dict(sev="Critical", why="The component store is too damaged to repair automatically. A repair install of Windows is usually needed.", alts=[], recheck="dism"),
    "CHKDSK_ERRORS": dict(sev="Critical", why="The file system on your drive has errors. Left alone they can corrupt files or stop Windows starting.", alts=["chkdsk_spotfix", "chkdsk_fix"], recheck="chkdsk"),
    "DEFENDER_OFF": dict(sev="Critical", why="Real-time virus protection is off, so malware would not be stopped.", alts=["defender_rt_on"], recheck="defender"),
    "DEFENDER_SIG_OLD": dict(sev="High", why="Virus definitions are out of date, so new threats may be missed.", alts=["defender_update"], recheck="defender"),
    "THREAT_ACTIVE": dict(sev="Critical", why="Microsoft Defender reports an active threat on this PC.", alts=[], recheck="defender"),
    "NO_AV": dict(sev="Critical", why="No antivirus product is reporting protection.", alts=[], recheck="defender"),
    "FIREWALL_OFF": dict(sev="High", why="Windows Firewall is off for at least one network type, so incoming connections are not filtered.", alts=[], recheck="firewall"),
    "RAM_ERRORS": dict(sev="Critical", why="The Windows memory test found errors, which means a memory module is probably faulty.", alts=[], hw=True, recheck="ram_test"),
    "RAM_UNTESTED": dict(sev="Low", why="Your RAM has never been tested with the Windows Memory Diagnostic, so memory health is unknown.", alts=[], recheck="ram_test"),
    "STORAGE_WARN": dict(sev="High", why="A drive shows warning signs (health status, wear, temperature or error counters).", alts=[], recheck="storage"),
    "LOW_SPACE": dict(sev="Medium", why="A drive is almost full. Windows slows down and cannot install updates when space runs out.", alts=[], recheck="volumes", launch="page:Cleaner"),
    "NET_DOWN": dict(sev="High", why="No internet connection could be established.", alts=["net_basic", "net_renew", "net_reset"], recheck="network"),
    "NET_DNS": dict(sev="Medium", why="The internet works but website names cannot be looked up (DNS problem).", alts=["net_basic", "net_renew"], recheck="network"),
    "NET_LOSS": dict(sev="Medium", why="Data packets are getting lost, which causes slow or unstable internet.", alts=["net_basic"], recheck="network"),
    "DEVICE_ERRORS": dict(sev="Medium", why="Windows reports devices with problems (usually a missing, corrupt or incompatible driver).", alts=[], recheck="devices"),
    "EVENTS_SERIOUS": dict(sev="High", why="The Windows event log contains serious error types (crashes, disk or hardware errors) from the last 14 days.", alts=[], recheck="events"),
    "BATTERY_WORN": dict(sev="Medium", why="The battery holds much less charge than when it was new. This is normal ageing and cannot be repaired by software.", alts=[], hw=True, recheck="battery"),
    "HIGH_CPU": dict(sev="Medium", why="The processor is almost fully busy, which makes the PC feel slow.", alts=[], recheck="cpu_ram", launch="page:Performance"),
    "HIGH_RAM": dict(sev="Medium", why="Memory is almost full, so Windows has to use the slower disk instead.", alts=[], recheck="cpu_ram", launch="page:Performance"),
    "SUSPICIOUS_ITEMS": dict(sev="Medium", why="Some startup items, scheduled tasks or connections look unusual. This is a heuristic, not proof of malware.", alts=[], recheck="startup", launch="page:Security"),
    "POWER_PLAN": dict(sev="Low", why="The Power Saver plan limits performance.", alts=["power_balanced"], recheck="gaming"),
    "ACTIVATION": dict(sev="Medium", why="Windows reports that it is not fully activated.", alts=[], recheck="activation"),
    "SERVICES_STOPPED": dict(sev="Medium", why="Essential Windows services that should run automatically are stopped.", alts=["start_services"], recheck="services"),
    "WIN10_EOS": dict(sev="High", why="This version of Windows no longer receives free security updates from Microsoft (support ended 14 October 2025 unless enrolled in ESU).", alts=[], recheck=""),
    "OLD_WINDOWS": dict(sev="High", why="This Windows version is too old to be supported.", alts=[], recheck=""),
    "WU_DISABLED": dict(sev="Medium", why="Windows Update services are disabled, so updates cannot install.", alts=[], recheck="wu_health"),
    "WU_PENDING_REBOOT": dict(sev="Medium", why="Windows finished installing updates but needs a restart to complete them.", alts=[], recheck="wu_health"),
    "WU_FAILURES": dict(sev="High", why="Windows updates failed to install recently.", alts=["wu_services", "wu_cache_reset", "dism_restore"], recheck="wu_health"),
    "WU_STALE": dict(sev="Low", why="No Windows update has been installed for a long time.", alts=[], recheck="wu_health", launch="winupdate"),
    "BSOD_RECENT": dict(sev="High", why="Windows crashed with a blue screen recently.", alts=[], recheck="crashes"),
    "UNEXPECTED_SHUTDOWN": dict(sev="Medium", why="The PC shut down or restarted without a clean shutdown several times.", alts=[], recheck="crashes"),
    "APP_CRASHES": dict(sev="Medium", why="One or more programs crash repeatedly.", alts=[], recheck="reliability"),
    "GPU_DRIVER_OLD": dict(sev="Low", why="The graphics driver is old. A newer official driver may fix bugs and improve stability.", alts=[], recheck="gpu"),
    "GPU_HOT": dict(sev="High", why="The graphics card is running very hot, which can cause crashes and shorten its life.", alts=[], recheck="gpu"),
    "PERF_PROCESS": dict(sev="Medium", why="A program is using a lot of processor time.", alts=[], recheck="performance", launch="page:Performance"),
    "PERF_STARTUP": dict(sev="Low", why="Many programs start with Windows, which slows sign-in.", alts=[], recheck="performance", launch="page:Performance"),
    "STORAGE_HW": dict(sev="Critical", why="A drive reports that it is failing.", alts=[], hw=True, recheck="storage"),
}


@dataclass
class Problem:
    id: str
    result_id: str
    code: str
    title: str
    summary: str
    explanation: str
    causes: list
    confirmed: bool
    severity: str
    action: str
    alternatives: list
    launch: str = ""
    hardware: bool = False
    recheck: str = ""
    data: dict = field(default_factory=dict)
    state: str = "Open"          # Open / Skipped / Later / Resolved
    status: str = ""             # one of the eight final statuses once something happened
    attempts: list = field(default_factory=list)

    def to_dict(self):
        return asdict(self)


def _res(r):
    return r if isinstance(r, Result) else Result(**r)


def build_problems(results):
    """One Problem per detected issue (never merged), sorted by severity."""
    later = set(later_store.load())
    out, seen = [], set()
    for r in map(_res, results):
        if r.status not in (WARN, FAIL) and r.code != "RAM_UNTESTED":
            continue
        info, rule = INFO.get(r.code), repair.RULES.get(r.code)
        pid = f"{r.id}:{r.code or 'generic'}"
        if pid in seen:
            continue
        seen.add(pid)
        causes, confirmed, action, plan, launch = rule if rule else ([], False, r.recommendation, "", "")
        sev = info["sev"] if info else ("High" if r.status == FAIL else "Low")
        hw = bool(info and info.get("hw"))
        if r.code == "LOW_SPACE" and r.status == FAIL:
            sev = "High"
        if r.code == "STORAGE_WARN" and r.status == FAIL:
            sev, hw = "Critical", True
        if r.code == "BATTERY_WORN" and r.status == WARN:
            sev = "Low"
        alts = list(info["alts"]) if info else ([plan] if plan else [])
        p = Problem(pid, r.id, r.code, r.title, r.summary, info["why"] if info else r.summary, list(causes), confirmed, sev, action or r.recommendation, alts,
                    (info or {}).get("launch", launch) or launch, hw, (info or {}).get("recheck", ""), dict(r.data or {}))
        if pid in later:
            p.state = "Later"
        out.append(p)
    return sorted(out, key=lambda p: SEVERITIES.index(p.severity))


# ------------------------------------------------------------------ plans and prerequisites
def plans_for(problem):
    plans = repair.get_plans()
    out = []
    for pid in problem.alternatives:
        if pid == "start_services":
            if problem.data.get("names"):
                out.append(repair.plan_start_services(problem.data["names"]))
        elif pid in plans:
            out.append(plans[pid])
    return out


def next_plan(problem):
    """First safe alternative not tried yet (the user must approve it separately)."""
    tried = {a.get("plan") for a in problem.attempts}
    return next((p for p in plans_for(problem) if p.id not in tried), None)


def check_prerequisites(plan, drive=dg.SYS_DRIVE):
    blockers, warnings = [], []
    if plan.admin and not is_admin():
        blockers.append("Administrator rights are required.")
    try:
        free = shutil.disk_usage(drive + "\\" if IS_WINDOWS else "/").free
        if free < plan.min_free_gb * 1024 ** 3:
            blockers.append(f"Not enough free space on {drive}: {free / 1024 ** 3:.1f} GB free, {plan.min_free_gb:g} GB needed. Free some space first (Cleaner).")
    except OSError:
        warnings.append("Free disk space could not be checked.")
    for st in plan.steps:
        try:
            validate_args(st.args or ["powershell.exe", "-Command", st.script])
        except UnsafeCommand as e:
            blockers.append(f"Blocked as unsafe: {e}")
    try:
        import psutil
        b = psutil.sensors_battery()
        if plan.long_running and b is not None and not b.power_plugged and b.percent < 50:
            warnings.append(f"Battery is at {b.percent:.0f}% and not charging - plug in the charger before a long repair.")
    except Exception:  # noqa
        pass
    if plan.internet:
        try:
            socket.create_connection(("1.1.1.1", 53), 2).close()
        except OSError:
            warnings.append("No internet connection detected; this repair needs internet access (or installation media).")
    if plan.restart:
        warnings.append("A restart is needed to finish this repair.")
    return {"ok": not blockers, "blockers": blockers, "warnings": warnings, "restore_point": plan.risk in ("Medium", "High"),
            "admin_only": blockers == ["Administrator rights are required."]}


def _verify_for(problem):
    chk = repair.CHECKS.get(problem.recheck)
    return (lambda c: repair.worst(chk(c, None))) if chk else None


def run_repair(problem, plan, cancel, progress=None, on_output=None, restore_point=None):
    """Execute ONE approved repair and verify it. Call only after the user approved this plan for this problem."""
    audit("repair_approved", problem=problem.id, plan=plan.id, restore_point=restore_point)
    pre = check_prerequisites(plan)
    if pre["blockers"] and not pre["admin_only"]:
        rec = {"plan": plan.id, "title": plan.title, "problem": problem.id, "risk": plan.risk, "approved_by_user": True, "commands": repair.plan_commands(plan), "steps": [],
               "status": NEEDS_MANUAL, "outcome": NEEDS_MANUAL + " - " + " ".join(pre["blockers"]), "verification": None, "error": " ".join(pre["blockers"]),
               "started": __import__("datetime").datetime.now().isoformat(timespec="seconds"), "restore_point": restore_point, "rollback": plan.rollback}
        audit("repair_blocked", problem=problem.id, plan=plan.id, blockers=pre["blockers"])
    else:
        rec = repair.execute_plan(plan, cancel, progress, on_output, confirmed=True, verify_override=_verify_for(problem), problem_id=problem.id, restore_point=restore_point)
    rec["prerequisites"] = pre
    problem.attempts.append(rec)
    problem.status = rec["status"]
    if rec["status"] == FIXED:
        problem.state = "Resolved"
        later_store.save([i for i in later_store.load() if i != problem.id])
    return rec


def manual_outcome(problem):
    """For problems with no safe automatic repair: record honestly why and what the user must do."""
    status = NEEDS_HARDWARE if problem.hardware else NEEDS_MANUAL
    rec = {"plan": "manual", "title": "Manual action needed", "problem": problem.id, "status": status, "outcome": status + " - " + problem.action, "commands": [], "steps": [],
           "verification": None, "approved_by_user": True, "started": __import__("datetime").datetime.now().isoformat(timespec="seconds"), "error": "", "risk": "n/a"}
    problem.attempts.append(rec)
    problem.status = status
    audit("manual_guidance", problem=problem.id, status=status)
    return rec


# ------------------------------------------------------------------ user decisions (Repair Now / Skip / View Details / Repair Later)
def decide(problem, decision):
    audit("decision", problem=problem.id, decision=decision, severity=problem.severity)
    if decision == "skip":
        problem.state, problem.status = "Skipped", SKIPPED_BY_USER
    elif decision == "later":
        problem.state = "Later"
        ids = later_store.load()
        if problem.id not in ids:
            later_store.save(ids + [problem.id])
    elif decision == "repair_now" and problem.state in ("Skipped", "Later"):
        problem.state = "Open"
        later_store.save([i for i in later_store.load() if i != problem.id])
    return problem


def command_text(plan):
    return "\n".join(repair.plan_commands(plan)) or "(guided - no command; you select installation media)"
