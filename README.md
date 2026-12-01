<!-- 最后更新：2026-11-04 -->

# VideoClaw（AI 创意视频生成系统）

面向创意视频生产的 AI 导演系统：把一句想法 / 一段梗概拆解为可执行影视工作流，覆盖 **剧本策划 → 角色/场景设计 → 分镜规划 → 参考图生成 → 视频生成 → 后期剪辑** 主流程（阶段数随可选阶段开关变化），每个阶段都有停点确认、可干预修改、可智能续写；同时提供三类一次性 Pipeline（文艺短视频 / 动作迁移 / 数字人口播）与临时工作台（单点模型调用）。

单体仓库：应用代码位于 `video-claw/video-claw/`（FastAPI 后端 + Next.js 前端），`video-claw/` 同时是一套 OpenClaw Agent Skill（`SKILL.md` + `references/`）。

> 作品展示、演示视频与营销向介绍见 [docs/README.md](docs/README.md)。

## 功能总览

| 能力域       | 前端入口                       | 后端入口                                 | 产物                                                  | 说明                                                |
| ------------ | ------------------------------ | ---------------------------------------- | ----------------------------------------------------- | --------------------------------------------------- |
| 动态阶段主流程 | `/`                          | `/api/project/**`                      | 剧本 / 角色与场景图 / 分镜 / 参考图 / 视频片段 / 成片 | 阶段间停点确认，支持干预、修改重生成与剧情续写      |
| 临时工作台   | `/sandbox`                   | `/api/sandbox/**`                      | 单次生成结果                                          | 单独调用 LLM / VLM / 文生图 / 图生图 / 视频生成     |
| 文艺短视频   | `/pipelines/standard`        | `/api/pipelines/standard/tasks`        | 图文 / 动态短视频                                     | 文案切分 → 配图 + TTS → HTML 模板渲染 → 合成成片 |
| 动作迁移     | `/pipelines/action-transfer` | `/api/pipelines/action_transfer/tasks` | 动作迁移视频                                          | 参考图 + 动作视频 + 提示词                          |
| 数字人口播   | `/pipelines/digital-human`   | `/api/pipelines/digital_human/tasks`   | 数字人视频                                            | 人物图 + 口播文案，多片段尾帧衔接                   |
| 全局设置     | `/settings`                  | `GET/PUT /api/config`                  | 写回`config.yaml`                                   | 密钥 / 模型 / 生成参数可视化配置                    |
| 多端协作     | —                             | —                                       | —                                                    | OpenClaw Skill、微信 / 飞书消息通道                 |

主流程视频生成支持三种方式（首页 / 顶栏 / 设置页可选择，分别配置模型）：`first_frame` 首帧生视频（默认，最稳定）、`start_end` 首尾帧生视频、`reference` 参考图生视频。

## 技术架构

```
浏览器 ── http://localhost:3000（.env FRONTEND_PORT）──▶ frontend（Next.js standalone）
        │   server 端 rewrite 同源代理：/api/* 与 /code/* → backend
        ▼
        backend（FastAPI + uvicorn，.env BACKEND_PORT，单进程；容器内外同端口）
        │   ├── /api/project/**    工作流（动态阶段；start / execute / artifact / intervene / continue / stop）
        │   ├── /api/sandbox/**    临时工作台（llm / vlm / t2i / i2i / video 单次调用）
        │   ├── /api/pipelines/**  一次性 Pipeline（standard / action_transfer / digital_human）
        │   ├── /api/tasks/**      任务查询 + SSE 事件流（进度 / 产物 / 完成）
        │   └── /api/config · /api/models · /api/sessions · /api/health · /code（静态产物）
        ▼
   外部/本地模型服务：内置供应商（默认休眠，可用 .env 恢复）+ 自定义供应商（local_*：vllm / vllm-omni / sglang）
        ▼
   backend/code/   产物：result/{script,image,video,task}；元数据：PostgreSQL（会话/产物提交）；
   媒体对象：MinIO；本地 result 作为运行时缓存
```

