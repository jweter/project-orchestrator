"""Offline Windows lab provisioning. No host installation or guest start."""
from __future__ import annotations
import argparse
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

NAME = "Iron God Lab"
MIN_FREE = 120 * 1024**3
ROOT = Path(__file__).resolve().parents[1]


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def run(*args):
    return subprocess.check_output(args, text=True, timeout=180).strip()


def plan(folder, iso):
    disk = folder / NAME / "lab.vdi"
    return [
        ["createvm", "--name", NAME, "--ostype", "Windows11_64", "--basefolder", str(folder), "--register"],
        ["modifyvm", NAME, "--memory", "6144", "--cpus", "4", "--firmware", "efi",
         "--tpm-type", "2.0", "--nic1", "none", "--nic2", "none", "--nic3", "none",
         "--nic4", "none", "--clipboard-mode", "disabled", "--drag-and-drop", "disabled", "--clipboard-file-transfers", "disabled",
         "--usb-ohci", "off", "--usb-ehci", "off", "--usb-xhci", "off", "--audio-enabled", "off", "--boot1", "dvd", "--boot2", "disk", "--boot3", "none", "--boot4", "none"],
        ["createmedium", "disk", "--filename", str(disk), "--size", "102400",
         "--format", "VDI", "--variant", "Standard"],
        ["storagectl", NAME, "--name", "SATA", "--add", "sata", "--controller", "IntelAhci"],
        ["storageattach", NAME, "--storagectl", "SATA", "--port", "0", "--device", "0",
         "--type", "hdd", "--medium", str(disk)],
        ["storageattach", NAME, "--storagectl", "SATA", "--port", "1", "--device", "0",
         "--type", "dvddrive", "--medium", str(iso)],
    ]


def provision(folder, iso, expected, vbox):
    folder, iso, vbox = (p.resolve(strict=True) for p in (folder, iso, vbox))
    if not folder.is_dir() or not iso.is_file() or iso.suffix.lower() != ".iso":
        raise ValueError("LAB_STORAGE_OR_ISO_INVALID")
    if shutil.disk_usage(folder).free < MIN_FREE:
        raise ValueError("LAB_REQUIRES_120_GIB_FREE_ON_DESTINATION")
    if not re.fullmatch(r"[0-9a-f]{64}", expected) or digest(iso) != expected:
        raise ValueError("LAB_ISO_HASH_MISMATCH")
    if vbox.name.casefold() != "vboxmanage.exe" or not vbox.is_file():
        raise ValueError("LAB_VBOXMANAGE_INVALID")
    if not re.match(r"^7\.2\.", run(str(vbox), "--version")):
        raise ValueError("LAB_REQUIRES_VIRTUALBOX_7_2")
    if (folder / NAME).exists() or any(line.startswith(f'"{NAME}" ')
                                      for line in run(str(vbox), "list", "vms").splitlines()):
        raise ValueError("LAB_ALREADY_EXISTS_INSPECT_MANUALLY")
    for cmd in plan(folder, iso):
        run(str(vbox), *cmd)
    fields = dict(line.split("=", 1) for line in
                  run(str(vbox), "showvminfo", NAME, "--machinereadable").splitlines() if "=" in line)
    if (fields.get("VMState") != '"poweroff"' or fields.get("memory") != "6144"
            or fields.get("cpus") != "4"
            or any(fields.get(f"nic{i}") != '"none"' for i in range(1, 5))
            or any(k.startswith("SharedFolderName") for k in fields)):
        raise ValueError("LAB_CREATED_BUT_ISOLATION_UNVERIFIED_DO_NOT_START")
    return {"status": "VM_CREATED_POWERED_OFF", "guest_installed": False,
            "engine_installed": False, "network_enabled": False}


def export_source(repo, revision, destination):
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("LAB_EXACT_COMMIT_REQUIRED")
    if destination.exists() or destination.suffix != ".zip":
        raise ValueError("LAB_NEW_ZIP_DESTINATION_REQUIRED")
    if run("git", "-C", str(repo), "rev-parse", revision+"^{commit}") != revision:
        raise ValueError("LAB_REVISION_UNVERIFIED")
    subprocess.run(["git", "-C", str(repo), "archive", "--format=zip",
                    "--output="+str(destination.resolve()), revision], check=True, timeout=180)
    return {"status": "SOURCE_EXPORTED_NOT_INSTALLED", "revision": revision,
            "archive": str(destination), "sha256": digest(destination)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for mode in ("plan", "create"):
        cmd = sub.add_parser(mode)
        cmd.add_argument("--folder", type=Path, required=True)
        cmd.add_argument("--iso", type=Path, required=True)
        if mode == "create":
            cmd.add_argument("--iso-sha256", required=True)
            cmd.add_argument("--vbox", type=Path, required=True)
    export = sub.add_parser("export")
    export.add_argument("--revision", required=True)
    export.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "plan":
            result = {"status": "PLAN_ONLY", "commands": plan(args.folder.resolve(), args.iso.resolve()),
                      "minimum_free_gib": MIN_FREE // 1024**3, "starts_vm": False}
        elif args.command == "create":
            result = provision(args.folder, args.iso, args.iso_sha256, args.vbox)
        else:
            result = export_source(ROOT, args.revision, args.output)
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"LAB_REFUSED: {exc}\n")


if __name__ == "__main__":
    main()
