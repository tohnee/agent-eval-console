import asyncio
import csv
import io
import json
import logging
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field, HttpUrl
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .catalog import benchmarks, profiles
from .db import SessionLocal, get_db, init_db
from .download_worker import DownloadWorker
from .models import Attempt, DownloadJob, ProviderConfig, SuiteRun
from .security import SecretBox
from .services.datasets import DatasetManager
from .services.providers import (
    provider_public_dict,
    seed_provider_slots,
    test_connectivity,
)
from .services.scheduler import create_suite_run
from .services.scoring import leaderboard
from .services.planning import PlanError, resolve_profile
from .settings import get_settings
from .worker import EvalWorker

settings = get_settings()
logging.basicConfig(level=getattr(logging, settings.log_level.upper(), logging.INFO))
box = SecretBox(settings)
datasets = DatasetManager(settings)
worker = EvalWorker(settings)
download_worker = DownloadWorker(settings)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    with SessionLocal() as session:
        seed_provider_slots(session)
        # Recover durable jobs after an API container restart. A model attempt that was
        # in-flight is never replayed automatically because that could double-spend.
        for job in session.scalars(select(DownloadJob).where(DownloadJob.status.in_(["running", "cancelling"]))):
            job.status = "queued"
            job.current_item = ""
        for attempt in session.scalars(select(Attempt).where(Attempt.status == "running")):
            attempt.status = "failed"
            attempt.error_type = "infrastructure_restart"
            attempt.error_message = "API/worker 重启；为避免重复调用与双重计费，本 attempt 未自动重放"
            attempt.finished_at = datetime.now(UTC)
        session.commit()
    worker.start()
    download_worker.start()
    yield
    await worker.stop()
    await download_worker.stop()


app = FastAPI(title="EvalForge", version="0.2.0", lifespan=lifespan)


class ProviderUpdate(BaseModel):
    display_name: str = Field(min_length=1, max_length=120)
    model_id: str = Field(min_length=1, max_length=160)
    api_base: HttpUrl
    api_protocol: str = Field(pattern="^(responses|chat_completions)$")
    litellm_prefix: str = Field(min_length=1, max_length=80)
    api_key_env: str = Field(pattern="^[A-Z][A-Z0-9_]+$")
    api_key: str | None = None
    clear_key: bool = False
    reasoning_effort: str = Field(default="max", max_length=24)
    extra_headers: dict[str, str] = Field(default_factory=dict)
    input_price_per_million: float = Field(default=0, ge=0)
    output_price_per_million: float = Field(default=0, ge=0)
    enabled: bool = True


class ComponentInput(BaseModel):
    id: str
    tasks: int = Field(ge=1)
    repeats: int = Field(default=1, ge=1, le=5)
    seed: int = 20260718
    weight: float = Field(default=0, ge=0)
    harness: str | None = None


class RunCreate(BaseModel):
    profile_id: str
    components: list[ComponentInput] | None = None
    provider_ids: list[str] = Field(min_length=1)
    simulator_provider_id: str | None = None
    judge_provider_id: str | None = None
    name: str | None = Field(default=None, max_length=160)
    dry_run: bool = False


class DownloadCreate(BaseModel):
    mode: str = Field(pattern="^(selected|full)$")
    profile_id: str = "aa_v1_2_full"
    components: list[ComponentInput] | None = None
    name: str | None = Field(default=None, max_length=160)


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "time": datetime.now(UTC).isoformat(), "worker": "embedded"}


@app.get("/api/providers")
def list_providers(session: Session = Depends(get_db)) -> list[dict[str, Any]]:
    items = session.scalars(select(ProviderConfig).order_by(ProviderConfig.created_at)).all()
    return [provider_public_dict(item, box) for item in items]


