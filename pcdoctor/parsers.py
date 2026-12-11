"""Pure functions that interpret command output. No Windows access - fully unit-testable.
NOTE: sfc/dism/chkdsk text is matched in English. On other display languages the parsers fall back to
'unrecognised output' instead of guessing."""
import re
from .models import FAIL, PASS, UNSUPPORTED, WARN, Result

DISM_ERRORS = {
    "0x800f081f": ("DISM_SOURCE_MISSING", "The repair source files could not be found."),
    "0x800f0906": ("DISM_SOURCE_MISSING", "Windows could not download the repair source files."),
    "0x800f0907": ("DISM_SOURCE_MISSING", "A Group Policy setting blocks downloading repair files."),
    "0x800f0950": ("DISM_SOURCE_MISSING", "The repair source is not available."),
    "0x800f0831": ("DISM_SOURCE_MISSING", "A required package/manifest is missing."),
    "0x800706ba": ("DISM_SERVICE", "The RPC server is unavailable (servicing service not reachable)."),
    "0x80070005": ("DISM_ACCESS", "Access denied - run as administrator."),
    "740": ("DISM_ACCESS", "Elevated (administrator) rights are required."),
    "87": ("DISM_PARAM", "DISM did not accept the parameter (unsupported on this Windows build)."),
    "50": ("DISM_UNSUPPORTED", "The request is not supported on this system."),
}


def dism_error_code(text):
    m = re.search(r"Error:\s*(0x[0-9a-fA-F]+|\d+)", text)
    return m.group(1).lower() if m else ""


def parse_sfc(text, rc=0, verify_only=False):
    t = text.lower()
    if "must be an administrator" in t or "administrator running a console session" in t:
        return Result("sfc", "System File Checker", UNSUPPORTED, "Needs administrator rights.", stage=4,
                      recommendation="Restart PC Doctor Pro as administrator.")
    if "did not find any integrity violations" in t:
        return Result("sfc", "System File Checker", PASS, "No integrity violations found.", text, "SFC_OK", stage=4)
    if "found corrupt files and successfully repaired" in t:
        return Result("sfc", "System File Checker", WARN, "Corrupt files were found and repaired.", text, "SFC_REPAIRED", stage=4,
                      recommendation="Verify with a new SFC scan. Details: C:\\Windows\\Logs\\CBS\\CBS.log")
    if "found corrupt files but was unable to fix" in t:
        return Result("sfc", "System File Checker", FAIL, "Corrupt system files found that could not be repaired.", text, "SFC_UNFIXABLE", stage=4,
                      recommendation="Run DISM RestoreHealth, then run SFC again.")
    if "found integrity violations" in t and verify_only:
        return Result("sfc", "System File Checker", FAIL, "Integrity violations found (verify-only scan: nothing was changed).", text, "SFC_VIOLATIONS", stage=4,
                      recommendation="Run the repair: DISM RestoreHealth, then sfc /scannow.")
    if "could not perform the requested operation" in t or "unable to start repair service" in t or "pending" in t and "repair" in t:
        return Result("sfc", "System File Checker", WARN, "SFC could not run (a repair or restart may be pending).", text, "SFC_NOT_RUN", stage=4,
                      recommendation="Restart Windows and try again, or run from Windows Recovery.")
    return Result("sfc", "System File Checker", WARN, "Output not recognised (non-English Windows or unexpected result). Review details.",
                  text, "SFC_UNKNOWN", stage=4, limited=True)


