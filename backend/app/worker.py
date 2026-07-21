import asyncio
import json
import logging
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
from sqlalchemy import select, text

from .catalog import benchmark_by_id
from .db import SessionLocal
from .models import Attempt, ProviderConfig, SuiteRun
from .runners import HarborRunner, PierRunner, Tau3Runner
from .runners.base import RunnerContext
from .security import SecretBox
from .services.datasets import DatasetError, DatasetManager
from .settings import Settings

logger = logging.getLogger(__name__)


# ============================================================
# 结构化错误分类（P2-7）
# ============================================================
#
# 原 `_classify_error` 仅返回一个字符串，且依赖文本小写匹配（"401" / "429" /
# "timeout"）—— 对中英文混合、错误格式变化、httpx.HTTPStatusError 的 status_code
# 都不健壮，也没有 retryable / http_status 等元信息供调度器或前端使用。
#
# 新设计：
# - 优先按异常类型判断（DatasetError / httpx.HTTPStatusError / httpx.TimeoutException /
#   httpx.ConnectError / subprocess.CalledProcessError / subprocess.TimeoutExpired /
#   json.JSONDecodeError / FileNotFoundError / TimeoutError / RuntimeError），最稳健
# - 提取 HTTP 状态码（httpx.HTTPStatusError.response.status_code，或通用 status_code
#   属性），按 401/403/404/429/4xx/5xx 细分
# - 兜底用字符串匹配，保持向后兼容
# - 返回 ErrorClassification dataclass，含 category / code / retryable / http_status / detail
# - 写入 DB 时用 `classification.category`（大类字符串，向后兼容 error_type 字段）
# - 日志中带完整 classification 信息（含 code / retryable / http_status）
#
# retryable 语义：
# - True：rate_limit / timeout / network / server_error(5xx) — 重试可能改善
# - False：provider_auth / client_error(4xx 非 429) / parse_error / dataset_error /
#   runner_error / unknown — 重试不会改善，需人工介入
#
# 注意：retryable 仅表示"重试可能改善"，不代表系统会自动重试。当前 worker 不会
# 自动重试 failed attempt（避免双重计费），retryable 字段供未来调度策略或前端
# "重试此 attempt" 按钮使用。

ERR_DATASET = "dataset_error"
ERR_PROVIDER_AUTH = "provider_auth"
ERR_RATE_LIMIT = "rate_limit"
ERR_TIMEOUT = "timeout"
ERR_NETWORK = "network"
ERR_SERVER_ERROR = "server_error"
ERR_CLIENT_ERROR = "client_error"
ERR_PARSE = "parse_error"
ERR_RUNNER = "runner_error"
ERR_INFRASTRUCTURE = "infrastructure"
ERR_UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ErrorClassification:
    """结构化错误分类。

    Attributes:
        category: 错误大类（与 ``Attempt.error_type`` 字段约定的字符串保持一致，
            向后兼容现有 CSV 导出 / 前端筛选逻辑）。可能值见上方 ``ERR_*`` 常量。
        code: 细粒度错误代码，用于日志分析。格式 ``<category>_<sub>``，如
            ``provider_auth_401`` / ``rate_limit_429`` / ``timeout_subprocess`` /
            ``timeout_http_read`` / ``network_connect`` / ``server_error_503`` /
            ``parse_reward`` / ``runner_subprocess`` / ``dataset_missing_file``。
        retryable: True 表示重试可能改善（瞬态错误）；False 表示重试无意义
            （确定性错误，如凭据失效、配置错误、解析失败）。
        http_status: HTTP 状态码（如异常源自 HTTP 响应），否则 None。
        detail: 人类可读的错误描述（用于日志，不写入 DB）。
    """

    category: str
    code: str
    retryable: bool
    http_status: int | None = None
    detail: str = ""

    def __str__(self) -> str:
        if self.http_status is not None:
            return f"{self.category}:{self.code}(http={self.http_status},retryable={self.retryable})"
        return f"{self.category}:{self.code}(retryable={self.retryable})"


