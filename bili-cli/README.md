# bili-cli

面向终端与自动化工作流的 B 站命令行工具。它把 B 站接口拆成传输治理、端点解析、用例编排与输出契约四层，提供 **39 个可组合工具**，既能单独查询视频信息，也能完成收藏、私信、点赞、评论等带审批与审计的写操作。

> 本项目为个人学习与自动化用途，与哔哩哔哩官方无关。请遵守 B 站服务条款，并控制请求频率。

## 特性

- **读能力**：视频信息、字幕、弹幕、评论、相关推荐、AI 总结、故事板、章节、楼中楼、搜索、热门、排行、用户资料与投稿、收藏夹、收藏条目、观看历史、私信会话等。
- **写能力**：点赞 / 取消点赞、评论 / 删除评论、关注 / 取关、投币、三连、删动态、收藏 / 取消收藏、收藏夹创建 / 删除 / 移动、发私信。
- **写操作安全机制**：默认只返回预览；`confirm=true` 才真正执行；可入审批队列，由 `bili approvals` / `bili approve` / `bili reject` 处理；每次真实写都记录审计，并在写后回读核验。
- **统一输出**：成功为 `{ok: true, data}`，失败为 `{ok: false, code, message, next?}`；文本输出带防 prompt 注入横幅；`detail=brief|standard|full` 三档；文本与结构化结果各有预算上限。
- **传输治理**：缓存、按接口节流、风控熔断、读写预算、写请求不自动重试。
- **本地存储**：SQLite 保存审计、审批队列、调用日志与缓存。

## 安装

需要 **Python 3.12+**。

```bash
git clone https://github.com/Lanyora/bili-cli.git
cd bili-cli
python -m pip install .
```

开发时可使用可编辑安装：

```bash
python -m pip install -e .
```

安装后的命令为 `bili`：

```bash
bili --help
```

## 凭证配置

默认数据目录：

| 平台 | 目录 |
|---|---|
| Windows | `%APPDATA%\bili-cli\` |
| macOS / Linux | `~/.config/bili-cli/` |

在该目录放置 `credential.json`：

```json
{
  "sessdata": "你的 SESSDATA",
  "bili_jct": "你的 bili_jct",
  "buvid3": "你的 buvid3",
  "dedeuserid": "你的账号 mid",
  "ac_time_value": ""
}
```

- 读接口可匿名调用；需要登录的读接口与全部写接口会检查凭证。
- 写操作要求凭证中同时有 `sessdata`、`bili_jct` 和 `dedeuserid`（账号 mid）。
- 本项目不提供服务端登录流程，凭证需自行放置；**不要把 `credential.json` 提交到版本库**，它已在 `.gitignore` 中。
- 数据目录与路径可用环境变量覆盖：`BILI_CLI_HOME`（整个数据目录）、`BILI_CLI_CONFIG`（配置文件）、`BILI_CLI_DB`（数据库）。

可选配置文件为数据目录下的 `config.toml`：

```toml
[transport]
min_interval = 0.8
read_per_hour = 600
read_per_day = 3000
write_per_hour = 12
write_per_day = 30

[write]
mode = "auto"                # auto | preview | queue | off
allowed_actions = []          # 空表示不限制
idempotency_window_s = 300
verify_after_write = true

[audit]
call_log_days = 90
```

## 快速上手

```bash
# 查看配置路径、数据库 schema、传输统计与审计计数
bili doctor

# 查看视频元信息
bili info BV1WfJr6kE6H

# 按工具名调用（参数必须是 JSON 对象）
bili tool video_info --args '{"bvid":"BV1WfJr6kE6H"}'
bili tool video_brief --args '{"bvid":"BV1WfJr6kE6H","detail":"standard"}'
bili tool video_comments --args '{"bvid":"BV1WfJr6kE6H","detail":"brief"}'
bili tool search_video --args '{"keyword":"Python","max_items":10}'

# 查看当前账号的收藏夹与收藏条目
bili tool favorite_folders --args '{}'
bili tool mine_favorite_items --args '{"media_id":"123456","max_items":50}'
```

常用子命令：

```bash
bili info <bvid>                 # 视频元信息
bili doctor                      # 配置、数据库、传输与审计概览
bili tool <name> --args '<json>' # 调用任意工具，返回文本结果
bili rollup --day 2026-01-01     # 聚合某天的浏览日志
bili prune --days 90             # 清理过期调用日志
```

## 写操作与安全审批

所有写工具都遵循「预览 → 确认 → 审计 / 回读」流程：

```bash
# 1) 预览：不产生写请求
bili tool like --args '{"bvid":"BV1WfJr6kE6H"}'

# 2) 确认执行
bili tool like --args '{"bvid":"BV1WfJr6kE6H","confirm":true}'

# 3) 入审批队列，稍后人工批准
bili tool like --args '{"bvid":"BV1WfJr6kE6H","defer_to_approval":true}'
```

审批队列命令：

```bash
bili approvals list --status pending
bili approvals expire
bili approve <approval_id>
bili reject <approval_id>
```

- `confirm=true` 会真的执行写操作；不传 `confirm` 或传 `false` 时只返回预览。
- `defer_to_approval=true` 会把写操作写入审批队列并返回 `approval_id`。
- `write.mode` 可取 `off`（拒绝）、`preview`（强制预览）、`queue`（强制入队）、`auto`；`allowed_actions` 可按动作键设置白名单；`verify_after_write` 控制写后回读核验。
- 审批执行时会跳过队列的强制预览，但不会绕过 `write.mode=off`、`allowed_actions`、登录检查、参数校验、幂等与传输预算。
- 写操作有幂等窗口与审计记录；不确定结果可用 `op_status` / `bili op <idem_key>` 回查。

审计相关命令：

```bash
bili audit list --status uncertain
bili audit export
bili audit reconcile
bili op <idem_key>
bili audit sweep --minutes 30
```

## 运维与自动化

```bash
# 先看影响面，再实跑（可放入 cron / 任务计划）
bili maintenance --dry-run
bili maintenance --minutes 30
```

`bili maintenance` 会一次处理过期审批与超时 pending 审计；`--dry-run` 使用只读连接，不会创建或修改数据库。

## 测试

```bash
pytest
```

默认测试全部离线。真实网络端到端用例默认跳过，需要时设置：

```bash
BILI_CLI_E2E=1 pytest tests/test_e2e.py
```

## 项目结构

```text
src/bili_cli/
├── cli.py          CLI 入口与子命令
├── dispatch.py     工具调度、错误信封、输出预算与调用日志
├── contract/       工具注册表、渲染、detail 档位与输出契约
├── usecases/       组合用例（brief/debrief/thread/写编排）
├── endpoints/      B 站端点封装与领域模型
├── transport/      缓存、节流、熔断、预算、凭证与错误映射
├── kernel/         配置、错误、ID、时钟与日志
└── store/          SQLite 审计、审批队列、调用日志与缓存
```

更详细的架构与已知限制见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

## License

[MIT](LICENSE) © 2026 Lanyora
