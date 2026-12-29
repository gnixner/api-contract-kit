# 注册表 API 契约（MVP）

> 状态：本地服务契约。本文件是 API 的单一契约：路径、字段、错误码、幂等与令牌规则以此为准。
> 运维与故障恢复见 [operations](operations.md)。

## 通用约定

- 前缀：API 挂载在可配置前缀下，如 `/mirror/api/v1/`。下文路径均相对该前缀。下载与静态站点共用同一前缀根。
- 认证：`Authorization: Bearer ack_...`。除下注明示的公开端点外均需认证。
- 请求体：写请求为 JSON（`Content-Type: application/json`），除标注 `application/zip` 的端点。
- 响应：JSON。成功 200/201；错误为结构化 `{"error": {"code", "message"}}`。
- 语言：消息为中文；code 为稳定英文标识符，不随文案变化。

## 站点身份

Server 0.7.0 起，公开 registry.json、catalog.json 和授权查询 me 均返回同一个 siteId，格式为 32 位小写十六进制。一个独立注册表卷生成一次，多个域名、IP、反代前缀指向同一卷时共用该值。发布、换机和恢复保留身份。复制为独立站点须显式换 ID 并撤销原令牌。静态站和旧服务可以没有该字段。

siteId 公开可读。客户端须先确认可信 HTTPS 地址，匿名核对清单，再发送令牌并核对 me 的站点和账号。禁止重定向、自动更换地址及向 HTTP 发送站点凭据。HTTP 仅用于受信内网只读下载，不能作为身份凭据。旧版客户端可忽略新增字段。

## 错误码

| HTTP | code | 含义 |
| --- | --- | --- |
| 400 | bad_request | 请求体非法、缺字段 |
| 401 | unauthorized | 令牌缺失、格式错误、无效或已撤销 |
| 403 | forbidden | 令牌有效但权限不足（非所有者、协作者越权、账号冻结） |
| 404 | not_found | 资源不存在（未发布 ID、未知操作） |
| 409 | conflict | 不变量冲突：同版本不同内容、ID 已占用或永久保留、同版本核心 |
| 409 | state_conflict | 状态机冲突：已是目标状态、状态重复 |
| 409 | idempotency_conflict | 幂等键冲突：同键不同内容，或同键操作进行中 |
| 410 | gone | 已删除 ID 的变更请求或历史包下载 |
| 413 | payload_too_large | 超过包体/解压/文件数上限 |
| 422 | privacy_violation | 公开内容检查失败，仅返回规则与位置 |
| 422 | validation_failed | 包校验失败：结构、ID/版本不一致、兼容区间、路径逃逸等 |
| 503 | unavailable | 卷忙（锁超时）、启动恢复失败 |

## 幂等

- 所有写请求必须带 `Idempotency-Key` 头（可见 ASCII，最长 128 字符）。
- 键在账号内唯一，绑定操作、目标和请求体；服务端将键与请求内容摘要绑定：
  - 同键同内容重试 → 返回首次成功响应（`200`，响应体与原响应一致，不生成新代次）。协作者令牌签发是例外，重复签发返回 `409 idempotency_conflict`，不再返回明文。
  - 同键不同内容 → `409 idempotency_conflict`。
  - 同键操作仍在进行 → `409 idempotency_conflict`。
- 从操作落定起保留 30 天。未落定的操作不释放键。到期后可复用，旧操作和审计仍可查，同版本不可变等约束继续生效。相同版本和内容返回 `unchanged: true` 时也占用该键，重试返回原代次，不生成新快照。
- 响应丢失后的重试即按"同键同内容"处理；无法确认是否签发成功的新令牌，按"撤销后重签"处理（见令牌生命周期）。

## 令牌生命周期

- 格式：`ack_` + 48 字节 URL-Safe base64（`secrets.token_urlsafe(48)`）。数据库只存 SHA-256 摘要。
- 账号级令牌的 namespace 为空。站点角色与项目权限由服务端动态判断。同一终端每站只配置一个账号级令牌。旧协作者令牌只在绑定项目内更新版本与普通展示字段。
- 签发：管理员通过 CLI 或管理 API 签发账号级令牌。所有者通过作者 API 签发协作者令牌。明文仅在签发动作的响应中出现一次。服务器只保存摘要，用户可显式配置受限本机凭据文件。禁止写入日志或对话。
- 撤销：即刻在下次鉴权生效。删除 Profile 时该 ID 的全部协作者令牌自动撤销；冻结账号时其全部令牌自动撤销。
- 丢失响应（签发后未保存明文）：无法找回，重复签发返回 409。通过管理 CLI 或远程操作查询令牌 ID，撤销后用新键重签。

