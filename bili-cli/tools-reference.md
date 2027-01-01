# bili-cli 工具参考（39 个）

> 来源：`src/bili_cli/contract/tools.py`（bili-cli 1.2.0）。按需查阅，不需要整表常驻上下文。
> 调用：`bili tool <name> --args '<json>'`；独立 Skill 包用法为 `python <skill_dir>/scripts/bili.py tool <name> --args '<json>'`。参数名后的 `*` 表示必填；`=` 后为默认值；括号内为取值范围。

约定：

- 所有 ID（`bvid`、`uid`、`rpid`、`dyn_id`、`media_id`）都传字符串；`rpid`、`dyn_id` 不要转成数字。
- `detail`：`brief`（默认）/ `standard` / `full`；档位越高返回越多。
- `page`：默认 1。
- 写工具共同参数：`confirm`（默认 false）、`defer_to_approval`（默认 false）；除 `unlike`、`unfollow`、`comment_delete`、`dynamic_delete` 外另有 `reason`（最多 500 字）。默认只预览，`confirm=true` 才写，`defer_to_approval=true` 入审批队列（与 `confirm` 同时给出时以入队为准）。

## 读取工具（24 个）

| 工具 | 一句话说明 | 核心参数 |
|---|---|---|
| `video_info` | 视频元信息：标题、UP 主、时长、播放/点赞/投币/收藏、发布时间、简介、分P 列表。 | `bvid*`, `page=1`, `detail=brief` |
| `video_subtitle` | 读视频字幕（需登录）；默认前 1200 字与总段数，`detail=full` 给全文。 | `bvid*`, `page=1`, `lang`（如 `zh-Hans`/`ai-zh`/`en`）, `max_chars=0`（0–50000）, `detail` |
| `video_danmaku` | 弹幕反应：按 `bucket` 秒分桶给 top 热区与代表弹幕；`detail=full` 给原始条目。 | `bvid*`, `page=1`, `bucket=30`（5–300）, `top=5`（1–20）, `max_items`, `detail` |
| `video_comments` | 读视频评论（热评/最新）；昵称与 mid 已打码，正文默认截断 160 字。 | `bvid*`, `page=1`（1–1000）, `sort=hot`（hot/time）, `max_items=6`（1–100）, `detail` |
| `video_related` | 相关推荐视频（瘦字段：bvid/标题/UP/播放/时长）。 | `bvid*`, `max_items=10`（1–50） |
| `video_ai` | B 站站内 AI 总结（摘要 + 大纲）；没有或未登录时返回明确错误。 | `bvid*`, `page=1` |
| `video_frames` | 封面与故事板 sprite：sprite 图 URL、格子布局、帧数；`detail=full` 给每帧秒数（勿默认下载 sprite，单张约 540KB）。 | `bvid*`, `page=1`, `detail=brief` |
| `video_chapters` | 视频章节/时间轴（UP 主段落标记）；没有章节时返回空列表并给分P 作为替代。 | `bvid*`, `page=1`, `detail=brief` |
| `comment_thread` | 读一条根评论下的楼中楼整树（最多 5 页 / 100 条）；`rpid` 必须是根评论。 | `bvid*`, `rpid*`, `page=1`, `max_items`（默认随 detail：6/20/100，上限 100）, `detail=brief` |
| `video_brief` | 一次看懂视频：元信息 + 字幕要点（或 AI 总结）+ 弹幕热区 + 热评，约 1K token。 | `bvid*`, `page=1`, `detail=brief` |
| `video_debrief` | 只看观众反应：弹幕 30s 热区 + 词频、评论热词与争议候选，不给字幕。 | `bvid*`, `page=1`, `detail=brief` |
| `user_profile` | 读 UP 主资料：昵称、等级、签名、粉丝/关注数、认证。 | `uid*` |
| `user_videos` | 读 UP 主投稿列表，可按发布时间或播放量排序。 | `uid*`, `page=1`, `order=pubdate`（pubdate/click）, `max_items=10`（1–50） |
| `search_video` | 搜索视频；候选只给 bvid/标题/UP/播放/时长。 | `keyword*`, `page=1`, `order=totalrank`（totalrank/click/pubdate/dm）, `max_items=10`（1–50） |
| `hot` | B 站当前热门视频列表。 | `max_items=20`（1–50） |
| `rank` | 全站排行榜。 | `day=3`（3 或 7）, `max_items=20`（1–50） |
| `mine_favorites` | 读我的收藏夹列表（需登录）。 | `max_items=20`（1–50） |
| `mine_favorite_items` | 读某个收藏夹里的视频（需登录）。 | `media_id*`, `page=1`, `max_items=20`（1–50） |
| `mine_history` | 读我的观看历史（需登录）。 | `page=1`（1–1000）, `max_items=20`（1–50） |
| `op_status` | 按幂等键查一条写操作的审计状态（发没发过、成功/失败/不确定）。 | `idem_key*` |
| `favorite_folders` | 我的收藏夹列表；带 `bvid` 时返回每个收藏夹的 `fav_state`（1=已收藏）。 | `bvid`, `max_items=20`（1–50） |
| `dm_sessions` | 私信会话列表（1 私聊 / 2 应援团 / 3 通知 / 4 全部），返回 talker_uid、最后一条、未读数。 | `session_type=4`（1–4）, `max_items=20`（1–50） |
| `dm_messages` | 与某个用户的最近私信（时间升序，最多 50 条，需登录）。 | `uid*`, `max_items=20`（1–50） |
| `auth_status` | 查看登录态：是否已登录、mid 与昵称。 | 无参数 |

