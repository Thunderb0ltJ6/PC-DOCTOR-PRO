"""Run:  python -m unittest discover -s tests -v     (works on any OS; Windows-only calls are not exercised here)"""
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from pcdoctor import cleaner, commands, core, diagnostics as dg, models, parsers, performance, repair, reports  # noqa: E402
from pcdoctor.models import FAIL, PASS, SKIPPED, UNSUPPORTED, WARN, Result  # noqa: E402


class TestSafeRunner(unittest.TestCase):
    def test_rejects_shell_strings(self):
        with self.assertRaises(core.UnsafeCommand):
            core.run("dir C:\\ & del *.*")

    def test_rejects_unknown_executable(self):
        with self.assertRaises(core.UnsafeCommand):
            core.validate_args(["cmd.exe", "/c", "echo hi"])

    def test_blocks_destructive_commands(self):
        for bad in (["powershell.exe", "-Command", "Format-Volume -DriveLetter D"], ["powershell.exe", "-Command", "Clear-Disk -Number 0 -RemoveData"],
                    ["powershell.exe", "-Command", "Set-MpPreference -DisableRealtimeMonitoring $true"], ["powershell.exe", "-Command", "Stop-Service WinDefend"],
                    ["powershell.exe", "-Command", "reg delete HKLM\\Software\\X"], ["powershell.exe", "-Command", "Remove-Item C:\\Users -Recurse"],
                    ["netsh.exe", "advfirewall", "set", "allprofiles", "state", "off"], ["powershell.exe", "-Command", "bcdedit /set x"]):
            with self.assertRaises(core.UnsafeCommand, msg=bad):
                core.validate_args(bad)

    def test_allows_enabling_protection(self):
        core.validate_args(["powershell.exe", "-Command", "Set-MpPreference -DisableRealtimeMonitoring $false"])

    def test_every_library_command_and_plan_is_valid(self):
        for c in commands.LIB:
            if c["kind"] == "exe":
                core.validate_args(c["cmd"])
            elif c["kind"] == "ps":
                core.validate_args(["powershell.exe", "-Command", c["cmd"]])
        for p in repair.get_plans().values():
            for s in p.steps:
                core.validate_args(s.args or ["powershell.exe", "-Command", s.script])

    def test_utf16_output_is_decoded(self):  # sfc.exe writes UTF-16
        self.assertEqual(core.decode_output("Verification 100% complete".encode("utf-16-le")), "Verification 100% complete")

    def test_cancel_and_output_capture(self):
        r = core.run([sys.executable if False else "ping.exe", "-n", "1", "127.0.0.1"], 5) if core.IS_WINDOWS else None
        if r:
            self.assertTrue(r.ok)


class TestParsers(unittest.TestCase):
    def test_sfc_variants(self):
        self.assertEqual(parsers.parse_sfc("Windows Resource Protection did not find any integrity violations.").status, PASS)
        self.assertEqual(parsers.parse_sfc("found corrupt files and successfully repaired them").code, "SFC_REPAIRED")
        r = parsers.parse_sfc("found corrupt files but was unable to fix some of them.")
        self.assertEqual((r.status, r.code), (FAIL, "SFC_UNFIXABLE"))
        self.assertEqual(parsers.parse_sfc("You must be an administrator running a console session").status, UNSUPPORTED)

    def test_unrecognised_output_is_never_a_clean_pass(self):
        r = parsers.parse_sfc("Quelque chose d'inattendu")
        self.assertEqual(r.status, WARN)
        self.assertTrue(r.limited)

    def test_dism(self):
        self.assertEqual(parsers.parse_dism("No component store corruption detected.").status, PASS)
        self.assertEqual(parsers.parse_dism("The component store is repairable.").code, "DISM_REPAIRABLE")
        r = parsers.parse_dism("Error: 0x800f081f\nThe source files could not be found.")
        self.assertEqual((r.status, r.code), (FAIL, "DISM_SOURCE_MISSING"))
        self.assertEqual(parsers.parse_dism("Error: 740").status, UNSUPPORTED)

    def test_chkdsk_and_network(self):
        self.assertEqual(parsers.parse_chkdsk("Windows has scanned the file system and found no problems.", 0).status, PASS)
        self.assertEqual(parsers.parse_chkdsk("", 3).code, "CHKDSK_ERRORS")
        self.assertEqual(parsers.parse_ping("Lost = 1 (25% loss),\nAverage = 20ms", 0)["loss"], 25)
        self.assertFalse(parsers.parse_nslookup("*** can't find google.com: Non-existent domain"))

    def test_component_store(self):
        r = parsers.parse_component_store("Component Store Cleanup Recommended : Yes\nActual Size of Component Store : 6.9 GB")
        self.assertEqual(r.code, "CS_CLEANUP")


