# 维护指南

维护前先看[维护规则](../../AGENTS.md)和[文档规范](documentation.md)。

源码按[目录规则](repository-conventions.md)维护。修改契约或凭据模块时只编辑 packages/contract/ 下的对应文件，再执行 python3 -B scripts/sync_contract.py。Skill 与 Server 各自携带同一份字节，运行时无需共享路径。修改核心同步 VERSION、SKILL.md 和 CHANGELOG.md，新增文件同步打包白名单。Server 和 Site 分别维护版本与变更记录。

项目方在独立目录维护 Profile。项目 Agent 根据目标仓库规范规划 supplement 路径及名称，经授权后再修改绑定。参阅[协作指南](../skill/profile-composition.md)和[交付规则](../profile/contribution.md)。

## Agent 入口

从仓库根目录启动维护任务。所有宿主共用 [AGENTS.md](../../AGENTS.md)。这些入口仅供仓库维护，使用已安装的 Skill 时从 [SKILL.md](../../skills/api-contract-kit/SKILL.md) 开始。

| 加载方式 | 操作 |
| --- | --- |
| 原生读取 | Codex、Cursor 等直接读取仓库根目录的 AGENTS.md。 |
| 文件引用 | Claude Code 和 Gemini CLI 分别通过 CLAUDE.md 和 GEMINI.md 加载规则。两个文件均只含一行 `@AGENTS.md`。 |
| 手动指定 | 未自动加载时，请 Agent 先读取根目录的 AGENTS.md 并确认本次授权范围。Aider 可用 `aider --read AGENTS.md` 启动。 |

首次使用时检查宿主的项目规则或上下文列表。仅当常用宿主默认无法读取 AGENTS.md，且专用文件能实现自动加载时，才增加引用入口。需要修改宿主配置时，在维护指南说明用法。

## 组件入口

| 组件 | 版本来源 | 构建与运行 |
| --- | --- | --- |
| Skill | skills/api-contract-kit/VERSION | 用 scripts/package_skill.py 生成核心 ZIP，按[安装指南](../../skills/api-contract-kit/docs/installation.md)在独立目录核验。 |
| Server | server/registryd/__init__.py | 按[服务说明](../../server/README.md)初始化卷，导入核心并启动注册表。 |
| Site | site/package.json | 按[站点说明](../../site/README.md)安装锁定依赖、构建并连接只读上游。 |

## 选择检查或写入

在仓库根按[维护规则](../../AGENTS.md)确认授权。以下命令用于检查，运行前确认所在环境。

| 目的 | 命令 | 范围 |
| --- | --- | --- |
| 核对服务入口 | `python3 -B scripts/verify_origin.py --help` | 见[部署与源站核验](../delivery/deployment.md)。显式指定入口与独立可信材料，仅发送读取请求。 |
| 核对契约副本 | `python3 -B scripts/sync_contract.py --check` | 比对两份副本与唯一源码，发现差异时退出。 |
| 核对文档 | `python3 -B scripts/check_docs.py` | 检查目录、索引、相对链接、章节锚点、版本和现有发行记录。 |
| 核对公开候选内容 | `python3 -B scripts/export_public.py --check` | 在受限维护库检查允许导出的文件和内容。 |
| 核对公开检出目录 | `python3 -B scripts/export_public.py --tracked` | 在干净的公开 Git 检出目录比对 Git 索引文件清单，拒绝已暂存、未暂存和未跟踪的变更。忽略项不在检查范围内。 |

## 实施和交付

- 修改共享契约后执行 `python3 -B scripts/sync_contract.py`，再用 --check 核对。默认执行会写入两份副本。
- 按[本地验收](acceptance.md)选择模块及联调范围。完整验收会构建站点、生成临时核心包并启动本机测试服务。
- `python3 -B scripts/package_skill.py --candidate` 在 dist/ 生成按内容区分的预览目录。核对摘要、清单及包内链接后，才按发行流程生成不可变版本。
- `python3 -B scripts/export_public.py` 生成独立源码目录及旁置摘要。每次公开交付前核对当前源码与候选，复制到临时目录验收。候选本身也包含 AGENTS.md。逐项验证旁置摘要，并核对文件集合及当前源码字节。无 Git 元数据的候选目录使用 --check，独立公开 Git 检出目录另用 --tracked。
- 有历史的静态站点使用 --previous-release 和 --previous-zip。受限维护库核实记录和候选快照后，可用 `python3 -B scripts/check_docs.py --site "$SITE" --sync` 刷新交接示例。该命令会写入示例，须复核差异。只检查快照时省略 --sync。

构建、提交、上传和宿主安装分别授权。历史和清理规则见[发布与恢复](../delivery/release-lifecycle.md)。
