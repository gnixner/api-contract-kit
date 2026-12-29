# 发布记录、备份与恢复

受限维护库的 Git 保存源码与 releases/<release-id>.json；下载站保存不可变版本包及当前索引；独立备份保存原始完整站点 ZIP 和 SHA256。dist 只保存临时输出。服务器不负责保存源码，本机安装回退与站点回退分别处理。

记录格式为 schemaVersion=1，字段包括 id、sourceCommit、sourceStatus、previousRelease、coreVersion、profiles、archive（原文件名和 SHA256）、registrySha256、packages（全部不可变版本包的路径和 SHA256）、deployment。built 只表示本地已校验；verified 表示在 verifiedAt 对 baseUrl 的全部文件核验通过，不保证服务今后一直可用。记录不包含凭据或本机绝对路径。

## 构建与登记

1. 完成源码验证，在获得提交授权后提交源码。发行记录关联实际参与构建的完整 commit；生成记录不会替你提交、打标签或验证脏工作区来源。维护者应对构建源码与提交一致性负责。
2. 从独立备份取上一版完整站点 ZIP，并使用 Git 记录校验。不要从源代码重建旧 ZIP 来冒充原包。只有在线版本 ZIP 而没有完整站点包时，停止并恢复备份，当前命令不自动重建或抓取站点。
3. 构建时使用 --previous-release RECORD --previous-zip ZIP，替代必须常驻的 --previous 目录。只有首次空站点使用 --initial。构建失败不应切换线上清单。
4. 使用 record 生成待发布记录，显式关联前一记录。它验证包内清单和全部包摘要，并阻断历史包删除或改写。命令以独占创建方式写记录，不覆盖同 ID。查看差异后按提交授权规则纳入 Git。

下面的值是参数，执行前替换为实际版本；SOURCE_COMMIT、RELEASE_ID、SITE_ZIP 和独立备份位置均由维护者确定。

```sh
python3 -B scripts/release_tool.py verify --record PREVIOUS_RECORD --archive PREVIOUS_SITE_ZIP
python3 -B scripts/build_site.py --previous-release PREVIOUS_RECORD --previous-zip PREVIOUS_SITE_ZIP --profile-zip PROFILE_ZIP --sha256 PROFILE_SHA256
python3 -B scripts/release_tool.py record --id RELEASE_ID --archive SITE_ZIP --source-commit SOURCE_COMMIT --previous-record PREVIOUS_RECORD
```

只更新 Profile 且本地核心包已清理时，构建器会从可信基线取回同版本原始核心 ZIP，并核对当前核心源码生成的文件清单、内容及 manifest 是否一致；忽略 ZIP 平台、压缩和时间等封装元数据差异，通过后将原始 ZIP 字节恢复到 dist/<版本>/。源码已变但未升版本则阻断，不能静默沿用旧包。若本地已有核心包，仍按原流程检查包摘要及同版本冲突。核心升级时先运行 package_skill.py 生成新版本。

同一轮更新多个 Profile 时，后续构建使用本轮刚生成的 --previous 临时目录。--previous-release 和 --previous-zip 必须成对传入，与 --initial、--previous 互斥。仅更新核心时省略 Profile 参数。

## 上传、验收与备份

按[静态部署步骤](deployment.md#历史静态站点)上传。然后执行：

```sh
python3 -B scripts/release_tool.py confirm --record RELEASE_RECORD --archive SITE_ZIP --base-url HTTPS_STATIC_BASE
```

confirm 只读下载，不上传；要求 HTTPS，逐文件与原始包比对，全部成功才更新 Git 工作区里的 deployment 状态。失败保留旧记录。明确提交验收记录需要另行授权；发布标签也须显式授权，不能移动已有标签。站点地址只允许公开静态源，不能包含凭据。

将完整站点 ZIP、它的 .sha256 以及对应 JSON 记录复制到独立备份位置，复核 SHA256。备份目录可由维护者选择，不写入公共配置。ZIP 不进入普通 Git。下载站历史包仍应保留，但不作为唯一备份；本地未完成独立备份前保留原始包。

## 恢复及版本回溯

```sh
# 目标必须不存在；只恢复到本机，不部署
python3 -B scripts/release_tool.py restore --record RELEASE_RECORD --archive ORIGINAL_SITE_ZIP --destination NEW_STAGE_DIRECTORY
```

restore 先验证 Git 记录摘要，再校验包内清单、路径和全部版本包，拒绝重复路径、软链接、路径逃逸及超限包；不会覆盖已有目录。输出目录可直接作为旧式 --previous 基线，也可用于站点恢复。

查看历史实现使用记录中的 sourceCommit。站点回退先下载备份并核验，再恢复对应 SHA256SUMS 与 registry.json，保留后续版本 ZIP，不覆盖同版本不同内容。回退站点后记录新的操作时间和恢复对象，不篡改历史验收时间；不要用新构建记录伪装一次回退。若未来要从旧版分叉再次发布，仍应以上次完整历史为基线避免丢包。

站点回退不自动改变已安装版本；Profile 使用 use/rollback，核心使用完整安装备份恢复，参见 [安装管理](../../skills/api-contract-kit/references/management.md)。Git 源码可回溯，但重新构建是否字节相同必须实测，不能假定。

## 临时产物清理

```sh
# 默认预览：候选目录及中间快照；不删除发行 ZIP、核心包和业务附件
python3 -B scripts/release_tool.py clean
# 确认列表后删除这些临时项
python3 -B scripts/release_tool.py clean --apply
```

整目录清理需先将 dist 全部内容备份到项目外的独立目录；本轮旧业务附件也须保留。工具只检查，不替你创建备份。BACKUP_DIRECTORY 是 dist 内容的备份根，而非它的父目录。

```sh
python3 -B scripts/release_tool.py clean --all --backup-dir BACKUP_DIRECTORY
python3 -B scripts/release_tool.py clean --all --backup-dir BACKUP_DIRECTORY --apply
```

完整清理逐文件核对备份内容与 SHA256；备份缺失、内容不同、备份位于 dist 内或有软链接时阻断。清理仅作用于当前仓库的 dist，不触碰备份、Git 记录、源码或宿主安装。普通清理只删白名单临时目录；不推断陌生文件可以删除。不自动移动既有业务交接件。

清理不得与构建并行执行；检测到 .build-* 或 .site-* 暂存目录会阻断。中断遗留的暂存目录也不能自动认定可删，先确认构建已停止，再核查处理。
