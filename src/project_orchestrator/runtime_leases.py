from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path
import json, math, os, re, time, uuid
from contextlib import contextmanager
from typing import TypeGuard

# An HTTP client dying does not prove its server-side inference ended.
# Retain this exact experimental lease until terminal evidence is established.
BENCHMARK_WORKER_ID = "iron-god-benchmark-worker"
PACKET_CODING_PREFIX = "iron-god-product-coding:"


def _requires_lane_reconciliation(worker_id):
    # A supervisor-owned coding lease may still have a live child or an
    # ambiguous launch after the supervisor exits. Only the durable product
    # lane can prove that its exact reservation is settled.
    return worker_id == BENCHMARK_WORKER_ID or worker_id.startswith(PACKET_CODING_PREFIX)



def _check_ollama_cohort(runtime_id, worker_id, leases):
    """Only independently fenced packet coders may share a qualified pool.

    Legacy planners, canon, benchmarks and other resource children cannot
    enter that cohort, even if a separate process sees spare capacity.
    """
    if runtime_id != "resource:ollama":
        return
    packet_coder = worker_id.startswith(PACKET_CODING_PREFIX)
    if any(lease.runtime_id == runtime_id and lease.worker_id.startswith(PACKET_CODING_PREFIX) != packet_coder
           for lease in leases):
        raise RuntimeError("RUNTIME_OLLAMA_COHORT_CONFLICT")


@dataclass(frozen=True)
class RuntimeLease:
    runtime_id:str
    worker_id:str
    owner_pid:int
    owner_fingerprint:str
    lease_id:str
    acquired_at:float
    heartbeat_at:float

def _valid_pid(pid):
    return type(pid) is int and 0 < pid <= 0xFFFFFFFF


def _valid_identity(value: object) -> TypeGuard[str]:
    return (isinstance(value, str) and bool(value) and value == value.strip()
            and not any(ord(char) < 32 for char in value))


def _valid_timestamp(value):
    return (type(value) in (int, float) and 0 <= value <= 1e12
            and math.isfinite(value))


def _proven_stale_owner(pid, expected, pid_alive, fingerprint):
    """A failed identity probe is UNKNOWN, never permission to reclaim capacity."""
    if not _valid_pid(pid):
        return False
    try:
        alive = pid_alive(pid)
        if alive is False:
            return True
        if alive is not True or not isinstance(expected, str) or not expected:
            return False
        actual = fingerprint(pid)
        return isinstance(actual, str) and bool(actual) and actual != expected
    except (OSError, ValueError, TypeError):
        return False


