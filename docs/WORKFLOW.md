# VideoClaw 工作流详解：从灵感到成片

> 最近更新：2026-12-01（同步参考图阶段可选化、动态阶段集合与工作流默认 reference）。

> 本文档详细描述主流程的完整链路：输入 → 剧本 → 角色/场景设计 → 分镜 →〔可选：参考图〕→〔可选：提示词改写〕→ 视频片段 → 成片，以及每一阶段的处理流程、产物结构、用户介入点与失败兜底机制。
>
> 相关文档：`SKILL.md`（Agent 协作规则）、`references/workflow/*.md`（各阶段 API 操作手册）。

---

## 1. 总览

### 1.1 一句话流程

用户给一个"想法"（可选带文档素材、风格、画幅、模型选择）→ 系统自动完成主流程各阶段 → 产出按集拼接好的 mp4 成片；**每个阶段结束都会停下来等待用户确认**，且任意阶段都支持修改、重生成、跳过或上传自定义素材。

### 1.2 阶段与数据流

```mermaid
flowchart LR
    A[灵感 / 文档] --> S1[剧本生成]
    S1 -->|characters / settings / episodes| S2[角色·场景设计]
    S2 -->|角色图 / 场景图| S4[参考图生成（可选）]
    S1 --> S3[分镜设计]
    S3 -->|segments / shots| S4
    S3 -->|segments 同步为 clips| S5[视频生成]
    S4 -->|selected 首帧图| S5
    S5 -->|selected 视频片段| S6[后期剪辑]
    S6 --> OUT[成片 mp4 / 每集一个]
```

- **分镜阶段的产物会自动"投影"为参考图阶段的 `scenes`（参考图条目）与视频阶段的 `clips`（视频片段条目）**——修改分镜后，下游条目同步更新，已完成的内容保留。
- 阶段集合由配置决定：参考图阶段仅在 `reference_generation.enable=true` 时出现；提示词改写阶段仅在 `h3_rewrite.enable=true` 时出现。前端与 Agent MUST 以 `GET /api/stages` 返回的顺序为准，不得假定固定阶段数量或序号。
- 参考图阶段禁用时仅支持参考图生视频模式（reference）；首帧/首尾帧模式会在创建、模式切换或视频执行时被后端拒绝。
- 生产文生图/图生图与上传图片统一按 16:9 / 1080P（1920×1080）；上传图宽高比 1:4~4:1、长边≤1920、短边≤1080、文件≤20MB。
  - 示例配置不再为 Qwen-Image-2.1 基础版主动声明 `size_alignment`，1920×1080 原样下发；模型侧可能按 32 对齐返回 1920×1056，该差异按模型原生结果记录，不做拉伸/裁切。
- 每一阶段的产物（artifact）都保存为结构化 JSON（含每个条目的版本列表与当前选中项），既驱动下一阶段，也用于前端展示与用户介入。

### 1.3 关键概念

| 概念 | 说明 |
| --- | --- |
| **Session（会话）** | 一次完整创作的状态载体，`session_id` 为毫秒时间戳；元数据持久化于 **PostgreSQL**（DB-only，不再以 JSON 文件作为恢复源），媒体在 MinIO/本地 result |
| **Artifact（阶段产物）** | `artifacts[stage]` 结构化数据，如 `characters/settings`、`episodes`、`scenes`、`clips`、`final_videos`；条目统一带 `selected`（当前选用版本）、`versions`（历史版本）、`status` |
| **Stage 状态** | `pending`（无产物）→ `running`（执行中）→ `waiting`（有产物待用户介入）→ `completed`（确认完成）；另含 `stopped` / `error` |
| **停点（确认制）** | 每个阶段执行结束即进入 `waiting`，必须由用户确认（`POST /api/project/{sid}/continue`）才进入下一阶段；这是保证可控创作的核心机制 |
| **SSE 流式反馈** | `POST /api/project/{sid}/execute/{stage}` 与 `/intervene` 均返回 `text/event-stream`：`progress`（含逐条目完成事件）、`stage_complete`、`error`、`heartbeat` |
| **介入（Intervention）** | 阶段完成后通过 `/intervene` 携带 `modifications` 执行"部分重做"（指定条目重生成、修改描述、换图等），无需整阶段重跑 |

### 1.4 模型体系（贯穿所有阶段）

| 能力 | 会话字段 | 典型用途 |
| --- | --- | --- |
| LLM 文本 | `llm_model` | 剧本/分镜生成、提示词重写（doctor）、首帧提示词 |
| VLM 视觉语言 | `vlm_model` | 生成结果评估（打分/硬性失败项）、多版本选优 |
| 文生图 t2i | `image_t2i_model` | 角色/场景图、无参考图时的参考图 |
| 图生图 i2i | `image_it2i_model` | 带参考图（角色/场景一致）的参考图生成 |
| 视频 | `video_first_frame_model` / `video_start_end_model` / `video_reference_model` | 首帧 / 首尾帧 / 参考图三种生视频模式（由 `video_generation_mode` 决定用哪个） |

- 模型来源：**内置注册表**（DashScope / ARK / OpenAI / Gemini / Kling 等）+ **自定义供应商与模型**（`api_providers` 新增供应商：`protocol` = `openai` / `vllm-omni` / `sglang`；`custom_models` 引用注册，覆盖 LLM/VLM/文生图/图生图/视频）。
- 注册方式三选一（等价）：设置页「自定义供应商/自定义模型」、直接编辑 `config.yaml`、`.env` 变量（`VC_PROVIDER_*` / `VC_MODEL_*` / `VC_CUSTOM_MODEL_*`，优先级最高）。
- 客户端路由为**注册表优先**：命中自定义模型走协议适配层，否则走内置名称路由；未注册的模型 id 会明确报错（不会误落入某供应商默认分支）。
- **自定义图像模型的能力声明**（`capabilities`，设置页“高级能力参数”或直接写 YAML；口径来源 `docs/reference/Qwen-Image-2.1/`）：可声明 `num_inference_steps`（去噪步数）/ `true_cfg_scale` / `seed` / `sigmas` / `max_reference_images` / `size_alignment` / `turbo` 七项。未声明时请求字段与旧行为逐键一致；声明后文生图写入 `images/generations` 的 JSON、图生图写入 `images/edits` 的 multipart 表单字段（两条链路同一组值）。蒸馏权重（`turbo: true`，如 Qwen-Image-2.1-Turbo）**不**下发 `num_inference_steps`（调度随权重保存），要改调度只能声明 `sigmas`（仅能在 config.yaml 写，设置页不提供控件）。注意与视频侧同名参数语义不同：视频侧 `num_inference_steps` 是 sigma 点数、`fast_h3` 是快速模式标记，按模型类型解释、互不影响。非法/越界声明被忽略并记录（等同未声明），不会让生成失败；`size_alignment` 取整后尺寸低于协议下限时发送前拒绝。参考图：声明 `max_reference_images` 后由适配层按顺序收敛（超出部分不发出）并在日志记录数量与原因，生成配置面板（首页与项目页共用同一组件）据声明做发送前非阻塞提示；未声明时不裁剪，若服务端因超限报错则透出原文并提示可声明上限。远程形态（`http(s)`/`data:`）参考图会先落盘为会话临时副本再以文件 part 上传（避开官方 `url` 字段的 1024KB/part 限制），用完即清理；落盘失败在发送前拒绝。
- 每个模型有 `concurrency`（并发缺省 1，本地单卡服务最保守）；manual 视频与图片阶段按该值限流（会话里 `enable_concurrency=false` 时强制串行），auto 视频并发由资源池槽位决定。
- **web_search 实际分支（`models/llm_client.py`）**：

