# 命令参考

本文是 [SKILL.md](../SKILL.md) 的按需参考：日常操作只看 `SKILL.md` 即可，需要完整参数、默认值、上限或示例时再读这里。

## 通用约定

- 入口：安装后使用 `tieba`；未安装时在仓库根目录使用 `.\tieba.cmd`。
- 每个子命令都支持 `--help`（或 `-h`）。
- `TARGET`：数字 tid、`https://tieba.baidu.com/p/<tid>`、`tieba.baidu.com/p/<tid>` 或 `/p/<tid>`。
- 输出默认是 Markdown + 末尾 JSON 代码块；`--format md` 只要正文，`--format json` 只要机器块。
- 成功退出码 0，失败退出码 1。失败 JSON 形如：
  ```json
  {"ok": false, "command": "comment", "error": {"code": "CRED_MISSING", "message": "...", "retryable": false}}
  ```
- 写命令默认只返回预览；真正发送必须加 `--confirm`。
- 默认配置目录：Windows `%APPDATA%\tieba-cli`，其他系统 `~/.config/tieba-cli`。

## 读命令（7 个）

### `tieba forum <KW>`

刷吧：吧资料 + 主题帖列表。匿名可用。

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `KW` | — | 吧名（必填） |
| `--sort` | `latest` | `latest` 最新 / `hot` 热门 / `reply` 按回复 |
| `--page` | `1` | 页码 |
| `--limit` | `20` | 每页条数，最多 50 |
| `--format` | `both` | `both` / `md` / `json` |

```powershell
tieba forum 原神 --sort hot --limit 10 --format md
tieba forum python --sort reply --page 2 --format json
```

说明：`hot` 排序由接口固定返回至多 30 条，不支持翻页；`has_more` 会为 false。

### `tieba thread <TARGET>`

读帖：主楼 + 楼层 + 每层前 N 条楼中楼。匿名可用。

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `TARGET` | — | tid 或帖子链接（必填） |
| `--page` | `1` | 起始页 |
| `--pages` | `1` | 一次连读几页，上限 10 |
| `--floors` | `20` | 每页楼层数，上限 30 |
| `--comments` | `3` | 每层楼中楼条数，上限 10；0 表示不取 |
| `--dedupe` | `auto` | 水楼折叠：`auto` 自动 / `off` 不折叠 / `all` 更激进 |
| `--format` | `both` | `both` / `md` / `json` |

```powershell
tieba thread 8651017931 --format md
tieba thread https://tieba.baidu.com/p/8651017931 --page 2 --pages 3 --floors 30 --format md
tieba thread 8651017931 --dedupe off --format json
```

说明：请求多页时命令会合并成一次结果；提前停下会在 `stopped_reason` / 正文中说明。折叠的楼层不会消失，JSON 的 `runs` 记录区间、条数和摘要。

### `tieba brief <TARGET>`

帖子紧凑摘要素材，适合直接交给模型总结。匿名可用。

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `TARGET` | — | tid 或帖子链接（必填） |
| `--max-chars` | `4000` | 输出字符预算，范围 600–20000 |
| `--pages` | `1` | 一次连读几页，上限 10 |
| `--sort` | `hot` | 取样排序：`hot` 按赞 / `new` 按楼层最新 / `both` 两者都取 |
| `--format` | `both` | `both` / `md` / `json` |

```powershell
tieba brief 8651017931 --format md
tieba brief 8651017931 --pages 2 --max-chars 3000 --sort new --format md
```

说明：任何截断都会显式标注 `truncated` 或正文中的截断标记。

### `tieba digest <KW>`

一个吧速览：读取该吧多个主题帖并各给一段摘要。匿名可用。

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `KW` | — | 吧名（必填） |
| `--threads` | `10` | 读取的主题帖数，最多 30 |
| `--samples` | `3` | 每帖抽样页数，最多 10 |
| `--max-chars` | `8000` | 摘要总预算 |
| `--format` | `both` | `both` / `md` / `json` |

```powershell
tieba digest python --threads 5 --format md
tieba digest 原神 --threads 10 --samples 3 --max-chars 6000
```

说明：**抽样不承诺读完**。每帖读第 1 页、最后一页与中间等距页，实际覆盖页数写在结果里。要看某帖全文用 `tieba thread`。

### `tieba search <Q>`

吧内 / 全站搜索。匿名可用，但全站搜索通常需要登录。

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `Q` | — | 搜索词（必填） |
| `--forum` | 无 | 限定吧名；不传则全站搜索 |
| `--page` | `1` | 页码 |
| `--limit` | `20` | 每页条数，最多 50 |
| `--format` | `both` | `both` / `md` / `json` |

```powershell
tieba search asyncio --forum python --format md
tieba search asyncio --forum python --page 2 --limit 10
```