- **工作流引擎**：`core/orchestrator.py` 管理动态阶段状态机与产物累积（`artifacts[stage]`），每阶段执行后返回 `requires_intervention`，前端展示产物并等待用户 `continue` 或 `intervene`（修改后重生成）。
- **Agent 体系**：每个阶段一个 Agent，统一实现 `process(input_data, intervention) -> {"payload", "requires_intervention", "completed"}` 接口（`core/agents/base_agent.py`）。
- **模型接入层**：所有模型在 `models/config_model.py` 的 `MODEL_CONFIG` 注册表统一登记（provider / 能力标签 / 并发 / 价格），前端与 Pipeline 通过 `/api/models?media_type=&ability=` 按能力标签筛选可用模型。
- **Pipeline 引擎**：任务创建即返回 `task_id`，后台 asyncio 执行，进度与产物经进程内事件总线 + SSE（`/api/tasks/{id}/events`）实时推送；SSE 订阅保存在进程内存，**服务须单进程运行**。
- **配置与覆盖层**：`config.yaml`（Docker 下持久化于宿主 `./data/config/`）为文件配置源，可由 WebUI 设置页经 `PUT /api/config` 写回；环境变量层（`.env` 的 `VC_*`）优先级更高（字段级覆盖，见「配置说明」）。

### 技术栈

| 层   | 技术                                                                                                      |
| ---- | --------------------------------------------------------------------------------------------------------- |
| 后端 | Python 3.9+ / FastAPI / uvicorn（单进程）；uv 管理依赖；Playwright（HTML 模板渲染）+ ffmpeg（音视频处理） |
| 前端 | Next.js 16（App Router，`output: "standalone"`）/ React 19 / Tailwind CSS 4；npm                        |
| 模型 | LLM / VLM / 文生图 / 图生图 / 视频生成多 provider 适配（见「模型接入层」）                                |
| 部署 | Docker 多阶段构建 + Docker Compose；运行时数据落在宿主`./data/`                                         |

## 仓库结构

```
VideoClaw/
├── docker-compose.yml          # 编排 backend + frontend（只运行本地镜像，不构建）
├── Dockerfile.backend          # 后端镜像（uv + ffmpeg + headless Chromium）
├── Dockerfile.frontend         # 前端镜像（多阶段 → standalone runner）
├── docker-entrypoint.sh        # 后端启动前：生成 config 并软链持久化（server.host/port 由 config.py 环境层对齐）
├── .env.example                # 可选：端口、供应商/模型（VC_*）、生成超时等覆盖示例
├── docs/                       # 项目文档（导航入口：docs/INDEX.md）
│   ├── README.md               # 展示向（中文）：作品集、演示视频、营销向介绍
│   ├── README_EN.md            # 展示向（英文）
│   ├── WORKFLOW.md             # 主流程工作流详解（阶段链路 / 产物 / 介入点 / 兜底）
│   ├── reviews/                # 提交区间代码评审报告 + Minor 处置方案
│   ├── handoffs/               # 跨会话交接文档（Handoff 1–4）
│   ├── decisions/              # 方案决策记录（定稿快照）
│   └── reference/              # 外部与运维参考（MiniMax-H3 手册、迁移机 config、打包 tips）
├── video-claw-pics/  FilmAgent-pics/   # 展示图与论文配图
├── FilmAgent/                  # 系列工作（SIGGRAPH Asia 2024 论文代码）
└── video-claw/                 # OpenClaw Agent Skill 根目录
    ├── SKILL.md                # skill 正文：停点表与工作流规则（共 7 个停点）
    ├── references/             # OpenClaw 集成参考文档（workflow / sandbox / pipelines / run_project / send_message）
    └── video-claw/
        ├── backend/            # FastAPI 后端（.env BACKEND_PORT）
        │   ├── api_server.py   # 入口：uvicorn.run
        │   ├── config.py       # 配置加载与目录常量（CODE_DIR / RESULT_DIR / ...）
        │   ├── session.py      # 会话 JSON 持久化（SessionManager）
        │   ├── api/            # 路由 / Schema / 服务（app.py 组装 FastAPI 实例）
        │   │   └── routers/    # workflow · sandbox · pipelines · configuration · files · sessions · stages · health
        │   ├── core/           # orchestrator.py（工作流引擎）+ agents/（各阶段 Agent）
        │   ├── models/         # 模型注册表 + LLM/VLM/图像/视频调用客户端
        │   ├── pipelines/      # 一次性 Pipeline（standard / action_transfer / digital_human + runner/storage/events）
        │   ├── prompts/        # 提示词模板（按阶段分类）+ loader.py
        │   ├── templates/      # 解说短视频 HTML 模板（1080x1920 / 1920x1080 / 1080x1080）
        │   ├── docs/           # api.md（接口文档）+ session_format.md（会话格式）
        │   └── code/           # 数据与产物（result/ + data/）
        └── frontend/           # Next.js 前端（.env FRONTEND_PORT）
            ├── app/            # 路由页：/ · /sandbox · /settings · /pipelines/*
            ├── components/     # stages/（各阶段 UI）· Sandbox/ · pipelines/ · 布局组件
            ├── lib/            # workflowApi.ts（REST 客户端）· modelRegistry.ts
            ├── config/         # models.ts · examples.ts
            └── next.config.ts  # server 端 rewrite 代理 + standalone 输出
```