| 模型路由 | web_search 行为 |
|---|---|
| `gpt*`（OpenAI） | 透传 |
| 原 `deepseek*`（非 v3.2） | 透传 |
| `deepseek-v3.2`（DashScope Generation） | 透传 |
| 默认 DashScope Generation | 透传 |
| `gemini*` | 不透传 |
| DashScope VL（`kimi` / `qwen3.6-plus` / `qwen3.6-flash` / `vl`） | 不透传 |
| 自定义模型（custom chat/completions） | 参数传入适配层，但当前 payload 未使用（不生效，未报错） |

- **模型可用性预检**：第 2/4 阶段执行前检查所用图像模型（未注册 / 供应商缺失或不完整 / 内置缺 Key）→ 直接返回 `409 model_unavailable`（附字段级原因），不触发任何生成；设置页提供逐类型的**连通性测试**（`POST /api/models/test`，支持未保存草稿，不持久化配置）。

---

## 2. 创建项目（输入）

**接口**：`POST /api/project/start`

```json
{
  "idea": "一个程序员离职后收购老东家的故事",
  "file_path": "1720392941_script.docx",
  "style": "anime",
  "video_ratio": "16:9",
  "video_resolution": "720P",
  "expand_idea": true,
  "episodes": 4,
  "llm_model": "qwen3.5-plus",
  "vlm_model": "qwen3.5-plus",
  "image_t2i_model": "doubao-seedream-5-0-260128",
  "image_it2i_model": "doubao-seedream-5-0-260128",
  "video_first_frame_model": "wan2.7-i2v",
  "video_start_end_model": "wan2.7-i2v",
  "video_reference_model": "wan2.7-r2v",
  "video_generation_mode": "reference",
  "enable_concurrency": true,
  "web_search": false
}
```

流程：

1. 若 `file_path` 存在，后端解析文档（.txt/.md/.pdf/.doc/.docx）并与 `idea` 拼接作为最终灵感（`POST /api/upload_file` 先上传得到路径）；
2. 校验必需模型字段（LLM/VLM/文生图/图生图 + 当前视频模式的模型）；
3. 创建会话，写入 `meta`：灵感、风格、画幅、分辨率、全部模型选择、是否开启并发/联网、集数等；
4. 之后各阶段通过 `POST /api/project/{sid}/execute/{stage}` 触发，全程可用 `GET /api/project/{sid}/status` 轮询状态。

**用户在此阶段可介入**：随时通过 `PATCH /api/project/{sid}/models` 调整会话级模型/画幅/分辨率；用顶栏「生成配置」面板即可操作。

---

## 3. 剧本生成（script_generation）

**执行**：`ScriptWriterAgent` ｜ **模型**：`llm_model`（+ 可选 `web_search`）

处理流程：

1. 按灵感/文档、风格与集数由 LLM 生成结构化剧本；`expand_idea` 仅作为会话参数保留，**当前后端不执行创意扩写**；
2. 通过 SSE `progress` 与 `stage_complete` 推送进度/完成（`progress.data` 可含 `asset_complete` 条目事件）；旧版分幕事件已移除；
3. 落盘为阶段产物，阶段进入 `waiting`，等待用户确认。

**产物结构**（`artifacts.script_generation`）：

```json
{
  "characters": [
    {"character_id": "char_1", "name": "林澈", "description": "32 岁程序员…", "species": ""}
  ],
  "settings": [
    {"setting_id": "set_1", "name": "旧办公室", "description": "深夜的开放工位…"}
  ],
  "episodes": [
    {"episode_number": 1, "act_title": "第一集·离场",
     "segments": [
       {"segment_id": "seg_01_01",
        "shots": [{"shot_id": "shot_01", "content": "镜头内容", "plot": "剧情", "duration": 5}]}
     ]}
  ]
}
```

**用户可介入**：

- 修改剧本文本/角色/场景/分集（`PATCH /api/project/{sid}/artifact/script_generation`，支持新增空白角色/场景/剧集）；
- **剧本AI修改**：以自然语言给出修改方向（`revise_script`）→ 后端只回 `pending_revision` 预览，用户确认后才写入；前端入口位于每集剧本卡片头部（与「手工修改」并列，点击后默认锁定当前集，可在弹窗内切换全剧）；
- **剧本AI质检**（导入模式）：`review_script` 对当前剧本逐行质检，只回 `pending_review` 预览（`replace` / `insert_after` / `delete` 三类操作）；用户勾选建议后以 `apply_script_review` 应用所选修改，正文变更会同步清空行级标注并标记下游待重新确认。质检提示词内置四条约束：内容与时序准确、合理规划时间、优化视听节奏、总时长灵活；分镜提示词同步声明原文保真、台词时长与节奏约束。质检单集上限 8000 字符、全剧上限 10000 字符，超出请缩短/减少集数或等待分批质检支持（当前尚未实现分批）；所有 LLM/VLM 阶段统一默认 600s；质检长输出在此基础上 600s 起步、约 6 字符/秒、1800s 封顶，按实际 prompt 长度动态放宽。质检会过滤空行/元信息/制作标记的删除、字幕↔对白错行与说话人错配，并按集号/行号排序；拆分台词统一用 replace（≤3 段，超过 3 段的建议会被保守丢弃、不截断正文），对白续行需同说话人、动作行续行需说话人对白或 `<action>`，动作/描述行 replace 需与原行 4 字窗口覆盖率 ≥65%，对白行以原行正文为参照字符覆盖率 ≥20%；对白和动作行长度均 ≤ `max(原长*1.4, 原长+4)`（允许换序/小幅润色），`<action>` 内容也需接地；应用后落盘最小快照，恢复校验使用 structure 指纹 + 仅 summary 辅助指纹，可从页面“恢复上版剧本”（摘要改动后恢复会拒绝，琥珀条可能保留，属已知 UI 边界）；弹窗提供红/绿字符级 diff；宿主 8500 端口与前端真实 API 代理已恢复；空转 replace 会被丢弃；insert_after 需有原行文字依据且每行≤2 条，新增制作标记或原文没有的括号状态（如（微笑））会被过滤。质检结果弹窗仅提供「忽略质检」（只关闭弹窗并保留预览，可从剧本内容下方的「查看质检结果（N）」重新打开）与应用所选修改，不提供「取消质检」；剧本AI质检入口位于「剧本内容」模块之后、「剧本人物与场景」之前，查看模式固定为「剧本标题 → 剧本内容 → 剧本人物与场景」三个内容模块（质检提示条与入口不计入内容模块）。
- **智能续写**：后端保留 `smart_continue` 兼容，前端入口已隐藏；
- 确认（`/continue`）后进入第 2、3 阶段。

