"""main.py 的 cancel_run 与 SSE payload 测试（P1-6）。

测试覆盖：
- ``POST /api/runs/{id}/cancel`` 返回的语义字段（cancelled_queued / still_running / eta_seconds）
- ``_build_events_payload`` 推送所有活跃 run + running attempt ETA
- ``_estimate_attempt_eta`` 基于历史样本的 ETA 计算
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import Base, get_db
from app.main import _build_events_payload, _estimate_attempt_eta, app
from app.models import Attempt, ProviderConfig, SuiteRun
from app.settings import Settings


def _setup_app(monkeypatch, tmp_path: Path):
    """构造一个用临时 SQLite + 临时目录的 app 测试环境。"""
    db_path = tmp_path / "test.db"
    db_url = f"sqlite:///{db_path}"
    test_engine = create_engine(
        db_url,
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    Base.metadata.create_all(test_engine)
    test_session_factory = sessionmaker(
        bind=test_engine, autoflush=False, expire_on_commit=False
    )
    monkeypatch.setattr("app.db.SessionLocal", test_session_factory)
    monkeypatch.setattr("app.db.engine", test_engine)
    monkeypatch.setattr("app.main.SessionLocal", test_session_factory)

    settings = Settings(
        data_dir=tmp_path,
        config_dir=tmp_path / "config",
        database_url=db_url,
    )
    settings.ensure_directories()
    monkeypatch.setattr("app.main.settings", settings)

    def override_get_db():
        with test_session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    return test_session_factory


def _seed_run(session_factory, *, status="queued", dry_run=False, name="test-run"):
    """插入一个 SuiteRun，返回 run_id。"""
    with session_factory() as session:
        run = SuiteRun(name=name, profile_id="pilot", status=status, dry_run=dry_run)
        session.add(run)
        session.commit()
        return run.id


def _seed_provider(session_factory, slot="m0"):
    with session_factory() as session:
        provider = ProviderConfig(
            slot=slot,
            display_name=f"M-{slot}",
            model_id=f"model-{slot}",
            api_base="https://example.com/v1",
        )
        session.add(provider)
        session.commit()
        return provider.id


def _add_attempt(
    session_factory,
    *,
    run_id,
    provider_id,
    status="queued",
    started_at=None,
    finished_at=None,
    duration_seconds=0.0,
    benchmark_id="bench",
    repeat_index=0,
    benchmark_name="Bench",
    harness="agent",
):
    with session_factory() as session:
        attempt = Attempt(
            suite_run_id=run_id,
            provider_config_id=provider_id,
            benchmark_id=benchmark_id,
            benchmark_name=benchmark_name,
            harness=harness,
            repeat_index=repeat_index,
            seed=10,
            task_count=3,
            status=status,
            started_at=started_at,
            finished_at=finished_at,
            duration_seconds=duration_seconds,
        )
        session.add(attempt)
        session.commit()
        return attempt.id


# ============================================================
# cancel_run 测试
# ============================================================


def test_cancel_run_with_only_queued_attempts(monkeypatch, tmp_path):
    """无 running attempt：所有 queued 立即 cancelled，run 直接 cancelled。"""
    session_factory = _setup_app(monkeypatch, tmp_path)
    run_id = _seed_run(session_factory, status="running")
    provider_id = _seed_provider(session_factory)
    _add_attempt(session_factory, run_id=run_id, provider_id=provider_id, status="queued")
    _add_attempt(
        session_factory,
        run_id=run_id,
        provider_id=provider_id,
        status="queued",
        repeat_index=1,
    )

    client = TestClient(app)
    resp = client.post(f"/api/runs/{run_id}/cancel")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "cancelled"
    assert body["cancelled_queued"] == 2
    assert body["still_running"] == 0
    assert body["eta_seconds"] is None
    assert "已终止" in body["message"]

    with session_factory() as session:
        run = session.get(SuiteRun, run_id)
        assert run.status == "cancelled"
        assert run.finished_at is not None


def test_cancel_run_with_running_attempts_marks_cancelling(monkeypatch, tmp_path):
    """有 running attempt：queued 转 cancelled，run 转 cancelling，返回 ETA 字段。"""
    session_factory = _setup_app(monkeypatch, tmp_path)
    run_id = _seed_run(session_factory, status="running")
    provider_id = _seed_provider(session_factory)
    # 一个 queued + 一个 running
    _add_attempt(session_factory, run_id=run_id, provider_id=provider_id, status="queued")
    _add_attempt(
        session_factory,
        run_id=run_id,
        provider_id=provider_id,
        status="running",
        started_at=datetime.now(UTC) - timedelta(seconds=10),
        repeat_index=1,
    )

    client = TestClient(app)
    resp = client.post(f"/api/runs/{run_id}/cancel")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "cancelling"
    assert body["cancelled_queued"] == 1
    assert body["still_running"] == 1
    # 无历史样本，eta_seconds 应为 None
    assert body["eta_seconds"] is None
    assert "仍在运行" in body["message"]


def test_cancel_run_eta_uses_historical_avg(monkeypatch, tmp_path):
    """有同 (provider, benchmark) 历史 completed attempt 时，ETA 基于其均值。"""
    session_factory = _setup_app(monkeypatch, tmp_path)
    run_id = _seed_run(session_factory, status="running")
    provider_id = _seed_provider(session_factory)
    # 历史 completed attempt：duration=100s（在另一个已完成的 run 上）
    old_run_id = _seed_run(session_factory, status="completed", name="old")
    _add_attempt(
        session_factory,
        run_id=old_run_id,
        provider_id=provider_id,
        status="completed",
        duration_seconds=100.0,
        finished_at=datetime.now(UTC),
    )
    # 当前 run：1 running，已跑 30s
    _add_attempt(
        session_factory,
        run_id=run_id,
        provider_id=provider_id,
        status="running",
        started_at=datetime.now(UTC) - timedelta(seconds=30),
    )

    client = TestClient(app)
    resp = client.post(f"/api/runs/{run_id}/cancel")
    body = resp.json()
    assert body["still_running"] == 1
    # ETA 应约 70s（100 - 30），允许 ±5s 误差
    assert body["eta_seconds"] is not None
    assert 65 <= body["eta_seconds"] <= 75


def test_cancel_run_eta_zero_when_overdue(monkeypatch, tmp_path):
    """已超时（elapsed > avg）时 ETA 应为 0。"""
    session_factory = _setup_app(monkeypatch, tmp_path)
    run_id = _seed_run(session_factory, status="running")
    provider_id = _seed_provider(session_factory)
    old_run_id = _seed_run(session_factory, status="completed", name="old")
    _add_attempt(
        session_factory,
        run_id=old_run_id,
        provider_id=provider_id,
        status="completed",
        duration_seconds=50.0,
        finished_at=datetime.now(UTC),
    )
    # 当前 running 已跑 100s（超过历史 avg 50s）
    _add_attempt(
        session_factory,
        run_id=run_id,
        provider_id=provider_id,
        status="running",
        started_at=datetime.now(UTC) - timedelta(seconds=100),
    )

    client = TestClient(app)
    resp = client.post(f"/api/runs/{run_id}/cancel")
    body = resp.json()
    assert body["eta_seconds"] == 0


def test_cancel_run_idempotent_on_terminal_status(monkeypatch, tmp_path):
    """已 cancelled 的 run 再次调用 cancel 应直接返回，不改状态。"""
    session_factory = _setup_app(monkeypatch, tmp_path)
    run_id = _seed_run(session_factory, status="cancelled")
    client = TestClient(app)
    resp = client.post(f"/api/runs/{run_id}/cancel")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "cancelled"


def test_cancel_run_returns_404_for_unknown_run(monkeypatch, tmp_path):
    _setup_app(monkeypatch, tmp_path)
    client = TestClient(app)
    resp = client.post("/api/runs/nonexistent/cancel")
    assert resp.status_code == 404


# ============================================================
# _build_events_payload 测试
# ============================================================


def test_events_payload_empty_when_no_active_runs(monkeypatch, tmp_path):
    """无活跃 run 时返回空列表。"""
    session_factory = _setup_app(monkeypatch, tmp_path)
    # 只插入已完成的 run
    _seed_run(session_factory, status="completed")
    payload = _build_events_payload()
    assert payload["runs"] == []
    assert "time" in payload


def test_events_payload_includes_all_active_runs(monkeypatch, tmp_path):
    """queued / running / cancelling 三种状态都应出现。"""
    session_factory = _setup_app(monkeypatch, tmp_path)
    _seed_run(session_factory, status="queued", name="r-queued")
    _seed_run(session_factory, status="running", name="r-running")
    _seed_run(session_factory, status="cancelling", name="r-cancelling")
    _seed_run(session_factory, status="completed", name="r-completed")
    _seed_run(session_factory, status="cancelled", name="r-cancelled")

    payload = _build_events_payload()
    names = [r["name"] for r in payload["runs"]]
    assert "r-queued" in names
    assert "r-running" in names
    assert "r-cancelling" in names
    assert "r-completed" not in names
    assert "r-cancelled" not in names


def test_events_payload_includes_running_attempt_eta(monkeypatch, tmp_path):
    """running attempt 应携带 elapsed_seconds 与 eta_seconds。"""
    session_factory = _setup_app(monkeypatch, tmp_path)
    run_id = _seed_run(session_factory, status="running")
    provider_id = _seed_provider(session_factory)
    # 历史 completed avg=80s
    old_run_id = _seed_run(session_factory, status="completed", name="old")
    _add_attempt(
        session_factory,
        run_id=old_run_id,
        provider_id=provider_id,
        status="completed",
        duration_seconds=80.0,
        finished_at=datetime.now(UTC),
    )
    # 当前 running：started 20s 前 → ETA 应约 60s
    _add_attempt(
        session_factory,
        run_id=run_id,
        provider_id=provider_id,
        status="running",
        started_at=datetime.now(UTC) - timedelta(seconds=20),
    )

    payload = _build_events_payload()
    assert len(payload["runs"]) == 1
    run_payload = payload["runs"][0]
    assert run_payload["status"] == "running"
    assert run_payload["counts"]["running"] == 1
    assert len(run_payload["running_attempts"]) == 1
    attempt_payload = run_payload["running_attempts"][0]
    assert attempt_payload["model"] == "M-m0"
    assert attempt_payload["benchmark_id"] == "bench"
    assert 15 <= attempt_payload["elapsed_seconds"] <= 25
    assert attempt_payload["eta_seconds"] is not None
    assert 55 <= attempt_payload["eta_seconds"] <= 65


def test_events_payload_eta_none_without_historical_samples(monkeypatch, tmp_path):
    """无历史 completed attempt 时 ETA 应为 None。"""
    session_factory = _setup_app(monkeypatch, tmp_path)
    run_id = _seed_run(session_factory, status="running")
    provider_id = _seed_provider(session_factory)
    _add_attempt(
        session_factory,
        run_id=run_id,
        provider_id=provider_id,
        status="running",
        started_at=datetime.now(UTC) - timedelta(seconds=5),
    )
    payload = _build_events_payload()
    attempt_payload = payload["runs"][0]["running_attempts"][0]
    assert attempt_payload["eta_seconds"] is None
    assert attempt_payload["elapsed_seconds"] >= 4


def test_events_payload_counts_all_attempt_statuses(monkeypatch, tmp_path):
    """counts 应聚合 run 下所有 attempt 状态。"""
    session_factory = _setup_app(monkeypatch, tmp_path)
    run_id = _seed_run(session_factory, status="running")
    provider_id = _seed_provider(session_factory)
    for status, idx in [("queued", 0), ("running", 1), ("completed", 2), ("failed", 3)]:
        _add_attempt(
            session_factory,
            run_id=run_id,
            provider_id=provider_id,
            status=status,
            repeat_index=idx,
            started_at=datetime.now(UTC) - timedelta(seconds=10) if status == "running" else None,
            finished_at=datetime.now(UTC) if status in {"completed", "failed"} else None,
        )

    payload = _build_events_payload()
    counts = payload["runs"][0]["counts"]
    assert counts["queued"] == 1
    assert counts["running"] == 1
    assert counts["completed"] == 1
    assert counts["failed"] == 1


# ============================================================
# _estimate_attempt_eta 测试
# ============================================================


def test_estimate_attempt_eta_returns_none_without_samples(monkeypatch, tmp_path):
    session_factory = _setup_app(monkeypatch, tmp_path)
    provider_id = _seed_provider(session_factory)
    with session_factory() as session:
        eta = _estimate_attempt_eta(session, provider_id, "bench", elapsed_seconds=10.0)
    assert eta is None


def test_estimate_attempt_eta_returns_remaining(monkeypatch, tmp_path):
    session_factory = _setup_app(monkeypatch, tmp_path)
    provider_id = _seed_provider(session_factory)
    # 两个历史 completed：100s + 200s → avg=150s
    old_run_id = _seed_run(session_factory, status="completed", name="old1")
    _add_attempt(
        session_factory,
        run_id=old_run_id,
        provider_id=provider_id,
        status="completed",
        duration_seconds=100.0,
        finished_at=datetime.now(UTC),
    )
    old_run_id2 = _seed_run(session_factory, status="completed", name="old2")
    _add_attempt(
        session_factory,
        run_id=old_run_id2,
        provider_id=provider_id,
        status="completed",
        duration_seconds=200.0,
        finished_at=datetime.now(UTC),
    )
    with session_factory() as session:
        eta = _estimate_attempt_eta(session, provider_id, "bench", elapsed_seconds=50.0)
    # 150 - 50 = 100
    assert eta == 100.0


def test_estimate_attempt_eta_returns_zero_when_overdue(monkeypatch, tmp_path):
    session_factory = _setup_app(monkeypatch, tmp_path)
    provider_id = _seed_provider(session_factory)
    old_run_id = _seed_run(session_factory, status="completed", name="old")
    _add_attempt(
        session_factory,
        run_id=old_run_id,
        provider_id=provider_id,
        status="completed",
        duration_seconds=30.0,
        finished_at=datetime.now(UTC),
    )
    with session_factory() as session:
        eta = _estimate_attempt_eta(session, provider_id, "bench", elapsed_seconds=60.0)
    assert eta == 0.0


def test_estimate_attempt_eta_ignores_zero_duration_samples(monkeypatch, tmp_path):
    """duration_seconds=0 的样本（异常完成）应被忽略，避免污染均值。"""
    session_factory = _setup_app(monkeypatch, tmp_path)
    provider_id = _seed_provider(session_factory)
    old_run_id = _seed_run(session_factory, status="completed", name="old")
    _add_attempt(
        session_factory,
        run_id=old_run_id,
        provider_id=provider_id,
        status="completed",
        duration_seconds=0.0,
        finished_at=datetime.now(UTC),
    )
    with session_factory() as session:
        eta = _estimate_attempt_eta(session, provider_id, "bench", elapsed_seconds=10.0)
    assert eta is None


def test_estimate_attempt_eta_scoped_to_provider_and_benchmark(monkeypatch, tmp_path):
    """ETA 应只聚合同 (provider, benchmark) 样本；其他 benchmark 不应影响。"""
    session_factory = _setup_app(monkeypatch, tmp_path)
    provider_id = _seed_provider(session_factory)
    old_run_id = _seed_run(session_factory, status="completed", name="old")
    # 不同 benchmark 的样本
    _add_attempt(
        session_factory,
        run_id=old_run_id,
        provider_id=provider_id,
        status="completed",
        duration_seconds=999.0,
        benchmark_id="other_bench",
        finished_at=datetime.now(UTC),
    )
    with session_factory() as session:
        eta = _estimate_attempt_eta(session, provider_id, "bench", elapsed_seconds=10.0)
    # 无 bench 的样本，应返回 None
    assert eta is None
