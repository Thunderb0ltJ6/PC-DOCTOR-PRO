"""PC Doctor Pro 2.0 tests: problem engine, approvals, statuses, backups, reports.  python -m unittest discover -s tests -v"""
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from pcdoctor import backup, cleaner, core, diagnostics as dg, models, problems, repair, reports  # noqa: E402
from pcdoctor.models import FAIL, PASS, SKIPPED, UNSUPPORTED, WARN, Result  # noqa: E402


class TestFinalStatus(unittest.TestCase):
    def v(self, st):
        return Result("v", "v", st)

    def test_fixed_only_when_verification_passes(self):
        self.assertEqual(models.final_status(verification=self.v(PASS)), models.FIXED)

    def test_unverified_is_never_fixed(self):
        self.assertEqual(models.final_status(verification=None), models.NEEDS_MANUAL)
        self.assertEqual(models.final_status(verification=self.v(UNSUPPORTED)), models.NEEDS_MANUAL)
        self.assertEqual(models.final_status(verification=self.v(SKIPPED)), models.NEEDS_MANUAL)

    def test_partial_and_failed(self):
        self.assertEqual(models.final_status(verification=self.v(WARN)), models.PARTIAL)
        self.assertEqual(models.final_status(verification=self.v(FAIL)), models.FAILED)
        self.assertEqual(models.final_status(steps_ok=False, verification=self.v(PASS)), models.FAILED)

    def test_other_statuses(self):
        self.assertEqual(models.final_status(restart=True), models.NEEDS_RESTART)
        self.assertEqual(models.final_status(admin_missing=True), models.NEEDS_ADMIN)
        self.assertEqual(models.final_status(cancelled=True), models.SKIPPED_BY_USER)
        self.assertEqual(len(models.ALL_STATUSES), 8)


