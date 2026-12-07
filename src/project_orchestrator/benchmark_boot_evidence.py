"""Conservative, read-only full-boot evidence for a lost local inference.

No service or process is stopped. The Windows kernel boot environment query
is an internal API and may be unsupported; missing evidence blocks recovery.
Corroborate it with the same machine, newest Kernel-Boot event and WMI boot
time rather than treating a changed GUID or wall clock alone as proof.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import math
import os
import re
import subprocess
import time
import uuid
from pathlib import Path


def valid(snapshot: object) -> bool:
    if not isinstance(snapshot, dict):
        return False
    return (
        set(snapshot) == {"machine", "boot_id", "event_id", "boot_type", "boot_at", "observed_at"}
        and isinstance(snapshot["machine"], str)
        and re.fullmatch(r"[0-9a-f]{64}", snapshot["machine"]) is not None
        and isinstance(snapshot["boot_id"], str)
        and re.fullmatch(r"[0-9a-f]{32}", snapshot["boot_id"]) is not None
        and snapshot["boot_id"] != "0" * 32
        and type(snapshot["event_id"]) is int and snapshot["event_id"] > 0
        and type(snapshot["boot_type"]) is int and snapshot["boot_type"] in {0, 1, 2}
        and all(type(snapshot[k]) in {int, float} and math.isfinite(snapshot[k]) and snapshot[k] > 0
                for k in ("boot_at", "observed_at"))
        and snapshot["boot_at"] <= snapshot["observed_at"]
    )


def proves_new_full_boot(prior: object, current: object, dispatch_at: object) -> bool:
    if not valid(prior) or not valid(current):
        return False
    return (
        type(dispatch_at) in {int, float} and math.isfinite(dispatch_at)
        and prior["observed_at"] <= dispatch_at
        and current["machine"] == prior["machine"]
        and current["boot_id"] != prior["boot_id"]
        and current["event_id"] > prior["event_id"]
        and current["boot_type"] == 0
        and current["boot_at"] > dispatch_at
        and current["observed_at"] >= current["boot_at"]
    )


def _kernel_boot_id() -> str:
    # SYSTEM_BOOT_ENVIRONMENT_INFORMATION (class 90, 32 bytes on modern
    # Windows). Microsoft warns that NtQuerySystemInformation may change.
    buffer = ctypes.create_string_buffer(32)
    returned = ctypes.c_ulong()
    query = ctypes.WinDLL("ntdll").NtQuerySystemInformation
    query.argtypes = [ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
    query.restype = ctypes.c_long
    if query(90, buffer, len(buffer), ctypes.byref(returned)) != 0 or returned.value != len(buffer):
        raise RuntimeError("BENCHMARK_KERNEL_BOOT_ID_UNAVAILABLE")
    ident = uuid.UUID(bytes_le=buffer.raw[:16])
    if not ident.int:
        raise RuntimeError("BENCHMARK_KERNEL_BOOT_ID_UNAVAILABLE")
    return ident.hex


def snapshot() -> dict:
    if os.name != "nt":
        raise RuntimeError("BENCHMARK_BOOT_PROBE_UNSUPPORTED")
    import winreg

    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography",
                        0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
        machine, _ = winreg.QueryValueEx(key, "MachineGuid")
    machine = hashlib.sha256(uuid.UUID(machine).bytes).hexdigest()
    boot_id = _kernel_boot_id()
    # The event and CIM query are intentionally read-only. No interpolated
    # arguments and no profile scripts. Use the Windows system executable.
    command = r"""
$ErrorActionPreference='Stop'
$e=Get-WinEvent -FilterHashtable @{LogName='System';ProviderName='Microsoft-Windows-Kernel-Boot';Id=27} -MaxEvents 1
$x=[xml]$e.ToXml()
$t=@($x.Event.EventData.Data | Where-Object {$_.Name -eq 'BootType'})
if($t.Count -ne 1){throw 'Unknown boot event'}
$os=Get-CimInstance Win32_OperatingSystem
$epoch=[DateTimeOffset]::FromUnixTimeSeconds(0)
@{event_id=[long]$e.RecordId;boot_type=[int]$t[0].'#text';
 event_at=([DateTimeOffset]$e.TimeCreated-$epoch).TotalSeconds;
 boot_at=([DateTimeOffset]$os.LastBootUpTime-$epoch).TotalSeconds}|ConvertTo-Json -Compress
"""
    exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-Command", command],
                            capture_output=True, text=True, timeout=15, check=True)
    data = json.loads(result.stdout)
    if (not isinstance(data, dict)
            or type(data.get("event_at")) not in {int, float}
            or type(data.get("boot_at")) not in {int, float}
            or not math.isfinite(data["event_at"]) or not math.isfinite(data["boot_at"])
            or abs(data["event_at"] - data["boot_at"]) > 120
            or _kernel_boot_id() != boot_id):
        raise RuntimeError("BENCHMARK_BOOT_EVENT_NOT_CORROBORATED")
    record = {"machine": machine, "boot_id": boot_id, "event_id": data["event_id"],
              "boot_type": data["boot_type"], "boot_at": data["boot_at"], "observed_at": time.time()}
    if not valid(record):
        raise RuntimeError("BENCHMARK_BOOT_EVIDENCE_INVALID")
    return record

def native_ollama_listener() -> tuple[int, str]:
    """Bind the proof to the installed native loopback server, not a proxy."""
    if os.name != "nt":
        raise RuntimeError("BENCHMARK_NATIVE_LISTENER_UNSUPPORTED")
    command = r"""
$ErrorActionPreference='Stop'
$c=@(Get-NetTCPConnection -State Listen -LocalPort 11434)
if($c.Count -ne 1 -or $c[0].LocalAddress -ne '127.0.0.1'){throw 'Unverified loopback listener'}
$p=Get-Process -Id $c[0].OwningProcess -ErrorAction Stop
$expected=[System.IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'Programs/Ollama/ollama.exe'))
if($p.Path -ne $expected){throw 'Unverified native Ollama path'}
@{pid=[int]$p.Id;started=$p.StartTime.ToUniversalTime().Ticks.ToString()}|ConvertTo-Json -Compress
"""
    exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-Command", command],
                            capture_output=True, text=True, timeout=15, check=True)
    data = json.loads(result.stdout)
    if (not isinstance(data, dict) or type(data.get("pid")) is not int or data["pid"] <= 0
            or not isinstance(data.get("started"), str) or not re.fullmatch(r"[0-9]+", data["started"])):
        raise RuntimeError("BENCHMARK_NATIVE_LISTENER_UNVERIFIED")
    return data["pid"], data["started"]