## 写入工具（15 个）

> 共同参数 `confirm` / `defer_to_approval` /（多数有）`reason` 见上方约定。写后回读核验，结果进审计；`uncertain` 时先用 `op_status` 按 `idem_key` 查状态再重试。

| 工具 | 一句话说明 | 核心参数 |
|---|---|---|
| `like` | 给视频点赞。 | `bvid*` |
| `unlike` | 取消点赞。 | `bvid*` |
| `follow` | 关注一个 UP 主。 | `uid*` |
| `unfollow` | 取关一个 UP 主。 | `uid*` |
| `coin` | 给视频投币（1 或 2 枚，可选顺带点赞）。 | `bvid*`, `num=1`（1 或 2）, `like=false` |
| `triple` | 一键三连（点赞 + 投币 + 收藏）。 | `bvid*` |
| `comment_add` | 发评论；带 `root`/`parent` 就是楼中楼回复。 | `bvid*`, `text*`（≤1000 字）, `root`, `parent` |
| `comment_delete` | 删自己的评论。 | `bvid*`, `rpid*` |
| `dynamic_delete` | 删自己的动态。 | `dyn_id*` |
| `favorite_add` | 把视频收藏到指定收藏夹（不传 `media_id` 用第一个收藏夹）。 | `bvid*`, `media_id` |
| `favorite_remove` | 取消收藏；不传 `media_id` 时从所有已收藏的收藏夹移除。 | `bvid*`, `media_id` |
| `favorite_folder_create` | 新建收藏夹。 | `title*`（1–40 字）, `intro`（≤200 字）, `private=false` |
| `favorite_folder_delete` | 删除收藏夹（夹内视频一并删除，不可恢复）。 | `media_id*` |
| `favorite_move` | 把视频从一个收藏夹移到另一个（不传 `from_media_id` 时取第一个已收藏的其他夹）。 | `bvid*`, `to_media_id*`, `from_media_id` |
| `dm_send` | 给某个用户发私信。 | `uid*`, `text*`（1–1000 字） |

---

共 39 个工具 = 24 读 + 15 写，与 `tools.py` 的 `TOOLS` 注册表一致。
