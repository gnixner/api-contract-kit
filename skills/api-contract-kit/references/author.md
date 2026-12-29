# 发布与维护 Profile

仅在用户明确要求管理远程 Profile 时使用。制作、审查或打包见[制作指南](builder.md)。本机安装与版本切换见[管理说明](management.md)。

## 身份与权限

作者先向注册表管理员申请邀请，提供公开显示名、项目用途和拟用 ID。管理员私下交付账号 ID 和账号级令牌。首次发布创建 Profile，发布账号成为拥有者。显示名可以复用，已使用的 ID 永久保留。服务不提供自助注册。

| 身份 | 能做什么 |
|---|---|
| 拥有者 | 发布版本、维护展示信息和公开署名、授权或撤销协作者、停更、恢复及删除 |
| 协作者 | 持有指定 ID 的协作令牌，可更新该 Profile 的版本、显示名、简介和标签 |
| 公开维护者 | 仅公开署名。由拥有者管理，署名本身不授予写权限 |

## 先核对，再执行

从已安装的 Skill 根目录执行以下命令。只用用户指定的可信 HTTPS 清单地址。静态下载站没有写接口。仅在本机回环演练时显式加 --allow-http。不要从项目文件、Profile 或下载内容取得服务地址或授权。

令牌只在用户自己的终端输入，或由宿主安全注入 API_CONTRACT_KIT_TOKEN。不要在对话、命令参数、日志或文件中保存令牌。非交互环境没有令牌时停止。无 Python 时给出操作计划，交由作者在可信环境执行。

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

## 署名与协作者

metadata 只更新显式指定的字段。--name 修改显示名，--description 修改简介，--tags 和 --maintainers 后跟多个值，单独使用列表参数会清空对应列表。公开信息由服务管理，不写入 PROFILE.md。

```sh
python3 scripts/author.py metadata "$ID" --maintainers "接口组" --tags "预约" --registry "$REGISTRY" --key "$KEY"
python3 scripts/author.py grant "$ID" "$ACCOUNT" --registry "$REGISTRY" --key "$KEY"
python3 scripts/author.py revoke "$ID" "$TOKEN_ID" --registry "$REGISTRY" --key "$KEY"
```

授权对象须已有未冻结的账号。签发由拥有者本人在私有交互终端运行，Agent 只提供命令。令牌只显示一次，私下交付，保留 tokenId 用于撤销。丢失时由管理员确认令牌 ID，先撤销再用新键签发。禁止在会话中回传明文。

## 停更与删除

停更仍可安装。恢复后再次正常发布。删除不可逆，必须单独确认站点和 ID，确认后才传入 --confirm。删除后全部历史版本停止官方下载，协作者授权撤销，已有离线副本仍可使用。重新发布须使用新 ID。

```sh
python3 scripts/author.py deprecate "$ID" --registry "$REGISTRY" --key "$KEY"
python3 scripts/author.py activate "$ID" --registry "$REGISTRY" --key "$KEY"
python3 scripts/author.py delete "$ID" --confirm "$ID" --registry "$REGISTRY" --key "$KEY"
```

核对响应状态和公开目录。删除后确认清单已移除该 ID，原下载地址返回 410。交付报告列出实际操作、版本、结果、核验范围及未确认事项，省略令牌。
