"""Safe cleanup: only known temp/cache locations are ever touched; every action is previewed first."""
import ctypes
import glob
import hashlib
import heapq
import os
import re
import time
from pathlib import Path
from dataclasses import dataclass, field

from .core import IS_WINDOWS, log, ps, settings_store

try:
    from send2trash import send2trash
except ImportError:
    send2trash = None

SKIP = {"windows", "program files", "program files (x86)", "programdata", "$recycle.bin", "system volume information", "appdata",
        "windowsapps", "recovery", "node_modules", ".git"}
COPY_RE = re.compile(r"\(\d+\)|\bcopy\b", re.I)

# Files that must never be offered for deletion: identical copies in different program folders are NOT redundant
# (each program loads its own copy), and system/app-data folders belong to Windows or to installed software.
PROTECTED_DIRS = {"windows", "program files", "program files (x86)", "programdata", "$recycle.bin", "system volume information", "msocache", "windowsapps",
                  "recovery", "appdata", "perflogs", "$windows.~bt", "$windows.~ws", "config.msi"}
TOP_LEVEL_PROTECTED = {"intel", "amd", "nvidia"}                     # driver-install folders such as C:\\Intel (only directly under a drive)
USER_TEMPLATE_DIRS = {"default", "default user", "all users"}          # only inside C:\Users
PROGRAM_EXT = {".dll", ".sys", ".exe", ".drv", ".ocx", ".dat", ".regtrans-ms", ".blf", ".msi", ".mui", ".cat", ".manifest", ".pyd", ".node", ".so", ".dylib"}
POSIX_PROTECTED = ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc", "/var", "/boot", "/system", "/library", "/applications", "/proc", "/sys", "/dev")


def norm(path):
    """One consistent absolute path (backslashes on Windows). Mixed slashes such as 'C:/Users\\x' break the Recycle Bin call."""
    return os.path.abspath(os.path.normpath(str(path)))


def _parts(path):
    return [x for x in re.split(r"[\\/]+", str(path)) if x]


def personal_folders():
    """The user's own document folders - the safest places to look for duplicates."""
    home = Path.home()
    names = ["Documents", "Desktop", "Downloads", "Pictures", "Videos", "Music"]
    out = [home / n for n in names] + sorted(home.glob("OneDrive*"))
    return [str(p) for p in out if p.is_dir()]


def _in_personal(path):
    low = norm(path).lower()
    return any(low == norm(p).lower() or low.startswith(norm(p).lower() + os.sep) for p in personal_folders())


def protected_reason(path):
    """Empty string if the file may be deleted, otherwise the reason it is protected."""
    parts = _parts(path)
    low = [x.lower() for x in parts]
    for i, part in enumerate(low[1:], 1):
        if part in PROTECTED_DIRS or (i == 1 and part in TOP_LEVEL_PROTECTED):
            return f"inside a Windows / program / system folder ('{parts[i]}')"
        if part in USER_TEMPLATE_DIRS and low[i - 1] == "users":
            return "Windows user-profile template - system files"
        if part.startswith(".") and part not in (".", ".."):
            return f"hidden application data folder ('{parts[i]}')"
    if not IS_WINDOWS and any(norm(path).lower().startswith(x) for x in POSIX_PROTECTED):
        return "operating-system folder"
    ext = os.path.splitext(low[-1])[1] if low else ""
    if ext in PROGRAM_EXT and not _in_personal(path):
        return "program / library / system data file - other programs need their own copy"
    return ""


def skip_dir(parent, name):
    n = name.lower()
    return n in SKIP or n.startswith(".") or n in PROTECTED_DIRS or (n in TOP_LEVEL_PROTECTED and os.path.dirname(parent) == parent) or (os.path.basename(parent).lower() == "users" and n in USER_TEMPLATE_DIRS)


@dataclass
class Target:
    id: str
    name: str
    roots: list
    note: str = ""
    needs_admin: bool = False
    why: str = ""
    total: int = 0
    count: int = 0
    preview: list = field(default_factory=list)   # largest files (path, size)


def _reparse(path):
    try:
        st = os.lstat(path)
        return os.path.islink(path) or bool(getattr(st, "st_file_attributes", 0) & 0x400)
    except OSError:
        return True


