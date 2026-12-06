from concurrent.futures import Future
from threading import Timer
from time import monotonic

import pytest

from project_orchestrator.parallel_worker_pool import ParallelWorkerPool, WorkerSlot


class ManualExecutor:
    def __init__(self, *, max_workers, thread_name_prefix):
        self.submissions = []

    def submit(self, fn, *args, **kwargs):
        future = Future()
        self.submissions.append((future, fn, args, kwargs))
        return future

    def shutdown(self, **kwargs):
        return None


def test_available_slots_fills_all_products_before_second_workers():
    pool = ParallelWorkerPool(max_workers_per_product=2, max_total_workers=6, executor_factory=ManualExecutor)
    slots = pool.available_slots(["knowledge-engine", "rocksmith", "everward"])
    assert [slot.worker_id for slot in slots] == [
        "knowledge-engine-worker-1",
        "rocksmith-worker-1",
        "everward-worker-1",
        "knowledge-engine-worker-2",
        "rocksmith-worker-2",
        "everward-worker-2",
    ]


def test_waiting_worker_does_not_hide_capacity_for_other_products():
    pool = ParallelWorkerPool(max_workers_per_product=2, max_total_workers=3, executor_factory=ManualExecutor)
    pool.submit(WorkerSlot("rocksmith", 1), lambda: "slow")
    slots = pool.available_slots(["knowledge-engine", "rocksmith", "everward"])
    assert [slot.worker_id for slot in slots] == [
        "knowledge-engine-worker-1",
        "everward-worker-1",
    ]


def test_harvest_is_nonblocking_and_releases_completed_slot():
    executor = ManualExecutor(max_workers=2, thread_name_prefix="x")
    pool = ParallelWorkerPool(max_workers_per_product=1, max_total_workers=2, executor_factory=lambda **_: executor)
    worker_id = pool.submit(WorkerSlot("rocksmith", 1), lambda: "done")
    assert pool.harvest() == {}
    executor.submissions[0][0].set_result(("PR_OPEN", "invocation"))
    assert pool.harvest() == {worker_id: ("PR_OPEN", "invocation")}
    assert pool.snapshot()["running_total"] == 0


def test_worker_exception_is_harvested_not_raised_into_scheduler():
    executor = ManualExecutor(max_workers=1, thread_name_prefix="x")
    pool = ParallelWorkerPool(max_workers_per_product=1, max_total_workers=1, executor_factory=lambda **_: executor)
    worker_id = pool.submit(WorkerSlot("everward", 1), lambda: None)
    executor.submissions[0][0].set_exception(RuntimeError("boom"))
    result = pool.harvest()[worker_id]
    assert isinstance(result, RuntimeError)


def test_product_limit_and_global_limit_fail_closed():
    pool = ParallelWorkerPool(max_workers_per_product=1, max_total_workers=2, executor_factory=ManualExecutor)
    pool.submit(WorkerSlot("knowledge-engine", 1), lambda: None)
    with pytest.raises(RuntimeError, match="product worker limit"):
        pool.submit(WorkerSlot("knowledge-engine", 2), lambda: None)
    pool.submit(WorkerSlot("rocksmith", 1), lambda: None)
    with pytest.raises(RuntimeError, match="saturated"):
        pool.submit(WorkerSlot("everward", 1), lambda: None)


def test_completion_before_wait_wakes_immediately_for_harvest():
    executor = ManualExecutor(max_workers=1, thread_name_prefix="x")
    pool = ParallelWorkerPool(max_total_workers=1, executor_factory=lambda **_: executor)
    worker_id = pool.submit(WorkerSlot("rocksmith", 1), lambda: None)
    executor.submissions[0][0].set_result("PR_OPEN")
    start = monotonic()
    assert pool.wait_for_completion(5.0)
    assert monotonic() - start < 0.5
    assert pool.harvest() == {worker_id: "PR_OPEN"}
    assert pool.available_slots(["rocksmith"])[0].worker_id == worker_id