## 核心模块详解

### 后端 · 工作流引擎

`core/orchestrator.py` 定义阶段枚举与顺序：

| 阶段（phase）            | Agent                   | 实现文件                            | 职责                                       |
| ------------------------ | ----------------------- | ----------------------------------- | ------------------------------------------ |
| `script_generation`    | ScriptWriterAgent       | `core/agents/script_agent.py`     | 剧本 / 分集生成、续写判断                  |
| `character_design`     | CharacterDesignerAgent  | `core/agents/character_agent.py`  | 角色与场景特征提取、参考原画生成与优选     |
| `storyboard`           | StoryboardAgent         | `core/agents/storyboard_agent.py` | 分镜拆解（镜头视角 / 动作描述 / 参考内容） |
| `reference_generation` | ReferenceGeneratorAgent | `core/agents/reference_agent.py`  | 分镜参考图生成、评估与优选                 |
| `video_generation`     | VideoDirectorAgent      | `core/agents/video_agent.py`      | 分镜图 → 视频片段（三种生成方式）         |
| `post_production`      | VideoEditorAgent        | `core/agents/editor_agent.py`     | 片段拼接、字幕与成片导出                   |
| （辅助）                 | DoctorAgent             | `core/agents/doctor_agent.py`     | 提示词诊断与改写                           |

- 会话与产物元数据持久化于 **PostgreSQL**（DB-only；不再以 JSON 文件作为恢复源）；Session ID 为毫秒级时间戳。媒体对象由 MinIO/本地 result 承载，恢复以 DB payload 为准。
- OpenClaw 侧的停点约束（每个阶段必须展示产物并等待确认）定义在 `video-claw/SKILL.md`。

### 后端 · 模型接入层

`models/` 下每个 provider 一个适配客户端，公共基类统一重试与响应解析：

| 能力 | 客户端                                                                                         | 支持 provider                                        |
| ---- | ---------------------------------------------------------------------------------------------- | ---------------------------------------------------- |
| LLM  | `llm_client.py` + `llm_{dashscope,deepseek,gpt,gemini}.py`                                 | DashScope / DeepSeek / OpenAI / Gemini               |
| VLM  | `vlm_client.py` + `vlm_{dashscope,gpt,gemini}.py`                                          | DashScope / OpenAI / Gemini                          |
| 图像 | `image_client.py` + `image_{dashscope,gpt,seedream}.py`（+ `image_processor.py` 后处理） | DashScope（通义万相）/ OpenAI / 火山方舟（Seedream） |
| 视频 | `video_client.py` + `video_{dashscope,kling,seedance}.py`                                  | DashScope（Wan）/ Kling / 火山方舟（Seedance）       |

- 注册表 `models/config_model.py::MODEL_CONFIG` 登记每个模型的 `provider / type（能力标签）/ concurrency / price`，是模型清单的权威来源。
- 支持**自定义供应商与模型**：`api_providers` 下新增供应商（`protocol` = `openai` / `vllm-omni` / `sglang`），并在 `custom_models` 中通过 `provider` 引用注册模型（LLM/VLM/文生图/图生图/视频）；注册表查询时合并自定义条目，客户端路由「注册表优先」（未注册模型直接报错而非落入默认供应商）。适配层见 `models/custom_{common,llm,image,video}.py`：图像支持 `b64_json`/URL/二进制三种响应；视频支持同步（`/videos/sync` 直出）与异步任务（创建→轮询→下载）两条链路，并已按 MiniMax-H3 官方手册适配：自动推断 `task`（t2va/fl2va/ref2va）、vllm-omni 使用 `extra_params` 与 `input_reference(s)`（首尾帧附 `frame_indices`）、sglang 携带 `task`（并提供 JSON+conditions 回退）；multipart 主形态、零鉴权兼容、超时上限与尽力取消。
- 连通性测试：`POST /api/models/test`（接受未保存草稿，不持久化配置，媒体类会发起一次真实生成）；设置页「自定义供应商/自定义模型」提供逐类型测试按钮。
- `/api/models` 支持按 `media_type`（image/video）与 `ability`（text_to_image、image_to_image、first_frame_i2v、start_end_frame_i2v、reference_to_video、action_transfer、digital_human 等）筛选，且仅返回当前可用模型；前端与 Agent 均以此选择模型。

### 后端 · Pipeline 引擎

