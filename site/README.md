# api-contract-kit 站点

作者指南随 Skill 版本分发，1.7.0 起从核心文件视图打开 references/author.md，或按制作指南的包内链接阅读。完整验收通过 `python3 -B scripts/acceptance.py` 运行，详见[全仓验收](../docs/maintenance/acceptance.md)和[站点专项验收](../docs/site/acceptance.md)。

首页介绍 Skill 的使用场景，首次使用提示词自动带入本站 registry.json 地址，引导 Agent 先检查环境，取得联网、下载及安装授权，核对独立摘要后再安装。项目配置目录在 profiles/，详情在 profiles/{id}/，使用指南在 core/，通过 doc 参数打开安装说明、任务提示词或 SKILL.md。所有地址相对于服务前缀，旧首页的 #id 和 #core 书签会跳转至相应页面。

站点以 api-contract-kit Skill 为主体。首页用订单取消说明前端、订单服务和库存服务如何共享规则。详情页提示词引导 Agent 根据任务选择主 Profile 和协作 Profile。品牌链接返回 Skill 首页，顶部的 + Profiles 打开扩展目录。

## 页面加载

首屏使用服务端已有的页面数据。首页直接显示版本和下载信息。Profile 索引从第一帧预留筛选区和结果计数，普通访问先显示卡片概要，再在原卡片内补齐拥有者、特性和标签。带筛选条件的地址只展示匹配结果。目录数据读取失败时可重试或查看全部概要。

Profile 详情、Skill 指南和文件页共用阅读器。首屏复用回应中的文件列表和正文，提前准备当前文件需要的模块。Markdown 正常加载时直接显示预览，脚本显示源码。切换时保留已读内容直到新页面就绪。入口脚本或格式化模块不可用时保留原文阅读入口。无脚本模式可直接阅读目录和原文。

首页的下载链接和可复制的 SHA-256 来自 registry.json 中同一版本的记录。安装前请用可信渠道提供的摘要核对下载文件。

目录通过 catalog.json 搜索名称、拥有者、维护者、标签和正文节选。筛选条件包括关键词 q、标签 tag、兼容 Skill 版本 compatible 和维护状态 status。条件随详情链接传递，返回目录或刷新后恢复。兼容版本筛选选择满足条件的最新配置版本。每份文档最多索引 64 KiB，每个 Profile 最多 256 KiB，目录总量上限 16 MiB。详情直接从对应版本的公开 ZIP 读取全文。

目录将正常发布的 Profile 排在停更项前，停更项仍可安装。卡片显示拥有者和 PROFILE.md 的「特性」，旧包缺少该段时提取适用说明。详情同时展示服务端登记的维护者，缺少公开信息时显示「未公开」。正文索引来自最新版本，筛选命中历史版时提示查看该版本详情，并标明最新正文匹配。点击卡片打开详情，点击标签筛选同类项目。窄屏默认收起筛选项，按钮显示已选条件数量。

文档默认格式化显示，支持标题、段落、嵌套列表、引用、表格、代码块、行内代码、强调及包内链接。表格内的行内代码和转义竖线保留在原单元格。切换到源码可查看原始 Markdown。原始 HTML 和外部链接以文本展示。指南链接按当前文件所在目录解析。

## 浏览文件

Skill 的特性页位于首页。使用指南位于 core/，Profile 指南位于 profiles/{id}/。用 version 选择发行版本，doc 指定指南。使用 view=files 打开文件树，file 指定包内路径。默认打开 SKILL.md 或 PROFILE.md。切换版本时优先保留同名文件，缺失时回到该版本的入口。Markdown 默认预览，其他文本文件直接显示源码。

Skill 的指南和文件页把版本选择与 ZIP 下载放在页签旁，窄屏下移至下一行。Profile 详情在页签上方显示项目名、作者和兼容版本。版本菜单按版本号从新到旧排列，当前版本带勾选标记。用方向键移动焦点，Enter 或空格确认，Esc 关闭。

服务端从同一快照提供版本信息、文件目录和首屏正文。切换版本或文件时，浏览器通过 api/v1/files/{id}/{version} 加载缺失的目录和正文。路径相对当前服务前缀。只有 Profile 索引需要加载完整搜索数据。

文件树用图标区分目录、文档和脚本，缩进与细线表示层级，选中项左侧显示短线。悬停只改变文字和图标颜色。

脚本和带语言标记的 Markdown 代码块支持 Python、Bash、JavaScript、TypeScript 和 JSON 高亮。每份文档最多处理 98,304 个 UTF-16 代码单元。超出预算的代码块、未知语言和高亮加载失败时均显示完整纯文本。

正文和源码随页面滚动。桌面目录固定在导航下方，仅当目录超出可用高度时允许单独滚动。窄屏目录收起时吸顶，展开时随页面滚动，选中文件后自动收起。

同一 Skill 或 Profile 内切换页签和文件时，浏览器更新地址和阅读区，保留文件夹展开状态。目录在前、文件在后，同级按名称排序，忽略大小写。首次进入文件页选中主文件。返回已读文件时恢复该文件的页面滚动位置和预览模式。读取失败时保留当前内容和地址。

英文和数字使用 Geist，代码使用 Geist Mono，中文使用系统字体。字体随站点构建，许可证随正式构建输出到 dist/geist-license.txt。

复制成功后按钮显示勾选图标和“已复制”，两秒后恢复。首次加载不使用标题位移或正文淡入。主动切换文件或预览模式时保留轻量反馈。系统开启减少动态效果后，页面停用过渡和动画。

## 前端开发

使用 Node.js 22.12+ 和 pnpm 8.7.0。在仓库根执行以下命令。

```sh
pnpm --dir site install --frozen-lockfile --ignore-scripts
pnpm --dir site build
```

构建包含 TypeScript 检查和 Vite 打包。模板位于 index.html，交互入口为 src/app.ts，样式位于 src/style.css。build-icons.mjs 从 Lucide 生成首屏图标，写入 dist/initial-icons.json。只读服务将图标嵌入 HTML，浏览器无需单独请求图标。交互和文件树使用 src/icons.ts。src/markdown.ts 和 src/highlight.ts 按需加载。markdown-it 禁用原始 HTML，图片只展示替代文本，链接仅允许指向包内文档。正式构建将第三方库许可复制到 dist/third-party-licenses.txt。

使用 pnpm --dir site watch 监听文件变更。静态文件和无脚本页面由站点提供。先按[服务说明](../server/README.md)启动注册表，再运行以下命令。

~~~sh
python3 -B site/serve.py --upstream http://127.0.0.1:8080/ --port 8081
~~~

浏览器访问 http://127.0.0.1:8081/ 。上游为可信服务根地址，可带前缀。站点只转发公开读取请求，不透传用户令牌或 Cookie。只读入口及管理接口的独立路由见[部署说明](../docs/delivery/deployment.md)。带哈希的静态资源使用长期缓存，JS 和 CSS 支持 gzip。页面、动态数据和错误响应使用 no-store。同一注册表的多入口应返回相同的 siteId。发布时使用服务的可信 HTTPS registry.json 地址。线上可由反代统一入口，写入和账号接口直达服务，HTML 与静态资源走站点。使用相同的对外前缀，禁止缓存清单、预览及 ZIP。

本机也可用 python3 -B scripts/serve.py --volume "$VOLUME" --port 8081 以单进程组合运行。两种方式都不要求站点读取卷。独立检查执行 python3 -B scripts/acceptance.py --module site。构建站点镜像使用 docker build -t api-contract-kit-site:local site。启动时提供 --upstream，镜像无需挂载数据卷。
