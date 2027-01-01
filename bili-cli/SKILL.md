---
name: bili-cli
description: 通过 bili CLI 或 Skill 自带的 scripts/bili.py（bili-cli）读写 B 站：查询视频/字幕/弹幕/评论/搜索/热门/UP 主/收藏夹/私信/登录态，以及点赞、投币、关注、评论、收藏、私信等受控写操作（默认预览、confirm 才写、可入审批队列）。当需要获取 B 站内容或执行 B 站互动时使用。
metadata:
  version: "1.1.0"
  tags: ["bilibili", "bili-cli", "cli"]
  author: "bili-cli"
---

# bili-cli — 用 `bili` 操作 B 站（含便携入口）

`bili` 是 bili-cli 的命令行入口，提供 39 个工具（24 读 + 15 写）。
本 Skill 整合包自带完整源码与便携入口，**不安装本包也能运行**（只需先装好两个运行时依赖）。

## 两种运行方式

**方式 A：全局已安装 `bili` 命令**（本机 `bili` 在 PATH 上，或仓库内 `pip install -e .`）

```powershell
bili tool video_info --args '{"bvid":"BV1WfJr6kE6H"}'
```

**方式 B：独立使用本 Skill 包**（不安装本包）

```powershell
python "<skill_dir>\scripts\bili.py" tool video_info --args '{"bvid":"BV1WfJr6kE6H"}'
```

`<skill_dir>` 是包含本 `SKILL.md` 的目录，例如安装后的技能目录。
`scripts/bili.py` 会把包内 `../src` 插入 `sys.path`，再调用 `bili_cli.cli.main()`；`tool`、`info`、`doctor`、`approvals`、`approve` 等子命令都可用。
**依赖**：Python 3.12+；`bilibili-api-python`（会带入 httpx）与 `jieba`。
缺依赖时在技能目录执行：`python -m pip install -r "<skill_dir>\requirements.txt"`（等价于 `pip install bilibili-api-python jieba`）。
自检：`python "<skill_dir>\scripts\bili.py" --help` 应列出 `info/doctor/tool/op/approvals/approve/reject/audit/...`。

> 下文命令统一以 `bili` 展示；方式 B 把 `bili` 替换成 `python <skill_dir>/scripts/bili.py` 即可。

只需要记住一个调用形状：

```powershell
bili tool <工具名> --args '<JSON 对象>'
```

- 例：`bili tool video_info --args '{"bvid":"BV1WfJr6kE6H"}'`
- 例：`bili tool search_video --args '{"keyword":"Python","max_items":10}'`
- 省略 `--args` 等价于 `'{}'`；JSON 必须是对象，不能是数组或字符串。
- PowerShell / bash 都把整段 JSON 放在**单引号**里，JSON 内部用双引号；不要在单引号内再转义双引号。
- 39 个工具的名称、一句话说明与核心参数见 [tools-reference.md](tools-reference.md)。**只在需要时读**，不要把整份表带进上下文。

## 包内结构

- `SKILL.md`、`tools-reference.md`：本说明与 39 个工具的速查表。
- `scripts/bili.py`：便携入口（将 `../src` 加入 `sys.path` 后调用 CLI）。
- `src/bili_cli/`：bili-cli 完整源码（不含 `__pycache__` / `*.pyc`）。
- `requirements.txt`：便携运行所需依赖。
- `pyproject.toml`：项目元数据；也可自行 `pip install -e .` 后使用全局 `bili`。
- `README.md`、`LICENSE`：项目说明与 MIT 许可证。

## 快速上手

```powershell
bili doctor                                              # 配置/数据库路径、schema、传输统计、审计计数
bili tool auth_status --args '{}'                        # 是否已登录（mid、昵称）
bili info BV1WfJr6kE6H                                   # 单个视频元信息（调试/精确字段）
bili tool video_brief --args '{"bvid":"BV1WfJr6kE6H"}'   # 一次看完：元信息+字幕要点/AI 总结+弹幕热区+热评
bili tool search_video --args '{"keyword":"关键词"}'     # 搜索候选，拿 bvid
bili tool video_debrief --args '{"bvid":"BV1WfJr6kE6H"}' # 只看观众反应（弹幕/评论热词）
```

