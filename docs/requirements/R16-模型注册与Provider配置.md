# R16 模型注册与 Provider 配置

| 项 | 内容 |
|---|---|
| 需求编号 | R16 |
| 所属域 | 平台能力 / 模型 |
| 投产优先级 | P0（阻断放行） |
| 当前状态 | 代码已实现；能力/协议/测试有专项测试；真实连通性探测未闭环 |
| 代码落点 | `backend/models/config_model.py`、`backend/models/custom_video.py`、`backend/api/routers/{models,configuration}.py`、`frontend/app/settings/page.tsx`、`frontend/lib/modelRegistry.ts` |
| 关联文档 | repowiki《模型能力注册与自定义 Provider 协议》《配置、构建、部署与运维》；`openspec/changes/provider-live-reachability-check/` |
| 最后更新 | 2026-11-30 |

## 1. 背景与目标

平台需要同时对接 DashScope、OpenAI、Gemini、DeepSeek、火山方舟、Kling 以及自建 vLLM-Omni/SGLang。模型名称、协议、能力、参数范围各不相同。本需求提供统一注册与配置：

- 内置模型与自定义模型合并为一个注册表。
- 能力标签驱动前端筛选与后端校验。
- 设置页可视化配置密钥、地址、默认模型、生成参数。
- 显式“模型测试”可发一次真实请求验证连通与鉴权。

## 2. 范围

### 2.1 包含

- 内置模型清单与能力标签（LLM/VLM/文生图/图生图/视频/TTS/动作迁移）。
- 自定义模型：provider、model、types/abilities、concurrency、capabilities。
- 视频能力：`first_frame_i2v`、`start_end_frame_i2v`、`reference_to_video`、`audio_reference`、`video_reference`。
- 协议适配：OpenAI 兼容、vllm-omni、sglang。
- 配置读取/保存：`GET/PUT /api/config`，密钥脱敏。
- 可用性查询与模型测试：`/api/models`、`/api/models/availability`、`/api/models/test`。
- 环境变量覆盖 `VC_*` 与设置页写回规则。

### 2.2 不包含

- 模型训练/微调。
- 网关级负载均衡（由 R10 资源池负责）。
- 真实连通性定时巡检（活跃变更 `provider-live-reachability-check`）。

## 3. 用户角色与场景

| 角色 | 场景 | 期望结果 |
|---|---|---|
| 管理员 | 填入 ARK 密钥并保存 | 保存成功，密钥回显脱敏，重启后仍生效 |
| 管理员 | 新增自建 vLLM-Omni 视频模型 | 能选到首帧/参考图能力，参数范围正确 |
| 普通用户 | 打开设置页 | 只读，不能改密钥与模型 |
| 运维 | 模型显示可用但实际连不上 | 能通过“测试”看到具体错误，而不是阶段失败才发现 |

## 4. 功能需求

| 编号 | 需求 | 说明与业务规则 |
|---|---|---|
| FR-16-01 | 注册表 | 内置 + 自定义合并；ID 唯一；重复/非法 ID 拒绝 |
| FR-16-02 | 能力推导 | 自定义模型未声明能力时按类型推导；非法 `tasks` 视为配置错误 |
| FR-16-03 | 归属解析 | 根据模型 ID 解析 provider、协议、base_url、密钥；缺失即不可用 |
| FR-16-04 | 可用性 | `/api/models/availability` 返回可用性与原因码（配置级） |
| FR-16-05 | 测试 | `/api/models/test` 发一次真实请求；仅管理员；结果含错误分类 |
| FR-16-06 | 协议 | OpenAI 兼容 `chat/completions`、`images/generations`、`images/edits`、Videos 异步任务 |
| FR-16-07 | 视频参数 | `duration`、`fps`、`short_edge`、`ratios`、`resolutions` 能力声明驱动夹取与前端过滤 |
| FR-16-08 | 配置保存 | 页面保存写回 `config.yaml`；被 env 覆盖的字段不写回 |
| FR-16-09 | 密钥安全 | 响应脱敏；日志不打印密钥；非管理员不可读敏感字段 |
| FR-16-10 | 默认模型 | 主流程默认模型供新项目读取；后端不替用户兜底选模型 |
| FR-16-11 | 连通性 | 明确区分“配置就绪”与“服务可达”，避免误导 |

