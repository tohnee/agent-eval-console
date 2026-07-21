from __future__ import annotations

from copy import deepcopy
from typing import Any

from ..catalog import benchmark_by_id, profile_by_id

AA_PROTOCOL = "aa_coding_agent_v1.2_public"
AA_COMPONENTS = {
    "deep_swe": (113, 3),
    "terminal_bench_2_1": (84, 3),
    "swe_atlas_qna": (124, 3),
}


class PlanError(ValueError):
    pass


def resolve_profile(profile_id: str, components: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    if profile_id != "custom":
        if components:
            raise PlanError("预设档位不接受自定义组件；请选择 custom")
        profile = profile_by_id(profile_id)
    else:
        if not components:
            raise PlanError("自定义评测至少选择一个 benchmark")
        profile = {
            "id": "custom",
            "name": "自定义评测",
            "description": "用户选择的任务、重复次数与 harness",
            "index_name": "Custom Coding Agent Index",
            "protocol": "custom",
            "benchmarks": deepcopy(components),
        }

    seen: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for component in profile["benchmarks"]:
        benchmark_id = str(component.get("id", ""))
        if benchmark_id in seen:
            raise PlanError(f"benchmark 重复: {benchmark_id}")
        seen.add(benchmark_id)
        benchmark = benchmark_by_id(benchmark_id)
        tasks = int(component.get("tasks", 0))
        repeats = int(component.get("repeats", 0))
        seed = int(component.get("seed", 20260718))
        if not 1 <= tasks <= int(benchmark["full_task_count"]):
            raise PlanError(f"{benchmark['name']} tasks 必须在 1..{benchmark['full_task_count']} 之间")
        if not 1 <= repeats <= 5:
            raise PlanError(f"{benchmark['name']} repeats 必须在 1..5 之间")
        harness = str(component.get("harness") or benchmark["harness"])
        supported = benchmark.get("supported_harnesses", [benchmark["harness"]])
        if harness not in supported:
            raise PlanError(f"{benchmark['name']} 不支持 harness: {harness}")
        weight = float(component.get("weight", benchmark.get("weight", 0.0)))
        if weight < 0:
            raise PlanError("权重不能为负")
        normalized.append(
            {
                "id": benchmark_id,
                "tasks": tasks,
                "repeats": repeats,
                "seed": seed,
                "weight": weight,
                "harness": harness,
            }
        )

    total_weight = sum(item["weight"] for item in normalized)
    if total_weight <= 0:
        equal = 1 / len(normalized)
        for item in normalized:
            item["weight"] = equal
    else:
        for item in normalized:
            item["weight"] /= total_weight

    resolved = deepcopy(profile)
    resolved["benchmarks"] = normalized
    resolved["estimated_attempts_per_model"] = sum(
        item["tasks"] * item["repeats"] for item in normalized
    )
    resolved["compliance"] = aa_compliance(resolved)
    return resolved


def aa_compliance(profile: dict[str, Any]) -> dict[str, Any]:
    """生成 AA v1.2 公开协议合规性报告。

    ``distinct_tasks`` 语义（P2-9 修正）：

    - 旧实现：``protocol_complete=True`` 时硬编码 321；``False`` 时只统计
      ``actual`` 中的 AA 组件 tasks，忽略非 AA 组件（如 ``tau3_banking``）。
      这导致 ``pilot`` profile 的 ``distinct_tasks=5``（deep_swe:3 +
      terminal_bench:2），而 ``task_attempts_per_model=13``（含 tau3_banking
      与 deep_swe_opencode），两个字段语义不一致。
    - 新实现：统一用 ``sum(item["tasks"] for item in actual.values())``，
      统计 profile 中所有组件的任务数之和。这样：
        * ``aa_v1_2_full`` → 321（不变，只有 AA 组件）
        * ``aa_v1_2_sample`` → 32（不变，只有 AA 组件）
        * ``pilot`` → 13（含 tau3_banking:3 + deep_swe_opencode:5）
        * ``full`` → 247（含 tau3_banking:50）
      与 ``task_attempts_per_model`` 的"统计所有组件"语义一致。
    - 注意：``distinct_tasks`` 假设各组件任务集不重叠（AA 三组件 + tau3_banking
      + deep_swe_opencode 确实不重叠）。若未来加入有任务重叠的组件，需改为按
      task_id 去重统计。
    """
    actual = {item["id"]: item for item in profile.get("benchmarks", [])}
    checks: list[dict[str, Any]] = []
    for benchmark_id, (tasks, repeats) in AA_COMPONENTS.items():
        item = actual.get(benchmark_id)
        checks.extend(
            [
                {"name": f"{benchmark_id}:tasks", "ok": bool(item and item["tasks"] == tasks)},
                {"name": f"{benchmark_id}:repeats", "ok": bool(item and item["repeats"] == repeats)},
                {
                    "name": f"{benchmark_id}:weight",
                    "ok": bool(item and abs(float(item["weight"]) - 1 / 3) < 1e-8),
                },
            ]
        )
    checks.append({"name": "only-aa-components", "ok": set(actual) == set(AA_COMPONENTS)})
    passed = sum(1 for check in checks if check["ok"])
    protocol_complete = passed == len(checks)
    return {
        "target": "Artificial Analysis Coding Agent Index v1.2 public protocol",
        "protocol_complete": protocol_complete,
        "percent": round(passed / len(checks) * 100, 1),
        # 统计 profile 中所有组件的任务数之和（不限于 AA 组件），与
        # task_attempts_per_model 的"统计所有组件"语义保持一致。
        "distinct_tasks": sum(int(item["tasks"]) for item in actual.values()),
        "task_attempts_per_model": sum(
            int(item["tasks"]) * int(item["repeats"]) for item in actual.values()
        ),
        "official_result": False,
        "disclaimer": "公开任务/重复/等权计分可复刻；AA 私有基础设施与官方名次不可复刻。",
        "checks": checks,
    }