class RuntimeLeasePool:
    """Durable capacity authority for execution runtimes."""
    def __init__(self,capacities:dict[str,int],state_path:Path|None=None,
                 fingerprint=None,pid_alive=None):
        if not isinstance(capacities, dict) or any(
            not _valid_identity(k) or type(v) is not int or v < 1
            for k, v in capacities.items()
        ):
            raise ValueError("runtime capacities must be positive")
        self._capacities=dict(capacities)
        self.state_path=state_path
        self._fingerprint=fingerprint or self._default_fingerprint
        self._pid_alive=pid_alive or self._default_pid_alive
        self._leases:dict[str,RuntimeLease]={}
        # No persisted state means no stale rows to recover at startup.
        # The first mutation still reloads under the transaction lock.
        if self.state_path and self.state_path.exists():
            self.recover_stale()

    @staticmethod
    def _default_fingerprint(pid:int)->str|None:
        """OS-backed process creation identity prevents PID-reuse false ownership."""
        if os.name=="nt":
            try:
                import ctypes
                from ctypes import wintypes
                win_dll=getattr(ctypes,"WinDLL")
                k=win_dll("kernel32",use_last_error=True)
                h=k.OpenProcess(0x1000,False,pid)
                if not h:return None
                c=wintypes.FILETIME(); e=wintypes.FILETIME(); kt=wintypes.FILETIME(); u=wintypes.FILETIME()
                try:
                    if not k.GetProcessTimes(h,ctypes.byref(c),ctypes.byref(e),ctypes.byref(kt),ctypes.byref(u)):return None
                    return f"windows:{(c.dwHighDateTime<<32)|c.dwLowDateTime}"
                finally:k.CloseHandle(h)
            except (AttributeError,OSError):return None
        try:
            stat=Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
            start=stat[stat.rfind(")")+2:].split()[19]
            boot=Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
            return f"linux:{boot}:{start}"
        except (OSError,IndexError,ValueError):return None

    @staticmethod
    def _default_pid_alive(pid:int)->bool|None:
        """True/False only for positive OS evidence; None for an uncertain probe."""
        if pid<=0:return None
        if os.name=="nt":
            try:
                import ctypes
                from ctypes import wintypes
                k=ctypes.WinDLL("kernel32",use_last_error=True)
                h=k.OpenProcess(0x1000,False,pid)  # PROCESS_QUERY_LIMITED_INFORMATION
                if not h:
                    return False if ctypes.get_last_error() in {87,1168} else None
                try:
                    code=wintypes.DWORD()
                    if not k.GetExitCodeProcess(h,ctypes.byref(code)):return None
                    return code.value==259  # STILL_ACTIVE
                finally:k.CloseHandle(h)
            except (AttributeError,OSError):return None
        try: os.kill(pid,0); return True
        except ProcessLookupError:return False
        except OSError:return None

    @contextmanager
    def _locked(self,timeout:float=5.0):
        """Cross-process lock serializes read/check/write lease transactions."""
        if not self.state_path:
            yield; return
        lock=self.state_path.with_suffix(self.state_path.suffix+".lock")
        lock.parent.mkdir(parents=True,exist_ok=True)
        deadline=time.monotonic()+timeout
        owner_pid=os.getpid()
        owner_fp=self._fingerprint(owner_pid)
        if not owner_fp:
            raise RuntimeError("RUNTIME_LOCK_OWNER_FINGERPRINT_UNAVAILABLE")
        token=uuid.uuid4().hex
        payload={"schema_version":1,"pid":owner_pid,"fingerprint":owner_fp,
                 "token":token,"acquired_at":time.time()}
        while True:
            try:
                fd=os.open(str(lock),os.O_CREAT|os.O_EXCL|os.O_WRONLY)
            except PermissionError as exc:
                # Windows can report a sharing violation while a contender
                # closes or removes the lock. Retry only the exclusive open;
                # never treat failed payload writes as lock contention.
                if time.monotonic()>=deadline:
                    raise RuntimeError("RUNTIME_LEASE_LOCK_TIMEOUT") from exc
                time.sleep(0.02)
                continue
            except FileExistsError:
                stale=False
                try:
                    current=json.loads(lock.read_text(encoding="utf-8"))
                    pid=current["pid"]; fp=current["fingerprint"]
                    stale=_proven_stale_owner(pid,fp,self._pid_alive,self._fingerprint)
                    # An aged same-PID lock may belong to another live thread.
                    # Elapsed time alone never proves the transaction ended.
                except (OSError,json.JSONDecodeError,KeyError,TypeError,ValueError):
                    stale=False
                if stale:
                    try:
                        lock.unlink()
                    except FileNotFoundError:
                        pass
                    except PermissionError as exc:
                        if time.monotonic()>=deadline:
                            raise RuntimeError("RUNTIME_LEASE_LOCK_TIMEOUT") from exc
                        time.sleep(0.02)
                        continue
                    continue
                if time.monotonic()>=deadline:
                    raise RuntimeError("RUNTIME_LEASE_LOCK_TIMEOUT")
                time.sleep(0.02)
            else:
                fd_open=True
                # Only this successful exclusive create may clean up a failed
                # initialization. An unrelated empty lock is never stale proof.
                try:
                    identity=os.fstat(fd)
                    data=(json.dumps(payload,sort_keys=True)+"\n").encode()
                    try:
                        if os.write(fd,data)!=len(data):
                            raise OSError("RUNTIME_LEASE_LOCK_SHORT_WRITE")
                    except OSError:
                        fd_open=False
                        os.close(fd)
                        cleanup_deadline=time.monotonic()+timeout
                        while True:
                            try:
                                observed=lock.stat()
                                if not identity.st_ino or not os.path.samestat(identity,observed):
                                    raise RuntimeError("RUNTIME_LEASE_LOCK_INIT_CLEANUP_UNVERIFIED")
                                lock.unlink()
                                break
                            except FileNotFoundError:
                                break
                            except PermissionError as exc:
                                if time.monotonic()>=cleanup_deadline:
                                    raise RuntimeError("RUNTIME_LEASE_LOCK_INIT_CLEANUP_TIMEOUT") from exc
                                time.sleep(0.02)
                        raise
                finally:
                    if fd_open:
                        os.close(fd)
                break
        try:
            yield
        finally:
            # Windows contenders briefly open this file to check owner identity.
            # Retry sharing violations only for our own token. Never remove a
            # successor's lock or infer stale ownership from elapsed time.
            release_deadline = time.monotonic() + timeout
            while True:
                try:
                    current = json.loads(lock.read_text(encoding="utf-8"))
                    if current.get("token") == token:
                        lock.unlink()
                    break
                except FileNotFoundError:
                    break
                except PermissionError as exc:
                    if time.monotonic() >= release_deadline:
                        raise RuntimeError("RUNTIME_LEASE_LOCK_RELEASE_TIMEOUT") from exc
                    time.sleep(0.02)
                except (OSError, json.JSONDecodeError, AttributeError) as exc:
                    raise RuntimeError("RUNTIME_LEASE_LOCK_RELEASE_UNVERIFIED") from exc

    def _reload(self):
        self._leases.clear()
        self._load()

    def _load(self):
        if not self.state_path or not self.state_path.exists(): return
        try: raw=json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError,json.JSONDecodeError,TypeError) as exc:
            raise RuntimeError("RUNTIME_LEASE_STATE_INVALID") from exc
        if (not isinstance(raw,dict) or type(raw.get("schema_version")) is not int
                or raw["schema_version"] not in {1,2}):
            raise RuntimeError("RUNTIME_LEASE_STATE_INVALID")
        records=raw.get("leases")
        if not isinstance(records,list):
            raise RuntimeError("RUNTIME_LEASE_STATE_INVALID")
        loaded={}
        tokens=set()
        for x in records:
            try:
                lease=RuntimeLease(x["runtime_id"],x["worker_id"],x["owner_pid"],
                    x["owner_fingerprint"],x["lease_id"],x["acquired_at"],
                    x.get("heartbeat_at",x["acquired_at"]))
            except (KeyError,TypeError,ValueError) as exc:
                raise RuntimeError("RUNTIME_LEASE_STATE_INVALID") from exc
            if (not all(_valid_identity(value) for value in (
                    lease.worker_id, lease.lease_id, lease.owner_fingerprint, lease.runtime_id))
                    or not _valid_pid(lease.owner_pid)
                    or not _valid_timestamp(lease.acquired_at)
                    or not _valid_timestamp(lease.heartbeat_at)
                    or lease.runtime_id not in self._capacities
                    or lease.worker_id in loaded or lease.lease_id in tokens):
                raise RuntimeError("RUNTIME_LEASE_STATE_INVALID")
            loaded[lease.worker_id]=lease
            tokens.add(lease.lease_id)
        self._leases.update(loaded)

    @classmethod
    def recover_invalid_state(cls,capacities:dict[str,int],state_path:Path,*,fingerprint=None,pid_alive=None)->dict:
        """Quarantine invalid authority only when no plausible live owner can be proven."""
        fingerprint=fingerprint or cls._default_fingerprint
        pid_alive=pid_alive or cls._default_pid_alive
        if not state_path.exists():
            return {"status":"NO_STATE","quarantine":None}
        try:
            cls(capacities,state_path,fingerprint,pid_alive)
            return {"status":"VALID","quarantine":None}
        except RuntimeError as exc:
            if str(exc)!="RUNTIME_LEASE_STATE_INVALID":
                raise
        try:
            raw=json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError,json.JSONDecodeError,TypeError):
            raw=None
        records=raw.get("leases",[]) if isinstance(raw,dict) else []
        if isinstance(records,list):
            for record in records:
                if not isinstance(record,dict): continue
                if record.get("worker_id") == BENCHMARK_WORKER_ID:
                    raise RuntimeError("RUNTIME_BENCHMARK_RECONCILIATION_REQUIRED")
                if isinstance(record.get("worker_id"), str) and record["worker_id"].startswith(PACKET_CODING_PREFIX):
                    raise RuntimeError("RUNTIME_CODING_RECONCILIATION_REQUIRED")
                pid=record.get("owner_pid")
                expected=record.get("owner_fingerprint")
                if not _valid_pid(pid) or not _proven_stale_owner(pid,expected,pid_alive,fingerprint):
                    raise RuntimeError("RUNTIME_LEASE_RECOVERY_LIVE_OWNER")
        quarantine=state_path.with_name(f"{state_path.name}.quarantine-{int(time.time())}-{uuid.uuid4().hex[:8]}")
        state_path.replace(quarantine)
        audit=state_path.with_suffix(state_path.suffix+".recovery.jsonl")
        event={"schema_version":1,"event":"RUNTIME_LEASE_STATE_QUARANTINED",
               "quarantine":str(quarantine),"recovered_at":time.time()}
        with audit.open("a",encoding="utf-8") as handle:
            handle.write(json.dumps(event,sort_keys=True)+"\n")
        pool=cls(capacities,state_path,fingerprint,pid_alive)
        pool._persist()
        return {"status":"RECOVERED","quarantine":str(quarantine)}

    def _persist(self):
        if not self.state_path:return
        self.state_path.parent.mkdir(parents=True,exist_ok=True)
        tmp=self.state_path.with_suffix(self.state_path.suffix+".tmp")
        tmp.write_text(json.dumps(self._snapshot_loaded(),indent=2,sort_keys=True)+"\n",encoding="utf-8")
        tmp.replace(self.state_path)

    def running(self,runtime_id:str)->int:
        return sum(1 for x in self._leases.values() if x.runtime_id==runtime_id)

    def recover_stale(self)->list[str]:
        """Recover against the current durable generation, under its transaction lock."""
        with self._locked():
            if self.state_path:
                self._reload()
            return self._recover_stale_locked()

    def _recover_stale_locked(self)->list[str]:
        removed=[]
        for worker,lease in self._leases.items():
            if not _requires_lane_reconciliation(worker) and _proven_stale_owner(
                    lease.owner_pid,lease.owner_fingerprint,self._pid_alive,self._fingerprint):
                removed.append(worker)
        if removed:
            previous = self._leases.copy()
            for worker in removed:
                del self._leases[worker]
            try:
                self._persist()
            except Exception:
                self._leases = previous
                raise
        return removed

    def acquire(self,runtime_id:str,worker_id:str,owner_pid:int|None=None)->RuntimeLease:
        if not _valid_identity(worker_id) or not _valid_identity(runtime_id):
            raise RuntimeError("RUNTIME_WORKER_IDENTITY_INVALID")
        pid = os.getpid() if owner_pid is None else owner_pid
        if not _valid_pid(pid):
            raise RuntimeError("RUNTIME_OWNER_FINGERPRINT_UNAVAILABLE")
        with self._locked():
            if self.state_path:
                self._reload()
            self._recover_stale_locked()
            if worker_id == BENCHMARK_WORKER_ID and runtime_id != "resource:ollama":
                raise RuntimeError("RUNTIME_BENCHMARK_RESOURCE_INVALID")
            if runtime_id not in self._capacities:
                raise RuntimeError(f"RUNTIME_CAPACITY_UNKNOWN:{runtime_id}")
            if worker_id in self._leases:
                raise RuntimeError(f"RUNTIME_LEASE_ALREADY_HELD:{worker_id}")
            _check_ollama_cohort(runtime_id, worker_id, self._leases.values())
            if self.running(runtime_id)>=self._capacities[runtime_id]:
                raise RuntimeError(f"RUNTIME_SATURATED:{runtime_id}")
            fp=self._fingerprint(pid)
            if not _valid_identity(fp) or self._pid_alive(pid) is not True: raise RuntimeError("RUNTIME_OWNER_FINGERPRINT_UNAVAILABLE")
            now=time.time()
            lease=RuntimeLease(runtime_id,worker_id,pid,fp,uuid.uuid4().hex,now,now)
            previous = self._leases.copy()
            self._leases[worker_id]=lease
            try:
                self._persist()
            except Exception:
                self._leases = previous
                raise
            return lease

    def acquire_worker(
        self, runtime_id: str, worker_id: str, resources: tuple[str, ...],
        owner_pid: int | None = None,
    ) -> tuple[RuntimeLease, dict[str, RuntimeLease]]:
        """Admit the complete worker generation under one existing lease lock.

        Never reserve a partial resource set. Stale recovery and the new
        generation are committed together; a rejected admission preserves
        the durable lease state. This grants capacity, not execution scope.
        """
        if (not _valid_identity(worker_id) or not _valid_identity(runtime_id)
                or worker_id == BENCHMARK_WORKER_ID or ":resource:" in worker_id
                or runtime_id.startswith("resource:")):
            raise RuntimeError("RUNTIME_WORKER_IDENTITY_INVALID")
        if not isinstance(resources, tuple) or any(
            not _valid_identity(rid) for rid in resources
        ):
            raise RuntimeError("RUNTIME_RESOURCE_IDENTITY_INVALID")
        if len(set(resources)) != len(resources):
            raise RuntimeError("RUNTIME_RESOURCE_DUPLICATE")
        if any(not rid.startswith("resource:") for rid in resources):
            raise RuntimeError("RUNTIME_RESOURCE_IDENTITY_INVALID")
        with self._locked():
            if self.state_path:
                self._reload()
            stale = {
                key for key, lease in self._leases.items()
                if not _requires_lane_reconciliation(key) and _proven_stale_owner(
                    lease.owner_pid,lease.owner_fingerprint,self._pid_alive,self._fingerprint)
            }
            live = {key: lease for key, lease in self._leases.items() if key not in stale}
            if worker_id in live or any(key.startswith(f"{worker_id}:resource:") for key in live):
                raise RuntimeError(f"RUNTIME_LEASE_ALREADY_HELD:{worker_id}")
            for rid in (runtime_id, *resources):
                if rid not in self._capacities:
                    raise RuntimeError(f"RUNTIME_CAPACITY_UNKNOWN:{rid}")
                _check_ollama_cohort(rid, f"{worker_id}:{rid}", live.values())
                if sum(lease.runtime_id == rid for lease in live.values()) >= self._capacities[rid]:
                    raise RuntimeError(f"RUNTIME_SATURATED:{rid}")
            pid = os.getpid() if owner_pid is None else owner_pid
            if not _valid_pid(pid):
                raise RuntimeError("RUNTIME_OWNER_FINGERPRINT_UNAVAILABLE")
            fp = self._fingerprint(pid)
            if not _valid_identity(fp) or self._pid_alive(pid) is not True:
                raise RuntimeError("RUNTIME_OWNER_FINGERPRINT_UNAVAILABLE")
            now = time.time()
            parent = RuntimeLease(runtime_id, worker_id, pid, fp, uuid.uuid4().hex, now, now)
            children = {
                rid: RuntimeLease(rid, f"{worker_id}:{rid}", pid, fp, uuid.uuid4().hex, now, now)
                for rid in resources
            }
            previous = self._leases.copy()
            self._leases = live
            self._leases[worker_id] = parent
            self._leases.update({lease.worker_id: lease for lease in children.values()})
            try:
                self._persist()
            except Exception:
                self._leases = previous
                raise
            return parent, children

    def assert_fence(self,worker_id:str,lease_id:str)->RuntimeLease:
        """Prove the caller still owns the authoritative runtime lease."""
        with self._locked():
            if self.state_path:self._reload()
            lease=self._leases.get(worker_id)
            if lease is None or lease.lease_id!=lease_id:
                raise RuntimeError("RUNTIME_LEASE_FENCE_REJECTED")
            if self._pid_alive(lease.owner_pid) is not True or self._fingerprint(lease.owner_pid)!=lease.owner_fingerprint:
                raise RuntimeError("RUNTIME_LEASE_FENCE_REJECTED")
            return lease

    def heartbeat(self,worker_id:str,lease_id:str)->RuntimeLease:
        """Renew liveness only when the caller presents the current fencing token."""
        with self._locked():
            if self.state_path:self._reload()
            lease=self._leases.get(worker_id)
            if lease is None or lease.lease_id!=lease_id:
                raise RuntimeError("RUNTIME_LEASE_FENCE_REJECTED")
            if self._pid_alive(lease.owner_pid) is not True or self._fingerprint(lease.owner_pid)!=lease.owner_fingerprint:
                raise RuntimeError("RUNTIME_LEASE_FENCE_REJECTED")
            renewed=RuntimeLease(lease.runtime_id,lease.worker_id,lease.owner_pid,
                lease.owner_fingerprint,lease.lease_id,lease.acquired_at,time.time())
            self._leases[worker_id]=renewed; self._persist()
            return renewed

    def _benchmark_record_path(self, lease: RuntimeLease) -> Path:
        if (self.state_path is None or lease.worker_id != BENCHMARK_WORKER_ID
                or lease.runtime_id != "resource:ollama"
                or not re.fullmatch(r"[0-9a-f]{32}", lease.lease_id)):
            raise RuntimeError("RUNTIME_BENCHMARK_DURABLE_FENCE_REQUIRED")
        return self.state_path.parent / "benchmark-receipts" / f"{lease.lease_id}.json"

    def _benchmark_record(self, lease: RuntimeLease) -> dict:
        try:
            record = json.loads(self._benchmark_record_path(lease).read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            raise RuntimeError("RUNTIME_BENCHMARK_RECEIPT_UNVERIFIED") from exc
        if (not isinstance(record, dict) or record.get("schema_version") != 1
                or record.get("lease") != lease.__dict__
                or not isinstance(record.get("stage"), str)
                or record["stage"] not in {"PREPARED", "DISPATCHED", "TERMINAL", "ABORTED_AFTER_FULL_BOOT"}):
            raise RuntimeError("RUNTIME_BENCHMARK_RECEIPT_UNVERIFIED")
        return record

    def _benchmark_live(self, lease_id: str) -> RuntimeLease:
        lease = self._leases.get(BENCHMARK_WORKER_ID)
        if (lease is None or lease.lease_id != lease_id or lease.owner_pid != os.getpid()
                or self._pid_alive(lease.owner_pid) is not True
                or self._fingerprint(lease.owner_pid) != lease.owner_fingerprint):
            raise RuntimeError("RUNTIME_BENCHMARK_FENCE_REJECTED")
        self._benchmark_record_path(lease)
        return lease

    def _write_benchmark_record(self, lease: RuntimeLease, stage: str, **evidence) -> None:
        from .state_io import atomic_json

        atomic_json(self._benchmark_record_path(lease), {
            "schema_version": 1, "lease": lease.__dict__, "stage": stage, **evidence,
        })

    def prepare_benchmark(self, lease_id: str) -> None:
        """Record no dispatch before any network request can be issued."""
        with self._locked():
            self._reload()
            lease = self._benchmark_live(lease_id)
            if self._benchmark_record_path(lease).exists():
                raise RuntimeError("RUNTIME_BENCHMARK_RECEIPT_ALREADY_EXISTS")
            self._write_benchmark_record(lease, "PREPARED")

    def dispatch_benchmark(self, lease_id: str, *, boot_evidence: dict | None = None) -> None:
        """Durably mark the point beyond which a response may be lost."""
        with self._locked():
            self._reload()
            lease = self._benchmark_live(lease_id)
            if self._benchmark_record(lease)["stage"] != "PREPARED":
                raise RuntimeError("RUNTIME_BENCHMARK_DISPATCH_ALREADY_RECORDED")
            if boot_evidence is not None:
                from .benchmark_boot_evidence import valid
                if not valid(boot_evidence):
                    raise RuntimeError("BENCHMARK_BOOT_EVIDENCE_INVALID")
            self._write_benchmark_record(lease, "DISPATCHED", boot_evidence=boot_evidence,
                                         dispatch_at=time.time())

    def _release_benchmark_locked(self) -> None:
        previous = self._leases.copy()
        del self._leases[BENCHMARK_WORKER_ID]
        try:
            self._persist()
        except Exception:
            self._leases = previous
            raise

    def complete_benchmark(self, lease_id: str, *, terminal_verified: bool = False) -> None:
        """Only the live owner can settle its dispatch, after caller verifies server termination.

        Write the terminal receipt before releasing; a crash between writes
        can then be recovered without replaying a request or guessing from PID.
        """
        with self._locked():
            self._reload()
            lease = self._benchmark_live(lease_id)
            stage = self._benchmark_record(lease)["stage"]
            if stage == "DISPATCHED" and terminal_verified is True:
                self._write_benchmark_record(lease, "TERMINAL")
            elif stage != "PREPARED":
                raise RuntimeError("RUNTIME_BENCHMARK_TERMINAL_EVIDENCE_REQUIRED")
            self._release_benchmark_locked()

    def recover_benchmark(self, lease_id: str, *, check, allow_full_boot: bool = False) -> bool:
        """Explicit recovery in an owner-held session; never infer idle from PID.

        The caller checks isolation and matching installed contract under this
        same transaction lock. Only a durable pre-dispatch or terminal receipt
        plus positive death evidence for the exact client permits release.
        """
        with self._locked():
            self._reload()
            lease = self._leases.get(BENCHMARK_WORKER_ID)
            if lease is None or lease.lease_id != lease_id:
                return False
            if not _proven_stale_owner(lease.owner_pid, lease.owner_fingerprint,
                                       self._pid_alive, self._fingerprint):
                raise RuntimeError("RUNTIME_BENCHMARK_OWNER_NOT_PROVEN_DEAD")
            record = self._benchmark_record(lease)
            check()
            if record["stage"] in {"DISPATCHED", "ABORTED_AFTER_FULL_BOOT"}:
                from .benchmark_boot_evidence import proves_new_full_boot, snapshot
                if allow_full_boot is not True or not record.get("boot_evidence"):
                    raise RuntimeError("RUNTIME_BENCHMARK_TERMINAL_EVIDENCE_REQUIRED")
                current = snapshot()
                if not proves_new_full_boot(record["boot_evidence"], current, record.get("dispatch_at")):
                    raise RuntimeError("RUNTIME_BENCHMARK_FULL_BOOT_UNVERIFIED")
                check()
                self._write_benchmark_record(lease, "ABORTED_AFTER_FULL_BOOT",
                                             boot_evidence=record["boot_evidence"],
                                             dispatch_at=record["dispatch_at"], recovery_boot=current)
            elif record["stage"] not in {"PREPARED", "TERMINAL"}:
                raise RuntimeError("RUNTIME_BENCHMARK_TERMINAL_EVIDENCE_REQUIRED")
            self._release_benchmark_locked()
            return True

    def release(self,worker_id:str,lease_id:str|None=None)->bool:
        """Release only the generation the caller actually owns.

        A worker slot may be reused before an older Future finishes unwinding.
        Fencing by lease_id prevents that stale generation from deleting the
        replacement worker's authority (the classic ABA release race).
        """
        with self._locked():
            if self.state_path:
                self._reload()
            current=self._leases.get(worker_id)
            if worker_id == BENCHMARK_WORKER_ID:
                return False  # only the explicit evidence-bound methods may release it
            if worker_id.startswith(PACKET_CODING_PREFIX) and lease_id is None:
                return False  # packet leases require an exact generation
            if current is None or (lease_id is not None and current.lease_id!=lease_id):
                return False
            del self._leases[worker_id]
            self._persist()
            return True

    def heartbeat_worker(
        self, worker_id: str, parent_lease_id: str,
        resource_fences: dict[str, str],
    ) -> None:
        """Validate and renew a complete worker generation in one transaction.

        Resource fence keys are full lease worker IDs. A partial or mixed
        generation cannot renew any lease. Used at the builder's existing
        supervised execution boundary, including periodic authority checks.
        """
        with self._locked():
            if self.state_path:
                self._reload()
            parent = self._leases.get(worker_id)
            if (parent is None or parent.lease_id != parent_lease_id
                    or parent.runtime_id.startswith("resource:")
                    or self._pid_alive(parent.owner_pid) is not True
                    or self._fingerprint(parent.owner_pid) != parent.owner_fingerprint):
                raise RuntimeError("RUNTIME_LEASE_FENCE_REJECTED")
            owned = {
                key: lease for key, lease in self._leases.items()
                if key.startswith(f"{worker_id}:resource:")
            }
            if ({key: lease.lease_id for key, lease in owned.items()} != resource_fences
                    or any(
                        not lease.runtime_id.startswith("resource:")
                        or key != f"{worker_id}:{lease.runtime_id}"
                        or lease.owner_pid != parent.owner_pid
                        or lease.owner_fingerprint != parent.owner_fingerprint
                        for key, lease in owned.items()
                    )):
                raise RuntimeError("RUNTIME_RESOURCE_FENCE_REJECTED")
            previous = self._leases.copy()
            now = time.time()
            for lease in (parent, *owned.values()):
                self._leases[lease.worker_id] = RuntimeLease(
                    lease.runtime_id, lease.worker_id, lease.owner_pid,
                    lease.owner_fingerprint, lease.lease_id, lease.acquired_at, now,
                )
            try:
                self._persist()
            except Exception:
                self._leases = previous
                raise

    def transition_resources(
        self, worker_id: str, parent_lease_id: str,
        current_resources: dict[str, str], requested_resources: tuple[str, ...],
    ) -> tuple[RuntimeLease, dict[str, RuntimeLease]]:
        """Atomically exchange explicit resource leases under a live parent fence.

        Caller must prove phase authority separately and stop using the old
        resources before invoking this operation. No capacity is inferred.
        All generations rotate on success; callers must adopt the returned
        tokens for subsequent fencing, heartbeat and cleanup. Durable state
        is required so the existing cross-process lock protects the exchange.
        """
        if self.state_path is None:
            raise RuntimeError("RUNTIME_TRANSITION_REQUIRES_DURABLE_STATE")
        with self._locked():
            self._reload()
            parent = self._leases.get(worker_id)
            if (parent is None or parent.lease_id != parent_lease_id
                    or parent.runtime_id.startswith("resource:")
                    or self._pid_alive(parent.owner_pid) is not True
                    or self._fingerprint(parent.owner_pid) != parent.owner_fingerprint):
                raise RuntimeError("RUNTIME_LEASE_FENCE_REJECTED")
            prefix = f"{worker_id}:resource:"
            owned = {
                lease.runtime_id: lease
                for key, lease in self._leases.items()
                if key.startswith(prefix)
            }
            if any(
                lease.worker_id != f"{worker_id}:{rid}"
                or not rid.startswith("resource:")
                or lease.owner_pid != parent.owner_pid
                or lease.owner_fingerprint != parent.owner_fingerprint
                for rid, lease in owned.items()
            ) or {rid: lease.lease_id for rid, lease in owned.items()} != current_resources:
                raise RuntimeError("RUNTIME_RESOURCE_FENCE_REJECTED")
            if len(set(requested_resources)) != len(requested_resources):
                raise RuntimeError("RUNTIME_RESOURCE_DUPLICATE")
            # Stage stale-owner recovery under the same transaction lock.
            # Do not persist recovery separately: denial must preserve state.
            stale = {
                key for key, lease in self._leases.items()
                if not _requires_lane_reconciliation(key) and _proven_stale_owner(
                    lease.owner_pid,lease.owner_fingerprint,self._pid_alive,self._fingerprint)
            }
            if worker_id in stale or any(lease.worker_id in stale for lease in owned.values()):
                raise RuntimeError("RUNTIME_LEASE_FENCE_REJECTED")
            for rid in requested_resources:
                if not rid.startswith("resource:") or rid not in self._capacities:
                    raise RuntimeError(f"RUNTIME_CAPACITY_UNKNOWN:{rid}")
                _check_ollama_cohort(rid, f"{worker_id}:{rid}",
                                     (lease for key, lease in self._leases.items() if key not in stale))
                live_count = sum(
                    lease.runtime_id == rid and key not in stale
                    for key, lease in self._leases.items()
                )
                if rid not in owned and live_count >= self._capacities[rid]:
                    raise RuntimeError(f"RUNTIME_SATURATED:{rid}")

            now = time.time()
            replacement = RuntimeLease(
                parent.runtime_id, worker_id, parent.owner_pid,
                parent.owner_fingerprint, uuid.uuid4().hex, parent.acquired_at, now,
            )
            resources = {
                rid: RuntimeLease(
                    rid, f"{worker_id}:{rid}", parent.owner_pid,
                    parent.owner_fingerprint, uuid.uuid4().hex,
                    owned[rid].acquired_at if rid in owned else now, now,
                )
                for rid in requested_resources
            }
            previous = self._leases.copy()
            for key in stale:
                del self._leases[key]
            for lease in owned.values():
                del self._leases[lease.worker_id]
            self._leases[worker_id] = replacement
            self._leases.update({lease.worker_id: lease for lease in resources.values()})
            try:
                self._persist()
            except Exception:
                self._leases = previous
                raise
            return replacement, resources

    def release_worker(self, worker_id: str, parent_lease_id: str,
                       resource_fences: dict[str, str]) -> bool:
        """Release one complete generation, or leave every lease untouched."""
        with self._locked():
            if self.state_path:
                self._reload()
            parent = self._leases.get(worker_id)
            if (parent is None or parent.lease_id != parent_lease_id
                    or parent.runtime_id.startswith("resource:")):
                return False
            owned = {key: lease for key, lease in self._leases.items()
                     if key.startswith(f"{worker_id}:resource:")}
            if ({key: lease.lease_id for key, lease in owned.items()} != resource_fences
                    or any(lease.owner_pid != parent.owner_pid
                           or lease.owner_fingerprint != parent.owner_fingerprint
                           or key != f"{worker_id}:{lease.runtime_id}"
                           or not lease.runtime_id.startswith("resource:")
                           for key, lease in owned.items())):
                return False
            previous = self._leases.copy()
            for key in (worker_id, *owned):
                del self._leases[key]
            try:
                self._persist()
            except Exception:
                self._leases = previous
                raise
            return True

    def reconcile_owned_workers(self,active_worker_ids:set[str],owner_pid:int|None=None)->list[str]:
        """Release this supervisor's durable leases when no in-memory worker owns them."""
        pid=owner_pid or os.getpid()
        fp=self._fingerprint(pid)
        if not fp:
            raise RuntimeError("RUNTIME_OWNER_FINGERPRINT_UNAVAILABLE")
        removed=[]
        with self._locked():
            if self.state_path:
                self._reload()
            for worker_id,lease in list(self._leases.items()):
                if (not _requires_lane_reconciliation(worker_id) and lease.owner_pid==pid
                        and lease.owner_fingerprint==fp and worker_id not in active_worker_ids):
                    del self._leases[worker_id]
                    removed.append(worker_id)
            if removed:
                self._persist()
        return sorted(removed)

    def snapshot(self)->dict:
        """Observe the current durable capacity, not an earlier pool instance's cache.

        A worker may change its resource phase in another process between
        supervisor turns. Reload under the existing transaction lock without
        recovering or releasing anything. Invalid/uncertain state is never
        reported as empty capacity. Persistence uses the already-locked view.
        """
        with self._locked():
            if self.state_path:
                self._reload()
            return self._snapshot_loaded()

    def _snapshot_loaded(self)->dict:
        return {"schema_version":2,"capacities":dict(self._capacities),
          "running":{rid:self.running(rid) for rid in self._capacities},
          "leases":[x.__dict__ for x in sorted(self._leases.values(),key=lambda x:x.worker_id)]}

DEFAULT_RUNTIME_CAPACITIES={"native-windows":6,"laptop-actor":6,"resource:ollama":1,"resource:unreal":1}
