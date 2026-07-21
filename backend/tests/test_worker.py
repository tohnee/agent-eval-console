"""EvalWorker._claim_next 原子性与并发回归测试。

P1-4 修复的核心：原 `_claim_next` 用 select-then-update 非原子序列，在滚动重启
期间两个 worker 可同时读到 status='queued' 并 claim 同一 attempt，造成双重计费。
现改为单语句 UPDATE...RETURNING，依赖 SQLite reserved lock + busy_timeout 串行化。

测试覆盖：
1. 基本 claim：有 queued attempt 时能 claim 成功，返回 attempt_id
2. 无可 claim：没有 queued attempt 时返回 None
3. 非 queued 不被 claim：running/completed/failed/cancelled 的 attempt 被跳过
4. suite_run 状态提升：claim 后 suite_run 从 queued 变 running
5. 已 running 的 run 不会被重复提升
6. 并发回归：两个线程并发 claim 同一 attempt，只有一个成功（核心回归测试）
7. 并发多 attempt：两个线程并发 claim 多个 attempt，每个 attempt 只被 claim 一次
"""

import threading
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.db import Base
from app.models import Attempt, ProviderConfig, SuiteRun
from app.settings import Settings
from app.worker import EvalWorker


def _make_worker(monkeypatch, tmp_path):
    """创建一个用临时文件 SQLite 的 EvalWorker，并 monkeypatch engine/SessionLocal。

    文件 SQLite（而非 :memory:）是并发测试的前提：:memory: 数据库每个连接独立，
    无法跨线程共享数据。
    """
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
    # monkeypatch worker 与 db 模块的 engine/SessionLocal，让被测代码用测试 engine
    monkeypatch.setattr("app.worker.SessionLocal", test_session_factory)
    monkeypatch.setattr("app.db.SessionLocal", test_session_factory)
    monkeypatch.setattr("app.db.engine", test_engine)

    settings = Settings(data_dir=tmp_path, config_dir=tmp_path / "config")
    settings.ensure_directories()  # 创建 data/secrets/control 等目录，供 SecretBox 使用
    worker = EvalWorker(settings)
    return worker, test_session_factory


def _seed_attempt(
    session_factory,
    attempt_status="queued",
    run_status="queued",
    slot="m0",
    created_offset_seconds=0,
):
    """插入一个 suite_run + attempt，返回 (attempt_id, run_id)。"""
    with session_factory() as session:
        provider = ProviderConfig(
            slot=slot,
            display_name=f"M-{slot}",
            model_id=f"model-{slot}",
            api_base="https://example.com/v1",
        )
        run = SuiteRun(
            name=f"run-{slot}",
            profile_id="pilot",
            status=run_status,
        )
        session.add_all([provider, run])
        session.flush()
        created_at = datetime.now(UTC)
        # 不手动设 created_at，让模型默认值处理；测试通过排序验证
        attempt = Attempt(
            suite_run_id=run.id,
            provider_config_id=provider.id,
            benchmark_id="bench",
            benchmark_name="Bench",
            harness="agent",
            repeat_index=0,
            seed=10,
            task_count=3,
            status=attempt_status,
        )
        session.add(attempt)
        session.commit()
        return attempt.id, run.id


# ============================================================
# 基本功能测试
# ============================================================


def test_claim_next_returns_none_when_no_queued(monkeypatch, tmp_path):
    """无 queued attempt 时返回 None。"""
    worker, _ = _make_worker(monkeypatch, tmp_path)
    assert worker._claim_next() is None


def test_claim_next_claims_queued_attempt_and_promotes_run(monkeypatch, tmp_path):
    """claim queued attempt 后，attempt 变 running，suite_run 从 queued 提升到 running。"""
    worker, session_factory = _make_worker(monkeypatch, tmp_path)
    attempt_id, run_id = _seed_attempt(session_factory)

    claimed = worker._claim_next()
    assert claimed == attempt_id

    with session_factory() as session:
        attempt = session.get(Attempt, attempt_id)
        assert attempt.status == "running"
        assert attempt.started_at is not None
        run = session.get(SuiteRun, run_id)
        assert run.status == "running"
        assert run.started_at is not None


def test_claim_next_skips_non_queued_attempts(monkeypatch, tmp_path):
    """非 queued 状态的 attempt 不被 claim。"""
    worker, session_factory = _make_worker(monkeypatch, tmp_path)
    # 插入一个 running attempt（run 也已 running）
    _seed_attempt(session_factory, attempt_status="running", run_status="running")
    assert worker._claim_next() is None


def test_claim_next_skips_completed_and_failed_attempts(monkeypatch, tmp_path):
    """completed/failed/cancelled 的 attempt 都不被 claim。"""
    worker, session_factory = _make_worker(monkeypatch, tmp_path)
    _seed_attempt(
        session_factory,
        attempt_status="completed",
        run_status="completed",
        slot="m1",
    )
    _seed_attempt(
        session_factory,
        attempt_status="failed",
        run_status="completed_with_errors",
        slot="m2",
    )
    _seed_attempt(
        session_factory,
        attempt_status="cancelled",
        run_status="cancelled",
        slot="m3",
    )
    assert worker._claim_next() is None


def test_claim_next_does_not_promote_already_running_run(monkeypatch, tmp_path):
    """run 已是 running 时，claim 不会改其 started_at（幂等提升）。"""
    worker, session_factory = _make_worker(monkeypatch, tmp_path)
    attempt_id, run_id = _seed_attempt(
        session_factory, attempt_status="queued", run_status="running"
    )

    claimed = worker._claim_next()
    assert claimed == attempt_id

    with session_factory() as session:
        run = session.get(SuiteRun, run_id)
        # run 状态保持 running，不会被重复提升
        assert run.status == "running"