## 常用命令

| 命令 | 用途 |
|---|---|
| `bili tool <name> --args '<json>'` | 调用任一工具（39 个），参数见工具参考 |
| `bili info <bvid> [--page N]` | 视频元信息 JSON |
| `bili doctor` | 查看配置/DB 路径、schema 版本、传输统计、审计计数、watch 天数 |
| `bili approvals list [--status pending/approved/rejected/expired] [--limit N]` | 查看审批队列（默认全部，最新在前） |
| `bili approvals expire` | 把过期未处理的审批标为 expired |
| `bili approve <approval_id>` | 批准并执行一条待审批写操作 |
| `bili reject <approval_id>` | 拒绝一条待审批写操作 |
| `bili op <idem_key>` / `bili tool op_status --args '{"idem_key":"..."}'` | 按幂等键查写操作审计状态 |
| `bili audit list --status <pending/confirmed/failed/uncertain>` | 查审计台账 |
| `bili audit reconcile` | 对 uncertain 的评论回读并回填 |
| `bili maintenance --dry-run` / `bili maintenance --minutes 30` | 过期审批 + 超时 pending 审计清扫（cron/任务计划用） |

## 读工具（24 个）

- 视频内容：`video_info`、`video_subtitle`、`video_danmaku`、`video_comments`、`video_related`、`video_ai`、`video_frames`、`video_chapters`、`comment_thread`；聚合视图 `video_brief`（内容）、`video_debrief`（观众反应）。
- 发现与查询：`search_video`、`hot`、`rank`、`user_profile`、`user_videos`。
- 我的与私信：`mine_favorites`、`mine_favorite_items`、`mine_history`、`favorite_folders`、`dm_sessions`、`dm_messages`。
- 状态：`op_status`、`auth_status`。
- `detail` 选 `brief`（默认）/`standard`/`full`：先 brief，需要细节再升级；`full` 会明显增加上下文占用。`page` 默认 1。列表类工具用 `max_items` 控上限（多数上限 50；`video_comments` 默认 6，`comment_thread` 默认随 detail 为 6/20/100）。
- 所有 ID（`bvid`、`uid`、`rpid`、`dyn_id`、`media_id`）都传字符串；`rpid`、`dyn_id` 尤其不要转成数字。
- 字幕、AI 总结、我的收藏/历史、私信需要登录；匿名读取不可用时会返回明确错误。

## 写操作与审批（15 个）

写工具：`like`、`unlike`、`follow`、`unfollow`、`coin`、`triple`、`comment_add`、`comment_delete`、`dynamic_delete`、`favorite_add`、`favorite_remove`、`favorite_folder_create`、`favorite_folder_delete`、`favorite_move`、`dm_send`。

**三步走，别跳过预览：**

1. **预览**：不传 `confirm` 调用，返回 `status=preview`、目标信息和 `idem_key`，不会真正写入。
   `bili tool like --args '{"bvid":"BV1WfJr6kE6H"}'`
2. **确认**：确需执行时传 `confirm=true`；受 `write.mode` / `allowed_actions` 约束。
   `bili tool like --args '{"bvid":"BV1WfJr6kE6H","confirm":true}'`
3. **需人工把关时走审批队列**：传 `defer_to_approval=true`，不立即执行，返回 `status=pending_approval` 与 `approval_id`（24 小时内有效）。
   `bili tool comment_add --args '{"bvid":"BV...","text":"...","defer_to_approval":true}'`
   然后 `bili approvals list --status pending` 查看，`bili approve <approval_id>` 执行或 `bili reject <approval_id>` 拒绝。`defer_to_approval=true` 优先于 `confirm`。
   `approve` 会以 force 方式执行，跳过 `preview`/`queue` 闸门，但仍受 `write.mode=off` 与 `allowed_actions` 约束；支持入队的动作：`like`/`unlike`、`follow`/`unfollow`、`coin`、`triple`、`comment_add`（含楼中楼回复）、`comment_delete`、`dynamic_delete`、`favorite_add`、`favorite_remove`、`favorite_folder_create`、`favorite_folder_delete`、`favorite_move`、`dm_send`。

