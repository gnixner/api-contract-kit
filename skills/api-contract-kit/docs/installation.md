# 安装与迁移

1. 先只读确认宿主实际发现目录和已有安装。联网前确认授权和可信清单地址，报告版本、下载地址和安装位置。经用户确认后下载，用独立可信渠道提供的 SHA-256 核验核心 ZIP。缺少摘要或不符时停止。已持有可信离线包时直接核验。验证通过后在空目录解压，确认顶层 api-contract-kit 下有 SKILL.md、VERSION、manifest.json。放入获准目录并按宿主要求重载。已经存在时不要覆盖。无原生支持时直接读取 SKILL.md 及本次所需引用。
2. 在安装目录用 Python 3.9+ 执行 python3 scripts/manage.py doctor 和 status。没有 Python 时可纯 Markdown 使用，不能声称运行了管理检查。通用模式不依赖任何项目包。
3. 用户授权后使用 configure --registry URL 指定可信清单，再用 list --remote 和 install NAME --version VERSION 安装独立配置。或 import ZIP --sha256 HEX 离线导入。用 resolve-set --project ROOT --plan 查看候选，按任务使用 --primary 或 --peer 选择。单配置旧绑定可继续用 resolve --project ROOT --profile NAME 核对。管理命令均以 python3 scripts/manage.py 开头。同一注册表换机导致地址变化时，按[同一注册表换址](../references/management.md#同一注册表换址)核验后迁移。默认不自动检查。精确绑定可选。
4. 旧 api-contract-docs 目录及其清单独立保留。迁移时在新目录校验核心，从可信独立包导入仍需使用的配置和锁定版本，重新设置清单和检查策略。旧 1.0.x 无元数据配置需先审查并按新模板制作。不要合并目录。确认项目解析和输出后再决定是否停用旧版。
5. 同名核心升级、恢复及无脚本操作见 [管理说明](../references/management.md)。不要把维护源码直接作为安装包。

同一 ID 在一个安装中只能来自一个清单或离线导入。切换注册表后，异源版本仍可离线核对。跨站点同名配置请使用独立安装目录。