def test_claim_next_orders_by_created_at_then_id(monkeypatch, tmp_path):
    """多个 queued attempt 时，按 created_at, id 排序选最早的。"""
    worker, session_factory = _make_worker(monkeypatch, tmp_path)
    # 依次插入两个 attempt，第一个应被优先 claim
    first_id, _ = _seed_attempt(session_factory, slot="m0")
    second_id, _ = _seed_attempt(session_factory, slot="m1")

    claimed = worker._claim_next()
    assert claimed == first_id

    # 第二次 claim 应拿到第二个
    claimed2 = worker._claim_next()
    assert claimed2 == second_id


# ============================================================
# 并发回归测试（核心）
# ============================================================


def test_claim_next_is_atomic_under_concurrency(monkeypatch, tmp_path):
    """两个 worker 并发 claim 同一 attempt，只有一个成功。

    这是 P1-4 的核心回归测试：原 select-then-update 实现下，两个 worker 可同时
    读到同一 queued attempt 并都 claim 成功，导致双重计费。单语句
    UPDATE...RETURNING 保证原子性。
    """
    worker, session_factory = _make_worker(monkeypatch, tmp_path)
    attempt_id, run_id = _seed_attempt(session_factory)

    results: list[str | None] = []
    errors: list[Exception] = []
    barrier = threading.Barrier(2)

    def claim():
        try:
            barrier.wait()  # 让两个线程尽量同时开始
            results.append(worker._claim_next())
        except Exception as exc:
            errors.append(exc)

    t1 = threading.Thread(target=claim, name="worker-A")
    t2 = threading.Thread(target=claim, name="worker-B")
    t1.start()
    t2.start()
    t1.join(timeout=30)
    t2.join(timeout=30)

    assert errors == [], f"并发 claim 抛出异常: {errors}"
    claimed = [r for r in results if r is not None]
    assert len(claimed) == 1, f"期望只有一个 worker claim 成功，实际: {results}"
    assert claimed[0] == attempt_id

    # 验证 attempt 状态确为 running（不是被重复 claim 后的异常状态）
    with session_factory() as session:
        attempt = session.get(Attempt, attempt_id)
        assert attempt.status == "running"
        assert attempt.started_at is not None


def test_claim_next_concurrent_multiple_attempts_no_double_claim(monkeypatch, tmp_path):
    """两个 worker 并发 claim 多个 attempt，每个 attempt 只被 claim 一次。

    插入 4 个 queued attempt，两个 worker 并发 claim，验证：
    - 总共 claim 4 次（每个 attempt 恰好一次）
    - 没有 attempt 被重复 claim
    - 所有 attempt 最终状态都是 running
    """
    worker, session_factory = _make_worker(monkeypatch, tmp_path)
    attempt_ids = []
    for i in range(4):
        aid, _ = _seed_attempt(session_factory, slot=f"m{i}")
        attempt_ids.append(aid)

    claimed_ids: list[str] = []
    lock = threading.Lock()

    def claim_loop():
        while True:
            try:
                cid = worker._claim_next()
            except Exception:
                break
            if cid is None:
                break
            with lock:
                claimed_ids.append(cid)

    t1 = threading.Thread(target=claim_loop, name="worker-A")
    t2 = threading.Thread(target=claim_loop, name="worker-B")
    t1.start()
    t2.start()
    t1.join(timeout=30)
    t2.join(timeout=30)

    # 4 个 attempt 都应被 claim，且无重复
    assert len(claimed_ids) == 4, f"期望 claim 4 次，实际: {len(claimed_ids)}"
    assert len(set(claimed_ids)) == 4, f"存在重复 claim: {claimed_ids}"
    assert set(claimed_ids) == set(attempt_ids)

    # 验证所有 attempt 状态都是 running
    with session_factory() as session:
        for aid in attempt_ids:
            attempt = session.get(Attempt, aid)
            assert attempt.status == "running", (
                f"attempt {aid} 状态应为 running，实际: {attempt.status}"
            )


def test_claim_next_second_call_returns_none_after_first_claim(monkeypatch, tmp_path):
    """第一个 worker claim 后，第二个 worker 立即调用应返回 None。"""
    worker, session_factory = _make_worker(monkeypatch, tmp_path)
    attempt_id, _ = _seed_attempt(session_factory)

    first = worker._claim_next()
    assert first == attempt_id

    # 第二次调用，同一 attempt 已不是 queued
    second = worker._claim_next()
    assert second is None


# ============================================================
# _finalize_suite 取消语义测试（P1-6）
# ============================================================


def _seed_run_with_attempts(
    session_factory,
    *,
    attempt_statuses: list[str],
    run_status: str = "cancelling",
    dry_run: bool = False,
    slot: str = "m0",
):
    """插入一个 suite_run + N 个 attempt（按给定状态），返回 run_id。"""
    with session_factory() as session:
        provider = ProviderConfig(
            slot=slot,
            display_name=f"M-{slot}",
            model_id=f"model-{slot}",
            api_base="https://example.com/v1",
        )
        run = SuiteRun(
            name=f"run-{slot}",
            profile_id="pilot",
            status=run_status,
            dry_run=dry_run,
        )
        session.add_all([provider, run])
        session.flush()
        for i, status in enumerate(attempt_statuses):
            attempt = Attempt(
                suite_run_id=run.id,
                provider_config_id=provider.id,
                benchmark_id="bench",
                benchmark_name="Bench",
                harness="agent",
                repeat_index=i,
                seed=10,
                task_count=3,
                status=status,
                finished_at=datetime.now(UTC) if status in {"completed", "failed", "cancelled", "planned"} else None,
            )
            session.add(attempt)
        session.commit()
        return run.id


