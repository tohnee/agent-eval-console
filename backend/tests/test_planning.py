import pytest

from app.services.planning import PlanError, aa_compliance, resolve_profile


def test_aa_v12_public_protocol_is_complete():
    profile = resolve_profile("aa_v1_2_full")
    assert profile["estimated_attempts_per_model"] == 963
    assert profile["compliance"]["protocol_complete"] is True
    assert profile["compliance"]["percent"] == 100.0
    assert profile["compliance"]["distinct_tasks"] == 321
    assert all(abs(item["weight"] - 1 / 3) < 1e-8 for item in profile["benchmarks"])


def test_custom_plan_validates_and_normalizes_weights():
    profile = resolve_profile("custom", [
        {"id": "deep_swe", "tasks": 2, "repeats": 1, "seed": 7, "weight": 2},
        {"id": "terminal_bench_2_1", "tasks": 3, "repeats": 2, "seed": 7, "weight": 1},
    ])
    assert profile["estimated_attempts_per_model"] == 8
    assert profile["benchmarks"][0]["weight"] == pytest.approx(2 / 3)
    assert profile["compliance"]["protocol_complete"] is False


def test_custom_plan_rejects_oversized_component():
    with pytest.raises(PlanError):
        resolve_profile("custom", [{"id": "deep_swe", "tasks": 114, "repeats": 1}])


def test_immutable_profile_does_not_accept_overrides():
    with pytest.raises(PlanError):
        resolve_profile("aa_v1_2_full", [{"id": "deep_swe", "tasks": 1, "repeats": 1}])


# ============================================================
# P2-9: distinct_tasks 语义修正测试
# ============================================================
#
# 旧实现：distinct_tasks 在 protocol_complete=False 时只统计 AA 组件，
# 忽略非 AA 组件（如 tau3_banking），导致与 task_attempts_per_model
# 语义不一致。
#
# 新实现：distinct_tasks 统计 profile 中所有组件的 tasks 之和。


def test_distinct_tasks_counts_all_components_in_pilot_profile():
    """pilot profile 含 deep_swe:3 + terminal_bench:2 + tau3_banking:3 +
    deep_swe_opencode:5 = 13 个独特任务（旧实现只返回 5，漏算 tau3_banking
    与 deep_swe_opencode）。

    P2-9 回归测试：验证非 AA 组件也被计入 distinct_tasks。
    """
    profile = resolve_profile("pilot")
    assert profile["compliance"]["distinct_tasks"] == 13, (
        f"pilot 应统计所有组件任务数 3+2+3+5=13，实际: "
        f"{profile['compliance']['distinct_tasks']}"
    )
    # task_attempts_per_model 也统计所有组件，两者语义一致
    assert profile["compliance"]["task_attempts_per_model"] == 13


def test_distinct_tasks_counts_all_components_in_full_profile():
    """full profile 含 deep_swe:113 + terminal_bench:84 + tau3_banking:50
    = 247 个独特任务（旧实现只返回 197，漏算 tau3_banking:50）。"""
    profile = resolve_profile("full")
    assert profile["compliance"]["distinct_tasks"] == 247, (
        f"full 应统计所有组件任务数 113+84+50=247，实际: "
        f"{profile['compliance']['distinct_tasks']}"
    )


def test_distinct_tasks_aa_v12_full_still_321():
    """aa_v1_2_full 只有 AA 三组件，distinct_tasks 仍为 321（回归）。"""
    profile = resolve_profile("aa_v1_2_full")
    assert profile["compliance"]["distinct_tasks"] == 321


def test_distinct_tasks_aa_v12_sample_still_32():
    """aa_v1_2_sample 只有 AA 三组件子集，distinct_tasks 仍为 32（回归）。"""
    profile = resolve_profile("aa_v1_2_sample")
    assert profile["compliance"]["distinct_tasks"] == 32


def test_distinct_tasks_consistent_with_task_attempts_per_model_when_repeats_one():
    """当所有组件 repeats=1 时，distinct_tasks 应等于 task_attempts_per_model。

    这是语义一致性的核心验证：两者都统计所有组件，只是 task_attempts_per_model
    额外乘以 repeats。当 repeats 全为 1 时，二者必须相等。
    """
    profile = resolve_profile("custom", [
        {"id": "deep_swe", "tasks": 5, "repeats": 1, "weight": 1},
        {"id": "terminal_bench_2_1", "tasks": 3, "repeats": 1, "weight": 1},
        {"id": "tau3_banking", "tasks": 2, "repeats": 1, "weight": 1},
    ])
    c = profile["compliance"]
    assert c["distinct_tasks"] == 10  # 5+3+2
    assert c["task_attempts_per_model"] == 10  # 5*1+3*1+2*1


def test_distinct_tasks_independent_of_repeats():
    """distinct_tasks 不应受 repeats 影响（它是任务数，不是尝试数）。"""
    profile_repeats_1 = resolve_profile("custom", [
        {"id": "deep_swe", "tasks": 5, "repeats": 1, "weight": 1},
    ])
    profile_repeats_3 = resolve_profile("custom", [
        {"id": "deep_swe", "tasks": 5, "repeats": 3, "weight": 1},
    ])
    assert profile_repeats_1["compliance"]["distinct_tasks"] == 5
    assert profile_repeats_3["compliance"]["distinct_tasks"] == 5
    # 但 task_attempts_per_model 应随 repeats 变化
    assert profile_repeats_1["compliance"]["task_attempts_per_model"] == 5
    assert profile_repeats_3["compliance"]["task_attempts_per_model"] == 15


def test_aa_compliance_directly_with_mixed_components():
    """直接调用 aa_compliance 验证混合组件（AA + 非 AA）的 distinct_tasks。

    构造一个含 deep_swe（AA）+ tau3_banking（非 AA）的 profile，验证
    distinct_tasks 同时计入两者。
    """
    fake_profile = {
        "benchmarks": [
            {"id": "deep_swe", "tasks": 10, "repeats": 1, "weight": 0.5},
            {"id": "tau3_banking", "tasks": 7, "repeats": 2, "weight": 0.5},
        ],
    }
    result = aa_compliance(fake_profile)
    assert result["distinct_tasks"] == 17  # 10 + 7，含非 AA 组件
    assert result["task_attempts_per_model"] == 24  # 10*1 + 7*2
    assert result["protocol_complete"] is False  # 缺 terminal_bench + swe_atlas_qna


def test_aa_compliance_empty_profile():
    """空 profile 的 distinct_tasks=0，不抛异常。"""
    result = aa_compliance({"benchmarks": []})
    assert result["distinct_tasks"] == 0
    assert result["task_attempts_per_model"] == 0
    assert result["protocol_complete"] is False
