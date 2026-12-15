# Web Admin

官网 `/#/` 和 `/#/website` 默认展示星桥娱乐，办公展示可直接分享 `/#/?product=office`。官网、选择页和两套工作台均由正式 Vue 路由提供。星桥办公和星桥娱乐共用此 Web 部署。办公入口为 `/#/office`，娱乐创作中心为 `/#/entertainment`，作品库为 `/#/entertainment/works`，拥有两种产品权限的账号可在 `/#/products` 切换。两套产品的配置、测试范围与创作流程见[双产品需求与设计](../../docs/plans/README.md)。

登录后，只有一个产品资格的账号直接进入对应工作台，双产品账号可在页头右侧切换。办公用户和娱乐创作者看到工作台和个人中心。产品管理员另有“能力管理”和“产品管理”，可配置本产品的发布能力、默认模型、成员和菜单。超管可在两端进入“平台管理”，维护供应商和平台配置。公共账号、会员、套餐和模型扣点价目由具备相应权限的账号从“产品管理”进入。各角色的完整菜单和验收记录见[整体架构与产品鉴权](../../docs/plans/整体架构.md)。

新管理端采用 Vue3 + TypeScript 和 Python FastAPI，保持旧 `apps/admin` 独立可用。工程约束统一见[开发规范](../../docs/plans/开发规范.md)，当前能力、已验证范围与待验事项见[设计索引](../../docs/plans/README.md)。所有管理模块均装配独立页面，缺失页面会在启动时明确失败。

## 目录与责任

- `fronted/src`：按若依 Vue3 风格组织；`views/<domain>` 放页面，`api/<domain>` 放接口，`composables/<domain>` 放用例，`types/<domain>` 与 `utils/<domain>` 放类型和纯方法。`components` 放通用组件，页面专属组件归对应 `views/<domain>/components`。
- `fronted/src/router`、`layout`、`store`、`assets/styles`：分别负责路由、公共布局、共享状态与样式。入口为 `main.ts`、`App.vue`；请求封装为 `utils/request.ts`，共享状态为 `store/modules`，不再使用 `app`、`features` 目录。
- 视觉以[统一页面设计](../../docs/plans/页面设计.md)为准，若依约束代码分层。`tokens.css` 统一颜色/字体/圆角，`base.css` 负责基础排版，`element.css` 适配通用控件，`console.css`、`management.css`、`dashboard.css`、`workbench.css` 按展示领域组织。共享 `AppIcon` 使用带来源与许可的本地图标；新前端不从旧包加载运行资源。
- `backend/app/modules`：按领域组织 `controller → service → dao`，`entity/do` 为数据库实体，`entity/vo` 为请求和响应模型。后端业务源码仅使用 Python。
- `engine-adapter/src`：固定 DSH 必要的 TypeScript 插件注册及传输，不承载平台业务；编译到被 Git 忽略的 `dist`，Python 仅启动已构建产物。
- `contracts`：生产协议；`deployment/compatibility-routes.json` 是旧入口映射的唯一来源，新前端使用无版本路径。
- `tests`：全部测试、合成输入及冻结的旧端契约。临时数据库、账号、Home、报告和缓存输出到仓库 `.superdsh-work/web-admin-validation`，不进入源码或生产镜像。
- `scripts`：TypeScript 构建、配置及启动入口；全局版本读取现有产品 manifest，镜像和工具链版本集中在 `deployment/runtime.json`。

## 对话创作的本机配置

后端启动时为具备权限的娱乐管理员准备「分镜导演」和「对话创作」。两项都在「星桥娱乐 → 能力管理 → 智能体」维护。普通创作者从对应入口使用，新会话采用管理员最新发布的版本。修改内置技能正文或工具说明后需回到对应智能体保存并下发。已冻结的会话和已交付的作品保留原版本。

娱乐和办公分别从数据库读取本产品的对话默认模型。产品未设置覆盖项时，使用平台的对话默认值。管理员在「默认模型」选择已授权的 DeepSeek Flash，保存后新会话立即采用当前选择，无需重启。覆盖项失效时暂停新建，避免静默切换供应商。未配置可用模型时仍可维护和发布预置。

通过 `GET /api/studio/chat/capabilities` 和 `GET /api/office/chat/capabilities` 查看本人当前资格。新建时分别验证产品权限、角色、连接及模型修订。只改默认选择时，旧会话仍使用已绑定且有效的模型。原配置或连接换版、停用或撤权时，历史作品仍可查看，继续调用模型需按提示重建或恢复权限。启动和资格查询均不请求供应商生成内容。

P1 在娱乐首页为有创作和文件权限且模型配置有效的账号显示第四个入口「对话创作」。从文字或一张参考图开始，选中候选即可用对话局部修改。未保存的草稿从「最近对话」恢复。检查成图后点「保存到我的作品」并确认，系统登记 PNG 和可编辑 JSON 源稿，自动定位到「我的作品」。再次打开同一作品可继续对话或下载历史版本。接口和验证边界见[娱乐需求与设计](../../docs/plans/星桥娱乐/需求与设计.md)。

P2 使用同一入口和配置。可以用对话生成三维场景、MP4 和多机位漫游，或从选中的场景继续制作。预览可切换静帧、三维漫游和离线巡游。服务器以 CPU 执行，视频需要配置好的 FFmpeg。浏览器实时三维视图使用 WebGL2，离线 ZIP 解压后打开 index.html 即可切换机位、播放随包短片或使用软件漫游。每次确认只保存选中成品及其可编辑工程。

## 本机开发

推荐在两个终端分别使用 **uv 启动后端、npm run dev 启动前端**，无需先 build。需要根工程要求的 Node/Yarn、可用的 uv，以及已运行的 Docker Linux 引擎。