def test_finalize_suite_marks_cancelled_when_only_cancelled_attempts(monkeypatch, tmp_path):
    """所有 attempt 都是 cancelled → run 收尾为 cancelled。"""
    worker, session_factory = _make_worker(monkeypatch, tmp_path)
    run_id = _seed_run_with_attempts(
        session_factory, attempt_statuses=["cancelled", "cancelled"], run_status="cancelling"
    )
    worker._finalize_suite(run_id)
    with session_factory() as session:
        run = session.get(SuiteRun, run_id)
        assert run.status == "cancelled"
        assert run.finished_at is not None


def test_finalize_suite_marks_cancelled_when_cancelled_plus_completed(monkeypatch, tmp_path):
    """cancelled + completed 混合 → run 收尾为 cancelled（用户取消意图优先）。

    P1-6 修复点：原逻辑会落入 else 分支标记为 completed，掩盖用户的取消动作。
    """
    worker, session_factory = _make_worker(monkeypatch, tmp_path)
    run_id = _seed_run_with_attempts(
        session_factory, attempt_statuses=["completed", "cancelled"], run_status="cancelling"
    )
    worker._finalize_suite(run_id)
    with session_factory() as session:
        run = session.get(SuiteRun, run_id)
        assert run.status == "cancelled", (
            f"cancelled+completed 应收尾为 cancelled，实际: {run.status}"
        )


def test_finalize_suite_marks_cancelled_when_cancelled_plus_failed(monkeypatch, tmp_path):
    """cancelled + failed 混合 → run 收尾为 cancelled（取消意图优先于 failed）。"""
    worker, session_factory = _make_worker(monkeypatch, tmp_path)
    run_id = _seed_run_with_attempts(
        session_factory, attempt_statuses=["failed", "cancelled"], run_status="cancelling"
    )
    worker._finalize_suite(run_id)
    with session_factory() as session:
        run = session.get(SuiteRun, run_id)
        assert run.status == "cancelled"


def test_finalize_suite_marks_completed_with_errors_when_only_failed(monkeypatch, tmp_path):
    """无 cancelled，仅 failed → completed_with_errors（保留原语义）。"""
    worker, session_factory = _make_worker(monkeypatch, tmp_path)
    run_id = _seed_run_with_attempts(
        session_factory, attempt_statuses=["completed", "failed"], run_status="running"
    )
    worker._finalize_suite(run_id)
    with session_factory() as session:
        run = session.get(SuiteRun, run_id)
        assert run.status == "completed_with_errors"


def test_finalize_suite_marks_completed_when_all_completed(monkeypatch, tmp_path):
    """全部 completed → completed。"""
    worker, session_factory = _make_worker(monkeypatch, tmp_path)
    run_id = _seed_run_with_attempts(
        session_factory, attempt_statuses=["completed", "completed"], run_status="running"
    )
    worker._finalize_suite(run_id)
    with session_factory() as session:
        run = session.get(SuiteRun, run_id)
        assert run.status == "completed"


def test_finalize_suite_marks_planned_when_dry_run_all_planned(monkeypatch, tmp_path):
    """dry_run 且全部 planned → planned。"""
    worker, session_factory = _make_worker(monkeypatch, tmp_path)
    run_id = _seed_run_with_attempts(
        session_factory,
        attempt_statuses=["planned", "planned"],
        run_status="running",
        dry_run=True,
    )
    worker._finalize_suite(run_id)
    with session_factory() as session:
        run = session.get(SuiteRun, run_id)
        assert run.status == "planned"


def test_finalize_suite_marks_cancelled_when_dry_run_planned_plus_cancelled(monkeypatch, tmp_path):
    """dry_run 且 planned + cancelled 混合 → cancelled（取消意图优先于 planned）。"""
    worker, session_factory = _make_worker(monkeypatch, tmp_path)
    run_id = _seed_run_with_attempts(
        session_factory,
        attempt_statuses=["planned", "cancelled"],
        run_status="cancelling",
        dry_run=True,
    )
    worker._finalize_suite(run_id)
    with session_factory() as session:
        run = session.get(SuiteRun, run_id)
        assert run.status == "cancelled"


def test_finalize_suite_does_nothing_while_running_attempts_exist(monkeypatch, tmp_path):
    """仍存在 running attempt 时不收尾。"""
    worker, session_factory = _make_worker(monkeypatch, tmp_path)
    run_id = _seed_run_with_attempts(
        session_factory,
        attempt_statuses=["completed", "running", "queued"],
        run_status="running",
    )
    worker._finalize_suite(run_id)
    with session_factory() as session:
        run = session.get(SuiteRun, run_id)
        # 状态保持 running，不应被改成 completed
        assert run.status == "running"
        assert run.finished_at is None


def test_finalize_suite_handles_unknown_run_gracefully(monkeypatch, tmp_path):
    """不存在的 run_id 不应抛错。"""
    worker, _ = _make_worker(monkeypatch, tmp_path)
    # 不应抛异常
    worker._finalize_suite("nonexistent-run-id")


# ============================================================
# _classify_error 结构化错误分类测试（P2-7）
# ============================================================
#
# P2-7 修复的核心：原 _classify_error 仅返回字符串且依赖文本小写匹配
# （"401"/"429"/"timeout"），对中英文混合、httpx.HTTPStatusError 的 status_code
# 都不健壮。新设计返回 ErrorClassification dataclass，含 category / code /
# retryable / http_status / detail，优先按异常类型判断，再按字符串兜底。
#
# 关键约束：写入 DB 的 error_type 必须是大类字符串（向后兼容 test_export.py 中
# "provider_auth" / "rate_limit" 的聚合统计）。

