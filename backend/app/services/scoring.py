import json
import math
from collections import defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Attempt, ProviderConfig, SuiteRun


def wilson_interval(successes: int, total: int, z: float = 1.96) -> tuple[float, float]:
    if total <= 0:
        return (0.0, 0.0)
    p = successes / total
    denominator = 1 + z * z / total
    center = (p + z * z / (2 * total)) / denominator
    margin = z * math.sqrt((p * (1 - p) + z * z / (4 * total)) / total) / denominator
    return (max(0.0, center - margin), min(1.0, center + margin))


def leaderboard(session: Session, run_id: str | None = None) -> dict[str, Any]:
    if run_id is None:
        run = session.scalar(select(SuiteRun).order_by(SuiteRun.created_at.desc()).limit(1))
    else:
        run = session.get(SuiteRun, run_id)
    if not run:
        return {"run": None, "rows": [], "benchmarks": []}

    providers = {p.id: p for p in session.scalars(select(ProviderConfig)).all()}
    attempts = session.scalars(
        select(Attempt).where(Attempt.suite_run_id == run.id).order_by(Attempt.created_at)
    ).all()
    snapshot = json.loads(run.config_snapshot_json or "{}")
    profile = snapshot.get("profile", {})
    components = {item["id"]: item for item in profile.get("benchmarks", [])}
    benchmark_catalog = {item["id"]: item for item in snapshot.get("benchmarks", [])}
    grouped: dict[str, list[Attempt]] = defaultdict(list)
    for attempt in attempts:
        grouped[attempt.provider_config_id].append(attempt)

    rows: list[dict[str, Any]] = []
    for provider_id, provider_attempts in grouped.items():
        provider = providers.get(provider_id)
        if not provider:
            continue
        per_benchmark: dict[str, dict[str, Any]] = {}
        total_cost = 0.0
        total_duration = 0.0
        total_input = 0
        total_output = 0
        completed_weight = 0.0
        weighted_score = 0.0
        total_required_weight = sum(float(item.get("weight", 0)) for item in components.values())
        for benchmark_id in sorted({a.benchmark_id for a in provider_attempts}):
            subset = [
                a for a in provider_attempts if a.benchmark_id == benchmark_id and a.status == "completed"
            ]
            all_subset = [a for a in provider_attempts if a.benchmark_id == benchmark_id]
            rewards: list[float] = []
            for attempt in subset:
                try:
                    rewards.extend(float(x) for x in json.loads(attempt.reward_vector_json or "[]"))
                except (ValueError, TypeError, json.JSONDecodeError):
                    pass
            score = sum(rewards) / len(rewards) if rewards else None
            solved = sum(1 for reward in rewards if reward >= 1.0)
            low, high = wilson_interval(solved, len(rewards))
            benchmark_cost = sum(a.estimated_cost_usd for a in all_subset)
            total_cost += benchmark_cost
            total_duration += sum(a.duration_seconds for a in all_subset)
            total_input += sum(a.input_tokens for a in all_subset)
            total_output += sum(a.output_tokens for a in all_subset)
            per_benchmark[benchmark_id] = {
                "score": None if score is None else round(score * 100, 2),
                "solved": solved,
                "total": len(rewards),
                "ci_low": round(low * 100, 2),
                "ci_high": round(high * 100, 2),
                "completed_attempts": len(subset),
                "planned_attempts": len(all_subset),
                "cost_usd": round(benchmark_cost, 4),
                "status": _group_status(all_subset),
            }
            weight = float(components.get(benchmark_id, {}).get("weight", 0.0))
            if score is not None and weight > 0:
                completion_ratio = len(subset) / len(all_subset) if all_subset else 0.0
                weighted_score += score * weight * completion_ratio
                completed_weight += weight * completion_ratio

        coverage = completed_weight / total_required_weight if total_required_weight else 0.0
        index_score = weighted_score / completed_weight if completed_weight else None
        rows.append(
            {
                "provider_id": provider.id,
                "slot": provider.slot,
                "model": provider.display_name,
                "model_id": provider.model_id,
                "index_score": None if index_score is None else round(index_score * 100, 2),
                "coverage": round(coverage * 100, 1),
                "provisional": coverage < 0.999,
                "cost_usd": round(total_cost, 4),
                "duration_seconds": round(total_duration, 1),
                "input_tokens": total_input,
                "output_tokens": total_output,
                "benchmarks": per_benchmark,
            }
        )
    rows.sort(
        key=lambda row: (
            row["coverage"],
            -1 if row["index_score"] is None else row["index_score"],
        ),
        reverse=True,
    )
    for index, row in enumerate(rows, start=1):
        row["rank"] = index
    return {
        "run": {
            "id": run.id,
            "name": run.name,
            "profile_id": run.profile_id,
            "status": run.status,
            "dry_run": run.dry_run,
            "index_name": profile.get("index_name", run.name),
            "protocol": profile.get("protocol", "custom"),
            "compliance": profile.get("compliance", {}),
            "created_at": run.created_at.isoformat(),
            "started_at": run.started_at.isoformat() if run.started_at else None,
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        },
        "rows": rows,
        # benchmarks 列表是 leaderboard 的"列定义"——告诉前端应该显示哪些
        # benchmark 列。P2-10 修正：
        # - 旧实现 ``if float(component.get("weight", 0)) >= 0`` 是死代码
        #   （weight 在 resolve_profile 中已归一化为非负），等价于无过滤。
        # - 新实现显式包含所有组件（weight=0 的参考组件如 deep_swe_opencode
        #   也被评测了，前端应显示其分数），并新增 ``counts_toward_index``
        #   字段让前端区分"计分组件"（weight>0）与"参考组件"（weight=0）。
        # - 参考组件的分数不参与 index_score 计算（见上方 ``weight > 0`` 判断）。
        "benchmarks": [
            {
                "id": item["id"],
                "name": item["name"],
                "weight": component["weight"],
                "category": item["category"],
                "counts_toward_index": float(component.get("weight", 0)) > 0,
            }
            for benchmark_id, component in components.items()
            for item in [benchmark_catalog.get(benchmark_id, {"id": benchmark_id, "name": benchmark_id, "category": "unknown"})]
        ],
    }


def _group_status(attempts: list[Attempt]) -> str:
    statuses = {attempt.status for attempt in attempts}
    if "running" in statuses:
        return "running"
    if "queued" in statuses:
        return "queued"
    if statuses == {"completed"}:
        return "completed"
    if "failed" in statuses:
        return "failed"
    if "cancelled" in statuses:
        return "cancelled"
    return "pending"
