from pathlib import Path

from app.models import Attempt, ProviderConfig
from app.runners.base import RunnerContext, parse_artifacts
from app.runners.harbor import HarborRunner
from app.runners.pier import PierRunner
from app.runners.tau3 import Tau3Runner
from app.settings import Settings


def context(tmp_path: Path, harness: str = "mini-swe-agent") -> RunnerContext:
    settings = Settings(data_dir=tmp_path, config_dir=tmp_path)
    provider = ProviderConfig(
        slot="gpt",
        display_name="GPT-5.6 Sol",
        model_id="gpt-5.6-sol",
        api_base="https://api.openai.com/v1",
        api_protocol="responses",
        litellm_prefix="openai",
        api_key_env="OPENAI_API_KEY",
        reasoning_effort="max",
    )
    attempt = Attempt(
        suite_run_id="run",
        provider_config_id="provider",
        benchmark_id="deep_swe",
        benchmark_name="DeepSWE",
        harness=harness,
        seed=42,
        task_count=3,
    )
    return RunnerContext(
        settings=settings,
        attempt=attempt,
        provider=provider,
        benchmark={"harness": harness},
        api_key="sk-secret",
        dataset_path=tmp_path / "tasks",
        artifact_path=tmp_path / "artifacts",
    )


def test_pier_command_has_pinned_sampling_and_no_key(tmp_path):
    command, env = PierRunner().build(context(tmp_path))
    rendered = " ".join(command)
    assert "--n-tasks 3" in rendered
    assert "--sample-seed 42" in rendered
    assert "--agent mini-swe-agent" in rendered
    assert "openai/gpt-5.6-sol" in rendered
    assert "sk-secret" not in rendered
    assert env["OPENAI_API_KEY"] == "sk-secret"


def test_opencode_is_an_explicit_harness_ablation(tmp_path):
    command, env = PierRunner().build(context(tmp_path, "opencode"))
    assert "opencode" in command
    rendered = " ".join(command)
    assert "opencode_config=" in rendered
    assert "websearch" in rendered
    assert "@ai-sdk/openai" in rendered
    assert env["OPENAI_API_KEY"] == "sk-secret"
    assert "sk-secret" not in rendered


def test_harbor_command_uses_local_subset(tmp_path):
    ctx = context(tmp_path, "terminus-2")
    ctx.benchmark = {"harness": "terminus-2"}
    command, _ = HarborRunner().build(ctx)
    assert command[:2] == ["harbor", "run"]
    assert "--n-concurrent" in command
    assert "--yes" in command
    assert "api_base=https://api.openai.com/v1" in command
    assert "use_responses_api=true" in command
    assert str(tmp_path / "tasks") in command


def test_swe_atlas_uses_official_agent_config_fixed_judge_and_host_allowlist(tmp_path):
    ctx = context(tmp_path, "mini-swe-agent")
    ctx.benchmark = {
        "id": "swe_atlas_qna",
        "harness": "mini-swe-agent",
        "agent_config_path": "run_config/qa/mswea_qa_config.yaml",
    }
    ctx.judge_provider = ProviderConfig(
        slot="judge", display_name="Judge", model_id="judge-model",
        api_base="https://judge.example/v1", api_key_env="JUDGE_KEY",
    )
    ctx.judge_api_key = "judge-secret"
    command, env = HarborRunner().build(ctx)
    rendered = " ".join(command)
    assert "--allow-agent-host api.openai.com" in rendered
    assert "config_file=" in rendered
    assert "run_config/qa/mswea_qa_config.yaml" in rendered
    # Judge credentials MUST live in dedicated AEC_JUDGE_* env vars, not OPENAI_*.
    # This is the core isolation guarantee: the candidate model X keeps using its
    # own OPENAI_API_KEY while the judge resolves through a separate namespace.
    assert env["AEC_JUDGE_API_KEY"] == "judge-secret"
    assert env["AEC_JUDGE_API_BASE"] == "https://judge.example/v1"
    assert env["SWE_ATLAS_JUDGE_MODEL"] == "judge-model"
    assert "judge_model=judge-model" in rendered
    assert "AEC_JUDGE_API_KEY" in rendered
    # Candidate credentials must remain intact (not overwritten by judge).
    assert env["OPENAI_API_KEY"] == "sk-secret"
    # OPENAI_API_BASE is set only when candidate uses a non-OpenAI base; here candidate
    # is OpenAI so it must NOT be the judge endpoint.
    assert env.get("OPENAI_API_BASE", "") != "https://judge.example/v1"
    assert env.get("OPENAI_MODEL", "") == ""
    assert "judge-secret" not in rendered


def test_parse_artifacts_reads_leaf_rewards_and_usage(tmp_path):
    for index, reward in enumerate((1, 0, 1)):
        trial = tmp_path / "jobs" / f"trial-{index}"
        trial.mkdir(parents=True)
        (trial / "result.json").write_text(
            '{"reward": %s, "usage": {"input_tokens": 100, "output_tokens": 25}}' % reward,
            encoding="utf-8",
        )
    result = parse_artifacts(tmp_path)
    assert result.rewards == [1.0, 0.0, 1.0]
    assert result.score == 2 / 3
    assert result.input_tokens == 300
    assert result.output_tokens == 75


