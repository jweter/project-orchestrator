from __future__ import annotations

import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import Callable, Generic, TypeVar

T = TypeVar("T")

PRODUCTS = ("knowledge-engine", "rocksmith", "everward", "voicestudio", "iron-god")


@dataclass(frozen=True)
class WorkerSlot:
    product: str
    index: int

    @property
    def worker_id(self) -> str:
        return f"{self.product}-worker-{self.index}"


@dataclass
class RunningWork(Generic[T]):
    slot: WorkerSlot
    future: Future[T]


class ParallelWorkerPool(Generic[T]):
    """Bounded product-aware worker pool.

    The pool owns scheduling capacity only. Repository leases, exact-head
    authority, preflight, CI, review, merge, and Product Reality remain with
    their existing authoritative components.
    """

    def __init__(
        self,
        *,
        max_workers_per_product: int = 2,
        max_total_workers: int = 6,
        executor_factory: Callable[..., ThreadPoolExecutor] = ThreadPoolExecutor,
    ) -> None:
        if type(max_workers_per_product) is not int or max_workers_per_product < 1:
            raise ValueError("max_workers_per_product must be positive")
        if type(max_total_workers) is not int or max_total_workers < 1:
            raise ValueError("max_total_workers must be positive")
        self.max_workers_per_product = max_workers_per_product
        self.max_total_workers = max_total_workers
        self._executor = executor_factory(
            max_workers=max_total_workers,
            thread_name_prefix="exponential-engine",
        )
        self._running: dict[str, RunningWork[T]] = {}
        self._completion_callback: Callable[[], None] | None = None
        self._dispatch_sequence = 0
        self._last_served: dict[str, int] = {}

    def wake_on_completion(self, callback: Callable[[], None]) -> None:
        """Attach the resident's wake event before submitting workers."""
        self._completion_callback = callback

    def _running_for(self, product: str) -> int:
        return sum(1 for work in self._running.values() if work.slot.product == product)

    def candidate_slots(self, products: list[str]) -> list[WorkerSlot]:
        """Offer free slots in fair occupancy order, without reserving capacity.

        A failed dispatch must not consume the global budget. The caller may
        inspect more candidates than fit; submit still enforces both limits.
        """
        allowed = [product for product in PRODUCTS if product in set(products)]
        candidates: list[tuple[int, WorkerSlot]] = []
        for product in allowed:
            occupied = self._running_for(product)
            free = [
                WorkerSlot(product, index)
                for index in range(1, self.max_workers_per_product + 1)
                if WorkerSlot(product, index).worker_id not in self._running
            ]
            candidates.extend((occupied + offset, slot) for offset, slot in enumerate(free))
        # Occupancy remains the primary ordering. Break ties by the least
        # recently served product so a one-worker budget cannot starve peers.
        candidates.sort(key=lambda entry: (
            entry[0], self._last_served.get(entry[1].product, 0)
        ))
        return [slot for _, slot in candidates]

    def available_slots(self, products: list[str]) -> list[WorkerSlot]:
        """Return fair slots within the remaining global capacity."""
        remaining = max(0, self.max_total_workers - len(self._running))
        return self.candidate_slots(products)[:remaining]

    def submit(self, slot: WorkerSlot, fn: Callable[..., T], /, *args, **kwargs) -> str:
        if slot.product not in PRODUCTS:
            raise ValueError("unknown product")
        if len(self._running) >= self.max_total_workers:
            raise RuntimeError("worker pool saturated")
        if self._running_for(slot.product) >= self.max_workers_per_product:
            raise RuntimeError("product worker limit reached")
        if type(slot.index) is not int or not 1 <= slot.index <= self.max_workers_per_product:
            raise ValueError("worker slot outside configured capacity")
        if slot.worker_id in self._running:
            raise RuntimeError("worker slot already active")
        future = self._executor.submit(fn, *args, **kwargs)
        self._running[slot.worker_id] = RunningWork(slot=slot, future=future)
        callback = self._completion_callback
        if callback is not None:
            future.add_done_callback(lambda _future: callback())
        # Only an accepted submission changes fairness history.
        self._dispatch_sequence += 1
        self._last_served[slot.product] = self._dispatch_sequence
        return slot.worker_id

    def harvest(self) -> dict[str, T | BaseException]:
        """Collect only completed workers; never block portfolio scheduling."""
        completed: dict[str, T | BaseException] = {}
        for worker_id, work in list(self._running.items()):
            if not work.future.done():
                continue
            try:
                completed[worker_id] = work.future.result()
            except BaseException as exc:  # surfaced to supervisor, never swallowed
                completed[worker_id] = exc
            del self._running[worker_id]
        return completed

    def wait_for_completion(self, timeout: float) -> bool:
        """Wake the supervisor when any active worker finishes, including pre-wait races."""
        futures = tuple(work.future for work in self._running.values())
        if not futures:
            time.sleep(max(0.0, timeout))
            return False
        completed, _ = wait(futures, timeout=max(0.0, timeout), return_when=FIRST_COMPLETED)
        return bool(completed)

    def snapshot(self) -> dict:
        # running_total retains its historical conservative occupied-slot
        # semantics, including completed futures pending harvest. Never free a
        # slot/lease just because a Future is done; harvest owns that handoff.
        # Expose actual executing vs completed-but-unharvested counts separately.
        pending = sum(work.future.done() for work in self._running.values())
        by_product = {
            product: self._running_for(product)
            for product in PRODUCTS
        }
        return {
            "running_total": len(self._running),
            "executing_total": len(self._running) - pending,
            "completed_pending_harvest": pending,
            "running_by_product": by_product,
            "max_total_workers": self.max_total_workers,
            "max_workers_per_product": self.max_workers_per_product,
            "workers": [
                {
                    "worker_id": worker_id,
                    "product": work.slot.product,
                    "slot": work.slot.index,
                    "done": work.future.done(),
                    "execution_state": (
                        "COMPLETED_PENDING_HARVEST"
                        if work.future.done() else "EXECUTING"
                    ),
                }
                for worker_id, work in sorted(self._running.items())
            ],
        }

    def shutdown(self, *, wait: bool = True) -> None:
        self._executor.shutdown(wait=wait, cancel_futures=False)
