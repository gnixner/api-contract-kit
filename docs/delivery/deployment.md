# 部署说明

## 选择部署路径

在仓库根准备镜像、模板与可信材料。目标服务器使用独立目录和本地文件系统。以下命令以 Bash、Docker Compose v2、Linux Docker 宿主及已有 Nginx 为例。所有环境变量只在本次运维终端设置。命令会在新目录创建文件并启动容器，切换前另行核对目标和授权。不要将真实环境配置、账号资料、原始 ZIP 或备份提交到公开仓库。

| 场景 | 数据准备 |
| --- | --- |
| 新建注册表 | 初始化空卷并导入可信核心 |
| 旧静态站首次接入 | 初始化空卷，邀请作者，导入历史站点并升级核心 |
| 已有服务迁移 | 使用完整导出恢复到新卷，保留身份、令牌状态、历史和永久占用记录 |

## 准备镜像和目录

确认目标架构与镜像一致，文件系统支持 flock、SQLite WAL、原子重命名和目录 fsync。检查磁盘余量、证书、域名解析、内网实际来源、现有下载路径和 Nginx 配置。使用独立项目名，禁止共用注册表数据卷。旧站保留现有镜像和原始发行材料。仅在新建部署或经批准升级时构建候选镜像。旧版本镜像必须按实际启动参数部署，不能直接使用新版管理开关。

~~~sh
export ACK_PROJECT=api-contract-kit
export ACK_PREFIX=/mirror/
export ACK_REGISTRY_IMAGE=api-contract-kit-registry:local
export ACK_SITE_IMAGE=api-contract-kit-site:local
export ACK_ADMIN_MODE=--no-admin-api
docker build -f server/Dockerfile -t "$ACK_REGISTRY_IMAGE" .
docker build -t "$ACK_SITE_IMAGE" site
docker image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}} {{.Config.User}}' "$ACK_REGISTRY_IMAGE" "$ACK_SITE_IMAGE"
~~~

跨主机传输镜像时使用已验证的镜像仓库摘要或离线镜像归档，目标机重新核对镜像 ID 与架构。镜像和核心 ZIP 各自独立验真。下列 ROOT 是源码根，DEPLOY 是目标机新目录。按实际环境赋值。示例地址为文档占位符。

~~~sh
ROOT=$PWD
DEPLOY=/srv/api-contract-kit
DOMAIN=registry.example.test
IP=192.0.2.42
NETWORK=192.0.2.0/24
umask 077
mkdir "$DEPLOY"
cp deploy/compose.yaml "$DEPLOY/"
cd "$DEPLOY"
mkdir -m 0700 data input
docker compose config --quiet
docker run --rm --network none --entrypoint id "$ACK_REGISTRY_IMAGE"
~~~

在目标机按镜像实际 UID、GID 设置 data 的写权限和 input 的读取权限。官方镜像使用 nobody，示例为 65534。以下在有权限的管理终端执行。外层目录仅限运维人员访问。只将操作所需的可信文件放入 input，核对独立摘要后再挂载。禁止挂载整个仓库。

~~~sh
chown 65534:65534 data
chgrp 65534 input
chmod 0750 input
docker compose run --rm --no-deps --entrypoint python3 registry -B -c 'import os; assert os.access("/data", os.W_OK) and not os.listdir("/data")'
~~~

上一步只用于初次空卷。管理命令在部署目录执行，临时容器只挂载自身卷和只读输入。真实令牌仅在私有终端无回显输入。以下函数不保存令牌。

~~~sh
ack_admin() {
  docker compose run --rm --no-deps --entrypoint python3 \
    -v "$PWD/input:/input:ro" registry -B server/admin.py --volume /data "$@"
}
ack_admin inspect
~~~

## 新建与首次导入

