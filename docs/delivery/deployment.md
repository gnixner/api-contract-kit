# 部署说明

## 注册表服务

按[服务说明](../../server/README.md)创建独立卷并导入可信核心，按[站点说明](../../site/README.md)构建只读站点。服务与站点独立运行。生产反代按路径将写入、账号接口和下载转给服务，页面和静态资源转给站点。对外前缀一致，服务卷只由 Server 持有。公开站只接收获准公开的信息。内部场景使用独立部署与访问控制。

迁移前备份完整站点，逐项确认历史包、归档版本、迁移关系和所有者映射。用管理 CLI 在空卷执行 import-site，核对所有摘要及历史版本。先演练，再按[运维说明](../server/operations.md)切流并清理旧缓存。新增配置由作者直接发布。已发生写入的站点不得回切旧静态根。

## 容器候选

在私有终端使用新卷和隔离网络。核心导入只读挂载可信 ZIP。以下示例用独立容器，宿主只开放本机端口。

~~~sh
docker build -f server/Dockerfile -t api-contract-kit-registry:local .
docker build -t api-contract-kit-site:local site
docker network create registry-demo-net
docker volume create registry-demo
docker run --rm -it -v registry-demo:/data --entrypoint python3 api-contract-kit-registry:local -B server/admin.py --volume /data init
docker run --rm -it -v registry-demo:/data -v "$CORE_ZIP:/input/core.zip:ro" --entrypoint python3 api-contract-kit-registry:local -B server/admin.py --volume /data core-upgrade --token - --zip /input/core.zip
docker run --rm --name registry-demo-server --network registry-demo-net -v registry-demo:/data -p 127.0.0.1:8080:8080 api-contract-kit-registry:local
~~~

CORE_ZIP 使用已校验的独立核心包绝对路径。另开终端启动无卷站点。

~~~sh
docker run --rm --network registry-demo-net -p 127.0.0.1:8081:8081 api-contract-kit-site:local --upstream http://registry-demo-server:8080/
~~~

核对两个入口，重启后检查清单、目录及旧下载路径。

## 历史静态站点

仅用于既有静态分发和离线回归。用可信记录和原始 ZIP 生成增量快照。仅更新核心时省略最后两个参数。首次空站点使用 --initial。

~~~sh
python3 -B scripts/package_skill.py
python3 -B scripts/build_site.py --previous-release "$RECORD" --previous-zip "$ARCHIVE" --profile-zip "$ZIP" --sha256 "$SHA256"
python3 -B scripts/check_docs.py --site "$SITE"
~~~

SITE 为脚本输出的快照目录。核对历史版本和独立摘要，完整 ZIP 独立备份。得到部署授权后在同一文件系统暂存、校验 SHA256SUMS，再切换整个目录。若必须逐文件上传，先传新包，再传摘要，最后原子切换 registry.json。静态站点不支持在线撤回。发布记录和线上校验见[发布与恢复](release-lifecycle.md)。
