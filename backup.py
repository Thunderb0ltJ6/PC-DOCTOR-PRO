"""Backup and Recovery. Every backup is ONE compressed .zip file (files + SHA-256 manifest inside).
Never overwrites an existing backup. Older folder-style backups (version 2.0.x) can still be verified and restored."""
import hashlib
import json
import os
import shutil
import time
import zipfile
from pathlib import Path

from . import core
from .core import DATA_DIR

MANIFEST = "manifest.json"
PREFIX = "PCDoctorBackup_"
# Already-compressed formats: compressing them again wastes time and saves almost nothing, so they are stored as-is inside the zip.
STORE_ONLY = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".mp3", ".aac", ".m4a", ".ogg", ".flac", ".mp4", ".mkv", ".avi", ".mov", ".webm", ".zip", ".7z", ".rar", ".gz", ".bz2", ".xz", ".zst", ".docx", ".xlsx", ".pptx", ".odt", ".apk", ".jar"}


class BackupError(Exception):
    pass


RECOVERY_TEXT = """BACKUP AND RECOVERY - WHAT PROTECTS WHAT
* A System Restore point protects Windows system files, drivers and settings. It does NOT back up your documents, photos, videos or downloads.
* A file backup (this page) copies the folders you choose into ONE compressed .zip file on a drive you choose. Every file has a SHA-256 checksum inside the archive so the backup can be verified later.
* Keep important backups on a different drive (external disk or network share) - a backup on the same drive is lost if that drive fails.

HOW TO RECOVER
1. Files deleted or damaged  -> 'Existing backups' tab > select the backup > Verify > Restore. Files restore into a folder you choose; existing files are never overwritten unless you explicitly agree. You can also open the .zip in Windows Explorer and copy files out by hand (the files are in the 'files' folder inside the zip).
2. Windows misbehaves after a repair or driver change -> Windows Settings > System > Recovery, or 'System Restore' (rstrui.exe) and pick the restore point created before the repair.
3. Windows will not start -> boot from Windows installation media or the recovery drive > Repair your computer > Startup Repair / System Restore. Restore personal files from your backup afterwards.
4. PC Doctor Pro settings/history lost -> 'Settings and history' tab > unzip a configuration backup into %LOCALAPPDATA%\\PCDoctorPro.

SAFETY RULES USED BY THIS TOOL
* Every backup is a NEW, uniquely named .zip. An existing backup is never overwritten or modified.
* Original files are only read, never changed or deleted.
* Restore never overwrites existing files unless you tick 'overwrite' and confirm, and it refuses archive entries that try to escape the restore folder.
* Photos, videos, music and archive files (jpg, mp4, mp3, zip ...) are already compressed, so they are stored as-is inside the zip; documents, text, databases and similar files are compressed and usually become much smaller.
"""


# ------------------------------------------------------------------ helpers
def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _inside(child, parent):
    try:
        Path(child).resolve().relative_to(Path(parent).resolve()); return True
    except ValueError:
        return False


def _safe_dest(target_dir, rel):
    base = Path(target_dir).resolve()
    dest = (base / rel).resolve()
    if dest != base and base not in dest.parents:
        raise BackupError(f"unsafe path in archive refused: {rel}")
    return dest


def collect(sources, skip_under=None, cancel=None):
    """List (source_index, file_path, relative_path, size). Symbolic links and the destination are skipped."""
    items = []
    for i, src in enumerate(sources):
        sp = Path(src)
        if sp.is_file():
            items.append((i, sp, f"{i}_{sp.name}", sp.stat().st_size)); continue
        for dp, dns, fns in os.walk(sp):
            dns[:] = [d for d in dns if not os.path.islink(os.path.join(dp, d)) and not (skip_under and _inside(os.path.join(dp, d), skip_under))]
            for fn in fns:
                if cancel is not None and cancel.is_set():
                    return items
                p = Path(dp) / fn
                if os.path.islink(p) or (skip_under and _inside(p, skip_under)):
                    continue
                try:
                    items.append((i, p, f"{i}_{sp.name}/{p.relative_to(sp).as_posix()}", p.stat().st_size))
                except OSError:
                    pass
    return items


def estimate(sources, dest_root=None):
    items = collect(sources, dest_root)
    return len(items), sum(x[3] for x in items)


# ------------------------------------------------------------------ create (one compressed zip)
def _add_file(zf, src, arcname, level):
    """Stream one file into the zip and return (sha256, original_size). Hash is of the ORIGINAL content."""
    zi = zipfile.ZipInfo.from_file(src, arcname, strict_timestamps=False)
    store = Path(src).suffix.lower() in STORE_ONLY
    zi.compress_type = zipfile.ZIP_STORED if store else zipfile.ZIP_DEFLATED
    if not store:
        try:
            zi._compresslevel = level
        except AttributeError:
            pass
    h, size = hashlib.sha256(), 0
    with open(src, "rb") as fi, zf.open(zi, "w", force_zip64=True) as fo:
        for chunk in iter(lambda: fi.read(1 << 20), b""):
            h.update(chunk); fo.write(chunk); size += len(chunk)
    return h.hexdigest(), size