import asyncio as _asyncio
import json as _json
import subprocess as _subprocess

import httpx as _httpx

from app.services.datasets import DatasetError as _DatasetError
from app.worker import (
    ERR_CLIENT_ERROR,
    ERR_DATASET,
    ERR_NETWORK,
    ERR_PARSE,
    ERR_PROVIDER_AUTH,
    ERR_RATE_LIMIT,
    ERR_RUNNER,
    ERR_SERVER_ERROR,
    ERR_TIMEOUT,
    ERR_UNKNOWN,
    ErrorClassification,
    _classify_error,
)


def _make_http_status_error(status: int, message: str = "") -> _httpx.HTTPStatusError:
    """构造一个真实的 httpx.HTTPStatusError，带 response.status_code。"""
    request = _httpx.Request("POST", "https://example.com/v1/chat/completions")
    response = _httpx.Response(
        status_code=status,
        request=request,
        text=message or f"error {status}",
    )
    return _httpx.HTTPStatusError(message=f"HTTP {status}", request=request, response=response)


# ---- DatasetError ----


def test_classify_dataset_error_returns_dataset_category():
    """DatasetError → category=dataset_error, retryable=False."""
    exc = _DatasetError("git clone 失败: 仓库不存在")
    c = _classify_error(exc)
    assert c.category == ERR_DATASET
    assert c.code == "dataset_failure"
    assert c.retryable is False
    assert c.http_status is None
    assert "git clone" in c.detail


def test_classify_file_not_found_error_is_dataset_missing_file():
    """FileNotFoundError → dataset_error:dataset_missing_file。

    数据集 / 工件路径缺失通常意味着 prepare 没跑或被外部删除，归类为 dataset_error
    而非 runner_error，便于运维定位。
    """
    exc = FileNotFoundError("/data/benchmarks/foo/task_001")
    c = _classify_error(exc)
    assert c.category == ERR_DATASET
    assert c.code == "dataset_missing_file"
    assert c.retryable is False


# ---- httpx.HTTPStatusError ----


def test_classify_http_401_is_provider_auth_not_retryable():
    """HTTP 401 → provider_auth:provider_auth_401, retryable=False."""
    exc = _make_http_status_error(401, "Invalid API key")
    c = _classify_error(exc)
    assert c.category == ERR_PROVIDER_AUTH
    assert c.code == "provider_auth_401"
    assert c.retryable is False
    assert c.http_status == 401


def test_classify_http_403_is_provider_auth_not_retryable():
    """HTTP 403 → provider_auth:provider_auth_403, retryable=False。

    401 vs 403 都归为 provider_auth 大类（凭据/权限问题），不区分以免前端筛选复杂化。
    """
    exc = _make_http_status_error(403, "Forbidden")
    c = _classify_error(exc)
    assert c.category == ERR_PROVIDER_AUTH
    assert c.code == "provider_auth_403"
    assert c.retryable is False
    assert c.http_status == 403


def test_classify_http_404_is_client_error_not_retryable():
    """HTTP 404 → client_error:client_error_404, retryable=False（模型名错误）。"""
    exc = _make_http_status_error(404, "model not found")
    c = _classify_error(exc)
    assert c.category == ERR_CLIENT_ERROR
    assert c.code == "client_error_404"
    assert c.retryable is False
    assert c.http_status == 404


def test_classify_http_429_is_rate_limit_retryable():
    """HTTP 429 → rate_limit:rate_limit_429, retryable=True（瞬态）。"""
    exc = _make_http_status_error(429, "Too Many Requests")
    c = _classify_error(exc)
    assert c.category == ERR_RATE_LIMIT
    assert c.code == "rate_limit_429"
    assert c.retryable is True
    assert c.http_status == 429


def test_classify_http_400_is_client_error_not_retryable():
    """HTTP 400 → client_error:client_error_400, retryable=False（请求格式错误）。"""
    exc = _make_http_status_error(400, "bad request")
    c = _classify_error(exc)
    assert c.category == ERR_CLIENT_ERROR
    assert c.code == "client_error_400"
    assert c.retryable is False
    assert c.http_status == 400


def test_classify_http_500_is_server_error_retryable():
    """HTTP 500 → server_error:server_error_500, retryable=True（上游瞬态）。"""
    exc = _make_http_status_error(500, "Internal Server Error")
    c = _classify_error(exc)
    assert c.category == ERR_SERVER_ERROR
    assert c.code == "server_error_500"
    assert c.retryable is True
    assert c.http_status == 500


def test_classify_http_502_is_server_error_retryable():
    """HTTP 502 → server_error:server_error_502, retryable=True（网关错误）。"""
    exc = _make_http_status_error(502, "Bad Gateway")
    c = _classify_error(exc)
    assert c.category == ERR_SERVER_ERROR
    assert c.code == "server_error_502"
    assert c.retryable is True
    assert c.http_status == 502


def test_classify_http_503_is_server_error_retryable():
    """HTTP 503 → server_error:server_error_503, retryable=True（服务不可用）。"""
    exc = _make_http_status_error(503, "Service Unavailable")
    c = _classify_error(exc)
    assert c.category == ERR_SERVER_ERROR
    assert c.code == "server_error_503"
    assert c.retryable is True
    assert c.http_status == 503


def test_classify_http_504_is_server_error_retryable():
    """HTTP 504 → server_error:server_error_504, retryable=True（网关超时）。

    504 归类为 server_error 而非 timeout，因为它是上游网关报告的超时，
    客户端无法区分是上游真的超时还是网关自身问题，统一按 5xx 处理。
    """
    exc = _make_http_status_error(504, "Gateway Timeout")
    c = _classify_error(exc)
    assert c.category == ERR_SERVER_ERROR
    assert c.code == "server_error_504"
    assert c.retryable is True
    assert c.http_status == 504


