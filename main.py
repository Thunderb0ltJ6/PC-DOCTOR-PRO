"""PC Doctor Pro entry point.  GUI:  python main.py     Scheduled scan (no window):  python main.py --headless quick"""
import argparse
import sys
import threading
from pathlib import Path

from pcdoctor import core, diagnostics, problems, reports


def headless(mode):
    rep = diagnostics.run_scan(mode, threading.Event())
    rep.update(scheduled=True, seen=False, problems=[p.to_dict() for p in problems.build_problems(rep["results"])])
    hist = core.scan_history.load()
    hist.append(rep)
    core.scan_history.save(hist[-int(core.settings_store.load().get("keep_history", 50)):])
    folder = core.settings_store.load().get("report_dir")
    for fmt in ("html", "txt"):
        reports.save_report(rep, fmt, folder)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="PC Doctor Pro")
    ap.add_argument("--headless", choices=["quick", "full"], help="run a scan without opening a window and save a report")
    args = ap.parse_args(argv)
    core.setup_logging()
    if args.headless:
        return headless(args.headless)
    from pcdoctor.ui import App
    App().mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