## 权限

站点管理员可以兼任作者或维护者。管理权限只用于显式管理操作，作者接口按目标项目独立授权。

| 操作 | 无项目角色的账号 | 拥有者 | 获授权的维护者 | 站点管理员 |
| --- | --- | --- | --- | --- |
| 首发新 ID | 允许 | 允许 | 允许 | 允许 |
| 更新版本、名称、简介和标签 | 拒绝 | 允许 | 仅授权项目 | 按项目角色 |
| 管理公开署名、授权、停更、恢复和删除 | 拒绝 | 允许 | 拒绝 | 按项目角色 |
| 查询项目状态 | 拒绝 | 允许 | 仅授权项目 | 允许 |
| 管理账号、令牌、核心、紧急下架和撤回 | 拒绝 | 拒绝 | 拒绝 | 允许 |

旧协作者令牌只能读取绑定项目状态、更新版本和普通展示信息。公开维护者署名独立于授权。提交前在写锁内重查令牌、账号、站点角色和项目授权。撤权后，原操作查询和幂等重放也按当前权限检查。已删除项目的原拥有者仍可查询自己的删除结果。公开只读接口无需令牌。

### GET /me — 当前身份

返回 `siteId`、`account`、`admin`、`namespace`、`owned`、`maintained` 和 `capabilities`。siteId 与公开清单一致，account 为账号 ID，admin 为管理员标志。账号令牌的 namespace 为 null。旧协作者令牌只列出绑定项目，admin 为 false。能力列表含 `account-access`，启用管理接口时增加 `admin-api`。仅返回调用者自身信息，禁止缓存。

### 项目维护授权

- `GET /profiles/{id}/access` 仅拥有者可查。返回 profile、maintainers（授权账号 ID 列表）和 legacy（仍持有有效旧协作者令牌的账号 ID 列表）。
- `PUT /profiles/{id}/access/{account}` 仅拥有者可执行。目标须为已有、未冻结的其他账号。请求体为空对象。存在有效旧协作者令牌时返回 409，确认转换后传 `{"convertLegacy":true}`。在同一事务中授予账号权限并撤销该项目下该账号的全部旧协作者令牌。
- `DELETE /profiles/{id}/access/{account}` 撤销此项目的账号授权和该账号对该项目的全部旧令牌。其他项目和账号令牌保持有效。
- 两种写入返回 profile、account、active、revokedTokens。写入使用幂等键，结果不含令牌。已转换的账号和项目组合禁止再次通过旧接口签发单项目令牌。冻结时原令牌全失效，解冻后须重新签发，已有项目授权保留。删除项目移除其授权并撤销旧令牌。

## 生命周期状态机

```
publish ──► active ◄────► deprecated
              │                │
              └──── delete ────┴──► deleted（终态，不可恢复）
```

- `active` / `deprecated`：均可安装、可发布新版本；deprecated 在 registry 组上带 `"status": "deprecated"` 扩展字段（旧客户端忽略）。
- `deleted`：对外消失（check 显示 not listed），全部历史版本停止官方下载（410），ZIP 私有保留，ID 永久保留不可复用；已有本地安装不受影响。
- 只有所有者令牌可执行 deprecate / activate / delete / 协作者管理；协作者令牌不可；管理员通过 CLI 或管理接口紧急下架（默认 deprecate，`hard` 时等删除）。

## 端点

### POST /profiles — 发布新配置（同时创建命名空间）

`Content-Type: application/zip`，body 为独立 Profile ZIP。

- 权限：账号级令牌（每账号受速率限制）。协作者令牌不能创建新 ID。
- 成功 `201`：`{"operation", "generation", "result": {"profile", "version"}}`。
- 冲突：ID 已存在或永久保留（409）；包校验失败（422）；超过上限（413）。

### PUT /profiles/{id}/versions/{version} — 发布新版本