class EvalWorker:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.datasets = DatasetManager(settings)
        self.box = SecretBox(settings)
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.runners = {"pier": PierRunner(), "harbor": HarborRunner(), "tau3": Tau3Runner()}

    def start(self) -> None:
        if not self._task:
            self._task = asyncio.create_task(self._loop(), name="eval-worker")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            await self._task

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                attempt_id = self._claim_next()
                if attempt_id:
                    await self._execute(attempt_id)
                    continue
            except Exception:
                logger.exception("worker loop error")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=1.0)
            except TimeoutError:
                pass

    def _claim_next(self) -> str | None:
        """原子地 claim 下一个 queued attempt。

        使用单语句 UPDATE...RETURNING 确保多 worker 并发时不会双重 claim 同一
        attempt，避免滚动重启期间的双重计费风险。

        - UPDATE...WHERE id=(SELECT...LIMIT 1) RETURNING 是单语句原子操作：
          SQLite 在执行 UPDATE 时会自动获取 reserved lock，第二个 worker 的
          UPDATE 会在 busy_timeout 内等待第一个 commit，然后执行但 WHERE
          status='queued' 已不满足，返回 0 行。
        - busy_timeout=30s 在 db.py 的 connect_args 中设置，确保并发写等待
          而非立即抛出 "database is locked"。
        - 同时把 suite_run 从 queued 提升到 running，确保 run 状态与 attempt 一致。
        """
        claim_sql = text("""
            UPDATE attempts
            SET status = 'running', started_at = :now
            WHERE id = (
                SELECT a.id
                FROM attempts a
                JOIN suite_runs s ON s.id = a.suite_run_id
                WHERE a.status = 'queued'
                  AND s.status IN ('queued', 'running')
                ORDER BY a.created_at, a.id
                LIMIT 1
            )
            RETURNING id, suite_run_id
        """)
        promote_run_sql = text("""
            UPDATE suite_runs
            SET status = 'running', started_at = :now
            WHERE id = :rid AND status = 'queued'
        """)
        with SessionLocal() as session:
            row = session.execute(claim_sql, {"now": datetime.now(UTC)}).fetchone()
            if row:
                attempt_id, run_id = row
                session.execute(
                    promote_run_sql,
                    {"now": datetime.now(UTC), "rid": run_id},
                )
            session.commit()
            return attempt_id if row else None

    async def _execute(self, attempt_id: str) -> None:
        with SessionLocal() as session:
            attempt = session.get(Attempt, attempt_id)
            if not attempt:
                return
            run = session.get(SuiteRun, attempt.suite_run_id)
            provider = session.get(ProviderConfig, attempt.provider_config_id)
            if not run or not provider:
                return
            benchmark = benchmark_by_id(attempt.benchmark_id)
            benchmark = {**benchmark, "harness": attempt.harness}
            snapshot = json.loads(run.config_snapshot_json)
            # snapshot 可能不包含 simulator/judge provider id（如 dry-run 或非
            # SWE-Atlas-QnA 任务），先用 .get() 取值；session.get(ProviderConfig, None)
            # 会触发 SAWarning 并返回 None，所以显式判 None 更清晰。
            simulator_id = snapshot.get("simulator_provider_id")
            judge_id = snapshot.get("judge_provider_id")
            simulator = session.get(ProviderConfig, simulator_id) if simulator_id else None
            judge = session.get(ProviderConfig, judge_id) if judge_id else None
            api_key = self.box.decrypt(provider.api_key_encrypted) if not run.dry_run else "dry-run"
            simulator_key = (
                self.box.decrypt(simulator.api_key_encrypted)
                if simulator and simulator.api_key_encrypted and not run.dry_run
                else "dry-run" if run.dry_run else ""
            )
            judge_key = (
                self.box.decrypt(judge.api_key_encrypted)
                if judge and judge.api_key_encrypted and not run.dry_run
                else "dry-run" if run.dry_run else ""
            )

        try:
            state = await asyncio.to_thread(self.datasets.prepare, benchmark)
            dataset_path = self.datasets.task_path(
                benchmark, task_count=attempt.task_count, seed=attempt.seed
            )
            artifact_path = (
                self.settings.artifact_dir
                / attempt.suite_run_id
                / provider.slot
                / attempt.benchmark_id
                / f"repeat-{attempt.repeat_index + 1}"
            )
            context = RunnerContext(
                settings=self.settings,
                attempt=attempt,
                provider=provider,
                benchmark=benchmark,
                api_key=api_key,
                dataset_path=dataset_path,
                artifact_path=artifact_path,
                simulator_provider=simulator,
                simulator_api_key=simulator_key,
                judge_provider=judge,
                judge_api_key=judge_key,
            )
            result = await self.runners[benchmark["runner"]].execute(context, dry_run=run.dry_run)
            if not run.dry_run and len(result.rewards) != attempt.task_count:
                raise RuntimeError(
                    "runner 成功退出，但 reward 数量与任务数不一致："
                    f"期望 {attempt.task_count}，得到 {len(result.rewards)}；已拒绝计分"
                )
            with SessionLocal() as session:
                current = session.get(Attempt, attempt_id)
                if not current:
                    return
                current.status = "planned" if run.dry_run else "completed"
                current.score = result.score
                current.reward_vector_json = json.dumps(result.rewards)
                current.solved = sum(1 for reward in result.rewards if reward >= 1.0)
                current.total = len(result.rewards)
                current.input_tokens = result.input_tokens
                current.cached_input_tokens = result.cached_input_tokens
                current.output_tokens = result.output_tokens
                current.estimated_cost_usd = _estimate_cost(provider, result)
                current.duration_seconds = result.duration_seconds
                current.dataset_revision = state.get("revision", "")
                current.runner_version = result.runner_version
                current.command_json = json.dumps(result.command, ensure_ascii=False)
                current.artifact_path = str(artifact_path)
                current.finished_at = datetime.now(UTC)
                session.commit()
        except Exception as exc:
            classification = _classify_error(exc)
            logger.error(
                "attempt %s failed: %s; detail=%s",
                attempt_id,
                classification,
                classification.detail[:500],
                exc_info=True,
            )
            with SessionLocal() as session:
                current = session.get(Attempt, attempt_id)
                if current:
                    current.status = "failed"
                    # error_type 保持大类字符串（向后兼容 CSV 导出与前端筛选）；
                    # 细粒度 code / retryable / http_status 仅写入日志，不污染 DB schema。
                    current.error_type = classification.category
                    current.error_message = str(exc)[-5000:]
                    current.finished_at = datetime.now(UTC)
                    session.commit()
        finally:
            self._finalize_suite(attempt.suite_run_id)

    def _finalize_suite(self, run_id: str) -> None:
        """所有 attempt 进入终态后收尾 suite_run。

        取消语义（与 ``POST /api/runs/{id}/cancel`` 配合）：

        - 用户调用 cancel 后，queued attempt 立即变 cancelled；running attempt 不被
          强制 kill，会自然完成（避免半途写坏 artifact / 双重计费）。
        - 因此一个 cancelled+completed 混合的 run 是合法终态：用户主动取消 + 部分
          attempt 已自然完成。原逻辑会把它误判为 "completed"，掩盖用户的取消动作。
        - 新优先级：cancelled > completed_with_errors > completed；dry_run 的 planned
          状态仅在无 cancelled 时生效。
        """
        with SessionLocal() as session:
            run = session.get(SuiteRun, run_id)
            if not run:
                return
            statuses = set(
                session.scalars(select(Attempt.status).where(Attempt.suite_run_id == run_id)).all()
            )
            if statuses & {"queued", "running"}:
                return
            if "cancelled" in statuses:
                # 用户显式取消：无论是否已有 completed/failed，都标记为 cancelled，
                # 让前端能正确显示"已取消"而非"已完成"。
                run.status = "cancelled"
            elif run.dry_run and statuses <= {"planned"}:
                run.status = "planned"
            elif "failed" in statuses:
                run.status = "completed_with_errors"
            else:
                run.status = "completed"
            run.finished_at = datetime.now(UTC)
            session.commit()