def test_completion_during_wait_wakes_before_normal_builder_interval():
    executor = ManualExecutor(max_workers=1, thread_name_prefix="x")
    pool = ParallelWorkerPool(max_total_workers=1, executor_factory=lambda **_: executor)
    worker_id = pool.submit(WorkerSlot("everward", 1), lambda: None)
    future = executor.submissions[0][0]
    timer = Timer(0.03, lambda: future.set_result("CI_GREEN"))
    timer.start()
    try:
        start = monotonic()
        assert pool.wait_for_completion(5.0)
        assert monotonic() - start < 0.5
        assert pool.harvest() == {worker_id: "CI_GREEN"}
    finally:
        timer.join()


def test_idle_pool_retains_normal_delay_without_busy_spin(monkeypatch):
    import project_orchestrator.parallel_worker_pool as workers
    slept = []
    monkeypatch.setattr(workers.time, "sleep", slept.append)
    pool = ParallelWorkerPool(executor_factory=ManualExecutor)
    assert not pool.wait_for_completion(12.0)
    assert slept == [12.0]


def test_worker_accounting_distinguishes_executing_from_pending_harvest():
    executor = ManualExecutor(max_workers=2, thread_name_prefix="x")
    pool = ParallelWorkerPool(max_total_workers=2, executor_factory=lambda **_: executor)
    pool.submit(WorkerSlot("everward", 1), lambda: "done")
    pool.submit(WorkerSlot("iron-god", 1), lambda: "still active")
    before = pool.snapshot()
    assert before["running_total"] == before["executing_total"] == 2
    assert before["completed_pending_harvest"] == 0
    executor.submissions[0][0].set_exception(RuntimeError("mismatch"))
    pending = pool.snapshot()
    assert pending["running_total"] == 2  # authority still held until harvest
    assert pending["executing_total"] == 1
    assert pending["completed_pending_harvest"] == 1
    by_id = {r["worker_id"]: r for r in pending["workers"]}
    assert by_id["everward-worker-1"]["execution_state"] == "COMPLETED_PENDING_HARVEST"
    assert by_id["iron-god-worker-1"]["execution_state"] == "EXECUTING"
    assert pool.available_slots(["rocksmith"]) == []  # no premature slot reuse
    errors = pool.harvest()
    assert isinstance(errors["everward-worker-1"], RuntimeError)
    after = pool.snapshot()
    assert after["running_total"] == after["executing_total"] == 1
    assert after["completed_pending_harvest"] == 0


def test_candidate_slots_allow_fallback_without_overbooking():
    pool = ParallelWorkerPool(max_workers_per_product=1, max_total_workers=1,
                              executor_factory=ManualExecutor)
    candidates = pool.candidate_slots(["rocksmith", "everward"])
    assert [slot.worker_id for slot in candidates] == [
        "rocksmith-worker-1", "everward-worker-1",
    ]
    assert pool.available_slots(["rocksmith", "everward"]) == candidates[:1]
    pool.submit(candidates[1], lambda: None)
    with pytest.raises(RuntimeError, match="saturated"):
        pool.submit(candidates[0], lambda: None)


def test_harvested_slot_hole_is_reusable():
    executor = ManualExecutor(max_workers=2, thread_name_prefix="x")
    pool = ParallelWorkerPool(max_workers_per_product=2, max_total_workers=2,
                              executor_factory=lambda **_: executor)
    pool.submit(WorkerSlot("everward", 1), lambda: None)
    pool.submit(WorkerSlot("everward", 2), lambda: None)
    executor.submissions[0][0].set_result("done")
    pool.harvest()
    assert pool.available_slots(["everward"]) == [WorkerSlot("everward", 1)]


