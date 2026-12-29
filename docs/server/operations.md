# 注册表运维与故障恢复

> 实现：server/registryd（发布引擎）、server/admin.py（管理 CLI）。契约见 [api](api.md)。
> 本文是运维基线：卷布局、持久化顺序、锁、启动恢复规则与故障矩阵、备份与恢复、CLI 参考。

## 卷布局

挂载卷是唯一状态面，容器本身无状态：

```text
<volume>/
  VOLUME_FORMAT            格式版本（当前 2）与永久 siteId
  registry.db              SQLite（WAL）：账号、令牌、命名空间、版本、操作、审计、站点状态
  .lock                    跨进程排他锁文件（flock）
  current                  对外生效代次指针，如 "000003"；唯一公开开关
  packages/                私有不可变 ZIP 库（不经静态服务直接暴露）
    core/<version>/<file>
    profiles/<id>/<version>/<file>
  snapshots/<gen>/         不可变代次
    registry.json          该代对外 registry（schemaVersion=1）
    catalog.json           目录和正文索引
    SHA256SUMS             公开清单与包摘要
    manifest.json          格式、代次、包映射 {公开路径: sha256}、registry 摘要、原因
  tmp/                     操作暂存；崩溃残留可回收
```

- current 指针与快照是公开契约；SQLite 只是记账与恢复意图，不是第二个对外开关。
- 每个请求固定使用一个代次；跨请求可能读到不同代次。不可变包保证普通安装兼容；删除使先前清单中的路径随后返回 410。
- 运行时使用随服务交付的契约副本。启动、候选切换前及备份校验会检查公开文件和展示信息。历史包仅豁免新模板的占位符规则，隐私规则仍执行。

## 发布持久化顺序（六步）

所有写入由同一发布引擎串行执行，HTTP 服务与管理 CLI 是同一引擎的两个前端。每次操作使用独立 SQLite 连接，任何事务不跨线程。**统一写入入口**：发布类操作经 `_run`（幂等重试 → 锁 → 恢复 → 锁内重鉴权 → 统一状态校验 → 复核 → 提交），权限管理类操作经 `_locked_write`（锁 → 恢复 → 锁内重鉴权 → 同事务校验并写入，校验与写入之间不释放锁）。不在这两个入口内的写路径不允许存在。

1. 临时区校验候选（解包、校验、确定性重打包、算摘要；新发布要求八个基础文件）。
2. 取得跨进程写锁（flock，超时 30s）；**恢复任何未完成提交**；**锁内重新鉴权**（撤销/冻结在此生效）；**统一状态校验**；重新核对幂等键、所有权、生命周期、版本。
3. 私有包库写入不可变 ZIP（tmp+fsync+rename+fsync 目录）；用"已提交状态 + 候选纯增量"构建下一代快照并自校验（写后重读比对摘要）。
4. 单事务记录 pending 操作：目标代次（TEXT）、**物化载荷**、**预生成响应**、审计意图。**此阶段不改变任何业务状态**——切换前只有可恢复意图。
5. 原子切换 current（tmp+fsync+rename+fsync）——唯一对外生效点。
6. 单事务**物化业务状态**（与第 4 步同一 `_materialize_action`，幂等，恢复路径复用）、落定操作、**记录 committed_generation**、写最终审计；只有此后 API 才返回成功。此步失败：操作保持 pending，返回失败并**拒绝后续写入**，由恢复补齐。

任何文件持久化不依赖 rename 本身：文件与所在目录均 fsync。

**幂等语义**：`_write_op` 是每个写操作的统一入口，位于一切"随首次成功而翻转"的业务判断之前——响应丢失的同键重试一律返回预存的原始响应（相同 operation id），同键不同内容一律 409，aborted 键拒绝重试。

权限边界（锁内强制，不依赖调用层）：命名空间（协作者）令牌只能更新其绑定 ID 的新版本与展示信息，**不能创建新 ID**（新建必须账号级令牌）；deprecate/activate/delete/协作者管理仅所有者，签发协作者令牌要求目标配置未删除；令牌签发、撤销、账号冻结、建号全部经 `_locked_write`，备份锁因此也能阻断权限变更。

