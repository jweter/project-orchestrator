"""Cancellable local-model client and the safety gates that decide when a local model may run on a shared desktop.

Why this exists: stopping the *calling* thread does not stop inference. Ollama keeps generating until the client
connection goes away, and a ``keep_alive: 0`` request cannot unload a model that has an active request. So a memory or
memory guard has to (1) close the in-flight connection, which makes the server cancel the generation, (2) prove the
runner went idle, and only then (3) unload the model to hand its memory back.

* ``OllamaClient.generate`` runs the request on a worker thread and polls ``should_abort``; on a reason it shuts the socket
  down, so the server sees the disconnect, and raises ``ModelCancelled``.
* ``Gate`` decides on *resource contention only*: a model is admitted when enough memory is available beside a reserve
  for Windows and the desktop, and a run is aborted (continuously, during the run) when memory pressure is sustained.
  Whether the owner is at the keyboard is deliberately not a condition: Iron God develops continuously while Take the
  Wheel is active, and Give Me Control (not an inactivity timer) is what hands the machine back.
* All system probes are injectable, so the logic is tested without a model, a GPU or a desktop.
"""

from __future__ import annotations

import contextlib
import ctypes
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator


class ModelCancelled(OSError):
    """The run was aborted by a guard; the message names the reason."""


def available_gib() -> float:
    """Physical memory available to a new process (free plus reclaimable cache), in GiB."""

    class Status(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong), ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]

    status = Status()
    status.dwLength = ctypes.sizeof(Status)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))  # type: ignore[attr-defined]
    return float(status.ullAvailPhys) / 1024**3


@dataclass
class Gate:
    """When may a model of ``model_gib`` run, and when must a running one stop?  Memory only; never user activity.

    Admission needs available memory of at least ``model_gib + reserve_gib``. During a run, ``abort_reason`` reports
    sustained pressure (``patience`` consecutive readings under ``abort_below_gib``).
    """

    model_gib: float
    reserve_gib: float = 2.0
    abort_below_gib: float = 0.6
    patience: int = 2
    available: Callable[[], float] = available_gib
    # Owner decision 2026-11-08: the primary builder is never refused for want of comfortable memory. ``required_gib`` is the
    # comfortable level (what Dev Mode works toward); ``start_gib`` is the least that lets the model load at all.
    start_gib: float | None = None
    pressure_file: Path | None = None  # set by the door: where a memory-pressure cancel is stamped

    def __post_init__(self) -> None:
        self._low = 0
        self.lowest = self.last_free = self.available()

    @property
    def required_gib(self) -> float:
        return self.model_gib + self.reserve_gib

    def admit(self) -> tuple[bool, str]:
        free = self.last_free = self.available()
        self.lowest = min(self.lowest, free)
        floor = self.required_gib if self.start_gib is None else self.start_gib
        if free < floor:
            return False, f"MEMORY: {free:.1f} GiB available < {floor:.1f} GiB required"
        return True, "ADMITTED"

    def abort_reason(self) -> str | None:
        free = self.last_free = self.available()
        self.lowest = min(self.lowest, free)
        self._low = self._low + 1 if free < self.abort_below_gib else 0
        if self._low >= self.patience:
            reason = f"MEMORY_PRESSURE: available stayed under {self.abort_below_gib} GiB (lowest {self.lowest:.2f} GiB)"
            note_pressure(reason, self.pressure_file)
            return reason
        return None


def configured_endpoint() -> tuple[str, int]:
    """The Ollama server every other component uses: ``OLLAMA_API_BASE`` (default 127.0.0.1:11434)."""
    parsed = urllib.parse.urlparse(os.environ.get("OLLAMA_API_BASE") or "http://127.0.0.1:11434")
    return parsed.hostname or "127.0.0.1", parsed.port or 11434


THREAD_ENV = "IRON_GOD_OLLAMA_NUM_THREAD"


