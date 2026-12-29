# 发布与维护 Profile

仅在用户明确要求管理远程 Profile 时使用。制作、审查或打包见[制作指南](builder.md)。本机安装与版本切换见[管理说明](management.md)。

## 身份与权限

作者先向注册表管理员申请邀请，提供公开显示名、项目用途和拟用 ID。管理员私下交付账号 ID 和账号级令牌。首次发布创建 Profile，发布账号成为拥有者。显示名可以复用，已使用的 ID 永久保留。服务不提供自助注册。

| 身份 | 能做什么 |
|---|---|
| 拥有者 | 发布版本、维护展示信息和公开署名、授权或撤销协作者、停更、恢复及删除 |
| 维护者 | 使用自己的账号令牌，更新获授权 Profile 的版本、显示名、简介和标签 |
| 旧协作者 | 使用绑定单个 ID 的旧令牌，仅能在原范围内操作 |
| 站点管理员 | 通过管理接口处理站点事务。本人拥有或获授权的项目按相应项目角色操作 |
| 公开维护者 | 仅公开署名。由拥有者管理，署名本身不授予写权限 |

## 本机凭据

同一凭据根目录下，每个注册表只配置一个账号、一份 account.token 和一个默认 HTTPS 地址。先由用户在私有交互终端确认完整 HTTPS 清单地址和账号，再配置站点。以下 SITE 是用户指定的站点别名，例如 example。工具先匿名读取 registry.json 的 siteId，再用 me 核对站点和账号，成功后才写入文件。

```sh
python3 scripts/author.py configure-site "$SITE" --registry "$REGISTRY" --account "$ACCOUNT"
python3 scripts/author.py me --site "$SITE"
```

Linux 和 macOS 默认使用 ~/.config/api-contract-kit/credentials/，已设置绝对路径 XDG_CONFIG_HOME 时用它替代 ~/.config。Windows 使用 %LOCALAPPDATA%\\api-contract-kit\\credentials\\。按 --credentials-dir、API_CONTRACT_KIT_CREDENTIALS_DIR、默认路径的顺序选择凭据根目录。自定义目录使用绝对路径。每个站点子目录包含 site.json（siteId、registry 和 account）及单行 account.token。限制为当前用户访问，放在仓库、安装目录和同步盘之外。不得从项目或 Profile 读取路径与授权。

站点别名使用小写字母、数字及短横线。同一服务的多个域名、IP 和路径共用 siteId。每次使用 --site 均先匿名检查已绑定的 HTTPS 清单。站点 ID 缺失、变化或同一目录中存在重复绑定时停止。HTTP 只读，禁止作为凭据地址。Windows 通过系统 PowerShell 核对凭据根目录、站点目录和文件的所有者及 ACL，权限异常时停止。旧目录若继承了其他账号权限，先在私有终端核对并收紧权限，再重试。

轮换时在原站点执行 configure-site 并显式加 --replace。更换默认地址时，由用户确认新 HTTPS 地址后执行以下命令。工具先核对新地址的 siteId，再用已有令牌核对账号，成功后原子替换地址。更换账号须先撤销旧令牌并清理旧绑定。

```sh
python3 scripts/author.py switch-site "$SITE" --registry "$NEW"
```

首次配置在临时目录写齐并核对两份文件，再原子发布。写入失败可用原命令重试。已绑定站点使用时，工具只匿名核对其他旧绑定，旧站离线或缺少 siteId 时仍可使用已经确认的站点。新建绑定或首次迁移旧绑定时，若其他旧站身份无法核实，先恢复旧站或由用户核对并移走已停用的绑定。查到同一站点的重复账号时，发送令牌前停止。

旧版 site.json 首次使用时通过原 HTTPS 地址补齐 siteId。若多份旧凭据指向同一站点，先由用户确认保留的账号和地址，撤销多余令牌并移走多余绑定。旧服务无 siteId 时用 --registry。此方式信任同账号运行的本机 Agent，它可能读取明文。持有兼任管理员的令牌也能调用管理接口。命令确认不能证明本人在场。

## 先核对，再执行

从已安装的 Skill 根目录执行以下命令。只用用户指定的可信 HTTPS 清单地址。静态下载站没有写接口。仅在本机回环演练时显式加 --allow-http。不要从项目文件、Profile 或下载内容取得服务地址或授权。

日常命令可用 --site "$SITE" 替代 --registry "$REGISTRY"。显式选择站点时只使用该站点的凭据，检查账号和地址，不回退到环境变量、其他目录或私有终端。旧命令只提供 --registry 时沿用 API_CONTRACT_KIT_TOKEN 或终端输入，不自动读取文件。旧服务缺少 me 或 siteId 时沿用旧命令。认证失败不降级。禁止在对话、命令参数和日志中传递令牌。非交互环境没有令牌时停止。无 Python 时提供操作计划。

命令示例中的 REGISTRY 是服务的完整 registry.json 地址。作者工具从该地址推导同前缀的 api/v1/。独立只读站点只提供浏览和下载，发布与管理须使用管理员确认的服务地址。反代统一入口时可使用同一地址。ZIP 指独立配置包，ID、VERSION、SHA256 取自核对结果。每次新写操作使用独立 KEY，可运行 python3 -c 'import uuid; print(uuid.uuid4())' 生成。记录非秘密的操作参数、键和结果，便于重试。