| 模块       | 文件                                                     | 职责                                                                                                                         |
| ---------- | -------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| 注册与调度 | `pipelines/runner.py`                                  | `PIPELINE_REGISTRY`（standard / quick_create / action_transfer / digital_human）→ 后台执行、标记 running/completed/failed |
| 文艺短视频 | `pipelines/standard.py`                                | 文案切分 → 配图 + TTS → HTML 模板渲染（Playwright）→ 图片拼接 / 动态视频合成                                              |
| 动作迁移   | `pipelines/action_transfer.py`                         | 参考图 + 动作视频 + 提示词 → 动作迁移模型调用                                                                               |
| 数字人口播 | `pipelines/digital_human.py`                           | 人物图 + 口播文案 → 分句语音 + 多片段视频（尾帧衔接）+ 音轨替换                                                             |
| 任务存储   | `pipelines/storage.py`                                 | 任务元数据`code/data/tasks/{task_id}.json`（status / progress / input / output / artifacts）与产物目录维护                 |
| 事件推送   | `pipelines/events.py`                                  | 进程内发布订阅 → SSE（snapshot / progress / artifact / completed / failed，含心跳）                                         |
| 公共工具   | `pipelines/utils.py` · `api_media.py` · `tts.py` | 模板渲染、媒体封装、语音合成等                                                                                               |

### 后端 · 提示词与模板

- `prompts/` 按用途分类：`script` / `character` / `setting` / `storyboard` / `reference` / `video` / `style` / `doctor` / `pipelines`，配合 `prompts/loader.py`（支持 `_zh` / `_en` 语言回退）加载。
- `templates/` 为解说类短视频的 HTML 模板（按画幅 1080x1920 / 1920x1080 / 1080x1080 与风格区分），`/api/pipelines/standard/templates` 提供列表与预览接口。

### 后端 · API 层

`api/app.py` 组装 FastAPI 实例：CORS 全开、`/code` 静态挂载产物目录，并注册 8 个路由：

| 路由器        | 文件                         | 主要端点                                                                                                                                           | 职责                            |
| ------------- | ---------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------- |
| workflow      | `routers/workflow.py`      | `POST /api/project/start`；`execute/{stage}`；`status`；`artifact/{stage}`（+`upload_image`）；`intervene`；`continue`；`stop`     | 工作流（动态阶段）              |
| sandbox       | `routers/sandbox.py`       | `POST /api/sandbox/{llm,vlm,t2i,i2i,video}`；`GET /api/sandbox/history`                                                                        | 临时工作台                      |
| pipelines     | `routers/pipelines.py`     | `POST /api/pipelines/{standard,action_transfer,digital_human}/tasks`；`GET /api/tasks`；`GET /api/tasks/{id}/events`（SSE）；模板列表 / 预览 | Pipeline 与任务                 |
| configuration | `routers/configuration.py` | `GET/PUT /api/config`                                                                                                                            | 配置读写（写回`config.yaml`） |
| files         | `routers/files.py`         | `POST /api/upload_file` · `/api/upload_media`；`DELETE /api/cache/temp`                                                                     | 文件上传与缓存清理              |
| sessions      | `routers/sessions.py`      | `GET/DELETE /api/sessions`                                                                                                                       | 会话管理                        |
| stages        | `routers/stages.py`        | `GET /api/stages`                                                                                                                                | 阶段元数据                      |
| health        | `routers/health.py`        | `GET /api/health`                                                                                                                                | 健康检查                        |

完整接口文档见 `backend/docs/api.md` 与 `video-claw/references/`。

### 前端

- 路由（App Router）：`/` 主流程（首页项目列表 / 新建 / 生成配置）、`/sandbox` 临时工作台、`/settings` 设置页、`/pipelines/{standard,action-transfer,digital-human}` 三类 Pipeline。
- 组件：`components/stages/` 对应各阶段的交互 UI（ScriptStage / CharacterStage / StoryboardStage / ReferenceStage / VideoStage / PostProductionStage，及 StageProgress / StageActions / ImageLightbox / RewriteResultBadge）；`components/Sandbox/`、`components/pipelines/PipelinePage.tsx`。
- 数据层：`lib/workflowApi.ts` 封装工作流 REST 调用；`lib/modelRegistry.ts` + `config/models.ts` 维护模型清单与能力标签展示。
- 代理：`next.config.ts` 通过 server 端 rewrites 把 `/api/*`、`/code/*` 同源转发到 `BACKEND_INTERNAL_URL`（默认 `http://127.0.0.1:8000`；Docker 内为 `http://backend:8000`）。

