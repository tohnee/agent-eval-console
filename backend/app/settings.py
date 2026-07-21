from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="EVAL_", extra="ignore")

    data_dir: Path = Path("./data")
    database_url: str = "sqlite:///./data/control/eval.db"
    max_wall_seconds: int = 86400
    log_level: str = "INFO"
    master_key: str = ""
    disable_telemetry: bool = True
    config_dir: Path = Path("./config")

    @property
    def artifact_dir(self) -> Path:
        return self.data_dir / "artifacts"

    @property
    def benchmark_dir(self) -> Path:
        return self.data_dir / "benchmarks"

    @property
    def secret_dir(self) -> Path:
        return self.data_dir / "secrets"

    def ensure_directories(self) -> None:
        for path in (
            self.data_dir,
            self.artifact_dir,
            self.benchmark_dir,
            self.secret_dir,
            self.data_dir / "control",
        ):
            path.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_directories()
    return settings