---

## 4. 角色/场景设计（character_design）

**执行**：`CharacterDesignerAgent` ｜ **模型**：`image_t2i_model` 生成，`vlm_model` 评估，`llm_model` 供 doctor 重写提示词

处理流程：

1. **模型可用性预检**（新增）：不可用 → `409 model_unavailable`（不启动生成）；
2. **条目种子化**（新增）：若尚无产物条目，先把剧本中的角色/场景落为待生成条目（`pending`、可逐条上传），保证任何情况下都有上传落点；
3. 逐条目并发生成角色设计图 / 场景背景图（并发 = 模型 `concurrency`，缺省 1）；
4. 每条目做 **VLM 评估**（评分/硬性失败项）：不合格时把评估反馈注入提示词，最多重试 3 轮；仍不合格则调 VLM 在多个版本中选最佳；
5. 失败的条目带 `status: failed`；若是模型级错误（鉴权/模型不存在/连接失败等）会额外标注 `error_type: "model_unavailable"`；
6. 阶段进入 `waiting`。

**产物结构**：条目形如

```json
{"id": "char_1", "name": "林澈", "description": "…", "selected": "code/result/image/<sid>/Assets/characters/char_1.png",
 "versions": ["…v1.png", "…v2.png"], "status": "done"}
```

（`settings` 同理；图片落盘于 `data/code/result/image/<sid>/Assets/{characters,settings}/`）

**用户可介入**：

- 逐条目**上传自有图片**：`POST /api/project/{sid}/artifact/character_design/upload_image`（`item_type=characters|settings`）→ 追加版本并设为 `selected`，阶段状态自动重算（全部条目有 `selected` 即 `completed`）；
- 选择版本、修改名称/描述、单条目或批量重生成（`/intervene` → `regenerate_characters` / `regenerate_settings` / `update_descriptions`）；
- **模型不可用兜底（新增）**：预检失败时前端弹出引导弹窗（含原因）→「上传图片 / 更换模型 / 重试」三选一。

---

## 5. 分镜设计（storyboard）

**执行**：`StoryboardAgent` ｜ **模型**：`llm_model`

处理流程：

1. 按集将剧本拆为若干**片段（segment）**，每段包含若干**镜头（shot）**：给出 `plot`（剧情）、`visual_prompt`（画面提示词）、时长等；
2. 流式逐场上报（`scene_shots_complete`），前端实时渲染；
3. **跨阶段同步（关键）**：分镜完成后，每个 segment 自动同步为
   - 参考图阶段的 `scenes` 条目（参考图待生成，字段含 `description=visual_prompt`）；
   - 视频阶段（`video_generation`）的 `clips` 条目（视频待生成，字段含 `description=plot 汇总`、`duration`、`episode`）；
4. 阶段进入 `waiting`。

**产物结构**：

```json
{"episodes": [
  {"episode_number": 1, "act_title": "…",
   "segments": [
     {"segment_id": "seg_01_01", "total_duration": 10,
      "shots": [{"shot_id": "shot_01", "content": "…", "plot": "…", "visual_prompt": "…", "duration": 5}]}
   ]}
]}
```

**用户可介入**：直接编辑分镜（`PATCH artifact/storyboard`，含 `episodes/segments/shots`）；保存后自动同步更新第 4/5 阶段的未生成条目（已生成/已上传的条目保留）。

---

## 6. 参考图生成（reference_generation，可选阶段）

> 仅当 `reference_generation.enable=true`（config.yaml 或 `.env` 的 `VC_REFERENCE_GENERATION__ENABLE`）时存在；
> 禁用后该阶段不注入流程，且仅支持 reference 模式。启用时仍保留 reference 模式下“不生成分镜图”的跳过语义。

**执行**：`ReferenceGeneratorAgent` ｜ **模型**：有参考图时用 `image_it2i_model`，否则 `image_t2i_model`；`vlm_model` 评估；`llm_model` 生成首帧提示词

处理流程：

1. **模型可用性预检**（同角色/场景设计阶段，覆盖 t2i 与 i2i 两个字段）；
2. 从分镜 segments 构建任务，为每个片段收集参考图（该段涉及的角色图/场景图，`selected` 版本）；
3. 由 LLM 为每个片段生成首帧画面提示词（失败时回退用剧情文本）；
4. 生成参考图（多版本，默认最多 3 版）：VLM 评估打分/硬性失败项 → 不合格带反馈重试 → 仍不合格时 VLM 在多版本中选最佳（低分但有候选图时保留供人工确认）；
5. 完全无产出的片段标记 `failed`（模型级错误带 `error_type`）；阶段进入 `waiting`。

**产物结构**（`scenes`）：`{"id": "seg_01_01", "name", "index", "description", "visual_prompt", "selected", "versions", "status", "episode"}`；图片落盘于 `data/code/result/image/<sid>/Scenes/`。

**用户可介入**：

- 逐条目**上传自有参考图**（`upload_image`，`item_type=scenes`）——不依赖模型生成；
- 选择版本、编辑描述、单片段重生成（`/intervene` → `regenerate_scenes`）；
- 模型不可用兜底弹窗（同角色/场景设计阶段）；
- 确认后，`selected` 参考图即作为**视频阶段（`video_generation`）的首帧输入**。

**参考图生视频模式（`video_generation_mode=reference`）下本阶段跳过**：

- 执行入口直接短路：不加载图像模型、不生成任何文件、不调用 VLM 评估；产物为 `scenes: []` 与嵌套跳过标记 `skip: {reason, note, mode}`（MUST NOT 新增任何顶层标量键），阶段正常完成并可晋升为正式快照；单条重生成介入同样被忽略；
- 编排层不为本阶段规划或物化角色/场景资产，资产未产出时也不会因消费错误使阶段失败；
- 完成态按**当前生成方式**判定：reference 模式下该阶段一律已完成（分镜同步写入的占位条目不改变结论）；快照晋升只看产物自身的 `skip` 标记，两者结论始终一致；
- 切换生成方式时双向对齐标记：切到 reference 且产物存在时一律确保 `skip`（不检查是否有图），切走时一律清除；切回首帧/首尾帧且无可用选中图时阶段回到待生成，且本阶段「继续」被拒绝（提示先重新生成分镜图）；
- 图像模型依赖按模式放行：reference 模式下不要求 `image_it2i_model`（文生图仍必需，角色/场景设计依赖它）；其他模式规则不变；
- 界面：参考图页显示「本模式不生成参考图」说明且不渲染条目列表（以当前模式为首要判据，残留标记不触发说明）；视频页不显示「未检测到首帧参考图」警告；
- 接口防线：跳过形态下对不存在的分镜条目上传图片返回明确错误，不凭空新建条目；其它字段更新（如描述回写）不清除 `skip`；
- 范围：本阶段仍会在分镜结构同步时被写入占位条目（数据镜像）；收益是消除图像生成/评估与资产物化开销，不是“编排层零开销”。用户绕过提示直接从视频阶段继续时，视频阶段以输入图缺失错误失败（可恢复）。