### 多端集成

- **OpenClaw Skill**：`video-claw/SKILL.md` 定义按阶段名的停点规则（项目规划 → 模型配置 → 剧本 → 角色/场景 → 分镜 → 参考图 → 视频；参考图/改写为可选阶段，后期剪辑无需确认），规则要求每个阶段展示产物并等待用户确认；`references/` 提供 init / workflow / sandbox / pipelines / send_message 各类调用文档。
- **微信 / 飞书**：消息交互说明见 `video-claw/references/send_message/{wechat,feishu}.md`。

## 快速开始（Docker，推荐）

宿主机只需 Docker（含 Compose v2）+ Node 22+（仅用于构建前端运行产物）。后端镜像已内置 Python / ffmpeg / headless Chromium。

```bash
cd <仓库根>

# 1) 构建镜像（首次；compose 只运行镜像、不构建镜像）
docker build -f Dockerfile.backend  -t video-claw-backend:latest  .
./build-frontend.sh                 # 前端：自动从 .env 读取 BACKEND_PORT 注入构建期（脚本内注释有原理）
                                    # 先准备好仓库根 .env：环境变量与 .env 都取不到 BACKEND_PORT 时，
                                    # 脚本会直接报错退出而不再回退 8000（避开“值错但不报错”的静默故障）

# 2) 构建前端运行产物并组装（首次必须执行；改前端代码后重复此步）
cd video-claw/video-claw/frontend
npm ci                                    # npm 12+ 报 EALLOWREMOTE 时改用 npm ci --allow-remote=all
# NEXT_PUBLIC_BACKEND_PORT / BACKEND_INTERNAL_URL 的端口必须与仓库根 .env 的 BACKEND_PORT 一致
export BACKEND_PORT=$(grep -E '^BACKEND_PORT=' ../../../.env 2>/dev/null | cut -d= -f2 | tr -d ' ')
BACKEND_INTERNAL_URL=http://backend:${BACKEND_PORT} NEXT_PUBLIC_BACKEND_PORT=${BACKEND_PORT} npm run build
# 缺少上述任一变量时构建会直接失败（prebuild + next.config.ts 双重断言），仅设 BACKEND_PORT 不满足宿主路径
# 清空式组装（保留目录本身，避免 Docker 挂载 inode 失效；首次或改前端后执行）
mkdir -p .next-runtime && rm -rf .next-runtime/* .next-runtime/.[!.]*
cp -a .next/standalone/. .next-runtime/
mkdir -p .next-runtime/.next/static && cp -a .next/static/. .next-runtime/.next/static/
cp -a public .next-runtime/public
docker compose restart frontend    # 保留目录 inode 后普通 restart 即生效

# 3) 启动
cd <仓库根>
docker compose up -d
docker compose logs -f backend            # 等健康检查通过
```

- 前端：`http://localhost:<FRONTEND_PORT>/Bocom_Video_Generation/`（默认 `http://localhost:3500/Bocom_Video_Generation/`）
  - 前端统一挂在 SLB 前缀 `/Bocom_Video_Generation` 下（构建期常量 `NEXT_PUBLIC_BASE_PATH`，默认即该值）。
    根路径 `/` 会返回 404，页面、静态资源、`/api/*` 与 `/code/*`（含 SSE）都必须带这个前缀。
    本地临时想回到根路径访问：构建时显式设 `NEXT_PUBLIC_BASE_PATH=`（或 `/`）。
  - 后端健康检查：`http://localhost:8000/api/health`（默认，按 `.env` 的 `BACKEND_PORT`）
- 经 SLB 部署时：SLB 保留前缀转发到前端（`/Bocom_Video_Generation/xxx` → 前端同名路径），
  后端端口不对浏览器开放，浏览器所有请求（含 SSE 实时推送）都走该前缀同源转发。
- 首次启动自动在宿主生成 `./data/config/config.yaml`，填入 API Key 后 `docker compose restart backend`（也可在 WebUI「设置」页填写）。

## 本地开发（不构建镜像）

```bash
# 后端（:8000）
cd video-claw/video-claw/backend
uv sync                       # 或 python -m venv venv + pip install -r requirements.txt
cp config.yaml.example config.yaml     # 填入 API Key
uv run python api_server.py

# 前端（:3000，新终端；代理默认回退 http://127.0.0.1:8000）
cd video-claw/video-claw/frontend
npm install
npm run dev                   # 开发模式；生产模式为 npm run build && npm start
```

也可使用一键安装脚本：`cd video-claw/video-claw && ./install.sh`（Windows 为 `install.bat`）。

