# tieba-cli

刷百度贴吧的命令行工具，同时是一份可直接接入 Agent 的 **Skill**。

匿名即可读：刷吧、读帖、搜索、热榜、查用户；配置凭据后可写：发主题帖、评论、点赞、删除、签到、收藏、关注。所有写操作默认只返回预览，必须显式加 `--confirm` 才会真正发送。

- 完整命令参数与示例：[docs/COMMANDS.md](docs/COMMANDS.md)
- Skill 入口：[SKILL.md](SKILL.md)

## 核心特性

- **匿名只读**：7 个读命令不需要登录，也不读取本机 Cookie。
- **安全写闸**：预览 / `--confirm` 双阶段；出站脱敏、本地限频、风控熔断、回读核对、删除归属校验。
- **Agent 友好**：输出为 Markdown + 末尾 JSON 块，`--format` 可只取正文或机器数据；失败也有结构化 JSON 和非零退出码。
- **渐进式披露**：`SKILL.md` 只放高频用法与安全规则，完整命令表按需读取 `docs/COMMANDS.md`。
- **可本地运行**：Windows 下 `.\tieba.cmd` 直接调用，也可 `pip install` 后使用 `tieba`。

## 安装

需要 Python 3.12+（依赖 `httpx`、`click`、`aiotieba`）。

### Windows 一键安装

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
# 国内网络慢时加 -Mirror
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -Mirror
```

脚本会创建 `.venv`、安装依赖，并在仓库根目录生成 `tieba.cmd`。

### pip 安装

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
tieba --help
```

Linux / macOS 把激活命令换成 `source .venv/bin/activate`。

不安装也可以直接在仓库根目录运行：

```powershell
.\tieba.cmd --help
```

## 快速开始

```powershell
# 匿名读
tieba forum python --sort hot --limit 10 --format md
tieba thread 8651017931 --pages 2 --format md
tieba digest python --threads 5 --format md
tieba search asyncio --forum python --format md
tieba hot --limit 10
tieba user 123456789 --limit 5

# 凭据
tieba auth status

# 写操作：先预览，确认后加 --confirm
tieba comment 8651017931 "感谢分享"
tieba comment 8651017931 "感谢分享" --confirm
```

`TARGET` 可传数字 tid、`https://tieba.baidu.com/p/<tid>` 链接，或 `/p/<tid>`。

## Skill 接入

仓库根目录本身就是 Skill bundle：`SKILL.md` 负责触发与安全规则，`docs/COMMANDS.md` 是完整参考。接入时把仓库（或指向仓库的链接）放进 Agent 的 skills 目录即可，例如：

```text
~/.dsh/skills/tieba-cli/              # DeepSeek Harness 用户级
<project>/.dsh/skills/tieba-cli/      # DeepSeek Harness 项目级
~/.claude/skills/tieba-cli/           # Claude Code 等其他 Agent
```

更通用的做法是复制整个目录，或创建一个指向本仓库的符号链接；确保 skill 目录里同时有 `SKILL.md` 和 `docs/COMMANDS.md`。Skill 默认调用 PATH 上的 `tieba` 命令，安装后先确认：

```powershell
tieba --help
```

未安装时按上文安装，或把仓库根目录加入 PATH / 使用 `.\tieba.cmd`。

## 命令速览

| 命令 | 作用 | 需要凭据 |
| --- | --- | --- |
| `tieba forum <KW>` | 刷吧：最新 / 热门 / 按回复 | 否 |
| `tieba thread <TARGET>` | 读帖：主楼 + 楼层 + 楼中楼 | 否 |
| `tieba brief <TARGET>` | 帖子紧凑摘要素材 | 否 |
| `tieba digest <KW>` | 一个吧多帖速览（抽样） | 否 |
| `tieba search <Q>` | 吧内 / 全站搜索 | 否 |
| `tieba hot` | 全站热议榜 | 否 |
| `tieba user <TARGET>` | 用户资料 + 近期主题帖 | 否 |
| `tieba comment <TARGET> <TEXT>` | 回复主题帖 | 是 |
| `tieba post <FORUM> <TITLE> <CONTENT>` | 发主题帖 | 是 |
| `tieba like <TARGET>` | 点赞 / 取消点赞 | 是 |
| `tieba delete <TARGET>` | 删自己的主题帖或楼层 | 是 |
| `tieba sign <FORUM>` | 吧签到 | 是 |
| `tieba favorite <TARGET>` | 收藏 / 取消收藏主题帖 | 是 |
| `tieba follow <FORUM>` | 关注 / 取关某个吧 | 是 |
| `tieba auth` | 凭据状态 / 导入 / 解除熔断 | — |

