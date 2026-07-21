import asyncio
import json
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..models import Attempt, ProviderConfig
from ..settings import Settings


@dataclass
class RunnerContext:
    settings: Settings
    attempt: Attempt
    provider: ProviderConfig
    benchmark: dict[str, Any]
    api_key: str
    dataset_path: Path
    artifact_path: Path
    simulator_provider: ProviderConfig | None = None
    simulator_api_key: str = ""
    judge_provider: ProviderConfig | None = None
    judge_api_key: str = ""


@dataclass
class RunnerResult:
    score: float | None = None
    rewards: list[float] = field(default_factory=list)
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    duration_seconds: float = 0.0
    runner_version: str = ""
    command: list[str] = field(default_factory=list)


class BaseRunner:
    name = "base"

    def build(self, context: RunnerContext) -> tuple[list[str], dict[str, str]]:
        raise NotImplementedError

    def result_roots(self, context: RunnerContext) -> list[Path]:
        return [context.artifact_path]

    def preserve_results(self, context: RunnerContext, roots: list[Path]) -> None:
        """Copy externally-written results into the immutable attempt artifact directory."""
        for root in roots:
            if root == context.artifact_path or not root.exists():
                continue
            destination = context.artifact_path / "external-results" / root.name
            destination.parent.mkdir(parents=True, exist_ok=True)
            if root.is_dir():
                shutil.copytree(root, destination, symlinks=True, dirs_exist_ok=True)
            else:
                shutil.copy2(root, destination)

    async def execute(self, context: RunnerContext, dry_run: bool = False) -> RunnerResult:
        command, env = self.build(context)
        context.artifact_path.mkdir(parents=True, exist_ok=True)
        if dry_run:
            (context.artifact_path / "planned-command.json").write_text(
                json.dumps(command, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            return RunnerResult(command=command, runner_version=await self.version())

        log_path = context.artifact_path / "runner.log"
        started = time.monotonic()
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=context.artifact_path,
            env={**os.environ, **env},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        async def consume_output() -> None:
            with log_path.open("wb") as log_file:
                assert process.stdout
                while line := await process.stdout.readline():
                    log_file.write(line)
                    log_file.flush()

        async def consume_and_wait() -> None:
            await asyncio.gather(consume_output(), process.wait())

        try:
            await asyncio.wait_for(
                consume_and_wait(), timeout=context.settings.max_wall_seconds
            )
        except TimeoutError:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=10)
            except TimeoutError:
                process.kill()
            raise RuntimeError(f"runner 超过 {context.settings.max_wall_seconds}s 上限")
        if process.returncode != 0:
            tail = log_path.read_text(encoding="utf-8", errors="replace")[-3000:]
            raise RuntimeError(f"runner 退出码 {process.returncode}\n{tail}")

        roots = self.result_roots(context)
        result = merge_artifact_results(roots)
        self.preserve_results(context, roots)
        result.command = command
        result.duration_seconds = time.monotonic() - started
        result.runner_version = await self.version()
        return result

    async def version(self) -> str:
        try:
            process = await asyncio.create_subprocess_exec(
                self.name,
                "--version",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            stdout, _ = await asyncio.wait_for(process.communicate(), timeout=10)
            return stdout.decode(errors="replace").strip()[:80]
        except (OSError, TimeoutError):
            return "unknown"


def provider_environment(provider: ProviderConfig, api_key: str) -> dict[str, str]:
    env = {
        provider.api_key_env: api_key,
        "HARBOR_TELEMETRY": "off",
        "DO_NOT_TRACK": "1",
        "LITELLM_LOG": "ERROR",
    }
    base = provider.api_base.rstrip("/")
    if provider.litellm_prefix == "openai" and base != "https://api.openai.com/v1":
        env["OPENAI_API_BASE"] = base
    if provider.slot == "glm":
        env["ZAI_API_BASE"] = base
    if provider.slot == "kimi":
        env["MOONSHOT_API_BASE"] = base
    return env


def model_spec(provider: ProviderConfig) -> str:
    return f"{provider.litellm_prefix}/{provider.model_id}"


def parse_artifacts(root: Path) -> RunnerResult:
    """Parse one artifact root into a RunnerResult.

    Rewards are deduplicated by task identity (task_id / simulation_id / trial_id /
    trajectory_id). When the same task surfaces in multiple JSON files (e.g. a
    monolithic `aec-<id>.json` plus its `-metadata.json` companion), only the first
    occurrence is kept so worker.py's `len(rewards) == task_count` check cannot be
    satisfied by double-counting. Rewards with no task identity fall back to positional
    ordering and are appended only when no identity is present anywhere in the root.
    """
    seen_task_ids: set[str] = set()
    identity_rewards, anonymous_rewards, input_tokens, cached_tokens, output_tokens = (
        _parse_artifacts_internal(root, seen_task_ids)
    )
    rewards = identity_rewards if identity_rewards else anonymous_rewards
    score = sum(rewards) / len(rewards) if rewards else None
    return RunnerResult(
        score=score,
        rewards=rewards,
        input_tokens=input_tokens,
        cached_input_tokens=cached_tokens,
        output_tokens=output_tokens,
    )


def merge_artifact_results(roots: list[Path]) -> RunnerResult:
    """Merge multiple artifact roots, preserving per-task deduplication across roots.

    Identity-bearing rewards (task_id / simulation_id / ...) are deduplicated globally
    across roots so τ³'s `aec-<id>.json` + `aec-<id>-metadata.json` companion files
    cannot double-count the same task. Anonymous (positional) rewards — used by Pier /
    Harbor per-trial result.json — are aggregated per-root and only used when no
    identity-bearing reward exists in any root.
    """
    merged = RunnerResult()
    seen_task_ids: set[str] = set()
    identity_rewards: list[float] = []
    anonymous_rewards: list[float] = []
    for root in roots:
        result = _parse_artifacts_internal(root, seen_task_ids)
        identity_rewards.extend(result[0])
        anonymous_rewards.extend(result[1])
        merged.input_tokens += result[2]
        merged.cached_input_tokens += result[3]
        merged.output_tokens += result[4]
    # Identity rewards win over anonymous when both are present; this prevents mixing
    # τ³ identity rewards with stray anonymous rewards from metadata files.
    merged.rewards = identity_rewards if identity_rewards else anonymous_rewards
    merged.score = (
        sum(merged.rewards) / len(merged.rewards) if merged.rewards else None
    )
    return merged


def _parse_artifacts_internal(
    root: Path, seen_task_ids: set[str]
) -> tuple[list[float], list[float], int, int, int]:
    """Parse one root, returning (identity_rewards, anonymous_rewards, input, cached, output).

    Identity rewards are deduplicated via ``seen_task_ids`` (mutated in place). Anonymous
    rewards are positional and only used by the caller when no identity rewards exist.
    """
    identity_rewards: list[float] = []
    anonymous_rewards: list[float] = []
    input_tokens = 0
    cached_tokens = 0
    output_tokens = 0
    if not root.exists():
        return identity_rewards, anonymous_rewards, 0, 0, 0
    all_json = [root] if root.is_file() and root.suffix == ".json" else sorted(root.rglob("*.json"))
    result_files = [path for path in all_json if path.name in {"result.json", "results.json"}]
    leaf_files = [
        path for path in result_files if not any(other != path and path.parent in other.parents for other in result_files)
    ]
    primary_files = leaf_files or result_files
    fallback_files = [] if primary_files else [
        path for path in all_json if path.name != "planned-command.json"
    ]
    for path in primary_files or fallback_files:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        file_identity, file_anonymous = _task_rewards(payload, seen_task_ids)
        identity_rewards.extend(max(0.0, min(1.0, reward)) for reward in file_identity)
        anonymous_rewards.extend(max(0.0, min(1.0, reward)) for reward in file_anonymous)
        usage = _sum_usage(payload)
        input_tokens += usage[0]
        cached_tokens += usage[1]
        output_tokens += usage[2]
    return identity_rewards, anonymous_rewards, input_tokens, cached_tokens, output_tokens


def _task_rewards(payload: Any, seen_task_ids: set[str] | None = None) -> tuple[list[float], list[float]]:
    """Read both Harbor/Pier leaf results and tau2 monolithic simulation files.

    Returns ``(identity_rewards, anonymous_rewards)``. Identity rewards are deduplicated
    by task id via ``seen_task_ids`` (the set is mutated in place). Anonymous rewards
    are positional and only used when no identity rewards exist anywhere in the root.
    """
    if seen_task_ids is None:
        seen_task_ids = set()
    # A single-result JSON file with no task identity stays positional (Pier semantics).
    direct = _one_reward(payload)
    if direct is not None and not _has_task_identity(payload):
        return [], [direct]
    if direct is not None and _has_task_identity(payload):
        task_key = _task_identity(payload)
        if task_key and task_key not in seen_task_ids:
            seen_task_ids.add(task_key)
            return [direct], []
        return [], []

    identity_rewards: list[float] = []
    anonymous_rewards: list[float] = []

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            reward = _one_reward(value)
            has_task_identity = _has_task_identity(value)
            if reward is not None and has_task_identity:
                task_key = _task_identity(value)
                if task_key is not None:
                    if task_key not in seen_task_ids:
                        seen_task_ids.add(task_key)
                        identity_rewards.append(reward)
                    return
                # Has identity keys but we couldn't extract a string key; treat as identity.
                identity_rewards.append(reward)
                return
            if reward is not None and not has_task_identity:
                # A bare reward with no task identity at a leaf dict (e.g. a Harbor
                # per-trial result.json) is anonymous; we keep it for the fallback path.
                anonymous_rewards.append(reward)
                return
            for child in value.values():
                if isinstance(child, (dict, list)):
                    visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(payload)
    return identity_rewards, anonymous_rewards


def _has_task_identity(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    return any(
        key in payload
        for key in ("task_id", "simulation_id", "trial_id", "trajectory_id")
    )


def _task_identity(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    for key in ("task_id", "simulation_id", "trial_id", "trajectory_id"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _one_reward(payload: Any) -> float | None:
    if not isinstance(payload, dict):
        return None
    for key in ("reward", "score"):
        value = payload.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
        if isinstance(value, dict):
            numeric = [float(v) for v in value.values() if isinstance(v, (int, float))]
            if numeric:
                return sum(numeric) / len(numeric)
    metrics = payload.get("metrics")
    if isinstance(metrics, dict):
        for key in ("pass_rate", "mean", "accuracy", "reward"):
            value = metrics.get(key)
            if isinstance(value, (int, float)):
                return float(value)
    return None


def _sum_usage(payload: Any) -> tuple[int, int, int]:
    totals = [0, 0, 0]
    seen: set[int] = set()

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            identity = id(value)
            if identity in seen:
                return
            seen.add(identity)
            for key, child in value.items():
                if isinstance(child, int):
                    if key in {"input_tokens", "prompt_tokens"}:
                        totals[0] += child
                    elif key in {"cached_input_tokens", "cache_read_input_tokens"}:
                        totals[1] += child
                    elif key in {"output_tokens", "completion_tokens"}:
                        totals[2] += child
                elif isinstance(child, (dict, list)):
                    visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(payload)
    return tuple(totals)  # type: ignore[return-value]
