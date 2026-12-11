"""Report export: TXT, HTML, CSV and a dependency-free PDF writer."""
import csv
import html
import io
import textwrap
from datetime import datetime
from pathlib import Path

from . import APP_NAME, VERSION
from . import core
from .core import DEFAULT_REPORT_DIR
from .repair import diagnose

ORDER = {"FAIL": 0, "WARN": 1, "UNSUPPORTED": 2, "SKIPPED": 3, "PASS": 4}
KINDS = {"health": "Complete system health report", "quick": "Quick scan report", "full": "Full scan report", "security": "Security report", "performance": "Performance report",
         "storage": "Storage report", "hardware": "Hardware report", "repair": "Repair report"}
_STAGES = {"security": {6}, "storage": {3}, "hardware": {2, 3, 8, 10}, "performance": {2}}
_DECISION_EVENTS = {"decision", "repair_approved", "repair_started", "repair_finished", "repair_blocked", "manual_guidance", "backup_created", "backup_verified", "backup_restored", "config_backup"}


def filter_report(rep, kind="health"):
    """Return a copy of the report limited to what the chosen report type covers."""
    r = dict(rep)
    r["kind"] = kind
    if kind in _STAGES:
        keep = _STAGES[kind]
        r["results"] = [x for x in rep["results"] if x.get("stage") in keep or (kind == "performance" and x.get("id", "").startswith(("perf", "cpu_ram")))]
        r["problems"] = [p for p in rep.get("problems", []) if p.get("result_id") in {x["id"] for x in r["results"]}]
    elif kind == "repair":
        r["results"] = []
    return r


def _activity(rep):
    since = (rep.get("when") or "")[:19]
    return [e for e in core.read_activity(400) if e.get("event") in _DECISION_EVENTS and e.get("time", "") >= since][-80:]


def _sections(rep):
    res = sorted(rep["results"], key=lambda r: ORDER.get(r["status"], 9))
    groups = {k: [r for r in res if r["status"] == k] for k in ("PASS", "WARN", "FAIL", "UNSUPPORTED", "SKIPPED")}
    return res, groups, diagnose(res)


def _repair_lines(rep):
    L = []
    for r in rep.get("repairs", []):
        v = r.get("verification") or {}
        L += [f"  - {r.get('started')}  {r.get('title')}  [risk: {r.get('risk', '?')}]", f"      Result: {r.get('status') or r.get('outcome')}",
              "      Commands: " + " | ".join(r.get("commands") or ["(none)"]),
              f"      User approval: {'yes' if r.get('approved_by_user') else 'no'}  Restore point: {(r.get('restore_point') or {}).get('ok', 'not requested')}"]
        if v:
            L.append(f"      Verification ({v.get('title')}): {v.get('status')} - {v.get('summary')}")
        if r.get("error"):
            L.append("      Error output: " + r["error"].replace("\n", " ")[:300])
    return L or ["  None in this session."]