说明：全站搜索匿名返回空列表会报 `LOGIN_REQUIRED`，此时改用 `--forum`；网络失败时也可能自动降级为吧内搜索，并在结果里标注 `degraded_from`。

### `tieba hot`

全站热议榜。匿名可用。

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--limit` | `20` | 条数，最多 30 |
| `--format` | `both` | `both` / `md` / `json` |

```powershell
tieba hot --limit 10 --format md
```

### `tieba user <TARGET>`

用户资料 + 近期主题帖。匿名可用。

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `TARGET` | — | 用户名、数字 uid 或 `/home/main?un=...` 主页链接（必填） |
| `--limit` | `10` | 近期主题帖条数，最多 30 |
| `--format` | `both` | `both` / `md` / `json` |

```powershell
tieba user 123456789 --limit 5 --format md
tieba user some_username --format json
```

说明：贴吧昵称无法直接查询；帖子 JSON 里的 `author_id` 就是 uid，也可以直接传主页链接。

## 写命令（7 个）

以下命令都遵循：**不加 `--confirm` 只返回预览，不发出请求。** 预览里会显示目标、内容、将使用的通道和限频余量。

### `tieba comment <TARGET> <TEXT>`

回复主题帖。

| 参数 | 说明 |
| --- | --- |
| `TARGET` | tid 或帖子链接（必填） |
| `TEXT` | 评论正文（必填）；≤1000 字符，不允许 Markdown |
| `--confirm` | 确认真发；不加只预览 |

```powershell
tieba comment 8651017931 "感谢分享"
tieba comment 8651017931 "感谢分享" --confirm
```

需要 `tb_token`（claw 通道）或 `bduss`；预览里会显示将使用的通道。内容会先过出站脱敏与本地限频。

### `tieba post <FORUM> <TITLE> <CONTENT>`

发主题帖。新帖会直接出现在吧首页，不可撤回。

| 参数 | 说明 |
| --- | --- |
| `FORUM` | 吧名（必填） |
| `TITLE` | 标题（必填）；≤60 字符，不允许 Markdown |
| `CONTENT` | 正文（必填）；≤2000 字符，不允许 Markdown |
| `--confirm` | 确认真发；不加只预览 |

```powershell
tieba post python "标题" "正文"
tieba post python "标题" "正文" --confirm
```

只有 `bduss` 通道。正式发送前先预览，确认用户明确要发；遇到 `RESULT_UNKNOWN` 不要重发。

### `tieba like <TARGET>`

主题帖点赞 / 取消点赞。

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `TARGET` | — | tid 或帖子链接（必填） |
| `--op` | `like` | `like` 点赞 / `unlike` 取消 |
| `--confirm` | — | 确认真发；不加只预览 |

```powershell
tieba like 8651017931 --op like
tieba like 8651017931 --op like --confirm
```

可用 `tb_token` 或 `bduss`。

### `tieba delete <TARGET>`

删除自己发的主题帖或楼层。

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `TARGET` | — | tid 或帖子链接（必填） |
| `--kind` | `thread` | `thread` 删整帖 / `post` 删楼层 |
| `--pid` | `0` | `kind=post` 时必须给的楼层 id |
| `--confirm` | — | 确认真删；不加只预览 |

```powershell
tieba delete 8651017931 --kind thread
tieba delete 8651017931 --kind post --pid 154214037417 --confirm
```

只允许删本账号发的内容；对不上作者返回 `NOT_AUTHOR`。楼层删除目前只支持帖子第 1 页内的楼层。删完会回读确认。

### `tieba sign <FORUM>`

吧签到，一天一次；重复签到不算失败。

| 参数 | 说明 |
| --- | --- |
| `FORUM` | 吧名（必填） |
| `--confirm` | 确认签到；不加只预览 |

```powershell
tieba sign python
tieba sign python --confirm
```

需要 `bduss`。

### `tieba favorite <TARGET>`

收藏 / 取消收藏主题帖（收藏主楼）。

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `TARGET` | — | tid 或帖子链接（必填） |
| `--op` | `collect` | `collect` 收藏 / `uncollect` 取消收藏 |
| `--confirm` | — | 确认执行；不加只预览 |

```powershell
tieba favorite 8651017931 --op collect
tieba favorite 8651017931 --op uncollect --confirm
```

需要 `bduss`。贴吧没有可读的收藏状态接口，结果以服务端回执为准。

### `tieba follow <FORUM>`

关注 / 取关某个吧。

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `FORUM` | — | 吧名（必填） |
| `--op` | `follow` | `follow` 关注 / `unfollow` 取关 |
| `--confirm` | — | 确认执行；不加只预览 |

```powershell
tieba follow python --op follow
tieba follow python --op unfollow --confirm
```

需要 `bduss`；命令会回读关注列表核对状态。

## 凭据与熔断：`tieba auth`

不启动读通道，直接管理凭据和风控状态。

```powershell
tieba auth                                  # 等价于 auth status
tieba auth status
tieba auth --action status                  # 另一种写法
tieba auth import --tb-token "<TB_TOKEN>"
tieba auth import --bduss "<BDUSS>" [--stoken "<STOKEN>"]
tieba auth resume --confirm                 # 人工处理完验证后解除熔断
```

| 参数 | 说明 |
| --- | --- |
| `ACTION` | 可选位置参数：`status`（默认）/ `import` / `resume` |
| `--action` | 与位置参数等价，二选一 |
| `--tb-token` | 导入 TB_TOKEN（claw 写通道） |
| `--bduss` | 导入 BDUSS（任意吧写通道） |
| `--stoken` | 可选，随 bduss 一起保存 |
| `--confirm` | `resume` 时确认解除熔断 |

- `status`：报告 claw / bduss / 只读通道、凭据打码摘要和熔断状态。
- `import`：至少给 `--tb-token` 或 `--bduss`，可附带 `--stoken`；原子写入，返回只显示前 4 位 + 长度。
- `resume`：熔断中且人工已在浏览器里处理完百度验证，才加 `--confirm` 提前解除；未熔断时只返回当前状态。
- 命令行参数可能留在 shell 历史里，优先用环境变量或直接编辑凭据文件。

默认路径：

- Windows：`%APPDATA%\tieba-cli\credentials.json`
- macOS / Linux：`~/.config/tieba-cli/credentials.json`
- 熔断状态：同目录 `breaker.json`

环境变量：

| 变量 | 作用 |
| --- | --- |
| `TIEBA_CONFIG_DIR` | 配置目录（同时影响凭据与熔断文件） |
| `TIEBA_CREDENTIALS` | 凭据文件路径 |
| `TIEBA_BREAKER_STATE` | 熔断状态文件路径 |
| `TIEBA_TB_TOKEN` / `TIEBA_BDUSS` / `TIEBA_STOKEN` | 覆盖凭据文件中的对应字段，不落盘 |
| `TIEBA_BREAKER_MINUTES` | 熔断时长（分钟），默认 30 |
| `TIEBA_APP_SCHEME` | 匿名 App 接口协议，`http`（默认）/ `https` |
| `TIEBA_IP_FAMILY` | `auto`（默认）/ `ipv4` |
| `TIEBA_HTTP_TIMEOUT` / `TIEBA_HOT_TIMEOUT` | 请求超时秒数 |
| `TIEBA_RETRY` / `TIEBA_FORUM_CACHE_TTL` | 重试次数 / 吧资料缓存秒数 |

## 写操作内部顺序

1. 解析目标与参数，校验内容和长度。
2. 检查凭据并选择通道（预览也需要知道通道）。
3. 出站脱敏检查（评论 / 主题帖的正文与标题）。
4. 未加 `--confirm`：返回预览。
5. 加 `--confirm`：熔断检查 → 本地限频 → 内容幂等检查 → 发送 → 回读核对（需要时）。
6. 返回结果；不确定时返回 `RESULT_UNKNOWN`，绝不换通道重发。

## 错误码

| 错误码 | 含义 / 处理 |
| --- | --- |
| `CRED_MISSING` | 缺写通道凭据；先 `tieba auth status` / `import` |
| `CHANNEL_UNAVAILABLE` | 该操作没有当前可用通道（如发帖缺 bduss） |
| `OUTBOUND_BLOCKED` | 待发内容含凭据 / 本机路径；改内容，不要绕过 |
| `CONTENT_REJECTED` | 空内容 / 超长 / 含 Markdown |
| `RATE_LIMITED` | 等 `retry_after` 秒再试 |
| `RISK_PAUSED` | 风控熔断中；不要重试，等或人工验证后 `tieba auth resume --confirm` |
| `RESULT_UNKNOWN` | 可能已发出但无法确认；先核对，不要重发 |
| `NOT_AUTHOR` | 删除目标不是本账号内容 |
| `LOGIN_REQUIRED` | 全站搜索匿名不可用，改用 `search --forum` |
| `INVALID_TARGET` / `INVALID_ARGUMENT` | 目标或参数不合法 |
| `THREAD_UNAVAILABLE` / `USER_NOT_FOUND` / `FORUM_NOT_FOUND` | 目标不存在或不可读 |
| `NETWORK_ERROR` / `NETWORK_TIMEOUT` | 网络失败，可稍后重试 |
| `HOT_UNAVAILABLE` | 热榜接口暂不可用 |
| `INTERNAL_ERROR` | 未预期错误；details 里有异常摘要 |
