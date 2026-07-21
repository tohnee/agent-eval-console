"""Tests for the CSV export endpoint (METHODOLOGY §7.3 reporting compliance)."""
import csv
import io
import json

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db import Base
from app.main import export_run
from app.models import Attempt, ProviderConfig, SuiteRun


def _seed_run(session: Session) -> tuple[str, ProviderConfig]:
    provider = ProviderConfig(
        slot="gpt",
        display_name="GPT-5.6 Sol",
        model_id="gpt-5.6-sol",
        api_base="https://api.openai.com/v1",
    )
    snapshot = {
        "profile": {
            "index_name": "Test Index",
            "protocol": "test_protocol_v1",
            "benchmarks": [
                {"id": "a", "weight": 1.0},
            ],
        },
        "benchmarks": [{"id": "a", "name": "A", "category": "coding"}],
    }
    run = SuiteRun(
        name="run",
        profile_id="test",
        status="completed",
        config_snapshot_json=json.dumps(snapshot),
    )
    session.add_all([provider, run])
    session.flush()
    attempt = Attempt(
        suite_run_id=run.id,
        provider_config_id=provider.id,
        benchmark_id="a",
        benchmark_name="A",
        harness="mini-swe-agent",
        repeat_index=0,
        seed=1,
        task_count=2,
        status="completed",
        score=0.5,
        solved=1,
        total=2,
        reward_vector_json=json.dumps([1.0, 0.0]),
        estimated_cost_usd=0.01,
        duration_seconds=12.0,
        input_tokens=100,
        output_tokens=20,
        dataset_revision="abc123def456",
        runner_version="pier 1.4.0",
    )
    session.add(attempt)
    session.commit()
    return run.id, provider


def test_csv_export_contains_methodology_required_fields():
    """METHODOLOGY §7.3 mandates dataset SHA, runner version, model id and run date
    in the exported CSV. Verify all of these surface in the header and rows."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        run_id, provider = _seed_run(session)
        response = export_run(run_id, session)

    body = b"".join(response.body_iterator).decode("utf-8")
    reader = csv.reader(io.StringIO(body))
    header = next(reader)
    # Required top-level fields per METHODOLOGY §7.3.
    for required in (
        "model_id",
        "protocol",
        "index_name",
        "run_id",
        "run_status",
        "run_created_at",
        "cost_usd",
        "coverage",
        "index_score",
    ):
        assert required in header, f"CSV header missing required field: {required}"
    # Per-benchmark columns must include dataset SHA + runner version.
    assert "a_dataset_revision" in header, "CSV missing per-benchmark dataset_revision"
    assert "a_runner_version" in header, "CSV missing per-benchmark runner_version"
    assert "a_ci_low" in header and "a_ci_high" in header, "CSV missing Wilson CI columns"
    assert "a_error_types" in header, "CSV missing per-benchmark error_types breakdown"

    row = next(reader)
    assert row[header.index("model_id")] == "gpt-5.6-sol"
    assert row[header.index("protocol")] == "test_protocol_v1"
    assert row[header.index("run_status")] == "completed"
    assert row[header.index("run_created_at")], "run_created_at must be non-empty"
    assert row[header.index("a_dataset_revision")] == "abc123def456"
    assert row[header.index("a_runner_version")] == "pier 1.4.0"
    # Wilson CI columns should be numeric (between 0 and 100).
    ci_low = float(row[header.index("a_ci_low")])
    ci_high = float(row[header.index("a_ci_high")])
    assert 0.0 <= ci_low <= ci_high <= 100.0


def test_csv_export_records_error_type_distribution():
    """Failed attempts should surface their error_type in the CSV so reviewers can
    see auth/limit/timeout failures without re-querying the API."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        provider = ProviderConfig(
            slot="gpt",
            display_name="Model",
            model_id="model",
            api_base="https://example.com/v1",
        )
        snapshot = {
            "profile": {"index_name": "T", "protocol": "p", "benchmarks": [{"id": "a", "weight": 1.0}]},
            "benchmarks": [{"id": "a", "name": "A", "category": "coding"}],
        }
        run = SuiteRun(name="r", profile_id="t", status="completed_with_errors",
                       config_snapshot_json=json.dumps(snapshot))
        session.add_all([provider, run])
        session.flush()
        for status, error_type in (("completed", ""), ("failed", "provider_auth"),
                                   ("failed", "rate_limit")):
            session.add(Attempt(
                suite_run_id=run.id,
                provider_config_id=provider.id,
                benchmark_id="a",
                benchmark_name="A",
                harness="h",
                repeat_index=0,
                seed=1,
                task_count=1,
                status=status,
                score=1.0 if status == "completed" else None,
                solved=1 if status == "completed" else 0,
                total=1,
                reward_vector_json="[1.0]" if status == "completed" else "[]",
                error_type=error_type,
            ))
        session.commit()
        response = export_run(run.id, session)

    body = b"".join(response.body_iterator).decode("utf-8")
    reader = csv.reader(io.StringIO(body))
    header = next(reader)
    row = next(reader)
    error_str = row[header.index("a_error_types")]
    assert "provider_auth:1" in error_str
    assert "rate_limit:1" in error_str
