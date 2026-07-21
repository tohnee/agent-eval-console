import json
import shutil
from pathlib import Path

import pytest

from app.services.datasets import DatasetError, DatasetManager
from app.settings import Settings


def _make_manager(tmp_path: Path, task_names: list[str], revision: str = "abcdef") -> tuple[DatasetManager, dict, Path]:
    """构造一个已 prepare 完毕的 harbor benchmark manager，供子集测试复用。"""
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path}/db.sqlite")
    manager = DatasetManager(settings)
    benchmark = {"id": "b", "name": "B", "runner": "harbor", "task_path": "tasks"}
    root = manager.path_for(benchmark)
    (root / "tasks").mkdir(parents=True)
    manager.lock_path(benchmark).write_text(json.dumps({"revision": revision}))
    for name in task_names:
        task = root / "tasks" / name
        task.mkdir()
        (task / "task.toml").write_text("[task]")
    return manager, benchmark, root


def test_status_reports_full_lock_and_disk_usage(tmp_path: Path):
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path}/db.sqlite")
    manager = DatasetManager(settings)
    benchmark = {"id": "b", "full_task_count": 2}
    root = manager.path_for(benchmark)
    root.mkdir(parents=True)
    (root / "blob").write_bytes(b"abc")
    manager.lock_path(benchmark).write_text(json.dumps({"revision": "abc", "complete": True, "bytes_on_disk": 3}))
    state = manager.status(benchmark)
    assert state["status"] == "ready"
    assert state["complete"] is True
    assert state["bytes_on_disk"] >= 3


def test_selected_subset_is_seed_deterministic(tmp_path: Path):
    manager, benchmark, _ = _make_manager(tmp_path, ["a", "b", "c", "d"])
    first = manager.task_path(benchmark, 2, 42)
    second = manager.task_path(benchmark, 2, 42)
    assert first == second
    manifest = json.loads((first / ".subset.json").read_text())
    assert manifest["task_count"] == 2
    assert len(manifest["tasks"]) == 2


def test_materialize_subset_is_atomic_no_partial_directory(tmp_path: Path):
    """物化完成后不应残留临时目录；destination 必须完整含 manifest。"""
    manager, benchmark, _ = _make_manager(tmp_path, ["a", "b", "c", "d"])
    path = manager.task_path(benchmark, 2, 42)
    assert path.exists()
    assert (path / ".subset.json").exists()
    # 不应有任何 .tmp.{pid} 残留
    tmp_leftovers = [p for p in path.parent.iterdir() if p.name.startswith(".n2-seed42.tmp.")]
    assert tmp_leftovers == []


def test_materialize_subset_writes_manifest_with_benchmark_id(tmp_path: Path):
    """manifest 应记录 benchmark_id 与 created_at，便于事后审计。"""
    manager, benchmark, _ = _make_manager(tmp_path, ["a", "b", "c", "d"])
    path = manager.task_path(benchmark, 2, 42)
    manifest = json.loads((path / ".subset.json").read_text())
    assert manifest["benchmark_id"] == "b"
    assert "created_at" in manifest
    assert manifest["seed"] == 42


def test_task_path_rejects_existing_subset_missing_manifest(tmp_path: Path):
    """destination 存在但 manifest 缺失时，task_path 必须报错而非静默复用。"""
    manager, benchmark, _ = _make_manager(tmp_path, ["a", "b", "c", "d"])
    # 第一次正常物化
    path = manager.task_path(benchmark, 2, 42)
    # 模拟崩溃：删除 manifest 但保留 task 目录
    (path / ".subset.json").unlink()
    with pytest.raises(DatasetError, match="缺少 manifest"):
        manager.task_path(benchmark, 2, 42)


def test_task_path_rejects_subset_with_missing_task_dir(tmp_path: Path):
    """manifest 存在但被声明的 task 目录缺失时必须报错。"""
    manager, benchmark, _ = _make_manager(tmp_path, ["a", "b", "c", "d"])
    path = manager.task_path(benchmark, 2, 42)
    manifest = json.loads((path / ".subset.json").read_text())
    # 删除一个被声明的 task 目录
    victim = path / manifest["tasks"][0]
    shutil.rmtree(victim)
    with pytest.raises(DatasetError, match="缺少 task 目录"):
        manager.task_path(benchmark, 2, 42)


def test_task_path_rejects_subset_with_extra_task_dir(tmp_path: Path):
    """manifest 存在但出现未声明的 task 目录时必须报错。"""
    manager, benchmark, _ = _make_manager(tmp_path, ["a", "b", "c", "d"])
    path = manager.task_path(benchmark, 2, 42)
    # 注入一个未声明 task 目录
    (path / "rogue").mkdir()
    (path / "rogue" / "task.toml").write_text("[task]")
    with pytest.raises(DatasetError, match="目录与 manifest 不一致"):
        manager.task_path(benchmark, 2, 42)


