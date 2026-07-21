# EvalForge：Coding + Agent 自动评测站

EvalForge 是一套本地优先的自动评测控制台。你只需在网页里配置 GPT‑5.6 Sol、GLM 5.2、Kimi K3 和未知模型 X 的 API endpoint、模型 ID 与 key，即可自动下载并锁定公开评测集、运行隔离任务、解析 verifier、实时刷新排行榜，并保留可审计的运行记录。

界面借鉴 Artificial Analysis 的高信息密度和分榜思路，但不是其网站的复制品，也不声称复刻 AA 的私有基础设施或官方分数。

## 你会得到什么

- 一个响应式 React 排行榜与运行控制台，状态通过 SSE 自动刷新。
- 四个固定模型槽位，支持原生 OpenAI Responses API 与 OpenAI-compatible Chat Completions。
- AA Coding Agent Index v1.2 公开协议档：DeepSWE 113、Terminal-Bench 84、SWE-Atlas-QnA 124，每项 3 次、三项等权。
- Pilot / Lean / EvalForge Full 自定义 coding + agent 档，以及任意 benchmark、任务数、重复次数和 harness 的自定义档。
- 一个 DeepSWE / OpenCode harness 消融榜，不混入主综合分。
- 自动 Git clone、tag/branch checkout、commit SHA 锁定和确定性子集抽样。
- Pier、Harbor、τ³ 的真实 CLI runner；程序 verifier 优先，SWE-Atlas 的固定 rubric judge 与候选模型分离并写入快照。
- 后台下载队列：可完整 hydration AA 公开语料供离线读取，也可只下载确定性子集；无需 API key。
- API key Fernet 加密落盘；命令、日志、CSV 和配置快照均不保存明文 key。
- 每次 run 保存数据版本、runner 版本、seed、命令、日志、task reward、token、时间和估算成本。

## 5 分钟启动

前置条件：Linux、macOS 或 Windows + WSL2，Docker Desktop / Docker Engine，建议至少 16 GB 内存和 100 GB 可用磁盘。全量终端任务会拉取大量容器镜像，实际磁盘需求可能更高。

```bash
chmod +x scripts/*.sh
./scripts/start.sh
```

打开 <http://127.0.0.1:8080>。首次构建会安装固定版本的 Pier、Harbor、OpenCode 和 uv，耗时取决于网络与机器。

启动脚本会自动切换到项目根目录、创建 `.env` 和 `data/`。如果手工运行 Compose，必须先进入项目根目录。配置会把宿主的绝对 `项目路径/data` 挂载到 API 容器中的相同绝对路径；Pier/Harbor 经宿主 Docker socket 创建任务容器时，只有这样才能正确解析 bind mount。`scripts/doctor.sh` 会检查这一点。

常用命令：

```bash
docker compose ps
docker compose logs -f --tail=200
docker compose down
```

## 第一次使用的推荐顺序

1. 进入“模型与 API”，逐一保存四个槽位并点击“测试连接”。
2. 核对提供商控制台中的模型 ID。Kimi K3 的实际公开 API slug/endpoint 可能随账号和发布区域变化，预置值只是可编辑起点。
3. 在“评测集”中选择“下载 AA 全量公开集”或低预算样本。全量会 hydration 全部 Git blobs；子集模式只准备运行所需任务。
4. 先运行“先导校准”。它每个模型约 13 个 task-run，用来测真实 token、时长、限流和失败类型。
5. 检查四个模型是否都达到 100% coverage，再运行“低预算主评测”。
6. 需要按 AA 公开方法比较时选择“AA v1.2 公开协议全量”；四模型共 3,852 个 task-attempt，运行前务必根据 Pilot 账单估算预算。

数据准备完成后，`main` 这样的可变 ref 会被第一次解析成精确 commit SHA，后续运行不会自动漂移。如需升级数据集，应备份旧结果后创建新的数据目录或显式更新配置并重建基线。

