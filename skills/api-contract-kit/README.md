# api-contract-kit · 接口契约工具箱

前端可以把页面、业务规则和 Mock 整理成接口需求。服务端可以根据实现生成调用方能直接使用的中文契约。双方通过稳定的需求编号对照差异，无需共享同一个代码仓库。

## 第一次使用

1. 先只读确认宿主的 Skill 目录和已有安装。获准联网后查询候选版本，确认下载与安装，再用独立可信渠道提供的 SHA-256 核对核心 ZIP。验证通过后将解压目录放入已确认的位置，按宿主要求重载。已有安装先备份，详见 [安装与迁移](docs/installation.md)。
2. 打开目标项目，发送下面的提示。如果 Agent 无法发现 Skill，直接指定 [SKILL.md](SKILL.md) 的完整路径，要求它按需读取相对引用。
3. 主 Profile 和协作 Profile 均可选。可以只使用其他项目的配置，或直接使用通用模式。查看[组合示例](docs/usage.md)。

> 使用 api-contract-kit。只读查看我指定模块的协议、入口和代码，告诉我可以确认哪些接口、还缺哪些材料。先在对话里返回 Markdown，不修改文件。

## 选择任务

| 想完成的工作 | 提供什么 | 期待的结果 |
|---|---|---|
| 前端提出需求 | 页面、业务方案、调用与 Mock | 带编号的需求、公共依赖、待决问题 |
| 服务端评估与交付 | 协议、注册表、处理逻辑、授权和测试 | 覆盖表、字段说明、异常恢复、脱敏示例 |
| 前端接入与复核 | 正式契约、实际消费代码 | 接入顺序、风险位置和验收步骤 |
| 双方处理变更 | 新旧基线、原文档和调用点 | 兼容方向、影响范围、迁移和回退条件 |

**服务端生成文档**

> 使用 api-contract-kit，为当前模块按实际路由、协议和实现生成中文接口文档。区分仅声明、已有实现和已验证行为。写清鉴权、字段可选性、零与缺失、单位、错误码和可重试条件。若有需求附件，按原编号列差异。缺少证据时标注待确认。只在对话中输出。

**前端提取需求**

> 使用 api-contract-kit，从当前模块的用户操作追踪到服务与数据源。提取接口需求、权限范围和验收样例。标明模拟行为，允许服务端自行拆并接口。保留已有需求编号。

**联调前检查**

> 使用 api-contract-kit，对照正式契约逐项核查前端请求、响应映射和错误恢复。按严重程度列证据、影响及复验步骤。只读，不发送业务请求。

## 项目配置与更新

Profile 是独立的项目规则包。配置安装只改变本机可用版本，项目可按名称及精确版本选择。多项目按调用逐条核对。已选配置缺失时，先标明受影响的部分。

管理命令使用 Python 3.9+ 标准库。在已解压的核心包根目录执行，确认同级存在 manifest.json。源码工作区仅用于构建与制作配置，不能直接运行安装管理命令。将占位符换为实际值。没有 Python 时可以按 [配置规范](references/profile-spec.md) 读取可信的已解压配置，不能执行自动安装或完整性检查。

```sh
python3 scripts/manage.py doctor
python3 scripts/manage.py status
python3 scripts/manage.py configure --registry "<配置维护者提供的HTTPS清单地址>"
python3 scripts/manage.py list --remote
python3 scripts/manage.py install "<配置标识>" --version "<版本>"
python3 scripts/manage.py resolve-set --project "<项目根目录>" --plan
python3 scripts/manage.py resolve-set --project "<项目根目录>" --primary "<主配置标识>" --peer "<协作配置标识>"
python3 scripts/manage.py check --project "<项目根目录>"
```

默认不联网。旧配置若已归档，check 会列出替代名称。先独立安装并核对新配置，确认后再改项目绑定。手动检查只提示版本。离线导入使用 import ZIP --sha256 HEX。调整活动版本前确认项目锁定和本地修改。核心升级需明确授权并保留备份。详见 [管理与回滚](references/management.md)。

## 创建自己的 Profile

同一注册表换机后，按[换址步骤](references/management.md#同一注册表换址)核对已安装版本和新地址。

发布和维护配置请读[作者指南](references/author.md)。同一凭据目录按服务端 siteId 绑定一个账号，按项目授权维护权限。作者操作使用独立的 author.py，按操作指定可信注册表和授权范围。

在 PROFILE.md 开头用「特性」概括项目的接口核查任务。格式见[配置规范](references/profile-spec.md)。

> 使用 api-contract-kit 只读分析当前项目，分别整理共享协议、调用方与提供方约束。附证据、例外和待确认项。等我确认后再创建、验证和打包，不自动激活或发布。

参阅 [维护者指南](references/builder.md)、[更多 Prompt](docs/prompts.md) 和 [修订记录](CHANGELOG.md)。默认只审查或返回 Markdown，写入仅限用户授权的文档。不会代替真实联调。

项目方独立维护 Profile。发布前核对公开授权与脱敏，按[作者指南](references/author.md)确认目标、版本和摘要。不同站点同名 ID 分开安装。