def _estimate_cost(provider: ProviderConfig, result: object) -> float:
    """估算单次 attempt 的 USD 成本。

    P2-11 修正（cached token 死代码清理）：

    旧实现把 input_tokens 拆成 ``uncached = max(0, input - cached)`` 和
    ``cached_tokens`` 两部分，但两者都乘以 ``input_price_per_million``——
    拆分在数学上等价于直接用 ``input_tokens * input_price_per_million``，
    属于死代码。

    新实现直接用 ``input_tokens``，原因：

    1. ``ProviderConfig`` 没有 ``cached_input_price_per_million`` 字段，
       无法表达"cached input 打折"的语义（Anthropic / OpenAI 实际按
       0.1× / 0.5× 收费，但本系统未建模该折扣）。
    2. 即便未来添加 cached 折扣字段，也应作为独立的 schema 变更处理，
       而不是在当前函数中预留一个等价于无操作的"分支"。
    3. ``cached_input_tokens`` 仍会写入 ``Attempt.cached_input_tokens``
       字段（见 worker._execute），供下游报表/分析使用——只是不参与
       成本计算。

    若未来需要按 cached 折扣计费，应：

    - 在 ``ProviderConfig`` 添加 ``cached_input_price_per_million`` 字段；
    - 在本函数中改为 ``uncached * input_price + cached * cached_price``；
    - 同步更新前端 provider 配置表单与 CSV 导出。
    """
    input_tokens = int(getattr(result, "input_tokens", 0))
    output_tokens = int(getattr(result, "output_tokens", 0))
    return (
        input_tokens * provider.input_price_per_million
        + output_tokens * provider.output_price_per_million
    ) / 1_000_000