- **幂等**：`idem_key` 含时间窗口（`write.idempotency_window_s`，默认 300 秒）。同窗口重复提交会报 `duplicate_operation`；跨窗口可重试。
- **结果不确定**：每次真写先记审计 `intent`，写后回读核验并回填 `confirmed` / `failed` / `uncertain`。**遇到 `uncertain`（如超时、回读不一致/失败）先 `bili op <idem_key>` 或 `op_status` 查状态，再决定是否重试**，不要盲目重发。
- **风险分级**：删除类（`comment_delete`、`dynamic_delete`、`favorite_folder_delete`，后者会连带删除夹内视频）、评论/私信（`comment_add`、`dm_send`）、`triple`/`coin` 优先使用审批队列；`like`/`unlike` 等低风险动作可直接预览后 `confirm=true`。
- **reason**：可选，最多 500 字，写进审计；`unlike`、`unfollow`、`comment_delete`、`dynamic_delete` 的 schema 没有 `reason`。
- **写工具全程需要登录**：预览也会按账号 mid 生成幂等键。要求 `credential.json` 里有 `sessdata` + `bili_jct` + `dedeuserid`，缺失返回 `not_logged_in` 或 `permission_denied`。
- **模式**：`write.mode=preview` 时即使 `confirm=true` 也只预览；`queue` 强制入队；`off` 禁用写；`allowed_actions` 非空时按动作键白名单放行。
- 写预算默认 12 次/小时、30 次/天；读预算 600 次/小时、3000 次/天。

## 凭证与数据路径

默认数据目录：`%APPDATA%\bili-cli\`；非 Windows 回退 `~/.config/bili-cli/`。

| 文件 | 内容 |
|---|---|
| `credential.json` | Cookie 凭证：`sessdata`、`bili_jct`、`buvid3`、`dedeuserid`、`ac_time_value` |
| `config.toml` | 配置（transport / write / audit）；不存在时用默认值 |
| `state.db` | 审计、审批队列、调用日志、缓存 |

- **当前没有登录流程，`credential.json` 需手工放置**；不存在时读端点按匿名调用，写端点直接拒绝。
- `BILI_CLI_HOME` 覆盖整个数据目录（凭证随目录移动）；`BILI_CLI_CONFIG` 覆盖配置文件；`BILI_CLI_DB` 覆盖数据库文件。
- `write.mode`：`auto`（默认，按参数走预览/确认）、`preview`（强制只预览）、`queue`（强制入审批队列）、`off`（禁用写）；`allowed_actions` 为空不限制。动作键注意：`favorite_add` 的键是 `favorite`，其余收藏夹动作与工具名同名。
- 凭证是敏感信息：不要打印 `credential.json` 内容，也不要贴进对话或提交到仓库。查路径用 `bili doctor`。

## 排查

- 先 `bili doctor` 确认数据目录、DB 与 schema；再 `bili tool auth_status --args '{}'` 确认登录态。
- `ModuleNotFoundError: No module named 'bilibili_api'` / `'jieba'`：安装依赖 `python -m pip install bilibili-api-python jieba`。
- `--args 不是 JSON` / `必须是 JSON 对象`：退出码 2，检查单引号与 JSON 对象形状。
- `invalid_input`：按返回的 `message` / `next` 修参数（ID 传字符串、`coin.num` 只能 1/2、`rank.day` 只能 3/7）。
- `not_logged_in`：补齐凭证与 `dedeuserid`。
- `permission_denied`：检查 `write.mode` 与 `allowed_actions`。
- 写失败后不要盲目重试：先用 `op_status` / `bili op` 核对该 `idem_key`。
