"""Install and smoke-test reviewed Iron God source inside an offline Windows lab.

The guest must already have Python 3.12+, Git, and hash-locked offline wheels.
Never installs a production supervisor, authorizes work, or starts inference.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def guest_check():
    if sys.platform != "win32":
        raise ValueError("LAB_WINDOWS_GUEST_REQUIRED")
    command = (
        "$ErrorActionPreference='Stop'; "
        "$c=Get-CimInstance Win32_ComputerSystem; "
        "$a=@(Get-NetAdapter -IncludeHidden | Where-Object Status -eq Up); "
        "[pscustomobject]@{model=$c.Model;active_adapters=$a.Count}|ConvertTo-Json -Compress"
    )
    observed = json.loads(subprocess.check_output(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
        text=True, timeout=30))
    if observed.get("model") != "VirtualBox" or observed.get("active_adapters") != 0:
        raise ValueError("LAB_OFFLINE_VIRTUALBOX_GUEST_REQUIRED")


def checked_extract(archive, dest):
    with zipfile.ZipFile(archive) as z:
        for entry in z.infolist():
            name = entry.filename
            parts = name.rstrip("/").split("/")
            if (not name or "\\" in name or any(p in {"", ".", ".."} or ":" in p for p in parts)
                    or (entry.external_attr >> 16) & 0o170000 == 0o120000):
                raise ValueError("LAB_ARCHIVE_UNSAFE_PATH")
        z.extractall(dest)


def install(source, source_hash, wheelhouse, requirements, requirements_hash, dest):
    guest_check()
    if sys.version_info < (3, 12):
        raise ValueError("LAB_PYTHON_312_REQUIRED")
    if dest.exists():
        raise ValueError("LAB_NEW_DESTINATION_REQUIRED")
    if (not re.fullmatch(r"[0-9a-f]{64}", source_hash) or digest(source) != source_hash
            or not re.fullmatch(r"[0-9a-f]{64}", requirements_hash)
            or digest(requirements) != requirements_hash or not wheelhouse.is_dir()):
        raise ValueError("LAB_INPUT_DIGEST_OR_WHEELHOUSE_INVALID")
    dest.mkdir(parents=True)
    tree = dest / "source"
    checked_extract(source, tree)
    env = os.environ.copy()
    for name in tuple(env):
        if name.startswith(("PIP_", "PYTHON", "GIT_", "GH_", "GITHUB_", "OLLAMA_", "OPENAI_", "ANTHROPIC_")):
            env.pop(name)
    env["PIP_CONFIG_FILE"] = os.devnull
    env["PIP_NO_INDEX"] = "1"
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    temp = dest / "temp"
    temp.mkdir()
    env["TEMP"] = env["TMP"] = str(temp)
    def execute(args, *, cwd=tree):
        subprocess.run(args, cwd=cwd, env=env, check=True, timeout=900)
    execute([sys.executable, "-m", "venv", str(dest / "venv")])
    python = str(dest / "venv" / "Scripts" / "python.exe")
    execute([python, "-m", "pip", "install", "--no-index", "--only-binary=:all:",
             "--find-links", str(wheelhouse), "--require-hashes", "-r", str(requirements)])
    execute([python, "-m", "pip", "install", "--no-index", "--no-deps", "--no-build-isolation", "."])
    execute([python, "-m", "pip", "check"])
    env["PYTHONPATH"] = str(tree / "src") + os.pathsep + str(tree)
    execute([python, "-m", "pytest", "-q", "tests/test_iron_god_lab.py",
             "tests/test_iron_god_product_lane.py", "-k", "lab or mve",
             "--basetemp", str(temp / "smoke")])
    receipt = {"status": "GUEST_SMOKE_TEST_PASSED", "source_sha256": source_hash,
               "requirements_sha256": requirements_hash, "production_supervisor_started": False,
               "full_suite_passed": False, "actual_delivery_verified": False}
    (dest / "smoke-receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return receipt


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for flag in ("source", "wheelhouse", "requirements", "dest"):
        p.add_argument("--"+flag, type=Path, required=True)
    p.add_argument("--source-sha256", required=True)
    p.add_argument("--requirements-sha256", required=True)
    a = p.parse_args()
    try:
        print(json.dumps(install(a.source.resolve(strict=True), a.source_sha256,
                                 a.wheelhouse.resolve(strict=True), a.requirements.resolve(strict=True),
                                 a.requirements_sha256, a.dest.resolve()), indent=2))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        p.exit(1, f"LAB_GUEST_REFUSED: {exc}\n")


if __name__ == "__main__":
    main()