def _classify_error(exc: Exception) -> ErrorClassification:
    """将异常映射为结构化的 ``ErrorClassification``。

    判定优先级（自上而下，首个匹配生效）：

    1. ``DatasetError`` → ``dataset_error``
    2. ``httpx.HTTPStatusError`` → 按 status_code 细分（401/403 → provider_auth；
       404 → client_error；429 → rate_limit；4xx → client_error；5xx → server_error）
    3. 通用 HTTP 状态码属性（兼容 requests.HTTPError 等）→ 同上
    4. ``TimeoutError`` / ``asyncio.TimeoutError`` → ``timeout`` (async)
    5. ``httpx.TimeoutException`` → ``timeout`` (http)
    6. ``subprocess.TimeoutExpired`` → ``timeout`` (subprocess)
    7. ``httpx.ConnectError`` / ``httpx.NetworkError`` / ``ConnectionError`` → ``network``
    8. ``json.JSONDecodeError`` → ``parse_error``
    9. ``FileNotFoundError`` → ``dataset_error`` (missing_file)
    10. ``subprocess.CalledProcessError`` → ``runner_error`` (subprocess)
    11. ``OSError`` → ``runner_error`` (os)
    12. ``RuntimeError`` 且文本含 reward/解析 → ``parse_error``
    13. 字符串兜底匹配（向后兼容旧 _classify_error 规则）
    14. 兜底 → ``unknown``

    返回的 ``category`` 字段与 ``Attempt.error_type`` 字段约定的字符串保持一致，
    向后兼容现有 CSV 导出与前端筛选逻辑。
    """
    detail = str(exc)

    # 1. 自定义数据集异常
    if isinstance(exc, DatasetError):
        return ErrorClassification(
            ERR_DATASET, "dataset_failure", retryable=False, detail=detail
        )

    # 2. httpx.HTTPStatusError — 优先用 status_code 而非文本匹配
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code if exc.response is not None else None
        return _classify_http_status(status, detail)

    # 3. 通用 HTTP 状态码属性（requests.HTTPError / 自定义 HTTP 异常等）
    status = _extract_http_status(exc)
    if status is not None:
        return _classify_http_status(status, detail)

    # 4. async 超时
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return ErrorClassification(
            ERR_TIMEOUT, "timeout_async", retryable=True, detail=detail
        )

    # 5. httpx 超时（含 ConnectTimeout / ReadTimeout / WriteTimeout / PoolTimeout）
    if isinstance(exc, httpx.TimeoutException):
        return ErrorClassification(
            ERR_TIMEOUT, "timeout_http", retryable=True, detail=detail
        )

    # 6. 子进程超时（runner 超时）
    if isinstance(exc, subprocess.TimeoutExpired):
        return ErrorClassification(
            ERR_TIMEOUT,
            "timeout_subprocess",
            retryable=True,
            detail=f"cmd={exc.cmd}, timeout={exc.timeout}s, detail={detail}",
        )

    # 7. 网络错误（连接被拒 / DNS 失败 / 连接重置等）
    if isinstance(exc, (httpx.ConnectError, httpx.NetworkError)):
        return ErrorClassification(
            ERR_NETWORK, "network_httpx", retryable=True, detail=detail
        )
    if isinstance(exc, ConnectionError):
        return ErrorClassification(
            ERR_NETWORK, "network_connect", retryable=True, detail=detail
        )

    # 8. JSON 解析错误
    if isinstance(exc, json.JSONDecodeError):
        return ErrorClassification(
            ERR_PARSE,
            "parse_json",
            retryable=False,
            detail=f"line={exc.lineno}, col={exc.colno}, detail={detail}",
        )

    # 9. 文件未找到（数据集 / 工件路径缺失）
    if isinstance(exc, FileNotFoundError):
        return ErrorClassification(
            ERR_DATASET, "dataset_missing_file", retryable=False, detail=detail
        )

    # 10. 子进程非零退出（runner 退出码非 0）
    if isinstance(exc, subprocess.CalledProcessError):
        stderr = exc.stderr if isinstance(exc.stderr, str) else ""
        return ErrorClassification(
            ERR_RUNNER,
            "runner_subprocess",
            retryable=False,
            detail=f"returncode={exc.returncode}, cmd={exc.cmd}, stderr={stderr[:500]}",
        )

    # 11. 其他 OS 错误（权限 / 磁盘满 / IO 错误）
    if isinstance(exc, OSError):
        return ErrorClassification(
            ERR_RUNNER, "runner_os", retryable=False, detail=detail
        )

    # 12. RuntimeError 且文本提示是 reward/解析相关（业务逻辑错误）
    if isinstance(exc, RuntimeError):
        text = detail.lower()
        if "reward" in text or "解析" in detail:
            return ErrorClassification(
                ERR_PARSE, "parse_reward", retryable=False, detail=detail
            )

    # 13. 字符串兜底匹配（向后兼容旧 _classify_error 的字符串规则），
    # 用于异常类型未知但消息含明确线索的场景（如 litellm 抛的裸 ValueError）
    text = detail.lower()
    if "401" in text or "unauthorized" in text or "api key" in text:
        return ErrorClassification(
            ERR_PROVIDER_AUTH, "provider_auth_text", retryable=False, detail=detail
        )
    if "403" in text or "forbidden" in text:
        return ErrorClassification(
            ERR_PROVIDER_AUTH, "provider_auth_text", retryable=False, detail=detail
        )
    if "429" in text or "rate limit" in text or "rate_limit" in text:
        return ErrorClassification(
            ERR_RATE_LIMIT, "rate_limit_text", retryable=True, detail=detail
        )
    if "timeout" in text or "超过" in detail or "timed out" in text:
        return ErrorClassification(
            ERR_TIMEOUT, "timeout_text", retryable=True, detail=detail
        )
    if "reward" in text or "解析" in detail:
        return ErrorClassification(
            ERR_PARSE, "parse_text", retryable=False, detail=detail
        )
    if "connection" in text or "connect" in text or "dns" in text:
        return ErrorClassification(
            ERR_NETWORK, "network_text", retryable=True, detail=detail
        )

    # 14. 兜底
    return ErrorClassification(
        ERR_UNKNOWN, "unknown", retryable=False, detail=detail
    )