## 启动恢复规则（已选定）

服务与 CLI 打开卷时，先持锁结算 pending 操作，再执行**统一状态校验**（`statecheck.verify_committed_state`，启动/每次写入/备份导出/备份校验共用同一入口）：

- **指针已切换 → 物化并补齐提交**：按 pending 记录中的物化载荷执行幂等物化（与正常第 6 步同一函数），记录 committed_generation，操作标记 done，补审计；幂等重试返回**预存的原始响应**（相同 operation id）。
- **指针未切换 → 终止候选**：操作标记 aborted。含**首次发布未切换**的合法情形（空指针 + 孤儿代次 + pending），终止后卷可正常打开并允许重新导入；由于切换前从不写入业务状态，终止是纯状态变更，**无需撤销任何数据**。
- **恢复/校验失败**（指针矛盾、committed_generation 与指针不符、快照摘要/包映射/包实体损坏、DB 与快照逻辑不一致、物化持续失败）→ 拒绝就绪/拒绝写入，**不自行回退旧快照**。

统一状态校验内容：指针格式与代次目录；registry 字节 vs manifest registrySha256；registry URL 集合 vs 包映射集合；每个映射包实体存在且摘要匹配；**committed_generation 交叉核对**（物化时记录于 site_state，指针必须等于它；旧卷首次校验通过后回填）；DB 与 registry 深度一致性（核心版本含摘要、每配置版本映射含摘要、deprecated 标志、latest=max）。

## 故障矩阵

| 崩溃点 | 落盘状态 | 重启后恢复 | 对外可见性 |
| --- | --- | --- | --- |
| 第 1 步（校验中） | 无 | 无需处理 | 无变化 |
| 第 3 步前/中（包写入、快照写入） | 可能有孤儿包/孤儿快照目录；无 pending 记录 | 回收 tmp；孤儿代次只占编号 | 无变化 |
| 第 4 步事务中 | 快照已写，意图未提交 | 无 pending → 同上行 | 无变化 |
| 第 4 步后、第 5 步前（含指针写入失败、**首次发布未切换**） | pending + 快照已写，current 未动 | aborted（合法，无业务状态可撤）；空卷可重开并重导 | 无变化 |
| 第 5 步后、第 6 步前（含数据库/落定失败） | pending + current 已切换 | 物化 + done（幂等重试） | 新代次生效 |
| 第 6 步响应丢失 | done 已提交或 pending+已切换 | 同上：done 或补齐 | 新代次生效 |
| 恢复/校验发现矛盾或物化持续失败 | — | 拒绝就绪/拒绝写入 | 停止服务/拒绝写入 |

最终校验（第 6 步提交）之后的故障排序由同一把写锁确定：先持锁者先落定。

## 只读检查与停写

在服务器本地运行 `python3 -B server/admin.py --volume "$VOLUME" inspect`。新建空目录返回 next=init。已初始化的卷按需提供 --owners 和 --zip，核对预期作者映射及核心版本。报告包含卷格式、站点 ID 和升级状态。inspect 不打开引擎，不迁移数据库、不触发恢复、不写卷。它在共享锁下读取临时数据库副本，包括 WAL。没有锁文件的新恢复卷须离线检查。status 会打开引擎，可能触发恢复和迁移。

| next | 处理 |
| --- | --- |
| init | 仅对确认的全新空目录初始化 |
| check-admin | 检查管理员账号和可用令牌，禁止重复初始化 |
| invite | 只补齐缺少的作者账号 |
| import-site | 首次导入，先核对可信历史包及映射 |
| core-upgrade | 核对独立摘要后升级核心 |
| upgrade | 旧卷格式或旧数据库。停服后用对应旧版导出，核对摘要，再用新版恢复到空目录 |
| recover | 检查待处理操作或未完成的卷格式升级，经授权后恢复，再次 inspect |
| verify 或 ready | 核对代次与权限摘要，按当前停写状态继续验收 |

停写由服务器本地管理员执行 pause-writes --token -。它与写操作共享文件锁，保存持久状态并记录审计。停写后拒绝发布、账号及令牌变更，不更新令牌最后使用时间。当前卷仍可读取、验证和导出。切流后只在确认唯一写入节点并获授权时执行 resume-writes --token -。开启旧镜像前须注意旧版不识别新停写标记。

