# 运行与故障排查

## 启停和健康检查

```bash
docker compose up --build -d
docker compose ps
curl -fsS http://127.0.0.1:8080/api/health
docker compose logs -f --tail=200
docker compose down
```

网页打不开时，先看 `web` 和 `api` 是否 healthy，再看 API 日志。前端通过 nginx 把 `/api/` 反向代理到 FastAPI。

## 第一次构建慢

这是预期行为：API 镜像会安装 Python runner、uv、OpenCode 和 Docker CLI。实际任务还会按 benchmark 拉取任务镜像。不要在构建进行时反复重启 Docker。

## 数据下载失败

下载中心有两种语义：

- `full`：完整拉取仓库并 hydration 所有可达 Git blobs，物化所选全量任务清单，适合离线归档。
- `selected`：锁定相同 commit，但仅物化 profile 需要的确定性任务子集，适合低预算试跑。

任务运行所需的 Docker 镜像仍由 Harbor/Pier 在第一次执行时按任务拉取或构建；“全量数据”不承诺预拉所有容器层。下载不需要任何模型 API key。

检查宿主机是否能访问 GitHub、是否有足够磁盘，以及代理是否被 Docker daemon 正确继承。查看：

```bash
docker compose logs api --tail=300
du -sh data/benchmarks data/subsets data/artifacts 2>/dev/null
```

不要手工修改已生成的 `.eval-lock.json`。需要升级数据时，保留旧 `data/` 作为完整快照，再用新的数据目录建立新基线。

## API 连接测试失败

- `401/403`：检查 key、API base、账号区域和模型权限。
- `404`：通常是模型 ID 或 endpoint 路径不匹配。
- `400`：检查协议；GPT 槽位默认 Responses，其它默认 Chat Completions。
- `429`：不要增加 worker 并发；等待配额窗口，必要时降低 profile。
- Kimi/GLM 返回自定义错误时，以提供商控制台最新的 endpoint、模型 slug 和推理参数为准。

连接测试只发一个极短请求，成功不代表 benchmark 中的长上下文、工具调用和超时一定可用，Pilot 才是完整冒烟测试。

## Runner 成功但没有分数

系统要求解析到的 reward 数量与计划 task 数完全一致。出现 `parse_error` 时：

1. 打开运行记录查看具体 attempt。
2. 在 `data/artifacts/<run-id>/.../runner.log` 检查 runner 输出。
3. 查看同目录的原始结果。
4. 确认没有自行升级 Pier、Harbor、τ³ 或 OpenCode。

不要直接把缺失任务补成 0 再发布。先确认是模型失败、基础设施失败还是上游结果格式改变。

## 超时和取消

`EVAL_MAX_WALL_SECONDS` 是单个 runner job 的外层安全上限，默认 24 小时；各任务仍使用 benchmark 自带的内部 timeout。Full profile 的一个 job 含很多任务，低于 24 小时可能会过早终止。

网页取消是软取消：还未开始的 job 立即取消，当前 job 完成或触发外层上限后停止。这样不会在写入 verifier 结果时强杀进程。需要紧急停止所有运行时可执行 `docker compose down`，但当前 attempt 会保留为 running，需在恢复后按日志人工判断，不能当作有效结果。

## 备份与迁移

停止服务后备份整个 `data/`：

```bash
docker compose down
tar -czf evalforge-data-backup.tar.gz data
```

备份包含 API key 的加密密文和解密 master key，应按密钥材料保护。恢复时让项目路径保持可写，再启动 Compose。

## 升级 runner

版本在 `.env` 中固定。升级任何 runner 后：

1. 备份现有 `data/`。
2. 修改版本并重新构建镜像。
3. 先运行 Dry Run 和 Pilot。
4. 新旧 runner 的分数不要放在同一横向比较中。

τ³ 代码版本由 `config/benchmarks.yaml` 的 Git ref 固定，而不是只由镜像包固定。

## 开发测试

```bash
docker compose run --rm --no-deps api pytest -q
npm --prefix frontend ci
npm --prefix frontend run build
```

Docker Compose 配置检查：

```bash
docker compose config --quiet
```