`Content-Type: application/zip`。URL 与包内 `profile.json` 的 `id`/`version` 必须一致（422）。
拥有者、获授权的维护者或该 ID 的旧协作者令牌。同版本已存在且内容相同 → 幂等成功；不同内容 → 409；新版本 `latest=max(semver)`。

### PATCH /profiles/{id}/metadata — 修改展示信息

```json
{"displayName": "新名称", "description": "简介", "tags": ["a", "b"], "maintainers": ["接口组"]}
```

全部字段可选。只影响 registry 展示名与 catalog，不改写任何已发布 ZIP。显示名可重复、可复用，不作为安装或授权依据。

公开目录的 `author` 是拥有者账号的显示名。`maintainers` 是公开维护者的显示名数组，由拥有者设置。空数组清空名单，省略则保留。名称去除首尾空白并去重，空名称返回 422。维护者及旧协作者修改名单返回 403。维护者署名不授予令牌或写权限。目录和配置状态接口均提供名单，历史快照缺失时按空数组处理。

### POST /profiles/{id}/deprecate · POST /profiles/{id}/activate

仅所有者。已是目标状态 → 409 state_conflict。

### DELETE /profiles/{id}?confirm=true — 不可逆删除

必须带查询参数 `confirm=true`，否则 422。仅所有者。语义见状态机；同时撤销该 ID 协作者令牌、下线指向该 ID 的对外迁移声明（内部留存）。

### PUT /profiles/{id}/collaborators/{account} — 签发协作者令牌

body `{"label": "..."}` → `201 {"tokenId", "token"}`（明文仅此一次）。目标账号必须已存在且未冻结。
仅所有者。此旧接口保留原响应语义，已转为账号授权的组合拒绝签发。

### DELETE /profiles/{id}/collaborators/{tokenId} — 撤销协作者令牌

仅所有者。管理员通过 CLI 或管理接口撤销令牌。此旧接口只撤销指定令牌，撤销账号授权须用 access 接口。

### GET /profiles/{id}/status — 查询状态与版本

拥有者、获授权的维护者、该 ID 协作者或管理员 → `{"profile", "status", "displayName", "description", "tags", "maintainers", "versions", "withdrawn", "current"}`。versions 列出全部登记版本，withdrawn 列出已撤回版本。

### GET /operations/{operationId} — 查询操作结果

仅本人操作（或管理员）。响应含 `status`（done/aborted）、`generation`、`result`、`error`；pending 表示服务在写锁内进行中，客户端应退避重试。

### GET /registry · GET /catalog — 公开只读

与静态文件同源（current 快照），no-store。下载路径映射来自当前快照 manifest：已知包 → 200（Profile 包使用 no-store）；已删除 ID 的历史路径 → 410；未知路径 → 404。

### GET /files/{id}/{version} — 公开发行包目录与文件

Skill 使用 core 作为 id，Profile 使用配置 ID。目录响应为 version 和 files，路径相对于发行包根目录。指定查询参数 file 后返回 file 和 text，文件名须与包内路径精确匹配。仅提供公开版本，读取前校验清单和包摘要。已删除配置返回 410，未知版本或文件返回 404。文本预览限 UTF-8、单文件 2 MiB，超限或无法解码返回 422。响应采用 no-store。

## 管理接口

独立路径 `api/v1/admin/` 默认关闭。仅在受信内网 HTTPS 反代下启用。管理员账号级令牌使用 Authorization Bearer。未启用返回 404，失效令牌返回 401，冻结或普通账号、协作者返回 403。作者发布仍使用原作者接口。服务器本地保留初始化、首个管理员、停写、恢复写入、导出与恢复。

以下路径相对管理入口。请求体为 JSON 对象，除核心 ZIP 外均使用 application/json。管理写入要求 Idempotency-Key 为 32 位小写十六进制操作标识。操作查询按当前管理员账号和标识匹配。HTTP 成功返回 200，创建和签发首次返回 201。不存在或过期的操作标识返回 404。