---

## 7. 可选阶段：提示词改写（prompt_rewrite）

> 本阶段仅在 `h3_rewrite.enable=true`（config.yaml 或 `.env` 的 `VC_H3_REWRITE__ENABLE`）时被注入流程，
> 位置固定在「参考图生成」与「视频生成」之间；默认禁用时主流程保持 6 个必选阶段，本阶段不出现在
> `/api/stages`、引擎阶段序列与前端导航中。实现为原生本地 LLM 调用（知识资产内嵌于
> `prompts/prompt_rewrite/`），无外部服务依赖。

### 7.1 输入与模式推导

- **输入**：`storyboard` 产物按集/片段收集 `segment_id`、镜头正文（`shots[].content` 拼接）、`total_duration`（夹取到 H3 支持的 4~15 秒，非法回退 8 秒）、`characters`、`setting`，按 `segment_id` 排序；`reference_generation` 的 `scenes[].selected` 提供素材角色；`character_design` 的角色描述与场景设定作为**权威事实**注入。
- **模式 resolver**（纯函数 `resolve_h3_mode`）：以 `video_generation_mode` 为默认依据、素材角色为修正依据，产出 `T2VA / I2VA / FL2VA / L2VA / Ref2VA`。`reference` 优先于帧（→ Ref2VA）；首尾都有图 → FL2VA；仅尾帧 → L2VA；仅首帧 → I2VA；无图 → T2VA。`start_end_frame` 模式的尾帧取**下一分镜的选中图**（与视频阶段的首尾帧取图逻辑一致），末分镜无下一张时落 I2VA。
- **两级模式契约**：改写层模式与传输层 task 不是同一词汇表。`models/custom_video.py::_task_for_input` 只输出 `t2va / fl2va / ref2va` 三种——I2VA、L2VA、FL2VA 均归并到 `fl2va`，由帧语义参数区分（vllm-omni 的 `extra_params.frame_indices`，sglang 的 `conditions[].role=keyframe` + `frame_index`）。两层必须落同一传输类，否则属于接线缺陷。
- **指南选路**：`Ref2VA` 读 `references/ref-en.txt`（六段结构 + `<Picture N>` 参考标签），其余四种共用 `references/base-en.txt`（三字段结构）；由 `system_zh.txt` 内联所选指南，单次调用消费，无运行时技能发现。

### 7.2 执行模型与质量保障

- **串行逐分镜与带草稿修订**：每个分镜以**一次 LLM 调用为正常路径**；确定性校验不通过时，携带**按字段分节截断的被拒草稿 + 违规清单**回喂，要求只修正违规项，**最多 2 次**；连续两轮问题清单相同则回退为不带草稿的完整重写。仍失败则该条目 `status=failed` 并记录违规清单与最后一次被拒输出（`rejected_output`），**不阻塞其他条目**，也不静默放行。单条目生成调用上限 3 次。
- **校验器（`_validate_h3_prompt`）**：必填字段存在且顺序正确（基础三字段 / Ref2VA 六段）、时长声明与目标一致、Ref2VA 内部标签定义自洽（未定义标签仅在该模式检查）、抽象词黑名单命中、正文语言为英文（对话/歌词/画面文字与引号内内容豁免）；新增关键帧对齐（对齐声明首行+空行、I2VA 首帧 0.00 句、FL2VA/L2VA 尾帧对齐点、`S.SS` 两位小数）、首镜头无时间戳、cut time 严格递增且不越界、时间点不越界、`<Picture N>` 数量与 resolver 素材角色一致（L2VA 尾帧计 1）。**不**强制区间式时间轴，**不**要求 Ref2VA 标签必须被详细描述段引用（官方允许只在定义内引用）。关键帧对齐声明与字段之间的空行在**校验前做确定性规范化**（仅补空行，不改正文）：实测真实模型稳定不写空行，纯格式差异不应让条目重试耗尽。
- **可选质量评审（`h3_rewrite.judge_enable`，默认关闭）**：对通过确定性校验的草稿至多评审 1 次（四维：忠于分镜与权威事实 / 视觉对齐 / 具体性 / 跨分镜连续性），不达标且生成预算未耗尽时复用同一草稿回喂通道触发至多 1 次修订，修订后不再评审。结果写入条目可选 `quality`，仅作**软门槛与诊断**：不阻塞停点、不改条目状态归一、不承诺界面可见；带 `judged_prompt_hash` 与 `applies_to_final` 标注评分对应的正文版本。评审调用失败降级为 `verdict=unavailable`，不阻塞改写。
- **VLM grounding（独立开关 `h3_rewrite.grounding_enable`，默认 true）**：仅 `I2VA / FL2VA / Ref2VA` 调用；对选中的参考图产出**客观画面描述**并注入改写输入，VLM 不参与写提示词。成功描述进入**会话隔离 LRU**（键含 session、实际图片字节 sha256、VLM 模型、grounding 策略版本；64/会话、256/全局、8MB、TTL 2h），同图跨执行不重复调用；空/失败仅在当前执行内负缓存。失败或开关关闭时回退为无 grounding 的纯文本输入，**模式保持不变**，条目记 `grounding: {described: false, text_only: true}`，阶段末尾输出一条「grounding 降级 N/M 条目」汇总日志（关闭阶段的唯一途径是 `enable`）。缓存命中写观测（`cache_hit=true`），不改变媒体权限校验。
- **跨分镜连续性**：串行累积前序条目的主体与风格摘要（`continuity` 字段）。优先级为：角色/场景权威事实 > 当前分镜明确要求 > 用户修改意见 > continuity 摘要 > 模型自由补充；continuity 与权威事实冲突时忽略该条，防止前序错误沿链放大。
- **模型选择与回退**：改写用模型 `h3_rewrite.llm_model` → 会话 `llm_model` → 全局 `Config.LLM_MODEL`；grounding 用 `h3_rewrite.vlm_model` → 会话 `vlm_model` → `Config.VLM_MODEL`。`h3_rewrite.temperature` 目前是**预留字段，未透传到模型调用**（设置页与 api.md 已标注）。

### 7.3 产物与用户介入

```json
{
  "items": [
    {
      "id": "seg_01_01", "name": "第1集-片段1", "index": 1, "episode": 1,
      "original_prompt": "分镜正文", "rewritten_prompt": "H3 规范提示词（英文）",
      "input_mode": "I2VA", "duration": 8,
      "continuity": "主体与风格摘要", "grounding": {"image_hash": "…", "described": true},
      "versions": [{"content": "…", "source": "agent", "created_at": "…"}],
      "quality": {
        "verdict": "pass | needs_revision | unavailable", "score": 4, "threshold": 3,
        "dimensions": {"faithfulness": 4, "visual_alignment": 4, "specificity": 5, "continuity": 4},
        "issues": [{"dimension": "faithfulness", "severity": "minor", "message": "…"}],
        "revision_attempted": false,
        "judged_prompt_hash": "…", "judged_revision": 1, "applies_to_final": true
      },
      "status": "done"
    }
  ]
}
```

