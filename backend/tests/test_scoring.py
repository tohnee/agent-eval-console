import json

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db import Base
from app.models import Attempt, ProviderConfig, SuiteRun
from app.services.scoring import leaderboard, wilson_interval


def test_wilson_interval_bounds():
    low, high = wilson_interval(7, 10)
    assert 0 < low < 0.7 < high < 1
    assert wilson_interval(0, 0) == (0.0, 0.0)


def _seed_attempt(session, run_id, provider_id, benchmark_id, rewards, *, status="completed"):
    """复用辅助：插入一条 Attempt 并写入 reward 向量。"""
    session.add(
        Attempt(
            suite_run_id=run_id,
            provider_config_id=provider_id,
            benchmark_id=benchmark_id,
            benchmark_name=benchmark_id,
            harness="h",
            repeat_index=0,
            seed=1,
            task_count=len(rewards),
            status=status,
            score=sum(rewards) / len(rewards) if rewards else 0.0,
            solved=sum(1 for r in rewards if r >= 1.0),
            total=len(rewards),
            reward_vector_json=json.dumps(rewards),
        )
    )


def test_leaderboard_weighted_score():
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
            "profile": {"index_name": "Test", "protocol": "test", "benchmarks": [
                {"id": "a", "weight": .75}, {"id": "b", "weight": .25},
            ]},
            "benchmarks": [
                {"id": "a", "name": "A", "category": "coding"},
                {"id": "b", "name": "B", "category": "agent"},
            ],
        }
        run = SuiteRun(name="run", profile_id="test", status="completed", config_snapshot_json=json.dumps(snapshot))
        session.add_all([provider, run])
        session.flush()
        for benchmark_id, rewards in (("a", [1, 1, 0, 0]), ("b", [1, 0])):
            _seed_attempt(session, run.id, provider.id, benchmark_id, rewards)
        session.commit()
        result = leaderboard(session, run.id)

    assert len(result["rows"]) == 1
    assert result["rows"][0]["index_score"] == 50.0
    assert result["rows"][0]["coverage"] == 100.0
    assert result["rows"][0]["provisional"] is False


# ============================================================
# P2-10: leaderboard benchmarks 列定义修正测试
# ============================================================
#
# 旧实现：``if float(component.get("weight", 0)) >= 0`` 是死代码
# （weight 在 resolve_profile 中已归一化为非负），等价于无过滤；
# 但概念上误导——让人以为存在 weight<0 的过滤逻辑。
#
# 新实现：显式包含所有组件（weight=0 的参考组件也出现在 benchmarks
# 列表中），并新增 ``counts_toward_index`` 字段让前端区分计分组件
# 与参考组件。


def test_leaderboard_includes_weight_zero_reference_component():
    """weight=0 的参考组件（如 deep_swe_opencode）必须出现在 benchmarks 列表中。

    旧实现的 ``if weight >= 0`` 等价于无过滤，本应包含 weight=0；但若有人
    误改成 ``if weight > 0`` 就会丢列。本测试锁定"weight=0 也保留"的行为。
    """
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
            "profile": {"index_name": "Test", "protocol": "test", "benchmarks": [
                {"id": "a", "weight": 1.0},
                {"id": "ref", "weight": 0.0},
            ]},
            "benchmarks": [
                {"id": "a", "name": "A", "category": "coding"},
                {"id": "ref", "name": "Reference", "category": "reference"},
            ],
        }
        run = SuiteRun(name="run", profile_id="test", status="completed", config_snapshot_json=json.dumps(snapshot))
        session.add_all([provider, run])
        session.flush()
        _seed_attempt(session, run.id, provider.id, "a", [1, 0])
        _seed_attempt(session, run.id, provider.id, "ref", [1, 1, 0])
        session.commit()
        result = leaderboard(session, run.id)

    benchmark_ids = {b["id"] for b in result["benchmarks"]}
    assert "ref" in benchmark_ids, "weight=0 的参考组件必须出现在 benchmarks 列定义中"
    assert "a" in benchmark_ids
    assert len(result["benchmarks"]) == 2