def create_backup(sources, dest_root, cancel=None, progress=None, level="Normal"):
    """Back up files/folders into ONE new compressed archive PCDoctorBackup_<timestamp>.zip. Never overwrites."""
    sources = [str(s) for s in sources]
    if not sources:
        raise BackupError("Choose at least one file or folder to back up.")
    dest_root = Path(dest_root)
    for s in sources:
        if not os.path.exists(s):
            raise BackupError(f"Source does not exist: {s}")
        if _inside(dest_root, s):
            raise BackupError("The backup location is inside a folder being backed up. Choose a different destination.")
    dest_root.mkdir(parents=True, exist_ok=True)
    items = collect(sources, dest_root, cancel)
    total = sum(x[3] for x in items)
    free = shutil.disk_usage(dest_root).free
    if free < total * 1.02 + 50 * 1024 * 1024:
        raise BackupError(f"Not enough space at the destination: {free / 1024 ** 3:.1f} GB free, up to {total / 1024 ** 3:.1f} GB may be needed (less when files compress well).")
    target = dest_root / f"{PREFIX}{time.strftime('%Y%m%d_%H%M%S')}.zip"
    lvl = 9 if str(level).lower().startswith("max") else 6
    try:
        zf = zipfile.ZipFile(target, "x", zipfile.ZIP_DEFLATED, allowZip64=True)      # 'x' = fail if the file already exists
    except FileExistsError:
        raise BackupError("A backup with this name already exists; nothing was overwritten. Try again in a moment.")
    entries, errors, done = [], [], 0
    with zf:
        for n, (i, src, rel, size) in enumerate(items):
            if cancel is not None and cancel.is_set():
                break
            try:
                sha, nbytes = _add_file(zf, src, "files/" + rel, lvl)
                entries.append({"source": str(src), "rel": rel, "size": nbytes, "sha256": sha, "mtime": os.stat(src).st_mtime})
                done += nbytes
            except OSError as e:
                errors.append(f"{src}: {e}")
            if progress and n % 10 == 0:
                progress(int(done / max(total, 1) * 100), f"Compressing... {n + 1}/{len(items)} files")
        cancelled = bool(cancel is not None and cancel.is_set())
        manifest = {"app": "PC Doctor Pro", "format": "zip", "compression": "maximum" if lvl == 9 else "normal", "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "sources": sources,
                    "complete": not cancelled and not errors, "cancelled": cancelled, "files": entries, "errors": errors, "total_bytes": done}
        zf.writestr(MANIFEST, json.dumps(manifest, indent=1))
    archive = target.stat().st_size
    core.audit("backup_created", path=str(target), files=len(entries), errors=len(errors), cancelled=cancelled, original_bytes=done, archive_bytes=archive)
    return {"path": str(target), "files": len(entries), "bytes": done, "archive_bytes": archive, "ratio": (1 - archive / done) if done else 0.0, "errors": errors, "cancelled": cancelled}


# ------------------------------------------------------------------ read / verify / restore (zip, plus legacy folder backups)
def load_manifest(path):
    path = Path(path)
    try:
        if path.is_dir():
            return json.loads((path / MANIFEST).read_text(encoding="utf-8"))
        with zipfile.ZipFile(path) as zf:
            return json.loads(zf.read(MANIFEST).decode("utf-8"))
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as e:
        raise BackupError(f"Not a valid PC Doctor Pro backup (damaged or incomplete): {e}")


def _stream_hash_zip(zf, name):
    h, n = hashlib.sha256(), 0
    with zf.open(name) as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk); n += len(chunk)
    return h.hexdigest(), n