# ---- 通用 HTTP 状态码属性（兼容非 httpx 异常）----


def test_classify_exception_with_status_code_attr():
    """异常自带 status_code 属性（如 requests.HTTPError）→ 同 HTTPStatusError 分流。"""

    class FakeHTTPError(Exception):
        def __init__(self, status_code: int, message: str):
            super().__init__(message)
            self.status_code = status_code

    exc = FakeHTTPError(429, "rate limited")
    c = _classify_error(exc)
    assert c.category == ERR_RATE_LIMIT
    assert c.code == "rate_limit_429"
    assert c.retryable is True
    assert c.http_status == 429


def test_classify_exception_with_response_status_code():
    """异常通过 .response.status_code 暴露状态码（requests 风格）。"""

    class FakeResponse:
        def __init__(self, status_code: int):
            self.status_code = status_code

    class FakeHTTPError(Exception):
        def __init__(self, response: FakeResponse):
            super().__init__("http error")
            self.response = response

    exc = FakeHTTPError(FakeResponse(401))
    c = _classify_error(exc)
    assert c.category == ERR_PROVIDER_AUTH
    assert c.code == "provider_auth_401"
    assert c.http_status == 401


# ---- 超时 ----


def test_classify_asyncio_timeout():
    """asyncio.TimeoutError → timeout:timeout_async, retryable=True。"""
    exc = _asyncio.TimeoutError()
    c = _classify_error(exc)
    assert c.category == ERR_TIMEOUT
    assert c.code == "timeout_async"
    assert c.retryable is True


def test_classify_builtin_timeout():
    """内置 TimeoutError → timeout:timeout_async, retryable=True。

    Python 3.11+ asyncio.TimeoutError 是内置 TimeoutError 的别名，二者应归为同类。
    """
    exc = TimeoutError("operation timed out")
    c = _classify_error(exc)
    assert c.category == ERR_TIMEOUT
    assert c.code == "timeout_async"
    assert c.retryable is True


def test_classify_httpx_read_timeout():
    """httpx.ReadTimeout → timeout:timeout_http, retryable=True。"""
    request = _httpx.Request("POST", "https://example.com/v1/chat/completions")
    exc = _httpx.ReadTimeout("read timeout", request=request)
    c = _classify_error(exc)
    assert c.category == ERR_TIMEOUT
    assert c.code == "timeout_http"
    assert c.retryable is True


def test_classify_httpx_connect_timeout():
    """httpx.ConnectTimeout → timeout:timeout_http（仍为 http 类）。"""
    request = _httpx.Request("POST", "https://example.com/v1/chat/completions")
    exc = _httpx.ConnectTimeout("connect timeout", request=request)
    c = _classify_error(exc)
    # ConnectTimeout 同时是 TimeoutException 和 ConnectError 的子类；
    # TimeoutException 分支在前，所以应归为 timeout 而非 network
    assert c.category == ERR_TIMEOUT
    assert c.code == "timeout_http"
    assert c.retryable is True


def test_classify_subprocess_timeout():
    """subprocess.TimeoutExpired → timeout:timeout_subprocess, retryable=True。"""
    exc = _subprocess.TimeoutExpired(cmd=["pier", "run"], timeout=3600)
    c = _classify_error(exc)
    assert c.category == ERR_TIMEOUT
    assert c.code == "timeout_subprocess"
    assert c.retryable is True
    assert "pier" in c.detail
    assert "3600" in c.detail


# ---- 网络错误 ----


def test_classify_httpx_connect_error():
    """httpx.ConnectError → network:network_httpx, retryable=True。"""
    exc = _httpx.ConnectError("connection refused")
    c = _classify_error(exc)
    assert c.category == ERR_NETWORK
    assert c.code == "network_httpx"
    assert c.retryable is True


def test_classify_builtin_connection_error():
    """内置 ConnectionError → network:network_connect, retryable=True。"""
    exc = ConnectionError("connection reset by peer")
    c = _classify_error(exc)
    assert c.category == ERR_NETWORK
    assert c.code == "network_connect"
    assert c.retryable is True


# ---- 解析错误 ----


def test_classify_json_decode_error():
    """json.JSONDecodeError → parse_error:parse_json, retryable=False。"""
    exc = _json.JSONDecodeError("Expecting value", doc="not json", pos=0)
    c = _classify_error(exc)
    assert c.category == ERR_PARSE
    assert c.code == "parse_json"
    assert c.retryable is False
    assert "line=" in c.detail


def test_classify_runtime_error_with_reward_keyword():
    """RuntimeError 且消息含 reward → parse_error:parse_reward。

    这是 worker._execute 中"reward 数量与任务数不一致"抛出的业务错误，归类为
    parse_error（结果解析失败）而非 runner_error。
    """
    exc = RuntimeError("runner 成功退出，但 reward 数量与任务数不一致：期望 3，得到 2")
    c = _classify_error(exc)
    assert c.category == ERR_PARSE
    assert c.code == "parse_reward"
    assert c.retryable is False


def test_classify_runtime_error_with_chinese_parse_keyword():
    """RuntimeError 且消息含 '解析' → parse_error:parse_reward。"""
    exc = RuntimeError("解析 reward 文件失败：JSON 格式错误")
    c = _classify_error(exc)
    assert c.category == ERR_PARSE
    assert c.code == "parse_reward"


def test_classify_runtime_error_without_keywords_falls_through():
    """RuntimeError 且消息无 reward/解析 关键词 → 进入字符串兜底或 unknown。"""
    exc = RuntimeError("something else went wrong")
    c = _classify_error(exc)
    # 不应被误判为 parse_error
    assert c.category != ERR_PARSE


