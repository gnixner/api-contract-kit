# Registry Server

独立服务只依赖 Python 3.9+ 标准库和支持 flock 的本地文件系统。运行时使用 registryd/、admin.py 和独立数据卷。服务负责账户、授权、校验、版本、目录、文件及下载。站点通过只读接口访问公开数据。

## 本机运行

在仓库根准备可信核心 ZIP，核对独立摘要。管理员在私有交互终端运行初始化，首个令牌只显示一次。后续使用 --token - 或 --admin-token - 无回显输入。勿将真实令牌传入命令参数、日志或对话。

~~~sh
VOLUME=$(mktemp -d)/registry
python3 -B server/admin.py --volume "$VOLUME" init --label 管理员
python3 -B server/admin.py --volume "$VOLUME" core-upgrade --token - --zip "$CORE_ZIP"
python3 -B server/admin.py --volume "$VOLUME" inspect
python3 -B -m server.registryd.http --volume "$VOLUME" --port 8080
~~~

访问 http://127.0.0.1:8080/registry.json 核对核心版本和 siteId。多入口共用站点身份，换机保留 ID。旧卷先按[卷格式与站点身份](../docs/server/operations.md#卷格式与站点身份)演练升级。默认只提供 API 与下载，HTML 由[站点](../site/README.md)提供。服务支持 --prefix，反代保留前缀。线上由反代终止 TLS，禁用动态缓存。一个卷只运行一个服务实例，管理 CLI 共享写锁。

管理 API 默认关闭。按[部署说明](../docs/delivery/deployment.md)设置 HTTPS 反代并启用 --admin-api 后，按[本机远程管理](../docs/server/operations.md#本机远程管理)使用远程 CLI。inspect 只读，status 会打开引擎并执行恢复。换机时先停写再导出，恢复卷默认停写。

使用 invite 邀请作者。作者在自己的项目目录制作包，按[作者指南](../skills/api-contract-kit/references/author.md)发布。公开站只接受获准公开的内容。内部需求通过独立部署及入口访问控制解决，禁止共用卷、账号、令牌与缓存。

## 验证与运维

~~~sh
python3 -B scripts/acceptance.py --module server
docker build -f server/Dockerfile -t api-contract-kit-registry:local .
~~~

[接口契约](../docs/server/api.md) · [运维与恢复](../docs/server/operations.md) · [服务专项验收](../docs/server/acceptance.md) · [完整验收](../docs/maintenance/acceptance.md)