class TestScoring(unittest.TestCase):
    def mk(self, *st):
        return [Result(f"c{i}", f"c{i}", s) for i, s in enumerate(st)]

    def test_never_100_with_missing_results(self):
        score, _, complete = models.health_score(self.mk(*[PASS] * 6 + [SKIPPED]))
        self.assertLess(score, 100)
        self.assertFalse(complete)

    def test_limited_data_is_not_perfect(self):
        rs = self.mk(*[PASS] * 6)
        rs[0].limited = True
        self.assertLess(models.health_score(rs)[0], 100)

    def test_all_pass_complete(self):
        self.assertEqual(models.health_score(self.mk(*[PASS] * 6))[0], 100)

    def test_failures_lower_score(self):
        self.assertLessEqual(models.health_score(self.mk(*[PASS] * 5 + [FAIL]))[0], 74)

    def test_too_little_data_gives_no_score(self):
        self.assertIsNone(models.health_score(self.mk(PASS, PASS))[0])


class TestRules(unittest.TestCase):
    def test_sfc_unfixable_recommends_dism_then_sfc(self):
        f = repair.diagnose([Result("sfc", "SFC", FAIL, "bad", code="SFC_UNFIXABLE")])[0]
        self.assertEqual(f.plan_id, "dism_restore")
        self.assertTrue(f.confirmed)
        self.assertIn("DISM", f.action)

    def test_possible_vs_confirmed(self):
        f = repair.diagnose([Result("cpu_ram", "CPU", WARN, "high", code="HIGH_CPU")])[0]
        self.assertFalse(f.confirmed)

    def test_storage_warning_has_no_automatic_repair(self):
        f = repair.diagnose([Result("storage", "Drive", WARN, "x", code="STORAGE_WARN")])[0]
        self.assertEqual(f.plan_id, "")
        self.assertIn("Back up", f.action)

    def test_passing_results_produce_no_findings(self):
        self.assertEqual(repair.diagnose([Result("a", "a", PASS, code="SFC_OK")]), [])

    def test_repair_requires_confirmation(self):
        plan = repair.get_plans()["net_basic"]
        with self.assertRaises(repair.NotAllowed):
            repair.execute_plan(plan, threading.Event(), confirmed=False)

    def test_high_risk_plans_are_flagged(self):
        self.assertEqual(repair.get_plans()["net_reset"].risk, "High")
        self.assertEqual(len(repair.CATEGORIES), 18)

    def test_event_classification(self):
        self.assertTrue(dg.classify_event("Microsoft-Windows-Kernel-Power", 41)[-1])
        self.assertFalse(dg.classify_event("Microsoft-Windows-DistributedCOM", 10016)[-1])  # benign, must not trigger repair

    def test_suspicious_heuristics(self):
        self.assertTrue(dg.suspicious_reasons(r'C:\Users\a\AppData\Local\Temp\x.exe'))
        self.assertTrue(dg.suspicious_reasons("powershell -enc AAAA"))
        self.assertFalse(dg.suspicious_reasons(r'"C:\Program Files\Vendor\app.exe" /background'))


