import json
from pathlib import Path

from .base import BaseRunner, RunnerContext, model_spec, provider_environment


class Tau3Runner(BaseRunner):
    name = "uv"

    def build(self, context: RunnerContext) -> tuple[list[str], dict[str, str]]:
        if not context.simulator_provider or not context.simulator_api_key:
            raise RuntimeError("tau3 需要固定的 user simulator 模型配置")
        provider = context.provider
        simulator = context.simulator_provider

        # Give LiteLLM each role its own indirect key. This prevents an OpenAI-compatible
        # model X from overwriting the fixed OpenAI user simulator's credentials.
        env = provider_environment(provider, context.api_key)
        env.update(provider_environment(simulator, context.simulator_api_key))
        env["AEC_AGENT_API_KEY"] = context.api_key
        env["AEC_USER_API_KEY"] = context.simulator_api_key
        agent_args = {
            "api_key": "os.environ/AEC_AGENT_API_KEY",
            "api_base": provider.api_base.rstrip("/"),
            "reasoning_effort": provider.reasoning_effort,
        }
        user_args = {
            "api_key": "os.environ/AEC_USER_API_KEY",
            "api_base": simulator.api_base.rstrip("/"),
            "reasoning_effort": simulator.reasoning_effort,
        }
        command = [
            "uv",
            "run",
            "--directory",
            str(context.dataset_path),
            "--extra",
            "knowledge",
            "tau2",
            "run",
            "--domain",
            "banking_knowledge",
            "--agent-llm",
            model_spec(provider),
            "--agent-llm-args",
            json.dumps(agent_args, separators=(",", ":")),
            "--user-llm",
            model_spec(simulator),
            "--user-llm-args",
            json.dumps(user_args, separators=(",", ":")),
            "--num-trials",
            "1",
            "--num-tasks",
            str(context.attempt.task_count),
            "--seed",
            str(context.attempt.seed),
            "--max-concurrency",
            "1",
            "--max-retries",
            "1",
            "--retrieval-config",
            "bm25",
            "--save-to",
            self._save_name(context),
        ]
        return command, env

    @staticmethod
    def _save_name(context: RunnerContext) -> str:
        return f"aec-{context.attempt.id}"

    def result_roots(self, context: RunnerContext) -> list[Path]:
        simulations = context.dataset_path / "data" / "simulations"
        matches = sorted(simulations.glob(f"{self._save_name(context)}*"))
        return matches or [context.artifact_path]

    async def version(self) -> str:
        return "tau3-bench v1.0.1"