先执行 `uv --version` 确认安装工具可用。如果找不到命令或 `python -m uv` 报 `No module named uv`，在仓库根目录为当前 Python 安装并验证 uv：

```powershell
$webAdminRuntime = Get-Content apps/web-admin/deployment/runtime.json -Raw | ConvertFrom-Json
python -m pip install "uv==$($webAdminRuntime.uvVersion)"
python -m uv --version
```

若 pip 显示已安装但仍无法导入，可能是该终端未加载用户包目录。将同一固定版本明确安装到当前解释器，再验证：

```powershell
python -m pip install --no-user --ignore-installed --no-deps "uv==$($webAdminRuntime.uvVersion)"
python -s -m uv --version
```

`python -m uv --version` 成功后，若 `uv` 命令仍不在 PATH，可将下方命令的 `uv` 替换为 `python -m uv`。

在仓库根目录执行 `corepack yarn web-admin:deps:up`，Docker 会在 `superdsh-web-admin-dev` 项目内启动 PostgreSQL、Redis、Qdrant、MinIO 和 Ollama，创建对象存储桶并校验内置中文检索模型。前后端随后分别在宿主机启动。首次准备 Python 环境时，可用 `web-admin:init` 同时准备后端 `.venv` 和同一组依赖：

```powershell
corepack yarn install --immutable
corepack yarn web-admin:init
```

基础 Python 安装在 `.superdsh-work/web-admin-tools/python`，虚拟环境统一使用 `apps/web-admin/backend/.venv`；原生 uv 命令和根启动命令共用这一个环境。准备流程以项目解释器的实际路径同步依赖，避免旧环境继续引用用户 Roaming 下的 Python。若配置和数据库已就绪，仅需修复 `No Python at ...` 或重新安装依赖，在仓库根目录执行 `corepack yarn web-admin:prepare`，完成后再运行下面的后端命令。

每位开发者拉取代码后都需执行首次初始化，不复制他人的 `.venv` 或 `.superdsh-work`。这些目录被 Git 忽略；Windows 虚拟环境保存本机基础解释器的绝对路径，移动项目目录或删除工具解释器后，应重新执行 `web-admin:prepare`，由当前机器重建可用环境。

终端一，从仓库根目录进入后端：

```powershell
cd apps/web-admin/backend
uv run python main.py
```

uv 复用准备好的本目录 `.venv` 并按 `uv.lock` 同步依赖，无需手动激活。项目设置为直接运行源码，不在启动时构建 Python 包。`backend/main.py` 作为启动入口，读取初始化导出的独立配置、执行新库迁移，启动 `http://127.0.0.1:8001`，默认开启代码热重载；追加 `--no-reload` 可关闭热重载。Python 缓存放到仓库工具目录，不写进业务源码。已有有效环境时，也可在后端目录执行 `uv sync --frozen` 单独同步依赖；环境缺失或基础解释器失效时使用上述 `web-admin:prepare`。`backend/app/main.py` 保持 FastAPI 的 ASGI 应用装配职责，由启动入口调用，不作为另一套开发命令。

缓存统一位于 `.superdsh-work/web-admin-tools`：Python 字节码为 `pycache`，uv 下载/解析为 `uv-cache`，Ruff 与 mypy 分别为 `ruff`、`mypy`。入口在读取业务配置和导入第三方模块前设置缓存路径，热重载与子进程继承同一设置；指向源码或项目工作目录之外的 Python 缓存配置会明确失败。首次 `uv lock` 在运行入口之前解析动态版本时，仅对本项目元数据构建禁用字节码写入，正常服务仍保留外置字节码缓存。Docker 运行时对应使用可写数据卷内的 `/data/runtime/.superdsh-work/pycache`，不向 `/app` 源码目录写缓存。

裸 `uv`、`ruff` 命令在 `apps/web-admin/backend` 目录运行；根工程命令由脚本注入绝对缓存路径。测试缓存继续使用 `.superdsh-work/web-admin-validation/<run-id>`，不混入日常运行缓存。不要把 `PYTHONPYCACHEPREFIX`、`UV_CACHE_DIR`、`RUFF_CACHE_DIR`、`MYPY_CACHE_DIR` 指回源码目录。

终端二，从仓库根目录进入前端：

```powershell
cd apps/web-admin/fronted
npm run dev
```

打开 `http://localhost:5175`。前端 `package.json` 只提供本目录的运行命令，依赖继续使用根 Yarn 和锁文件，不需要在此执行 `npm install` 或产生第二份锁文件；该命令不会启动后端。分别在两个终端 Ctrl+C 关闭服务。

开发配置位于 `.superdsh-work/web-admin-dev/config`，后端读取其中的 `backend-environment.json`，不把密钥复制到源码。修改 `settings.json` 的端口等配置后重新执行 `web-admin:init` 导出配置；两端需重启。`WEB_ADMIN_CONFIG_ROOT` 可显式选择另一开发配置目录，`UV_PROJECT_ENVIRONMENT` 可指定虚拟环境，`UV_PYTHON_INSTALL_DIR` 可指定受管 Python 安装目录；使用自定义值时，准备命令与原生启动终端应保持相同设置。开发依赖只绑定回环地址。Ollama 默认为 `http://127.0.0.1:21434`，端口可在 `settings.json` 的 `ports.ollamaPort` 修改，然后重新运行 `web-admin:deps:up` 并重启宿主机后端。已有知识库保留活动模型和索引。若活动模型指向旧端口，在知识库 Embedding 设置中更新地址。停止整组依赖使用 `web-admin:deps:down`，数据卷和密钥会保留。

