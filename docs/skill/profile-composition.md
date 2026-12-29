# 多项目如何共用 Profile

前端和服务端各自维护本项目的规则。核对一条接口时，任一方都可以参考另一方的 Profile。通用规则始终生效，主 Profile 可选零或一个，协作 Profile 可选零到多个。

本页用虚构预约项目说明如何选择材料和解释结论。绑定格式、选择顺序与冲突处理见[配置规范](../../skills/api-contract-kit/references/profile-spec.md)，安装与版本管理见[管理说明](../../skills/api-contract-kit/references/management.md)。

## 1. 产品原则

用户取消预约后，希望知道预约是否已取消、名额是否已归还。前端调用预约服务，预约服务再调用名额服务。预约服务对前端是提供方，对名额服务是消费方。

假设收到以下材料。页面 Mock 在收到“已受理”时显示“取消成功”。预约处理函数按当前账号查询预约，受理后发起名额归还。名额服务有失败分支，现有材料缺少终态查询和重复归还的处理证据。

| 本次选择 | 可核对的内容 | 本次新增的判断 |
| --- | --- | --- |
| 通用 | 页面、Mock 和已提供的实现 | 需求 R-01 要求用户能看到最终结果。受理只证明请求已接收，终态仍待确认。 |
| 仅主 | 前端配置 booking-web 约定处理中状态要保留 | 对照页面代码检查是否提前显示成功，补受理后刷新页面的用例。 |
| 仅协作 | 预约配置 booking-api 约定按账号核对权限，名额配置 capacity-api 要求检查重复归还 | 增加跨账号取消、超时后查结果和重复请求的核对。缺少实现证据时保留待确认。 |
| 主与协作 | 三方配置和调用链 | 将页面状态、预约受理和名额归还合并验收。名额归还失败时，前端如何获知最终结果仍需双方确认。 |

只有页面和 Mock 时，先交付需求和待补证清单。其他证据到位后再核对实现。每个配置提供的约定都要回到相应代码或协议验证。

## 2. 项目绑定与本次选择

以下示例是前端项目的候选配置。临时使用某个服务时无需修改绑定。项目 Agent 根据目标仓库规范规划补充文件的位置和名称，获准后再写入。

~~~json
{
  "schemaVersion": 2,
  "primary": {"id": "booking-web", "version": "1.0.0"},
  "peers": [{"id": "booking-api", "version": "1.1.0"}, {"id": "capacity-api"}]
}
~~~

### 选择顺序

- 只核对前端状态展示时，用主配置即可。
- 用户明确要求“只参考预约服务”时，仅加载 booking-api。
- 追加名额服务时，核对已选成员的实际版本和摘要。未参与本次调用的候选无需读取。
- 预约服务编写契约时，可把 booking-api 作为主配置，按需参考前端和名额服务。主配置随当前项目变化。

### 缺失和冲突

若名额配置缺失，仍可核对预约权限和页面展示。依赖名额规则的重试判断暂停，列出缺失材料。若两端对“受理”有不同解释，分别记录各自的配置、版本、原文和实现位置，交相关负责人确认。无效绑定或核心完整性检查失败时停止解析。

## 3. Skill 如何交付

按需求编号组织文档，逐项记录调用关系、证据和缺口。R-01 只有一条需求，覆盖两次调用。前端报告侧重用户能看到的状态和恢复路径，服务端契约说明对外承诺和下游失败的影响。

| 调用 | 依据 | 结论 |
| --- | --- | --- |
| 前端 → 预约 | 页面把受理显示为成功，处理函数检查当前账号 | 检查跨账号请求和受理后页面状态。 |
| 预约 → 名额 | 名额归还有失败分支，未提供重复提交证据 | 确认超时后的查询方式和重试条件。 |
| 整体 | 缺少终态来源 | 暂不能确认完整覆盖。补充名额恢复失败时的预约状态及用户提示。 |

更多示例见[随包使用指南](../../skills/api-contract-kit/docs/usage.md)。

## 4. 管理工具与兼容

从已安装的 Skill 根目录执行。将 PROJECT_ROOT 替换为目标项目根路径。以下命令只读取本机配置和项目声明。

~~~sh
python3 scripts/manage.py resolve-set --project "$PROJECT_ROOT" --plan
python3 scripts/manage.py resolve-set --project "$PROJECT_ROOT" --generic
python3 scripts/manage.py resolve-set --project "$PROJECT_ROOT" --primary booking-web
python3 scripts/manage.py resolve-set --project "$PROJECT_ROOT" --peer booking-api --peer capacity-api
python3 scripts/manage.py resolve-set --project "$PROJECT_ROOT" --primary booking-web --peer booking-api --peer capacity-api
~~~

先用 --plan 查看声明，再按任务任选一条解析命令。核对实际成员、版本、来源、摘要和 issues。未安装的配置须另行确认后安装。旧绑定与无脚本读取方式见[配置规范](../../skills/api-contract-kit/references/profile-spec.md)。

## 5. 组件职责

各项目分别维护自己的规则。注册表管理独立版本、权限和发行，站点展示各版本的适用范围。项目绑定和本次选择由本地 Skill 解析，组合无需新增联合包。项目方制作配置时参考[交付指南](../profile/contribution.md)。

## 6. 实施与验收

用同一份材料逐项对照四种选择，检查每条新增结论是否有证据、未选规则是否混入、锁定版本是否一致。涉及更新时复查人工说明和重复执行差异。具体检查见[全仓验收](../maintenance/acceptance.md)。
