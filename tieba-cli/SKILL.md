---
name: tieba-cli
description: 通过 tieba 命令刷百度贴吧、读帖/搜索/热榜/查用户，以及发帖、评论、点赞、删除、签到、收藏、关注。适用于任何要查看或操作百度贴吧内容的任务。写操作默认只返回预览，必须显式加 --confirm 才真正发送；auth 管理凭据与风控熔断恢复。
---

# 百度贴吧 CLI（tieba）

用 `tieba` 读取和操作百度贴吧。匿名即可读；写操作需要凭据，且默认只返回预览。

**完整参数表、全部示例与错误码见 [docs/COMMANDS.md](docs/COMMANDS.md)（按需读取）。** 本文只保留触发条件、高频命令与安全规则。

## 何时使用

- 要查某个吧最近在聊什么、读某个帖子、搜索贴吧内容、看热榜或用户资料。
- 用户明确要求发主题帖、评论、点赞、删除、签到、收藏或关注。
- 需要检查凭据状态或解除风控熔断。

前提：`tieba` 已在 PATH 上（`tieba --help` 可用）；未安装时在仓库根目录用 `.\tieba.cmd` 代替。

## 高频命令

```powershell
# 读：匿名可用
tieba forum python --sort latest --limit 10 --format md
tieba thread 8651017931 --pages 2 --format md
tieba brief 8651017931 --format md
tieba digest python --threads 5 --format md
tieba search asyncio --forum python --format md
tieba hot --limit 10
tieba user 123456789 --limit 5 --format md

# 写：先预览，用户同意后加 --confirm
tieba comment 8651017931 "感谢分享"
tieba comment 8651017931 "感谢分享" --confirm
tieba post python "标题" "正文"
tieba like 8651017931 --op like
tieba delete 8651017931 --kind thread
tieba sign python
tieba favorite 8651017931 --op collect
tieba follow python --op follow

# 凭据与熔断
tieba auth status
tieba auth import --bduss "<BDUSS>"
tieba auth resume --confirm
```

- `TARGET` 可传数字 tid 或 `https://tieba.baidu.com/p/<tid>` 链接。
- 每个子命令都有 `--help`；默认值、上限和完整参数见 `docs/COMMANDS.md`。
- 输出默认是 **Markdown + 末尾 JSON 代码块**；只读内容用 `--format md` 省 token，只要机器数据用 `--format json`。
- 失败时同样有 JSON 和退出码 1；成功退出码 0。

## 安全闸（必须先读）

1. **写操作默认预览**：`comment` / `post` / `like` / `delete` / `sign` / `favorite` / `follow` 不加 `--confirm` 时只返回目标、内容、通道和限频余量，**不会发出写请求**。先预览，确认内容无误，再决定是否确认；未经用户明确同意不要自行加 `--confirm`。
2. **需要凭据**：缺凭据返回 `CRED_MISSING`。评论 / 点赞可用 `tb_token`（claw）或 `bduss`；发主题帖 / 删除 / 签到 / 收藏 / 关注需要 `bduss`。先用 `tieba auth status` 检查。
3. **出站脱敏**：评论 / 主题帖发出前会检查凭据原文、`token=`、`BDUSS=`、本机路径等；命中返回 `OUTBOUND_BLOCKED`，**一个字都不发**。不要绕过或静默改写，让用户删掉敏感片段。
4. **内容校验**：评论 ≤1000 字符；主题帖标题 ≤60、正文 ≤2000；均禁止 Markdown。空内容返回 `CONTENT_REJECTED`。
5. **本地限频**：评论 10s/次、每小时 30 次；点赞 2s/次；发主题帖 30s/次、每小时 6 次。返回 `RATE_LIMITED` 时等 `retry_after`。
6. **风控熔断**：撞到 403/412/429、安全验证页或风控业务码会自动熔断 30 分钟，期间所有写操作直接 `RISK_PAUSED`。**不要重试**——重试会刷新熔断。人工在浏览器里处理完验证后，才可用 `tieba auth resume --confirm` 提前解除；读操作不受熔断限制。
7. **结果不确定**：`RESULT_UNKNOWN` 表示请求可能已发出但没拿到新 id，且回读未定位到。**绝不换通道重发**；先让用户核对帖子是否已经出现。
8. **删除只删自己的**：`delete` 会先核对作者 uid，不是本账号内容返回 `NOT_AUTHOR`；楼层删除目前只支持首页楼层。删完会回读确认。
9. **发主题帖不可撤回**：会直接挂在吧首页，风险最高。先预览，确认用户明确要发，再 `--confirm`；遇到 `RESULT_UNKNOWN` 同样不要重发。

## 常见错误码

| 错误码 | 含义 / 处理 |
| --- | --- |
| `CRED_MISSING` | 缺写通道凭据；先 `tieba auth status` / `import` |
| `CHANNEL_UNAVAILABLE` | 该操作没有当前可用通道（如发帖缺 bduss） |
| `OUTBOUND_BLOCKED` | 待发内容含凭据 / 本机路径；改内容，不要绕过 |
| `CONTENT_REJECTED` | 空内容 / 超长 / 含 Markdown |
| `RATE_LIMITED` | 等 `retry_after` 秒再试 |
| `RISK_PAUSED` | 风控熔断中；不要重试，等或人工验证后 `auth resume --confirm` |
| `RESULT_UNKNOWN` | 可能已发出但无法确认；先核对，不要重发 |
| `NOT_AUTHOR` | 删除目标不是本账号内容 |
| `LOGIN_REQUIRED` | 全站搜索匿名不可用，改用 `search --forum` |
| `NETWORK_ERROR` / `NETWORK_TIMEOUT` | 网络失败，可稍后重试 |

## 凭据

- 默认位置：Windows `%APPDATA%\tieba-cli\credentials.json`，其他系统 `~/.config/tieba-cli/credentials.json`。
- 环境变量 `TIEBA_CONFIG_DIR` 改配置目录；`TIEBA_CREDENTIALS` 改凭据路径；`TIEBA_TB_TOKEN` / `TIEBA_BDUSS` / `TIEBA_STOKEN` 覆盖文件中的字段。
- 不要把真实凭据写进对话、日志或提交；`import` 的命令行参数可能留在 shell 历史里，优先用环境变量或直接编辑凭据文件。
- 详细凭据说明与完整命令参考见 [docs/COMMANDS.md](docs/COMMANDS.md)。