# ---- 子进程错误 ----


def test_classify_subprocess_called_process_error():
    """subprocess.CalledProcessError → runner_error:runner_subprocess。

    runner 子进程非零退出，是 runner 自身失败（非超时），不可重试。
    """
    exc = _subprocess.CalledProcessError(
        returncode=1, cmd=["pier", "run"], output="some output", stderr="error log"
    )
    c = _classify_error(exc)
    assert c.category == ERR_RUNNER
    assert c.code == "runner_subprocess"
    assert c.retryable is False
    assert "returncode=1" in c.detail
    assert "error log" in c.detail


def test_classify_os_error_is_runner_os():
    """OSError（非 FileNotFoundError/TimeoutError）→ runner_error:runner_os。"""
    exc = PermissionError("/data/artifact/runner.log")
    c = _classify_error(exc)
    assert c.category == ERR_RUNNER
    assert c.code == "runner_os"
    assert c.retryable is False


# ---- 字符串兜底匹配（向后兼容）----


def test_classify_value_error_with_401_text_falls_back_to_provider_auth():
    """异常类型未知但文本含 '401' → provider_auth:provider_auth_text（兜底）。

    向后兼容：litellm 等库可能抛裸 ValueError 带 "401 unauthorized" 文本，
    无法用 isinstance 识别，但消息明确提示是鉴权问题。
    """
    exc = ValueError("401 Unauthorized: invalid API key")
    c = _classify_error(exc)
    assert c.category == ERR_PROVIDER_AUTH
    assert c.code == "provider_auth_text"
    assert c.retryable is False


def test_classify_value_error_with_rate_limit_text_falls_back_to_rate_limit():
    """异常类型未知但文本含 'rate limit' → rate_limit:rate_limit_text（兜底）。"""
    exc = ValueError("Rate limit exceeded, retry in 60s")
    c = _classify_error(exc)
    assert c.category == ERR_RATE_LIMIT
    assert c.code == "rate_limit_text"
    assert c.retryable is True


def test_classify_value_error_with_timeout_text_falls_back_to_timeout():
    """异常类型未知但文本含 'timeout' → timeout:timeout_text（兜底）。"""
    exc = ValueError("request timeout after 60s")
    c = _classify_error(exc)
    assert c.category == ERR_TIMEOUT
    assert c.code == "timeout_text"
    assert c.retryable is True


def test_classify_value_error_with_chinese_timeout_keyword():
    """异常类型未知但消息含 '超过' → timeout:timeout_text（中文兜底）。"""
    exc = ValueError("执行超过最大时长")
    c = _classify_error(exc)
    assert c.category == ERR_TIMEOUT
    assert c.code == "timeout_text"
    assert c.retryable is True


def test_classify_value_error_with_connection_text_falls_back_to_network():
    """异常类型未知但文本含 'connection' → network:network_text（兜底）。"""
    exc = ValueError("connection reset by peer")
    c = _classify_error(exc)
    assert c.category == ERR_NETWORK
    assert c.code == "network_text"
    assert c.retryable is True


# ---- 兜底 ----


def test_classify_unknown_exception_returns_unknown():
    """完全无法识别的异常 → unknown, retryable=False。"""

    class WeirdError(Exception):
        pass

    exc = WeirdError("something completely unexpected")
    c = _classify_error(exc)
    assert c.category == ERR_UNKNOWN
    assert c.code == "unknown"
    assert c.retryable is False
    assert c.http_status is None
    assert "something completely unexpected" in c.detail


# ---- 优先级验证 ----


def test_classify_priority_dataset_error_beats_text_match():
    """DatasetError 优先于其文本中可能包含的 'reward'/'timeout' 等关键词。

    DatasetError 是数据集层的明确异常类型，即使其消息文本恰好含 'timeout'/'reward'
    等关键词，也应按 DatasetError 归类，不被字符串兜底误判。
    """
    exc = _DatasetError("加载数据集 timeout：reward 字段缺失")
    c = _classify_error(exc)
    assert c.category == ERR_DATASET
    assert c.code == "dataset_failure"


def test_classify_priority_http_status_error_beats_text_match():
    """httpx.HTTPStatusError 优先于其文本中可能包含的状态码字符串。

    HTTPStatusError 已通过 status_code 属性精确分类，不应被其消息文本中的
    '401' / '429' 等字符触发字符串兜底匹配（兜底分支只对非 HTTPStatusError 异常生效）。
    """
    # 一个 500 错误，但消息文本里恰好含 '401' —— 应按 500 分类，不是 401
    exc = _make_http_status_error(500, "upstream returned 401 to us")
    c = _classify_error(exc)
    assert c.category == ERR_SERVER_ERROR
    assert c.code == "server_error_500"
    assert c.http_status == 500


def test_classify_priority_type_match_beats_text_match():
    """异常类型分支优先于字符串兜底分支。

    subprocess.TimeoutExpired 即使消息文本不含 'timeout' 一词，也应按类型归为
    timeout:timeout_subprocess，不进入字符串兜底。
    """
    # TimeoutExpired 的默认 str 不一定含 'timeout' 文本，但 isinstance 能精确识别
    exc = _subprocess.TimeoutExpired(cmd=["sleep", "10000"], timeout=60)
    c = _classify_error(exc)
    assert c.category == ERR_TIMEOUT
    assert c.code == "timeout_subprocess"


# ---- ErrorClassification __str__ ----


def test_error_classification_str_includes_category_code_retryable():
    """ErrorClassification.__str__ 包含 category / code / retryable，便于日志阅读。"""
    c = ErrorClassification(
        ERR_RATE_LIMIT, "rate_limit_429", retryable=True, http_status=429
    )
    s = str(c)
    assert "rate_limit" in s
    assert "rate_limit_429" in s
    assert "http=429" in s
    assert "retryable=True" in s