## 备份、导出与恢复

- 备份前提：停写或确认无 pending 操作（`export` 强制检查并持有写锁，pending 或权限变更进行中都会拒绝导出）；**导出前必须通过统一状态校验**，损坏的卷不允许导出。
- `export --dest DIR`：SQLite online backup（非裸文件拷贝）+ packages/ + snapshots/ + current + VOLUME_FORMAT + `backup.json`（含**全卷逐文件 SHA-256 清单**及清单自身校验摘要 `self`，backup.json 的文件清单条目本身除外）。
- `verify-export --dir DIR`：先验 `self`（重算 format/exportedAt/current 的摘要，检查元数据变化）；逐字节核对文件清单（缺失/多余/改动均失败）；然后在备份镜像上运行**同一统一状态校验**（指针、快照内部 registry↔包映射↔包实体、committed_generation、DB↔registry 深度一致性）；空卷（current=null 且无代次）明确允许。
- `restore --dir DIR --dest NEWVOL`：先完整 verify，在同一文件系统的临时目录恢复并复核，最后原子切换到新空目录。不得覆盖运行中的卷或将挂载点本身作为目标。已有账号的恢复卷默认停写。
- 旧备份无法证明包含最新删除/撤销记录时，只允许离线检查，不得直接对外服务；恢复上线前必须补齐可信的最新删除、撤销与永久 ID 占用记录，无法取得就阻断上线。
- SQLite online backup 本身不构成完整备份；完整备份必须含包库、快照、指针与删除记录。

迁移时独立传递 export 输出的 manifestSha256。源机与目标机分别设置 VOLUME、BACKUP、TARGET、SHA。以下命令只用于已授权的迁移窗口，在仓库根执行。备份目录与目标卷不得位于源卷或 Web 根目录。旧版没有持久停写命令时，先停止源服务及所有本地写入，使用同版本导出工具。

~~~sh
python3 -B server/admin.py --volume "$VOLUME" pause-writes --token -
python3 -B server/admin.py --volume "$VOLUME" inspect
python3 -B server/admin.py --volume "$VOLUME" export --dest "$BACKUP"
python3 -B server/admin.py --volume "$VOLUME" verify-export --dir "$BACKUP" --sha256 "$SHA"
~~~

在目标机从独立渠道取得 SHA，先验证，再恢复到尚未使用的目标目录。以将要运行服务的账号执行恢复。容器内操作时挂载目标父目录，不能将目标本身作为挂载点。切换前核对两次 inspect 的 siteId、volumeFormat、current、permissionsSha256、historySha256、版本、待处理数和停写状态。令牌最后使用时间不参与权限摘要。

~~~sh
python3 -B server/admin.py --volume "$TARGET" verify-export --dir "$BACKUP" --sha256 "$SHA"
python3 -B server/admin.py --volume "$TARGET" restore --dir "$BACKUP" --dest "$TARGET" --sha256 "$SHA"
python3 -B server/admin.py --volume "$TARGET" inspect
~~~

容器部署时先创建容器用户可写的独立父目录 TARGET_PARENT。将目标目录命名为 data，恢复后再按[部署说明](../delivery/deployment.md)连接到 Compose。以下命令在目标机使用已验证的镜像和只读导出目录。

~~~sh
docker run --rm --network none --read-only --cap-drop ALL --tmpfs /tmp:rw,noexec,nosuid,nodev,size=32m \
  -v "$BACKUP:/backup:ro" -v "$TARGET_PARENT:/target" --entrypoint python3 "$ACK_REGISTRY_IMAGE" \
  -B server/admin.py --volume /target/data restore --dir /backup --dest /target/data --sha256 "$SHA"
~~~

## 两个时期的回退

- **开放写入前**：可整体切回旧静态站（旧 Nginx 根保留期间）。
- **开放写入后**：旧静态根可能重新暴露已删除包、遗漏新版本，不再是合法回退；仅可使用兼容当前卷格式及权限的镜像，回退前执行 verify-export 级校验，格式不兼容则停服走恢复流程。MVP 不提供任意历史代次回滚命令。