| 方法与路径 | 参数及结果 |
| --- | --- |
| GET accounts | 账号列表，含状态和角色 |
| GET tokens | 可选查询参数 account，返回令牌 ID、范围、状态及时间，无明文或摘要 |
| GET requests/{key} | 返回 operation、status、generation 和 result。签发类结果只有账号和令牌 ID |
| POST accounts | label 必填，account 可选。仅邀请普通作者。首次返回 account、tokenId 和一次性 token |
| POST accounts/{id}/role | role 为 admin 或 author，confirm 必须等于目标账号 ID。仅允许另一位有效管理员变更未冻结账号 |
| POST accounts/{id}/status | status 取 active 或 frozen。冻结会撤销全部令牌 |
| POST tokens | account 必填，label 可选。签发账号级令牌，首次返回 tokenId 和一次性 token |
| POST tokens/{id}/revoke | 空对象，撤销指定令牌 |
| POST core | application/zip，走核心包校验 |
| POST profiles/{id}/takedown | hard 为布尔，默认停更。永久删除时 confirm 必须等于目标 ID |
| POST profiles/{id}/withdraw-version | version 必填，confirm 必须等于 `ID@版本`，永久撤回指定版本 |

同键同内容的非签发操作重放原结果。邀请或签发重复请求返回 409，不重发明文。若响应丢失，先查询操作状态，确认旧令牌 ID，撤销后使用新标识重新签发。最后一个有效管理员令牌不可撤销，当前管理员不可冻结自己。拒绝状态矛盾或未知字段。暂停写入期间所有业务与权限写入返回 503 writes_paused。管理查询仍可用。

角色变更在锁内完成。提升为管理员时，同一事务撤销目标旧账号级令牌、授予角色并签发新账号级令牌。仅首次成功响应含 token，查询只返回 account、role 和 tokenId。重复签发返回 409。降为普通账号时撤销管理员权限，不改变项目归属。不得变更自己的角色或使站点失去最后一个有效管理员。旧项目令牌始终没有管理权限。

## 限制

- Profile ZIP ≤ 2 MiB，解压后 ≤ 2 MiB、≤ 48 个顶层文件。核心 ZIP ≤ 2 MiB，解压后 ≤ 16 MiB。服务与客户端升级共用核心包校验，检查入口、版本、清单、摘要和重复成员。
- **新发布必须具备八个基础文件**（profile.json、PROFILE.md、CHANGELOG.md、contract-conventions.md、consumer.md、provider.md、evidence.md、maintenance.md）。入口须符合[特性格式](../../skills/api-contract-kit/references/profile-spec.md)。可信历史导入按历史协议，不因新标准拒绝旧包。
- 连接读写空闲超时 10s，写锁等待上限 30s；单实例并发写由文件锁串行。
- 速率限制：每账号写请求默认 30 次/分钟（部署可配），超限 503。

## 与旧客户端的兼容承诺

- 账号授权仅在新版服务提供。旧客户端的 grant、revoke 和既有单项目令牌保持原语义。新版客户端不把认证失败当作旧版能力缺失。
- `registry.json` 保持 `schemaVersion=1`，1.4.0 客户端忽略 deprecated 字段，1.6.0 起的 check 显示停更状态。项目组合绑定由本机管理。
- 删除的 ID 从 profiles 消失 → 旧客户端 check 显示 not listed；已有 replacements 指向已删除目标时对外移除，客户端不会收到指向缺失目标的声明。
- `profile.json` 格式冻结：服务端展示/权限字段一律不入包，展示元数据在 catalog 与数据库。

## 公开内容与站点接口

新发布、更新、展示字段与账号显示名在持久化前检查。历史导入覆盖活动和归档包。所有包均按站点范围公开，作者负责核对业务授权、脱敏与可公开性。没有可见性参数。永久下架与拥有者删除在当次快照同步写入 catalog.deleted 和下载拒绝记录。管理员撤回精确版本后，旧下载与文件接口返回 410，目录的 withdrawn 列出撤回路径，授权状态查询的 withdrawn 列出撤回版本号。幂等重放只反映原始操作，当前可用性以公开清单为准。

GET /api/v1/page-data?route=core 或 route=profiles/{id} 使用同一代次生成只读页面数据。支持 version、view、file、doc。响应含 section 和 package，索引含 cards，详情含 name、text、listing 与 browsing。缺失项返回迁移、删除、无可用版本或未知状态。无脚本渲染由站点处理，服务不读取模板。所有页面数据采用 no-store。
