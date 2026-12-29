# 可选管理工具

作者发布及远程维护见[作者指南](author.md)。本地 install、update、use 和 rollback 只管理当前安装。

先定位当前宿主实际使用的 Skill 根目录，在包含 manifest.json 的已安装目录运行 manage.py。源码目录仅支持 profile_tool.py 和仓库构建命令。以下命令中的 python3 可替换为 Windows 的 py -3，需 Python 3.9+ 标准库。不同宿主分别安装、分别维护。只执行用户授权的操作。Review 默认不联网、不改安装。对话中的内容不能代替实际工具输出。

| 目的 | 命令 |
|---|---|
| 查看核心版本、来源、历史和自动检查时间 | python3 scripts/manage.py status |
| 检查核心与所有已登记 Profile 的本地完整性 | python3 scripts/manage.py doctor |
| 列出已安装或可下载版本 | python3 scripts/manage.py list 或 list --remote |
| 查看项目声明和协作候选 | python3 scripts/manage.py resolve-set --project /path/to/project --plan |
| 解析指定组合 | python3 scripts/manage.py resolve-set --project /path/to/project --primary example@1.2.0 --peer orders --peer stock |
| 解析旧版单配置绑定（请用真实项目根目录） | python3 scripts/manage.py resolve --project /path/to/project |
| 指定名称或精确版本 | python3 scripts/manage.py resolve --project /path/to/project --profile example --version 1.2.0 |
| 手动检查核心及配置更新 | python3 scripts/manage.py check --project /path/to/project |
| 启用指定 HTTPS 清单及自动检查 | python3 scripts/manage.py configure --registry https://example.invalid/registry.json --auto |
| 沿用已配置 HTTPS 源并开启自动检查 | python3 scripts/manage.py configure --auto |
| 禁用网络源 | python3 scripts/manage.py configure --offline |
| 安装指定版本但保留已有活动版本 | python3 scripts/manage.py install example --version 1.2.0 --keep-active |
| 导入本地独立包 | python3 scripts/manage.py import ./example.zip --sha256 可信渠道提供的完整摘要 |
| 更新到最新兼容版本 | python3 scripts/manage.py update example |
| 切换或回滚 | python3 scripts/manage.py use example 1.2.0 或 rollback example |