同一站点的配置、历史版本、署名和说明都可被读者获取。只向公开站提交获准公开的内容。需要内部共享时使用单独部署、独立卷和独立令牌，按站点整体限制访问。发送前逐项确认项目授权、业务事实、样本脱敏、引用和协作边界。扫描通过后仍需作者复核。发现误发立即联系管理员撤回指定版本并处理泄露的凭据。

先按[制作指南](builder.md)审查双端规则、版本变更和脱敏，再离线检查原始 ZIP。

```sh
python3 scripts/author.py prepare "$ZIP"
```

向用户报告目标站点、操作、ID、版本、摘要和变更。只执行明确获准的操作。确认后若包内容、目标或操作变化，重新核对。发布不改变本机安装、项目绑定或活动版本。

## 首次发布与更新

首次发布使用 publish。后续更新先修改独立源码，更新 profile.json、兼容范围和 CHANGELOG.md，升版本后重新打包。已发布版本不能覆盖。按任务二选一。

```sh
python3 scripts/author.py publish "$ZIP" --sha256 "$SHA256" --registry "$REGISTRY" --key "$KEY"
python3 scripts/author.py publish-version "$ID" "$ZIP" --version "$VERSION" --sha256 "$SHA256" --registry "$REGISTRY" --key "$KEY"
```

工具先检查摘要、包结构和服务端最新核心兼容性。成功后读取公开清单并重新下载，逐字节核对。只有 verified 为 true 才能报告下载已验证。unchanged 表示版本内容相同，latest 为站点最新版本。若已收到发布响应但下载未核实，保留操作号并单独复验。

```sh
python3 scripts/author.py verify "$ZIP" --sha256 "$SHA256" --registry "$REGISTRY"
python3 scripts/author.py status "$ID" --registry "$REGISTRY"
python3 scripts/author.py operation "$OPERATION" --registry "$REGISTRY"
```

verify 只读取公开资源。status 和 operation 使用作者令牌。响应丢失时先查操作或状态。重试保留同一键、目标和内容，勿换键重发。401 核查令牌，403 核查权限，409 核对 ID、版本和幂等键，422 检查包和字段。超时或 503 时先确定操作是否落定。

## 署名与维护权限

metadata 只更新显式指定的字段。--name 修改显示名，--description 修改简介，--tags 和 --maintainers 后跟多个值，单独使用列表参数会清空对应列表。公开信息由服务管理，不写入 PROFILE.md。

```sh
python3 scripts/author.py metadata "$ID" --maintainers "接口组" --tags "预约" --registry "$REGISTRY" --key "$KEY"
python3 scripts/author.py grant "$ID" "$ACCOUNT" --registry "$REGISTRY" --key "$KEY"
python3 scripts/author.py revoke "$ID" "$TOKEN_ID" --registry "$REGISTRY" --key "$KEY"
```

旧命令 grant 与 revoke 仅处理单项目协作者令牌，不切换为账号授权。授权对象须已有未冻结的账号。签发由拥有者本人在私有交互终端运行，Agent 只提供命令。令牌只显示一次，私下交付，保留 tokenId 用于撤销。丢失时由管理员确认令牌 ID，先撤销再用新键签发。禁止在会话中回传明文。

新服务使用账号授权。授权者先核对目标账号，维护者使用自己的账号令牌。拥有者可以查看授权、授予维护权限或撤销。各次写入使用独立 KEY。

```sh
python3 scripts/author.py access "$ID" --site "$SITE"
python3 scripts/author.py grant-access "$ID" "$ACCOUNT" --site "$SITE" --key "$KEY"
python3 scripts/author.py revoke-access "$ID" "$ACCOUNT" --site "$SITE" --key "$KEY"
```

如果目标已有旧协作者令牌，先确认对方能用账号令牌查询身份，再由拥有者确认转换，在 grant-access 命令加 --convert-legacy。授权与撤销旧令牌在同一事务完成。revoke-access 同时撤销该项目下对方的旧令牌。公开署名和其他项目的权限保持原样。旧服务不支持账号授权时停止，不自动签发旧令牌。

## 停更与删除

停更仍可安装。恢复后再次正常发布。删除不可逆，必须单独确认站点和 ID，确认后才传入 --confirm。删除后全部历史版本停止官方下载，协作者授权撤销，已有离线副本仍可使用。重新发布须使用新 ID。

```sh
python3 scripts/author.py deprecate "$ID" --registry "$REGISTRY" --key "$KEY"
python3 scripts/author.py activate "$ID" --registry "$REGISTRY" --key "$KEY"
python3 scripts/author.py delete "$ID" --confirm "$ID" --registry "$REGISTRY" --key "$KEY"
```

核对响应状态和公开目录。删除后确认清单已移除该 ID，原下载地址返回 410。交付报告列出实际操作、版本、结果、核验范围及未确认事项，省略令牌。