def verify_backup(path, cancel=None, progress=None):
    m = load_manifest(path)
    missing, corrupt, checked = [], [], 0
    files = m.get("files", [])
    zf = None if Path(path).is_dir() else zipfile.ZipFile(path)
    try:
        for n, e in enumerate(files):
            if cancel is not None and cancel.is_set():
                break
            try:
                if zf is None:
                    f = Path(path) / "files" / e["rel"]
                    if not f.is_file():
                        missing.append(e["rel"])
                    elif f.stat().st_size != e["size"] or _sha(f) != e["sha256"]:
                        corrupt.append(e["rel"])
                else:
                    try:
                        sha, size = _stream_hash_zip(zf, "files/" + e["rel"])
                    except KeyError:
                        missing.append(e["rel"]); checked += 1; continue
                    if size != e["size"] or sha != e["sha256"]:
                        corrupt.append(e["rel"])
            except (zipfile.BadZipFile, OSError, EOFError, Exception) as ex:   # CRC error / truncated data = damaged
                corrupt.append(f"{e['rel']} ({type(ex).__name__})")
            checked += 1
            if progress and n % 10 == 0:
                progress(int(n / max(len(files), 1) * 100), f"Verifying {n + 1}/{len(files)}")
    finally:
        if zf:
            zf.close()
    ok = not missing and not corrupt and checked == len(files) and m.get("complete", False)
    core.audit("backup_verified", path=str(path), ok=ok, missing=len(missing), corrupt=len(corrupt))
    return {"ok": ok, "checked": checked, "total": len(files), "missing": missing, "corrupt": corrupt, "complete": m.get("complete", False), "errors": m.get("errors", [])}


def restore_backup(path, target_dir, overwrite=False, cancel=None, progress=None):
    """Copies files out of a backup. Existing files are skipped unless overwrite=True. Each file is checked against its checksum."""
    m = load_manifest(path)
    target_dir = Path(target_dir)
    restored, skipped, bad = 0, [], []
    zf = None if Path(path).is_dir() else zipfile.ZipFile(path)
    try:
        for n, e in enumerate(m.get("files", [])):
            if cancel is not None and cancel.is_set():
                break
            try:
                dst = _safe_dest(target_dir, e["rel"])
            except BackupError as ex:
                bad.append(str(ex)); continue
            if dst.exists() and not overwrite:
                skipped.append(str(dst)); continue
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                h = hashlib.sha256()
                if zf is None:
                    src = Path(path) / "files" / e["rel"]
                    if not src.is_file():
                        bad.append(e["rel"] + " (missing)"); continue
                    fi = open(src, "rb")
                else:
                    fi = zf.open("files/" + e["rel"])
                with fi, open(dst, "wb") as fo:
                    for chunk in iter(lambda: fi.read(1 << 20), b""):
                        h.update(chunk); fo.write(chunk)
                if h.hexdigest() != e["sha256"]:
                    dst.unlink(missing_ok=True)      # never leave a corrupt restored file behind
                    bad.append(e["rel"] + " (checksum mismatch - not restored)")
                    continue
                try:
                    os.utime(dst, (e.get("mtime", time.time()), e.get("mtime", time.time())))
                except OSError:
                    pass
                restored += 1
            except KeyError:
                bad.append(e["rel"] + " (missing in archive)")
            except (OSError, zipfile.BadZipFile, EOFError) as ex:
                dst.unlink(missing_ok=True)
                bad.append(f"{e['rel']}: {ex}")
            if progress and n % 10 == 0:
                progress(int(n / max(len(m['files']), 1) * 100), f"Restoring {n + 1}/{len(m['files'])}")
    finally:
        if zf:
            zf.close()
    core.audit("backup_restored", path=str(path), target=str(target_dir), restored=restored, skipped=len(skipped), failed=len(bad), overwrite=overwrite)
    return {"restored": restored, "skipped_existing": skipped, "failed": bad}


def list_backups(root):
    out = []
    root = Path(root)
    if not root.is_dir():
        return out
    for d in sorted(list(root.glob(PREFIX + "*.zip")) + [x for x in root.glob(PREFIX + "*") if x.is_dir()], key=lambda p: p.name, reverse=True):
        try:
            m = load_manifest(d)
            size = d.stat().st_size if d.is_file() else m.get("total_bytes", 0)
            out.append({"path": str(d), "created": m.get("created"), "files": len(m.get("files", [])), "bytes": m.get("total_bytes", 0), "archive_bytes": size,
                        "complete": m.get("complete", False), "format": "zip" if d.is_file() else "folder"})
        except BackupError:
            continue
    return out


CONFIG_FILES = ["settings.json", "scan_history.json", "repair_history.json", "repair_later.json", "activity.jsonl"]


def backup_config(dest_root, only_repair_history=False):
    dest_root = Path(dest_root)
    dest_root.mkdir(parents=True, exist_ok=True)
    names = ["repair_history.json", "repair_later.json"] if only_repair_history else CONFIG_FILES
    out = dest_root / f"PC Doctor Pro {'repair history' if only_repair_history else 'configuration'} {time.strftime('%Y%m%d_%H%M%S')}.zip"
    if out.exists():
        raise BackupError("That backup file already exists; nothing was overwritten.")
    n = 0
    with zipfile.ZipFile(out, "x", zipfile.ZIP_DEFLATED) as z:
        for name in names:
            f = DATA_DIR / name
            if f.is_file():
                z.write(f, name); n += 1
    core.audit("config_backup", path=str(out), files=n)
    return str(out), n
