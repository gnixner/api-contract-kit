# 目录结构与命名规范

本规范约束 api-contract-kit 仓库的新增文件、目录和路径变更。AGENTS.md 是执行入口，本文件维护具体归属与命名。已公开的协议文件和发行包按兼容规则处理，不能仅为统一名称改写历史。

## 目录职责

下图包含受限维护库的历史资料。公开源码候选排除 profiles/、config/、docs/examples/、docs/archive/、受限历史记录、releases/、运行数据和构建产物。项目方在独立目录维护 Profile。

```text
api-contract-kit/
  AGENTS.md
  CLAUDE.md              Claude Code 引用
  GEMINI.md              Gemini CLI 引用
  README.md
  LICENSE
  CONTRIBUTING.md
  SECURITY.md
  skills/
    api-contract-kit/
      SKILL.md
      README.md
      VERSION
      CHANGELOG.md
      assets/
      references/
      docs/
      scripts/
  packages/contract/       共享契约源码
  profiles/                仅限受限工作区的历史源
    <profile-id>/
      profile.json
      PROFILE.md
      CHANGELOG.md
      contract-conventions.md
      consumer.md
      provider.md
      evidence.md
      maintenance.md
      <optional-topic>.md
  config/
  scripts/
    acceptance.py
    export_public.py
    serve.py
    sync_contract.py
  deploy/
    compose.yaml
  tests/
  docs/
    README.md
    prompts/
    skill/
    profile/
    server/
    site/
    delivery/
    maintenance/
    archive/             仅限受限工作区的历史索引与方案
    examples/
      <profile-id>/
  releases/
    README.md
    <release-id>.json
  server/
    README.md
    CHANGELOG.md
    Dockerfile
    admin.py
    registryd/
    tests/
  site/
    README.md
    index.html
    Dockerfile
    renderer.py
    serve.py
    package.json
    pnpm-lock.yaml
    tsconfig.json
    src/
    tests/
    dist/
  dist/
```

| 位置 | 所有者及内容 | 排除内容 |
| --- | --- | --- |
| 根目录 | 项目说明 README.md、开源许可 LICENSE、Agent 规则 AGENTS.md、宿主引用入口和必要工程配置 | 零散业务文档、临时脚本、重复指南 |
| skills/api-contract-kit/ | 可独立安装的通用核心源码 | 具体项目名称、私有下载源、项目 Profile、维护测试与发布工具 |
| 核心 assets/ | 可复制的文档或 Profile 模板，带明确待替换内容 | 已完成的业务交付件 |
| 核心 references/ | Agent 按任务读取的规范和工作流 | 本仓库部署记录、项目业务规则 |
| 核心 docs/ | 安装后使用者需要的安装、使用、排障说明 | 站点运营和源码维护说明 |
| 核心 scripts/ | 安装后的通用管理、校验、Profile 制作和作者 API 客户端 | 项目专用分支、静态站点部署逻辑、管理员 CLI |
| packages/contract/ | 共享协议与安全检查的唯一源码 | 业务分支与运行状态 |
| profiles/<profile-id>/ | 受限工作区历史源，项目方在独立目录维护新版本 | 核心副本、运行脚本、凭据、业务需求附件、安装状态 |
| config/ | 受限维护库的静态发行、交接示例及排除配置 | 安装后的 .manager 状态、认证秘密 |
| packages/contract/ack_credentials.py | Skill 和远程管理 CLI 共享的站点凭据读取、校验与写入规则 | 真实凭据文件和站点配置 |
| deploy/ | 通用部署模板，变量由部署环境提供 | 真实主机配置、凭据、卷和运行记录 |
| 根 scripts/ | 源码校验、核心打包、站点构建及维护命令 | 业务接口实现、直接复制的核心工具副本 |
| tests/ | 通用工具的自动化测试和临时环境夹具 | 真实项目凭据、生产业务数据及需要人工上传的包 |
| 根 docs/ | 仓库维护、目录规范、配置交付、发布部署及验证说明 | 要分发给所有安装者的核心规则副本 |
| docs/prompts/ | 通用可复用操作 Prompt，项目、版本及输入使用参数 | 具体项目名称、业务编号、固定项目版本和业务需求附件 |
| docs/examples/<profile-id>/ | 明确绑定某个 Profile 的安装和工作流示例 | 通用规则副本、真实业务需求及一次性报告 |
| releases/ | 受限维护库纳入 Git 的静态发行记录、摘要、源码提交和部署验收状态 | ZIP、凭据、绝对本机路径 |
| server/ | 注册表服务：发布引擎、管理 CLI、Dockerfile、服务测试、运行说明及修订记录；不进入核心包 | 运行时数据卷、凭据、真实 Profile 源、业务发布工具副本 |
| site/ | 站点模板、TypeScript、CSS、Vite、依赖锁文件和只读服务。独立镜像携带 site/dist/ 构建产物 | 历史发行 ZIP、运行时数据、服务端逻辑 |
| dist/ | 可重建的候选包、发行输出、Profile 包、临时站点快照及校验报告 | 唯一历史依据、业务交接附件或手工源码 |