## 模型配置

预置配置如下；网页中的所有字段都可修改，应以你账户的官方控制台为准。

| 槽位 | 预置模型 ID | API base | 协议 | LiteLLM 前缀 |
|---|---|---|---|---|
| GPT‑5.6 Sol | `gpt-5.6-sol` | `https://api.openai.com/v1` | Responses | `openai` |
| GLM 5.2 | `glm-5.2` | `https://api.z.ai/api/paas/v4` | Chat Completions | `zai` |
| Kimi K3 | `kimi-k3` | `https://api.moonshot.cn/v1` | Chat Completions | `moonshot` |
| 模型 X | `model-x` | 自行填写 | Chat Completions | 默认 `openai` |

模型 X 如果是 OpenAI-compatible 服务，保留 `openai` 前缀即可；如果 LiteLLM 已有原生 provider，填它的 provider 前缀更稳。推理强度也应按提供商真正支持的值设置。价格字段只用于预算估算，不参与排名。

GPT‑5.6 Sol 走原生 Responses 路径；其它模型不被强制降级成同一个最低公分母协议。统一的是任务、数据、agent contract、工具权限和资源边界。

## 评测矩阵与预算档位

| 档位 | 每模型 task-run | 用途 |
|---|---:|---|
| Pilot | 13 | 验证 API、runner、数据和预算 |
| Lean | 56 | 低预算选型主结果 |
| Full | 691 | 稳定估计或对外发布 |
| AA v1.2 Sample | 32 | 校验三个 AA 组件、固定 judge 与成本 |
| AA v1.2 Public Full | 963 | 100% 公开任务/重复/等权评分协议 |

Lean 的每模型构成是 DeepSWE 16、Terminal-Bench 8、τ³ 12×2、OpenCode 消融 8。四模型共 224 个 task-run；τ³ 每个任务还会调用同一个固定 user simulator，因此它的调用量不止候选 agent 一侧。

主榜综合分：

$$
\text{Index}=0.45\,\text{DeepSWE}+0.35\,\text{TerminalBench}+0.20\,\tau^3
$$

每项是 task-level verifier reward 的平均值。OpenCode 消融权重为 0。任一 benchmark 的 repeats 未全部完成时，coverage 会按完成比例下降，榜单标记为“临时”。成功退出但 reward 数量与计划任务数不一致的 job 会被拒绝计分，而不是静默忽略缺失任务。

AA v1.2 公开协议档的综合分是三项简单平均：

$$
\text{AA-public}=\frac{\text{DeepSWE}+\text{TerminalBench2}+\text{SWEAtlasQnA}}{3}
$$

“协议合规 100%”仅表示公开的 321 个任务、3 次重复和等权公式完全匹配。Artificial Analysis 没有公开全部私有运行基础设施、补丁和质量控制，因此本项目结果不能标注成 AA 官方分数或直接并入其官方榜单。

## 为什么不把 OpenCode 作为所有主榜任务的统一 harness

统一 harness 的正确范围是“同一 benchmark 内四个模型使用同一个 harness”，而不是强迫不同 benchmark 使用同一个 agent。DeepSWE、Terminal-Bench 和 τ³ 的任务契约、环境和评分器不同：

- DeepSWE 主榜使用官方支持的 `mini-swe-agent`。
- Terminal-Bench 2.1 使用 Harbor 的 `terminus-2`。
- τ³ 使用其 native agent/user/environment orchestration。
- OpenCode 在同一 DeepSWE 数据上单独运行，用于量化 harness 对结果的影响。

这样能区分“模型能力差异”和“agent scaffolding 差异”。把 OpenCode 得分直接与 mini-swe-agent 得分混成一个排名，会产生无法解释的混杂。

## 自动化执行链