本机可用腾讯云 SES 发送注册验证码。在开发配置目录下建立仅后端可读的 `registration-ses.json`，填写 `secretId`、`secretKey`、`region`、`fromAddress` 和整数 `templateId`。地域与已审核的注册模板一致，模板使用 `{{code}}`。原生 Python 入口在执行 `web-admin:init` 后按导出的 `WEB_ADMIN_REGISTRATION_SES_FILE` 读取该文件，也支持直接指定这个环境变量。替换密钥后重启后端。公开注册仍由管理端的注册开关控制，找回密码和绑定邮箱继续使用服务设置中的邮件配置。

`uv run python main.py` 只启动 Python 后端，前提是上述依赖已运行；它不会自行启动 Docker。若出现 `WinError 1225`、连接被拒绝或 PostgreSQL 连接失败，说明迁移阶段尚未连接到数据库，先检查 Docker 和开发依赖容器状态。恢复步骤为：

```powershell
# 仓库根目录：恢复调试依赖和模型
corepack yarn web-admin:deps:up

# 后端目录：独立启动
cd apps/web-admin/backend
uv run python main.py
```

原有合并命令 `corepack yarn web-admin:preview` 仍可用：自动准备同一个后端 `.venv` 后一起启动前后端。安装工具、受管 Python 和缓存位于 `.superdsh-work/web-admin-tools`，应用依赖位于后端 `.venv`。后台管理和登录不会自动启动 Agent。

首次使用工作台 DSH 执行能力时，需要已有固定引擎产物；缺少时显式运行 `web-admin:sync`，该命令在准备 Python 依赖后构建引擎适配。它不是浏览基础管理页面的前置步骤，普通预览不会隐式构建引擎。

`web-admin:preview` 复用同一组调试依赖，准备完成后启动宿主机前后端。首次构建依赖镜像需要下载固定的模型文件和构建依赖。

Office 文档生成与预览需要 LibreOffice 和文档所用字体。Windows 优先使用显式配置或已安装的 LibreOffice，未找到时自动使用固定 DSH 依赖树中已有的 LibreOfficeKit 原生渲染组件，校验安装清单与程序摘要，不在运行时下载。可在启动后端的终端设置 `$env:WEB_ADMIN_OFFICE_EXECUTABLE = '你的 LibreOffice 路径/program/soffice.com'` 指定 CLI，或通过 `WEB_ADMIN_OFFICE_NATIVE_MANIFEST` 指定原生组件的 `prebuilds.json`；显式 CLI 配置优先。Linux 使用 PATH 内的 `libreoffice`，Docker 镜像已声明渲染器及中文字体依赖。缺少渲染器时工具在方案准备阶段明确报错；实际渲染后检查文本、页数和字体，不返回虚假的预览或质量通过结果。临时渲染配置、缓存、PDF 和缩略图归 `.superdsh-work` 的运行目录。

知识检索使用声明的索引配置和独立 Qdrant；本地嵌入资源按校验摘要下载至运行目录，外部模型需要管理员显式配置。MCP 与 Node/Python 扩展在安装时准备依赖并检查健康状态；普通会话始终使用固定 DSH，LangGraph 只可选记录技能状态。Office 示例是可编辑资源包，显式初始化后生成真实资料、知识库和组合，重进页面不会恢复被删除的配置；“复制最新示例”保留已有定制。

模型与连接配置保存在新管理端数据库，凭据加密保存，重启后保留。新建 DSH 会话未手动选模型时，按当前账号可访问的个人默认／平台默认选择；手动选择优先，已有会话保持其选择。授权目录给出的默认模型在 DSH 目录中不可用或尚未同步时明确报错，不自动换供应商。模型页面的“只读检测”只查询供应商模型目录，不发起收费生成；目录返回 404/405 时显示“无法确认”，不能据此判定密钥无效或模型可用，实际对话需要单独验证。

长工具流程需按供应商实际能力填写聊天配置的 `parameters.contextWindow`；它表示上下文容量，`parameters.maxTokens` 表示单次输出上限，两者不可混用。容量应来自供应商模型目录或官方文档，避免 DSH 用不准确的目录容量判断长会话。后台保存后，新会话在选择模型时读取最新参数。仅修改启动文件时，启动同步规则见下文。

若本机代理使用 Fake-IP DNS（例如把供应商域名解析到 `198.18.*`），或需要连接明确允许的内网模型，可在持久 `settings.json` 配置 `providerAllowedOrigins` 数组，只填写确切来源，例如 `https://api.deepseek.com`、`https://ark.cn-beijing.volces.com`，不带 API 路径、末尾斜杠、凭据或通配符。执行 `yarn web-admin:init` 重新导出配置，再重启后端生效；普通公网环境无需配置。也可显式设置逗号分隔的 `WEB_ADMIN_PROVIDER_ALLOWED_ORIGINS` 环境变量。其他目标仍须通过原有地址校验；该配置不会更改 DNS、代理或模型密钥。

首次启动后端时，自动按 `.superdsh-work/web-admin-dev/config/settings.json` 的 `initialAdmin` 创建管理员，默认用户名 `admin`、密码 `admin123`，直接在登录页登录，无需初始化令牌。默认值集中在 `deployment/initial-admin.json`；`web-admin:init` 为新配置写入该项，旧配置仅补齐缺失字段，保留原有密钥和端口。

`initialAdmin` 包含 `username`、`password`、`displayName`。空库初始化前可修改，再运行 `web-admin:init` 并启动后端；已有任意账号时不再创建或重置管理员，因此以后修改密码或重启均不会被配置覆盖。原生启动和 Docker 使用同一套 `WEB_ADMIN_INITIAL_ADMIN_*` 配置；生产配置位于 `.superdsh-work/web-admin-production/config/settings.json`。部署密钥不可提交或复制到测试报告。新旧站点并行使用不同 hostname 或浏览器 context，Cookie 不按端口隔离。

