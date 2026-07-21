#!/usr/bin/env python3
"""Catalog & profile 完整性校验脚本（P2-13 扩展覆盖）。

本脚本在 CI / 本地预检查阶段运行，确保 ``config/benchmarks.yaml`` 与
``config/profiles.yaml`` 的内容符合 EvalForge 评测控制台的隐式契约。

校验维度：

1. **Benchmark catalog 完整性**：必填字段、ID 唯一、runner/category 合法、
   ``full_task_count > 0``、``default_timeout_seconds > 0``、AA 组件标记
   ``aa_v1_2: true``、``swe_atlas_qna.requires_judge`` 等。
2. **Profile catalog 完整性**：必填字段、ID 唯一、benchmark 引用合法、
   ``tasks <= full_task_count``、``repeats`` 与 ``seed`` 为正整数。
3. **AA v1.2 公开协议合规性**：``aa_v1_2_full`` 必须含 3 组件等权、3 次重复、
   321 个独特任务、963 task-runs / 模型、``immutable: true``。
4. **AA v1.2 sample 合规性**：三组件等权、子集 ``tasks < full_task_count``。
5. **非 AA profile 一致性**：``pilot`` / ``lean`` / ``full`` 的权重和为 1.0
   （含 weight=0 的参考组件不计入分母）、``estimated_attempts_per_model``
   与 ``sum(tasks * repeats)`` 一致。
6. **特殊组件不变量**：``deep_swe_opencode`` weight=0（harness 消融实验）；
   ``terminal_bench_2_1.include_tasks`` 长度等于 ``full_task_count``；
   ``swe_atlas_qna.requires_judge: true``。
7. **seed 一致性**：同一 profile 内所有组件的 ``seed`` 必须相同（quartet 排程
   要求确定性配对，不同 seed 会破坏配对可比性）。

退出码：``0`` 表示全部通过；``1`` 表示至少一项失败。
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
BENCHMARKS_PATH = ROOT / "config/benchmarks.yaml"
PROFILES_PATH = ROOT / "config/profiles.yaml"

# AA v1.2 公开协议的官方参数（来自 Artificial Analysis 公开报告）
AA_EXPECTED = {
    "deep_swe": {"tasks": 113, "repeats": 3},
    "terminal_bench_2_1": {"tasks": 84, "repeats": 3},
    "swe_atlas_qna": {"tasks": 124, "repeats": 3},
}
AA_DISTINCT_TASKS = sum(item["tasks"] for item in AA_EXPECTED.values())  # 321
AA_TASK_RUNS_PER_MODEL = sum(item["tasks"] * item["repeats"] for item in AA_EXPECTED.values())  # 963

VALID_RUNNERS = {"pier", "harbor", "tau3"}
VALID_CATEGORIES = {"coding", "coding_agent", "agent", "harness_ablation"}


class ValidationError(Exception):
    """单条校验失败。"""


class Validator:
    """累积式校验器：收集所有失败项而非首错即退。"""

    def __init__(self) -> None:
        self.errors: list[str] = []
        self.passed: list[str] = []

    def check(self, name: str, condition: bool, detail: str = "") -> None:
        if condition:
            self.passed.append(name)
        else:
            msg = f"[FAIL] {name}"
            if detail:
                msg += f": {detail}"
            self.errors.append(msg)

    def report(self) -> int:
        """打印报告，返回退出码（0=pass, 1=fail）。"""
        for name in self.passed:
            print(f"  [OK]   {name}")
        for msg in self.errors:
            print(f"  {msg}")
        total = len(self.passed) + len(self.errors)
        print(
            f"\n校验结果：{len(self.passed)}/{total} 通过，"
            f"{len(self.errors)} 失败"
        )
        return 0 if not self.errors else 1


def _load_yaml(path: Path) -> Any:
    if not path.exists():
        raise ValidationError(f"配置文件不存在: {path}")
    try:
        return yaml.safe_load(path.read_text())
    except yaml.YAMLError as exc:
        raise ValidationError(f"YAML 解析失败 {path}: {exc}")


def _validate_benchmark_catalog(
    benchmarks: dict[str, dict[str, Any]],
    v: Validator,
) -> None:
    """校验 benchmarks.yaml 的字段完整性。"""
    v.check("catalog:benchmarks-non-empty", bool(benchmarks))

    required_fields = {
        "id", "name", "category", "runner", "harness",
        "full_task_count", "default_timeout_seconds", "license",
    }
    for bid, bench in benchmarks.items():
        prefix = f"benchmark:{bid}"
        # 必填字段
        missing = required_fields - set(bench.keys())
        v.check(f"{prefix}:required-fields", not missing, f"缺失字段 {missing}")

        # ID 一致性（dict key 与内部 id 字段必须一致）
        v.check(
            f"{prefix}:id-consistent",
            bench.get("id") == bid,
            f"内部 id={bench.get('id')!r} 与 key={bid!r} 不一致",
        )

        # runner 合法
        v.check(
            f"{prefix}:runner-valid",
            bench.get("runner") in VALID_RUNNERS,
            f"runner={bench.get('runner')!r} 不在 {VALID_RUNNERS}",
        )

        # category 合法
        v.check(
            f"{prefix}:category-valid",
            bench.get("category") in VALID_CATEGORIES,
            f"category={bench.get('category')!r} 不在 {VALID_CATEGORIES}",
        )

        # full_task_count 为正整数
        ftc = bench.get("full_task_count")
        v.check(
            f"{prefix}:full_task_count-positive",
            isinstance(ftc, int) and ftc > 0,
            f"full_task_count={ftc!r} 必须为正整数",
        )

        # default_timeout_seconds 为正
        dts = bench.get("default_timeout_seconds")
        v.check(
            f"{prefix}:default_timeout-positive",
            isinstance(dts, int) and dts > 0,
            f"default_timeout_seconds={dts!r} 必须为正整数",
        )

        # weight 在 [0, 1]
        weight = bench.get("weight", 0.0)
        v.check(
            f"{prefix}:weight-range",
            isinstance(weight, (int, float)) and 0 <= weight <= 1,
            f"weight={weight!r} 必须在 [0, 1]",
        )

        # supported_harnesses 包含默认 harness
        sh = bench.get("supported_harnesses", [])
        v.check(
            f"{prefix}:harness-in-supported",
            bench.get("harness") in sh,
            f"harness={bench.get('harness')!r} 不在 supported_harnesses={sh}",
        )

        # AA 组件必须标记 aa_v1_2: true
        if bid in AA_EXPECTED:
            v.check(
                f"{prefix}:aa-v1-2-flag",
                bench.get("aa_v1_2") is True,
                "AA v1.2 组件必须设置 aa_v1_2: true",
            )

        # swe_atlas_qna 必须标记 requires_judge: true（LLM-as-judge 评分）
        if bid == "swe_atlas_qna":
            v.check(
                f"{prefix}:requires-judge",
                bench.get("requires_judge") is True,
                "swe_atlas_qna 必须设置 requires_judge: true",
            )

        # deep_swe_opencode 是 harness 消融实验，weight 必须=0（不进入综合分）
        if bid == "deep_swe_opencode":
            v.check(
                f"{prefix}:weight-zero-for-ablation",
                bench.get("weight") == 0.0,
                f"deep_swe_opencode 是 harness 消融，weight 必须=0，实际={bench.get('weight')}",
            )

        # terminal_bench_2_1 的 include_tasks 长度必须等于 full_task_count
        if bid == "terminal_bench_2_1":
            inc = bench.get("include_tasks", [])
            v.check(
                f"{prefix}:include-tasks-count",
                len(inc) == bench.get("full_task_count"),
                f"include_tasks 长度 {len(inc)} != full_task_count {bench.get('full_task_count')}",
            )
            # include_tasks 不能有重复
            v.check(
                f"{prefix}:include-tasks-unique",
                len(inc) == len(set(inc)),
                f"include_tasks 存在重复项",
            )


def _validate_profile_catalog(
    profiles: dict[str, dict[str, Any]],
    benchmarks: dict[str, dict[str, Any]],
    v: Validator,
) -> None:
    """校验 profiles.yaml 的字段完整性与跨引用一致性。"""
    v.check("catalog:profiles-non-empty", bool(profiles))

    required_profile_fields = {"id", "name", "description", "index_name", "protocol", "benchmarks"}
    required_component_fields = {"id", "tasks", "repeats", "seed", "weight"}

    for pid, profile in profiles.items():
        prefix = f"profile:{pid}"

        # 必填字段
        missing = required_profile_fields - set(profile.keys())
        v.check(f"{prefix}:required-fields", not missing, f"缺失字段 {missing}")

        # ID 一致性
        v.check(
            f"{prefix}:id-consistent",
            profile.get("id") == pid,
            f"内部 id={profile.get('id')!r} 与 key={pid!r} 不一致",
        )

        components = profile.get("benchmarks", [])
        v.check(f"{prefix}:components-non-empty", bool(components))

        # 每个组件的字段校验
        seen_components: set[str] = set()
        seeds: set[int] = set()
        for i, comp in enumerate(components):
            cid = comp.get("id")
            cprefix = f"{prefix}:component[{i}]({cid})"

            # 必填字段
            c_missing = required_component_fields - set(comp.keys())
            v.check(f"{cprefix}:required-fields", not c_missing, f"缺失字段 {c_missing}")

            # 组件 ID 在 benchmarks.yaml 中存在
            v.check(
                f"{cprefix}:benchmark-exists",
                cid in benchmarks,
                f"benchmark {cid!r} 不在 benchmarks.yaml",
            )

            # 组件 ID 在 profile 内不重复
            v.check(
                f"{cprefix}:no-duplicate",
                cid not in seen_components,
                f"组件 {cid!r} 在 profile 内重复",
            )
            seen_components.add(cid)

            # tasks 在 1..full_task_count 之间
            tasks = comp.get("tasks", 0)
            ftc = benchmarks.get(cid, {}).get("full_task_count", 0)
            v.check(
                f"{cprefix}:tasks-in-range",
                isinstance(tasks, int) and 1 <= tasks <= ftc,
                f"tasks={tasks} 必须在 1..{ftc}",
            )

            # repeats 在 1..5 之间（与 planning.py 一致）
            repeats = comp.get("repeats", 0)
            v.check(
                f"{cprefix}:repeats-in-range",
                isinstance(repeats, int) and 1 <= repeats <= 5,
                f"repeats={repeats} 必须在 1..5",
            )

            # seed 为正整数
            seed = comp.get("seed", 0)
            v.check(
                f"{cprefix}:seed-positive",
                isinstance(seed, int) and seed > 0,
                f"seed={seed} 必须为正整数",
            )
            seeds.add(seed)

            # weight 非负
            weight = comp.get("weight", 0.0)
            v.check(
                f"{cprefix}:weight-non-negative",
                isinstance(weight, (int, float)) and weight >= 0,
                f"weight={weight} 不能为负",
            )

            # harness 在 supported_harnesses 中（如果显式指定）
            if "harness" in comp:
                supported = benchmarks.get(cid, {}).get("supported_harnesses", [])
                v.check(
                    f"{cprefix}:harness-supported",
                    comp["harness"] in supported,
                    f"harness={comp['harness']} 不在 supported={supported}",
                )

        # seed 一致性：quartet 排程要求同一 profile 内所有组件的 seed 相同
        v.check(
            f"{prefix}:seed-consistent",
            len(seeds) <= 1,
            f"profile 内 seed 不一致: {seeds}（quartet 排程要求同一 profile 内 seed 一致）",
        )

        # 权重和：非参考组件（weight>0）的权重和必须为 1.0（容差 1e-6）
        # weight=0 的参考组件（如 deep_swe_opencode）不计入分母
        scoring_weights = [c.get("weight", 0.0) for c in components if c.get("weight", 0.0) > 0]
        if scoring_weights:
            weight_sum = sum(scoring_weights)
            v.check(
                f"{prefix}:scoring-weights-sum-to-1",
                abs(weight_sum - 1.0) < 1e-6,
                f"计分组件权重和={weight_sum}（应为 1.0）",
            )

        # estimated_attempts_per_model 与 sum(tasks * repeats) 一致
        est = profile.get("estimated_attempts_per_model")
        if est is not None and components:
            actual = sum(c.get("tasks", 0) * c.get("repeats", 0) for c in components)
            v.check(
                f"{prefix}:estimated-attempts-accurate",
                est == actual,
                f"estimated_attempts_per_model={est} != 实际 {actual}",
            )


def _validate_aa_v1_2_full(
    profiles: dict[str, dict[str, Any]],
    benchmarks: dict[str, dict[str, Any]],
    v: Validator,
) -> None:
    """校验 aa_v1_2_full profile 的 AA 公开协议合规性。"""
    aa = profiles.get("aa_v1_2_full")
    v.check("aa-v1-2-full:profile-exists", aa is not None, "aa_v1_2_full profile 不存在")
    if not aa:
        return

    actual = {item["id"]: item for item in aa["benchmarks"]}

    # 必须恰好含 AA 三组件
    v.check(
        "aa-v1-2-full:only-aa-components",
        set(actual) == set(AA_EXPECTED),
        f"组件集 {set(actual)} != {set(AA_EXPECTED)}",
    )

    # 必须标记 immutable: true（防止用户篡改任务数）
    v.check(
        "aa-v1-2-full:immutable",
        aa.get("immutable") is True,
        "aa_v1_2_full 必须设置 immutable: true",
    )

    # 三组件等权 1/3
    for bid in AA_EXPECTED:
        if bid in actual:
            v.check(
                f"aa-v1-2-full:{bid}:weight-equal",
                abs(float(actual[bid]["weight"]) - 1 / 3) < 1e-8,
                f"weight={actual[bid]['weight']}（应为 1/3）",
            )

    # tasks / repeats 与 AA 官方参数一致
    for bid, expected in AA_EXPECTED.items():
        if bid in actual:
            v.check(
                f"aa-v1-2-full:{bid}:tasks",
                actual[bid]["tasks"] == expected["tasks"],
                f"tasks={actual[bid]['tasks']}（应为 {expected['tasks']}）",
            )
            v.check(
                f"aa-v1-2-full:{bid}:repeats",
                actual[bid]["repeats"] == expected["repeats"],
                f"repeats={actual[bid]['repeats']}（应为 {expected['repeats']}）",
            )

    # 独特任务总数 = 321
    distinct = sum(item["tasks"] for item in actual.values())
    v.check(
        "aa-v1-2-full:distinct-tasks-321",
        distinct == AA_DISTINCT_TASKS,
        f"distinct_tasks={distinct}（应为 {AA_DISTINCT_TASKS}）",
    )

    # 每模型 task-runs = 963
    task_runs = sum(item["tasks"] * item["repeats"] for item in actual.values())
    v.check(
        "aa-v1-2-full:task-runs-963",
        task_runs == AA_TASK_RUNS_PER_MODEL,
        f"task_runs={task_runs}（应为 {AA_TASK_RUNS_PER_MODEL}）",
    )

    # estimated_attempts_per_model 必须等于 963
    v.check(
        "aa-v1-2-full:estimated-attempts-963",
        aa.get("estimated_attempts_per_model") == AA_TASK_RUNS_PER_MODEL,
        f"estimated_attempts_per_model={aa.get('estimated_attempts_per_model')}",
    )

    # protocol 字段
    v.check(
        "aa-v1-2-full:protocol-name",
        aa.get("protocol") == "aa_coding_agent_v1.2_public",
        f"protocol={aa.get('protocol')}",
    )

    # benchmark catalog 中 AA 三组件的 full_task_count 必须与 AA_EXPECTED 一致
    for bid, expected in AA_EXPECTED.items():
        v.check(
            f"aa-v1-2-full:catalog:{bid}:full-task-count",
            benchmarks.get(bid, {}).get("full_task_count") == expected["tasks"],
            f"catalog full_task_count={benchmarks.get(bid, {}).get('full_task_count')}",
        )


def _validate_aa_v1_2_sample(
    profiles: dict[str, dict[str, Any]],
    benchmarks: dict[str, dict[str, Any]],
    v: Validator,
) -> None:
    """校验 aa_v1_2_sample profile：三组件等权、子集 tasks < full_task_count。"""
    sample = profiles.get("aa_v1_2_sample")
    v.check("aa-v1-2-sample:profile-exists", sample is not None, "aa_v1_2_sample profile 不存在")
    if not sample:
        return

    actual = {item["id"]: item for item in sample["benchmarks"]}

    # 必须恰好含 AA 三组件
    v.check(
        "aa-v1-2-sample:only-aa-components",
        set(actual) == set(AA_EXPECTED),
        f"组件集 {set(actual)} != {set(AA_EXPECTED)}",
    )

    # 三组件等权 1/3
    for bid in AA_EXPECTED:
        if bid in actual:
            v.check(
                f"aa-v1-2-sample:{bid}:weight-equal",
                abs(float(actual[bid]["weight"]) - 1 / 3) < 1e-8,
                f"weight={actual[bid]['weight']}（应为 1/3）",
            )

    # sample 必须是子集：tasks < full_task_count（确定性配对子集）
    for bid in AA_EXPECTED:
        if bid in actual:
            ftc = benchmarks.get(bid, {}).get("full_task_count", 0)
            v.check(
                f"aa-v1-2-sample:{bid}:subset",
                actual[bid]["tasks"] < ftc,
                f"tasks={actual[bid]['tasks']} 必须小于 full_task_count={ftc}",
            )

    # sample 的 protocol 字段
    v.check(
        "aa-v1-2-sample:protocol-name",
        sample.get("protocol") == "aa_coding_agent_v1.2_sample",
        f"protocol={sample.get('protocol')}",
    )


def _validate_custom_profiles(
    profiles: dict[str, dict[str, Any]],
    benchmarks: dict[str, dict[str, Any]],
    v: Validator,
) -> None:
    """校验非 AA profile（pilot / lean / full）的不变量。"""
    custom_profiles = ["pilot", "lean", "full"]
    for pid in custom_profiles:
        profile = profiles.get(pid)
        v.check(f"{pid}:profile-exists", profile is not None, f"{pid} profile 不存在")
        if not profile:
            continue

        # 必须不是 immutable（仅 aa_v1_2_full 不可变）
        v.check(
            f"{pid}:not-immutable",
            not profile.get("immutable", False),
            f"{pid} 不应是 immutable",
        )

        # 必须不是 AA 协议（自定义协议）
        v.check(
            f"{pid}:custom-protocol",
            profile.get("protocol") not in {"aa_coding_agent_v1.2_public", "aa_coding_agent_v1.2_sample"},
            f"{pid} protocol={profile.get('protocol')}（不应是 AA 协议）",
        )

        # pilot 必须包含 deep_swe_opencode（weight=0 的 harness 消融参考）
        if pid == "pilot":
            actual_ids = {c["id"] for c in profile["benchmarks"]}
            v.check(
                f"{pid}:includes-deep-swe-opencode",
                "deep_swe_opencode" in actual_ids,
                f"pilot 应包含 deep_swe_opencode（harness 消融参考），实际组件: {actual_ids}",
            )
            # 验证 deep_swe_opencode 在 pilot 中 weight=0
            for c in profile["benchmarks"]:
                if c["id"] == "deep_swe_opencode":
                    v.check(
                        f"{pid}:deep-swe-opencode-weight-zero",
                        c.get("weight") == 0.0,
                        f"deep_swe_opencode weight={c.get('weight')}（应为 0）",
                    )

        # full profile 不应包含 deep_swe_opencode（避免全量成本翻倍）
        if pid == "full":
            actual_ids = {c["id"] for c in profile["benchmarks"]}
            v.check(
                f"{pid}:excludes-deep-swe-opencode",
                "deep_swe_opencode" not in actual_ids,
                f"full 不应包含 deep_swe_opencode（避免成本翻倍），实际组件: {actual_ids}",
            )

        # 所有组件的 tasks 不能超过 catalog 中的 full_task_count
        for c in profile["benchmarks"]:
            bid = c["id"]
            ftc = benchmarks.get(bid, {}).get("full_task_count", 0)
            v.check(
                f"{pid}:{bid}:tasks-within-full-task-count",
                c.get("tasks", 0) <= ftc,
                f"tasks={c.get('tasks')} > full_task_count={ftc}",
            )


def main() -> int:
    v = Validator()

    try:
        benchmarks_raw = _load_yaml(BENCHMARKS_PATH)
        profiles_raw = _load_yaml(PROFILES_PATH)
    except ValidationError as exc:
        print(f"配置加载失败: {exc}", file=sys.stderr)
        return 1

    # 转为 dict（key=id）以便快速查找；同时检查 ID 唯一性
    benchmarks: dict[str, dict[str, Any]] = {}
    for item in benchmarks_raw.get("benchmarks", []):
        bid = item.get("id")
        v.check(
            f"catalog:benchmark-id-unique:{bid}",
            bid not in benchmarks,
            f"benchmark id {bid!r} 重复",
        )
        if bid:
            benchmarks[bid] = item

    profiles: dict[str, dict[str, Any]] = {}
    for item in profiles_raw.get("profiles", []):
        pid = item.get("id")
        v.check(
            f"catalog:profile-id-unique:{pid}",
            pid not in profiles,
            f"profile id {pid!r} 重复",
        )
        if pid:
            profiles[pid] = item

    print("=" * 60)
    print("1/5  Benchmark catalog 完整性校验")
    print("=" * 60)
    _validate_benchmark_catalog(benchmarks, v)

    print("\n" + "=" * 60)
    print("2/5  Profile catalog 完整性校验")
    print("=" * 60)
    _validate_profile_catalog(profiles, benchmarks, v)

    print("\n" + "=" * 60)
    print("3/5  AA v1.2 公开协议合规性（aa_v1_2_full）")
    print("=" * 60)
    _validate_aa_v1_2_full(profiles, benchmarks, v)

    print("\n" + "=" * 60)
    print("4/5  AA v1.2 sample 合规性（aa_v1_2_sample）")
    print("=" * 60)
    _validate_aa_v1_2_sample(profiles, benchmarks, v)

    print("\n" + "=" * 60)
    print("5/5  自定义 profile 不变量（pilot / lean / full）")
    print("=" * 60)
    _validate_custom_profiles(profiles, benchmarks, v)

    print("\n" + "=" * 60)
    print("校验报告")
    print("=" * 60)
    return v.report()


if __name__ == "__main__":
    sys.exit(main())