- **质量评审（可选）**：`quality` 仅在 `h3_rewrite.judge_enable=true` 时存在，是**软门槛**（不阻塞停点、不改状态归一、不承诺界面可见）；`applies_to_final=false` 表示评分针对修订前版本。离线 judge 评分脚本不在本变更范围，本阶段只提供运行时可选的评审能力。
- **停点**：阶段完成进入 `waiting`，需用户确认后 `continue`；前端「确认改写结果并继续」。
- **四种介入**：① 单条重新生成（`regenerate_items`，后台单条，**不携带连续性链**，保留权威事实与 grounding）；② 按修改意见修订（`revise_items`，上一版进「用户修改」优先级区并作为 `superseded` 版本留存）；③ 直接编辑改写结果（更新 artifact）；④ 阶段级重新执行。
- **实时反馈**：SSE 逐条上报进度（`percent` 按 (i+1)/总数，起始 2%、完成 100%，消息为「分镜 <id> 完成/失败」）与条目完成事件 `asset_complete{type:"items"}`。服务端收到事件时按 id 追加/更新本阶段产物条目并落盘（`orchestrator.merge_progress_artifact`），而**事件另带渲染字段**（`name/original_prompt/input_mode/duration/continuity/grounding/rewritten_prompt/truncated`），因此执行期条目能按完成顺序逐条出现并被检视。注意：改写正文**只走事件、不写入服务端 shell**（避开每条完成全量重写会话文件），所以执行中刷新/断线后条目正文会回落为明示的占位态（不会误报“改写结果为空”），完整正文以阶段完成后的产物为权威；超过上限时 `truncated=true`（上限为集中定义的工程默认值 8000 字符，尚未按真实分布校准）。
- **下游消费**：视频生成阶段使用改写后的提示词；未产出或失败的条目由视频阶段回退默认拼装。
- **未启用时的拦截**：任何执行入口调用 `PromptRewriteAgent.check_enabled()` 抛出明确错误（指引设置页 enable 或 `VC_H3_REWRITE__ENABLE`）；前端改写面板在拿到 `/api/stages` 的 `prompt_rewrite_enabled=false` 时显示同源提示，但不替代后端校验。

## 8. 视频生成（video_generation）

**执行**：`VideoDirectorAgent` ｜ **模型**：按 `video_generation_mode` 取 `video_first_frame_model` / `video_start_end_model` / `video_reference_model`

三种生成模式（会话级切换）：

| 模式 | 能力标签 | 输入 → 输出 |
| --- | --- | --- |
| 首帧生视频 `first_frame` | `first_frame_i2v` | 参考图阶段 `selected` 图作为首帧 → 动态视频 |
| 首尾帧生视频 `start_end_frame` | `start_end_frame_i2v` | 首帧/尾帧两张图 → 中间过渡视频 |
| 参考图生视频 `reference` | `reference_to_video` | 多张参考图（角色/场景）→ 角色一致、含数字人口播等高级能力（支持原生音频/多镜头） |

> 参考图生视频每次模型请求最多携带 4 张参考图；超出时优先移除场景/地点图，再按分镜人物顺序截断人物图。门禁只影响请求 image 参数，不改写提示词正文。

处理流程：

1. 读取本阶段 `clips` 条目（描述/时长/所属集）与参考图阶段的 `selected_images`（自动注入）；
2. 为每个片段组装提示词：风格控制 + 人物列表（角色描述）+ 分镜段落（剧情/动作），并附加"不要生成字幕或水印"；
3. auto 模式按资源池/实例槽位批量入队，由单进程 `DispatchRuntime` 统一派发；manual 模式仍按模型 `concurrency` 调用。视频落盘到 job 独立版本路径 `<segment_id>[_vN].mp4`；
4. 每个条目追加版本并设 `selected`；阶段进入 `waiting`。

**自定义模型在这阶段的约定**（vllm-omni / sglang / OpenAI 标准）：

- 支持四种能力：`text_to_video`（文生视频）、`first_frame_i2v`（首帧）、`start_end_frame_i2v`（首尾帧）、`reference_to_video`（参考图）；另含媒体参考扩展能力标签 `audio_reference`（音频参考）与 `video_reference`（参考视频，仅 vllm-omni 协议支持），未声明对应能力的模型不出现在相应选择入口；
- MiniMax-H3 任务自动推断并携带：纯文本 `t2va`、含首帧/首尾帧 `fl2va`、含参考图 `ref2va`；vllm-omni 以 `extra_params`（task/duration/frame_indices）为首选形态、失败自动回退旧形态；sglang 以 `task` 字段为必填；
- 多图字段：vllm-omni 多图用 `input_references` 重复（首尾帧附 `frame_indices=[0, -1]`）；sglang 顺序多图用同名 `input_reference` 重复；均保留命名回退候选（`last_frame` / `reference_images` / `image[]` 等）；含图的创建仅走 multipart（避免退化为“无图生成”）；分辨率 `768P` 为 MiniMax-H3 默认短边档位（各画幅短边固定 768）；
- sglang 的图片参考只走 `conditions[].uri`（服务端可见 URI；手册明确通用上传字段不会被 lowered 进 H3 参考条件），因此含图请求以 conditions 为首选形态，顺序为 `conditions(HTTP) → conditions(file://) → multipart`。跨机部署必须配置 `server.media_ref_base_url` 或 `.env` 的 `VC_MEDIA_REF_BASE_URL`（= 推理服务可访问的后端地址），否则 `file://` 路径对端读不到（报 source does not exist or is not a file）；未配置时行为与旧版一致，服务端读不到资源时错误信息会附可执行提示（真机已证实 sglang 接受 `http://` 形态的 conditions uri，无需共享挂载）；
- 任务类型可与服务实例对齐：推理服务在内存受限 profile 下用 `--task-type fl2va|ref2va` 只加载单个 DiT partition，task 不符会被 500。模型 `capabilities.tasks`（如 `['ref2va']`）声明后：视频阶段执行前按 `video_generation_mode` 推导本次在主流程中唯一可能的 task（`reference → ref2va`；`first_frame` / `start_end_frame → fl2va`，不含 `t2va`）并与声明集合比对，未获授权且交集为空时返回结构化 409（`code=model_unavailable`、`error_code=task_not_supported`），**不启动生成**；判定顺序为先授权后交集。传输层同时**默认拒绝**（不再静默把首/尾帧图降级为参考图），错误给出三条路径：修正 `capabilities.tasks`、改选生成方式/模型、或显式开启 `allow_frame_as_reference`。仅在模型 `capabilities.allow_frame_as_reference: true` 且集合含 `ref2va` 时才按 `ref2va` 下发（首/尾帧图并入参考图、图在前并记录调整），且**提示词仍按当前生成方式产出**（不因开关变成完整参考图提示词结构）。`tasks` 写了但没有任何合法值会被当作配置错误（`error_code=tasks_invalid`）拒绝，不会退化为“未声明”。未声明 `tasks` 时行为与旧版一致（不做任务对齐，服务端仍可能返回 partition 不匹配错误）。预检只覆盖阶段执行与介入重跑两个入口（`/start` 只建会话、`/continue` 只重算状态），沙盒、一次性 Pipeline 与模型连通测试由传输层兜底；
- 采样调度参数可在模型 `capabilities` 声明（设置页“高级能力参数”或直接写 YAML）：`num_inference_steps` / `flow_shift` / `audio_flow_shift` / `fast_h3`。未声明时不下发（行为与旧版一致）；声明后 vllm-omni 写顶层表单字段（`audio_flow_shift` 归 `extra_params`），sglang 写 JSON 顶层，且同步/异步两条链路一致。取值需按权重：标准 50、Turbo 4step→5、Turbo 8step→9、FastH3→4（此时不传两个 shift）；
- **音视频参考**（vllm-omni / MiniMax-H3 ref2va）：音频参考以 `audio_reference={"audio_url": <HTTP(S) 或 data: URL>}` 表单字段携带（本地文件先转为服务端可访问 URL；跨机部署需保证该 URL 可被推理服务访问，否则改填 `data:` URL）；视频参考与图片参考按传入顺序合并进 `input_references` 重复上传（MIME 按文件类型推断：`video/mp4`、`video/quicktime`、`video/webm` 等）；媒体参考提交失败时按既有回退序列处理，最终失败错误包含服务端响应与目标地址，**绝不静默退化为无参考请求**；sync（`/v1/videos/sync`）与异步三段式两条链路行为一致；
- 采用三段式异步任务：创建（multipart 主形态，含文件时必用）→ 轮询任务状态（`GET /v1/videos/{id}`，失败回退列表）→ 下载内容写入 `save_path`；
- 与内置客户端约定一致：**既落盘又返回远端标识**；轮询有超时上限，失败/超时会尽力取消任务；`api_key` 为空时不发鉴权头（兼容零鉴权本地服务）。

