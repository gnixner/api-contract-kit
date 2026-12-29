# 注册表服务专项验收

独立模式检查引擎、CLI 和 HTTP，不要求前端构建。涉及页面、作者指南或原始客户端时按[全仓验收](../maintenance/acceptance.md)运行。手工联调只用临时卷、虚构账号和本机端口。

~~~sh
python3 -B scripts/acceptance.py --module server
~~~

## 按改动选择检查

[按模块选择检查](../maintenance/acceptance.md#按改动选择检查)。涉及公开内容门禁时，直接上传被拒后核对 422、规则位置、当前代次、包库、版本记录与旧包下载。

## 交互验收

见[站点交互验收](../site/acceptance.md#交互验收)。

## 独立服务与站点联调

先按[站点说明](../../site/README.md)准备前端依赖，设置 CORE_ZIP 为可信核心包的绝对路径并核对独立摘要。使用新临时卷和空闲本机端口，按[服务说明](../../server/README.md)初始化。管理员在私有终端接收一次性令牌，并在提示时无回显输入。Agent 仅在临时卷使用虚构令牌。

~~~sh
pnpm --dir site build
VOLUME=$(mktemp -d)/registry
printf "%s\n" "$VOLUME"
python3 -B server/admin.py --volume "$VOLUME" init --label 管理员
python3 -B server/admin.py --volume "$VOLUME" core-upgrade --token - --zip "$CORE_ZIP"
python3 -B -m server.registryd.http --volume "$VOLUME" --port 8080
~~~

另开终端，在仓库根启动只读站点。

~~~sh
python3 -B site/serve.py --upstream http://127.0.0.1:8080/ --port 8081
~~~

浏览器访问 http://127.0.0.1:8081/ ，作者操作使用 http://127.0.0.1:8080/registry.json 。独立 Server 的首页返回 404。使用反代时按[路由与缓存策略](operations.md#缓存策略)设置同一前缀。若选择组合运行，停止独立实例，使用 python3 -B scripts/serve.py --volume "$VOLUME" --port 8081 提供页面和 API。

在另一个终端将 VOLUME 设为本次临时卷路径，执行 `python3 -B server/admin.py --volume "$VOLUME" invite --token - --label 预约作者`。按[接口契约](api.md)提交虚构 Profile ZIP。每次新操作使用新幂等键，重试沿用原键。

1. 首发返回 201，重复提交返回相同操作号。浏览目录，用正文中的中文词搜索，打开详情并核对版本和兼容区间。
2. 所有者签发协作者令牌。协作者更新版本成功，删除返回 403。停更后站点标记已停更，安装仍可用。
3. 在临时安装中配置本机 registry，执行 install、check、update、resolve。用当前核心执行 resolve-set --plan 和仅协作解析，核对停更状态。原始 1.4.0 包的自动化演练见 server/tests/test_http.py。
4. 所有者确认删除后，旧下载地址均返回 410，未知路径返回 404。刷新目录，旧 ID 详情提示已删除。原有离线副本仍可解析。同名新配置使用新 ID。
5. 按[运维说明](operations.md)导出并校验备份，恢复到新目录。检查已删除 ID 和已撤销的令牌仍然失效。上线前须核对最新删除和撤销记录。
6. 按[缓存策略](operations.md)在临时反代预热两版 Profile ZIP，切换为服务路由后核对禁止缓存、历史地址 410 和旧别名 404。生产入口另行验收。

## 容器候选

见[独立镜像与容器联调](../delivery/deployment.md#容器候选)。

## 公开边界验收

见[公开边界验收](../maintenance/acceptance.md#公开边界验收)。
