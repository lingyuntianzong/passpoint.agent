"""Rebuild the portable ZIP using an audited PassPoint runtime seed."""

import argparse
from hashlib import file_digest
from pathlib import Path, PurePosixPath
import re
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


SOURCE = Path(__file__).resolve().parents[2]
PACKAGING = Path(__file__).resolve().parent
APP_FILES = (
    "astrometric/__init__.py",
    "astrometric/a_lite_core.py",
    "passpoint/__init__.py",
    "passpoint/__main__.py",
    "passpoint/agent_loop.py",
    "passpoint/config.py",
    "passpoint/db.py",
    "passpoint/file_ingest.py",
    "passpoint/memory.py",
    "passpoint/planner.py",
    "passpoint/server.py",
    "passpoint/tools.py",
    "passpoint/web/app.js",
    "passpoint/web/index.html",
    "passpoint/web/styles.css",
    "passpoint/web_research.py",
)


def write_member(archive, root, path, data):
    info = ZipInfo(f"{root}/{path}", (2026, 12, 15, 0, 0, 0))
    info.compress_type = ZIP_DEFLATED
    archive.writestr(info, data)


def build(seed, output, version, verified_seed_sha):
    with seed.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != verified_seed_sha.lower():
            raise ValueError("Runtime seed SHA-256 does not match")
    root = f"PassPoint.agent-{version}-Windows-x64"
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(seed) as reference, ZipFile(output, "w") as archive:
        seen = set()
        for info in sorted(reference.infolist(), key=lambda item: item.filename):
            parts = PurePosixPath(info.filename.replace("\\", "/")).parts
            if len(parts) < 3 or parts[1] not in {"runtime", "deps"} or info.is_dir():
                continue
            if any(part in {".", ".."} or ":" in part for part in parts[1:]):
                raise ValueError("Invalid runtime member path")
            path = "/".join(parts[1:])
            canonical = path.casefold()
            if canonical in seen:
                raise ValueError(f"Duplicate runtime member: {path}")
            seen.add(canonical)
            write_member(archive, root, path, reference.read(info))
        for required in ("runtime/python.exe", "runtime/python313._pth", "runtime/license.txt"):
            if required not in seen:
                raise ValueError(f"Missing runtime component: {required}")
        for name in APP_FILES:
            write_member(archive, root, f"app/{name}", (SOURCE / name).read_bytes())
        for name, source in {
            "Start-PassPoint.cmd": PACKAGING / "Start-PassPoint.cmd",
            "app/launch_desktop.py": PACKAGING / "launch_desktop.py",
            "README.md": SOURCE / "README.md",
            "README.en.md": SOURCE / "README.en.md",
            "RELEASE_NOTES.md": SOURCE / "RELEASE_NOTES.md",
            "THIRD_PARTY.md": SOURCE / "THIRD_PARTY.md",
            "LICENSE": SOURCE / "LICENSE",
            "NOTICE": SOURCE / "NOTICE",
            "AGENTS.md": SOURCE / "AGENTS.md",
            "skills/passpoint/SKILL.md": SOURCE / "skills/passpoint/SKILL.md",
            "scripts/install-windows.ps1": SOURCE / "scripts/install-windows.ps1",
            "docs/workbench.png": SOURCE / "docs/workbench.png",
            "docs/banner.svg": SOURCE / "docs/banner.svg",
            "docs/lingyuntianzong.png": SOURCE / "docs/lingyuntianzong.png",
            "docs/onboarding.png": SOURCE / "docs/onboarding.png",
        }.items():
            write_member(archive, root, name, source.read_bytes())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=Path, required=True)
    parser.add_argument("--seed-sha256", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?", args.version):
        parser.error("--version must be a version tag, such as v2.3.2-beta.1")
    build(args.seed, args.output, args.version, args.seed_sha256)