## 5. 关键规则与边界

- **可用性语义**：`available=true` 只代表配置就绪（已注册、协议/地址合法、密钥存在），不代表服务真实可达。
- **管理员边界**：模型测试与配置写入必须管理员；普通用户只读，避免越权消耗额度。
- **env 优先**：被 `VC_*` 覆盖的字段以环境变量为准，页面保存不覆盖它，避免“改了不生效”。
- **协议回退**：vllm-omni 字段形态失败可回退旧形态；但含图请求不得退化为无图生成。
- **密钥来源**：支持配置文件与 env；生产建议密钥走 env/密钥管理，不落镜像。
- **能力即契约**：前端只展示声明了对应能力的模型；未声明不等于支持。

## 6. 现有实现落点

| 层 | 位置 | 职责 |
|---|---|---|
| 注册表 | `backend/models/config_model.py` | 内置模型、能力、类型、默认值 |
| 自定义模型 | `backend/models/custom_video.py`、`custom_image.py` | 元数据、能力推导、协议适配 |
| 可用性 | `backend/api/routers/models.py` | availability、test |
| 配置 API | `backend/api/routers/configuration.py` | `GET/PUT /api/config` |
| 配置层 | `backend/config.py` | 默认值、文件、`VC_*` 覆盖、保存剥离 |
| 前端 | `frontend/app/settings/page.tsx`、`lib/modelRegistry.ts` | 设置页、模型分组、能力缓存 |
| 前端 | `frontend/components/ProviderSelect.tsx`、`ModelFallbackDialog.tsx` | 选择器与不可用兜底 |

## 7. 非功能要求

| 维度 | 要求 |
|---|---|
| 安全 | 密钥脱敏、管理员校验、日志不泄露 |
| 一致性 | 前端能力缓存与后端注册表同源；保存后新项目立即生效 |
| 可用性 | 配置错误给出字段级原因；不因单个模型错误导致全表不可用 |
| 性能 | 模型列表与可用性查询不触发真实模型调用 |

## 8. 投产验收标准

- [ ] 内置模型：LLM/VLM/图像/视频各选 1 个，能在阶段中被选中并执行。
- [ ] 自定义模型：新增一个 vllm-omni 视频模型，声明 `tasks/duration/ratios`，前端只展示对应能力。
- [ ] 能力非法：`tasks` 全为非法值时拒绝并给出 `tasks_invalid`，不降级为“未声明”。
- [ ] 配置保存：改默认模型 → 新建项目读取新值；重启后仍生效。
- [ ] env 覆盖：设置 `VC_MODEL_LLM` 后页面保存不覆盖该字段，实际仍用 env 值。
- [ ] 密钥：接口返回脱敏；日志检索不到完整密钥。
- [ ] 权限：普通用户保存配置/测试模型返回 403。
- [ ] 连通性：密钥错误时测试返回鉴权失败；地址错误返回连接失败；分类可区分。
- [ ] 前端兜底：模型不可用时弹窗可换模型/重试/上传，不出现白屏。

后端验证在既有容器内执行：`tests/test_custom_image_capabilities.py`、`tests/test_custom_image_contract.py`、`tests/test_custom_image_e2e.py`、`tests/test_video_model_test_mode.py`、`tests/test_video_dispatch_custom_transport.py`。

## 9. 依赖、风险与投产前待办

| 类型 | 内容 | 处置 |
|---|---|---|
| 依赖 | 外部模型服务、R10 派发、R20 配置部署 | 生产联调 |
| 风险 | 配置可用但服务不可达，用户到阶段才失败 | 由 `provider-live-reachability-check` 补真实探活；上线前逐模型测试 |
| 风险 | 不同供应商限流/并发不同 | 按模型配置 `concurrency` 并压测 |
| 风险 | 密钥进入镜像或日志 | 部署审查；密钥只走 env/密钥管理 |
| 待办 | 真实 SDK/模型额度 | 部署方提供；逐模型留测试记录 |

## 10. 关联文档

- `.qoder/repowiki/zh/content/模型能力注册与自定义 Provider 协议.md`
- `.qoder/repowiki/zh/content/配置、构建、部署与运维.md`
- `openspec/changes/provider-live-reachability-check/proposal.md`
