# api-contract-kit · 接口契约工具箱

api-contract-kit 是面向前后端协作的 Skill。前端可以从页面、业务规则和 Mock 提取接口需求，服务端可以按实际实现编写中文接口文档。双方沿用同一组需求编号，核对覆盖范围、权限、异常处理和变更影响。

## 第一次使用

把[首次安装提示词](docs/prompts/installation.md)交给 Agent，提供你信任的注册表地址。先检查已有安装、候选版本和校验方式，确认后再安装。也可以按[安装指南](skills/api-contract-kit/docs/installation.md)使用已核验的核心 ZIP。

打开目标项目，告诉 Agent 要核对的模块、可用材料和允许写入的位置。没有项目配置时，直接使用通用规则。

### 从源码离线试用

在仓库根用 Python 3.9+ 执行以下命令，生成本地预览包。无需站点或项目配置。

```sh
python3 -B scripts/package_skill.py --candidate
```

使用命令输出的预览目录，在该目录核对 SHA256SUMS 中的核心 ZIP 摘要，解压到空目录。将解压后的 SKILL.md 完整路径和[试用材料](skills/api-contract-kit/docs/smoke-test.md)中的任务交给 Agent，要求只读分析。预览包摘要用于检查本地构建结果。正式安装按[安装指南](skills/api-contract-kit/docs/installation.md)核验来源。

## 让项目经验在双端复用

项目方把接口约定、证据入口和常见例外整理为 Profile。前端可以只用自己的配置，也可以参考多个服务的配置。服务端同样可以参考前端或其他服务。主 Profile 和协作 Profile 都可省略。

例如，预约页面收到“已受理”后显示“取消成功”。前端规则可以帮助核对页面状态，预约服务和名额服务的规则可以帮助核对终态、超时重试及名额归还。缺少实现证据时，Skill 会标出仍需确认的问题。参阅[多项目协作示例](docs/skill/profile-composition.md)。

## 常用任务

| 目标 | 入口 |
| --- | --- |
| 提取需求、编写契约、审查或分析变更 | [使用指南](skills/api-contract-kit/docs/usage.md) · [任务提示词](skills/api-contract-kit/docs/prompts.md) |
| 管理版本和项目配置 | [安装、选择与回滚](skills/api-contract-kit/references/management.md) |
| 创建、发布和维护 Profile | [制作指南](skills/api-contract-kit/references/builder.md) · [作者指南](skills/api-contract-kit/references/author.md) |
| 运行注册表与站点 | [Server](server/README.md) · [Site](site/README.md) · [部署、换机与源站核验](docs/delivery/deployment.md) |
| 维护仓库、测试和交付 | [文档导航](docs/README.md) · [全仓验收](docs/maintenance/acceptance.md) |

项目方独立维护 Profile，部署站管理发行。同一注册表的多个域名和 IP 共享站点身份，作者按[本机凭据](skills/api-contract-kit/references/author.md#本机凭据)绑定一个账号。公开源码仅收通用工具与文档。内部共享使用独立受限部署。参阅[贡献说明](CONTRIBUTING.md)和[安全说明](SECURITY.md)。

## 许可

本仓库的 Skill、Server、Site、共享契约、维护工具和文档采用 [MIT 许可](LICENSE)。第三方依赖和字体沿用各自的许可。项目方独立发布的 Profile 由作者声明许可。