## 构建与代码更新（Docker）

- **镜像构建**：后端 `docker build -f Dockerfile.backend -t video-claw-backend:latest .`，前端 `./build-frontend.sh`（自动从 `.env` 读取 `BACKEND_PORT` 注入构建期；请勿绕过脚本直接 `docker build -f Dockerfile.frontend`，那是 Handoff 5 所记录 API 500 故障的引入路径）。compose 服务只有 `image:` + `pull_policy: never`，`docker compose up -d` 不构建、不拉取；迁移机器可用 `docker save` / `docker load`。
- **改后端代码免重建**：`docker-compose.yml` 将后端源码逐项只读（`:ro`）挂载进容器 `/app`（不能整目录挂载，会遮蔽镜像内的 `.venv`、`docker-entrypoint.sh`、`config.yaml` 软链等）。改完执行 `docker compose restart backend` 生效；依赖文件（`pyproject.toml` / `uv.lock`）不挂载，改依赖需重建镜像。
- **改前端代码免重建**：前端是 standalone 编译产物，按「快速开始」步骤 2 重新构建并组装 `.next-runtime/`（采用**清空式**组装：保留目录本身，避免 Docker 挂载 inode 失效）后 `docker compose restart frontend` 生效；若改用了删除目录重建的组装方式，则需 `docker rm -f video-claw-frontend && docker compose up -d frontend` 重建容器。compose 以 `create_host_path: false` 只读挂载该目录——未构建时 `up` 会直接报错而不是静默建空目录。
- **注意**：standalone 产物在**构建时**固化 rewrites 代理地址与 SSE 直连端口，运行时环境变量不生效，因此**两条构建路径**都必须让端口与 `.env` 的 `BACKEND_PORT` 一致：镜像路径用 `./build-frontend.sh`（自动从 `.env` 读取）；宿主机 `npm run build` 路径按「快速开始」步骤 2 显式带 `BACKEND_INTERNAL_URL=http://backend:<BACKEND_PORT>` 与 `NEXT_PUBLIC_BACKEND_PORT=<BACKEND_PORT>`。端口不一致时前端不报错、但经转发的 API 全部 500、SSE 直连失败，且只能靠重新构建修复。
- **缺端口就失败（不再是默认 8000）**：`./build-frontend.sh` 在环境变量与 `.env` 都取不到 `BACKEND_PORT` 时退出码 1 且不启动构建；绕过脚本直接 `docker build -f Dockerfile.frontend`（不带 `--build-arg BACKEND_PORT=...`）会在 builder 阶段断言失败；宿主 `npm run build` 由 `prebuild` 脚本与 `next.config.ts` 的 `PHASE_PRODUCTION_BUILD` 断言双重检查，缺少 `BACKEND_INTERNAL_URL` 或 `NEXT_PUBLIC_BACKEND_PORT`（仅设 `BACKEND_PORT` 不够）时直接失败。例外：`docker build --target deps`（取 node_modules 的免网络手法，见 `docs/handoffs/Handoff 5` §3.2）不受该断言影响。
- **后端执行模型（单进程前提）**：会话执行归属（`boot_id`）只支持单进程。`api/app.py` 启动时检测 `WEB_CONCURRENCY` / `UVICORN_WORKERS` 与 CLI `--workers`/`--workers=N`/`-w`，任一 >1 即拒绝启动；gunicorn 等外部进程管理器另行拉起多实例、或多实例共享同一会话目录均不受支持（检测范围与边界以启动错误信息为准）。

## 配置说明

配置单源为 `config.yaml`（Docker 下位于宿主 `./data/config/config.yaml`，容器内经软链映射为 `/app/config.yaml`），也可在 WebUI「设置」页修改后自动写回：

| 段落              | 关键字段                                                                                                               | 说明                                                                                             |
| ----------------- | ---------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------ |
| `server`        | `host` / `port` / `log_level` / `access_log`                                                                   | 服务绑定与日志；Docker 下 host/port 由 compose 注入的 `BACKEND_HOST`/`BACKEND_PORT` 对齐（设置页已不展示本段） |
| `api_providers` | `common.proxy`；各 provider 的 `api_key` / `base_url` / `enable_proxy`                                         | 平台密钥与代理；`enable_proxy` 控制该 provider 是否走公共代理                                  |
| `models`        | `llm` / `vlm` / `image_t2i` / `image_it2i` / `video_first_frame` / `video_start_end` / `video_reference` | 主流程默认模型；Pipeline 在各自页面单独选模型，不读该默认值                                      |
| `custom_models` | `id` / `provider` / `model` / `types` / `abilities` / `concurrency` | 自定义模型注册列表（引用 `api_providers` 中的自定义供应商）；`concurrency` 缺省 1（本地单卡服务最保守） |
| `generation`    | `style` / `video_ratio` / `video_resolution` / `video_generation_mode`                                         | 主流程默认生成参数（`video_generation_mode` 默认 `reference`）                             |
| `reference_generation` | `enable` | 参考图生成阶段开关；默认 true，显式 false 时该阶段不注入流程且仅支持 reference 模式 |
| `h3_rewrite` | `enable` / `grounding_enable` / 模型等 | 提示词改写阶段与 grounding 配置；默认开启 |

