# PC Doctor Pro 2.0 - User Guide

**The one rule:** the app scans, explains, asks, repairs only what you approve, then re-checks the result.

## 1. Scan
Dashboard > **Quick Scan** (~1-2 min) or **Scan All** (10-40 min, run as administrator) or **Deep Scan** (adds DISM ScanHealth). Scans only read; nothing is changed.
Colours: green PASS, orange WARN, red FAIL. UNSUPPORTED/SKIPPED means a check could not run (for example it needs administrator rights) - the result is *not conclusive* and the score stays below 100. With fewer than 5 real results no score is shown.

## 2. Problems (the main screen)
Every detected problem appears with **severity** (Critical, High, Medium, Low), a plain explanation, the possible cause (and whether it is confirmed), and the safest fix. For each problem you choose:
* **Repair Now** - opens the approval window: exact command(s), risk, prerequisites, optional restore point. Press *Approve and repair* to run **only that repair**. High-risk repairs need you to type CONFIRM.
* **Skip This Problem** - nothing changes; it reappears if a later scan still finds it.
* **View Details** - full explanation, every repair option with its commands, past attempts.
* **Repair Later** - remembered between sessions.
Approving one repair never approves another. If a repair fails, the real error is shown and the next safe option is offered - you approve it separately.

## 3. Final statuses
Successfully Fixed (a re-run diagnostic passed) - Partially Fixed (improved, a problem remains) - Failed to Repair - Requires Restart - Requires Administrator Permission - Requires Manual Intervention (no safe automatic fix, or it could not be verified) - Hardware Replacement Required (e.g. failing drive, faulty RAM, worn battery) - Skipped by User.
A repair is never reported as fixed without verification.

## 4. Backup and Recovery
Back up personal files **before** big repairs. *Back up files* > add folders > choose a location (ideally another drive) > pick Normal or Maximum compression > Start. **Every backup is saved as one compressed .zip file**; the result shows how much space was saved (photos, videos and music are already compressed, so they stay the same size). The app verifies every file with a checksum. *Existing backups* lets you verify or restore (existing files are never overwritten unless you agree). A System Restore point protects Windows, **not** your documents.

## 5. Other tools
Security Center (Defender scans, threat history), Performance (processes, reversible startup changes), Hardware, Storage, Network (repair wizard), Cleaner (shows the exact files and why they are safe; can use the Recycle Bin), Errors, Battery and Power, Command Center (66 commands, copy or run), Reports (8 types, PDF/HTML/TXT/CSV, activity log), Settings.

## 6. Installing and updating
The installer adds Start Menu and Desktop shortcuts. Installing a newer version keeps your settings, history and reports (stored in %LOCALAPPDATA%\PCDoctorPro). Uninstalling asks - default **No** - before deleting them, and never deletes your backups.

## Keyboard
Tab / Shift+Tab, Space/Enter, **Ctrl+1 ... Ctrl+0** for the first ten pages, **Esc** cancels the running operation.

## Needs internet
Defender definition updates, DISM repairs that download from Windows Update, ping/DNS/trace route. Everything else works offline.