## 卷格式与站点身份

旧卷升级前停服并停用旧 CLI，导出可信备份，按独立摘要验证后在空目录恢复。inspect 只读。新版打开格式 1 时在写锁内先持久化格式 2 和 siteId，再迁移数据库、恢复待完成操作并为已有快照生成带身份的新代次。中断后用同版重开，沿用已分配的 ID。旧镜像和旧 CLI 会拒绝格式 2。不要改回格式标记。升级期间保持停写。首次分配站点 ID 时，代次和 historySha256 会随新快照变化。核对原有包摘要、权限摘要、撤销记录和新站点 ID 后再按授权切流。

普通恢复沿用已有 siteId 和账号权限。若要从备份另建独立站点，须确认所有内容可在新站点公开，并在私有终端执行以下命令。指定已启用的管理员账号，使用独立渠道核验的备份清单摘要。

~~~sh
python3 -B server/admin.py --volume "$TARGET" restore --dir "$BACKUP" --dest "$TARGET" --sha256 "$SHA" --fork-site --admin-id "$ADMIN"
~~~

独立恢复生成新 ID，撤销复制来的全部令牌，给指定管理员签发一次性新令牌。保留项目归属、账号授权和历史，目标保持停写。核对新站点身份、账号及权限后再授权解锁。源卷和备份保持原样。

## 数据库升级

数据库版本 4 增加项目账号授权关系。建表和迁移版本登记在同一事务完成，失败后可重试。原有账号、令牌范围和公开署名保留。旧版协作者仅在拥有者确认转换后改用账号权限。格式 2 隔离旧版运行时。

数据库版本 3 为命名空间增加公开维护者名单。服务打开旧卷时自动升级，默认名单为空。通过元数据接口修改名单时，名单与其他展示信息一起随快照提交和恢复。

## 缓存策略

- registry.json、catalog.json、Profile ZIP、删除响应：`Cache-Control: no-store`；反代不得另行缓存，迁移前清理既有缓存。
- 站点带内容哈希的 JS、CSS、WOFF2 资源使用 `public, max-age=31536000, immutable`。JS 和 CSS 支持 gzip，代理按 `Accept-Encoding` 区分响应。HTML、文件接口和错误响应保持 `no-store`。
- 不承诺清理用户已持有的缓存或离线副本。

### 从静态站切换到服务

1. 暂停发布，列出所有公开域名、历史路径、静态别名、反代和 CDN 缓存。在临时卷上预演，记录一个虚构 Profile 的全部版本下载地址和已缓存响应。
2. 在相同前缀上把整个下载入口交给服务。移除静态 `alias`、`try_files` 和错误页回源。旧地址只能经过服务的当前快照，或直接拒绝。私有包库和旧静态目录均不得公开。保留静态备份供开放写入前的回退。
3. 在反代和 CDN 禁用该前缀的缓存，清除全部旧缓存键，包括历史版本、别名和查询变体。使用独立缓存区或新路径避免重新命中旧缓存。仅对哈希资源例外。确认上游的 `Cache-Control` 原样传递。

独立部署时，Server 和 Site 使用同一个前缀。以下示例放在同一个 server 块内，保留请求路径和查询参数。API、文档、清单及 ZIP 直达 Server，页面和静态资源交给 Site。避免用 ^~ 盖过正则路由。

在两个终端分别运行以下命令，使用已初始化且已导入核心的卷和已构建的站点。

~~~sh
python3 -B -m server.registryd.http --volume "$VOLUME" --port 8080 --prefix /mirror/
python3 -B site/serve.py --port 8081 --prefix /mirror/ --upstream http://127.0.0.1:8080/mirror/
~~~

```nginx
location ~ ^/mirror/(api/|docs/|registry\.json$|catalog\.json$|SHA256SUMS$|(?:core|profiles)/.+\.zip$) {
    proxy_pass http://127.0.0.1:8080;
    proxy_cache off;
    proxy_intercept_errors off;
}

location /mirror/ {
    proxy_pass http://127.0.0.1:8081;
    proxy_cache off;
    proxy_intercept_errors off;
}
```