def target_defs():
    e, local = os.environ, os.environ.get("LOCALAPPDATA", "")
    win = e.get("SystemRoot", r"C:\Windows")
    chrome = glob.glob(os.path.join(local, "Google", "Chrome", "User Data", "*", "Cache", "Cache_Data")) + glob.glob(os.path.join(local, "Google", "Chrome", "User Data", "*", "Code Cache"))
    edge = glob.glob(os.path.join(local, "Microsoft", "Edge", "User Data", "*", "Cache", "Cache_Data")) + glob.glob(os.path.join(local, "Microsoft", "Edge", "User Data", "*", "Code Cache"))
    ff = glob.glob(os.path.join(local, "Mozilla", "Firefox", "Profiles", "*", "cache2"))
    return [Target("user_temp", "User temporary files (%TEMP%)", [e.get("TEMP", "")], "Files used in the last hour are skipped.", False,
                   "Programs create these as scratch files and recreate them when needed; Windows itself recommends clearing them."),
            Target("win_temp", "Windows temporary files", [os.path.join(win, "Temp")], "Some files need administrator rights.", True,
                   "Installers and system tools leave scratch files here; files in use are skipped automatically."),
            Target("chrome", "Google Chrome cache", chrome, "Close Chrome first. Passwords, cookies and history are NOT touched.", False,
                   "A cache only stores copies of web content; Chrome downloads it again (pages may load slightly slower once)."),
            Target("edge", "Microsoft Edge cache", edge, "Close Edge first. Passwords, cookies and history are NOT touched.", False,
                   "A cache only stores copies of web content; Edge downloads it again."),
            Target("firefox", "Firefox cache", ff, "Close Firefox first. Passwords, cookies and history are NOT touched.", False,
                   "A cache only stores copies of web content; Firefox downloads it again.")]


def _files(roots, min_age_min):
    cutoff = time.time() - min_age_min * 60
    for root in roots:
        if not root or not os.path.isdir(root) or _reparse(root):
            continue
        real = os.path.realpath(root)
        for dp, dns, fns in os.walk(root):
            dns[:] = [d for d in dns if not _reparse(os.path.join(dp, d))]
            for fn in fns:
                p = os.path.join(dp, fn)
                if _reparse(p) or not os.path.realpath(p).startswith(real + os.sep):
                    continue
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                if st.st_mtime <= cutoff:
                    yield p, st.st_size


def scan_target(t: Target, cancel=None):
    age = settings_store.load().get("min_file_age_minutes", 60)
    top = []
    t.total = t.count = 0
    for p, size in _files(t.roots, age):
        if cancel is not None and cancel.is_set():
            break
        t.total += size; t.count += 1
        if len(top) < 50:
            heapq.heappush(top, (size, p))
        else:
            heapq.heappushpop(top, (size, p))
    t.preview = [(p, s) for s, p in sorted(top, reverse=True)]
    return t


def list_files(t: Target, limit=2000):
    """Exact files that a clean-up of this target would remove (location + size), up to `limit`."""
    age = settings_store.load().get("min_file_age_minutes", 60)
    out = []
    for p, size in _files(t.roots, age):
        out.append((p, size))
        if len(out) >= limit:
            break
    return out


def delete_target(t: Target, cancel=None, progress=None, use_trash=False):
    """Deletes ONLY files found by the scan inside the target's roots. Returns (bytes_freed, files_deleted, failures)."""
    age = settings_store.load().get("min_file_age_minutes", 60)
    freed = n = failed = 0
    for p, size in _files(t.roots, age):
        if cancel is not None and cancel.is_set():
            break
        try:
            if use_trash and send2trash:
                send2trash(p)          # recoverable from the Recycle Bin
            else:
                os.remove(p)
            freed += size; n += 1
        except Exception:  # noqa
            failed += 1  # in use or protected - skipped silently by design
        if progress and n % 200 == 0:
            progress(f"Deleted {n} files...")
    for root in t.roots:  # remove now-empty sub-folders (never the root itself)
        for dp, _, _ in os.walk(root, topdown=False):
            if dp != root and not _reparse(dp):
                try:
                    os.rmdir(dp)
                except OSError:
                    pass
    log.info("cleaner %s freed=%d files=%d failed=%d", t.id, freed, n, failed)
    return freed, n, failed


# ---- recycle bin
class _RBInfo(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_ulong), ("size", ctypes.c_longlong), ("items", ctypes.c_longlong)]


def recycle_info():
    if not IS_WINDOWS:
        return 0, 0
    i = _RBInfo(); i.cbSize = ctypes.sizeof(i)
    return (i.size, i.items) if ctypes.windll.shell32.SHQueryRecycleBinW(None, ctypes.byref(i)) == 0 else (0, 0)