def inference_threads(cores: int | None = None, env: dict[str, str] | None = None) -> int:
    """CPU threads one generation may use: half the logical cores unless ``IRON_GOD_OLLAMA_NUM_THREAD`` says otherwise.

    Owner 2026-11-10: the laptop froze three times in a day while a 7B ran on every core. A free-running llama-server
    leaves nothing for the UI, the antivirus or the watchdog, so a generation is capped (never below one thread).
    """
    total = max(1, cores if cores is not None else (os.cpu_count() or 2))
    raw = (env if env is not None else os.environ).get(THREAD_ENV, "").strip()
    if raw.isdigit() and int(raw) >= 1:
        return min(int(raw), total)
    return max(1, total // 2)


class OllamaClient:
    def __init__(self, host: str | None = None, port: int | None = None) -> None:
        default_host, default_port = configured_endpoint()
        self.host, self.port = host or default_host, port or default_port

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 30.0) -> dict[str, Any]:
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            conn.request(method, path, json.dumps(body) if body is not None else None, {"Content-Type": "application/json"})
            return self._decode_response(conn.getresponse(), path)
        finally:
            conn.close()

    @staticmethod
    def _decode_response(response: http.client.HTTPResponse, path: str) -> dict[str, Any]:
        # An HTTP error, proxy page or malformed reply is not evidence of
        # an idle model server. In particular, /api/ps must fail closed.
        raw = response.read()
        if not 200 <= response.status < 300:
            raise OSError(f"OLLAMA_HTTP_ERROR: {path} HTTP {response.status}")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeError) as exc:
            raise OSError(f"OLLAMA_INVALID_JSON: {path}") from exc
        if not isinstance(payload, dict):
            raise OSError(f"OLLAMA_INVALID_RESPONSE: {path}")
        if payload.get("error"):
            raise OSError("OLLAMA_ERROR: " + str(payload["error"])[:300])
        return payload

    def generate(self, model: str, prompt: str, *, num_ctx: int, num_predict: int, keep_alive: str | int, timeout: float,
                 should_abort: Callable[[], str | None] | None = None, poll_s: float = 1.0,
                 temperature: float = 0.0, json_mode: bool = False) -> dict[str, Any]:
        """One non-streaming generation that a guard can cancel: the connection is shut down, the server cancels."""
        payload: dict[str, Any] = {"model": model, "prompt": prompt, "stream": False, "keep_alive": keep_alive,
                                   "options": {"temperature": temperature, "num_ctx": num_ctx, "num_predict": num_predict,
                                               "num_thread": inference_threads()}}
        if json_mode:
            payload["format"] = "json"
        if model.lower().startswith("qwen3"):
            payload["think"] = False  # a thinking model otherwise spends the CPU budget on hidden reasoning tokens
        body = json.dumps(payload)
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        outcome: dict[str, Any] = {}

        def call() -> None:
            try:
                conn.request("POST", "/api/generate", body, {"Content-Type": "application/json"})
                reply = self._decode_response(conn.getresponse(), "/api/generate")
                if not isinstance(reply.get("response"), str):
                    raise OSError("OLLAMA_INVALID_RESPONSE: /api/generate missing response text")
                outcome["reply"] = reply
            except Exception as exc:  # noqa: BLE001 - handed back to the caller as a model failure
                outcome["error"] = exc
            finally:
                conn.close()

        worker = threading.Thread(target=call, daemon=True)
        worker.start()
        while worker.is_alive():
            worker.join(poll_s)
            reason = should_abort() if (should_abort and worker.is_alive()) else None
            if reason:
                self.cancel(conn)
                worker.join(10.0)
                raise ModelCancelled(reason)
        if "error" in outcome:
            raise outcome["error"]
        return dict(outcome["reply"])

    @staticmethod
    def cancel(conn: http.client.HTTPConnection) -> None:
        sock = conn.sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        conn.close()

    def loaded(self) -> list[str]:
        models = self._request("GET", "/api/ps").get("models")
        if not isinstance(models, list) or any(
            not isinstance(model, dict) or not isinstance(model.get("name"), str) or not model["name"].strip()
            for model in models
        ):
            raise OSError("OLLAMA_INVALID_RESPONSE: /api/ps missing valid models list")
        return [model["name"] for model in models]

    def unload(self, model: str, *, wait_s: float = 30.0, poll_s: float = 0.5) -> bool:
        """Ask the server to drop the model and confirm it is gone; True once it no longer appears as loaded."""
        try:
            self._request("POST", "/api/generate", {"model": model, "keep_alive": 0}, timeout=30.0)
        except OSError:
            pass
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            try:
                if model not in self.loaded():
                    return True
            except OSError:
                return False
            time.sleep(poll_s)
        return False


INFERENCE_PROCESSES = ("llama-server", "llama_server", "ollama_llama_server", "ollama*")


