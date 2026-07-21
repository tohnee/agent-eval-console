import json
import os
import random
import shutil
import subprocess
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..settings import Settings


class DatasetError(RuntimeError):
    pass


class DatasetManager:
    _locks: dict[str, threading.Lock] = {}
    _locks_guard = threading.Lock()

    def __init__(self, settings: Settings):
        self.settings = settings

    def path_for(self, benchmark: dict[str, Any]) -> Path:
        source_id = "deep_swe" if benchmark["id"] == "deep_swe_opencode" else benchmark["id"]
        return self.settings.benchmark_dir / source_id

    def lock_path(self, benchmark: dict[str, Any]) -> Path:
        return self.path_for(benchmark) / ".eval-lock.json"

    def status(self, benchmark: dict[str, Any]) -> dict[str, Any]:
        lock_path = self.lock_path(benchmark)
        if not lock_path.exists():
            return {"status": "missing", "revision": "", "prepared_at": None}
        try:
            payload = json.loads(lock_path.read_text(encoding="utf-8"))
            return {"status": "ready", "bytes_on_disk": int(payload.get("bytes_on_disk", 0)), **payload}
        except (json.JSONDecodeError, OSError):
            return {"status": "error", "revision": "", "prepared_at": None}

    def prepare(self, benchmark: dict[str, Any], complete: bool = False) -> dict[str, Any]:
        destination = self.path_for(benchmark)
        # The first successful preparation resolves mutable refs such as `main` to an
        # exact commit. All later attempts reuse that lock so one suite cannot drift.
        lock = self._dataset_lock(str(destination))
        with lock:
            return self._prepare_locked(benchmark, complete)

    def _prepare_locked(self, benchmark: dict[str, Any], complete: bool) -> dict[str, Any]:
        destination = self.path_for(benchmark)
        existing = self.status(benchmark) if self.lock_path(benchmark).exists() else None
        if existing and (not complete or existing.get("complete")):
            return existing

        destination.parent.mkdir(parents=True, exist_ok=True)
        if not (destination / ".git").exists():
            if destination.exists() and any(destination.iterdir()):
                raise DatasetError(f"{destination} 已存在但不是受管 Git 数据集")
            command = ["git", "clone"]
            if not complete:
                command.append("--filter=blob:none")
            self._run([*command, benchmark["git_url"], str(destination)], destination.parent)

        self._run(["git", "fetch", "--tags", "origin"], destination)
        ref = str(benchmark["ref"])
        self._run(["git", "checkout", "--detach", ref], destination)
        revision = self._run(["git", "rev-parse", "HEAD"], destination).strip()
        if complete:
            # Hydrate every reachable blob so the public corpus remains usable offline.
            self._run(
                ["git", "fetch", "--refetch", "--filter=blob:limit=2147483647", "origin"],
                destination,
            )
            self._run(["git", "checkout", "--detach", revision], destination)
        lock = {
            "revision": revision,
            "requested_ref": ref,
            "source_url": benchmark["source_url"],
            "prepared_at": datetime.now(UTC).isoformat(),
            "complete": complete,
            "task_count": int(benchmark["full_task_count"]) if complete else None,
        }
        lock["bytes_on_disk"] = self._disk_usage(destination)
        self.lock_path(benchmark).write_text(
            json.dumps(lock, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return {"status": "ready", **lock}

    def prepare_selection(
        self, benchmark: dict[str, Any], task_count: int, seed: int, complete: bool = False
    ) -> dict[str, Any]:
        state = self.prepare(benchmark, complete=complete)
        path = self.task_path(benchmark, task_count=task_count, seed=seed)
        return {**state, "subset_path": str(path), "selected_tasks": task_count}

    def task_path(self, benchmark: dict[str, Any], task_count: int, seed: int) -> Path:
        root = self.path_for(benchmark) / benchmark.get("task_path", ".")
        if benchmark["runner"] in ("tau3", "pier"):
            return root
        destination = self._subset_destination(benchmark, task_count, seed)
        # 已存在的子集必须先通过 manifest 校验，防止上次崩溃留下的不完整目录被静默复用。
        if destination.exists():
            self.validate_subset(benchmark, destination, raises=True)
            return destination
        return self._materialize_subset(benchmark, root, task_count, seed)

    def _subset_destination(
        self, benchmark: dict[str, Any], task_count: int, seed: int
    ) -> Path:
        revision = self.status(benchmark).get("revision", "unknown")[:12]
        return (
            self.settings.data_dir
            / "subsets"
            / benchmark["id"]
            / revision
            / f"n{task_count}-seed{seed}"
        )

    def _materialize_subset(
        self, benchmark: dict[str, Any], source: Path, task_count: int, seed: int
    ) -> Path:
        destination = self._subset_destination(benchmark, task_count, seed)
        manifest = destination / ".subset.json"
        if manifest.exists() and self.validate_subset(benchmark, destination, raises=False):
            return destination

        candidates = sorted(
            path
            for path in source.iterdir()
            if path.is_dir()
            and ((path / "task.toml").exists() or (path / "task.yaml").exists())
        )
        include_tasks = set(benchmark.get("include_tasks", []))
        if include_tasks:
            candidates = [path for path in candidates if path.name in include_tasks]
            missing = sorted(include_tasks - {path.name for path in candidates})
            if missing:
                raise DatasetError(
                    f"{benchmark['name']} 缺少 allowlist 任务: {', '.join(missing[:8])}"
                )
        if task_count > len(candidates):
            raise DatasetError(
                f"{benchmark['name']} 只发现 {len(candidates)} 个任务，无法抽取 {task_count} 个"
            )
        selected = sorted(random.Random(seed).sample(candidates, task_count), key=lambda p: p.name)

        # 原子物化：先写入同级临时目录，全部成功后再 rename 到目标路径。
        # os.replace 在 POSIX 与 Windows 上都是原子的；中途崩溃只会留下临时目录，
        # 下次调用时 destination 不存在会重新物化，不会读到半成品。
        destination.parent.mkdir(parents=True, exist_ok=True)
        tmp_destination = destination.with_name(f".{destination.name}.tmp.{os.getpid()}")
        if tmp_destination.exists():
            shutil.rmtree(tmp_destination)
        try:
            tmp_destination.mkdir(parents=True)
            for task in selected:
                shutil.copytree(task, tmp_destination / task.name, symlinks=True, dirs_exist_ok=True)
            (tmp_destination / ".subset.json").write_text(
                json.dumps(
                    {
                        "seed": seed,
                        "task_count": task_count,
                        "tasks": [p.name for p in selected],
                        "benchmark_id": benchmark["id"],
                        "created_at": datetime.now(UTC).isoformat(),
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            os.replace(tmp_destination, destination)
        except Exception:
            # 任何异常都要清理临时目录，避免污染下次物化
            if tmp_destination.exists():
                shutil.rmtree(tmp_destination, ignore_errors=True)
            raise
        return destination

    def validate_subset(
        self,
        benchmark: dict[str, Any],
        subset_path: Path,
        *,
        raises: bool = False,
    ) -> bool:
        """校验子集目录与 manifest 一致性。

        - manifest 必须存在且可解析
        - manifest.tasks 数量必须等于 task_count
        - manifest 中列出的每个 task 目录必须实际存在
        - 不允许多余的 task 目录（隐藏文件如 .subset.json 除外）

        ``raises=True`` 时校验失败抛 DatasetError；否则返回 False。空目录（destination
        存在但 manifest 缺失）视为不完整，返回 False / 抛错，由调用方重建。
        """
        manifest_path = subset_path / ".subset.json"
        if not manifest_path.exists():
            if raises:
                raise DatasetError(f"子集 {subset_path} 缺少 manifest，视为不完整")
            return False
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            if raises:
                raise DatasetError(f"子集 {subset_path} manifest 损坏: {exc}") from exc
            return False

        expected_tasks = list(manifest.get("tasks", []))
        expected_count = int(manifest.get("task_count", 0))
        if len(expected_tasks) != expected_count:
            if raises:
                raise DatasetError(
                    f"子集 {subset_path} manifest task_count={expected_count} 与 tasks 列表长度 "
                    f"{len(expected_tasks)} 不一致"
                )
            return False

        # 每个 manifest 中的 task 目录必须存在
        for name in expected_tasks:
            if not (subset_path / name).is_dir():
                if raises:
                    raise DatasetError(f"子集 {subset_path} 缺少 task 目录: {name}")
                return False

        # 不允许多余 task 目录（隐藏文件如 .subset.json、临时残留除外）
        allowed_hidden = {".subset.json"}
        actual_dirs = {
            p.name
            for p in subset_path.iterdir()
            if p.is_dir() and not p.name.startswith(".")
        }
        actual_hidden = {
            p.name for p in subset_path.iterdir() if p.name.startswith(".") and p.name not in allowed_hidden
        }
        if actual_dirs != set(expected_tasks):
            extra = actual_dirs - set(expected_tasks)
            missing = set(expected_tasks) - actual_dirs
            if raises:
                raise DatasetError(
                    f"子集 {subset_path} 目录与 manifest 不一致: "
                    f"多余={sorted(extra)}, 缺失={sorted(missing)}"
                )
            return False
        if actual_hidden:
            if raises:
                raise DatasetError(f"子集 {subset_path} 含未声明隐藏项: {sorted(actual_hidden)}")
            return False
        return True

    @classmethod
    def _dataset_lock(cls, key: str) -> threading.Lock:
        with cls._locks_guard:
            return cls._locks.setdefault(key, threading.Lock())

    @staticmethod
    def _disk_usage(path: Path) -> int:
        if not path.exists():
            return 0
        return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())

    @staticmethod
    def _run(command: list[str], cwd: Path) -> str:
        process = subprocess.run(
            command,
            cwd=cwd,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=900,
            check=False,
        )
        if process.returncode != 0:
            raise DatasetError(f"命令失败 ({process.returncode}): {' '.join(command)}\n{process.stdout[-2000:]}")
        return process.stdout