def test_task_path_rejects_subset_with_corrupt_manifest(tmp_path: Path):
    """manifest 文件损坏（非法 JSON）时必须报错。"""
    manager, benchmark, _ = _make_manager(tmp_path, ["a", "b", "c", "d"])
    path = manager.task_path(benchmark, 2, 42)
    (path / ".subset.json").write_text("{not valid json", encoding="utf-8")
    with pytest.raises(DatasetError, match="manifest 损坏"):
        manager.task_path(benchmark, 2, 42)


def test_task_path_rejects_subset_with_count_mismatch(tmp_path: Path):
    """manifest 中 task_count 与 tasks 列表长度不一致时必须报错。"""
    manager, benchmark, _ = _make_manager(tmp_path, ["a", "b", "c", "d"])
    path = manager.task_path(benchmark, 2, 42)
    manifest_path = path / ".subset.json"
    manifest = json.loads(manifest_path.read_text())
    # 制造不一致：把 task_count 改成 3 但 tasks 列表仍长度 2
    manifest["task_count"] = 3
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(DatasetError, match="task_count=3"):
        manager.task_path(benchmark, 2, 42)


def test_validate_subset_returns_false_on_missing_manifest(tmp_path: Path):
    """非严格模式下返回 False 而非抛错。"""
    manager, benchmark, _ = _make_manager(tmp_path, ["a", "b", "c", "d"])
    destination = manager._subset_destination(benchmark, 2, 42)
    destination.mkdir(parents=True)
    assert manager.validate_subset(benchmark, destination, raises=False) is False


def test_validate_subset_returns_true_for_complete_subset(tmp_path: Path):
    manager, benchmark, _ = _make_manager(tmp_path, ["a", "b", "c", "d"])
    path = manager.task_path(benchmark, 2, 42)
    assert manager.validate_subset(benchmark, path, raises=False) is True


def test_materialize_subset_does_not_overwrite_existing_valid_subset(tmp_path: Path):
    """已存在且合法的子集必须被复用，不应触发再次物化。"""
    manager, benchmark, _ = _make_manager(tmp_path, ["a", "b", "c", "d"])
    path1 = manager.task_path(benchmark, 2, 42)
    manifest1 = json.loads((path1 / ".subset.json").read_text())
    # 第二次调用应当命中校验直接返回，不应改变 manifest created_at
    path2 = manager.task_path(benchmark, 2, 42)
    assert path1 == path2
    manifest2 = json.loads((path2 / ".subset.json").read_text())
    assert manifest1["created_at"] == manifest2["created_at"]


def test_materialize_subset_handles_include_tasks_allowlist(tmp_path: Path):
    """include_tasks 过滤生效，且 manifest 只含 allowlist 内的 task。"""
    manager, benchmark, _ = _make_manager(tmp_path, ["a", "b", "c", "d"])
    benchmark["include_tasks"] = ["a", "b", "c"]
    path = manager.task_path(benchmark, 2, 42)
    manifest = json.loads((path / ".subset.json").read_text())
    for name in manifest["tasks"]:
        assert name in {"a", "b", "c"}


def test_materialize_subset_raises_when_include_tasks_missing(tmp_path: Path):
    """include_tasks 中声明的 task 在源数据集缺失时报错。"""
    manager, benchmark, _ = _make_manager(tmp_path, ["a", "b"])
    benchmark["include_tasks"] = ["a", "b", "c", "d"]
    with pytest.raises(DatasetError, match="缺少 allowlist 任务"):
        manager.task_path(benchmark, 2, 42)


def test_materialize_subset_raises_when_task_count_exceeds_available(tmp_path: Path):
    manager, benchmark, _ = _make_manager(tmp_path, ["a", "b"])
    with pytest.raises(DatasetError, match="无法抽取"):
        manager.task_path(benchmark, 5, 42)


def test_task_path_skips_subset_for_tau3_and_pier_runners(tmp_path: Path):
    """tau3 / pier runner 不走子集物化，直接返回源 task_path。"""
    settings = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path}/db.sqlite")
    manager = DatasetManager(settings)
    for runner in ("tau3", "pier"):
        benchmark = {"id": f"r_{runner}", "name": runner, "runner": runner, "task_path": "tasks"}
        root = manager.path_for(benchmark)
        (root / "tasks").mkdir(parents=True)
        manager.lock_path(benchmark).write_text(json.dumps({"revision": "deadbeef"}))
        path = manager.task_path(benchmark, 1, 1)
        assert path == root / "tasks"
        # 不应创建任何子集目录
        subsets_dir = settings.data_dir / "subsets"
        assert not subsets_dir.exists()