@app.put("/api/providers/{provider_id}")
def update_provider(
    provider_id: str, payload: ProviderUpdate, session: Session = Depends(get_db)
) -> dict[str, Any]:
    provider = session.get(ProviderConfig, provider_id)
    if not provider:
        raise HTTPException(404, "模型配置不存在")
    provider.display_name = payload.display_name.strip()
    provider.model_id = payload.model_id.strip()
    provider.api_base = str(payload.api_base).rstrip("/")
    provider.api_protocol = payload.api_protocol
    provider.litellm_prefix = payload.litellm_prefix.strip()
    provider.api_key_env = payload.api_key_env
    provider.reasoning_effort = payload.reasoning_effort
    provider.extra_headers_json = json.dumps(payload.extra_headers, ensure_ascii=False)
    provider.input_price_per_million = payload.input_price_per_million
    provider.output_price_per_million = payload.output_price_per_million
    provider.enabled = payload.enabled
    if payload.clear_key:
        provider.api_key_encrypted = ""
    elif payload.api_key:
        provider.api_key_encrypted = box.encrypt(payload.api_key.strip())
    provider.last_test_status = "untested"
    provider.last_test_message = "配置已更改，等待重新测试"
    session.commit()
    return provider_public_dict(provider, box)


@app.post("/api/providers/{provider_id}/test")
async def test_provider(provider_id: str, session: Session = Depends(get_db)) -> dict[str, Any]:
    provider = session.get(ProviderConfig, provider_id)
    if not provider:
        raise HTTPException(404, "模型配置不存在")
    if not provider.api_key_encrypted:
        raise HTTPException(400, "请先保存 API key")
    result = await test_connectivity(provider, box.decrypt(provider.api_key_encrypted))
    provider.last_test_status = "ok" if result.ok else "failed"
    provider.last_test_message = result.message
    session.commit()
    return {"ok": result.ok, "message": result.message}


@app.get("/api/benchmarks")
def list_benchmarks() -> list[dict[str, Any]]:
    return [{**item, "dataset": datasets.status(item)} for item in benchmarks()]


@app.post("/api/benchmarks/{benchmark_id}/prepare")
async def prepare_benchmark(benchmark_id: str) -> dict[str, Any]:
    item = next((value for value in benchmarks() if value["id"] == benchmark_id), None)
    if not item:
        raise HTTPException(404, "benchmark 不存在")
    try:
        return await asyncio.to_thread(datasets.prepare, item)
    except Exception as exc:
        raise HTTPException(500, str(exc)) from exc


@app.get("/api/profiles")
def list_profiles() -> list[dict[str, Any]]:
    return [resolve_profile(item["id"]) for item in profiles()]