def test_swe_atlas_candidate_model_x_keeps_own_credentials(tmp_path):
    """Regression: when candidate is an OpenAI-compatible model X using OPENAI_API_KEY
    with a non-OpenAI api_base, the judge must NOT overwrite OPENAI_API_KEY / OPENAI_API_BASE.
    Previously the judge credentials were written to OPENAI_API_KEY / OPENAI_API_BASE,
    causing mini-swe-agent to route the candidate model's calls to the judge endpoint.
    """
    ctx = context(tmp_path, "mini-swe-agent")
    ctx.provider = ProviderConfig(
        slot="x",
        display_name="Model X",
        model_id="model-x",
        api_base="https://api.example.com/v1",
        api_protocol="chat_completions",
        litellm_prefix="openai",
        api_key_env="OPENAI_API_KEY",
        reasoning_effort="high",
    )
    ctx.api_key = "x-secret"
    ctx.benchmark = {
        "id": "swe_atlas_qna",
        "harness": "mini-swe-agent",
        "agent_config_path": "run_config/qa/mswea_qa_config.yaml",
    }
    ctx.judge_provider = ProviderConfig(
        slot="gpt", display_name="Judge GPT", model_id="gpt-5.6-sol",
        api_base="https://api.openai.com/v1", api_key_env="OPENAI_API_KEY",
    )
    ctx.judge_api_key = "judge-secret"
    command, env = HarborRunner().build(ctx)
    # Candidate credentials must point at Model X, not the judge.
    assert env["OPENAI_API_KEY"] == "x-secret", "candidate OPENAI_API_KEY was overwritten by judge"
    assert env["OPENAI_API_BASE"] == "https://api.example.com/v1", \
        "candidate OPENAI_API_BASE was overwritten by judge"
    # Judge credentials must live in dedicated namespace.
    assert env["AEC_JUDGE_API_KEY"] == "judge-secret"
    assert env["AEC_JUDGE_API_BASE"] == "https://api.openai.com/v1"
    assert "judge-secret" not in " ".join(command)
    assert "x-secret" not in " ".join(command)


def test_tau3_uses_role_scoped_keys_and_unique_output(tmp_path):
    ctx = context(tmp_path)
    ctx.attempt.id = "attempt-123"
    ctx.provider = ProviderConfig(
        slot="x",
        display_name="Model X",
        model_id="model-x",
        api_base="https://x.example/v1",
        api_protocol="chat_completions",
        litellm_prefix="openai",
        api_key_env="OPENAI_API_KEY",
        reasoning_effort="high",
    )
    ctx.api_key = "x-secret"
    ctx.simulator_provider = ProviderConfig(
        slot="gpt",
        display_name="GPT simulator",
        model_id="gpt-5.6-sol",
        api_base="https://api.openai.com/v1",
        api_protocol="responses",
        litellm_prefix="openai",
        api_key_env="OPENAI_API_KEY",
        reasoning_effort="low",
    )
    ctx.simulator_api_key = "gpt-secret"
    command, env = Tau3Runner().build(ctx)
    rendered = " ".join(command)
    assert "--save-to aec-attempt-123" in rendered
    assert "--retrieval-config bm25" in rendered
    assert "os.environ/AEC_AGENT_API_KEY" in rendered
    assert "os.environ/AEC_USER_API_KEY" in rendered
    assert "x-secret" not in rendered
    assert "gpt-secret" not in rendered
    assert env["AEC_AGENT_API_KEY"] == "x-secret"
    assert env["AEC_USER_API_KEY"] == "gpt-secret"


def test_parse_tau_monolithic_results(tmp_path):
    result_file = tmp_path / "aec-attempt.json"
    result_file.write_text(
        '{"simulations": ['
        '{"task_id": "t1", "reward": 1},'
        '{"task_id": "t2", "reward": 0}'
        ']}' ,
        encoding="utf-8",
    )
    result = parse_artifacts(result_file)
    assert result.rewards == [1.0, 0.0]
    assert result.score == 0.5


def test_parse_artifacts_dedupes_repeated_task_ids(tmp_path):
    """Regression: τ³ writes both `aec-<id>.json` and `aec-<id>-metadata.json`. If both
    contain task_id+reward, the same task must not be counted twice. Previously the
    reward count could equal task_count by coincidence and pass the worker's sanity
    check while silently doubling the score.
    """
    from app.runners.base import merge_artifact_results

    simulations_dir = tmp_path / "simulations"
    simulations_dir.mkdir()
    # Primary monolithic file with 2 tasks.
    (simulations_dir / "aec-attempt.json").write_text(
        '{"simulations": ['
        '{"task_id": "t1", "reward": 1},'
        '{"task_id": "t2", "reward": 0}'
        ']}',
        encoding="utf-8",
    )
    # Companion metadata file that repeats the same task_ids and rewards.
    (simulations_dir / "aec-attempt-metadata.json").write_text(
        '{"simulations": ['
        '{"task_id": "t1", "reward": 1, "metadata": true},'
        '{"task_id": "t2", "reward": 0, "metadata": true}'
        ']}',
        encoding="utf-8",
    )
    result = merge_artifact_results([simulations_dir])
    assert result.rewards == [1.0, 0.0], \
        f"expected dedup to 2 rewards, got {len(result.rewards)}: {result.rewards}"
    assert result.score == 0.5


def test_parse_artifacts_anonymous_rewards_used_when_no_task_id(tmp_path):
    """Pier's per-trial result.json has no task_id; rewards must still be collected
    positionally and not be discarded by the identity-dedup path."""
    for index, reward in enumerate((1, 0, 1)):
        trial = tmp_path / "trial" / str(index)
        trial.mkdir(parents=True)
        (trial / "result.json").write_text(
            '{"reward": %s}' % reward, encoding="utf-8"
        )
    result = parse_artifacts(tmp_path)
    assert result.rewards == [1.0, 0.0, 1.0]
    assert result.score == 2 / 3