def _extract_http_status(exc: Exception) -> int | None:
    """从异常对象中提取 HTTP 状态码。

    支持：
    - ``httpx.HTTPStatusError.response.status_code``（已在 isinstance 分支处理）
    - ``exc.status_code`` / ``exc.statusCode`` / ``exc.status``（部分库直接挂载）
    - ``exc.response.status_code``（requests 风格）
    """
    for attr in ("status_code", "statusCode", "status"):
        value = getattr(exc, attr, None)
        if isinstance(value, int) and 100 <= value < 600:
            return value
    response = getattr(exc, "response", None)
    if response is not None:
        for attr in ("status_code", "statusCode", "status"):
            value = getattr(response, attr, None)
            if isinstance(value, int) and 100 <= value < 600:
                return value
    return None


def _classify_http_status(status: int | None, detail: str) -> ErrorClassification:
    """按 HTTP 状态码细分为 ErrorClassification。"""
    if status is None:
        return ErrorClassification(
            ERR_UNKNOWN, "http_no_status", retryable=False, detail=detail
        )
    if status in (401, 403):
        return ErrorClassification(
            ERR_PROVIDER_AUTH,
            f"provider_auth_{status}",
            retryable=False,
            http_status=status,
            detail=detail,
        )
    if status == 404:
        return ErrorClassification(
            ERR_CLIENT_ERROR,
            "client_error_404",
            retryable=False,
            http_status=status,
            detail=detail,
        )
    if status == 429:
        return ErrorClassification(
            ERR_RATE_LIMIT,
            "rate_limit_429",
            retryable=True,
            http_status=status,
            detail=detail,
        )
    if 400 <= status < 500:
        return ErrorClassification(
            ERR_CLIENT_ERROR,
            f"client_error_{status}",
            retryable=False,
            http_status=status,
            detail=detail,
        )
    if 500 <= status < 600:
        return ErrorClassification(
            ERR_SERVER_ERROR,
            f"server_error_{status}",
            retryable=True,
            http_status=status,
            detail=detail,
        )
    # 1xx / 3xx / 其他非标准状态码
    return ErrorClassification(
        ERR_UNKNOWN,
        f"http_unexpected_{status}",
        retryable=False,
        http_status=status,
        detail=detail,
    )