### 后端启动默认模型

后端每次启动默认读取 **`apps/web-admin/backend/config/model-defaults.json`**，并在提供 API 前以单一事务同步平台连接、能力配置和默认选择。路径由后端源码位置定位，不受当前工作目录影响；初始化只创建空模板，不覆盖已填写的内容。

- 开发和生产默认使用同一后端目录中的实际文件。开发执行 `web-admin:init` 后直接使用 `uv run python main.py`；模型文件不再放在 `.superdsh-work`。
- Docker 由启动脚本导出 `WEB_ADMIN_MODEL_DEFAULTS_SOURCE` 作为宿主机源文件，只读挂载到容器内 `/app/apps/web-admin/backend/config/model-defaults.json`。实际文件被 Git 和 Docker 构建上下文排除，镜像只包含无凭据模板；Linux 部署需保证容器用户 UID 1000 可读取挂载文件。
- 模板为 `backend/config/model-defaults.example.json`。`WEB_ADMIN_CONFIG_ROOT` 仍用于数据库、管理员等运行设置，不再改变模型配置的默认位置；旧 `backend-environment.json` 内的模型路径会被原生入口忽略。分环境部署时，可在启动终端显式设置 `WEB_ADMIN_MODEL_DEFAULTS_FILE`，原生 Python 和根启动脚本均支持该覆盖。

文件包含三个部分：

| 字段             | 内容                                                                                                                             |
| ---------------- | -------------------------------------------------------------------------------------------------------------------------------- |
| `connections`    | 稳定 `id`、`name`、`adapter`、`baseUrl`、`apiKey`、`enabled`，可选 `region`。协议使用现有供应商适配器；不填写交互式 `revision`。 |
| `configurations` | 稳定 `id`、`connectionId`、`name`、`capability`、`modelId`、`enabled`，以及 `parameters`、`roleIds`；连接必须在同一文件声明。    |
| `defaults`       | 能力到配置 ID 的映射，例如 `{"chat":"你的聊天配置ID"}`；这里引用配置 ID，不是供应商模型名称。                                    |

启动同步只更新仍由文件维护的连接、模型配置和默认项。后台保存过的连接、模型配置以及平台对话默认值由数据库管理，平台对话默认值即便主动清空也会保留。升级时已有的对话默认记录沿用库内选择。产品覆盖项始终单独保存。其他能力的启动默认项仍按原规则同步。已有连接被引用后不能直接换地址/协议，已有模型配置不能改变连接/能力；换连接时使用新的稳定 ID。

供应商连接由聊天和多模态配置共享，可通过模型工具栏的“供应商连接”查看；`capability: "chat"` 的配置显示在“聊天模型”，视觉理解、图片生成等配置显示在“多模态模型”。只有聊天配置时，多模态列表为空不表示连接或密钥未保存；需按实际模型及接入点支持的能力新增配置，不能仅凭供应商名称自动开通能力。

火山 Agent Plan 的本机启动配置已补充以下两项，复用已有火山连接与密钥，聊天默认仍为原 DeepSeek 配置：

| 能力             | 模型                      | 启动参数                                                   | 默认配置 ID                 |
| ---------------- | ------------------------- | ---------------------------------------------------------- | --------------------------- |
| `vision.analyze` | `doubao-seed-2.1-pro`     | `maxTokens: 4096`、`maxImages: 4`、`thinking: "disabled"`  | `volcengine-vision-default` |
| `image.generate` | `doubao-seedream-5.0-pro` | `imageProfile: "seedream-5"`、`size: "2K"`、`maxImages: 4` | `volcengine-image-default`  |