def empty_recycle_bin():
    return ps("Clear-RecycleBin -Force -Confirm:$false", timeout=300)


# ---- large files and duplicates (user-chosen folder; originals protected)
def find_large_files(root, min_mb=100, limit=100, cancel=None, progress=None):
    heap, n = [], 0
    for dp, dns, fns in os.walk(norm(root)):
        dns[:] = [d for d in dns if not skip_dir(dp, d) and not _reparse(os.path.join(dp, d))]
        for fn in fns:
            if cancel is not None and cancel.is_set():
                return []
            p = os.path.join(dp, fn)
            try:
                s = os.lstat(p).st_size
            except OSError:
                continue
            n += 1
            if progress and n % 5000 == 0:
                progress(f"Checked {n:,} files...")
            if s >= min_mb * 1024 * 1024:
                heapq.heappush(heap, (s, p)) if len(heap) < limit else heapq.heappushpop(heap, (s, p))
    return [(p, s) for s, p in sorted(heap, reverse=True)]


def _hash(path, limit=None):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        if limit:
            h.update(f.read(limit))
        else:
            for c in iter(lambda: f.read(1 << 20), b""):
                h.update(c)
    return h.hexdigest()


def find_duplicates(roots, min_kb=100, cancel=None, progress=None):
    """Groups of byte-identical files. In each group exactly one file is the ORIGINAL (oldest, name not copy-like).
    Files in system/program/hidden-app folders get a 'protected' reason and can never be deleted."""
    roots = [roots] if isinstance(roots, (str, os.PathLike)) else list(roots)
    by_size, n = {}, 0
    for root in roots:
        for dp, dns, fns in os.walk(norm(root)):
            dns[:] = [d for d in dns if not skip_dir(dp, d) and not _reparse(os.path.join(dp, d))]
            for fn in fns:
                if cancel is not None and cancel.is_set():
                    return []
                p = os.path.join(dp, fn)
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                n += 1
                if progress and n % 5000 == 0:
                    progress(f"Indexed {n:,} files...")
                if st.st_size >= min_kb * 1024 and not _reparse(p):
                    by_size.setdefault(st.st_size, {})[p] = st
    groups = []
    for files in (list(v.items()) for v in by_size.values() if len(v) > 1):
        part = {}
        for p, st in files:
            try:
                part.setdefault(_hash(p, 65536), []).append((p, st))
            except OSError:
                pass
        for cand in (v for v in part.values() if len(v) > 1):
            full = {}
            for p, st in cand:
                try:
                    full.setdefault(_hash(p), []).append((p, st))
                except OSError:
                    pass
            for same in (v for v in full.values() if len(v) > 1):
                same.sort(key=lambda x: (bool(protected_reason(x[0])), bool(COPY_RE.search(os.path.basename(x[0]))), x[1].st_mtime, len(x[0])))
                groups.append([{"path": p, "size": st.st_size, "mtime": st.st_mtime, "original": i == 0, "protected": "" if i == 0 else protected_reason(p)}
                               for i, (p, st) in enumerate(same)])
    return groups


def removable_from_selection(groups, selected):
    """Return the selected paths that may be deleted. A file is refused if it is the ORIGINAL or if
    deleting it would leave no copy in its group."""
    sel, ok = set(selected), []
    for g in groups:
        chosen = [f for f in g if f["path"] in sel and not f["original"] and not f.get("protected")]
        if len(chosen) >= len(g):
            chosen = chosen[:-1]
        ok += [f["path"] for f in chosen]
    return ok


def delete_files(paths, permanent=False):
    """Moves to the Recycle Bin (send2trash). Permanent delete only if explicitly allowed. Protected files are always refused."""
    done, failed = [], []
    for original in paths:
        p = norm(original)
        why = protected_reason(p)
        if why:
            failed.append(f"{original}: NOT deleted - protected ({why})")
            continue
        try:
            if send2trash:
                send2trash(p)
            elif permanent:
                os.remove(p)
            else:
                raise OSError("Recycle Bin support (send2trash) is not installed; permanent delete not confirmed.")
            done.append(original)
        except FileNotFoundError:
            done.append(original)                      # already gone - nothing left to delete
        except PermissionError:
            failed.append(f"{original}: in use or protected by Windows - skipped")
        except Exception as e:  # noqa
            failed.append(f"{original}: {e}")
    return done, failed