def test_nineteen_slots_can_follow_one_product_when_configured():
    pool = ParallelWorkerPool(max_workers_per_product=19, max_total_workers=19,
                              executor_factory=ManualExecutor)
    slots = pool.available_slots(["everward"])
    assert len(slots) == 19
    for slot in slots:
        pool.submit(slot, lambda: None)
    assert pool.snapshot()["running_total"] == 19
    assert pool.available_slots(["rocksmith"]) == []



def test_single_worker_rotates_across_continuously_ready_products():
    from project_orchestrator.parallel_worker_pool import PRODUCTS

    executor = ManualExecutor(max_workers=1, thread_name_prefix="x")
    pool = ParallelWorkerPool(max_workers_per_product=1, max_total_workers=1,
                              executor_factory=lambda **_: executor)
    served = []
    for _ in range(len(PRODUCTS) * 2):
        slots = pool.available_slots(list(PRODUCTS))
        assert len(slots) == 1
        slot = slots[0]
        served.append(slot.product)
        worker_id = pool.submit(slot, lambda: "done")
        executor.submissions[-1][0].set_result("done")
        assert pool.harvest() == {worker_id: "done"}
    assert served == list(PRODUCTS) * 2


def test_candidate_inspection_and_rejected_submission_do_not_spend_fairness(monkeypatch):
    executor = ManualExecutor(max_workers=1, thread_name_prefix="x")
    pool = ParallelWorkerPool(max_workers_per_product=1, max_total_workers=1,
                              executor_factory=lambda **_: executor)
    products = ["rocksmith", "everward"]
    original_submit = executor.submit

    def reject(*args, **kwargs):
        raise RuntimeError("executor rejected")

    first = pool.candidate_slots(products)
    assert pool.candidate_slots(products) == first
    monkeypatch.setattr(executor, "submit", reject)
    with pytest.raises(RuntimeError, match="executor rejected"):
        pool.submit(first[0], lambda: None)
    assert pool.candidate_slots(products) == first
    monkeypatch.setattr(executor, "submit", original_submit)
    pool.submit(first[0], lambda: "done")
    executor.submissions[-1][0].set_result("done")
    pool.harvest()
    assert pool.available_slots(products) == [first[1]]

@pytest.mark.parametrize("index", [0, -1, 20, True, "1"])
def test_slot_identity_must_be_in_configured_range(index):
    pool=ParallelWorkerPool(max_workers_per_product=19,max_total_workers=19,executor_factory=ManualExecutor)
    with pytest.raises(ValueError,match="outside configured capacity"):
        pool.submit(WorkerSlot("everward",index),lambda:None)
    assert pool.snapshot()["running_total"]==0


@pytest.mark.parametrize("count", [1,2,4,8,19])
def test_real_logical_worker_pool_reallocates_only_after_harvest(count):
    from threading import Barrier, Event
    pool=ParallelWorkerPool(max_workers_per_product=count,max_total_workers=count)
    barrier=Barrier(count+1)
    release=Event()
    try:
        def work(index):
            barrier.wait(timeout=10)
            if not release.wait(timeout=10):
                raise RuntimeError("test release missing")
            return index
        original=pool.available_slots(["everward"])
        for i,slot in enumerate(original):
            pool.submit(slot,work,i)
        barrier.wait(timeout=10)
        assert pool.snapshot()["executing_total"]==count
        assert pool.available_slots(["rocksmith"])==[]
        release.set()
        deadline=monotonic()+10
        while pool.snapshot()["completed_pending_harvest"]!=count:
            if monotonic()>deadline:
                raise AssertionError("workers did not complete")
            pool.wait_for_completion(0.01)
        assert pool.available_slots(["rocksmith"])==[]
        assert sorted(pool.harvest().values())==list(range(count))
        moved=pool.available_slots(["rocksmith"])
        assert len(moved)==count and all(slot.product=="rocksmith" for slot in moved)
        assert pool.snapshot()["running_total"]==0
    finally:
        release.set()
        pool.shutdown()