**统一视频参数与协议字段映射**（单点映射构造器，`models/custom_video.py`）：

统一参数：时长 `duration`（整数秒）、画幅 `ratio`、分辨率 `resolution`（档位或显式 `WxH`）、可选 `fps`、可选 `short_edge`。**未提供 fps/short_edge 且模型未声明 short_edge 时，请求与既有实现完全一致（向后兼容）；新字段仅在用户显式设置或模型能力声明触发时注入。**

| 统一参数 | vllm-omni | sglang | openai 兼容 |
| --- | --- | --- | --- |
| ratio + resolution | 推导 `width`/`height`（如 16:9+720P → 1280×720）；模型声明 `short_edge` 时改用 `short_edge`+`aspect_ratio`（不再下发 `size`） | `target.aspect_ratio`（+ `target.short_edge`），`size` 保留 | `size`（宽高串，始终下发） |
| duration（经能力夹取） | `extra_params.duration`（浮点秒）+ 顶层 `seconds` | `target.duration_seconds` + 顶层 `seconds`（三者同源一致） | `seconds` |
| fps | `fps` 字段（模型声明 `fps` 支持列表时注入，越界夹取到最近支持值） | 不注入（服务端默认） | 不注入 |

**模型能力声明**（自定义模型 `capabilities`，经 `/api/models` 下发到前端联动）：

- `duration: {min, max}`：时长夹取范围（默认 2–10；MiniMax-H3 类模型建议声明 `{min: 4, max: 15}`）；越界夹取到边界并记录；
- `fps: [24]`：支持的帧率列表；未声明时请求携带的 fps 会被忽略（沿用服务端默认）并记录；
- `short_edge: 768`：声明后 vllm-omni 走 `short_edge`+`aspect_ratio`、sglang 注入 `target`；
- `ratios` / `resolutions`：画幅/分辨率可选范围（前端生成配置按此联动过滤）。

**会话级参数**（`generation.*` / 会话 meta，随 `/api/project/start` 与 `PATCH /api/project/{id}/models` 传递）：`video_ratio`、`video_resolution` 既有之外，新增 `video_duration`（会话级时长覆盖，缺省跟随分镜时长）、`video_fps`、`video_short_edge`（缺省不注入）、`audio_reference_url`（可选音频参考，仅对声明 `audio_reference` 能力的自定义视频模型生效，缺省不改变现有链路）。参数夹取/忽略事实记录在后端日志，沙盒接口响应以 `warnings` 字段透出；任务侧"生成配置 → 高级参数"面板按所选模型能力联动并在切换模型时夹取当前值并提示。

**用户可介入**：

- 取消勾选某些片段（跳过生成/不参与拼接）、修改片段描述（作为提示词）、单片段重生成（`/intervene` → `regenerate_clips`）；
- 选择版本（多版本对比）后确认进入剪辑。

---

## 9. 后期剪辑（post_production）

**执行**：`VideoEditorAgent` ｜ **工具**：ffmpeg（无需模型）

处理流程：

1. 按集（`clip.episode`）分组所有 `selected` 视频片段，按片段序号排序；
2. 对每一集执行 ffmpeg 拼接（H.264 + AAC、`+faststart`），输出 `data/code/result/video/<sid>/output/<sid>_ep<N>.mp4`；
3. 写入产物：

```json
{"final_videos": [{"episode": 1, "path": "code/result/video/<sid>/output/<sid>_ep1.mp4", "name": "第一集·离场"}],
 "final_video": "code/result/video/<sid>/output/<sid>_ep1.mp4"}
```

4. 全部完成后会话进入可交付状态，成片可直接播放/下载。

**用户可介入**：单集重新拼接（`/intervene` → `regenerate_episodes`）；对某集片段替换后只重拼该集。

---

## 10. 贯穿机制

### 10.1 状态机与"停点"节奏

```
pending → running → waiting →（用户确认 /continue）→ completed → 下一阶段
                 ↘ error / stopped（可恢复：保留已完成内容，支持重试或继续）
```

- 阶段状态由产物完整性**自动重算**：例如参考图阶段所有 `scenes` 都有 `selected` 即 `completed`；
- 前端与 Agent 均可通过 `GET /api/project/{sid}/status` 恢复现场（后端重启/断线重连后可用）。
- **陈旧 `running` 的归一**：会话持久化记录执行归属凭据（`boot_id`，进程启动标识）。服务重启后在两个装载入口
  （启动批量、首次访问懒加载）对“归属与当前进程不符（含旧会话缺字段）”的 `running` 归一为 `stopped`（可重做的
  终态），产物/`versions`/`selected` 不动、不判为失败；同进程内在跑的执行（`boot_id` 匹配）与后台单条重生成（不置
  阶段 `running`）不受影响。中断原因写入日志/落盘（`stage_progress.interrupted_by_restart`）；前端 stopped 展示
  维持既有“已停止”语义（不读该原因）。