```mermaid
flowchart TD
    A["网页配置 API"] --> B["加密保存密钥"]
    B --> C["下载并锁定数据 SHA"]
    C --> D["按 benchmark / repeat / seed 配对排程"]
    D --> E["Pier / Harbor / τ³ 隔离执行"]
    E --> F["官方 verifier 与 reward 完整性检查"]
    F --> G["SQLite 审计记录"]
    G --> H["SSE 刷新排行榜与 CSV"]
```

worker 固定串行执行，按同一 benchmark/repeat/seed 的四模型块排程，以减少限流和时间漂移。并行会让本机 CPU/内存争用和 API 限流成为新的混杂因素，因此当前版本有意不开放并发开关。

## 数据与结果位置

所有持久数据都在项目的 `data/`：

```text
data/
  benchmarks/   # 官方仓库与 .eval-lock.json
  subsets/      # seed + task 清单
  artifacts/    # 每个 attempt 的命令、runner.log 与结果
  control/      # SQLite 数据库
  secrets/      # 自动生成的 Fernet master key
```

`.eval-lock.json` 记录精确 commit 与是否完成全量 hydration；`data/subsets/.../.subset.json` 记录 seed 和任务名。下载任务保存在 SQLite，页面关闭后仍继续；容器重启后会恢复下载。模型 attempt 在重启时不会自动重放，以避免重复调用和双重计费。

备份时必须同时保存 `data/control`、`data/artifacts` 和 `data/secrets`。丢失 master key 后，已加密 API key 无法恢复，只能重新录入。

## 可复现性边界

任务数据、allowlist、抽样、runner 版本和命令可以复现；远端闭源 API 本身不能做到字节级复现。提供商可能静默更新模型、路由、限流或系统策略。因此对外报告至少应注明运行日期、模型 ID、API endpoint、dataset SHA、runner 版本、seed、coverage 和失败率。

τ³ 固定同一个 user simulator，并用 BM25 retrieval 避免额外的 embedding API 成本。它仍包含模拟用户的随机性，不能被描述成纯确定性程序测试。Wilson 区间只对二元 task reward 给出描述性不确定性，不应对重复同一任务作过度的独立性解释。

成本是基于 runner 能解析到的 token 和你输入的单价做的保守估算：缓存输入按普通输入价计算；τ³ 的候选 agent 与 user simulator 用量在部分 provider 日志中不能完全拆分。最终账单以官方控制台为准。

## 安全说明

默认只绑定 `127.0.0.1`，网站本身没有账号认证。不要直接把它暴露到公网。API 容器挂载 Docker socket 以创建 benchmark 沙箱，这等价于较高的宿主机权限，只应在可信机器上运行公开且已审阅的评测仓库。

详细说明见 [docs/SECURITY.md](docs/SECURITY.md)。运行与故障排查见 [docs/OPERATIONS.md](docs/OPERATIONS.md)，评分协议见 [docs/METHODOLOGY.md](docs/METHODOLOGY.md)。

## 已固定的实现来源

- [DeepSWE v1.1](https://github.com/datacurve-ai/deep-swe)
- [Terminal-Bench 2.1](https://github.com/harbor-framework/terminal-bench-2-1)
- [SWE-Atlas](https://github.com/scaleapi/SWE-Atlas)
- [τ²/τ³ benchmark](https://github.com/sierra-research/tau2-bench)
- [Pier](https://pypi.org/project/datacurve-pier/)
- [Harbor](https://pypi.org/project/harbor/)
- [OpenCode](https://opencode.ai/docs/cli/)
- [Artificial Analysis Coding Agent methodology](https://artificialanalysis.ai/methodology/coding-agents-benchmarking)
- [OpenAI GPT‑5.6 prompting/API guidance](https://developers.openai.com/api/docs/guides/latest-model?model=gpt-5.6)

## 开发验证

```bash
docker compose run --rm --no-deps api pytest -q
npm --prefix frontend run build
```

本项目代码采用 MIT License；运行时下载的数据集、任务和依赖仍分别受其上游许可证约束。