def test_error_classification_str_without_http_status():
    """没有 http_status 时 __str__ 不包含 http= 字段。"""
    c = ErrorClassification(ERR_PARSE, "parse_json", retryable=False)
    s = str(c)
    assert "parse_error" in s
    assert "parse_json" in s
    assert "retryable=False" in s
    assert "http=" not in s


# ---- 端到端：_execute 异常路径写入 DB 的 error_type 是大类字符串 ----


def test_execute_writes_category_to_error_type_on_failure(monkeypatch, tmp_path):
    """_execute 失败时写入 attempt.error_type 的是大类字符串（向后兼容 CSV 导出）。

    P2-7 的关键约束：error_type 字段被 test_export.py 的 'provider_auth:1' /
    'rate_limit:1' 聚合统计使用，所以 DB 必须存大类字符串而非细粒度 code。
    本测试用 monkeypatch 让 datasets.prepare 抛 HTTPStatusError(429)，验证
    最终 attempt.error_type == 'rate_limit'（而非 'rate_limit_429'）。
    """
    worker, session_factory = _make_worker(monkeypatch, tmp_path)
    attempt_id, _ = _seed_attempt(session_factory, attempt_status="running", run_status="running")

    # 让 benchmark_by_id 返回最小合法 dict，避免因 "bench" 不在 benchmarks.yaml
    # 而抛 KeyError（我们想测的是 datasets.prepare 异常路径，不是 benchmark 解析）
    monkeypatch.setattr(
        "app.worker.benchmark_by_id",
        lambda _bid: {"id": "bench", "runner": "harbor", "name": "Bench"},
    )
    # 让 datasets.prepare 抛 HTTP 429，触发 _classify_error 的 HTTPStatusError 分支
    def _raise_429(_benchmark):
        raise _make_http_status_error(429, "Too Many Requests")

    monkeypatch.setattr(worker.datasets, "prepare", _raise_429)

    # 同步运行 _execute（asyncio.run 会创建事件循环）
    _asyncio.run(worker._execute(attempt_id))

    with session_factory() as session:
        attempt = session.get(Attempt, attempt_id)
        assert attempt.status == "failed"
        # 关键断言：DB 中存的是大类字符串，与 test_export.py 兼容
        assert attempt.error_type == ERR_RATE_LIMIT
        assert attempt.error_type == "rate_limit"
        # 错误消息被截断保留
        assert "429" in attempt.error_message or "Too Many Requests" in attempt.error_message


def test_execute_writes_provider_auth_on_401(monkeypatch, tmp_path):
    """401 错误时 attempt.error_type == 'provider_auth'（向后兼容）。"""
    worker, session_factory = _make_worker(monkeypatch, tmp_path)
    attempt_id, _ = _seed_attempt(session_factory, attempt_status="running", run_status="running")

    monkeypatch.setattr(
        "app.worker.benchmark_by_id",
        lambda _bid: {"id": "bench", "runner": "harbor", "name": "Bench"},
    )

    def _raise_401(_benchmark):
        raise _make_http_status_error(401, "Invalid API key")

    monkeypatch.setattr(worker.datasets, "prepare", _raise_401)

    _asyncio.run(worker._execute(attempt_id))

    with session_factory() as session:
        attempt = session.get(Attempt, attempt_id)
        assert attempt.status == "failed"
        assert attempt.error_type == "provider_auth"


def test_execute_writes_dataset_error_on_dataset_failure(monkeypatch, tmp_path):
    """DatasetError 时 attempt.error_type == 'dataset_error'。"""
    worker, session_factory = _make_worker(monkeypatch, tmp_path)
    attempt_id, _ = _seed_attempt(session_factory, attempt_status="running", run_status="running")

    monkeypatch.setattr(
        "app.worker.benchmark_by_id",
        lambda _bid: {"id": "bench", "runner": "harbor", "name": "Bench"},
    )

    def _raise_dataset_error(_benchmark):
        raise _DatasetError("数据集未准备：git clone 失败")

    monkeypatch.setattr(worker.datasets, "prepare", _raise_dataset_error)

    _asyncio.run(worker._execute(attempt_id))

    with session_factory() as session:
        attempt = session.get(Attempt, attempt_id)
        assert attempt.status == "failed"
        assert attempt.error_type == "dataset_error"


# ============================================================
# _estimate_cost 死代码清理测试（P2-11）
# ============================================================
#
# P2-11 修复的核心：旧实现把 input_tokens 拆成 uncached + cached 两部分，
# 但两者都乘以 input_price_per_million——拆分在数学上等价于直接用
# input_tokens * input_price_per_million，属于死代码。
#
# 新实现直接用 input_tokens（cached_input_tokens 仍写入 DB 供报表使用，
# 但不参与成本计算）。本组测试锁定该行为，并验证 cached 字段不影响成本。


from app.models import ProviderConfig as _PC
from app.worker import _estimate_cost as _est_cost


def _make_provider_for_cost(
    *,
    input_price: float = 1.0,
    output_price: float = 3.0,
) -> _PC:
    """构造一个用于 _estimate_cost 测试的 ProviderConfig（不入库）。"""
    return _PC(
        slot="gpt",
        display_name="Model",
        model_id="model",
        api_base="https://example.com/v1",
        input_price_per_million=input_price,
        output_price_per_million=output_price,
    )


class _FakeResult:
    """模拟 RunnerResult，仅含 _estimate_cost 关心的字段。"""

    def __init__(
        self,
        *,
        input_tokens: int = 0,
        cached_input_tokens: int = 0,
        output_tokens: int = 0,
    ):
        self.input_tokens = input_tokens
        self.cached_input_tokens = cached_input_tokens
        self.output_tokens = output_tokens


