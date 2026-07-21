import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from ..catalog import benchmark_by_id
from ..models import Attempt, ProviderConfig, SuiteRun
from .providers import provider_public_dict


def create_suite_run(
    session: Session,
    profile: dict[str, Any],
    providers: list[ProviderConfig],
    simulator_provider: ProviderConfig | None,
    name: str | None,
    dry_run: bool,
    judge_provider: ProviderConfig | None = None,
) -> SuiteRun:
    selected_benchmarks = [benchmark_by_id(item["id"]) for item in profile["benchmarks"]]
    timestamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    snapshot: dict[str, Any] = {
        "profile": profile,
        "providers": [provider_public_dict(provider) for provider in providers],
        "benchmarks": selected_benchmarks,
        "simulator_provider_id": simulator_provider.id if simulator_provider else None,
        "simulator_model": simulator_provider.model_id if simulator_provider else None,
        "judge_provider_id": judge_provider.id if judge_provider else None,
        "judge_model": judge_provider.model_id if judge_provider else None,
        "pairing": "benchmark-repeat-provider",
        "created_at": datetime.now(UTC).isoformat(),
    }
    run = SuiteRun(
        name=name or f"{profile['name']} · {timestamp}",
        profile_id=profile["id"],
        dry_run=dry_run,
        config_snapshot_json=json.dumps(snapshot, ensure_ascii=False),
    )
    session.add(run)
    session.flush()

    # Quartet block ordering: same benchmark/repeat/seed across every model before moving on.
    for component in profile["benchmarks"]:
        benchmark = benchmark_by_id(component["id"])
        for repeat_index in range(int(component["repeats"])):
            for provider in providers:
                session.add(
                    Attempt(
                        suite_run_id=run.id,
                        provider_config_id=provider.id,
                        benchmark_id=benchmark["id"],
                        benchmark_name=benchmark["name"],
                        harness=component.get("harness", benchmark["harness"]),
                        repeat_index=repeat_index,
                        seed=int(component["seed"]) + repeat_index,
                        task_count=int(component["tasks"]),
                    )
                )
    session.commit()
    return run