组合运行时可将整个前缀转给 scripts/serve.py 的监听地址。两种方式都核对首页、目录、详情、静态资源、带认证的作者接口与 ZIP 实际下载。

4. 验证清单、目录和所有 Profile ZIP 的响应头均为 `no-store`。在临时卷删除虚构配置后，从每个入口重试所有历史地址，确认返回 410，旧别名和未知路径返回 404，清单不再列出该 ID。再次请求确认没有旧缓存命中。已有离线安装应仍能解析。
5. 生产切换前核对线上真实路由和清缓存记录。只对已获授权的测试配置执行删除验收。任一路径仍能下载已删包时关闭入口并修复路由，按[回退边界](#两个时期的回退)处理。

## 首次迁移

先在新卷执行 init、invite，准备 owners.json，逐项映射当前 Profile ID 到已有作者账号 ID。使用管理 CLI 执行 import-site --token - --record RECORD --archive ZIP --owners owners.json。原始站点和发布记录须成对校验。导入保留历史 ZIP 字节与迁移关系，禁止在已发布卷重复导入。

## 管理 CLI 参考

真实操作由管理员在私有终端执行。init 和签发命令只显示一次明文令牌，禁止录屏、记录或粘贴到对话。下表的 T 取 -，由 CLI 无回显读取。非交互时拒绝此模式。直接传值兼容旧调用，但会暴露在进程参数中，仅用于临时虚构回归。

```sh
python3 -B server/admin.py --volume <卷路径> <命令>
```

| 命令 | 说明 |
| --- | --- |
| `init [--label N] [--admin-id ID]` | 初始化卷，创建首个管理员；ADMIN_TOKEN 仅打印一次 |
| `inspect [--owners PATH] [--zip PATH]` | 只读预检和迁移摘要 |
| `pause-writes --token T` / `resume-writes --token T` | 管理员持久停写或恢复 |
| `status` | 当前代次、核心/配置版本、pending 数、公开包数 |
| `recover` | 手动执行启动恢复（正常开卷已自动执行） |
| `invite --token T --label N [--account-id ID] [--admin]` | 创建账号，TOKEN 仅打印一次 |
| `freeze --token T --account ID [--unfreeze]` | 冻结/解冻；冻结即撤销其全部令牌 |
| `accounts --token T` | 仅管理员可列出账号 |
| `tokens --token T [--account ID]` | 管理员可查全部或指定账号，普通账号只能查本人，协作者只能查当前令牌 |
| `issue --admin-token T --account ID [--label L]` | 管理员签发账号级令牌 |
| `issue --token T --account ID --namespace ID` | 所有者签发协作者令牌 |
| `revoke (--admin-token T \| --token T) --token-id ID [--reason R]` | 撤销令牌 |
| `core-upgrade --token T --zip PATH` | 经发布引擎导入核心发行包（管理员） |
| `takedown --token T --profile ID [--hard]` | 紧急下架：默认停更，--hard 为删除（管理员） |
| `export --dest DIR [--manifest PATH]` | 导出备份（要求无 pending） |
| `verify-export --dir DIR` | 校验备份镜像 |
| `restore --dir DIR --dest NEWVOL` | 恢复到新空目录 |

## 管理员角色变更

先由另一位有效管理员确认目标账号、当前角色和项目归属。在本机私有终端按下列示例使用远程管理入口。ADMIN_SITE 是当前管理员配置的站点别名。目标账号使用自己的私有终端。提升或降级均须确认目标，不能变更自己或取消最后一位有效管理员。无可用管理员时先保留卷并按恢复流程处理。

~~~sh
python3 -B server/admin.py --site "$ADMIN_SITE" role --account "$ACCOUNT" --role admin --confirm "$ACCOUNT"
~~~

提权和轮换账号级令牌同事务完成，旧账号令牌立即失效。丢失签发结果时，原管理员按操作标识查询，撤销未交付令牌再重签。新管理员用作者工具 configure-site --replace 写回同一账号的本机凭据，并核对 me、本人项目权限和管理查询。复核通过后才停用旧管理员。历史账号、署名和审计保留。

升级前先停写，备份并核对独立摘要，在新卷演练恢复。对照权限摘要、角色、旧令牌、撤销记录和历史包。若已发生业务或权限写入，禁止直接回切旧卷，恢复时使用识别新版授权的镜像。

## 本机远程管理

管理接口默认关闭。按[部署说明](../delivery/deployment.md)启用管理路径和 Registry 的 --admin-api。以受信 HTTPS 清单地址设置 REGISTRY，在维护者本机仓库根运行。管理 API 只代理专用路径，禁止明文 HTTP 和重定向。旧命令用私有终端输入令牌。新版可用 --site "$SITE" 替代 --registry "$REGISTRY" 并省略 --token - 或 --admin-token -，读取[本机凭据](../../skills/api-contract-kit/references/author.md#本机凭据)。签发、邀请和角色变更仅在私有交互终端执行。远程 --registry 和 --site 均只在终端标准错误流显示新令牌，标准输出的 JSON 只含非秘密结果。禁止将明文写入参数、日志或对话。每次写入前记录 CLI 输出的操作标识。仅用虚构材料在隔离环境验证。

~~~sh
python3 -B server/admin.py --registry "$REGISTRY" accounts --token -
python3 -B server/admin.py --registry "$REGISTRY" tokens --token - --account "$ACCOUNT"
python3 -B server/admin.py --registry "$REGISTRY" invite --token - --label '示例作者' --account-id "$ACCOUNT"
python3 -B server/admin.py --registry "$REGISTRY" request-status --token - --request-id "$REQUEST_ID"
~~~

响应丢失后先查询 REQUEST_ID。确认签发已成功但明文丢失时，撤销返回的 TOKEN_ID，再用新标识签发。操作重试使用原 --request-id，不能改变请求内容。最后一个有效管理员令牌不能撤销。冻结会撤销全部令牌，解冻后由管理员重新签发。

~~~sh
python3 -B server/admin.py --registry "$REGISTRY" revoke --admin-token - --token-id "$TOKEN_ID"
python3 -B server/admin.py --registry "$REGISTRY" issue --admin-token - --account "$ACCOUNT"
python3 -B server/admin.py --registry "$REGISTRY" freeze --token - --account "$ACCOUNT"
python3 -B server/admin.py --registry "$REGISTRY" freeze --token - --account "$ACCOUNT" --unfreeze
python3 -B server/admin.py --registry "$REGISTRY" core-upgrade --token - --zip "$CORE_ZIP"
python3 -B server/admin.py --registry "$REGISTRY" takedown --token - --profile "$ID"
~~~

永久操作仅在核对目标并单独授权后执行。撤回指定版本和永久下架均不可恢复。

~~~sh
python3 -B server/admin.py --registry "$REGISTRY" withdraw-version --token - --profile "$ID" --version "$VERSION" --confirm "$ID@$VERSION"
python3 -B server/admin.py --registry "$REGISTRY" takedown --token - --profile "$ID" --hard --confirm "$ID"
~~~

## 测试与验证

服务测试使用 Python 标准库。完整验收和历史兼容回归见[全仓验收](../maintenance/acceptance.md)。

## 撤回与恢复

管理员执行 python3 -B server/admin.py --volume "$VOLUME" withdraw-version --token - --profile "$ID" --version "$VERSION"。逐项核对 registry、catalog、SHA256SUMS、旧 ZIP 和文件预览。已撤回版本返回 410，最新版本回退到剩余版本中的最高版本。全部撤回时移除公开列表和失效迁移关系，保留所有权及 ID，允许授权作者发布新版本。归档版本也可单独撤回。停更仍允许安装，删除则永久退出。

撤回记录和原始字节仍留在受限卷及备份。不要把卷、旧快照或备份挂到静态目录。遇到误发，立即阻断旧入口、清除代理缓存、轮换受影响的凭据，核查已有副本。若旧卷因公开检查无法启动，保持隔离，先在离线副本核实问题。恢复旧备份前须与独立留存的最新删除、撤回、冻结和撤销记录比对，缺少记录时禁止切流。已经下载的副本无法远程禁用。

内部部署使用独立卷、身份、令牌、入口和备份。所有入口都要实施访问控制，包含站点、下载和预览。服务不提供按 Profile 隐藏或可见性开关。
