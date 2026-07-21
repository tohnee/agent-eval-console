import json
from urllib.parse import urlparse

from .base import BaseRunner, RunnerContext, model_spec, provider_environment


class HarborRunner(BaseRunner):
    name = "harbor"

    def build(self, context: RunnerContext) -> tuple[list[str], dict[str, str]]:
        provider = context.provider
        harness = context.benchmark["harness"]
        env = provider_environment(provider, context.api_key)
        selected_model = model_spec(provider)
        command = [
            "harbor",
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
            "--ak",
            f"api_base={provider.api_base.rstrip('/')}",
        ]
        if context.benchmark.get("id") == "swe_atlas_qna":
            hostname = urlparse(provider.api_base).hostname
            if hostname:
                command.extend(["--allow-agent-host", hostname])
                env["HARBOR_AGENT_ALLOWED_HOST"] = hostname
            # Judge credentials live in dedicated env vars so mini-swe-agent's judge
            # model never overwrites the candidate model's OPENAI_API_KEY / OPENAI_API_BASE.
            # The judge model is wired into the qa config via model_kwargs below, which
            # mini-swe-agent resolves through AEC_JUDGE_API_KEY/AEC_JUDGE_API_BASE rather
            # than the OPENAI_* namespace used by the candidate agent.
            if context.judge_provider and context.judge_api_key:
                env["AEC_JUDGE_API_KEY"] = context.judge_api_key
                env["AEC_JUDGE_API_BASE"] = context.judge_provider.api_base.rstrip("/")
                env["SWE_ATLAS_JUDGE_MODEL"] = context.judge_provider.model_id
                # Inject the judge model + credentials into the mini-swe-agent qa config
                # so it reads from the AEC_JUDGE_* namespace, NOT OPENAI_*.
                judge_kwargs = {
                    "api_key": "os.environ/AEC_JUDGE_API_KEY",
                    "api_base": context.judge_provider.api_base.rstrip("/"),
                }
                command.extend(
                    [
                        "--ak",
                        f"judge_model={context.judge_provider.model_id}",
                        "--ak",
                        f"judge_model_kwargs={json.dumps(judge_kwargs, separators=(',', ':'))}",
                    ]
                )
            config_path = context.benchmark.get("agent_config_path")
            if harness == "mini-swe-agent" and config_path:
                command.extend(
                    ["--ak", f"config_file={context.settings.benchmark_dir / 'swe_atlas_qna' / config_path}"]
                )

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
                        "options": {"baseURL": provider.api_base.rstrip("/"), "apiKey": "{env:AEC_AGENT_API_KEY}"},
                        "models": {provider.model_id: {"name": provider.display_name}},
                    }
                },
                "permission": {"webfetch": "deny", "websearch": "deny", "task": "deny", "skill": "deny"},
            }
            selected_model = f"openai/{provider.model_id}"
            env["AEC_AGENT_API_KEY"] = context.api_key
            command[command.index("--model") + 1] = selected_model
            command.extend(
                ["--ak", f"opencode_config={json.dumps(opencode_config, ensure_ascii=False, separators=(',', ':'))}"]
            )
        else:
            command.extend(["--ak", f"reasoning_effort={provider.reasoning_effort}"])
            if provider.api_protocol == "responses":
                command.extend(["--ak", "use_responses_api=true"])
            else:
                command.extend(["--ak", "interleaved_thinking=true"])
        return command, env
