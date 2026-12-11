# PC Doctor Pro 2.1.0

Windows 10 / 11 PC health, diagnostics, security, cleanup, backup and **guided repair** application (Python / tkinter, real Windows integration: PowerShell, CIM/WMI, DISM, SFC, CHKDSK, Defender, Event Log, Reliability, powercfg).
Core rule: **SCAN > DETECT > EXPLAIN > ASK PERMISSION > REPAIR > VERIFY > REPORT** - nothing is repaired, deleted, disabled or modified without your approval, and nothing is called fixed until a diagnostic confirms it.

## Install and run
* **Installer / exe:** run `build_exe.bat` on Windows (or use the GitHub build in `BUILD_ON_GITHUB/HOW_TO_BUILD.txt`) -> `dist\PCDoctorPro.exe` and `installer\PCDoctorPro-Setup-2.1.0.exe` (Start Menu + Desktop shortcuts, clean uninstall, upgrades 1.0 in place and keeps your settings/reports).
* **From source:** install Python 3.10+, double-click `RUN_PCDoctorPro.bat`.
* **Scheduled scan (no window):** `PCDoctorPro.exe --headless quick`.

## If you cannot find PCDoctorPro.exe
1. Run `build_exe.bat`. It prints **SUCCESS** with the full path and opens the folder; if it fails it shows the last log lines and saves everything in `build_log.txt`.
2. The exe is in the **`dist`** folder (`dist\PCDoctorPro.exe`), not in the main folder.
3. Windows hides ".exe" by default: in File Explorer choose **View > Show > File name extensions**. The type column says *Application*.
4. If the build says the exe is missing, Windows Security removed it as a false alarm (common for unsigned PyInstaller programs): *Windows Security > Virus & threat protection > Protection history > PCDoctorPro > Actions > Restore*, or add the folder as an exclusion, or run `build_folder.bat` (builds `dist\PCDoctorPro\PCDoctorPro.exe`, flagged less often).
5. Without any exe: double-click `RUN_PCDoctorPro.bat`.

## Platforms
| Platform | What works |
|---|---|
| **Windows 10/11** | Everything |
| **macOS (Apple Silicon) / Linux** | Dashboard, CPU/RAM, free space, drive SMART status (Linux needs `smartmontools` + root), network test, battery level, process monitor, Cleaner, Backup & Recovery, reports. Windows-only tools (DISM, SFC, CHKDSK, Defender, Update, event log, restore points) say "Windows-only" instead of pretending. |
| Android / iOS | not possible (phones do not let apps inspect or repair the system) |

## What it does
| Area | Details |
|---|---|
| **Problems** | Severity, explanation, cause, exact command, Repair Now / Skip / View Details / Repair Later per problem; per-repair approval; prerequisites; restore point; verification; 8 final statuses; next-alternative offer after failure |
| **Scans** | Quick, Scan All, Deep Scan (adds DISM ScanHealth). 12 stages: system, CPU/RAM, drives (+SMART prediction), file system, SFC (read-only verify), component store, Defender/firewall, network, devices/GPU, event log, battery, Windows Update, services, crash/reliability history |
| **Repair Center** | 18 categories, symptom question, 18+ repair plans, DISM repair from a *matching* Windows ISO (edition/build/architecture verified, mismatches refused) |
| **Security** | Defender quick/full/custom/offline scans, definition update, threat history, firewall, startup/scheduled-task/connection review. Never disables protection, never deletes threats itself (use Windows Security protection history) |
| **Performance** | Live processes, protected-process rules, reversible startup manager (Windows StartupApproved) |
| **Hardware / Storage / Network / Errors / Battery** | Tools and explanations for each area |
| **Cleaner** | Temp files, browser caches, Recycle Bin, large files, duplicates - exact files, reason it is safe, Recycle-Bin (recoverable) option, originals protected |
| **Backup & Recovery** | **Every backup is one compressed .zip file** (Normal or Maximum compression), SHA-256 verified, safe restore, config/repair-history backup, restore points, recovery guide - never overwrites a backup |
| **Command Center** | 66 commands: purpose, risk, admin, restart, expected result, copy, run; problems found offer a repair workflow |
| **Reports** | 8 report types x PDF/HTML/TXT/CSV with decisions, approvals, commands, errors, verification; activity log viewer |

## Safety design
* One execution gate (`core.run`): argument lists only, executable allow-list, block-list for destructive or security-weakening commands (format, diskpart, boot configuration, registry edits, disabling Defender/firewall, recursive deletes ...). Variable data goes through environment variables, never into script text.
* Medium/High-risk repairs offer a restore point; High needs typing CONFIRM. A restore point is never described as a backup of personal files.
* Deletion only in known temp/cache folders or user-selected files; originals locked; reparse points never followed; backups never overwritten.

## Honest limits
* **Not yet run on a real Windows machine.** 67 automated tests cover the logic (parsers, scoring, statuses, approvals, prerequisites, backup, reports, safety gates) and the interface was smoke-tested end to end. The Windows commands themselves still need `docs/TEST_PLAN.md` on Windows 10 and 11. The compiled exe/installer is produced by `build_exe.bat` or GitHub Actions - it could not be built in the development sandbox.
* **No repair success rate is guaranteed.** The design aims for the highest achievable rate (prerequisite checks, ordered safe alternatives, verification), but hardware faults, missing installation media, third-party drivers or lack of administrator rights can make a repair impossible - the app then says so with a specific status.
* SFC/DISM/CHKDSK text is recognised in **English**; other display languages show "output not recognised" instead of a guess.
* Temperatures only where exposed (NVIDIA GPUs). SMART detail is limited to what Windows exposes; raw vendor SMART attributes are not read.
* No AI explanations yet (rule-based), no update server, English UI only. Screen-reader support is limited; keyboard navigation (Tab, Ctrl+1..0, Esc) works.
* Built in Python/tkinter rather than C#/WinUI to keep the existing 1.0 code base.

## Layout
`pcdoctor/` core.py (safe execution, audit log) - diagnostics.py - parsers.py - problems.py (problem engine) - repair.py (plans, verification, ISO source) - backup.py - commands.py - cleaner.py - performance.py - reports.py - ui.py - `main.py` - `tests/` - `tools/make_logo.py` - `installer.iss` - `build_exe.bat` - `.github/workflows/build.yml`
