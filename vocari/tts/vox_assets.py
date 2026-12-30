"""Pinned, independently removable VoxCPM2 components."""
import hashlib
import shutil
import stat
import tempfile
import zipfile
from pathlib import Path

from vocari.paths import app_root
from vocari.runtime_deps import DownloadCancelled, download_raw_file

ROOT = app_root() / "runtime_deps" / "voxcpm2-b13368"
HF = "https://huggingface.co/ggml-org/VoxCPM2-GGUF/resolve/main/"
GH = "https://github.com/ggml-org/llama.cpp/releases/download/b13368/"
MODEL = "VoxCPM2-Q8_0.gguf"
PROJECTOR = "mmproj-VoxCPM2-BF16.gguf"
PACKS = {
    "weights": [
        (HF + MODEL, 1565764064, "b09cd3afab454f23922632fd474aa0d5d667e128e8bf36e81e77ec7e71fac64b"),
        (HF + PROJECTOR, 2007741504, "2d0be367461d11e12a8544487491936a8f1d61d70d5313bb25dd50a4693be2ee"),
    ],
    "vulkan": [
        (GH + "llama-b13368-bin-win-vulkan-x64.zip", 30696248,
         "77549767d85ad0fa04d8c5823394baad7b24ee032e2f444b065c65d51e125a07"),
    ],
    "cuda": [
        (GH + "llama-b13368-bin-win-cuda-12.4-x64.zip", 389543210,
         "3295675782a69300436556f588fc56c3bd09200c6c9a259aca1114c0bcd56654"),
        (GH + "cudart-llama-bin-win-cuda-12.4-x64.zip", 391443627,
         "8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6"),
    ],
}


def folder(pack):
    if pack not in PACKS:
        raise ValueError("Unknown VoxCPM2 package")
    for path in (ROOT.parent, ROOT, ROOT / pack):
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError("Linked package path")
    return ROOT / pack


def size(pack):
    return sum(item[1] for item in PACKS[pack])


def ready(pack):
    try:
        return all((folder(pack) / Path(url).name).stat().st_size == length
                   for url, length, _ in PACKS[pack])
    except (OSError, ValueError):
        return False


def install(pack, progress, cancelled):
    dest = folder(pack)
    ROOT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT) as temp:
        stage = Path(temp) / pack
        offset = 0
        for url, length, digest in PACKS[pack]:
            path = stage / Path(url).name
            download_raw_file(url, path, lambda n, _: progress(offset + n, size(pack)),
                              sha256=digest, is_cancelled=cancelled)
            if path.stat().st_size != length:
                raise ValueError("Incomplete package")
            offset += length
        if cancelled():
            raise DownloadCancelled()
        # Rename the whole verified component. Roll back a failed repair.
        backup = Path(temp) / "old"
        if dest.exists():
            dest.rename(backup)
        try:
            stage.rename(dest)
        except OSError:
            if backup.exists():
                backup.rename(dest)
            raise


def remove(pack):
    path = folder(pack)
    if path.exists():
        shutil.rmtree(path)


def unpack(file, target):
    # b13368 Windows distributions are flat. Never extract paths or links.
    with zipfile.ZipFile(file) as archive:
        for entry in archive.infolist():
            name = entry.filename
            if (not name or name in (".", "..") or name.rstrip(" .") != name
                    or any(c in name for c in "/\\:") or Path(name).is_reserved()
                    or stat.S_ISLNK(entry.external_attr >> 16)):
                raise ValueError("Unsafe ZIP entry")
            with archive.open(entry) as src, (target / name).open("xb") as dst:
                shutil.copyfileobj(src, dst)


def prepare(engine, target, cancelled):
    # Rebuild an isolated executable directory from pinned archives on cold start.
    for pack in ("weights", engine):
        for url, length, digest in PACKS[pack]:
            path = folder(pack) / Path(url).name
            if path.is_symlink() or path.stat().st_size != length:
                raise ValueError("Invalid size")
            with path.open("rb") as file:
                sha = hashlib.sha256()
                while block := file.read(4 << 20):
                    if cancelled():
                        raise DownloadCancelled()
                    sha.update(block)
                if sha.hexdigest() != digest:
                    raise ValueError("SHA-256 mismatch")
                if pack != "weights":
                    file.seek(0)
                    unpack(file, target)