def to_text(rep):
    c = rep["computer"]
    res, g, findings = _sections(rep)
    kind = KINDS.get(rep.get("kind", "health"), "Diagnostic report")
    score = "n/a" if rep.get("score") is None else f"{rep['score']}/100 ({rep['label']})" + ("" if rep.get("complete") else " - INCOMPLETE: some checks did not run or had limited data")
    if rep.get("score") is None:
        score = f"not shown - {rep.get('label', 'not enough real data')}"
    L = [f"{APP_NAME} {VERSION} - {kind}", f"Scan: {rep['when']}  Mode: {rep.get('mode')}", "=" * 78, "",
         "COMPUTER", f"  {c.get('manufacturer', '')} {c.get('model', '')}".rstrip(), f"  OS: {c.get('os')} {c.get('display_version', '')} build {c.get('build')} ({c.get('arch')})",
         f"  CPU: {c.get('cpu')}  ({c.get('cores')} cores / {c.get('threads')} threads)", f"  RAM: {c.get('ram_gb')} GB   Uptime: {c.get('uptime_hours')} h",
         "  GPU: " + "; ".join(f"{x.get('Name')} (driver {x.get('Driver')})" for x in c.get("gpus", [])), "  Drives: " + "; ".join(f"{d.get('Name')} {d.get('Media')}" for d in c.get("disks", [])), ""]
    if rep.get("kind", "health") != "repair":
        L += [f"HEALTH SCORE: {score}", f"  Passed {len(g['PASS'])} | Warnings {len(g['WARN'])} | Failed {len(g['FAIL'])} | Unsupported {len(g['UNSUPPORTED'])} | Skipped {len(g['SKIPPED'])}", ""]
    for r in res:
        L += [f"[{r['status']}] {r['title']}", f"    {r['summary']}"]
        if r.get("recommendation"):
            L.append(f"    Recommended: {r['recommendation']}")
        if r.get("details"):
            L += ["    " + ln for ln in r["details"].splitlines()[:12]]
        L.append("")
    L.append("DETECTED PROBLEMS")
    probs = rep.get("problems")
    if probs:
        for p in probs:
            L += [f"  [{p['severity']}] {p['title']}  - state: {p['state']}" + (f", last result: {p['status']}" if p.get("status") else ""), f"      {p['explanation']}",
                  f"      Possible causes: {', '.join(p['causes']) or 'n/a'} (confirmed: {'yes' if p['confirmed'] else 'no'})", f"      Recommended: {p['action']}"]
    else:
        L += [f"  - {f.detected}\n      Possible causes: {', '.join(f.possible_causes) or 'n/a'} (confirmed: {'yes' if f.confirmed else 'no'})\n      Recommended: {f.action}" for f in findings] or ["  None."]
    L += ["", "REPAIR ATTEMPTS (every repair needs the user's approval and is verified afterwards)"] + _repair_lines(rep)
    act = _activity(rep)
    L += ["", "USER DECISIONS AND ACTIVITY"] + ([f"  {e['time']}  {e['event']}  " + ", ".join(f"{k}={v}" for k, v in e.items() if k not in ("time", "event") and not isinstance(v, (list, dict)))[:150] for e in act] or ["  None recorded."])
    return "\n".join(L)


