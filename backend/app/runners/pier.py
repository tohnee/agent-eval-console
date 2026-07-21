import json

from .base import BaseRunner, RunnerContext, model_spec, provider_environment


class PierRunner(BaseRunner):
    name = "pier"

    def build(self, context: RunnerContext) -> tuple[list[str], dict[str, str]]:
        provider = context.provider
        harness = context.benchmark["harness"]
        env = provider_environment(provider, context.api_key)
        selected_model = model_spec(provider)
        agent_kwargs: list[str] = []

        if harness == "opencode":
            npm_adapter = (
                "@ai-sdk/openai" if provider.api_protocol == "responses" else "@ai-sdk/openai-compatible"
            )
            opencode_config = {
                "$schema": "https://opencode.ai/config.json",
                "autoupdate": False,
                "model": f"openai/{provider.model_id}",
                "enabled_providers": ["openai"],
                "provider": {
                    "openai": {
                        "npm": npm_adapter,
                        "name": provider.display_name,
                        "options": {
                            "baseURL": provider.api_base.rstrip("/"),
                        },
                        "models": {provider.model_id: {"name": provider.display_name}},
                    }
                },
                "permission": {
                    "webfetch": "deny",
                    "websearch": "deny",
                    "task": "deny",
                    "skill": "deny",
                },
            }
            # Pier writes its own OpenCode config inside the sandbox. Pass the override as
            # an agent kwarg, and reuse OPENAI_* only inside this isolated child process.
            env["OPENAI_API_KEY"] = context.api_key
            env["OPENAI_BASE_URL"] = provider.api_base.rstrip("/")
            selected_model = f"openai/{provider.model_id}"
            agent_kwargs = [
                "--ak",
                f"opencode_config={json.dumps(opencode_config, ensure_ascii=False, separators=(',', ':'))}",
            ]
        else:
            agent_kwargs = [
                "--ak",
                f"reasoning_effort={provider.reasoning_effort}",
                "--ak",
                f"model_kwargs={json.dumps({'api_base': provider.api_base.rstrip('/')}, separators=(',', ':'))}",
            ]

        command = [
            "pier",
            "run",
            "-p",
            str(context.dataset_path),
            "--agent",
            harness,
            "--model",
            selected_model,
            "--env",
            "docker",
            "--n-concurrent",
            "1",
            "--yes",
            "--n-tasks",
            str(context.attempt.task_count),
            "--sample-seed",
            str(context.attempt.seed),
            *agent_kwargs,
        ]
        return command, env