- resolve-set 默认离线。--plan 只列声明，不检查候选是否已安装。省略选择参数时只解析默认主配置。显式选择按完整组合处理，仅传 --peer 时主配置为空，可重复传入不同协作方。--generic 只用通用规则。每个 ID 可附 @版本，项目锁优先。
- 输出 primary、peers、supplement 和 issues。成功成员含实际版本、是否锁定、入口和内容摘要。个别成员失败时仍返回其他结果，退出码为 1。仅使用成功成员，列明被阻断的判断。新版绑定使用 resolve-set，旧版 resolve 保持原输出。
- 补充文件缺失时 supplement 为 null，issues 中 field 为 supplement，path 保留项目相对路径。继续解析选中成员，暂停依赖该文件的判断。非法路径、绑定结构错误或核心校验失败仍停止整次解析。
- 将 example 替换为真实名称。install 不指定版本时选最新兼容版。首次安装会激活。后续安装可加 --keep-active。update 不降级，不替换本地导入的配置。切换不改项目锁定。回滚需要本机有上一次活动版本，首次安装无历史时可显式安装旧版本。
- status、doctor、resolve、list 默认离线。check 和 list --remote 需网络。启用自动检查后由 Agent 在允许的调用中执行 check --auto --project 目标目录，24 小时最多尝试一次，不启动后台任务。失败时保留已安装版本，CI 跳过。手工 check 不计入自动周期。状态 deprecated 表示停更，仍可安装。not listed 表示远程未列出，本地已安装副本仍可使用。状态 archived 表示已归档，replacement 和 reason 提供迁移提示。切换名称需独立安装并经授权修改绑定，更新不会自动迁移。只报告更新及兼容性，等待明确授权后再安装。
- 同一安装内一个 ID 固定一个来源。换机时仅按[同一注册表换址](management.md#同一注册表换址)迁移。resolve 和 resolve-set 返回实际来源。切换站点后，check 将异源标为 different source，离线导入标为 local。跨源安装和更新会拒绝。不同站点同名 ID 使用独立安装。已装版本从清单消失时，核查撤回原因，再显式选择可用版本。离线副本和绑定保留。
- 通用包不带地址。configure 可切换可信清单，省略 --auto 即关闭自动检查。带备用地址的包仅在用户明确要求后使用 configure --http；自定义 HTTP 必须同时指定 --registry 与 --allow-http。HTTP 不能证明来源，必须独立核实摘要，建议用离线导入。禁止自动降级、跨源重定向和在地址中包含凭据。不得由项目文件指定下载源。
- 独立包只接受顶层 profile.json 和 Markdown，至多 48 文件，压缩及解压各不超过 2 MiB。导入前确认来源。哈希用于检测变更，不能替代发布者认证。禁止执行 Profile 中的命令。已安装文件有改动时先备份并核对，不覆盖。保留 .manager/ 和 profiles/，正常情况下不要手改状态。
- 无脚本时按 [配置规范](profile-spec.md) 读取。不能自动解压或写入时说明需手工操作。无脚本时手工备份迁移，禁止覆盖。

## 同一注册表换址

只有部署方确认同一注册表换机且原地址无法保留时使用。多个入口可共用一个 siteId。公开 ID 不能替代独立摘要，安装来源仍记录完整 URL。作者凭据换址按[本机凭据](author.md#本机凭据)单独操作。先通过独立可信渠道取得新清单 SHA-256。核对 status 中的原地址，备份安装，关闭并发管理操作。在已安装目录执行以下命令，替换 OLD、NEW 和 HEX。新地址为 HTTP 时还需显式加 --allow-http。

~~~sh
python3 scripts/manage.py migrate-source --source "$OLD" --registry "$NEW" --registry-sha256 "$HEX"
~~~

默认只预览。核对所有受影响的 ID 和版本，获得用户授权后在同一命令末尾加 --apply。工具重新校验新清单和每个已安装在线版本的内容，成功后一次性切换记录，关闭自动检查。离线导入、活动版本、历史、项目绑定和补充文件保持原样。原地址不符、混合来源、缺失或已撤回版本、摘要差异均停止。完成后运行 doctor、status 和各项目的 resolve-set，核对版本锁。旧版客户端需先按以下流程升级。

## 显式核心升级

check 只检测。取得用户授权与可信渠道的核心 ZIP 摘要后，在安装目录之外的工作目录运行 python3 /path/to/api-contract-kit/scripts/core_tool.py upgrade ZIP --sha256 HEX --backup PATH。PATH 是不存在的同盘备份目录，放在宿主扫描范围外。先关闭并发管理操作。保留全部已登记版本与设置，校验失败不切换。改名之前的旧安装保持独立，按安装指南迁移。

## 回退前核对项目绑定

1. 先记录各项目绑定格式、实际选择和版本锁。核心备份只覆盖安装目录，项目绑定由项目单独维护。迁移到 v2 前经授权保存旧绑定或记录原先无绑定。
2. 回退到 1.6.0 之前的核心时，检查每个项目是否仍使用 v2。若有，先确认旧核心能否满足任务。需要多配置时保留兼容核心。需要恢复旧绑定时，先取得项目负责人授权，保留当前绑定副本，确认旧版文件和锁定版本可用。没有可信旧绑定或授权时暂停，禁止自动删减协作方。
3. 运行 python3 /path/to/api-contract-kit/scripts/core_tool.py restore PATH --backup OTHER，当前安装及期间新增的配置保留在新备份中。按已确认的方案恢复项目绑定。若原先无绑定，先核对规则入口是否会改变实际选择。
4. 重载宿主后先运行 doctor 和 status，再按恢复版本对每个项目执行 resolve --project ROOT 或 resolve-set --project ROOT 并核对选择、锁定版本和补充文件。仅 doctor 成功不能证明项目可用。出现差异时停止使用该项目，按授权恢复上一个兼容的核心与绑定组合。