def parse_dism(text, rc=0, rid="dism_check", title="Component store health (DISM)", stage=5):
    t = text.lower()
    code = dism_error_code(text)
    if code in DISM_ERRORS:
        c, why = DISM_ERRORS[code]
        status = UNSUPPORTED if c in ("DISM_ACCESS", "DISM_PARAM", "DISM_UNSUPPORTED") else FAIL
        rec = {"DISM_SOURCE_MISSING": "Check Windows Update/internet access, then retry. If it still fails, use matching Windows installation media as the repair source.",
               "DISM_ACCESS": "Restart PC Doctor Pro as administrator."}.get(c, "See the DISM log: C:\\Windows\\Logs\\DISM\\dism.log")
        return Result(rid, title, status, f"DISM error {code}: {why}", text, c, rec, stage=stage)
    if "no component store corruption detected" in t:
        return Result(rid, title, PASS, "No component store corruption detected.", text, "DISM_OK", stage=stage)
    if "component store is repairable" in t:
        return Result(rid, title, WARN, "The component store is damaged but repairable.", text, "DISM_REPAIRABLE", stage=stage,
                      recommendation="Run DISM RestoreHealth, then SFC.")
    if "cannot be repaired" in t:
        return Result(rid, title, FAIL, "The component store cannot be repaired automatically.", text, "DISM_UNREPAIRABLE", stage=stage,
                      recommendation="Back up your files and consider an in-place repair install of Windows.")
    if "restore operation completed successfully" in t:
        return Result(rid, title, PASS, "RestoreHealth completed successfully.", text, "DISM_RESTORED", stage=stage)
    if "operation completed successfully" in t and rc == 0:
        return Result(rid, title, PASS, "Operation completed successfully.", text, "DISM_OK", stage=stage)
    return Result(rid, title, WARN, "Output not recognised. Review details.", text, "DISM_UNKNOWN", stage=stage, limited=True)


def parse_component_store(text):
    t = text.lower()
    if dism_error_code(text) in ("740", "0x80070005"):
        return Result("component_store", "Component store analysis", UNSUPPORTED, "Needs administrator rights.", stage=5,
                      recommendation="Restart PC Doctor Pro as administrator.")
    keep = [l.strip() for l in text.splitlines() if any(k in l for k in ("Size", "Reclaimable", "Cleanup Recommended", "Last Cleanup"))]
    if "component store cleanup recommended : yes" in t:
        return Result("component_store", "Component store analysis", PASS, "Cleanup is recommended (not an error).", "\n".join(keep),
                      "CS_CLEANUP", stage=5, recommendation="Optional: run Component Cleanup to reclaim space from superseded updates.")
    if keep:
        return Result("component_store", "Component store analysis", PASS, "Component store analysed.", "\n".join(keep), "CS_OK", stage=5)
    return Result("component_store", "Component store analysis", WARN, "Output not recognised.", text, "CS_UNKNOWN", stage=5, limited=True)


def parse_chkdsk(text, rc, drive="C:"):
    t = text.lower()
    if "access denied" in t or "insufficient privileges" in t or "sufficient privileges" in t:
        return Result("chkdsk", f"File system check ({drive})", UNSUPPORTED, "Needs administrator rights.", stage=3,
                      recommendation="Restart PC Doctor Pro as administrator.")
    if "found no problems" in t:
        return Result("chkdsk", f"File system check ({drive})", PASS, "No file system problems found.", text, "CHKDSK_OK", stage=3)
    if "found problems" in t or "errors found" in t or rc == 3 or "corrupt" in t:
        return Result("chkdsk", f"File system check ({drive})", FAIL, "File system problems were found.", text, "CHKDSK_ERRORS", stage=3,
                      recommendation="Back up important files, then run a spot fix (may need a restart).")
    if rc == 0:
        return Result("chkdsk", f"File system check ({drive})", PASS, "Scan finished with no errors reported.", text, "CHKDSK_OK", stage=3, limited=True)
    return Result("chkdsk", f"File system check ({drive})", WARN, "Output not recognised.", text, "CHKDSK_UNKNOWN", stage=3, limited=True)


def parse_ping(text, rc):
    """Returns dict(loss=int|None, avg=int|None, reachable=bool)."""
    loss = re.search(r"\((\d+)% loss\)", text) or re.search(r"([\d.]+)% packet loss", text)   # Windows / macOS+Linux
    avg = re.search(r"Average = (\d+)ms", text) or re.search(r"= [\d.]+/([\d.]+)/", text)
    loss_v = int(float(loss.group(1))) if loss else None
    return {"loss": loss_v, "avg": int(float(avg.group(1))) if avg else None,
            "reachable": (loss_v < 100) if loss_v is not None else rc == 0}


def parse_nslookup(text):
    t = text.lower()
    if any(k in t for k in ("can't find", "timed out", "non-existent", "no response", "refused")):
        return False
    return bool(re.search(r"address(es)?:", t))
