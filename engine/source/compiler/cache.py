"""Owned workspace synchronization and verified build-stage reuse."""
from contextlib import contextmanager, suppress
import hashlib
import json
import os
from pathlib import Path
import shutil
import time
from functools import lru_cache

STATE = "hwaoi-compiler.json"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def key(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class Hashes:
    """SHA-256 of files, remembered with each file's size, modification and change times and file ID, as git's index
    does: a file that has the same four as when it was hashed is not read again. A file that an update, a copy, an
    extraction or a repair wrote has another time or another ID, and is hashed again. With the disk cache cold, reading
    the bundle and the copied compiler and sources again took more than a minute of a two-minute update (2026-12-26).
    A file modified less than two seconds before it is hashed is not remembered: another write in the same tick of the
    clock could leave its times as they were. The record lives in the output folder; without one every file is read."""
    RECORD = "work/file-hashes.json"
    RACY_NS = 2_000_000_000

    def __init__(self, output=None):
        self.record = Path(output) / self.RECORD if output is not None else None
        old = read_record(self.record) if self.record is not None else None
        files = old.get("files") if old and old.get("format") == 1 else None
        self.known = files if isinstance(files, dict) else {}
        self.seen = {}

    def digest(self, path):
        path = Path(path)
        st = path.stat()
        mark = [st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino]
        name = os.path.normcase(str(path))
        old = self.known.get(name)
        if isinstance(old, list) and len(old) == 5 and old[:4] == mark and isinstance(old[4], str):
            self.seen[name] = old
            return old[4]
        value = digest(path)
        if time.time_ns() - st.st_mtime_ns > self.RACY_NS:
            self.seen[name] = mark + [value]
        return value

    def save(self):
        """Keeps the files hashed or found in this setup; an unchanged record is not written again. A record that
        cannot be written (a virus scanner holds it, the disk is full) only means that the next setup reads the files
        again: it neither ends a finished setup nor takes the place of the reason a step failed for."""
        if self.record is None:
            return
        try:
            write_changed(self.record, json.dumps({"format": 1, "files": self.seen}, sort_keys=True,
                                                  separators=(",", ":")).encode("utf-8"))
        except OSError as error:
            with suppress(OSError):   # a full disk refuses compiler.log this line too
                print(f"  {self.record.name} could not be written ({error}): the next setup reads every file again.",
                      flush=True)


def file_digest(path, hashes=None):
    return hashes.digest(path) if hashes is not None else digest(path)


HELD_S = 10.0


def patiently(fn, *args):
    """fn(*args), tried again for HELD_S seconds while Windows refuses it: a virus scanner, a backup or a sync program has
    the file open for a moment, and that ended a setup that had run for ten minutes. Elsewhere a refusal is about rights,
    and waiting changes nothing."""
    until = time.monotonic() + (HELD_S if os.name == "nt" else 0)
    while True:
        try:
            return fn(*args)
        except PermissionError:
            if time.monotonic() >= until:
                raise
            time.sleep(0.1)


def write_synced(path, data):
    """The bytes reach the disk before the file takes its name: a PC that loses its power has the old file or the new
    one afterwards, not one of zeros."""
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name(f".{path.name}.{os.getpid()}.part")
    try:
        with pending.open("wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        patiently(pending.replace, path)
    except OSError:
        with suppress(OSError):
            pending.unlink()
        raise


def write_changed(path, data):
    if not (path.is_file() and path.read_bytes() == data):
        write_synced(path, data)


def read_record(path):
    """The object a JSON record holds, or None: no file, or one that a power cut left without its text."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


@lru_cache(maxsize=32)
def canonical_root(root):
    return root.resolve()


def inside(root, relative):
    boundary = canonical_root(root)
    path = (boundary / relative).resolve()
    require(path != boundary and path.is_relative_to(boundary), "Workspace path escaped its output folder")
    return path


@contextmanager
def workspace_lock(output):
    """An OS lock survives neither crashes nor cancellation; the file may remain. Windows: a byte-range lock; Linux:
    flock, held by the open file and released when the process ends."""
    if os.name == "nt":
        import msvcrt
    else:
        import fcntl
    path = inside(output, ".hwaoi-compiler.lock")
    with path.open("a+b") as lock:
        if not path.stat().st_size:
            lock.write(b"\0")
            lock.flush()
        lock.seek(0)
        try:
            if os.name == "nt":
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ValueError("This output folder is already being compiled") from error
        try:
            yield
        finally:
            if os.name == "nt":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def synchronize(bundle, output, files, destination, backup, previous=None, hashes=None):
    """Copy changed managed files only; preserve mtimes and back up replaced sources."""
    changed = 0
    for relative, expected in files.items():
        source = inside(bundle, relative)
        target = inside(output, destination(relative))
        if target.is_file() and file_digest(target, hashes) == expected:
            continue
        if target.exists():
            require(target.is_file(), f"Expected a file at {target}")
            saved = inside(output, backup / target.relative_to(canonical_root(output)))
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, saved)
        target.parent.mkdir(parents=True, exist_ok=True)
        pending = target.with_name(f".{target.name}.{os.getpid()}.part")
        shutil.copy2(source, pending)
        require(digest(pending) == expected, f"Copied file failed its hash check: {relative}")
        os.utime(pending, None)  # repaired/updated inputs must be newer than old objects
        patiently(pending.replace, target)
        changed += 1
    for relative in (previous or {}).keys() - files.keys():
        target = inside(output, destination(relative))
        if target.exists():
            require(target.is_file(), f"Expected a managed file at {target}")
            saved = inside(output, backup / target.relative_to(canonical_root(output)))
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, saved)
            patiently(target.unlink)  # file only, resolved and checked inside this workspace
            changed += 1
    return changed


def managed_files(output, manifest):
    """Every file under the source folders the bundle keeps in this workspace, as `synchronize` takes a previous list:
    without the last setup's record, files that this version no longer has would stay and be compiled."""
    tops = {Path(p).parts[1] for p in manifest["files"] if p.startswith("source/") and len(Path(p).parts) > 2}
    return {"source/" + p.relative_to(output).as_posix(): "" for top in sorted(tops) for p in sorted((output / top).rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts}


# The prebuilt runtime in a bundle (engine.py stage_runtime_lib) and in work/toolchain of a game folder
RUNTIME_LIB_DIR = "runtime-lib"
RUNTIME_LIB = "libtotkrt.a"


def compiler_stamp(output):
    return inside(output, "work/toolchain/compiler.json")


def prepare_tools(bundle, output, manifest, backup, hashes=None):
    """The bundle's compiler (llvm/, deps/, Ninja) copied into work/toolchain: the build reads its own copy, so a newer
    release unpacked over the bundle does not change the tools under a running build. The stamp is an input of every
    compile: another compiler rebuilds the objects. The generated game code reads only the compiler's own headers
    besides runtime/cpu.h, simd.h and simd_fp.h, so its 365 objects take `compiler_stamp`, the compiler (llvm/) alone:
    new SDL, Vulkan or zstd files in deps/ rebuild the runtime, not the game code."""
    exe = ".exe" if os.name == "nt" else ""
    ninja = f"bin/ninja{exe}"
    files = {p: sha for p, sha in manifest["files"].items() if p.startswith(("llvm/", "deps/")) or p == ninja}
    require(files and f"llvm/bin/clang{exe}" in files and ninja in files, "Missing compiler inputs")
    def destination(relative):
        return Path("work/toolchain") / (f"ninja{exe}" if relative == ninja else relative)
    stamp = inside(output, "work/toolchain/identity.json")
    previous = read_record(stamp) or {}
    before = previous.get("files") if isinstance(previous.get("files"), dict) else {}
    stamped = stamp.stat().st_mtime_ns if stamp.is_file() else None
    llvm = lambda table: {p: sha for p, sha in table.items() if p.startswith("llvm/")}
    rest = lambda table: {p: sha for p, sha in table.items() if not p.startswith("llvm/")}
    compiler = llvm(files)
    changed_compiler = synchronize(bundle, output, compiler, destination, backup, llvm(before), hashes)
    changed = changed_compiler + synchronize(bundle, output, rest(files), destination, backup, rest(before), hashes)
    if changed or previous.get("identity") != key(files):
        write_changed(stamp, json.dumps({"identity": key(files), "installed": time.time_ns(), "files": files}).encode("ascii"))
    narrow = compiler_stamp(output)
    record = read_record(narrow) or {}
    if changed_compiler or record.get("identity") != key(compiler):
        new = not narrow.is_file()
        write_changed(narrow, json.dumps({"identity": key(compiler), "installed": time.time_ns()}).encode("ascii"))
        if new and not changed_compiler and stamped is not None and llvm(before) == compiler:
            # The first setup with this stamp, on a build that the same compiler made: it takes the time of the stamp
            # the objects had, so that Ninja does not compile the whole game again for a new file.
            os.utime(narrow, ns=(stamped, stamped))
    return stamp


def generation_key(output, manifest):
    files = {}
    for pattern in ("recomp/*.py", "recomp/patches-hwaoi196608-*.txt", "config/games/hwaoi*.json"):
        for path in output.glob(pattern):
            files[path.relative_to(output).as_posix()] = digest(path)
    for name in ("tools/hwaoi.py", "tools/hostmem.py", "tools/check_content.py"):
        files[name] = digest(output / name)
    return key({"sources": files,
                "python": {p: sha for p, sha in manifest["files"].items() if p.startswith("python/")}})


def generated_files(folder, hashes=None):
    return {p.relative_to(folder).as_posix(): file_digest(p, hashes) for p in sorted(folder.rglob("*"))
            if p.is_file() and not p.name.startswith(".") and p.suffix in (".c", ".h", ".json", ".txt")}


def ends_in_zeros(path):
    """Whether a text file lost its bytes with the PC's power: they read as zeros from some point to the end."""
    try:
        with path.open("rb") as stream:
            stream.seek(-1, os.SEEK_END)
            return stream.read(1) == b"\0"
    except OSError:   # missing or empty: its hash says so
        return False


def drop_unverified(folder, recorded):
    """Run before the generator works over an earlier run's files: its chunk cache (recomp/gen.py chunk-cache.json) knows
    a chunk by its size and time alone, and would keep one that a power cut left as zeros. Deletes, so that they are made
    again, the files in the modules' folders whose SHA-256 is not the one in `recorded` ({path: SHA-256} of the last
    finished generation); without such a record, the chunk caches, and the generator then compares every chunk's text
    with its file. The bytes are read: the record of `Hashes` may be older than the damage. The files beside the modules'
    folders stay: the generator compares or rewrites them itself, and refuses a folder without its hwaoi-input.json.
    Returns how many files it deleted."""
    dropped = 0
    for path in sorted(folder.glob("*/*")):
        name = path.relative_to(folder).as_posix()
        if path.is_file() and (digest(path) != recorded.get(name) if recorded else path.name == "chunk-cache.json"):
            patiently(path.unlink)
            dropped += 1
    return dropped


def resource_cache(folder, identity, exefs, nup, previous, prepared=False):
    """The stamp of a cache made from this copy of the game, None for any other. Changed cache files get a full hash
    check; unchanged verified caches stay fast. The copy is known by its identity, not by its place: when the .nup has
    moved, the index follows it (up to 0.4.5 the good cache was set aside and 8.5 GB made again, which needed 16 GB
    free, and without them the game did not start any more)."""
    try:
        index = json.loads((folder / "index.json").read_text(encoding="utf-8"))
        cache = folder / "cache.bin"
        require(index.get("status") == "pass" and index.get("storage") == "nup-cache-v1", "Incomplete cache")
        require(index.get("exefs_sha256") == exefs and index.get("nup_header_sha256") == identity["header"] and
                index.get("nup_toc_sha256") == identity["toc"] and index.get("nup_size") == identity["size"],
                "Cache source mismatch")
        update = identity.get("update")
        recorded = index.get("update_nup")
        require((update is None and recorded is None) or (
                update is not None and recorded is not None and recorded.get("size") == update["size"] and
                recorded.get("header_sha256") == update["header"] and recorded.get("toc_sha256") == update["toc"]),
                "Cache update source mismatch")
        stat = cache.stat()
        require(stat.st_size == index["cache_size"], "Cache size mismatch")
        stamp = {"size": stat.st_size, "mtime": stat.st_mtime_ns, "ctime": stat.st_ctime_ns,
                 "index": digest(folder / "index.json")}
        if stamp != previous and not prepared:
            require(digest(cache) == index["cache_sha256"], "Cache hash mismatch")
        if Path(index["nup_path"]).resolve() != nup.resolve():
            index["nup_path"] = str(nup)
            write_synced(folder / "index.json", (json.dumps(index, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
            stamp["index"] = digest(folder / "index.json")
        return stamp
    except (OSError, ValueError, KeyError, TypeError):
        return None


def quarantine(output, path):
    """Preserve an incomplete derived stage inside work/, without deleting user data."""
    if not path.exists():
        return
    work = (output / "work").resolve()
    require(work.is_relative_to(output.resolve()) and path.resolve().is_relative_to(work) and
            not path.is_symlink() and not path.is_junction(),
            "Refusing to move a stage outside this workspace")
    target = path.with_name(path.name + f"-incomplete-{time.time_ns()}")
    require(target.resolve().is_relative_to(work) and not target.exists(), "Invalid stage backup path")
    patiently(path.rename, target)


def _size(path):
    """Bytes of the files under path (links not followed)."""
    total = 0
    for root, dirs, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def _remove(output, path):
    """Deletes a derived folder of this workspace (never a link, never outside work/); its bytes, 0 when it stays."""
    work = (output / "work").resolve()
    if not path.is_dir() or path.is_symlink() or path.is_junction() or not path.resolve().is_relative_to(work):
        return 0
    size = _size(path)
    shutil.rmtree(path, ignore_errors=True)
    return 0 if path.exists() else size


def discard(output, stage):
    """Makes room for a large stage that has to be made again (the resource cache, 8.5 GB): what is there, cut short or
    of no use, and what earlier setups set aside of it. All of it was made from the player's .nup, and kept beside the
    new one it would need the space twice. What cannot be deleted is set aside as before. Returns the bytes freed."""
    freed = sum(_remove(output, old) for old in (stage, *sorted(stage.parent.glob(stage.name + "-incomplete-*"))))
    quarantine(output, stage)
    return freed


def tidy(output, game):
    """After a complete build, what earlier setups set aside or left behind and no build reads again (a player's game
    folder reached 142 GB, RecompLauncher 2026-12-10): stages `quarantine` set aside (an 8 GB resource cache each time
    the .nup moved or a cache was cut short), all but the newest backup of the files each setup replaced (the
    toolchain's too, half a GB when it changes), and the shader translations of earlier translators. Saves, settings,
    mods, logs, the shader records the game keeps (shader-answers.bin, shader-programs.bin, in/) and the .nup are never
    touched. Returns the bytes freed."""
    freed = 0
    for parent in (output / "work/game", output / "work/generated"):
        if parent.is_dir():
            for stage in sorted(parent.glob("*-incomplete-*")):
                freed += _remove(output, stage)
    backups = output / "work/backups"
    for kind in ("compiler-", "delivery-"):
        found = sorted((p for p in backups.glob(kind + "*") if p.name[len(kind):].isdigit()),
                       key=lambda p: int(p.name[len(kind):])) if backups.is_dir() else []
        for old in found[:-1]:
            freed += _remove(output, old)
    # A translation's file names hold the translator's identity, so a new translator never reads an earlier one's
    # files again; those are all older than the translator now installed (`synchronize` stamps a file it replaces with
    # the time it does, and leaves an unchanged one alone). The inputs (in/) serve every translator and stay.
    shader, stamp = game / "shader-cache", game / "xlate-managed-irbanks/totk_xlate.id"
    if shader.is_dir() and stamp.is_file():
        since = stamp.stat().st_mtime_ns
        for p in shader.iterdir():
            if p.is_file() and not p.is_symlink() and (p.suffix in (".spv", ".use", ".code") or p.name.endswith(".res.json")):
                st = p.stat()
                if st.st_mtime_ns < since:
                    try:
                        p.unlink()
                        freed += st.st_size
                    except OSError:
                        pass
    return freed
