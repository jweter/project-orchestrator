"""Independent tests of the isolated benchmark and strict patch boundary."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engineering" / "free_builder_benchmark"))
from benchmark import (  # noqa: E402
    candidate_executable,
    apply_proposal,
    prepare,
    safe_relative,
    verify,
    local_ollama_proposal,
    live_supervisor,
    quiescence_verified,
    main,
    BASELINE,
)


GOOD = """import math


def snap_beats(seconds, bpm):
    if not math.isfinite(bpm) or bpm <= 0:
        raise ValueError("bpm must be positive and finite")
    step = 60.0 / bpm
    result = []
    for value in seconds:
        if not math.isfinite(value):
            raise ValueError("time must be finite")
        result.append(math.floor(max(0.0, value) / step + 0.5) * step)
    return result
"""


class TestBenchmark(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "task"
        prepare(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_baseline_is_not_accepted(self):
        result = verify(self.root)
        self.assertFalse(result["accepted"])
        self.assertEqual(result["changed_files"], [])

    def test_good_patch_passes_independent_tests(self):
        apply_proposal(self.root, json.dumps({"files": {"src/tempo.py": GOOD}}))
        result = verify(self.root)
        self.assertTrue(result["accepted"], result)
        self.assertTrue(result["tests_passed"])

    def test_unapproved_file_rejected_before_write(self):
        with self.assertRaises(ValueError):
            apply_proposal(
                self.root,
                json.dumps(
                    {"files": {"src/tempo.py": GOOD, "tests/test_tempo.py": "pass"}}
                ),
            )
        self.assertEqual(
            (self.root / "src" / "tempo.py").read_text(encoding="utf-8"), BASELINE
        )

    def test_traversal_rejected(self):
        for value in (
            "../escape.py",
            "/etc/passwd",
            r"..\escape.py",
            ".git/config",
            "src/other.py",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                safe_relative(value)

    def test_bad_behavior_fails_tests(self):
        apply_proposal(
            self.root,
            json.dumps({"files": {"src/tempo.py": "def snap_beats(a, b): return a\n"}}),
        )
        self.assertFalse(verify(self.root)["accepted"])

    def test_repeat_verification_does_not_create_untracked_bytecode(self):
        apply_proposal(self.root, json.dumps({"files": {"src/tempo.py": GOOD}}))
        self.assertTrue(verify(self.root)["accepted"])
        self.assertTrue(verify(self.root)["accepted"])

    @patch("benchmark.live_supervisor", return_value=True)
    def test_local_inference_refuses_live_supervisor(self, _running):
        with self.assertRaisesRegex(RuntimeError, "supervisor is active"):
            local_ollama_proposal("qwen2.5-coder:7b")

    @patch("benchmark.live_supervisor", return_value=False)
    @patch("benchmark.memory_gib", return_value=2.1)
    def test_local_inference_refuses_low_memory(self, _memory, _running):
        with self.assertRaisesRegex(RuntimeError, "3-GiB"):
            local_ollama_proposal("qwen2.5-coder:7b")

    def test_missing_supervisor_record_blocks(self):
        with patch.dict(os.environ, {"LOCALAPPDATA": self.tmp.name}):
            self.assertTrue(live_supervisor())

    def test_unknown_or_live_supervisor_blocks(self):
        from datetime import UTC, datetime, timedelta
        state = Path(self.tmp.name) / "ExponentialEngine" / "flow-state"
        state.mkdir(parents=True)
        heartbeat = {"heartbeat_at_utc": (datetime.now(UTC) - timedelta(minutes=10)).isoformat(),
                     "status": "RUNNING_CURRENT", "process_instance_id": "instance"}
        worker = {"pid": 123, "instance_id": "instance", "process_start_fingerprint": "windows:123"}
        (state / "supervisor-generation-heartbeat.json").write_text(json.dumps(heartbeat))
        (state / "supervisor-process-instance.json").write_text(json.dumps(
            {"process_instance_id": "instance", "worker": worker}))
        with patch.dict(os.environ, {"LOCALAPPDATA": self.tmp.name}):
            for liveness in ("ALIVE", "UNKNOWN", "DEAD"):
                with patch("project_orchestrator.recovery_manager.worker_liveness", return_value=liveness):
                    self.assertEqual(live_supervisor(), liveness != "DEAD")
            worker.pop("process_start_fingerprint")
            (state / "supervisor-process-instance.json").write_text(json.dumps(
                {"process_instance_id": "instance", "worker": worker}))
            self.assertTrue(live_supervisor())

    @patch("benchmark.live_supervisor", return_value=False)
    def test_quiescence_requires_owner_hold_and_exact_empty_pool(self, _running):
        state = Path(self.tmp.name) / "lease"
        state.mkdir()
        path = state / "runtime-leases.json"
        caps = {"resource:ollama": 1, "native-windows": 6, "laptop-actor": 6, "resource:unreal": 1}
        pool = {"schema_version": 2, "leases": [], "capacities": caps, "running": dict.fromkeys(caps, 0)}
        with patch.dict(os.environ, {"LOCALAPPDATA": self.tmp.name, "EXPONENTIAL_ENGINE_STATE": str(state)}):
            with patch("project_orchestrator.human_ownership.owner_control_status", return_value="OWNER_CONTROL_ACTIVE"):
                self.assertFalse(quiescence_verified())
                path.write_text(json.dumps(pool))
                self.assertTrue(quiescence_verified())
                pool["leases"] = [{"worker_id": "active"}]
                path.write_text(json.dumps(pool))
                self.assertFalse(quiescence_verified())
            with patch("project_orchestrator.human_ownership.owner_control_status", return_value="AUTHORIZED"):
                self.assertFalse(quiescence_verified())

    @patch("benchmark.live_supervisor", return_value=False)
    @patch("benchmark.memory_gib", return_value=8)
    @patch("benchmark.quiescence_verified", return_value=False)
    @patch("benchmark._pinned_lease_contract_verified")
    def test_unknown_quiescence_never_calls_model(self, contract, _quiet, _memory, _running):
        with self.assertRaisesRegex(RuntimeError, "Isolated owner-held"):
            local_ollama_proposal("model", isolated_session_confirmed=True)
        contract.assert_not_called()

    def test_benchmark_proposal_fences_dispatch_and_quarantines_ambiguous_completion(self):
        from project_orchestrator.runtime_leases import RuntimeLeasePool, BENCHMARK_WORKER_ID
        from project_orchestrator.iron_god_local_model import ModelCancelled, OllamaClient
        model, digest = "qwen2.5-coder:7b", "a"*64
        for failure in (None, "old_release", "wrong_digest", "cancelled", "no_done", "unload_failed", "idle_unknown", "listener_changed"):
            with self.subTest(failure=failure):
                pool = RuntimeLeasePool({"resource:ollama": 1},
                                        Path(self.tmp.name) / f"leases-{failure}.json")
                calls = []
                def generate(client, name, prompt, **kwargs):
                    self.assertEqual(pool.running("resource:ollama"), 1)
                    row = pool.snapshot()["leases"][0]
                    receipt = pool.state_path.parent / "benchmark-receipts" / (row["lease_id"] + ".json")
                    self.assertEqual(json.loads(receipt.read_text())["stage"], "DISPATCHED")
                    self.assertIsNone(kwargs["should_abort"]())
                    calls.append("generate")
                    if failure == "cancelled":
                        raise ModelCancelled("owner changed")
                    return {"done": failure != "no_done", "model": model, "response": "proposal"}
                def unload(client, name, **kwargs):
                    calls.append("unload")
                    return failure != "unload_failed"
                def loaded(client):
                    if failure == "idle_unknown" and "generate" in calls:
                        raise OSError("unverified server")
                    return []
                def guarded(prompt, **kwargs):
                    client = kwargs["client"]
                    try:
                        return client.generate(model, prompt, should_abort=kwargs["should_abort"])
                    finally:
                        client.unload(model)
                with (
                    patch("benchmark.live_supervisor", return_value=False),
                    patch("benchmark.memory_gib", return_value=9),
                    patch("benchmark.quiescence_verified", return_value=True),
                    patch("benchmark._pinned_lease_contract_verified", return_value=failure != "old_release"),
                    patch("benchmark._model_digest", return_value="b"*64 if failure == "wrong_digest" else digest),
                    patch("project_orchestrator.benchmark_boot_evidence.native_ollama_listener",
                          side_effect=[(1, "123"), (2, "456") if failure == "listener_changed" else (1, "123")]),
                    patch("project_orchestrator.benchmark_boot_evidence.snapshot", return_value={
                        "machine": "a"*64, "boot_id": "b"*32, "event_id": 1, "boot_type": 0,
                        "boot_at": 10, "observed_at": 20}),
                    patch("project_orchestrator.iron_god_canon_lane.default_lease_pool", return_value=pool),
                    patch("project_orchestrator.iron_god_local_model.guarded_generate", side_effect=guarded),
                    patch.object(OllamaClient, "generate", generate),
                    patch.object(OllamaClient, "unload", unload),
                    patch.object(OllamaClient, "loaded", loaded),
                ):
                    if failure is None:
                        self.assertEqual(local_ollama_proposal(model, isolated_session_confirmed=True,
                                                               model_digest=digest), "proposal")
                    else:
                        with self.assertRaises((RuntimeError, OSError)):
                            local_ollama_proposal(model, isolated_session_confirmed=True, model_digest=digest)
                retained = failure in {"cancelled", "no_done", "unload_failed", "idle_unknown"}
                self.assertEqual(pool.running("resource:ollama"), int(retained))
                if failure in {"old_release", "wrong_digest", "listener_changed"}:
                    self.assertNotIn("generate", calls)
                if retained:
                    self.assertEqual(pool.snapshot()["leases"][0]["worker_id"], BENCHMARK_WORKER_ID)

    def test_recovery_refuses_unconfirmed_session_and_rechecks_authority(self):
        from benchmark import recover_benchmark_reservation
        with patch("benchmark.quiescence_verified", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "Explicit isolated"):
                recover_benchmark_reservation("a"*32)
            with patch("benchmark._pinned_lease_contract_verified", return_value=True):
                with self.assertRaisesRegex(RuntimeError, "RECOVERY_AUTHORITY_UNVERIFIED"):
                    recover_benchmark_reservation("a"*32, isolated_session_confirmed=True)

    @patch("benchmark.local_ollama_proposal", return_value='{"files":{"src/tempo.py":"untrusted"}}')
    @patch("benchmark.verify")
    def test_local_patch_only_writes_unexecuted_proposal(self, verify_mock, inference):
        proposal = Path(self.tmp.name) / "proposal.json"
        self.assertEqual(main(["local-patch", "--workspace", str(self.root), "--proposal", str(proposal),
                              "--isolated-session-confirmed"]), 0)
        self.assertEqual(proposal.read_text(), inference.return_value)
        self.assertEqual((self.root / "src" / "tempo.py").read_text(), BASELINE)
        verify_mock.assert_not_called()

    @patch("benchmark.shutil.which", return_value=None)
    def test_isolated_tool_executable_discovered_without_path_changes(self, _which):
        local = Path(self.tmp.name) / "local"
        cli = (
            local
            / "IronGodBuilderBench"
            / "tools"
            / "pi"
            / "node_modules"
            / ".bin"
            / "pi.cmd"
        )
        cli.parent.mkdir(parents=True)
        cli.write_text("@echo off\n", encoding="utf-8")
        with patch.dict(os.environ, {"LOCALAPPDATA": str(local)}):
            self.assertEqual(candidate_executable("pi", "pi"), str(cli))

    def test_unknown_keys_are_rejected(self):
        with self.assertRaises(ValueError):
            apply_proposal(
                self.root, '{"files":{"src/tempo.py":"x"},"shell":"del C:/"}'
            )

    def test_untracked_outside_file_fails_acceptance(self):
        apply_proposal(self.root, json.dumps({"files": {"src/tempo.py": GOOD}}))
        (self.root / "extra.py").write_text("x=1\n", encoding="utf-8")
        self.assertEqual(verify(self.root)["unexpected_files"], ["extra.py"])
        self.assertFalse(verify(self.root)["accepted"])


if __name__ == "__main__":
    unittest.main()
