"""Result model and honest health scoring."""
from dataclasses import asdict, dataclass, field
from datetime import datetime

PASS, WARN, FAIL, UNSUPPORTED, SKIPPED = "PASS", "WARN", "FAIL", "UNSUPPORTED", "SKIPPED"
STAGES = {1: "System information", 2: "CPU and RAM", 3: "SSD and HDD", 4: "Windows file integrity",
          5: "Component store", 6: "Microsoft Defender", 7: "Network", 8: "Devices and drivers",
          9: "Windows error history", 10: "Battery and power", 11: "Windows Update and services", 12: "Crash and reliability history"}


@dataclass
class Result:
    id: str
    title: str
    status: str
    summary: str = ""
    details: str = ""
    code: str = ""                 # machine-readable finding code used by the rule engine
    recommendation: str = ""
    limited: bool = False          # passed, but with incomplete data (e.g. no SMART counters)
    stage: int = 0
    data: dict = field(default_factory=dict)
    when: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))

    def to_dict(self):
        return asdict(self)


def unsupported(rid, title, why, stage=0, status=UNSUPPORTED, rec=""):
    return Result(rid, title, status, why, stage=stage, recommendation=rec)


MIN_CHECKS = 5
POINTS = {PASS: 1.0, WARN: 0.6, FAIL: 0.1}


def health_score(results):
    """Return (score|None, label, complete). Score only reflects checks that really ran.
    It is capped below 100 whenever anything failed, was skipped, unsupported or had limited data."""
    measured = [r for r in results if r.status in POINTS]
    if len(measured) < MIN_CHECKS:  # too little real data - never show a number that looks authoritative
        return None, "Not enough data", False
    pts = [POINTS[r.status] * (0.85 if (r.status == PASS and r.limited) else 1.0) for r in measured]
    score = round(sum(pts) / len(pts) * 100)
    incomplete = any(r.status in (UNSUPPORTED, SKIPPED) or r.limited for r in results)
    if any(r.status in (WARN, FAIL) for r in results) or incomplete:
        score = min(score, 95 if not any(r.status in (WARN, FAIL) for r in results) else 99)
    if any(r.status == FAIL for r in results):
        score = min(score, 74)
    label = "Excellent" if score >= 90 else "Good" if score >= 75 else "Fair" if score >= 50 else "Poor"
    if any(r.status == FAIL for r in results) and score < 50:
        label = "Critical"
    return score, label, not incomplete


# ---- final repair statuses (a repair is only "Successfully Fixed" when a re-run diagnostic confirms it)
FIXED, PARTIAL, FAILED = "Successfully Fixed", "Partially Fixed", "Failed to Repair"
NEEDS_RESTART, NEEDS_ADMIN = "Requires Restart", "Requires Administrator Permission"
NEEDS_MANUAL, NEEDS_HARDWARE, SKIPPED_BY_USER = "Requires Manual Intervention", "Hardware Replacement Required", "Skipped by User"
ALL_STATUSES = [FIXED, PARTIAL, FAILED, NEEDS_RESTART, NEEDS_ADMIN, NEEDS_MANUAL, NEEDS_HARDWARE, SKIPPED_BY_USER]


def final_status(*, cancelled=False, admin_missing=False, steps_ok=True, restart=False, verification=None):
    """Map what actually happened to one of the eight statuses. verification = Result of the re-run diagnostic."""
    if admin_missing:
        return NEEDS_ADMIN
    if cancelled:
        return SKIPPED_BY_USER
    if not steps_ok:
        return FAILED
    if restart:
        return NEEDS_RESTART
    if verification is None:
        return NEEDS_MANUAL            # cannot be verified automatically -> never claimed as fixed
    if verification.status == PASS:
        return FIXED
    if verification.status == WARN:
        return PARTIAL
    if verification.status == FAIL:
        return FAILED
    return NEEDS_MANUAL                # verification itself was unsupported/skipped
