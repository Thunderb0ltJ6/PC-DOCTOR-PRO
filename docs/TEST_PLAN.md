# Manual Windows test plan (run before release) - v2.0
Automated: `python -m unittest discover -s tests` (67 tests: parsers, scoring, statuses, problem engine, approvals, prerequisites, backup, reports, safety gates).

Run each item on Windows 10 22H2 and Windows 11 24H2/25H2, as standard user and as administrator. Tick when verified.
- [ ] App starts; all 14 pages open; dark/light theme switch; Ctrl+1..0 and Esc work
- [ ] Dashboard fills: system info, GPU name, Defender status, storage, battery (laptop)
- [ ] Quick Scan completes; Scan All completes as admin; Cancel stops sfc/dism/chkdsk promptly
- [ ] Standard user: admin-only checks show UNSUPPORTED (not PASS); score < 100
- [ ] sfc/dism/chkdsk results match what the same command prints in an admin console
- [ ] Storage: reliability counters appear on an NVMe/SATA SSD as admin; HDD shows limited-data note
- [ ] Defender: update definitions, quick scan, custom folder scan (path with spaces), protection history opens
- [ ] Network: test, Wi-Fi status, wizard step 1-2 on a test PC; step 3 only on a disposable machine
- [ ] Repair Center: net_basic and audio_restart verify correctly; dism_restore on a VM snapshot
- [ ] ISO source: matching ISO accepted; wrong edition/build/arch refused; ISO dismounted afterwards
- [ ] Restore point creation (System Protection on / off messages)
- [ ] Cleaner: preview matches Explorer sizes; Clean removes only listed files; Recycle Bin empty; browser open = files skipped
- [ ] Startup: disable/enable a test entry, confirm in Task Manager; HP/Defender entries refuse
- [ ] Processes: protected processes refuse; ordinary app ends
- [ ] Reports: PDF/HTML/TXT/CSV open correctly; CSV opens in Excel
- [ ] Scheduled scan: Daily creates the task; `--headless quick` writes a report; Off removes the task; notification on next start
- [ ] Non-English Windows: SFC/DISM show "output not recognised" (not PASS)
- [ ] build_exe.bat succeeds; installer installs, starts, uninstalls cleanly (and removes the scheduled task)

## 2.0 additions (all still to be verified on real Windows 10 and 11)
- [ ] Problems page: severity/explanation/cause shown; Repair Now, Skip, View Details, Repair Later all work and are logged (Reports > Activity log)
- [ ] Approval window shows the exact commands; Cancel changes nothing; High-risk needs CONFIRM; approving one repair does not start another
- [ ] Prerequisites: standard user -> "Requires Administrator Permission", nothing changed; low disk space blocks DISM; battery/internet notes appear
- [ ] Restore point created before a Medium repair (System Protection on) and a clear message when it is off
- [ ] Each final status can be produced: Fixed (e.g. stopped service started), Partially Fixed, Failed (real error shown), Requires Restart (winsock reset), Admin, Manual, Hardware (SMART-failing test drive), Skipped
- [ ] Failed repair offers the next alternative and needs a new approval (sfc/dism -> ISO source)
- [ ] Repair Later survives closing and reopening the app
- [ ] New checks on a PC with a known fault: stopped essential service, pending reboot, WU failures with error codes, blue-screen minidump + stop code text, repeated app crashes, old GPU driver, NVIDIA temperature
- [ ] Deep Scan includes DISM ScanHealth and can be cancelled
- [ ] Command Center: SFC verify / DISM / CHKDSK output with a fault offers the repair workflow
- [ ] Backup: back up a folder to an external drive; verify OK; damage a backup file -> verify fails; second backup never overwrites; restore skips existing files; overwrite only when confirmed; configuration backup zip
- [ ] Cleaner: Recycle-Bin mode makes cleaned files recoverable; file list matches Explorer
- [ ] All 8 report types in PDF/HTML/TXT/CSV open correctly and contain decisions, commands, errors and verification
- [ ] Installer: Start Menu + Desktop shortcut; install 2.0 over 1.0 keeps settings/reports; uninstall asks (default No) and never deletes backups; scheduled task and Run entry removed; app launches after sign-in when the setting is on
- [ ] macOS and Linux builds start and run the cross-platform checks