class TestProblemEngine(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        self.patches = [mock.patch.object(core.later_store, "path", Path(d) / "later.json"), mock.patch.object(core.repair_history, "path", Path(d) / "rh.json"),
                        mock.patch.object(core, "ACTIVITY_LOG", Path(d) / "act.jsonl"), mock.patch.object(core, "DATA_DIR", Path(d))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def build(self, *items):
        return problems.build_problems([Result(i, i, st, "x", code=code) for i, st, code in items])

    def test_every_problem_has_severity_explanation_and_options(self):
        ps = self.build(("sfc", FAIL, "SFC_UNFIXABLE"), ("v", WARN, "LOW_SPACE"), ("n", FAIL, "NET_DOWN"))
        for p in ps:
            self.assertIn(p.severity, problems.SEVERITIES)
            self.assertTrue(p.explanation and p.action)
        self.assertEqual([p.severity for p in ps], sorted([p.severity for p in ps], key=problems.SEVERITIES.index))  # sorted by severity

    def test_each_problem_is_separate(self):
        self.assertEqual(len(self.build(("a", WARN, "NET_DNS"), ("b", WARN, "NET_LOSS"), ("c", WARN, "LOW_SPACE"))), 3)

    def test_passing_results_are_not_problems(self):
        self.assertEqual(self.build(("a", PASS, "")), [])

    def test_hardware_problem_gets_hardware_status_and_no_auto_repair(self):
        p = self.build(("storage", FAIL, "STORAGE_WARN"))[0]
        self.assertTrue(p.hardware)
        self.assertEqual(p.severity, "Critical")
        self.assertIsNone(problems.next_plan(p))
        self.assertEqual(problems.manual_outcome(p)["status"], models.NEEDS_HARDWARE)

    def test_non_hardware_without_plan_needs_manual(self):
        p = self.build(("e", WARN, "EVENTS_SERIOUS"))[0]
        self.assertEqual(problems.manual_outcome(p)["status"], models.NEEDS_MANUAL)

    def test_alternative_ladder_requires_new_attempt(self):
        p = self.build(("sfc", FAIL, "SFC_UNFIXABLE"))[0]
        first = problems.next_plan(p)
        self.assertEqual(first.id, "dism_restore")
        p.attempts.append({"plan": first.id, "status": models.FAILED})
        self.assertEqual(problems.next_plan(p).id, "dism_source")      # offered next, but only run after a NEW approval
        p.attempts.append({"plan": "dism_source", "status": models.FAILED})
        self.assertIsNone(problems.next_plan(p))

    def test_skip_and_repair_later_decisions(self):
        p = self.build(("v", WARN, "LOW_SPACE"))[0]
        problems.decide(p, "skip")
        self.assertEqual((p.state, p.status), ("Skipped", models.SKIPPED_BY_USER))
        problems.decide(p, "later")
        self.assertEqual(p.state, "Later")
        self.assertIn(p.id, core.later_store.load())                    # survives restarts
        self.assertEqual(self.build(("v", WARN, "LOW_SPACE"))[0].state, "Later")
        problems.decide(p, "repair_now")
        self.assertEqual(p.state, "Open")
        events = [e["decision"] for e in core.read_activity() if e["event"] == "decision"]
        self.assertEqual(events, ["skip", "later", "repair_now"])         # every decision is logged

    def test_prerequisites_block_low_disk_and_unsafe_steps(self):
        plan = repair.get_plans()["net_basic"]
        plan.min_free_gb = 10 ** 9
        self.assertFalse(problems.check_prerequisites(plan)["ok"])
        bad = repair.Plan("x", "x", "x", "Low", False, [repair.Step("bad", script="Format-Volume -DriveLetter D")])
        self.assertTrue(any("unsafe" in b.lower() for b in problems.check_prerequisites(bad)["blockers"]))

    def test_admin_missing_gives_requires_admin_and_changes_nothing(self):
        plan = repair.get_plans()["sfc_repair"]
        with mock.patch.object(repair, "is_admin", return_value=False), mock.patch.object(repair, "run") as run:
            rec = repair.execute_plan(plan, threading.Event(), confirmed=True)
        self.assertEqual(rec["status"], models.NEEDS_ADMIN)
        run.assert_not_called()

    def test_no_repair_without_confirmation(self):
        with self.assertRaises(repair.NotAllowed):
            repair.execute_plan(repair.get_plans()["net_basic"], threading.Event(), confirmed=False)

    def test_successful_repair_is_verified_and_recorded(self):
        plan = repair.get_plans()["net_basic"]
        ok = core.RunResult(["ipconfig.exe"], rc=0, out="Successfully flushed")
        with mock.patch.object(repair, "run", return_value=ok), mock.patch.object(plan, "verify", lambda c: Result("network", "Network", PASS, "working")):
            rec = repair.execute_plan(plan, threading.Event(), confirmed=True, problem_id="n:NET_DNS")
        self.assertEqual(rec["status"], models.FIXED)
        self.assertEqual(rec["verification"]["status"], PASS)
        self.assertTrue(rec["commands"] and rec["approved_by_user"])
        self.assertEqual(core.repair_history.load()[-1]["status"], models.FIXED)

    def test_repair_that_ran_but_problem_remains_is_not_success(self):
        plan = repair.get_plans()["net_basic"]
        ok = core.RunResult(["ipconfig.exe"], rc=0, out="done")
        with mock.patch.object(repair, "run", return_value=ok), mock.patch.object(plan, "verify", lambda c: Result("network", "Network", FAIL, "still down")):
            self.assertEqual(repair.execute_plan(plan, threading.Event(), confirmed=True)["status"], models.FAILED)
        with mock.patch.object(repair, "run", return_value=ok), mock.patch.object(plan, "verify", lambda c: Result("network", "Network", WARN, "better")):
            self.assertEqual(repair.execute_plan(plan, threading.Event(), confirmed=True)["status"], models.PARTIAL)

    def test_failed_step_records_real_error(self):
        plan = repair.get_plans()["net_basic"]
        bad = core.RunResult(["ipconfig.exe"], rc=1, out="The requested operation requires elevation")
        with mock.patch.object(repair, "run", return_value=bad):
            rec = repair.execute_plan(plan, threading.Event(), confirmed=True)
        self.assertEqual(rec["status"], models.FAILED)
        self.assertIn("elevation", rec["error"])

    def test_restart_plan_is_not_marked_fixed(self):
        plan = repair.get_plans()["net_reset"]
        ok = core.RunResult(["netsh.exe"], rc=0, out="reset")
        with mock.patch.object(repair, "is_admin", return_value=True), mock.patch.object(repair, "run", return_value=ok):
            self.assertEqual(repair.execute_plan(plan, threading.Event(), confirmed=True)["status"], models.NEEDS_RESTART)

    def test_cancel_is_skipped_by_user(self):
        ev = threading.Event(); ev.set()
        self.assertEqual(repair.execute_plan(repair.get_plans()["net_basic"], ev, confirmed=True)["status"], models.SKIPPED_BY_USER)

    def test_service_repair_only_starts_essential_services(self):
        plan = repair.plan_start_services(["EventLog", "WinDefend", "Evil"])
        self.assertEqual(plan.steps[0].env["PCD_SVC"], "EventLog")


class TestBackup(unittest.TestCase):
    def setUp(self):
        self.src, self.dst = tempfile.mkdtemp(), tempfile.mkdtemp()
        os.makedirs(self.src + "/Docs/sub")
        open(self.src + "/Docs/a.txt", "w").write("hello world " * 5000)             # compresses very well
        open(self.src + "/Docs/sub/b.bin", "wb").write(os.urandom(4000))
        open(self.src + "/Docs/photo.jpg", "wb").write(os.urandom(3000))              # already compressed format
        self.p = mock.patch.object(core, "ACTIVITY_LOG", Path(self.dst) / "act.jsonl"); self.p.start()
        self.p2 = mock.patch.object(core, "DATA_DIR", Path(self.dst)); self.p2.start()

    def tearDown(self):
        self.p.stop(); self.p2.stop()

    def make(self):
        return backup.create_backup([self.src + "/Docs"], self.dst)

    def rewrite_zip(self, path, edit):
        """Rebuild the archive, letting `edit(name, data)` change or drop (return None) entries - simulates damage."""
        import zipfile
        with zipfile.ZipFile(path) as z:
            items = [(i, z.read(i.filename)) for i in z.infolist()]
        os.remove(path)
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for info, data in items:
                new = edit(info.filename, data)
                if new is not None:
                    z.writestr(info.filename, new)

    def test_backup_is_one_compressed_file(self):
        import zipfile
        r = self.make()
        self.assertTrue(os.path.isfile(r["path"]) and r["path"].endswith(".zip"))
        self.assertEqual(len(os.listdir(self.dst)), 2)                  # the zip + the test's activity log - no folder tree of copies
        self.assertLess(r["archive_bytes"], r["bytes"])                 # smaller than the originals
        self.assertGreater(r["ratio"], 0.5)
        with zipfile.ZipFile(r["path"]) as z:
            kinds = {i.filename: i.compress_type for i in z.infolist()}
        self.assertEqual(kinds["files/0_Docs/a.txt"], zipfile.ZIP_DEFLATED)   # documents are compressed
        self.assertEqual(kinds["files/0_Docs/photo.jpg"], zipfile.ZIP_STORED)  # already-compressed media is stored as-is
        self.assertTrue(os.path.exists(self.src + "/Docs/a.txt"))        # originals untouched

    def test_maximum_is_not_larger_than_normal(self):
        import time as _t
        real, n = _t.strftime, [0]

        def fake(fmt, *a):                                   # only the backup-name timestamp is faked; other clock uses are real
            if fmt == "%Y%m%d_%H%M%S":
                n[0] += 1
                return f"20260101_00000{n[0]}"
            return real(fmt, *a)
        import random
        rnd = random.Random(1)                                # realistic compressible text (tiny/repetitive data cannot show a difference)
        words = ["alpha", "beta", "gamma", "delta", "budget", "report", "invoice", "2026"]
        open(self.src + "/Docs/long.txt", "w").write(" ".join(rnd.choice(words) for _ in range(60000)))
        with mock.patch.object(backup.time, "strftime", fake):
            normal = backup.create_backup([self.src + "/Docs"], self.dst, level="Normal")
            maxi = backup.create_backup([self.src + "/Docs"], self.dst, level="Maximum")
        self.assertLess(maxi["archive_bytes"], normal["archive_bytes"])
        self.assertTrue(backup.verify_backup(maxi["path"])["ok"] and backup.verify_backup(normal["path"])["ok"])

    def test_verify_ok_and_listing(self):
        r = self.make()
        v = backup.verify_backup(r["path"])
        self.assertTrue(v["ok"])
        self.assertEqual(v["checked"], 3)
        listed = backup.list_backups(self.dst)
        self.assertEqual((len(listed), listed[0]["format"], listed[0]["files"]), (1, "zip", 3))
        self.assertLess(listed[0]["archive_bytes"], listed[0]["bytes"])

    def test_verification_detects_changed_content(self):
        r = self.make()
        self.rewrite_zip(r["path"], lambda n, d: d + b"X" if n.endswith("a.txt") else d)
        v = backup.verify_backup(r["path"])
        self.assertFalse(v["ok"])
        self.assertEqual(len(v["corrupt"]), 1)

    def test_verification_detects_missing_entry(self):
        r = self.make()
        self.rewrite_zip(r["path"], lambda n, d: None if n.endswith("b.bin") else d)
        v = backup.verify_backup(r["path"])
        self.assertFalse(v["ok"])
        self.assertEqual(len(v["missing"]), 1)

    def test_verification_detects_damaged_archive_bytes(self):
        r = self.make()
        raw = bytearray(open(r["path"], "rb").read())
        for i in range(60, 120):                                        # flip bytes inside the compressed data
            raw[i] ^= 0xFF
        open(r["path"], "wb").write(bytes(raw))
        self.assertFalse(backup.verify_backup(r["path"])["ok"])

    def test_never_overwrites_an_existing_backup(self):
        with mock.patch.object(backup.time, "strftime", return_value="20260101_000000"):
            first = self.make()
            before = os.path.getsize(first["path"])
            with self.assertRaises(backup.BackupError):
                self.make()
        self.assertEqual(os.path.getsize(first["path"]), before)

    def test_refuses_destination_inside_source(self):
        with self.assertRaises(backup.BackupError):
            backup.create_backup([self.src], self.src + "/Docs/sub")

    def test_refuses_when_destination_lacks_space(self):
        with mock.patch.object(backup.shutil, "disk_usage", return_value=mock.Mock(free=10)):
            with self.assertRaises(backup.BackupError):
                self.make()

    def test_restore_does_not_overwrite_unless_asked(self):
        r = self.make()
        out = tempfile.mkdtemp()
        self.assertEqual(backup.restore_backup(r["path"], out)["restored"], 3)
        self.assertEqual(open(out + "/0_Docs/a.txt").read(), "hello world " * 5000)
        again = backup.restore_backup(r["path"], out)
        self.assertEqual((again["restored"], len(again["skipped_existing"])), (0, 3))
        self.assertEqual(backup.restore_backup(r["path"], out, overwrite=True)["restored"], 3)

    def test_damaged_file_is_not_restored(self):
        r = self.make()
        self.rewrite_zip(r["path"], lambda n, d: d + b"X" if n.endswith("a.txt") else d)
        out = tempfile.mkdtemp()
        res = backup.restore_backup(r["path"], out)
        self.assertEqual((res["restored"], len(res["failed"])), (2, 1))
        self.assertFalse(os.path.exists(out + "/0_Docs/a.txt"))          # corrupt copy removed

    def test_restore_refuses_path_traversal_in_archive(self):
        import zipfile, json
        r = self.make()
        with zipfile.ZipFile(r["path"]) as z:
            m = json.loads(z.read("manifest.json"))
        m["files"][0]["rel"] = "../../evil.txt"
        self.rewrite_zip(r["path"], lambda n, d: json.dumps(m).encode() if n == "manifest.json" else d)
        out = tempfile.mkdtemp()
        res = backup.restore_backup(r["path"], out)
        self.assertTrue(any("unsafe path" in x for x in res["failed"]))
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(out), "evil.txt")))

    def test_legacy_folder_backups_still_verify_and_restore(self):
        import hashlib, json
        legacy = Path(self.dst) / "PCDoctorBackup_20260101_000000"
        (legacy / "files" / "0_Docs").mkdir(parents=True)
        data = b"legacy data"
        (legacy / "files" / "0_Docs" / "old.txt").write_bytes(data)
        (legacy / "manifest.json").write_text(json.dumps({"complete": True, "total_bytes": len(data), "created": "2026-01-01T00:00:00",
                                                          "files": [{"rel": "0_Docs/old.txt", "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "mtime": 0}]}))
        self.assertTrue(backup.verify_backup(str(legacy))["ok"])
        out = tempfile.mkdtemp()
        self.assertEqual(backup.restore_backup(str(legacy), out)["restored"], 1)
        self.assertEqual([b["format"] for b in backup.list_backups(self.dst)], ["folder"])

    def test_cancelled_backup_is_marked_incomplete(self):
        ev = threading.Event(); ev.set()
        r = backup.create_backup([self.src + "/Docs"], self.dst, cancel=ev)
        self.assertTrue(r["cancelled"])
        self.assertFalse(backup.verify_backup(r["path"])["ok"])          # an incomplete backup is never reported as good

    def test_config_backup_never_overwrites(self):
        (Path(self.dst) / "settings.json").write_text("{}")
        out, n = backup.backup_config(self.dst)
        self.assertGreaterEqual(n, 1)
        self.assertTrue(os.path.exists(out))


class TestReportsV2(unittest.TestCase):
    def setUp(self):
        rs = [Result("a", "Drive", FAIL, "bad", stage=3, code="STORAGE_WARN"), Result("b", "Defender", PASS, "ok", stage=6), Result("c", "CPU", PASS, "ok", stage=2)]
        self.rep = {"when": "2026-12-05T10:00:00", "mode": "quick", "computer": {"gpus": [], "disks": []}, "results": [r.to_dict() for r in rs], "score": None, "label": "Not enough data",
                    "complete": False, "problems": [p.to_dict() for p in problems.build_problems(rs)],
                    "repairs": [{"started": "t", "title": "DISM", "status": "Failed to Repair", "outcome": "Failed", "commands": ["dism.exe /Online"], "approved_by_user": True, "error": "0x800f081f", "risk": "Medium"}]}

    def test_all_eight_report_kinds_in_all_formats(self):
        d = tempfile.mkdtemp()
        self.assertEqual(len(reports.KINDS), 8)
        for k in reports.KINDS:
            for fmt in ("txt", "html", "csv", "pdf"):
                self.assertGreater(reports.save_report(self.rep, fmt, d, k).stat().st_size, 100)

    def test_filters(self):
        self.assertEqual([r["title"] for r in reports.filter_report(self.rep, "security")["results"]], ["Defender"])
        self.assertEqual([r["title"] for r in reports.filter_report(self.rep, "storage")["results"]], ["Drive"])
        self.assertEqual(reports.filter_report(self.rep, "repair")["results"], [])

    def test_report_contains_problems_commands_errors_and_decisions(self):
        t = reports.to_text(self.rep)
        for needle in ("[Critical]", "dism.exe /Online", "0x800f081f", "User approval: yes", "Failed to Repair", "not shown"):
            self.assertIn(needle, t)
        self.assertIn("problem", reports.to_csv(self.rep))


class TestNewDiagnostics(unittest.TestCase):
    def test_windows_only_checks_are_labelled_not_faked(self):
        if core.IS_WINDOWS:
            self.skipTest("Windows host")
        for fn in (dg.check_services, dg.check_crashes, dg.check_reliability):
            self.assertEqual(fn().status, UNSUPPORTED)
        self.assertEqual(dg.check_windows_update()[0].status, UNSUPPORTED)

    def test_bugcheck_table_has_explanations(self):
        self.assertEqual(dg.BUGCHECKS[0x133][0], "DPC_WATCHDOG_VIOLATION")
        self.assertTrue(all(len(v) == 2 and v[1] for v in dg.BUGCHECKS.values()))

    def test_scan_modes_include_new_stages(self):
        ids = {label for _, label, _ in dg.scan_plan("deep", {}, threading.Event())}
        for need in ("Windows Update health", "Essential services", "Crash history", "Component store deep scan (DISM ScanHealth)", "Reliability history"):
            self.assertIn(need, ids)

    def test_version(self):
        from pcdoctor import VERSION
        self.assertEqual(VERSION, "2.1.0")


class TestUpgradeFromOlderVersion(unittest.TestCase):
    """Regression: 2.0.0 crashed with KeyError 'backup_dir' on PCs that already had a 1.0 settings.json."""

    V1_SETTINGS = {"theme": "light", "language": "English", "schedule": "Weekly", "notifications": False, "share_nothing": True,
                   "report_dir": "D:/MyReports", "keep_history": 10, "min_file_age_minutes": 30}

    def store(self, content=None):
        d = Path(tempfile.mkdtemp())
        if content is not None:
            (d / "settings.json").write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
        return core.JsonStore("settings.json", core.DEFAULT_SETTINGS), d

    def test_old_settings_get_new_keys_and_keep_user_choices(self):
        st, d = self.store(self.V1_SETTINGS)
        with mock.patch.object(core, "DATA_DIR", d):
            st.path = d / "settings.json"
            s = st.load()
        for key in core.DEFAULT_SETTINGS:                       # every current key exists
            self.assertIn(key, s)
        self.assertEqual((s["theme"], s["schedule"], s["report_dir"], s["keep_history"]), ("light", "Weekly", "D:/MyReports", 10))   # user's choices kept
        self.assertTrue(s["backup_dir"])                          # new key filled from defaults

    def test_damaged_or_wrong_type_settings_fall_back_to_defaults(self):
        for bad in ("{not json", "[1, 2, 3]", "null", ""):
            st, d = self.store(bad)
            st.path = d / "settings.json"
            self.assertEqual(st.load(), core.DEFAULT_SETTINGS, bad)

    def test_missing_file_gives_defaults_and_is_not_shared_between_calls(self):
        st, d = self.store()
        st.path = d / "none.json"
        a = st.load(); a["theme"] = "changed"
        self.assertNotEqual(st.load()["theme"], "changed")

    def test_list_stores_ignore_wrong_type(self):
        d = Path(tempfile.mkdtemp()); (d / "h.json").write_text('{"a": 1}')
        st = core.JsonStore("h.json", []); st.path = d / "h.json"
        self.assertEqual(st.load(), [])

    def test_old_scan_history_entry_exports_in_every_report_type(self):
        old = {"when": "2026-11-20T10:00:00", "mode": "quick", "computer": {"gpus": [], "disks": []}, "score": 80, "label": "Good", "complete": False,
               "results": [{"id": "sfc", "title": "SFC", "status": "WARN", "summary": "x", "details": "", "code": "SFC_REPAIRED", "recommendation": "", "limited": False, "stage": 4, "data": {}}],
               "repairs": [{"plan": "net_basic", "title": "Basic network repair", "started": "t", "steps": [], "outcome": "VERIFIED: ok", "verification": None}]}
        d = tempfile.mkdtemp()
        for k in reports.KINDS:
            for fmt in ("txt", "html", "csv", "pdf"):
                self.assertGreater(reports.save_report(old, fmt, d, k).stat().st_size, 100)


class TestDuplicateProtection(unittest.TestCase):
    """Regression: the duplicate finder offered Windows/Office/app files (NTUSER.DAT regtrans, MSOCache, msvcp140.dll) as deletable 'copies'."""

    def setUp(self):
        # Windows temp folders live inside ...\\AppData\\Local\\Temp, which is (correctly) a protected folder name; the tests must not depend on the temp location.
        p = mock.patch.object(cleaner, "PROTECTED_DIRS", cleaner.PROTECTED_DIRS - {"appdata"})
        p.start(); self.addCleanup(p.stop)

    def test_paths_from_the_bug_report_are_protected(self):
        for path in (r"C:/Users\Default\NTUSER.DAT{a5e5d475-e5b8-11f1-a5e3-c13942aaa7b4}.TMContainer00000000000000000002.regtrans-ms",
                     "C:/MSOCache/All Users/{90150000-0117-0409-0000-0000000FF1CE}-C/Access.en-us/branding.xml",
                     "C:/Users/mohit/.cache/codex-runtimes/codex-primary-runtime/dependencies/native/poppler/Library/bin/msvcp140.dll",
                     r"C:\Program Files\Some App\helper.dll", r"C:\Windows\System32\drivers\etc\hosts", r"D:\Games\Game\bin\msvcp140.dll"):
            self.assertTrue(cleaner.protected_reason(path), path)

    def test_normal_user_files_are_not_protected(self):
        for path in (r"D:\Photos\holiday (1).jpg", r"D:\Backup\report copy.docx", "/home/u/Documents/budget.xlsx"):
            self.assertEqual(cleaner.protected_reason(path), "", path)

    def test_installer_in_downloads_may_be_removed_but_not_elsewhere(self):
        home = Path(os.path.abspath(os.sep)) / "pcd_test_home"          # fake location - nothing is created on disk
        with mock.patch.object(cleaner, "personal_folders", return_value=[str(home / "Downloads")]):
            self.assertEqual(cleaner.protected_reason(str(home / "Downloads" / "setup.exe")), "")
            self.assertTrue(cleaner.protected_reason(str(home / "tools" / "setup.exe")))

    def test_selection_never_includes_protected_or_original(self):
        g = [[{"path": "a", "original": True, "protected": ""}, {"path": "b", "original": False, "protected": ""}, {"path": "c", "original": False, "protected": "system"}]]
        self.assertEqual(cleaner.removable_from_selection(g, ["a", "b", "c"]), ["b"])

    def test_delete_refuses_protected_even_if_forced_and_normalises_paths(self):
        d = Path(tempfile.mkdtemp()); f = d / "dup.txt"; f.write_text("x")
        with mock.patch.object(cleaner, "send2trash") as trash:
            done, failed = cleaner.delete_files([r"C:\Windows\System32\x.dll", "C:/MSOCache/x.xml"])
            self.assertEqual(done, [])
            self.assertEqual(len(failed), 2)
            self.assertTrue(all("protected" in x for x in failed))
            trash.assert_not_called()
            done, failed = cleaner.delete_files([str(d / "sub" / ".." / "dup.txt")])
            self.assertEqual((done, failed), ([str(d / "sub" / ".." / "dup.txt")], []))
            trash.assert_called_once_with(str(f))                      # the Recycle-Bin call received a clean, normalised path
        self.assertEqual(cleaner.norm("/a//b/../c"), os.path.abspath("/a/c"))

    def test_finder_skips_hidden_and_system_folders_and_flags_program_files(self):
        root = Path(tempfile.mkdtemp()); data = os.urandom(200 * 1024)
        for rel in ("Documents/a.bin", "Documents/b copy.bin", ".cache/rt/a.bin", "Program Files/App/a.bin", "Tools/app1/lib.dll", "Tools/app2/lib.dll"):
            (root / rel).parent.mkdir(parents=True, exist_ok=True); (root / rel).write_bytes(data if "lib" not in rel else data + b"1")
        with mock.patch.object(cleaner, "personal_folders", return_value=[str(root / "Documents")]):
            groups = cleaner.find_duplicates(str(root), 100)
        flat = [f["path"] for g in groups for f in g]
        self.assertFalse(any(".cache" in p or "Program Files" in p for p in flat))          # never even listed
        docs = next(g for g in groups if any("Documents" in f["path"] for f in g))
        self.assertEqual([bool(f["protected"]) for f in docs if not f["original"]], [False])  # personal-folder copy is deletable
        dll = next(g for g in groups if any("lib.dll" in f["path"] for f in g))
        self.assertTrue(all(f["protected"] for f in dll if not f["original"]))               # duplicate DLL in an app folder is protected

    def test_personal_folders_helper_lists_only_existing_folders(self):
        home = Path(tempfile.mkdtemp()); (home / "Documents").mkdir(); (home / "Music").mkdir()
        with mock.patch.object(Path, "home", return_value=home):
            self.assertEqual(sorted(os.path.basename(x) for x in cleaner.personal_folders()), ["Documents", "Music"])


if __name__ == "__main__":
    unittest.main()
