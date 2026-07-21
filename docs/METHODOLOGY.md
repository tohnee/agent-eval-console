# 评测与评分协议

## 1. 目标

本项目提供两种明确分开的协议：AA Coding Agent Index v1.2 公开协议复刻，以及面向有限预算的 EvalForge 自定义 coding + agent 指数。

主榜回答：在固定公开任务、固定 benchmark 原生 harness、固定工具权限和同一抽样下，哪个 API 更可靠地完成软件工程、终端工作流和工具型客服任务？

## 2. Benchmark 角色

| Benchmark | 主测能力 | 判分 | AA v1.2 权重 |
|---|---|---|---:|
| DeepSWE v1.1 | 跨文件理解、实现、调试、测试 | 任务 verifier | 1/3 |
| Terminal-Bench 2.1 | 终端规划、环境操作、长链执行 | 容器测试 | 1/3 |
| SWE-Atlas-QnA | 代码库调查与可验证回答 | strict resolve / 固定 rubric judge | 1/3 |
| τ³ Banking Knowledge | 多轮对话、检索、工具与策略遵循 | 环境 reward，含 simulator | 仅自定义指数 |

AA 全量档包含 321 个不同任务，每个组件重复 3 次，共 963 task-attempt / 模型。组件分汇总三次重复的全部任务，综合分为三组件简单平均。公开协议可完整复刻；AA 未公开的私有基础设施与官方运行质控不可复刻。

## 3. 版本与数据锁

- DeepSWE 固定到 `v1.1`。
- τ³ 固定到 `v1.0.1`，避免早期 banking grading 问题。
- Terminal-Bench 2.1 使用官方仓库 `main`，但只在第一次准备时解析一次，随后由 `.eval-lock.json` 固定实际 commit。
- Terminal-Bench 采用公开的 84-task allowlist；完整清单在 `config/benchmarks.yaml`。
- SWE-Atlas-QnA 使用 `scaleapi/SWE-Atlas` 的 `data/qa` 124 个任务，首次下载时将 `main` 锁定到 commit SHA。
- 子集由 Python `random.Random(seed).sample` 在排序后的候选任务上抽取，并保存 `.subset.json`。
- Pier 负责的 DeepSWE 使用 `--n-tasks` 与 `--sample-seed` 做相同意图的确定性抽样。
- τ³ 使用 `--num-tasks`、`--seed` 和每次 attempt 独立的 `--save-to`。

每个 run 的配置快照包含 profile、provider 公共配置、benchmark source/ref/allowlist、固定 simulator 和创建时间。每个 attempt 另存实际 dataset SHA、runner 版本和命令。

## 4. Harness 公平性

四个候选模型在同一 benchmark 内共享完全相同的 harness：

- DeepSWE：Pier 0.3.0 + mini-swe-agent。
- Terminal-Bench：Harbor 0.19.0 + Terminus 2。
- τ³：v1.0.1 native orchestration，BM25 retrieval，固定 user simulator。
- 消融：Pier 0.3.0 + OpenCode 1.18.3。

OpenCode 的工具权限中关闭 Web 搜索、Web fetch、子任务和 skill，以免不同模型通过外部信息或隐式子代理获得不对称优势。

API 协议不强求字面一致。GPT 使用 Responses；兼容模型使用 Chat Completions。主评测统一的是 agent 可观察到的任务、工具、步数/资源边界，不把原生 reasoning/tool-call 语义抹平成表面一致。

## 5. 调度

调度顺序是：benchmark → repeat → provider。也就是同一个 benchmark/repeat/seed 的四个模型连续执行，然后进入下一块。默认只有一个 worker，避免本机资源争用和同时触发多家 API 限流。

该设计仍不能完全消除远端服务随时间变化。高风险结论应在另一天用相同锁文件复跑一次，观察模型排名是否稳定。

## 6. 计分与完整性

每个 task reward 限制在 `[0,1]`，benchmark 分数为所有已接受 reward 的算术平均：

$$S_b=\frac{1}{N_b}\sum_{i=1}^{N_b}r_i$$

每次运行的组件与权重保存在不可变快照中。AA 全量档严格等权；自定义档会规范化用户权重，全部为零时自动等权。未完整覆盖的 run 仍可显示临时分，但 coverage 按已完成 repeat 的权重比例计算。

完整性规则：

- runner 非零退出：attempt 失败，不计分。
- 成功退出但 reward 数量不等于计划 task 数：attempt 失败，不计分。
- API 认证、限流、超时、数据、解析错误分别记录。
- 不对同一个 task 多采样后取最好值。
- τ³ 的 `--max-retries 1` 只用于处理执行错误，不改变成功轨迹的 reward。

Wilson 95% 区间使用 `reward == 1` 作为成功，仅用于描述二元通过率。不把重复同一任务视为完全独立的新题。

## 7. 报告规范

一个可以被认真解读的结果应同时满足：

1. 四个模型 coverage 均为 100%。
2. 没有未解释的 provider_auth、parse_error 或 dataset_error。
3. 数据 SHA、runner 版本、模型 ID 和运行日期已导出。
4. 如果模型差距小于任务级不确定区间，结论写成“没有稳定差异”，而不是强排名。
5. Pilot 与 Lean 的方向相反时，应复跑或扩充样本，不能只选对偏好模型有利的一次。

## 8. 客观性与代表性

DeepSWE 与 Terminal-Bench 的核心判分主要是程序化、可复查的，因此比主观 pairwise judge 更客观。但任务选择、权重、harness 和资源上限仍是人为研究设计。τ³ 的环境 reward 有结构化依据，却额外受到 user simulator 输出的影响。

因此本榜单适合回答“在这组 coding + tool-agent 工作负载中谁更强”，不适合推出“谁是整体最强模型”或“谁在所有真实业务里最好”。
