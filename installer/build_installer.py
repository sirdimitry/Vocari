"""Build the isolated Windows preview installer locally."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
INSTALLER_DIR = Path(__file__).resolve().parent

ISCC_CANDIDATES = [
    Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
    Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
    Path.home() / "AppData" / "Local" / "Programs" / "Inno Setup 6" / "ISCC.exe",
]


def find_iscc() -> Path:
    for candidate in ISCC_CANDIDATES:
        if candidate.exists():
            return candidate
    raise SystemExit(
        "ISCC.exe (Inno Setup compiler) not found. Install Inno Setup 6 "
        "(https://jrsoftware.org/isinfo.php or `winget install JRSoftware.InnoSetup`)."
    )


def read_version() -> str:
    text = (PROJECT_ROOT / "vocari" / "__version__.py").read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.startswith("__version__"):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit("Could not read __version__ from vocari/__version__.py")


def main() -> None:
    publish = "--publish" in sys.argv
    if publish:
        raise SystemExit("Preview builds are local only")

    dist_dir = PROJECT_ROOT / "dist" / "Vocari"
    if not (dist_dir / "Vocari.exe").exists():
        raise SystemExit(
            f"{dist_dir}\\Vocari.exe not found — build the .exe first "
            "(see README \"Сборка .exe\": pyinstaller vocari.spec)."
        )
    if not (INSTALLER_DIR / "vc_redist.x64.exe").exists():
        raise SystemExit("Missing installer/vc_redist.x64.exe")
    for item in dist_dir.rglob("*"):
        if (item.name.lower() in {"logs", "runtime_deps", "silero_cache", ".config.key", ".last-update-notice"}
                or item.name.lower().startswith(("config.json", ".config.json"))
                or item.suffix.lower() in {".gguf", ".log", ".pt", ".onnx"}):
            raise SystemExit("Rebuild from a clean distribution before packaging.")

    version = read_version()
    iscc = find_iscc()
    print(f"Version: {version}")
    subprocess.run(
        [str(iscc), f"/DMyAppVersion={version}", str(INSTALLER_DIR / "vocari.iss")],
        check=True,
        cwd=INSTALLER_DIR,
    )

if __name__ == "__main__":
    main()