配置来源优先级：**进程环境变量 > `.env` 文件 > `config.yaml` > 默认值**（字段级覆盖）。`.env`（`cp .env.example .env`）支持以下覆盖：

- `VC_PROVIDER_<名称>__PROTOCOL|BASE_URL|API_KEY|ENABLE_PROXY`（内置/自定义供应商通用，供应商名大写、中划线转下划线）；
- `VC_MODEL_LLM|VLM|IMAGE_T2I|IMAGE_IT2I|VIDEO_FIRST_FRAME|VIDEO_START_END|VIDEO_REFERENCE`；
- `VC_REFERENCE_GENERATION__ENABLE`（参考图阶段开关）与 `VC_H3_REWRITE__ENABLE`（提示词改写阶段开关）；
- `VC_CUSTOM_MODEL_<序号>__ID|PROVIDER|MODEL|TYPES|ABILITIES|CONCURRENCY`（列表字段逗号分隔；与 `config.yaml` 中同 `id` 条目逐字段合并，.env 优先）。

被 `.env` 覆盖的字段在设置页**只读**并标注「来自 .env」，保存设置不会将其写回；修改 `.env` 后执行 `docker compose up -d backend`（重建容器）生效。

> 前端浏览器直连（SSE）的后端端口在**构建期**由 `NEXT_PUBLIC_BACKEND_PORT` 固化，需与 `.env` 的 `BACKEND_PORT` 一致（构建命令已自动读取）；修改端口后需重新构建前端产物。
> 设置页已不再展示 API Server / Common / 内置供应商密钥，统一通过上述 `.env` 变量或 `config.yaml` 配置。

相关环境变量：

| 变量                                 | 使用方                                   | 说明                                                                           |
| ------------------------------------ | ---------------------------------------- | ------------------------------------------------------------------------------ |
| `BACKEND_HOST` / `BACKEND_PORT`  | backend 容器（compose 注入）               | 由 compose 从 `.env` 注入；容器内监听端口与宿主发布端口一致（`server.host/port` 由其对齐） |
| `FRONTEND_PORT` / `BACKEND_PORT` | 宿主`.env`（`cp .env.example .env`） | 前端/后端对外端口；backend 容器内监听同端口，默认 3000 / 8000                   |
| `BACKEND_INTERNAL_URL`             | 前端（构建期 + 运行期）                  | 代理目标；本地默认`http://127.0.0.1:8000`，Docker 内 `http://backend:<BACKEND_PORT>` |
| `VC_PROVIDER_*` / `VC_MODEL_*` / `VC_CUSTOM_MODEL_*` | backend（compose `env_file` 注入；本地直跑读仓库根/backends 下 `.env`） | 后端配置覆盖层（供应商/默认模型/自定义模型），优先级高于 `config.yaml`，详见上方「配置说明」 |
| `VC_SERVER__*` / `VC_COMMON__*` | backend（同上） | API Server（host/port/log_level/access_log）与 Common（proxy/print_model_input）配置；未配置时 `server.port` 自动对齐 `.env` 的 `BACKEND_PORT` |
| `VC_TIMEOUT_IMAGE` / `VC_TIMEOUT_VIDEO` | backend（同上） | 生成超时（秒）：图片生成读取超时 / 视频生成 HTTP 与轮询上限，默认 3 小时（10800）；连接阶段仍为 15s 快速失败 |
| `NEXT_PUBLIC_BACKEND_PORT` | 前端（构建期） | 浏览器直连后端的端口（SSE），需与 `.env` 的 `BACKEND_PORT` 一致；缺省 8000 |

## 运行观测与上下文预算

