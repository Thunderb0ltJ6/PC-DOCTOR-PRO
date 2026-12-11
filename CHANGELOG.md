# Changelog

## 2.1.0 - compressed backups
* **Every backup is now ONE compressed `.zip` file** (`PCDoctorBackup_<date>_<time>.zip`) instead of a folder of copies. Choose *Normal (faster)* or *Maximum (smaller file)* compression on the Backup page.
* The archive contains the files plus a SHA-256 manifest. Verification reads the archive and checks every file; restore checks each file again and refuses entries that try to escape the restore folder.
* Photos, videos, music and archive files (jpg, mp4, mp3, zip, docx ...) are already compressed, so they are stored as-is inside the zip instead of wasting time; documents, text, databases and similar files are compressed (often 50-90% smaller).
* The backup list shows original size and compressed size; after a backup the result shows how much space was saved.
* Backups made by 2.0.x (folders) can still be listed, verified and restored. A backup is never overwritten (the zip is created with exclusive-create). Cancelled backups are marked incomplete and never reported as good.
* 15 backup tests (86 in total).

## 2.0.3 (build fix)
* **Fixed: `build_exe.bat` produced no .exe.** The script ran the self-tests first and stopped when one failed. Four tests wrongly failed on Windows because Windows keeps temporary files inside `...\\AppData\\Local\\Temp`, which the new protection correctly treats as an application-data folder. Tests no longer depend on the temp location, and a failing test can never block the build again (also in the GitHub build).
* `build_exe.bat` now writes `build_log.txt`, shows the last log lines on failure, checks that `dist\PCDoctorPro.exe` really exists, explains the Defender false-alarm case, and opens the folder when done. New `build_folder.bat` builds a program folder (flagged less often by antivirus).
* Vendor driver folders (`Intel`, `AMD`, `NVIDIA`) are protected only directly under a drive, so a user's own folder with that name is no longer hidden.

## 2.0.2 (bug fix + safety)
* **Fixed: deleting duplicate copies failed** with `[Errno 3] ... \\?\C:/Users\...` when a drive was typed as `C:/`. Paths are now normalised before every Recycle-Bin/delete call, and Tk values are read before background work starts. Locked/in-use files now give a clear message instead of a raw error.
* **Safety: the duplicate finder no longer offers Windows, Office or program files as deletable copies.** Identical files such as `msvcp140.dll` in different program folders are not redundant (each program loads its own copy), and `NTUSER.DAT*.regtrans-ms`, `MSOCache`, `Program Files`, `Windows`, `ProgramData`, `AppData` and hidden application folders (`.cache` ...) are system or application data. They are skipped while scanning, anything that still gets through is marked PROTECTED, and `delete_files` refuses protected paths even if called directly.
* Groups whose only extra copies are protected are hidden (the status bar says how many). New **Scan my personal folders** button (Documents, Desktop, Downloads, Pictures, Videos, Music, OneDrive) and a warning before scanning a whole drive.
* 7 new regression tests (79 in total) using the exact paths from the bug report.

## 2.0.1 (bug fix)
* **Fixed a start-up crash on PCs that already ran PC Doctor Pro 1.0** (`KeyError: 'backup_dir'` on the Settings page). Settings files written by an older version are now completed with default values for any new setting, your existing choices are kept, and damaged settings/history files fall back to safe defaults. Regression tests added (72 tests in total).

## 2.0.0
**Intelligent problem handling (SCAN > DETECT > EXPLAIN > ASK PERMISSION > REPAIR > VERIFY > REPORT)**
* New **Problems** page: every detected problem has severity (Critical/High/Medium/Low), plain-language explanation, possible cause (confirmed or not), the exact command, and four choices: *Repair Now, Skip This Problem, View Details, Repair Later*. Approval is per problem and per repair.
* Approval dialog shows the exact commands, risk, prerequisites and offers a restore point; High-risk repairs need typing CONFIRM.
* Prerequisite checks before every repair: administrator rights, free disk space, command safety, battery and internet notes.
* Eight honest final statuses: Successfully Fixed, Partially Fixed, Failed to Repair, Requires Restart, Requires Administrator Permission, Requires Manual Intervention, Hardware Replacement Required, Skipped by User. "Successfully Fixed" only after the relevant diagnostic is re-run and passes.
* When a repair fails, the real error is recorded and the next safe alternative is offered - it needs a new approval.
* "Repair Later" queue survives restarts; every decision, approval, repair and backup goes to an activity log.
**New diagnostics:** Windows Update health (services, pending restart, failures with error codes, update age), essential services, blue-screen analysis with stop-code explanations, unexpected shutdowns, reliability history (repeated app crashes), graphics adapter/driver age/NVIDIA temperature, performance review (heavy processes, many startup programs), DISM ScanHealth (Deep Scan).
**Backup and Recovery Center:** verified file/folder backups (SHA-256 manifest), configuration and repair-history backups, restore without overwriting, restore-point management, recovery instructions. Backups are never overwritten.
**Cleaner:** shows why each location is safe, exact file list, and can move files to the Recycle Bin (recoverable).
**Command Center:** purpose and restart-required fields; commands that detect problems offer the repair workflow; 66 commands.
**Reports:** eight report types (health, quick, full, security, performance, storage, hardware, repair) in PDF/HTML/TXT/CSV with problems, decisions, approvals, commands, errors and verification.
**Installer:** upgrades 1.0 in place, keeps settings/reports, asks (default No) before deleting user data on uninstall, never deletes backups, Start Menu and Desktop shortcuts, cleans up the scheduled task.
**Cross-platform:** macOS/Linux versions run the checks that exist there (CPU/RAM, space, SMART, network, battery, cleaner, backups).
**Tests:** 67 automated tests.