def test_leaderboard_counts_toward_index_field():
    """``counts_toward_index`` 字段区分计分组件（weight>0）与参考组件（weight=0）。"""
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
            "profile": {"index_name": "Test", "protocol": "test", "benchmarks": [
                {"id": "a", "weight": 0.7},
                {"id": "b", "weight": 0.3},
                {"id": "ref", "weight": 0.0},
            ]},
            "benchmarks": [
                {"id": "a", "name": "A", "category": "coding"},
                {"id": "b", "name": "B", "category": "agent"},
                {"id": "ref", "name": "Reference", "category": "reference"},
            ],
        }
        run = SuiteRun(name="run", profile_id="test", status="completed", config_snapshot_json=json.dumps(snapshot))
        session.add_all([provider, run])
        session.flush()
        _seed_attempt(session, run.id, provider.id, "a", [1, 0])
        _seed_attempt(session, run.id, provider.id, "b", [1, 0])
        _seed_attempt(session, run.id, provider.id, "ref", [1, 1, 1, 0])
        session.commit()
        result = leaderboard(session, run.id)

    by_id = {b["id"]: b for b in result["benchmarks"]}
    assert by_id["a"]["counts_toward_index"] is True
    assert by_id["b"]["counts_toward_index"] is True
    assert by_id["ref"]["counts_toward_index"] is False


def test_leaderboard_reference_component_score_excluded_from_index():
    """weight=0 的参考组件分数不计入 index_score，但 row.benchmarks 中仍显示其分数。

    构造：
    - 组件 a (weight=1.0)：rewards=[1,0] → score=0.5
    - 组件 ref (weight=0.0)：rewards=[1,1,1,1] → score=1.0（满分，但不影响 index）

    若 ref 误参与 index_score 计算，则 index_score 会变成 1.0（被满分拉高）。
    正确行为：index_score=50.0（仅来自 a）。
    """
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
            "profile": {"index_name": "Test", "protocol": "test", "benchmarks": [
                {"id": "a", "weight": 1.0},
                {"id": "ref", "weight": 0.0},
            ]},
            "benchmarks": [
                {"id": "a", "name": "A", "category": "coding"},
                {"id": "ref", "name": "Reference", "category": "reference"},
            ],
        }
        run = SuiteRun(name="run", profile_id="test", status="completed", config_snapshot_json=json.dumps(snapshot))
        session.add_all([provider, run])
        session.flush()
        _seed_attempt(session, run.id, provider.id, "a", [1, 0])
        _seed_attempt(session, run.id, provider.id, "ref", [1, 1, 1, 1])
        session.commit()
        result = leaderboard(session, run.id)

    assert len(result["rows"]) == 1
    row = result["rows"][0]
    # index_score 只由 a (weight>0) 决定，ref (weight=0) 的满分不影响
    assert row["index_score"] == 50.0
    # 但 ref 的分数仍应在 row.benchmarks 中显示（供前端展示参考组件表现）
    assert "ref" in row["benchmarks"]
    assert row["benchmarks"]["ref"]["score"] == 100.0
    # coverage 也只统计计分组件
    assert row["coverage"] == 100.0


def test_leaderboard_all_components_present_no_filtering():
    """所有组件（不论 weight）都应出现在 benchmarks 列定义中，无过滤。"""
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
            "profile": {"index_name": "Test", "protocol": "test", "benchmarks": [
                {"id": "a", "weight": 0.5},
                {"id": "b", "weight": 0.3},
                {"id": "c", "weight": 0.2},
                {"id": "ref1", "weight": 0.0},
                {"id": "ref2", "weight": 0.0},
            ]},
            "benchmarks": [
                {"id": "a", "name": "A", "category": "coding"},
                {"id": "b", "name": "B", "category": "agent"},
                {"id": "c", "name": "C", "category": "coding"},
                {"id": "ref1", "name": "Ref1", "category": "reference"},
                {"id": "ref2", "name": "Ref2", "category": "reference"},
            ],
        }
        run = SuiteRun(name="run", profile_id="test", status="completed", config_snapshot_json=json.dumps(snapshot))
        session.add_all([provider, run])
        session.flush()
        for bid, rewards in (
            ("a", [1, 0]), ("b", [1, 1]), ("c", [0]),
            ("ref1", [1, 0]), ("ref2", [1, 1, 0]),
        ):
            _seed_attempt(session, run.id, provider.id, bid, rewards)
        session.commit()
        result = leaderboard(session, run.id)

    benchmark_ids = {b["id"] for b in result["benchmarks"]}
    assert benchmark_ids == {"a", "b", "c", "ref1", "ref2"}, (
        f"所有 5 个组件都应出现在 benchmarks 列定义中，实际: {benchmark_ids}"
    )