def to_html(rep):
    res, g, findings = _sections(rep)
    col = {"PASS": "#22c55e", "WARN": "#f59e0b", "FAIL": "#ef4444", "UNSUPPORTED": "#94a3b8", "SKIPPED": "#94a3b8"}
    sev = {"Critical": "#ef4444", "High": "#f59e0b", "Medium": "#60a5fa", "Low": "#94a3b8"}
    e = html.escape
    rows = "".join(f"<tr><td style='color:{col[r['status']]};font-weight:700'>{r['status']}</td><td>{e(r['title'])}</td><td>{e(r['summary'])}<br><small>{e(r.get('recommendation', ''))}</small>"
                   f"<details><summary>details</summary><pre>{e(r.get('details', ''))}</pre></details></td></tr>" for r in res)
    probs = rep.get("problems") or []
    fx = "".join(f"<li><b style='color:{sev.get(p['severity'], '#fff')}'>[{e(p['severity'])}]</b> <b>{e(p['title'])}</b> <small>state: {e(p['state'])}{' / ' + e(p['status']) if p.get('status') else ''}</small><br>{e(p['explanation'])}<br>"
                 f"Possible causes: {e(', '.join(p['causes']))} (confirmed: {'yes' if p['confirmed'] else 'no'})<br>Recommended: {e(p['action'])}</li>" for p in probs) or \
         "".join(f"<li><b>{e(f.detected)}</b><br>Recommended: {e(f.action)}</li>" for f in findings) or "<li>None</li>"
    rp = "".join(f"<li><b>{e(str(r.get('started')))}</b> {e(str(r.get('title')))} - <b>{e(str(r.get('status') or r.get('outcome')))}</b><br><small>Commands: {e(' | '.join(r.get('commands') or []))}<br>"
                 f"User approval: {'yes' if r.get('approved_by_user') else 'no'}; verification: {e(str((r.get('verification') or {}).get('summary', 'none')))}"
                 f"{'<br>Error: ' + e(r['error'][:300]) if r.get('error') else ''}</small></li>" for r in rep.get("repairs", [])) or "<li>None in this session</li>"
    act = "".join(f"<li><small>{e(a['time'])} {e(a['event'])} {e(', '.join(f'{k}={v}' for k, v in a.items() if k not in ('time', 'event') and not isinstance(v, (list, dict)))[:150])}</small></li>" for a in _activity(rep)) or "<li>None recorded</li>"
    sc = "not shown (not enough real data)" if rep.get("score") is None else f"{rep['score']}/100 ({e(rep['label'])})" + ("" if rep.get("complete") else " - incomplete")
    c = rep["computer"]
    title = KINDS.get(rep.get("kind", "health"), "Diagnostic report")
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><title>{APP_NAME} - {e(title)}</title><style>
body{{font:15px Segoe UI,Arial,sans-serif;background:#0b1220;color:#e2e8f0;margin:0;padding:32px;max-width:1000px;margin:auto}}
h1{{margin:0}}table{{width:100%;border-collapse:collapse}}td{{padding:8px;border-bottom:1px solid #1e293b;vertical-align:top}}pre{{white-space:pre-wrap}}
.card{{background:#111c33;border-radius:12px;padding:16px;margin:16px 0}}</style>
<h1>{APP_NAME} {VERSION} - {e(title)}</h1><p>{e(rep['when'])} | mode: {e(str(rep.get('mode')))}</p>
<div class=card><b>{e(str(c.get('manufacturer', '')))} {e(str(c.get('model', '')))}</b><br>{e(str(c.get('os')))} build {e(str(c.get('build')))} | {e(str(c.get('cpu')))} | {c.get('ram_gb')} GB RAM
<h2>Health score: {sc}</h2>Passed {len(g['PASS'])} | Warnings {len(g['WARN'])} | Failed {len(g['FAIL'])} | Unsupported {len(g['UNSUPPORTED'])} | Skipped {len(g['SKIPPED'])}</div>
<div class=card><table>{rows}</table></div><div class=card><h3>Detected problems</h3><ul>{fx}</ul></div>
<div class=card><h3>Repair attempts</h3><ul>{rp}</ul></div><div class=card><h3>User decisions and activity</h3><ul>{act}</ul></div></html>"""


def to_csv(rep):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["record", "status", "title", "summary", "recommendation", "code", "severity", "time"])
    for r in _sections(rep)[0]:
        w.writerow(["check", r["status"], r["title"], r["summary"], r.get("recommendation", ""), r.get("code", ""), "", r.get("when", "")])
    for p in rep.get("problems", []):
        w.writerow(["problem", p.get("status") or p["state"], p["title"], p["explanation"], p["action"], p.get("code", ""), p["severity"], rep["when"]])
    for r in rep.get("repairs", []):
        w.writerow(["repair", r.get("status") or r.get("outcome"), r.get("title"), r.get("outcome"), " | ".join(r.get("commands") or []), r.get("plan"), r.get("risk", ""), r.get("started")])
    return buf.getvalue()


def to_pdf_bytes(rep):
    """Minimal valid PDF (Courier, A4, multi-page) generated without third-party libraries."""
    lines = []
    for ln in to_text(rep).splitlines():
        lines += textwrap.wrap(ln, 96, subsequent_indent="      ") or [""]
    per = 58
    pages = [lines[i:i + per] for i in range(0, len(lines), per)] or [[""]]
    esc = lambda s: s.encode("latin-1", "replace").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")  # noqa: E731
    objs = {1: b"<< /Type /Catalog /Pages 2 0 R >>", 3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>"}
    kids = [4 + 2 * i for i in range(len(pages))]
    objs[2] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(pages)} >>".encode()
    for i, pl in enumerate(pages):
        content = b"BT /F1 9 Tf 36 806 Td 13 TL\n" + b"".join(b"(" + esc(l) + b") '\n" for l in pl) + b"ET"
        objs[4 + 2 * i] = f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {5 + 2 * i} 0 R /Resources << /Font << /F1 3 0 R >> >> >>".encode()
        objs[5 + 2 * i] = b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream"
    out, offs = bytearray(b"%PDF-1.4\n"), {}
    for n in sorted(objs):
        offs[n] = len(out)
        out += b"%d 0 obj\n" % n + objs[n] + b"\nendobj\n"
    x = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % offs[n] for n in sorted(objs))
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, x)
    return bytes(out)


def save_report(rep, fmt, folder=None, kind="health"):
    rep = filter_report(rep, kind)
    folder = Path(folder or DEFAULT_REPORT_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"PCDoctorPro_{kind}_{datetime.now():%Y%m%d_%H%M%S}.{fmt}"
    core.audit("report_saved", path=str(path), kind=kind)
    if fmt == "pdf":
        path.write_bytes(to_pdf_bytes(rep))
    else:
        path.write_text({"txt": to_text, "html": to_html, "csv": to_csv}[fmt](rep), encoding="utf-8-sig" if fmt == "csv" else "utf-8")
    return path