@app.post("/api/runs")
def start_run(payload: RunCreate, session: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        selected = [session.get(ProviderConfig, provider_id) for provider_id in payload.provider_ids]
        providers_list = [provider for provider in selected if provider is not None]
        if len(providers_list) != len(set(payload.provider_ids)):
            raise HTTPException(400, "包含不存在的模型配置")
        if not payload.dry_run:
            missing = [provider.display_name for provider in providers_list if not provider.api_key_encrypted]
            if missing:
                raise HTTPException(400, f"以下模型缺少 API key: {', '.join(missing)}")
        simulator = (
            session.get(ProviderConfig, payload.simulator_provider_id)
            if payload.simulator_provider_id
            else session.scalar(select(ProviderConfig).where(ProviderConfig.slot == "gpt"))
        )
        profile = resolve_profile(
            payload.profile_id,
            [item.model_dump() for item in payload.components] if payload.components else None,
        )
        needs_simulator = any(item["id"] == "tau3_banking" for item in profile["benchmarks"])
        if needs_simulator and not payload.dry_run and (
            not simulator or not simulator.api_key_encrypted
        ):
            raise HTTPException(400, "tau3 需要一个已配置 key 的固定 user simulator")
        judge = (
            session.get(ProviderConfig, payload.judge_provider_id)
            if payload.judge_provider_id
            else session.scalar(select(ProviderConfig).where(ProviderConfig.slot == "gpt"))
        )
        needs_judge = any(
            next((b for b in benchmarks() if b["id"] == item["id"]), {}).get("requires_judge")
            for item in profile["benchmarks"]
        )
        if needs_judge and not payload.dry_run and (not judge or not judge.api_key_encrypted):
            raise HTTPException(400, "SWE-Atlas-QnA 需要一个已配置 key 的固定 judge")
        run = create_suite_run(
            session,
            profile,
            providers_list,
            simulator,
            payload.name,
            payload.dry_run,
            judge,
        )
        return {"id": run.id, "status": run.status, "name": run.name}
    except KeyError as exc:
        raise HTTPException(400, f"未知配置: {exc}") from exc
    except PlanError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/downloads")
def create_download(payload: DownloadCreate, session: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        profile = resolve_profile(
            payload.profile_id,
            [item.model_dump() for item in payload.components] if payload.components else None,
        )
    except (KeyError, PlanError) as exc:
        raise HTTPException(400, str(exc)) from exc
    request = {
        "mode": payload.mode,
        "profile_id": profile["id"],
        "components": profile["benchmarks"],
        "compliance": profile["compliance"],
    }
    job = DownloadJob(
        name=payload.name or f"{profile['name']} · {'全量离线包' if payload.mode == 'full' else '所选子集'}",
        mode=payload.mode,
        request_json=json.dumps(request, ensure_ascii=False),
        total_items=len(profile["benchmarks"]),
    )
    session.add(job)
    session.commit()
    return _download_dict(job)


@app.get("/api/downloads")
def list_downloads(session: Session = Depends(get_db)) -> list[dict[str, Any]]:
    jobs = session.scalars(select(DownloadJob).order_by(DownloadJob.created_at.desc()).limit(30)).all()
    return [_download_dict(job) for job in jobs]


@app.post("/api/downloads/{job_id}/cancel")
def cancel_download(job_id: str, session: Session = Depends(get_db)) -> dict[str, Any]:
    job = session.get(DownloadJob, job_id)
    if not job:
        raise HTTPException(404, "下载任务不存在")
    if job.status == "queued":
        job.status = "cancelled"
        job.finished_at = datetime.now(UTC)
    elif job.status == "running":
        job.status = "cancelling"
        session.commit()
    return _download_dict(job)


def _download_dict(job: DownloadJob) -> dict[str, Any]:
    return {
        "id": job.id,
        "name": job.name,
        "mode": job.mode,
        "status": job.status,
        "current_item": job.current_item,
        "completed_items": job.completed_items,
        "total_items": job.total_items,
        "bytes_on_disk": job.bytes_on_disk,
        "request": json.loads(job.request_json or "{}"),
        "result": json.loads(job.result_json or "{}"),
        "error_message": job.error_message,
        "created_at": job.created_at.isoformat(),
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
    }


@app.get("/api/runs")
def list_runs(session: Session = Depends(get_db)) -> list[dict[str, Any]]:
    runs = session.scalars(select(SuiteRun).order_by(SuiteRun.created_at.desc()).limit(50)).all()
    output = []
    for run in runs:
        counts = dict(
            session.execute(
                select(Attempt.status, func.count(Attempt.id))
                .where(Attempt.suite_run_id == run.id)
                .group_by(Attempt.status)
            ).all()
        )
        output.append(
            {
                "id": run.id,
                "name": run.name,
                "profile_id": run.profile_id,
                "status": run.status,
                "dry_run": run.dry_run,
                "counts": counts,
                "created_at": run.created_at.isoformat(),
                "started_at": run.started_at.isoformat() if run.started_at else None,
                "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            }
        )
    return output


@app.get("/api/runs/{run_id}")
def get_run(run_id: str, session: Session = Depends(get_db)) -> dict[str, Any]:
    run = session.get(SuiteRun, run_id)
    if not run:
        raise HTTPException(404, "run 不存在")
    providers_map = {p.id: p for p in session.scalars(select(ProviderConfig)).all()}
    attempts = session.scalars(
        select(Attempt).where(Attempt.suite_run_id == run_id).order_by(Attempt.created_at, Attempt.id)
    ).all()
    return {
        "id": run.id,
        "name": run.name,
        "profile_id": run.profile_id,
        "status": run.status,
        "dry_run": run.dry_run,
        "config_snapshot": json.loads(run.config_snapshot_json),
        "created_at": run.created_at.isoformat(),
        "attempts": [
            {
                "id": attempt.id,
                "model": providers_map.get(attempt.provider_config_id).display_name
                if providers_map.get(attempt.provider_config_id)
                else "unknown",
                "benchmark_id": attempt.benchmark_id,
                "benchmark_name": attempt.benchmark_name,
                "harness": attempt.harness,
                "repeat": attempt.repeat_index + 1,
                "task_count": attempt.task_count,
                "seed": attempt.seed,
                "status": attempt.status,
                "score": None if attempt.score is None else round(attempt.score * 100, 2),
                "solved": attempt.solved,
                "total": attempt.total,
                "cost_usd": round(attempt.estimated_cost_usd, 4),
                "duration_seconds": round(attempt.duration_seconds, 1),
                "dataset_revision": attempt.dataset_revision,
                "runner_version": attempt.runner_version,
                "error_type": attempt.error_type,
                "error_message": attempt.error_message,
            }
            for attempt in attempts
        ],
    }


@app.post("/api/runs/{run_id}/cancel")
def cancel_run(run_id: str, session: Session = Depends(get_db)) -> dict[str, Any]:
    """取消一个 run：queued attempt 立即标记 cancelled；running attempt 不强制 kill。

    取消语义明确化：
    - 已 queued 的 attempt 立即变为 cancelled，不再被 worker claim；
    - 正在 running 的 attempt 不会被强制终止（避免半途写坏 artifact / 双重计费），
      会自然完成后由 worker 在 ``_finalize_suite`` 中将 run 收尾为 cancelled；
    - run.status 立刻变为 cancelling（有 running attempt 时）或 cancelled（无 running）。

    响应中 ``cancelled_queued`` / ``still_running`` / ``eta_seconds`` 让前端可以
    明确告知用户"哪些立即停了 / 哪些还在跑 / 大概多久会收尾"。
    """
    run = session.get(SuiteRun, run_id)
    if not run:
        raise HTTPException(404, "run 不存在")
    if run.status not in {"queued", "running"}:
        return {"id": run.id, "status": run.status}
    queued = session.scalars(
        select(Attempt).where(Attempt.suite_run_id == run_id, Attempt.status == "queued")
    ).all()
    for attempt in queued:
        attempt.status = "cancelled"
        attempt.finished_at = datetime.now(UTC)
    running_attempts = session.scalars(
        select(Attempt).where(
            Attempt.suite_run_id == run_id, Attempt.status == "running"
        )
    ).all()
    running_count = len(running_attempts)
    if running_count:
        run.status = "cancelling"
    else:
        run.status = "cancelled"
        run.finished_at = datetime.now(UTC)
    session.commit()

    # 基于 (provider, benchmark) 历史 attempt 平均耗时估算 still_running 收尾时间
    eta_seconds: float | None = None
    if running_attempts:
        durations: list[float] = []
        for attempt in running_attempts:
            avg = session.scalar(
                select(func.avg(Attempt.duration_seconds))
                .where(
                    Attempt.provider_config_id == attempt.provider_config_id,
                    Attempt.benchmark_id == attempt.benchmark_id,
                    Attempt.status == "completed",
                    Attempt.duration_seconds > 0,
                )
            )
            if avg:
                elapsed = _elapsed_since(attempt.started_at)
                remaining = max(0.0, float(avg) - elapsed)
                durations.append(remaining)
        if durations:
            eta_seconds = round(max(durations), 1)

    message = (
        f"已取消 {len(queued)} 个排队中的 attempt；{running_count} 个 attempt 仍在运行，"
        f"将自然完成后由 worker 收尾"
        if running_count
        else f"已取消 {len(queued)} 个排队中的 attempt，run 已终止"
    )
    return {
        "id": run.id,
        "status": run.status,
        "cancelled_queued": len(queued),
        "still_running": running_count,
        "eta_seconds": eta_seconds,
        "message": message,
    }


@app.get("/api/leaderboard")
def get_leaderboard(run_id: str | None = None, session: Session = Depends(get_db)) -> dict[str, Any]:
    return leaderboard(session, run_id)


@app.get("/api/attempts/{attempt_id}/log", response_class=PlainTextResponse)
def attempt_log(attempt_id: str, session: Session = Depends(get_db)) -> str:
    attempt = session.get(Attempt, attempt_id)
    if not attempt:
        raise HTTPException(404, "attempt 不存在")
    log_path = Path(attempt.artifact_path) / "runner.log"
    if not log_path.exists():
        return "尚无日志"
    content = log_path.read_text(encoding="utf-8", errors="replace")[-50000:]
    for provider in session.scalars(select(ProviderConfig)).all():
        if provider.api_key_encrypted:
            try:
                content = content.replace(box.decrypt(provider.api_key_encrypted), "[redacted]")
            except ValueError:
                pass
    return content


@app.get("/api/runs/{run_id}/export.csv")
def export_run(run_id: str, session: Session = Depends(get_db)) -> StreamingResponse:
    """Export a run's leaderboard per METHODOLOGY §7.3 reporting requirements.

    The CSV must carry enough metadata (dataset SHA, runner version, run timestamps,
    protocol, compliance) for a third party to interpret the numbers without the UI.
    Per-benchmark scores, Wilson CIs and error-type breakdowns are also included so
    downstream tooling does not need to re-query the API.
    """
    data = leaderboard(session, run_id)
    run_meta = data.get("run") or {}
    benchmark_defs = data.get("benchmarks", [])
    benchmark_ids = [item["id"] for item in benchmark_defs]
    # Aggregate per-(provider, benchmark) error_type distribution from raw attempts so
    # the CSV can surface failure modes without forcing a separate API call.
    error_distribution: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: defaultdict(int))
    dataset_revisions: dict[tuple[str, str], str] = {}
    runner_versions: dict[tuple[str, str], str] = {}
    attempts = session.scalars(
        select(Attempt).where(Attempt.suite_run_id == run_id)
    ).all()
    for attempt in attempts:
        key = (attempt.provider_config_id, attempt.benchmark_id)
        if attempt.error_type:
            error_distribution[key][attempt.error_type] += 1
        if attempt.dataset_revision:
            dataset_revisions[key] = attempt.dataset_revision
        if attempt.runner_version:
            runner_versions[key] = attempt.runner_version

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    header = [
        "rank",
        "model",
        "model_id",
        "slot",
        "index_score",
        "coverage",
        "provisional",
        "cost_usd",
        "duration_seconds",
        "input_tokens",
        "output_tokens",
        "protocol",
        "index_name",
        "run_id",
        "run_status",
        "run_created_at",
        "run_started_at",
        "run_finished_at",
    ]
    for benchmark_id in benchmark_ids:
        header.extend(
            [
                f"{benchmark_id}_score",
                f"{benchmark_id}_solved",
                f"{benchmark_id}_total",
                f"{benchmark_id}_ci_low",
                f"{benchmark_id}_ci_high",
                f"{benchmark_id}_attempts_completed",
                f"{benchmark_id}_attempts_planned",
                f"{benchmark_id}_dataset_revision",
                f"{benchmark_id}_runner_version",
                f"{benchmark_id}_error_types",
            ]
        )
    writer.writerow(header)
    for row in data["rows"]:
        provider_id = row["provider_id"]
        line = [
            row["rank"],
            row["model"],
            row["model_id"],
            row["slot"],
            row["index_score"],
            row["coverage"],
            row["provisional"],
            row["cost_usd"],
            row["duration_seconds"],
            row["input_tokens"],
            row["output_tokens"],
            run_meta.get("protocol", ""),
            run_meta.get("index_name", ""),
            run_meta.get("id", ""),
            run_meta.get("status", ""),
            run_meta.get("created_at", ""),
            run_meta.get("started_at", "") or "",
            run_meta.get("finished_at", "") or "",
        ]
        per_benchmark = row.get("benchmarks", {})
        for benchmark_id in benchmark_ids:
            entry = per_benchmark.get(benchmark_id, {})
            key = (provider_id, benchmark_id)
            error_types = error_distribution.get(key, {})
            error_str = ";".join(f"{k}:{v}" for k, v in sorted(error_types.items()))
            line.extend(
                [
                    entry.get("score", ""),
                    entry.get("solved", 0),
                    entry.get("total", 0),
                    entry.get("ci_low", ""),
                    entry.get("ci_high", ""),
                    entry.get("completed_attempts", 0),
                    entry.get("planned_attempts", 0),
                    dataset_revisions.get(key, ""),
                    runner_versions.get(key, ""),
                    error_str,
                ]
            )
        writer.writerow(line)
    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="eval-{run_id}.csv"'},
    )


@app.get("/api/events")
async def events() -> StreamingResponse:
    """SSE 推送所有活跃 run 的状态变化及 running attempt 的 ETA。

    与旧版仅推送"最新一个 run"不同，新版本：
    - 推送所有非终态（queued/running/cancelling）run 及其 attempt 计数；
    - 对每个 running attempt 计算 elapsed_seconds 与 eta_seconds（基于同
      (provider, benchmark) 历史 completed attempt 的平均 duration_seconds）；
    - 用 hash 去重，仅在状态变化时发 update 事件，否则发 keepalive。
    """
    async def stream():
        last_signature = ""
        while True:
            payload = await asyncio.to_thread(_build_events_payload)
            encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
            if encoded != last_signature:
                yield f"event: update\ndata: {encoded}\n\n"
                last_signature = encoded
            else:
                yield ": keepalive\n\n"
            await asyncio.sleep(2)

    return StreamingResponse(stream(), media_type="text/event-stream")


def _build_events_payload() -> dict[str, Any]:
    """构造 SSE payload：所有活跃 run + running attempt 的 elapsed/ETA。"""
    with SessionLocal() as session:
        active_runs = session.scalars(
            select(SuiteRun)
            .where(SuiteRun.status.in_(("queued", "running", "cancelling")))
            .order_by(SuiteRun.created_at.desc())
        ).all()
        providers_map = {p.id: p for p in session.scalars(select(ProviderConfig)).all()}
        runs_payload: list[dict[str, Any]] = []
        for run in active_runs:
            attempts = session.scalars(
                select(Attempt).where(Attempt.suite_run_id == run.id)
            ).all()
            counts: dict[str, int] = defaultdict(int)
            running_attempts_payload: list[dict[str, Any]] = []
            for attempt in attempts:
                counts[attempt.status] += 1
                if attempt.status == "running":
                    provider = providers_map.get(attempt.provider_config_id)
                    elapsed = _elapsed_since(attempt.started_at)
                    eta = _estimate_attempt_eta(
                        session,
                        attempt.provider_config_id,
                        attempt.benchmark_id,
                        elapsed,
                    )
                    running_attempts_payload.append(
                        {
                            "id": attempt.id,
                            "model": provider.display_name if provider else "unknown",
                            "benchmark_id": attempt.benchmark_id,
                            "benchmark_name": attempt.benchmark_name,
                            "harness": attempt.harness,
                            "repeat": attempt.repeat_index + 1,
                            "started_at": attempt.started_at.isoformat()
                            if attempt.started_at
                            else None,
                            "elapsed_seconds": round(elapsed, 1),
                            "eta_seconds": eta,
                        }
                    )
            runs_payload.append(
                {
                    "id": run.id,
                    "name": run.name,
                    "status": run.status,
                    "dry_run": run.dry_run,
                    "counts": dict(counts),
                    "running_attempts": running_attempts_payload,
                    "created_at": run.created_at.isoformat(),
                    "started_at": run.started_at.isoformat() if run.started_at else None,
                }
            )
        return {
            "runs": runs_payload,
            "time": datetime.now(UTC).isoformat(),
        }


def _estimate_attempt_eta(
    session: Session,
    provider_config_id: str,
    benchmark_id: str,
    elapsed_seconds: float,
) -> float | None:
    """基于同 (provider, benchmark) 历史 completed attempt 平均耗时估算剩余时间。

    若无历史样本则返回 None；若已超时则返回 0。仅用于 SSE 展示，不参与计分。
    """
    avg = session.scalar(
        select(func.avg(Attempt.duration_seconds))
        .where(
            Attempt.provider_config_id == provider_config_id,
            Attempt.benchmark_id == benchmark_id,
            Attempt.status == "completed",
            Attempt.duration_seconds > 0,
        )
    )
    if not avg:
        return None
    remaining = max(0.0, float(avg) - elapsed_seconds)
    return round(remaining, 1)


def _elapsed_since(started_at: datetime | None) -> float:
    """计算 started_at 到现在的秒数，兼容 SQLite 不保留时区的情况。

    SQLite 默认 datetime adapter 会丢弃 tzinfo，读回来是 naive datetime；与
    aware datetime 相减会抛 TypeError。这里统一转 aware 再相减。
    """
    if not started_at:
        return 0.0
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=UTC)
    return (datetime.now(UTC) - started_at).total_seconds()
