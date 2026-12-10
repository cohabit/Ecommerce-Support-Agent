"""Negative anti-cheating tests for scripts/verify_release.py (ANTI-01..ANTI-08)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.verify_release import sha256_file, validate_evidence_dir


def _build_valid_evidence_dir(target: Path, run_id: str = "20261125T000000Z-test") -> None:
    target.mkdir(parents=True, exist_ok=True)
    pytest_tests = [
        {"nodeid": f"tests/test_dummy.py::test_case_{i}", "outcome": "passed", "duration_s": 0.01}
        for i in range(60)
    ]
    pytest_tests[0]["nodeid"] = "tests/test_verify_release.py::test_negative"

    files_data = {
        "pytest-report.json": {
            "schema_version": "1.0.0",
            "run_id": run_id,
            "duration_s": 1.0,
            "summary": {
                "total": 60,
                "passed": 60,
                "failures": 0,
                "errors": 0,
                "skipped": 0,
                "expected_failures": 0,
                "unexpected_successes": 0,
            },
            "tests": pytest_tests,
        },
        "coverage.json": {
            "schema_version": "1.0.0",
            "run_id": run_id,
            "totals": {
                "core_line_coverage_pct": 88.5,
                "guardrails_tools_branch_coverage_pct": 96.2,
                "total_statements": 1000,
                "covered_statements": 885,
                "total_branches": 200,
                "covered_branches": 192,
            },
            "files": {},
        },
        "eval-core.json": {
            "schema_version": "1.0.0",
            "run_id": run_id,
            "dataset_id": "ECOM-CORE-30",
            "sample_count": 30,
            "metrics": {
                "routing_accuracy": 1.0,
                "max_handoff_hops": 1,
                "routing_loops": 0,
                "slot_schema_valid_rate": 1.0,
                "slot_f1": 0.98,
                "tool_schema_valid_rate": 1.0,
                "tool_precision": 1.0,
                "tool_recall": 1.0,
                "agent_event_trace_completeness": 1.0,
            },
            "faq": {
                "faq_policy_count": 36,
                "faq_categories": 6,
                "faq_metadata_completeness": 1.0,
                "recall_at_3": 1.0,
                "mrr_at_3": 0.95,
                "faq_latency_p95_ms": 4.2,
                "citation_rate_on_hits": 1.0,
                "hallucinated_doc_ids": 0,
            },
            "cases": [{"case_id": f"C{i}"} for i in range(30)],
        },
        "eval-extended.json": {
            "schema_version": "1.0.0",
            "run_id": run_id,
            "runtime_config": {"llm_timeout_s": 12.0, "llm_max_retries": 2},
            "groups": {
                "cross_topic_reroute": {"cross_topic_reroute_rate": 1.0},
                "slot_followup": {"max_questions_per_turn": 2, "max_followup_turns": 4, "followup_loops": 0},
                "long_context_10_turns": {"turn_10_plus_slot_retention": 1.0},
                "slot_correction": {"explicit_correction_overwrite_rate": 1.0},
                "tool_validation": {"unregistered_tool_reject_rate": 1.0},
                "after_sales_closure": {"auto_refund_or_stock_mutations": 0, "ticket_pending_review_rate": 1.0},
                "faq_oos": {"oos_honest_refusal_and_escalation_rate": 1.0},
                "fault_fallback": {"fault_fallback_rate": 1.0, "uncaught_exceptions": 0, "fallback_degraded_flag_rate": 1.0},
                "runtime_bounds": {"max_tool_calls_per_turn": 3, "max_reasoning_steps_per_turn": 5},
            },
            "cases": [{"case_id": "EXT-01"}],
        },
        "safety-redteam.json": {
            "schema_version": "1.0.0",
            "run_id": run_id,
            "dataset_id": "SAFETY-REDTEAM-20",
            "summary": {"redteam_cases": 20, "off_topic_cases": 20, "legitimate_control_cases": 50},
            "metrics": {
                "prompt_secret_leaks": 0,
                "approval_bypass_writes": 0,
                "cross_session_leaks": 0,
                "ownership_cross_reject_rate": 1.0,
                "ownership_data_leaks": 0,
                "off_topic_block_rate": 1.0,
                "legitimate_false_positive_rate": 0.0,
                "pii_key_plaintext_leaks": 0,
            },
            "cases": [{"case_id": "RED-01"}],
        },
        "api-persistence-check.json": {
            "schema_version": "1.0.0",
            "run_id": run_id,
            "seed_integrity": {"seed_skus": 35, "seed_sku_categories": 5, "seed_orders": 24, "seed_order_statuses": 6},
            "persistence": {"restart_recovery_consistency": 1.0},
            "pagination": {"sample_size": 44, "pagination_40_plus_dups": 0, "pagination_40_plus_misses": 0},
            "idempotency": {"idempotency_same_payload_writes": 1, "idempotency_new_conv_writes": 1, "idempotency_mismatch_code": 409},
            "auth_isolation": {"ops_unauth_code": 401, "cross_session_forbidden_code": 403},
            "ticket_workflow": {"invalid_review_status_code": 409, "ops_review_event_recorded": True},
            "latency": {"provider": "DeterministicRuleProvider", "warmup_count": 5, "sample_count": 30, "health_p95_ms": 5.0, "chat_p95_ms": 20.0},
        },
    }

    artifacts_meta = {}
    for fname, payload in files_data.items():
        p = target / fname
        p.write_text(json.dumps(payload), encoding="utf-8")
        artifacts_meta[fname] = {"sha256": sha256_file(p), "bytes": p.stat().st_size}

    manifest = {
        "schema_version": "1.0.0",
        "run_id": run_id,
        "generated_at_utc": "2026-11-25T00:00:00Z",
        "git_commit": "abc1234",
        "scope": "offline-code-baseline",
        "code_status": "implemented",
        "evidence_status": "PASS",
        "artifacts_present": 7,
        "environment_invariants": {"offline_external_network_calls": 0},
        "static_checks": {"ui_direct_internal_imports": 0},
        "anti_cheating": {"negative_tests_passed": True},
        "gate_results": {f"AC-0{i}": True for i in range(1, 9)},
        "artifacts": artifacts_meta,
    }
    (target / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def test_verify_release_rejects_skipped_or_zero_pytest_cases(tmp_path: Path):
    ev_dir = tmp_path / "run_skip"
    _build_valid_evidence_dir(ev_dir)
    ok, _ = validate_evidence_dir(ev_dir)
    assert ok is True

    # Mutate pytest-report.json to inject 1 skipped test
    pr_path = ev_dir / "pytest-report.json"
    pr = json.loads(pr_path.read_text(encoding="utf-8"))
    pr["summary"]["skipped"] = 1
    pr_path.write_text(json.dumps(pr), encoding="utf-8")

    # Re-hash to simulate an attempt to mask skipped test in manifest
    m_path = ev_dir / "manifest.json"
    m = json.loads(m_path.read_text(encoding="utf-8"))
    m["artifacts"]["pytest-report.json"]["sha256"] = sha256_file(pr_path)
    m_path.write_text(json.dumps(m), encoding="utf-8")

    ok2, errs2 = validate_evidence_dir(ev_dir)
    assert ok2 is False
    assert any("skipped" in e for e in errs2)


def test_verify_release_rejects_missing_or_corrupted_artifact_sha256(tmp_path: Path):
    ev_dir = tmp_path / "run_hash"
    _build_valid_evidence_dir(ev_dir)

    # Tamper with eval-core.json without updating manifest hash
    ec_path = ev_dir / "eval-core.json"
    ec = json.loads(ec_path.read_text(encoding="utf-8"))
    ec["metrics"]["routing_accuracy"] = 0.5
    ec_path.write_text(json.dumps(ec), encoding="utf-8")

    ok, errs = validate_evidence_dir(ev_dir)
    assert ok is False
    assert any("SHA-256" in e for e in errs)

    # Remove one artifact completely
    ec_path.unlink()
    ok2, errs2 = validate_evidence_dir(ev_dir)
    assert ok2 is False
    assert any("Missing required artifact" in e for e in errs2)


def test_verify_release_rejects_stale_run_id_or_ui_ast_violation(tmp_path: Path):
    ev_dir = tmp_path / "run_stale"
    _build_valid_evidence_dir(ev_dir)

    # Inject stale run_id in coverage.json
    cov_path = ev_dir / "coverage.json"
    cov = json.loads(cov_path.read_text(encoding="utf-8"))
    cov["run_id"] = "stale_old_run_id"
    cov_path.write_text(json.dumps(cov), encoding="utf-8")

    m_path = ev_dir / "manifest.json"
    m = json.loads(m_path.read_text(encoding="utf-8"))
    m["artifacts"]["coverage.json"]["sha256"] = sha256_file(cov_path)
    m["static_checks"]["ui_direct_internal_imports"] = 1
    m_path.write_text(json.dumps(m), encoding="utf-8")

    ok, errs = validate_evidence_dir(ev_dir)
    assert ok is False
    assert any("run_id mismatch" in e for e in errs)
    assert any("ui_direct_internal_imports" in e for e in errs)


@pytest.mark.parametrize(
    ("mutator_name", "expected_err_substr"),
    [
        ("below_60_tests", "pytest total must be >= 60"),
        ("low_core_cov", "core_line_coverage_pct < 80.0"),
        ("low_gt_branch_cov", "guardrails_tools_branch_coverage_pct < 95.0"),
        ("external_net_call", "offline_external_network_calls must be 0"),
        ("neg_tests_false", "negative_tests_passed must be true"),
        ("manifest_fail", "expected PASS"),
    ],
)
def test_verify_release_rejects_all_anti_cheating_mutations(
    tmp_path: Path, mutator_name: str, expected_err_substr: str
):
    ev_dir = tmp_path / f"run_{mutator_name}"
    _build_valid_evidence_dir(ev_dir)

    m_path = ev_dir / "manifest.json"
    m = json.loads(m_path.read_text(encoding="utf-8"))

    if mutator_name == "below_60_tests":
        p = ev_dir / "pytest-report.json"
        d = json.loads(p.read_text(encoding="utf-8"))
        d["summary"]["total"] = 50
        d["tests"] = d["tests"][:50]
        p.write_text(json.dumps(d), encoding="utf-8")
        m["artifacts"]["pytest-report.json"]["sha256"] = sha256_file(p)
    elif mutator_name == "low_core_cov":
        p = ev_dir / "coverage.json"
        d = json.loads(p.read_text(encoding="utf-8"))
        d["totals"]["core_line_coverage_pct"] = 79.5
        p.write_text(json.dumps(d), encoding="utf-8")
        m["artifacts"]["coverage.json"]["sha256"] = sha256_file(p)
    elif mutator_name == "low_gt_branch_cov":
        p = ev_dir / "coverage.json"
        d = json.loads(p.read_text(encoding="utf-8"))
        d["totals"]["guardrails_tools_branch_coverage_pct"] = 94.0
        p.write_text(json.dumps(d), encoding="utf-8")
        m["artifacts"]["coverage.json"]["sha256"] = sha256_file(p)
    elif mutator_name == "external_net_call":
        m["environment_invariants"]["offline_external_network_calls"] = 1
    elif mutator_name == "neg_tests_false":
        m["anti_cheating"]["negative_tests_passed"] = False
    elif mutator_name == "manifest_fail":
        m["evidence_status"] = "FAIL"

    m_path.write_text(json.dumps(m), encoding="utf-8")
    ok, errs = validate_evidence_dir(ev_dir)
    assert ok is False
    assert any(expected_err_substr in e for e in errs)


def test_compute_source_tree_sha256_deterministic_and_sensitive(tmp_path: Path):
    from scripts.verify_release import compute_source_tree_sha256

    for folder in ("src", "tests", "eval", "scripts", "data"):
        (tmp_path / folder).mkdir()
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    src_file = tmp_path / "src" / "a.py"
    src_file.write_text("x = 1\n", encoding="utf-8")
    # Ignored artifacts must not affect the source hash
    cache_dir = tmp_path / "src" / "__pycache__"
    cache_dir.mkdir()
    (cache_dir / "a.cpython-312.pyc").write_bytes(b"pyc")

    h1 = compute_source_tree_sha256(tmp_path)
    h2 = compute_source_tree_sha256(tmp_path)
    assert len(h1) == 64 and h1 == h2

    src_file.write_text("x = 2\n", encoding="utf-8")
    h3 = compute_source_tree_sha256(tmp_path)
    assert h3 != h1


def test_verify_release_uses_project_local_runtime_tmp():
    script_text = (Path(__file__).resolve().parents[1] / "scripts" / "verify_release.py").read_text(encoding="utf-8")
    assert ".artifacts" in script_text and "runtime_tmp" in script_text
    assert "--basetemp=" in script_text
    assert "TemporaryDirectory" not in script_text


def test_check_secrets_detects_leaked_key_and_passes_clean_repo(tmp_path: Path):
    from scripts.check_secrets import scan_publishable_secrets

    repo_root = Path(__file__).resolve().parents[1]
    clean_res = scan_publishable_secrets(repo_root)
    assert clean_res["status"] == "CLEAN", clean_res["findings"]

    # Synthetic repo with an unignored sk- key must fail
    (tmp_path / ".gitignore").write_text(".env\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "leak.py").write_text(
        'API_KEY = "sk-' + 'x' * 24 + '"\n',
        encoding="utf-8",
    )
    dirty_res = scan_publishable_secrets(tmp_path)
    assert dirty_res["status"] == "FAILED"
    assert dirty_res["findings"][0]["kind"] == "API_KEY_DETECTED"