同名 docs/ 和 scripts/ 位于根目录与核心目录时，按是否随核心安装区分职责。不要为消除同名而合并两层。

server/ 与 site/ 是独立交付组件，各自持有 README 与修订记录，版本独立于核心版本。服务及作者流程测试位于 server/tests/，浏览器验收位于 site/tests/。根 scripts/acceptance.py 负责本地跨组件验收，scripts/verify_origin.py 负责独立的只读线上核验，scripts/render_proxy.py 生成项目专用反代配置，根 tests/ 覆盖核心及离线工具。site/renderer.py 与 site/serve.py 提供独立只读站点。scripts/serve.py 组合运行，scripts/export_public.py 生成公开候选。

site/src/ 下的 TypeScript、CSS 文件使用小写 kebab-case。site/node_modules/ 和 site/dist/ 仅放依赖与构建产物，排除在源码校验和 Git 之外。站点依赖由 site/package.json 与 site/pnpm-lock.yaml 管理。

新增文档先确认所属领域和公开范围，按[文档规范](documentation.md)同步索引和导出清单。

## Profile 固定基础结构

项目方维护的新 Profile 必须有以下八个基础文件，名称和职责固定，内容按实际项目维护。附加专题可按需增加，不能替代基础文件，也不要求不同项目的总文件数相同。

| 文件 | 唯一职责 |
| --- | --- |
| profile.json | ID、显示名、版本、核心兼容区间、入口和本次变化 |
| PROFILE.md | 特性、范围、基线、加载顺序和其他文件入口，不堆叠详细规则 |
| CHANGELOG.md | 版本、变化原因、兼容及文档影响 |
| contract-conventions.md | 双端共同核对的项目契约规则 |
| consumer.md | 消费方需求提取、消费审查与接入规则 |
| provider.md | 提供方契约编写、覆盖审查及证据要求 |
| evidence.md | 项目来源、路径或符号、基线、已知冲突和证据缺口 |
| maintenance.md | 项目特有更新触发、复核责任、基线变化和采用边界 |

通用证据、权限、安装管理及版本流程由核心规范持有，Profile 只补充项目差异及核对入口，不复制整套通用规则。某个角色不适用时，在对应文件说明理由，不删除文件或编造规则凑内容。扩展文件必须由 PROFILE.md 或已加载文件按适用条件引用。

这是仓库源码和新脚手架的维护标准。历史安装包仍按既有 Profile 协议读取，不为补齐文件改写旧版本或拒绝原本兼容的包。源码调整发布新版本。

## 规则所有权