先将可信核心包放入 input/core.zip，确保容器用户可读。只有检查结果为空卷时才执行 init。安全保存唯一一次显示的管理员令牌。首次静态导入先执行下一段，随后再升级核心。已有注册表直接跳到[换机迁移](deployment.md#换机迁移)。

~~~sh
ack_admin init --label '站点管理员' --admin-id registry-admin
ack_admin inspect
~~~

静态站点使用原始 record.json、history.zip 和 owners.json。所有者映射按活动 Profile ID 指向已存在的有效账号 ID，允许兼任管理员，例如 `{"sample":"author-one"}`。每位作者只创建一次，分别保管一次性令牌。中途失败时先 inspect，按缺失步骤继续。

~~~sh
ack_admin invite --token - --label '示例作者' --account-id author-one
ack_admin inspect --owners /input/owners.json --zip /input/core.zip
ack_admin import-site --token - --record /input/record.json --archive /input/history.zip --owners /input/owners.json
~~~

新建站和首次导入均在升级前检查目标版本。若历史站已含同一核心版本，核对摘要后跳过。成功时应看到目标版本、预期的作者归属、零待处理操作。

~~~sh
ack_admin inspect --zip /input/core.zip
ack_admin core-upgrade --token - --zip /input/core.zip
ack_admin inspect --zip /input/core.zip
~~~

## 换机迁移

保留原域名、前缀和服务版本。不同入口核对同一 siteId。升级旧卷或另建独立站点时按[卷格式与站点身份](../server/operations.md#卷格式与站点身份)处理。先演练再执行正式迁移。不同主机的文件锁互不共享，迁移期间只允许一个可写卷。目标机使用空目录，禁止重复初始化和重新导入历史。当前模板面向新版 Server。旧版迁移时沿用原有 Compose 启动参数，并使用对应版本的恢复工具。

1. 源站关闭作者和管理写入口，等待在途请求结束。新版使用本地停写命令，旧版先暂停 CLI、停止 Registry 并在离线窗口导出。旧版停写需要运维人员保持隔离。核对待处理操作为零。记录源站原有模式，明确谁负责切流和解锁。
2. 将完整导出经受限通道传输到目标机，另通过可信渠道传递 backup.json 的 SHA-256。导出包含数据库、快照、包库、当前指针和卷格式。令牌明文无需传输。只读检查应核对业务及权限摘要，而非仅看代次。
3. 目标机验证清单后恢复至新的空卷。目标保持停写。检查镜像兼容性、属主、权限和所有权。核对最新删除、撤回、冻结、撤销、永久 ID 占用记录。缺少可信记录时禁止上线。
4. 用临时受信解析将原域名指向新机，保留 TLS 校验，完成下文源站核验。切换内网解析或代理上游，复核正式入口。只有明确授权写入才解除目标停写，旧机保持停写。
5. 原 IP 地址若不能保留，应先验证旧来源和新站包摘要。已安装配置按完整 URL 绑定来源，不能直接改写记录。保留旧地址只读转发，或按[同一注册表换址](../../skills/api-contract-kit/references/management.md#同一注册表换址)迁移。失败时保留原版本锁。

导出与恢复的操作命令见[运维与恢复](../server/operations.md)。切换前失败时保持目标隔离，确认未写入后才可恢复源站原模式。目标已经写入时，按相同流程反向迁移最新状态，不能直接使用过期的卷或静态目录。

## 启动与反代

在部署目录启动两个服务。无宿主端口映射，Registry 只挂载 data，Site 只读访问 Registry。核对内部网络和容器状态。

~~~sh
docker compose up -d --no-build --pull never
docker compose ps
docker network inspect "${ACK_PROJECT}_backend" --format '{{.Internal}}'
python3 -B "$ROOT/scripts/render_proxy.py" --project "$ACK_PROJECT" --prefix "$ACK_PREFIX" \
  --domain "$DOMAIN" --ip "$IP" --network "$NETWORK" > api-contract-kit.conf
~~~

模板默认只读，生成一个 server 上下文的 include。HTTPS 域名、HTTP IP 与默认主机均引用它。域名和 IP 必须是各自虚拟主机的主 server_name。核对 Nginx 实际识别的来源地址。仅当确认可信代理链时才使用代理提供的地址。

备份原配置和静态目录。将生成的配置和仓库 LICENSE 分别放入 Nginx 可读的 /etc/nginx/snippets/api-contract-kit.conf 和 /etc/nginx/snippets/api-contract-kit.LICENSE。已有共享 server 配置只需加入一行 `include /etc/nginx/snippets/api-contract-kit.conf;`。若各虚拟主机独立维护，应分别引用同一文件。禁止让旧路径通过静态目录或错误页绕过服务。

以下示例使用既有 nginx 容器。已接入项目网络时跳过 connect。先在隔离实例测试配置和权限，再经授权执行切换。

~~~sh
docker network connect "${ACK_PROJECT}_backend" nginx
docker exec nginx getent hosts "${ACK_PROJECT}-site-1"
docker exec nginx nginx -t
docker exec nginx nginx -s reload
~~~

核对两个入口、网段外拒绝、默认主机拒绝、Authorization 拒绝、无斜杠跳转和其他业务路由。只读模式全部转给 Site。授权后才使用 --author 或 --admin 生成对应的 HTTPS 路由。任一模式启用时，单独代理 api/v1/me 供身份查询。只读模式不暴露身份接口。管理员接口还需显式设置 ACK_ADMIN_MODE=--admin-api 并更新 Registry。HTTP IP 始终只读。将旧静态目录移出 Web 根目录，确认历史路径与缓存无旁路。参考[运维说明](../server/operations.md)的回退边界。

## 源站核验

从仓库根执行。使用经过独立核验的历史发行记录和原始站点 ZIP，加上所有增量核心和 Profile ZIP。新站可只提供 --core-zip 和所需的 --profile-zip。每种新增 ZIP 参数可重复。完整包集必须与实际可下载版本一致。对可信材料中已撤回或删除的版本，按授权记录逐项提供 --retired 相对路径，工具要求旧地址返回 410 且禁止缓存。

~~~sh
python3 -B scripts/verify_origin.py --registry "https://$DOMAIN${ACK_PREFIX}registry.json" \
  --registry "http://$IP${ACK_PREFIX}registry.json" --allow-http \
  --record "$RECORD" --archive "$ARCHIVE" --core-zip "$CORE_ZIP" \
  --site-dist "$SITE_DIST" --license LICENSE
~~~

RECORD、ARCHIVE、CORE_ZIP 和 SITE_DIST 分别指向可信记录、配套原始站点 ZIP、新核心和可信前端构建目录。单入口验收省略另一地址及不需要的 --allow-http。工具仅读取指定站点，不安装或写回发行记录。输出包括代次、包数、页面数、入口数、许可检查和清单摘要。若核验中途发生更新，待代次稳定后重试。

核对网页交互、源码切换和临时安装的 configure、install、resolve、check。区分网络不可达、TLS 失败、访问拒绝与内容错误。网络失败时先在同一终端核对实际解释器、代理和内网可达性，再判断服务状态。启用作者或管理入口时，只使用用户确认的 HTTPS 地址，核对 me 与公开清单的 siteId。现场记录真实地址和摘要仅保存在受限运维目录。

## 历史静态站点

仅用于既有静态分发和离线回归。用可信记录和原始 ZIP 生成增量快照。仅更新核心时省略最后两个参数。首次空站点使用 --initial。

~~~sh
python3 -B scripts/package_skill.py
python3 -B scripts/build_site.py --previous-release "$RECORD" --previous-zip "$ARCHIVE" --profile-zip "$ZIP" --sha256 "$SHA256"
python3 -B scripts/check_docs.py --site "$SITE"
~~~

SITE 为脚本输出的快照目录。核对历史版本和独立摘要，完整 ZIP 独立备份。得到部署授权后在同一文件系统暂存、校验 SHA256SUMS，再切换整个目录。若必须逐文件上传，先传新包，再传摘要，最后原子切换 registry.json。静态站点不支持在线撤回。发布记录和线上校验见[发布与恢复](release-lifecycle.md)。