每个子命令都支持 `--help`。完整参数、默认值、输出字段与错误码见 [docs/COMMANDS.md](docs/COMMANDS.md)。

## 安全说明

写命令默认只做预览，不会发出写请求；确认无误后追加 `--confirm`：

```powershell
tieba comment 8651017931 "感谢分享" --confirm
```

其余安全约束：

1. **出站脱敏**：正文里出现 `BDUSS=` / `token=`、已知凭据原文、本机路径、`credentials.json` 时，返回 `OUTBOUND_BLOCKED`，一个字都不发。
2. **本地限频**：评论 10s/次、每小时 30 次；点赞 2s/次；发主题帖 30s/次、每小时 6 次。触发返回 `RATE_LIMITED`。
3. **风控熔断**：撞到 403/412/429、百度安全验证页或风控业务码，写通道自动暂停 30 分钟；期间返回 `RISK_PAUSED`，不要重试。人工处理完验证后可用 `tieba auth resume --confirm` 提前解除。读操作不受影响。
4. **结果不确定**：返回 `RESULT_UNKNOWN` 表示请求可能已经发出但无法确认；不要换通道重发，先人工核对。
5. **只删自己的**：`delete` 会先核对作者 uid，不是本账号内容返回 `NOT_AUTHOR`。
6. **发主题帖不可撤回**：新帖会直接出现在吧首页，先预览，确认用户明确要发再加 `--confirm`。

## 凭据与配置

```powershell
tieba auth status
tieba auth import --bduss "<BDUSS>" --stoken "<STOKEN>"
tieba auth import --tb-token "<TB_TOKEN>"
```

- 默认凭据文件：Windows `%APPDATA%\tieba-cli\credentials.json`，其他系统 `~/.config/tieba-cli/credentials.json`。
- 熔断状态与凭据同目录，文件名 `breaker.json`。
- 用 `TIEBA_CONFIG_DIR` 可整体改配置目录，`TIEBA_CREDENTIALS` / `TIEBA_BREAKER_STATE` 可分别改文件路径。
- 不想落盘时，用环境变量 `TIEBA_TB_TOKEN`、`TIEBA_BDUSS`、`TIEBA_STOKEN`，它们会覆盖文件中的对应字段。
- 凭据输出只显示前 4 位 + 长度；不要把真实凭据写进对话、日志、Issue 或提交。

写通道说明：评论 / 点赞可用 `tb_token`（官方 claw 通道）或 `bduss`；发主题帖、删除、签到、收藏、关注需要 `bduss`。BDUSS 等价于账号登录态，建议使用小号，并遵守吧规与服务条款。

## 输出约定

- 默认输出：Markdown 正文 + 末尾 JSON 代码块。
- `--format md`：只要正文；`--format json`：只要机器块。
- 成功退出码 0；失败退出码 1，且 JSON 中有 `ok: false` 与 `error.code`。
- 常见错误码：`CRED_MISSING`、`OUTBOUND_BLOCKED`、`CONTENT_REJECTED`、`RATE_LIMITED`、`RISK_PAUSED`、`RESULT_UNKNOWN`、`NOT_AUTHOR`、`LOGIN_REQUIRED`。

## 开发与测试

```powershell
pip install -e ".[dev]"
pytest -q
```

测试全部离线，使用 httpx MockTransport / 假 Gateway，不访问真实贴吧，也不需要真实凭据。

## 目录

```text
src/tieba_cli/
  cli.py           15 个子命令与入口
  core.py          运行时、错误边界、命令编排
  config.py        配置目录与环境变量
  creds.py         凭据读写与打码
  guard.py         出站脱敏
  breaker.py       风控熔断
  services/        写操作服务
  gateway/         aiotieba、claw、bduss 等通道
  render*.py       Markdown + JSON 输出
tests/             离线单测
scripts/install.ps1
docs/COMMANDS.md   完整命令参考
SKILL.md           Agent Skill 入口
```

## 已知限制

- 全站搜索匿名通常返回 `LOGIN_REQUIRED`，请改用 `tieba search <Q> --forum <吧名>`。
- 贴吧昵称无法直接查询；`user` 支持用户名、数字 uid 或主页链接，帖子 JSON 里的 `author_id` 就是 uid。
- 发主题帖只有 BDUSS 通道；claw（TB_TOKEN）没有开放发帖接口。
- 写后回读可能受移动页缓存延迟影响；定位不到时返回 `RESULT_UNKNOWN`，不会自动重发。
- 熔断只覆盖写通道，读请求不会自动熔断。
- 本项目是第三方工具，与百度无关。接口可能随官方调整而变化，使用风险自负。