### 10.2 用户介入的四种形式

| 形式 | 接口 | 适用 |
| --- | --- | --- |
| 文本修改 | `PATCH /api/project/{sid}/artifact/{stage}` | 剧本/分镜/角色描述/片段描述等 |
| 选择/勾选 | `PATCH /api/project/{sid}/artifact/{stage}`（提交 `selected` 映射/条目状态） | 版本选中、片段取舍 |
| 上传自定义素材 | `POST .../artifact/{stage}/upload_image` | 角色/场景设计阶段的角色/场景图、参考图阶段的参考图 |
| 部分重做 | `POST /api/project/{sid}/intervene` | 指定条目重生成、单集重拼等（`modifications` 按阶段定义） |

阶段执行期间的写入可见性（openspec: `running-stage-read-model`）：

- 某阶段正在执行时，对该阶段条目的写入（上传图片、选版本、改描述）MUST 在写响应、`GET /artifact`、`GET /status` 三处立即反映；运行中展示层（条目清单预览、条目事件）不得遮蔽执行期间已提交的用户写入。该约束只作用于“正在执行的阶段自身的产物”，不跳阶段生效。
- 分镜设计（`storyboard`）阶段的剧集/片段是结构化文本产物，不属条目容器，不在上述约束范围内。
- 前端闸门按条目判定：某条目正在为本条调图时，该行的「上传照片」置灰并提示“本条生成中...”；同阶段其他条目、已完成/失败/等待中的条目仍可上传。闸门只是避免无效动作，不替代上述可见性保证。

### 10.3 并发与稳定性

- auto 模式的视频并发来自资源池：池成员槽位、`max_running_jobs`、`max_concurrency_per_execution` 与不可变成员快照共同决定，不再按单模型 `concurrency` 排队；manual 仍按模型 `concurrency`。台词/情节评估在 `enable_concurrency=true` 时并行，false 时串行；
- 长时间任务支持 `stop`（`POST /api/project/{sid}/stop`）中断并保留已完成内容；
- 生成失败的条目可单独重试；模型级失败会携带 `error_type=model_unavailable` 供前端弹窗引导。

### 10.4 视频自动调度与资源池

- 开关与路径：`VC_VIDEO_DISPATCH__ENABLED`、`VC_VIDEO_PROFILES_FILE`；池/实例/默认池/队列策略都在运行时 YAML，不写 `config.yaml`。样例为 `backend/video_profiles.yaml.example`，Docker 下默认映射到 `/app/data/video_profiles.yaml`。
- auto 执行先按 `video_generation_mode` 选择兼容且就绪的 profile，再以不可变批次快照入队；同一个 profile 的空闲槽按 owner/session 轮转使用。manual 仍按具体模型执行。
- 队列阶段可在 `GET /api/video/jobs/{job_id}` 的 `dispatch_phase` 查看（`queued` / `waiting_pool_unavailable`）；作业 owner 或管理员可查询/取消。
- 管理 API：`GET /api/video/profiles`、`GET /api/video/resources/summary`、`GET /api/video/resources/diagnostics`、`PUT /api/video/profiles`（必须带 `expected_revision`）、`POST /api/video/profiles/reload`、`POST /api/video/instances/{id}/qualify|drain|undrain`、`POST /api/video/dispatch/stop|resume`、`POST /api/video/jobs/{id}/cancel`、`POST /api/video/resources/deleting/reconcile`。
- 单进程约束：执行归属依赖 `boot_id`，检测到多 worker 配置会拒绝启动；不要以横向扩容多实例共享会话目录。
- 4.9 的 canonical 派发物化/签名刷新/发布器接线范围是 workflow auto；沙盒与 Pipeline 继续走 4.8 的 canonical intake 与各自发布路径。

### 10.5 数据落盘位置

| 内容 | 存储位置 |
| --- | --- |
| 会话/产物元数据（meta + artifacts + status） | PostgreSQL（DB-only；`pgdata` volume） |
| 角色/场景/参考图 | `data/code/result/image/<sid>/Assets/…`、`Scenes/…` |
| 视频片段与成片 | `data/code/result/video/<sid>/…` 与 `output/…` |
| 一次性 Pipeline 任务 | PostgreSQL 元数据 + `data/code/result/task/<task_id>/` 产物 |

### 10.5 观测、缓存与上下文预算

- **调用观测**：`core/observability.py` 记录 LLM/VLM/生图/视频调用的 stage、template、model、耗时、重试、`cache_hit` 与 `input_chars`；JSONL 每进程每日文件、单行 ≤4KB，不记录 prompt 正文/URL/密钥。汇总见 `tools/observability_report.py`。
- **grounding 缓存**：会话隔离 LRU，键含实际图片字节 sha256/模型/策略版本；空/失败只当次执行负缓存；会话删除清桶。
- **上下文预算（D4 测量）**：模型上下文约 128k tokens；`input_chars` 不是 token，80,000 字符只是经验告警（非安全线），hard 默认关闭；单请求/执行总量阈值见 `.env.example` 的 `VC_OBSERVABILITY_*`。
- **D3 分集/并行**：存在集级标题时以规则集合为准；没有集级候选才用模型裁决，部分 LLM 集号不会改变规则集合；台词/情节两条评估在 `enable_concurrency=true` 时并行，返回顺序固定，成功路径调用数不变、并行失败可能多一次。
- **模板索引**：见 §10.6；无引用模板只标记、不直接删除。

### 10.6 提示词模板索引（D5）

- 范围：`backend/prompts/` 下的模板族与调用入口；本索引只记录，**无引用不等于可删除**。
- 加载规则：`load_prompt(category, name, lang)` 依次尝试 `{name}_{lang}.txt` → `{name}_zh.txt` → `{name}.txt`；`load_prompt_with_fallback` 先首选语言、再回退 zh。
- 维护：新增/删除模板必须同步本索引与 `test_prompt_call_sites_contract.py`；直接调用点新增时必须提供全部占位符；语言回退只说明“可加载”，不代表内容已本地化。

**18 个直接调用点（与 `test_prompt_call_sites_contract.py` 对齐）**