两项在 `defaults` 中分别声明，后端每次启动同步，新会话的工具按能力冻结默认配置。图片生成与参考图编辑共用 `image.generate`；保留 Agent Plan 专属地址，不自动切到普通后付费地址。接入要求见[火山官方视觉模型文档](https://console.volcengine.com/ark/region:cn-beijing/docs/agent-plan-personal-visual-models)。语音、视频及多模态向量能力尚未由本模型工具接入，不能仅在文件里标记启用。新拉取代码仍需在被 Git 忽略的实际配置文件中填写自己的连接及密钥。

真实供应商验收脚本为 `tests/tooling/live_multimodal_probe.py`，必须指定配置文件、配置 ID、验证目录及 `--allow-external`，只在明确授权后运行；本机代理 DNS 场景需显式传入与部署配置一致的 `--allowed-origin`。脚本通过生产协议构造器发送视觉、单张生成和参考图编辑请求，不重试失败提交，不保存图片或凭据，不纳入自动离线测试。

阿里云 Token Plan 的本机配置使用 `aliyun-token-plan` 连接（`openai-completions`），Base URL 为 `https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1`，聊天配置 `aliyun-token-plan-chat` 对应 `qwen3.8-flash`。密钥仅保存在被 Git 忽略的后端配置文件中，数据库保存密文；新增连接不改变已有默认模型。套餐地址依据[阿里云 Token Plan 接入说明](https://help.aliyun.com/zh/model-studio/token-plan-team-quickstart)，不可与 Coding Plan 或按量付费地址混用。本机代理 DNS 使用开发配置的 `providerAllowedOrigins` 精确放行该 origin；修改并导出配置后，须完整重启已运行的后端加载新值，单纯刷新网页不会更新进程环境。

省略 `apiKey` 或留空保留库中已有密钥，`clearApiKey: true` 才明确清空；省略某个默认能力保留原选择，显式 `null` 清空该能力默认。删除文件内条目不会删除数据库记录，需要停用时保留条目并设置 `enabled: false`。密钥写入数据库时加密，启动不发出模型生成请求；非法文件、重复配置、无效引用或参数会中止启动并整体回滚模型同步。

本机现有 DeepSeek 与火山方舟已迁入该正式文件，保留原连接/配置标识和密钥，聊天默认仍为 `deepseek-flash`。新后端不再依赖 `.superdsh-work/server-dev/model-initialization.json` 或测试导入脚本；旧文件保留供旧平台使用。

开发依赖使用独立 Compose project，默认数据目录为 `.superdsh-work/web-admin-dev`，与旧平台目录及数据库分开。端口、数据库及签名/加密密钥在第一次初始化后保持稳定；发现数据而配置丢失时必须恢复原配置，不生成另一套密钥。

数据库连接超时时，先运行 `docker version`、`docker ps` 检查引擎是否响应，再在仓库根目录执行 `corepack yarn web-admin:init` 恢复开发依赖。本机曾出现 PostgreSQL 容器内部健康、宿主机连接超时，同时 Docker 引擎/API 失去响应的情况；恢复 Docker 后原配置即可使用。若 Desktop 启动日志同时出现 `dockerInference` 与 `The file cannot be accessed by the system`，需排查遗留 IPC socket，相关现象见 [Docker 问题记录](https://github.com/docker/desktop-feedback/issues/460)。这是运行环境故障，恢复过程应保留数据库卷、配置密钥及原有容器运行集。

```powershell
corepack yarn web-admin:migrate
corepack yarn web-admin:build
corepack yarn web-admin:start
corepack yarn web-admin:deps:down
```

`build` 编译 Vue 和固定引擎适配并校验 Python；`start` 用 Python 服务已构建静态站点，不使用 Vite 开发服务器充当生产入口。`deps:down` 保留开发卷。

百炼图片能力复用现有 Token Plan 连接。`backend/config/studio-media.example.json` 中的 `bailian-studio-image` 可合并到实际 `backend/config/model-defaults.json`，后端启动自动同步：能力 `image.generate`，规格 `bailian-images`，模型 `qwen-image-3.0-pro`，输出 `1536x1024`，最多三张参考图。角色、场景、分镜图和通用 AI 生图工具共用适配及已授权文件。协议依据[百炼生图文档](https://help.aliyun.com/zh/model-studio/token-plan-image-generation)，使用原生媒体接口。模型和参数仍由配置决定；候选须采用后才影响工程，下载恢复不会重新调用收费生成接口。

## Python 依赖清单

- `backend/requirements.txt`：完整运行依赖，包含全部间接依赖。
- `backend/requirements-dev.txt`：运行依赖和全部开发依赖，含测试、格式、类型检查等工具，可单独安装这一份。

两份文件由 `uv.lock` 自动导出，保留固定版本、平台条件及 SHA-256 校验哈希。`pyproject.toml` 和 `uv.lock` 仍是依赖来源，更新依赖后在仓库根目录执行以下命令重新生成，避免手动维护两套版本：

```powershell
corepack yarn web-admin:requirements
```

完成本机开发步骤中的 `web-admin:init` 或 `web-admin:prepare` 后，正常使用 `uv run python main.py` 会自动同步依赖。若希望显式按 requirements 安装，在后端目录执行：

```powershell
uv pip install --python .venv/Scripts/python.exe --require-hashes -r requirements-dev.txt
```

Linux/macOS 将解释器路径换为 `.venv/bin/python`。部署只安装运行依赖时，将文件名换为 `requirements.txt`；已有带 pip 的兼容 Python 虚拟环境也可执行 `python -m pip install --require-hashes -r requirements-dev.txt`。项目依赖统一安装到满足 `pyproject.toml` Python 范围的虚拟环境。uv 本身属于环境安装工具，版本由 `deployment/runtime.json` 管理，按上方首次安装步骤准备；不混入服务运行依赖。

## 独立 Docker 部署

「供应商与模型」按连接读取百炼 Token Plan 用量。开发配置文件为 `.superdsh-work/web-admin-dev/config/aliyun-token-plan.json`，生产配置文件为后端持久配置卷中的 `/data/config/aliyun-token-plan.json`。文件包含 `connectionId`、`accessKeyId`、`accessKeySecret`，由后端账号私有读取，轮换后下次查询生效。个人版设置 `"edition": "personal"`。管理员点击「查询上游」后，后端通过 `GenerateCLIAccessToken` 换取临时令牌，调用百炼 CLI 的个人用量接口，展示当月已用比例和北京时间的重置时间。RAM 用户需在百炼控制台获得所属组织的订阅套餐权限。准确的剩余 Credits 通过旁边的「我的订阅」查看。省略 `edition` 的既有配置继续使用 `GetSubscriptionStats` 读取席位额度。[官方个人用量命令](https://help.aliyun.com/zh/model-studio/cli/usage-quota) · [席位额度接口](https://help.aliyun.com/zh/model-studio/get-subscription-stats)

需要绑定个人版 CLI 登录时，在上述私有配置中添加 `cliRamAccount` 对象，填写 `name`（展示名）、`userId`（RAM 用户 ID 字符串）和 `ownerId`（所属主账号 ID 字符串）。将百炼官方 CLI 的 `BAILIAN_CONFIG_DIR` 设为配置文件同目录下的 `aliyun-personal-cli`，用指定 RAM 用户执行 `bl auth login --console`。生产使用仅后端及部署账号可读的目录和会话配置。每次查询使用同一令牌和组织上下文先核对百炼返回的两个 ID，再读取月度用量。会话缺失、过期或账号不符时，管理页显示原因；重新授权后可直接查询。[CLI 登录说明](https://help.aliyun.com/zh/model-studio/cli/config)

线上从供应商详情点击「授权百炼账号」。可在绑定配置中用 `loginName` 指定自定义域名的完整 RAM 登录名。部署主机需安装与架构匹配的百炼官方 CLI，部署操作者在项目根目录执行 `sh apps/web-admin/deployment/authorize-bailian.sh`。在授权电脑通过 SSH 将 CLI 链接中的同一端口从本机回环转发到服务器回环；管理员在该电脑先登录指定 RAM 账号，再从管理页打开 CLI 生成的一次性链接。脚本在独立临时目录运行官方 CLI，仅在用户和主账号均核验成功后替换用量会话。回到页面点击「核验账号并刷新用量」。管理页账号和部署 SSH 权限独立，可由部署人员协助准备终端和转发。

在仓库根执行 `docker compose up -d`。首次启动会构建 Vue 前端与 FastAPI 后端，生成并持久保存服务凭据，启动 Ollama 后校验中文检索模型。默认端口为 5174，使用服务器 IP 或域名时，将 `WEB_ADMIN_PUBLIC_ORIGIN` 设为实际公开地址。空库初始账号取自 `deployment/initial-admin.json`。

模型配置使用普通 JSON。默认挂载仓库中的 `deployment/model-defaults.json`，其中包括供应商地址、模型参数和默认选项。填写供应商密钥时，在根 `.env` 设置 `WEB_ADMIN_MODEL_DEFAULTS_SOURCE=/etc/superdsh/web-admin/model-defaults.json` 后，容器会只读挂载该原文。包含供应商密钥的文件由服务器保管，容器用户 UID 1000 需要读取权限。

更新源码后运行 `docker compose up -d --build`。如需按发布提交标记镜像，使用 `WEB_ADMIN_SOURCE_COMMIT=$(git rev-parse HEAD) docker compose up -d --build`。备份 PostgreSQL 和配置、文件、运行目录及存储卷；配置卷保存数据库口令、会话签名和数据库模型凭据所需密钥。已有独立 Vue 部署升级时保留原来的 Compose 环境，首次启动会复用其中的六项凭据。旧主机保留初始化数据库时选定的 `WEB_ADMIN_IMAGE_POSTGRES`。原 Next.js/Node 部署保留在 `compose.legacy.yml`，使用原有 `starbridge` 项目和数据卷。

MinIO 使用集中元数据内固定的源码归档、SHA-256 和构建镜像，构建时保留许可证，不依赖已无法匿名拉取的历史公共镜像。独立初始化器创建私有桶并保留已有对象。文件服务支持受管本地存储和 S3，存储页显式配置连接和策略；上传、迁移与物理清理通过持久收据恢复，容器启动本身不代表已经启用某个策略。

本次主机的旧 BuildKit 出现“镜像已导出但 build 不退出”的上游问题（[关联问题](https://github.com/moby/buildkit/issues/6209)）。如环境相同，可选择独立 builder；以下配置不切换全局默认 builder，也不重启现有容器。构建工具镜像摘要仍读取统一元数据，后续 `up` 继承当前终端的 `BUILDX_BUILDER`。

```powershell
$webAdminRuntime = Get-Content apps/web-admin/deployment/runtime.json -Raw | ConvertFrom-Json
docker buildx create --name web-admin-build --driver docker-container --driver-opt "image=$($webAdminRuntime.builder.image)" --driver-opt default-load=true
$env:BUILDX_BUILDER = 'web-admin-build'
corepack yarn web-admin:up
```

已存在同名 builder 时直接设置环境变量并使用；不要重复创建或删除其缓存。独立 builder 的维护方式见 [Docker 官方说明](https://docs.docker.com/build/builders/drivers/docker-container/)。

首次构建遇到官方源大文件下载缓慢时，可以给后端和前端的 `build.args` 传入镜像配置。默认不设置任何镜像；以下配置只保存到部署机器的 Compose override 文件，不改锁文件、依赖版本或运行时模型配置：

```yaml
services:
  backend:
    build:
      args:
        APT_MIRROR: https://mirrors.tuna.tsinghua.edu.cn
        PYPI_INDEX_URL: https://pypi.tuna.tsinghua.edu.cn/simple
        YARN_NPM_REGISTRY_SERVER: https://registry.npmmirror.com
  fronted:
    build:
      args:
        APT_MIRROR: https://mirrors.tuna.tsinghua.edu.cn
        YARN_NPM_REGISTRY_SERVER: https://registry.npmmirror.com
```

使用 `docker compose -f compose.web-admin.yml -f <本机override文件> build backend fronted` 构建，再用同一组 Compose 文件启动。已有部署继续使用其原有环境文件和卷。镜像地址是可选示例，应在部署机器确认可达；不传 `YARN_NPM_REGISTRY_SERVER` 时保留 Yarn 默认源，传入时同时用于 Corepack 下载固定 Yarn CLI。APT 只替换官方仓库地址，保留 Debian 签名校验。自定义 Python 镜像先从 `uv.lock` 冻结导出精确版本及原始哈希，再执行 `uv pip sync --require-hashes`；未配置镜像时仍执行 `uv sync --frozen`。

三个可选构建参数 `BUILD_HTTP_TIMEOUT`、`BUILD_HTTP_RETRIES`、`BUILD_DOWNLOAD_TIMEOUT` 默认分别为 120 秒、3 次和每个下载步骤 1800 秒；总时限到达后先终止，再给予 30 秒退出宽限。它们不写入业务配置，不关闭 TLS、哈希或锁文件检查；构建失败不会替换正在运行的旧容器。

Yarn 安装默认限制为单个网络请求、单个归档任务、进程内异步处理与 768MB V8 堆。可以通过 `build.args` 覆盖 `BUILD_YARN_NETWORK_CONCURRENCY`、`BUILD_YARN_TASK_POOL_CONCURRENCY`、`BUILD_YARN_TASK_POOL_MODE`、`BUILD_YARN_HEAP_MB`。这些参数仅作用于依赖安装步骤，不改变后续 Vite、引擎编译或生产容器；调整时保留此前的 APT 层及 Yarn 下载缓存。堆上限不等于整个构建的内存硬上限，内存紧张时仍需顺序构建阶段或使用有资源限额的 builder，不应以增加 swap 代替构建预算。

前端 Vite 编译有独立预算：`BUILD_VITE_HEAP_MB=1024`（允许 256–16384MB）、`BUILD_VITE_CONCURRENCY=1`（允许 1–32）、`BUILD_COMPILE_TIMEOUT=900`（允许 1–7200 秒）。通过前端 `build.args` 覆盖；仅编译子进程使用明确的 V8 堆上限，并同步限制 libuv、Go 和 Rayon 线程并发。到达时限后终止编译，最多再等待 30 秒强制结束；不会自动增大预算或重试。此限制不等同于整个 builder 的 RSS 硬上限，原生分配、文件缓存和其他构建阶段仍占内存。参数不进入 Nginx 运行环境，修改时保留此前 APT 与依赖安装缓存。

镜像构建末尾会修正宿主机私有检出权限：后端 `/app` 和前端静态目录保持 root 所有，业务用户可以读取和遍历，不能写入制品；不会处理 `/data` 或运行时密钥挂载。部署前可在 Linux 主机对已构建镜像执行以下只读检查，不启动应用、不连接数据库；将镜像变量设为本次实际标签：

```sh
docker run --rm --read-only --network none -i --entrypoint python "$BACKEND_IMAGE" -B - < apps/web-admin/tests/tooling/check_image_permissions.py
docker run --rm --read-only --network none --user nginx -i --entrypoint sh "$FRONTED_IMAGE" -s < apps/web-admin/tests/tooling/check_static_permissions.sh
```

该检查也纳入现有生产镜像生命周期验收。后端会真实打开 Alembic 配置、迁移、业务 JSON 和引擎入口；前端以 Nginx worker 身份检查所有文件，覆盖复制进来的字体与图片，避免仅检查文件存在却漏掉启动权限或静态资源 403。可选 workspace 断链单列为 `danglingLinks`；权限检查不替代 DSH 启动和工具执行验收，不代表完整引擎已可用。

生产注册发信复用后端的持久配置卷。将腾讯云注册发信配置放在该卷的 `/data/config/registration-ses.json`，使用后端运行用户所有、权限 `0600`，重启后端后通过 `/api/auth/config` 的 `registrationEmailAvailable` 核对配置加载状态。开放注册由服务设置的 `registrationOpen` 单独控制。配置文件随卷保留，密钥轮换后重启后端生效。

### 星桥正式域名与 HTTPS

在生产服务器的仓库根目录使用同一个 `docker compose` 管理网关、前端、后端和数据服务。生产 `.env` 设置 `COMPOSE_FILE=compose.yml`、`COMPOSE_PROFILES=https`、`WEB_ADMIN_PUBLIC_ORIGIN=https://starbridgeagentplatform.com`，并在 `WEB_ADMIN_ALLOWED_ORIGINS` 的 JSON 数组中包含该地址。使用预构建镜像时，`WEB_ADMIN_SOURCE_COMMIT` 取服务器上已发布的前后端镜像标签，`WEB_ADMIN_APP_PULL_POLICY=never`。本机开发沿用默认 HTTP 入口。

域名转发规则在 [gateway/starbridgeagentplatform.com.conf](deployment/gateway/starbridgeagentplatform.com.conf)。服务器将证书链 `starbridgeagentplatform.com_bundle.crt` 和私钥 `starbridgeagentplatform.com.key` 存放在 `/etc/nginx/ssl/starbridgeagentplatform.com/`，目录权限为 `0700`，私钥权限为 `0600`，均由 root 持有。Compose 将配置和证书目录只读挂载到网关。HTTP 和 HTTPS 的 `www` 入口跳转到 HTTPS 根域名，并保留请求路径与参数。

在前后端已经就绪的服务器上，可以单独检查和更新网关：

```sh
docker compose run --rm --no-deps gateway -t
docker compose up -d --no-deps gateway
docker compose ps
curl -fsS https://starbridgeagentplatform.com/api/health/ready
```

续签时，在同一目录替换证书链和匹配的私钥，执行 `docker compose exec gateway nginx -t && docker compose exec gateway nginx -s reload`。若域名规则有更新，拉取代码后也可用这组命令热加载。

## 服务端 Agent 执行栅栏恢复

办公、作品导演与剧本编辑助手按用户复用同一受管 DSH。`runtime_recovery_required` 表示旧执行者尚未确认退出；更换容器后，新的 PID 命名空间不能证明旧进程已结束。普通刷新或重启不会自动删除跨机器栅栏，也不能把 PostgreSQL 锁空闲视为旧进程退出证明。

部署管理员可在当前后端容器执行只读检查。入口复用既有持久部署凭据，不迁移数据库、不启动 Host 或模型，不需要把数据库密码写进命令：

```sh
docker compose exec -T backend python apps/web-admin/deployment/bootstrap.py runtime-recovery --owner USER_ID
```

先核对输出的旧 `generation`、`machine`、`pid`，并在对应宿主机确认旧容器、PID 命名空间和所属进程树已经退出。只有完成核实后才能使用完整旧快照显式释放；PID 未记录时传 `none`：

```sh
docker compose exec -T backend python apps/web-admin/deployment/bootstrap.py runtime-recovery --owner USER_ID --release --expected-generation OLD_GENERATION --expected-machine 'OLD_MACHINE' --expected-pid OLD_PID --confirm-executor-exited
```

恢复事务与 Host 申请同一个用户运行锁，活跃持锁者、本机仍存活的 PID 或任何快照变化都会拒绝操作。不同机器的退出事实由运维核实，确认参数不会代为终止或验证远端进程。释放只删除匹配的栅栏，不改会话、用户目录、执行收据或媒体任务，也不会自动重发消息。成功后从产品入口重新准备 Agent；若命令报连接或提交失败，先重新执行只读检查，不能推断操作成功。

## 自测与证据

娱乐创作准备现在按“剧本确认 → 角色造型/音色候选 → 字段级方案对比 → 分镜预演 → 试做一镜”操作。生成先预检，明确确认才提交；采用候选后保存为本片的新素材版本。更新时须正常重启后端以执行迁移，前端开发命令保持不变。页面与接口、数据表和验证边界见[娱乐需求与设计](../../docs/plans/星桥娱乐/需求与设计.md)。

```powershell
corepack yarn web-admin:check
corepack yarn web-admin:parity
```

双产品界面可从仓库根目录运行专项验收。以下命令分别验证五种角色登录、娱乐分镜采用及换回、设备文件深链，以及办公首页上传资料、生成 Word、预览 PDF 和下载。测试会创建临时 PostgreSQL、Redis 和独立用户目录，结束后自动回收；办公验收使用受控的本地模型以及真实 DSH 和 Office 渲染器。

```powershell
node apps/web-admin/tests/tooling/browser.ts product-roles-live.spec.ts studio-live.spec.ts device-file-preview-live.spec.ts
node apps/web-admin/tests/tooling/browser.ts studio-preparation-live.spec.ts studio-foundation-live.spec.ts studio.spec.ts
node apps/web-admin/tests/tooling/office-delivery.ts
```

`check` 核对旧包指纹、目录/语言/版本边界、若依分层、前后端类型和测试；创建本轮专属数据库与 Redis，执行真实 DSH、命令生命周期、Office 容器渲染和浏览器闭环，结束时删除本轮容器、账号、会话与 Home。清理前只归档经过脱敏的白名单报告到 `check-report-*`，清理或证据归档失败同样返回非零。测试源码及审查过的静态契约基线保留在 `tests`，不属于用户运行数据；不把受控模型称为外部模型验证。

浏览器检查默认使用 Playwright Chromium，首次执行 `node node_modules/playwright/cli.js install chromium`；Windows 已安装 Edge 时可设置 `WEB_ADMIN_BROWSER_CHANNEL=msedge`。`check` 包含真实 Python/PostgreSQL/Redis 的页面闭环，使用独立 headless context，不读取日常浏览器账号。

`parity` 实际运行比较器反例、旧新处理器和 Office 语义差分，以及两套独立 HTTP/WS 服务上的选定业务场景，同时输出入口映射、Schema 投影与覆盖索引。套件失败、跳过、缺少本轮证据或清理失败返回非零；退出零只表示列出的自动范围通过，报告中的 `fullParity` 不因此变为 true。`web-admin:parity --report-only` 仅生成结构报告，不启动服务，也不代替行为验证。

报告位于 `.superdsh-work/web-admin-validation/parity-*`，保留脱敏请求和观察值，不保留测试库或有效凭据。Docker 生命周期使用 `tests/tooling/deployment.ts` 对显式指定的新镜像另行验证，结果保存在 `deployment-*/results.json`。原生 Office、Android 真机等环境验收单独记入计划三。旧源码基线包含采集时已有的未提交修改；用户后续调整旧包时需显式复核基准，不自动覆盖或回滚。

## 对话创作的离线程序

在 backend 按锁文件同步 Python 依赖，安装系统 Chromium 或 Chrome。Playwright 使用临时资料目录和软件 WebGL，不下载浏览器、不读取个人配置。Linux 需要允许非 root Chromium 沙箱，缺少浏览器或沙箱时无法通过试玩，禁止以关闭沙箱补救。镜像安装 chromium 和 chromium-sandbox，部署前需在目标宿主验证内核策略。三维运行库及许可证位于 `backend/toolkits/studio_chat/assets`。

新账户随创作包初始化。已经绑定旧包的本人需登录后明确调用 `POST /api/studio/chat/tools/refresh` 并新建会话。接口不接收工具或账户参数，重复操作返回零项更新。旧会话保留原快照，禁止静默换绑或启用已关闭工具。

从 backend 使用 `python -m pytest -c pyproject.toml ../tests/backend/test_chat_program.py ../tests/backend/test_chat_program_probe.py ../tests/backend/test_chat_program_pack.py`。浏览器用例被跳过时不能将其记为实测通过。完整流程见[星桥娱乐需求](../../docs/plans/星桥娱乐/需求与设计.md)。

## 参考与归属

后端目录借鉴 [RuoYi-FastAPI](https://github.com/insistence/RuoYi-FastAPI) 的 controller、service、dao 和 entity 组织方式，保持 SuperDsh 自有 API、资源归属和授权语义。现有视觉 tokens、模块标识与协议来源记录在 `tests/fixtures/baselines`；固定 Harness 与 AA 的版本、来源及许可证沿用仓库 vendor 清单，不升级固定上游。Office 是可配置工具包与技能实例，不是平台专用业务分支；LangGraph 为可选阶段适配，DSH 是唯一 Agent 执行引擎。