def inference_cpu_seconds() -> float:
    """Total processor time used so far by the processes that run inference.

    Measured on Azathoth (2026-11-06): Ollama's generation runs in a separate ``llama-server`` process (about ten cores busy,
    ~1 GB for a 1.5B model); the ``ollama`` processes themselves stay flat. Watching only ``ollama*`` proves nothing.
    """
    names = ",".join(f"'{name}'" for name in INFERENCE_PROCESSES)
    script = f"(Get-Process -Name {names} -ErrorAction SilentlyContinue | Measure-Object -Property CPU -Sum).Sum"
    done = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, check=False, timeout=30)
    try:
        return float(done.stdout.strip() or 0.0)
    except ValueError:
        return 0.0


# --- the one shared door every local author goes through -----------------------------------------------------------------
# A run that never got memory, or was cancelled because memory ran out, is a WAIT, never a failed attempt (owner
# 2026-11-08: the laptop's memory is not the slice's or the model's fault). Every author and the backlog use this test.
MEMORY_WAIT_MARKERS = ("ModelNotAdmitted", "MEMORY_PRESSURE", "WAITING_FOR_MEMORY", "MODEL_SLOT_BUSY", "MEMORY: ")
# After a real memory-pressure cancel the 7B is started only at its comfortable level for this long, so a busy laptop
# never sees a load-cancel-load loop; meanwhile the lane reports a memory wait and the standing Dev Mode rule frees memory.
PRESSURE_COOLDOWN_S = 30 * 60


def is_memory_wait(text: Any) -> bool:
    return any(marker in str(text or "") for marker in MEMORY_WAIT_MARKERS)


def pressure_file(directory: Path | None = None) -> Path:
    return (directory or slot_dir()).parent / "memory-pressure.json"