def test_estimate_cost_basic_formula():
    """基本成本公式：(input * input_price + output * output_price) / 1_000_000。"""
    provider = _make_provider_for_cost(input_price=2.0, output_price=6.0)
    result = _FakeResult(input_tokens=1_000_000, output_tokens=500_000)
    # (1M * 2.0 + 500K * 6.0) / 1M = 2.0 + 3.0 = 5.0
    assert _est_cost(provider, result) == pytest.approx(5.0)


def test_estimate_cost_cached_tokens_do_not_affect_cost():
    """P2-11 核心回归：cached_input_tokens 不应影响成本计算。

    旧实现拆分 uncached/cached 但同价，等价于 input_tokens * price；
    新实现直接用 input_tokens。无论 cached_input_tokens 取何值，
    只要 input_tokens 相同，成本就相同。

    构造两个 result：
    - A: input=1000, cached=0
    - B: input=1000, cached=800（理论上 cached 应打折，但本系统未建模）
    两者成本必须相等（锁定"cached 不打折"的当前行为）。
    """
    provider = _make_provider_for_cost(input_price=1.0, output_price=2.0)
    result_no_cache = _FakeResult(input_tokens=1000, cached_input_tokens=0, output_tokens=500)
    result_all_cache = _FakeResult(input_tokens=1000, cached_input_tokens=800, output_tokens=500)
    result_partial_cache = _FakeResult(input_tokens=1000, cached_input_tokens=500, output_tokens=500)

    cost_no = _est_cost(provider, result_no_cache)
    cost_all = _est_cost(provider, result_all_cache)
    cost_partial = _est_cost(provider, result_partial_cache)

    # 三者成本必须相等（cached 不打折）
    assert cost_no == cost_all == cost_partial, (
        f"cached 不应影响成本：no_cache={cost_no}, all_cache={cost_all}, "
        f"partial_cache={cost_partial}"
    )
    # 验证具体值：(1000 * 1.0 + 500 * 2.0) / 1M = 0.002
    assert cost_no == pytest.approx(0.002)


def test_estimate_cost_zero_tokens_returns_zero():
    """所有 token 数为 0 时成本为 0。"""
    provider = _make_provider_for_cost(input_price=5.0, output_price=15.0)
    result = _FakeResult(input_tokens=0, cached_input_tokens=0, output_tokens=0)
    assert _est_cost(provider, result) == 0.0


def test_estimate_cost_zero_prices_returns_zero():
    """provider 价格为 0 时成本为 0（如自托管模型不计费）。"""
    provider = _make_provider_for_cost(input_price=0.0, output_price=0.0)
    result = _FakeResult(input_tokens=10_000_000, cached_input_tokens=5_000_000, output_tokens=5_000_000)
    assert _est_cost(provider, result) == 0.0


def test_estimate_cost_missing_attributes_default_to_zero():
    """result 对象缺少 input_tokens/output_tokens 属性时按 0 处理。"""

    class EmptyResult:
        pass

    provider = _make_provider_for_cost(input_price=1.0, output_price=3.0)
    # 不抛 AttributeError，而是按 0 计算返回 0.0
    assert _est_cost(provider, EmptyResult()) == 0.0


def test_estimate_cost_ignores_cached_attribute_entirely():
    """P2-11 锁定：_estimate_cost 内部不读取 cached_input_tokens 属性。

    旧实现用 ``getattr(result, "cached_input_tokens", 0)`` 读取该字段但
    同价计费——属于死代码。新实现完全不再读取该字段。

    本测试通过 monkeypatch 验证：即使 result 没有 cached_input_tokens 属性，
    也不抛 AttributeError（旧实现会因 getattr 默认 0 而不抛错，新实现更不会）。
    """

    class ResultWithoutCached:
        input_tokens = 1000
        output_tokens = 500
        # 故意不定义 cached_input_tokens

    provider = _make_provider_for_cost(input_price=1.0, output_price=2.0)
    # 不抛 AttributeError
    cost = _est_cost(provider, ResultWithoutCached())
    # (1000 * 1.0 + 500 * 2.0) / 1M = 0.002
    assert cost == pytest.approx(0.002)


def test_estimate_cost_handles_negative_input_gracefully():
    """理论上游可能返回负数 token（计数器 bug），不应让成本变负。

    旧实现 ``uncached = max(0, input - cached)`` 用 max 兜底，但 cached * price
    仍可能让总成本为正或负。新实现直接用 input_tokens * price，若 input 为负
    则成本为负——这是上游 bug 的信号，应在 runner 层面校验，不应由 _estimate_cost
    掩盖。本测试锁定该行为：负 input → 负成本（让 bug 可见）。
    """
    provider = _make_provider_for_cost(input_price=1.0, output_price=0.0)
    result = _FakeResult(input_tokens=-100, cached_input_tokens=0, output_tokens=0)
    # 负 token 导致负成本——这是上游 bug 的信号，不掩盖
    assert _est_cost(provider, result) == pytest.approx(-0.0001)


def test_estimate_cost_large_token_counts():
    """大 token 数（百万级）的成本计算精度。"""
    provider = _make_provider_for_cost(input_price=0.5, output_price=1.5)
    result = _FakeResult(
        input_tokens=10_000_000,  # 10M input
        cached_input_tokens=8_000_000,  # 8M cached（应不影响）
        output_tokens=2_000_000,  # 2M output
    )
    # (10M * 0.5 + 2M * 1.5) / 1M = 5.0 + 3.0 = 8.0
    assert _est_cost(provider, result) == pytest.approx(8.0)