| # | 模板路径 | 阶段 | 语言 | 输入占位符 | 输出/用途 | 调用入口 |
|---|---|---|---|---|---|---|
| 1 | `character/character_zh.txt` | character_design | zh | `name,desc,style` | 人物四视图参考图提示词 | `CharacterDesignerAgent._char_prompt`（human） |
| 2 | `character/asset_zh.txt` | character_design | zh | `name,desc,style,kind_label,kind_focus,view_requirement` | 非人物资产多视角提示词 | `_char_prompt`（非 human） |
| 3 | `setting/setting_zh.txt` | character_design | zh | `name,desc,style` | 场景全景提示词 | `_setting_prompt`（place） |
| 4 | `character/asset_zh.txt` | character_design | zh | 同 #2 | 建筑资产多视角提示词 | `_setting_prompt`（building） |
| 5 | `character/eval_character_zh.txt` | character_design | zh | `character_description` | 人物图评估 | `_eval_prompt_for`（human） |
| 6 | `character/eval_asset_zh.txt` | character_design | zh | `character_description,kind_label,kind_focus,view_requirement,view_failure` | 非人物资产评估 | `_eval_prompt_for`（非 human） |
| 7 | `setting/eval_setting_zh.txt` | character_design | zh | `setting_description` | 场景图评估 | `_eval_prompt_for`（settings） |
| 8 | `character/eval_select_best_zh.txt` | character_design | zh | `num_images,character_name,character_description,species,images_list` | 人物多版本选优 | `_select_best_with_vlm`（characters） |
| 9 | `setting/eval_select_best_zh.txt` | character_design | zh | `num_images,setting_name,setting_description,images_list` | 场景多版本选优 | `_select_best_with_vlm`（settings） |
| 10 | `doctor/diagnose_zh.txt` | 各生成阶段（失败诊断） | zh | `error,stage,model,original_prompt,context,reason_types,rewritable_reason_types,tools,validation_error` | 生图/视频失败原因诊断 | `DoctorAgent.diagnose_error` |
| 11 | `doctor/rewrite_prompt_zh.txt` | 各生成阶段（失败重写） | zh | `original_prompt,reason,reason_type,stage,context,validation_error` | 诊断后的提示词重写 | `DoctorAgent.rewrite_prompt` |
| 12 | `prompt_rewrite/rewrite_zh.txt` | prompt_rewrite | zh | `input_mode,duration,segment_id,shot_content,authoritative_section,current_section,grounding_section,user_section,continuity_section` | H3 分镜改写请求 | `PromptRewriteAgent._build_request_text` |
| 13 | `prompt_rewrite/system_zh.txt` | prompt_rewrite | zh | 无 | 改写系统规则（校验约束） | `PromptRewriteAgent._rewrite_segments` 读取 |
| 14 | `reference/eval_select_best_zh.txt` | reference_generation | zh | `num_images,num_images_minus_1,plot,visual_prompt,character_description,setting_description,images_list` | 参考图多版本选优 | `ReferenceGeneratorAgent._select_best_with_vlm` |
| 15 | `reference/eval_first_frame_zh.txt` | reference_generation | zh | `plot,visual_prompt,character_description,setting_description` | 首帧图评估 | `_evaluate_with_vlm` |
| 16 | `reference/first_frame_zh.txt` | reference_generation | zh | `plot,visual_prompt,character_description,setting_description,original_text` | 中文首帧生成 | `process`/`regen_run`/`segment_run` |
| 17 | `reference/first_frame_en.txt` | reference_generation | en | 同 #16 | 英文首帧生成（与中文同结构） | 同上（`is_zh=false`） |
| 18 | `prompt_rewrite/judge_zh.txt` | prompt_rewrite | zh | `input_mode,duration,shot_content,authoritative_section,grounding_section,continuity_section,draft_prompt` | 可选质量评审（软门槛，默认关闭；JSON 评分与问题清单） | `PromptRewriteAgent._run_judge` |

**其余模板族**

| 模板族 | 语言 | 阶段/用途 | 入口 | 备注 |
|---|---|---|---|---|
| `script/*`（38） | zh/en 可用时回退 zh | 剧本生成、导入、修订、质检、续写、分类、评估、提取 | `ScriptWriterAgent._get_script_prompt`（load_prompt_with_fallback） | 含 `generate/eval/revise/review/meta/import/act_extract/smart_continue` 等；调用点不在直接 `load_prompt` AST 名单内 |
| `storyboard/*`（3） | zh | storyboard | `StoryboardAgent` | 分镜规划/连续性 |
| `pipelines/*`（2） | en/zh | 一次性 standard pipeline | `pipelines/standard.py` 的 `load_prompt("pipelines",...)` | 图片提示词/旁白生成 |
| `style/*`（8） | 无后缀 | 各生成阶段风格前缀 | `AgentInterface._get_style_prompt`（直接读文件） | 不走 `load_prompt`；无 `_zh/_en` |
| `video/enhance.txt` | 无后缀 | 未见调用 | — | **未引用**；保留观察项，不因无引用直接删除 |

### 10.7 与 Pipeline / 沙盒的关系

- **主流程**（本文档）：6 个必选阶段 + 每阶段停点确认（启用 `h3_rewrite` 时插入提示词改写，共 7 阶段），适合完整叙事视频；
- **一次性 Pipeline**（文艺短视频 / 动作迁移 / 数字人口播）：单任务直出，无阶段停点，读取各自页面的模型选择；
- **临时工作台（沙盒）**：单独调用 LLM/VLM/文生图/图生图/视频生成，用于测试模型连通性与快速试验，不产生会话。

三者共用同一套模型体系（内置 + 自定义）与注册表路由。

---

## 11. 接口速查

| 操作 | 接口 |
| --- | --- |
| 创建项目 | `POST /api/project/start` |
| 执行阶段（SSE） | `POST /api/project/{sid}/execute/{stage}` |
| 确认进入下一阶段 | `POST /api/project/{sid}/continue` |
| 介入/部分重做（SSE） | `POST /api/project/{sid}/intervene` |
| 查询状态 / 产物 | `GET /api/project/{sid}/status`、`GET /api/project/{sid}/artifact/{stage}` |
| 修改产物 | `PATCH /api/project/{sid}/artifact/{stage}` |
| 资源池/调度诊断 | `GET /api/video/profiles`、`GET /api/video/resources/summary`、`GET /api/video/resources/diagnostics` |
| 池保存/重载 | `PUT /api/video/profiles`、`POST /api/video/profiles/reload` |
| 上传图片 | `POST /api/project/{sid}/artifact/{stage}/upload_image` |
| 会话级模型/画幅调整 | `PATCH /api/project/{sid}/models` |
| 停止 | `POST /api/project/{sid}/stop` |
| 模型列表 / 连通测试 | `GET /api/models`、`POST /api/models/test` |

阶段 ID：`script_generation` → `character_design` → `storyboard` → `reference_generation` → `video_generation` → `post_production`。

---

## 12. 常见失败与兜底

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 第 2/4 阶段生成立即失败，返回 409 | 图像模型未注册 / 自定义供应商缺失或不完整 / 内置缺 API Key | 弹窗引导：上传图片完成条目，或在设置页修复/更换模型后重试 |
| 条目 `status=failed` 且带 `error_type=model_unavailable` | 生成过程中模型级错误（鉴权失效、服务不可达等） | 检查供应商 Base URL / Key；修复后对条目点重试 |
| 条目 `status=failed`（无 error_type） | 内容类失败（提示词被拒、内容审核等） | 修改提示词或直接上传自有图片 |
| 批量生成打满本地服务 | 并发过高 | 将模型 `concurrency` 设小（缺省 1），或会话关闭并发 |
| 视频任务长时间不返回 | 本地模型排队/算力不足 | 自定义视频适配有轮询上限，超时会失败并尽力取消；调低分辨率/时长后重试 |
| SSE 断开 | 网络中断 | 后端任务仍在执行，用 `/status` 轮询恢复进度 |