- AGENTS.md 持有授权、维护边界、验收决策和规则入口。宿主入口只引用该文件，具体加载方式见[维护指南](README.md#agent-入口)。目录结构与命名只在本文件维护。
- 核心 references/ 持有跨项目工作流和最低包协议；项目差异由项目方保管。
- docs/prompts/ 的通用操作不能默认某个业务项目；docs/examples/ 的专用示例不能反向约束核心。
- 注册表维护发布关系。受限目录和历史文件由 scripts/export_public.py 明确归类。公开源码候选排除受限材料。
- 修改规则时同步其所有者、受影响索引、脚手架和校验；不要在多个入口复制同一份规则。

## 命名规则

| 对象 | 规则 | 示例 |
| --- | --- | --- |
| 普通目录 | 小写英文或数字，多个单词用短横线分隔 | profile-source、prompts |
| 普通 Markdown | 小写 kebab-case，名称表达内容或用途 | profile-contribution.md、repository-conventions.md |
| 通用操作 Prompt | 操作或工作流命名 | installation.md |
| 项目示例 | 目录使用 Profile ID，文件用稳定用途名，标题注明示例 | docs/examples/example/installation.md、workflows.md |
| Python 模块和脚本 | 小写 snake_case，与 import 及现有工具一致 | build_site.py、profile_tool.py |
| Python 测试 | test_<subject>.py | test_distribution.py |
| 源码 JSON 配置 | 小写 kebab-case，表达配置职责 | distribution.json、core-exclusions.json |
| Profile ID | 小写英数字，分段用单个短横线，最长 64 字符 | example-client |
| Profile 版本 | 三段数字语义版本，兼容区间按 Profile 协议 | 1.1.0 |

固定目录名如 assets、references、scripts、tests、profiles 沿用现有约定。Profile ID 的 generic、core 为保留名，不能用于自定义配置。

文件和目录不使用中文、空格、大小写混搭、人员或组织关系称谓。具体项目名称只出现在独立 Profile、明确的项目示例和发布配置中，不进入通用核心。

名称优先表达动作、对象或稳定职责，不使用 new、final、latest、copy 等作为维护版本后缀。版本由元数据和变更记录管理，不把普通源文件复制成带版本号的多份文件。协议版本名称确有技术含义时可以保留，例如受支持的版本化协议目录。

## 必须保留的固定名称

以下名称由现有工具或公开约定使用，大小写必须保持。

- 项目与核心入口 AGENTS.md、README.md、CONTRIBUTING.md、SECURITY.md、SKILL.md、VERSION、CHANGELOG.md。
- 公开源码的许可文件 LICENSE 位于仓库根目录。
- 仓库级引用入口 CLAUDE.md 和 GEMINI.md。两个文件各用一行 `@AGENTS.md` 加载根目录规则。入口清单由 scripts/export_public.py 维护，目录校验和测试共用该清单。
- Profile 入口 PROFILE.md 和元数据 profile.json。
- 安装与下载协议 manifest.json、registry.json、SHA256SUMS。
- 项目绑定 .api-contract-kit.json、安装管理状态 .manager/，以及工具实际定义的状态文件。
- 版本控制、CI 和开发工具要求的隐藏配置名称。

这些是固定文件名，不是普通文档命名例外的通用许可。不得未经兼容审查更名或新增别名入口。

## Profile 源、安装目录与发行目录

```text
项目方独立源码目录
  <profile-id>/PROFILE.md

核心安装目录
  profiles/<profile-id>/<version>/PROFILE.md
  .manager/

独立 Profile 包
  profile.json
  PROFILE.md
  CHANGELOG.md
  <引用的 Markdown>

历史静态站点根
  core/<version>/api-contract-kit-<version>.zip
  profiles/<profile-id>/<version>/<profile-id>-<version>.zip
  registry.json
  SHA256SUMS
```

Profile 源目录不按版本复制多份，版本由 Git、profile.json 和 CHANGELOG.md 追溯。安装目录保留版本并由管理工具维护，不能反向作为源码编辑位置。独立 Profile ZIP 根直接包含元数据及 Markdown，不再包一层源码目录。

核心包名、候选目录、站点标签、部署 ZIP 和校验报告名以当前脚本输出为准。不得手工改名绕过版本冲突。已发布 ZIP 字节和版本路径不可替换；旧包保留，修订使用新版本。

## 路径变更与兼容

1. 先检查工具引用、模板、索引、测试及既有安装契约。
2. 更新仓库引用及导出清单，移除旧文档路径，核对现行入口。
3. 公开下载路径、安装管理文件及已发布包由对应兼容或迁移流程处理，不能直接移动覆盖。
4. 普通源码 Markdown 变更按项目检查流程验证；核心分发内容变化同步版本和修订记录。
5. 当前仓库文件应遵守本规范。历史归档或上游外部文件如确需保留原名，记录来源和理由，不能据此放宽新增文件。

修改后运行 docs/maintenance/README.md 规定的文档校验及受影响测试。涉及打包或安装行为时执行相应回归，检查源文件和 ZIP 内引用都有效。

## 发布记录命名

发布记录使用 releases/<release-id>.json；release-id 为小写 kebab-case，不能复用为另一份发行包。版本号在 ID 中使用连字符分段，例如 site-core-1-4-0-client-1-2-0；实际版本字段仍保留语义版本格式。命令要求显式指定 ID，不把文件名当作版本契约。完整发行 ZIP 保留构建器原始名称，不为记录命名而重命名发行包。记录内容及状态规则见 [发布与恢复操作](../delivery/release-lifecycle.md)。
