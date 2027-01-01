# my-skills

个人实用 CLI 工具与 Agent Skills 合集，每个子目录均为独立、可开箱即用的工具或 Skill 整合包。

## 目录结构

```text
my-skills/
├── bili-cli/          # Bilibili CLI 工具与 Agent Skill（39 个接口，支持免安装运行）
├── tieba-cli/         # 百度贴吧 CLI 工具与 Agent Skill（15 个命令，匿名只读 + 安全写闸）
└── README.md
```

## 已收录工具

| 名称 | 说明 | 运行方式 |
|---|---|---|
| [bili-cli](./bili-cli/) | Bilibili 命令行工具与 Agent Skill，覆盖视频、UP主、搜索、动态、收藏夹、私信、互动及写操作审批 | `python bili-cli/scripts/bili.py --help` 或 `pip install -e ./bili-cli` |
| [tieba-cli](./tieba-cli/) | 百度贴吧命令行工具与 Agent Skill，覆盖刷吧、读帖、搜索、热榜、用户及发帖/回复/点赞等安全写操作 | `tieba-cli\tieba.cmd --help` 或 `pip install -e ./tieba-cli` |

## 通用说明

- 每个子目录均自带 `README.md`、`SKILL.md` 及独立依赖声明，可单独复制或安装使用。
- 凭证文件（如 `credential.json`）与本地数据库默认存放在用户配置目录，不会提交到仓库。