def note_pressure(reason: str, path: Path | None) -> None:
    """Stamp a memory-pressure cancel (best effort; only the door passes a path)."""
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"at": time.time(), "reason": reason[:300]}), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def recent_pressure(directory: Path | None = None, *, now: float | None = None) -> bool:
    """True within PRESSURE_COOLDOWN_S of the last memory-pressure cancel."""
    try:
        at = float(json.loads(pressure_file(directory).read_text(encoding="utf-8"))["at"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return 0 <= (time.time() if now is None else now) - at < PRESSURE_COOLDOWN_S


PRIMARY_START_GIB = 1.0  # the least free memory at which the 7B is started; below the 0.6 GiB cancel floor it could not run
ADMISSION_WAIT_S = 600.0  # how long a worker waits for memory before reporting WAITING_FOR_MEMORY (no attempt spent)
BUILDER_MODEL = "qwen2.5-coder:7b"  # Iron God's primary builder (owner decision 2026-11-07; level 3 on the engine ladder)
# model name fragment -> (resident GiB, reserve GiB left for Windows and the desktop). Resident sizes are the peak Ollama
# memory MEASURED on Azathoth by scripts/iron_god_model_bench.py (2026-11-07) with a 6144-token context; the 0.8b and 9b
# rows are still ESTIMATES from published download sizes. The 7b row is the MEASURED cost of loading it on Azathoth
# (scripts: ctx_probe 2026-11-08, 4.7 GiB drop in available memory at a 6144 context; 3.9 at 2048) plus only the 0.6 GiB
# cancel floor: owner decision 2026-11-08 to remove the padded 7.3 GiB threshold. Sustained pressure still cancels the run.
PROFILES: dict[str, tuple[float, float]] = {
    "0.8b": (1.3, 1.0), "1.5b": (1.4, 1.0), "2b": (3.3, 1.2), "3b": (2.4, 1.5),
    "4b": (4.6, 1.5), "7b": (4.7, 0.6), "9b": (7.8, 2.0),
}


def default_ollama_model() -> str:
    """The builder model name as Aider spells it (``ollama/<name>``); ``EXPONENTIAL_BUILDER_MODEL`` overrides it."""
    return os.environ.get("EXPONENTIAL_BUILDER_MODEL") or f"ollama/{BUILDER_MODEL}"


def _record(kind: str, model: str, admitted: bool, why: str, gate: "Gate | None") -> None:
    """Report an admission decision to the dashboard's execution view; never allowed to affect the decision itself."""
    try:
        from . import iron_god_execution_status as status

        status.record_decision(kind, model, admitted, why, available_gib=None if gate is None else gate.last_free,
                               required_gib=None if gate is None else gate.required_gib)
    except Exception:  # noqa: BLE001 - reporting is best effort
        pass


class ModelNotAdmitted(RuntimeError):
    """The memory gate did not admit the model in time; callers report WAITING, never force a load."""


def bare_name(model: str | None) -> str:
    return (model or BUILDER_MODEL).split("/", 1)[-1]


_SIZE = re.compile(r"(?<![0-9.])(\d+(?:\.\d+)?)b(?![a-z0-9])")


def gate_for(model: str, **probes: Any) -> Gate:
    """The profile for an exactly parsed size token (1.5b, 3b, 7b). Anything else, including 13b, gets the strictest."""
    match = _SIZE.search(bare_name(model).lower())
    key = f"{float(match.group(1)):g}b" if match else ""
    gib, reserve = PROFILES.get(key, PROFILES["7b"])
    if key == "7b":
        probes.setdefault("start_gib", PRIMARY_START_GIB)  # an UNPARSED name keeps the strict comfortable requirement
    return Gate(model_gib=gib, reserve_gib=reserve, **probes)


def choose_model(requested: str | None, **probes: Any) -> tuple[str, Gate]:
    """The requested model (the primary builder by default) and its memory gate. Never a silent downgrade: a task is
    only ever run by a model it was routed to, so if memory does not admit it the caller waits (see per-model routing
    in ``iron_god_model_routing``, which picks a smaller model only for work that model has demonstrated it can do)."""
    wanted = bare_name(requested)
    return wanted, gate_for(wanted, **probes)


def slot_dir() -> Path:
    """The machine-wide single model slot, shared with the Aider builder so two models are never loaded together."""
    default = Path.home() / ".exponential-engine" / "locks" / "ollama-aider"
    return Path(os.environ.get("EXPONENTIAL_OLLAMA_LOCK_DIR", str(default)))


@contextlib.contextmanager
def model_slot(wait_s: float, *, directory: Path | None = None, alive: Callable[[int], bool] | None = None,
               poll_s: float = 2.0, should_abort: Callable[[], str | None] | None = None) -> Iterator[Path]:
    """Exclusive ownership of the single model slot (mkdir lock with dead-owner recovery); ModelNotAdmitted on timeout."""
    from .iron_god_owner_control import process_start_fingerprint

    lock = directory or slot_dir()
    is_alive = alive or (lambda pid: process_start_fingerprint(pid) is not None)
    lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait_s
    while True:
        if should_abort and (reason := should_abort()):
            raise ModelCancelled(reason)
        try:
            lock.mkdir()
            (lock / "owner").write_text(f"{os.getpid()}\n{time.time()}\n", encoding="utf-8")
            break
        except FileExistsError:
            try:
                if not is_alive(int((lock / "owner").read_text(encoding="utf-8").splitlines()[0])):
                    shutil.rmtree(lock, ignore_errors=True)
                    continue
            except (OSError, ValueError, IndexError):
                with contextlib.suppress(OSError):
                    if time.time() - lock.stat().st_mtime > 5:  # unreadable owner record past the publication grace
                        shutil.rmtree(lock, ignore_errors=True)
                        continue
            if time.monotonic() >= deadline:
                raise ModelNotAdmitted("MODEL_SLOT_BUSY: another local model run holds the single slot") from None
            time.sleep(poll_s)
    try:
        if should_abort and (reason := should_abort()):
            raise ModelCancelled(reason)
        yield lock
    finally:
        shutil.rmtree(lock, ignore_errors=True)


@contextlib.contextmanager
def _slot_reported(wait_s: float, directory: Path | None, poll_s: float, model: str | None,
                   should_abort: Callable[[], str | None] | None = None) -> Iterator[Path]:
    """``model_slot`` that reports a busy slot to the execution view before raising."""
    try:
        with model_slot(wait_s, directory=directory, poll_s=poll_s, should_abort=should_abort) as slot:
            yield slot
    except ModelNotAdmitted as exc:
        if "SLOT_BUSY" in str(exc):
            _record("SLOT_BUSY", bare_name(model), False, str(exc), None)
        raise


def installed_ollama() -> Path | None:
    """Only the already installed Windows executable, never a download or PATH fallback."""
    local = os.environ.get("LOCALAPPDATA")
    if os.name != "nt" or not local:
        return None
    executable = Path(local) / "Programs" / "Ollama" / "ollama.exe"
    return executable if executable.is_file() else None


def require_installed_model(client: OllamaClient, model: str) -> None:
    """Require an explicit inventory entry; never pull or substitute a model."""
    inventory = client._request("GET", "/api/tags", timeout=3.0)
    models = inventory.get("models")
    if not isinstance(models, list) or any(not isinstance(row, dict) for row in models):
        raise OSError("OLLAMA_INVALID_MODEL_INVENTORY")
    if not any(row.get("name") == model or row.get("model") == model for row in models):
        raise OSError("OLLAMA_REQUIRED_MODEL_UNAVAILABLE: " + model)


def recover_local_ollama(client: OllamaClient, model: str, check: Callable[[], None], *,
                         startup_timeout: float = 20.0) -> list[str]:
    """Called only after connection refusal, inside the existing model slot and memory gate.

    Start the existing local binary once. Do not install, update, pull, kill
    unrelated processes or change persistent configuration. A failed or
    revoked startup cleans up only the child we launched.
    """
    check()
    if (client.host, client.port) != ("127.0.0.1", 11434):
        raise ConnectionRefusedError("OLLAMA_RECOVERY_NONDEFAULT_ENDPOINT")
    executable = installed_ollama()
    if executable is None:
        raise ConnectionRefusedError("OLLAMA_RECOVERY_INSTALLED_BINARY_UNAVAILABLE")
    # Recheck after resolving the executable; another service may have recovered.
    try:
        loaded = client.loaded()
    except ConnectionRefusedError:
        pass
    else:
        require_installed_model(client, model)
        check()
        return loaded
    check()
    env = {**os.environ, "OLLAMA_HOST": "127.0.0.1:11434", "OLLAMA_NO_CLOUD": "1"}
    child = subprocess.Popen([str(executable), "serve"], cwd=executable.parent, env=env,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    deadline = time.monotonic() + startup_timeout
    try:
        while time.monotonic() < deadline:
            check()
            if child.poll() is not None:
                raise ConnectionRefusedError(f"OLLAMA_RECOVERY_CHILD_EXIT: {child.returncode}")
            try:
                require_installed_model(client, model)
                loaded = client.loaded()
            except ConnectionRefusedError:
                time.sleep(0.25)
                continue
            check()
            if child.poll() is not None:
                raise ConnectionRefusedError("OLLAMA_RECOVERY_CHILD_EXIT_AFTER_PROBE")
            # A healthy idle daemon is reused by future guarded calls. No
            # generation is started here; the caller rechecks authority.
            return loaded
        raise ConnectionRefusedError("OLLAMA_RECOVERY_STARTUP_TIMEOUT")
    except BaseException:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
        raise


def _current_admission(gate: Gate, directory: Path | None) -> tuple[bool, str]:
    """Honor a pressure event that appeared after the initial memory sample."""
    if recent_pressure(directory):
        gate.start_gib = None
    return gate.admit()


def _recheck_before_inference(name: str, gate: Gate, directory: Path | None) -> None:
    # Inventory, service startup, and resident-model eviction can block.
    # The earlier admission sample must not authorize a later inference start.
    admitted, why = _current_admission(gate, directory)
    if not admitted:
        _record("MEMORY", name, False, why, gate)
        raise ModelNotAdmitted(why)


def guarded_generate(prompt: str, *, requested: str | None = None, num_ctx: int, num_predict: int, json_mode: bool = False,
                     timeout: float = 1800.0, wait_s: float = 900.0, temperature: float = 0.2,
                     client: OllamaClient | None = None, probes: dict[str, Any] | None = None,
                     directory: Path | None = None, poll_s: float = 2.0,
                     should_abort: Callable[[], str | None] | None = None,
                     recover_local_service: bool = False) -> dict[str, Any]:
    """Every local author's generation: single slot, 3B by default, admitted by memory, cancelled on pressure, then unloaded.

    Raises ``ModelNotAdmitted`` (never loads anything) when the slot or memory is not available within ``wait_s``, and
    ``ModelCancelled`` when sustained memory pressure or a returning user stops an in-flight run. The reply carries the
    model actually used and the lowest available memory seen.
    """
    def ensure_authority() -> None:
        if should_abort and (reason := should_abort()):
            raise ModelCancelled(reason)

    ensure_authority()
    ollama = client or OllamaClient()
    deadline = time.monotonic() + wait_s
    with _slot_reported(wait_s, directory, poll_s, requested, should_abort):
        while True:
            ensure_authority()
            name, gate = choose_model(requested, **(probes or {}))
            gate.pressure_file = pressure_file(directory)
            admitted, why = _current_admission(gate, directory)
            ensure_authority()
            _record("ADMITTED" if admitted else "MEMORY" if why.startswith("MEMORY") else "REFUSED", name, admitted, why, gate)
            if admitted:
                break
            if time.monotonic() >= deadline:
                raise ModelNotAdmitted(why)
            time.sleep(poll_s)
        ensure_authority()
        if recover_local_service and client is None and should_abort is not None:
            # Opt in only from an authenticated resident worker. The existing
            # local slot prevents simultaneous engine recovery launches.
            def check_recovery() -> None:
                ensure_authority()
                _recheck_before_inference(name, gate, directory)

            try:
                loaded = ollama.loaded()
            except ConnectionRefusedError:
                loaded = recover_local_ollama(ollama, name, check_recovery)
            else:
                require_installed_model(ollama, name)
            check_recovery()
        else:
            loaded = ollama.loaded()
        for other in [m for m in loaded if m != name]:  # one resident model: evict strays before loading
            ensure_authority()
            if not ollama.unload(other):  # an unconfirmed eviction would leave two models resident
                raise ModelNotAdmitted(f"STRAY_MODEL_RESIDENT: {other} could not be unloaded")

        ensure_authority()
        _recheck_before_inference(name, gate, directory)
        ensure_authority()

        def combined_abort() -> str | None:
            owner_reason = should_abort() if should_abort else None
            return owner_reason or gate.abort_reason()

        try:
            try:
                ensure_authority()
                reply = ollama.generate(name, prompt, num_ctx=num_ctx, num_predict=num_predict, keep_alive=0, timeout=timeout,
                                        should_abort=combined_abort, temperature=temperature, json_mode=json_mode)
            except ModelCancelled as exc:
                _record("CANCELLED", name, False, str(exc), gate)
                raise
        finally:
            ollama.unload(name)
    reply["model_used"] = name
    reply["lowest_available_gib"] = round(gate.lowest, 2)
    return reply


@contextlib.contextmanager
def guarded_session(model: str | None = None, *, wait_s: float = 900.0, client: OllamaClient | None = None,
                    probes: dict[str, Any] | None = None, directory: Path | None = None, poll_s: float = 2.0) -> Iterator[Gate]:
    """The same protections as ``guarded_generate`` for an external process (Aider) that talks to Ollama itself.

    Holds the single model slot, waits for memory admission (``ModelNotAdmitted`` and nothing loaded when it never comes),
    evicts any stray resident model, yields the live ``Gate`` so the caller can watch memory for the whole run (see
    ``memory_checked``), and always unloads the model afterwards so its memory goes back to Windows.
    """
    ollama = client or OllamaClient()
    deadline = time.monotonic() + wait_s
    with _slot_reported(wait_s, directory, poll_s, model):
        name, gate = choose_model(model, **(probes or {}))
        gate.pressure_file = pressure_file(directory)
        while True:
            admitted, why = _current_admission(gate, directory)
            _record("ADMITTED" if admitted else "MEMORY" if why.startswith("MEMORY") else "REFUSED", name, admitted, why, gate)
            if admitted:
                break
            if time.monotonic() >= deadline:
                raise ModelNotAdmitted(why)
            time.sleep(poll_s)
        for other in [m for m in ollama.loaded() if m != name]:
            if not ollama.unload(other):
                raise ModelNotAdmitted(f"STRAY_MODEL_RESIDENT: {other} could not be unloaded")
        _recheck_before_inference(name, gate, directory)
        try:
            yield gate
        finally:
            ollama.unload(name)


class MemoryChecked:
    """A supervision callback that also watches memory: the owner/authority check first, then sustained pressure.

    Raising from the callback makes the supervised runtime kill the build's whole process tree; ``reason`` then says the
    cause was memory so the caller can report a wait (no attempt spent) instead of an authority revocation.
    """

    def __init__(self, check: Callable[[], None], gate: Gate) -> None:
        self.check, self.gate, self.reason = check, gate, ""

    def __call__(self) -> None:
        self.check()
        reason = self.gate.abort_reason()
        if reason:
            self.reason = reason
            _record("CANCELLED", "", False, reason, self.gate)
            raise ModelCancelled(reason)
