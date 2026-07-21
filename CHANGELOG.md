# Changelog

## 0.2.0 — 2026-07-20

- 新增 Artificial Analysis Coding Agent Index v1.2 公开协议全量档：321 个公开任务、963 task-attempt / 模型、三组件等权。
- 新增 SWE-Atlas-QnA 124 任务、上游 mini-swe-agent 配置、候选 API host 白名单和固定 judge 快照。
- 新增预设与自定义评测计划，可逐项选择任务数、重复次数、seed、权重和 harness。
- 新增持久化下载队列，支持完整 Git blob hydration 与确定性子集物化，并显示进度、SHA 与磁盘占用。
- 排行榜改为使用运行快照中的动态组件权重，修复自定义/多指数配置下的 coverage 与综合分污染。
- API/worker 重启时恢复下载任务；进行中的模型 attempt 不自动重放，避免双重计费。
- 新增 GitHub Actions 流水线、AA catalog 完整性检查，以及 planning/dataset/SWE-Atlas runner 测试。