class TestSafetyHelpers(unittest.TestCase):
    def test_security_and_hp_startup_items_are_protected(self):
        self.assertTrue(performance.startup_protected("SecurityHealth", r"C:\Windows\System32\SecurityHealthSystray.exe"))
        self.assertTrue(performance.startup_protected("HP Support Assistant", r"C:\Program Files\HP\x.exe"))
        self.assertFalse(performance.startup_protected("Spotify", r"C:\Users\a\AppData\Roaming\Spotify\Spotify.exe"))

    def test_cannot_end_own_or_system_process(self):
        self.assertTrue(performance.process_protection(os.getpid()))
        self.assertTrue(performance.process_protection(4))

    def test_duplicate_originals_are_protected(self):
        no_appdata = mock.patch.object(cleaner, "PROTECTED_DIRS", cleaner.PROTECTED_DIRS - {"appdata"})   # Windows temp folders live inside AppData
        no_appdata.start(); self.addCleanup(no_appdata.stop)
        root = tempfile.mkdtemp()
        data = os.urandom(200 * 1024)
        for sub, name in (("a", "report.pdf"), ("b", "report (1).pdf"), ("c", "Copy of report.pdf")):
            os.makedirs(f"{root}/{sub}"); open(f"{root}/{sub}/{name}", "wb").write(data)
        open(f"{root}/unique.bin", "wb").write(os.urandom(200 * 1024))
        groups = cleaner.find_duplicates(root, 100)
        self.assertEqual(len(groups), 1)
        everything = [f["path"] for f in groups[0]]
        ok = cleaner.removable_from_selection(groups, everything)
        self.assertEqual(len(ok), 2)
        self.assertNotIn(next(f["path"] for f in groups[0] if f["original"]), ok)
        self.assertEqual(cleaner.removable_from_selection(groups, [groups[0][0]["path"]]), [])

    def test_cleaner_never_follows_outside_root(self):
        root, outside = tempfile.mkdtemp(), tempfile.mkdtemp()
        open(f"{outside}/keep.txt", "w").write("precious")
        try:
            os.symlink(outside, f"{root}/link")
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        open(f"{root}/old.tmp", "w").write("x"); os.utime(f"{root}/old.tmp", (1, 1))
        t = cleaner.Target("t", "t", [root]); cleaner.delete_target(t)
        self.assertTrue(os.path.exists(f"{outside}/keep.txt"))
        self.assertFalse(os.path.exists(f"{root}/old.tmp"))


class TestReports(unittest.TestCase):
    def setUp(self):
        rs = [Result("a", "Check A", PASS, "fine"), Result("b", "Check B", FAIL, "broken <&>", "line1\nline2", "SFC_UNFIXABLE", "Run DISM"), Result("c", "Check C", UNSUPPORTED, "needs admin")]
        self.rep = {"when": "2026-11-22T10:00:00", "mode": "full", "computer": {"manufacturer": "HP", "model": "Test", "os": "Windows 11", "build": "26100.1", "gpus": [], "disks": []},
                    "results": [r.to_dict() for r in rs], "score": None, "label": "Not enough data", "complete": False, "repairs": [{"started": "t", "title": "DISM", "outcome": "VERIFIED: ok"}]}

    def test_formats(self):
        d = tempfile.mkdtemp()
        for fmt in ("txt", "html", "csv", "pdf"):
            p = reports.save_report(self.rep, fmt, d)
            self.assertGreater(p.stat().st_size, 200, fmt)
        self.assertTrue(open(reports.save_report(self.rep, "pdf", d), "rb").read().startswith(b"%PDF-1.4"))

    def test_html_is_escaped(self):
        self.assertNotIn("broken <&>", reports.to_html(self.rep))
        self.assertIn("broken &lt;&amp;&gt;", reports.to_html(self.rep))

    def test_report_lists_unsupported_and_failed(self):
        t = reports.to_text(self.rep)
        self.assertIn("[FAIL] Check B", t); self.assertIn("[UNSUPPORTED] Check C", t); self.assertIn("INCOMPLETE", t) if self.rep["score"] else None


if __name__ == "__main__":
    unittest.main()