def test_leaderboard_benchmark_uses_catalog_name_and_category():
    """benchmarks 列定义中的 name/category 来自 benchmark_catalog（snapshot.benchmarks），
    缺失时回退到 id 作为 name、unknown 作为 category。"""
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
            "profile": {"index_name": "Test", "protocol": "test", "benchmarks": [
                {"id": "known", "weight": 1.0},
                {"id": "unknown_bid", "weight": 0.0},
            ]},
            "benchmarks": [
                {"id": "known", "name": "Known Bench", "category": "coding"},
                # 注意：unknown_bid 不在 catalog 中，应触发回退逻辑
            ],
        }
        run = SuiteRun(name="run", profile_id="test", status="completed", config_snapshot_json=json.dumps(snapshot))
        session.add_all([provider, run])
        session.flush()
        _seed_attempt(session, run.id, provider.id, "known", [1, 0])
        _seed_attempt(session, run.id, provider.id, "unknown_bid", [1])
        session.commit()
        result = leaderboard(session, run.id)

    by_id = {b["id"]: b for b in result["benchmarks"]}
    assert by_id["known"]["name"] == "Known Bench"
    assert by_id["known"]["category"] == "coding"
    # 回退：name=id, category="unknown"
    assert by_id["unknown_bid"]["name"] == "unknown_bid"
    assert by_id["unknown_bid"]["category"] == "unknown"


def test_leaderbenchmarks_field_weight_preserved():
    """benchmarks 列定义中的 weight 字段应保留 profile 中的原始 weight 值，
    供前端展示（如"权重: 45%"）。"""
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
            "profile": {"index_name": "Test", "protocol": "test", "benchmarks": [
                {"id": "a", "weight": 0.45},
                {"id": "b", "weight": 0.35},
                {"id": "c", "weight": 0.20},
                {"id": "ref", "weight": 0.0},
            ]},
            "benchmarks": [
                {"id": "a", "name": "A", "category": "coding"},
                {"id": "b", "name": "B", "category": "agent"},
                {"id": "c", "name": "C", "category": "agent"},
                {"id": "ref", "name": "Ref", "category": "reference"},
            ],
        }
        run = SuiteRun(name="run", profile_id="test", status="completed", config_snapshot_json=json.dumps(snapshot))
        session.add_all([provider, run])
        session.flush()
        for bid, rewards in (("a", [1, 0]), ("b", [1]), ("c", [0, 1]), ("ref", [1])):
            _seed_attempt(session, run.id, provider.id, bid, rewards)
        session.commit()
        result = leaderboard(session, run.id)

    by_id = {b["id"]: b for b in result["benchmarks"]}
    assert by_id["a"]["weight"] == 0.45
    assert by_id["b"]["weight"] == 0.35
    assert by_id["c"]["weight"] == 0.20
    assert by_id["ref"]["weight"] == 0.0


def test_leaderboard_no_components_returns_empty_benchmarks():
    """空 profile（无 components）时 benchmarks 列定义为空数组。"""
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
            "profile": {"index_name": "Test", "protocol": "test", "benchmarks": []},
            "benchmarks": [],
        }
        run = SuiteRun(name="run", profile_id="test", status="completed", config_snapshot_json=json.dumps(snapshot))
        session.add_all([provider, run])
        session.commit()
        result = leaderboard(session, run.id)

    assert result["benchmarks"] == []