- 调用观测：`core/observability.py` 以 JSONL 记录 LLM/VLM/生图/视频调用的阶段、模型、耗时、重试、缓存命中与 `input_chars`；不记录 prompt 正文、URL 或密钥。
- 汇总工具：`tools/observability_report.py` 输出按 stage/template/model/kind 的 P50/P95/Max、缓存命中、重试与按 `execution_id` 的输入总量 Top-N。
- grounding 缓存：会话隔离、进程内 LRU（64/会话、256/全局、8MB、TTL 2h）；键含实际图片字节 sha256、VLM 模型与策略版本；命中不回写正文。
- 上下文预算：模型上下文约 128k tokens；`input_chars` 是字符数，80,000 字符仅作经验告警（非安全线），hard 默认关闭；阈值见 `.env.example` 的 `VC_OBSERVABILITY_*`。

## 服务拓扑与端口

| 服务         | 端口                          | 说明                                                                            |
| ------------ | ----------------------------- | ------------------------------------------------------------------------------- |
| frontend     | `${FRONTEND_PORT:-3000}`（容器同端口）                          | Next.js standalone server；server 端 rewrite 代理`/api/*`、`/code/*`        |
| backend      | `${BACKEND_PORT:-8000}`（容器同端口） | FastAPI + uvicorn，单进程；`/code` 静态托管产物                               |
| 外部模型 API | 443                           | DashScope / OpenAI / Gemini / DeepSeek / 火山方舟 ARK / Kling（按所选模型访问） |

## 数据与产物

Docker 下配置与本地结果缓存落在宿主 `./data/`；元数据在 PostgreSQL 的 `pgdata` 卷、媒体在 MinIO 的 `miniodata` 卷。迁移时需同时迁移这些卷（或使用数据库/对象存储备份），不能只拷 `./data/`；完整步骤、旧产物兼容与验收见 [迁移服务器迁移方案](docs/designs/迁移服务器迁移方案-2026-11-04.md)。

| 宿主路径                       | 容器路径                    | 内容                                                               |
| ------------------------------ | --------------------------- | ------------------------------------------------------------------ |
| `./data/config/config.yaml`  | `/app/config.yaml`        | 配置（API Key、模型、生成参数）                                    |
| `./data/code/result/`        | `/app/code/result`        | 生成产物：`script/`、`image/`、`video/`、`task/<task_id>/` |
| PostgreSQL（`pgdata` volume） | `postgres:5432` | 会话、产物提交、Pipeline 任务等元数据（DB-only，恢复以 DB 为准） |
| MinIO（`miniodata` volume） | `minio:9000` | 媒体对象（图片/视频）与预签名访问 |

- **Session ID**：毫秒级时间戳；**Task ID**：`YYYYMMDD_HHMMSS_随机Hash`。
- Pipeline 产物按任务隔离在 `result/task/<task_id>/`（分段音频 / 视频、故事板 JSON、`final.mp4` 等）；上传的媒体文件经 `/api/upload_media` 落到任务目录后被引用。

## 测试与校验

- 后端：`backend/tests/` 有 pytest 套件；按项目规则在既有容器内执行。`tests/` 与仓库根未挂载，测试会按仓库结构读 `config.yaml.example`，并使用 `/code/result` 历史公共路径，因此拷到 `/app/tests` 并补 `/code -> /app/code` 软链（仅容器运行时，不改镜像）：`docker exec video-claw-backend sh -c 'rm -rf /app/tests && mkdir -p /app/tests && ln -sfn /app/code /code'`，然后 `docker cp video-claw/video-claw/backend/tests/. video-claw-backend:/app/tests/`，再 `/app/.venv/bin/python -m pytest /app/tests -q`。当前基线 **598 passed**；不要在宿主机直跑后端测试。
- 启动冒烟：`GET /api/health` + `GET /api/models`；功能冒烟走 `/sandbox` 或 Pipeline 页面。
- 前端：`npm run lint`（eslint）；`npm run build`（含 TypeScript 检查，同时产出 standalone 产物用于部署）。

## 说明

- **单进程约束**：SSE 订阅（`pipelines/events.py`）与运行中任务状态保存在进程内存，后端必须单进程运行；不要以多 worker 方式启动。
- **会话与产物留存**：会话/产物元数据在 PostgreSQL，媒体在 MinIO（本地 result 为运行时缓存），服务重启不丢；`DELETE /api/tasks/{id}` 会同步删除元数据与产物目录。
- **Docker 设计**：compose 只运行本地镜像（`pull_policy: never`，缺失即报错）；`/app` 内源码只读挂载与镜像运行时文件（`.venv` 等）共存，依赖环境始终来自镜像。
- 展示向 README（作品集 / 演示视频）见 [docs/README.md](docs/README.md)；工程文档入口：`backend/docs/api.md`、`video-claw/SKILL.md`、`video-claw/references/`。
