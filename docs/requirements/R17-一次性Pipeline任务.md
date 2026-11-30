# R17 一次性 Pipeline 任务

| 项 | 内容 |
|---|---|
| 需求编号 | R17 |
| 所属域 | 轻量任务 |
| 投产优先级 | P1（核心路径需通过，允许带已知限制） |
| 当前状态 | 三条管线已实现；任务中心与 SSE 有测试；真实模型与模板待验收 |
| 代码落点 | `backend/pipelines/{runner,standard,action_transfer,digital_human,tts,events,storage}.py`、`backend/api/routers/pipelines.py`、`frontend/components/pipelines/PipelinePage.tsx` |
| 关联文档 | repowiki《Pipeline、Sandbox 与 SSE 事件流》《OpenClaw Skill 与多端集成》；`docs/WORKFLOW.md` §10.7 |
| 最后更新 | 2026-11-30 |

## 1. 背景与目标

除六阶段主流程外，用户还需要“一次性任务”：给定文案/素材，直接产出短视频，不进入会话、不产生阶段停点。本需求提供三类管线与统一任务中心：

- **文艺短视频（standard）**：文案 → 分句配图/语音 → 模板 → 合成。
- **动作迁移（action_transfer）**：参考图 + 动作视频 + 提示词 → 迁移视频。
- **数字人口播（digital_human）**：人物图 + 口播文案 → 分句语音 + 数字人片段 → 替换音轨。

目标：任务可创建、可追踪、可取消/删除、失败可诊断，产物按归属保存。

## 2. 范围

### 2.1 包含

- 三条管线及其参数校验、输入物化、执行、产物登记。
- `quick_create` 作为 `standard` 的兼容别名。
- 任务列表、详情、删除、SSE 事件流。
- 模板列表与预览（standard）。
- 任务中心 UI 与 Pipeline 入口开关。
- 任务归属、运行中删除保护。

### 2.2 不包含

- 六阶段会话（R12）。
- 任意模型直调（R18 Sandbox）。
- 视频资源池的内部调度（R10，但任务可走受管提交）。

## 3. 用户角色与场景

| 角色 | 场景 | 期望结果 |
|---|---|---|
| 运营 | 输入 300 字文案，选模板生成解说视频 | 得到配图/配音/成片，进度可看 |
| 运营 | 上传人物图与口播稿 | 多段数字人视频衔接自然，音轨为生成语音 |
| 创作者 | 参考图 + 动作视频做迁移 | 输出动作迁移视频，失败有原因 |
| 管理员 | 查看历史任务 | 只看本人任务；可删除失败任务 |

## 4. 功能需求

| 编号 | 需求 | 说明与业务规则 |
|---|---|---|
| FR-17-01 | 创建 | `POST /api/pipelines/{pipeline}/tasks`，`pipeline` 取 `standard`、`action_transfer` 或 `digital_human`；参数缺失/非法即拒绝 |
| FR-17-02 | 输入物化 | 上传媒体与文本按归属物化；任务 input 保持 canonical，运行时用副本 |
| FR-17-03 | 异步执行 | 创建后立即返回 task_id，后台 runner 执行并更新 running/completed/failed |
| FR-17-04 | 事件 | `/api/tasks/{id}/events` 推送进度与产物；断线可轮询详情 |
| FR-17-05 | 任务列表 | `/api/tasks` 按 owner 返回；分页/排序稳定 |
| FR-17-06 | 删除 | `DELETE /api/tasks/{id}` 仅本人；运行中删除有保护或先取消 |
| FR-17-07 | 模板 | standard 模板列表与 HTML 预览可访问；未知模板拒绝 |
| FR-17-08 | 数字人 | 分句 TTS；多片段以上一段尾帧衔接；最终替换音轨 |
| FR-17-09 | 动作迁移 | 校验参考图/动作视频/提示词；使用声明动作迁移能力的模型 |
| FR-17-10 | 失败诊断 | 失败任务保存错误摘要与堆栈；受管错误码透传 |
| FR-17-11 | 入口开关 | Pipeline 入口可按配置显示/隐藏，不影响 API 可用性 |

## 5. 关键规则与边界

- **任务是独立域**：Pipeline 不写 `sessions` 表，不使用六阶段状态机。
- **单进程事件总线**：SSE 依赖进程内总线，多 worker 会丢事件。
- **队列容量有限**：事件/任务队列有上限，超出需明确拒绝而不是静默丢弃。
- **数字人音轨**：最终视频用 TTS 音轨替换原音轨；片段衔接依赖尾帧，失败需可重试。
- **模板依赖**：standard 的 HTML 模板与预览路径固定，缺失模板应报错。
- **受管视频**：任务内视频可走 R10 受管提交；错误码需透传，不吞成泛化失败。

## 6. 现有实现落点

| 层 | 位置 | 职责 |
|---|---|---|
| 注册 | `backend/pipelines/runner.py` | `PIPELINE_REGISTRY`、异步执行、完成/失败 |
| 标准 | `backend/pipelines/standard.py` | 文案切分、配图/语音、模板、合成 |
| 动作迁移 | `backend/pipelines/action_transfer.py` | 参考图 + 动作视频调用 |
| 数字人 | `backend/pipelines/digital_human.py` | 分句、TTS、片段衔接、音轨替换 |
| 事件 | `backend/pipelines/events.py` | 进程内事件总线 |
| API | `backend/api/routers/pipelines.py` | 创建、列表、详情、删除、事件、模板 |
| 前端 | `frontend/app/pipelines/*`、`components/pipelines/PipelinePage.tsx` | 三个管线页面与任务中心 |

## 7. 非功能要求

| 维度 | 要求 |
|---|---|
| 可靠性 | 任务失败不污染其他任务；进程重启后状态可解释 |
| 性能 | 长任务不阻塞 API；事件推送有节流 |
| 安全 | 输入媒体按归属物化；任务读写按 owner |
| 可观测 | 任务日志含 task_id、pipeline、阶段、错误码 |

## 8. 投产验收标准

- [ ] standard：文案生成图文/动态视频两条路径各一次，成片可播放。
- [ ] action_transfer：上传参考图与动作视频，成功生成；缺参数被拒绝。
- [ ] digital_human：多段口播生成，片段尾帧衔接，最终音轨为 TTS。
- [ ] 任务中心：列表、详情、删除、失败原因均正确；刷新后状态不丢。
- [ ] SSE：执行中断线重连可补齐进度；完成后事件不再堆积。
- [ ] 归属：B 用户看不到/删不掉 A 的任务。
- [ ] 运行中删除：按约定拒绝或先取消，不能留下悬挂任务。
- [ ] 模板：合法模板预览 200；未知模板 404/400。
- [ ] 受管视频：Pipeline 内视频走受管提交，失败错误码透传。

后端验证在既有容器内执行：`tests/test_core_pipeline_sandbox.py`、`tests/test_pipeline_dispatch.py`、`tests/test_video_pipeline_managed.py`、`tests/test_user_space.py`（任务归属断言）。

## 9. 依赖、风险与投产前待办

| 类型 | 内容 | 处置 |
|---|---|---|
| 依赖 | R16 模型、R10 资源池、R15 媒体、R14 归属 | 联调 |
| 风险 | 任务重启后 active 状态仅在内存 | 明确“重启后失败/可重试”语义；必要时补持久化 |
| 风险 | TTS/模板/ffmpeg 依赖缺失 | 在既有镜像内逐项自检 |
| 风险 | 长文案/多段数字人成本与时长 | 设上限并在 UI 提示 |
| 待办 | 真实模板与供应商音色验收 | 用生产模板与额度跑三条管线 |

## 10. 关联文档

- `.qoder/repowiki/zh/content/Pipeline、Sandbox 与 SSE 事件流.md`
- `.qoder/repowiki/zh/content/OpenClaw Skill 与多端集成.md`
- `docs/WORKFLOW.md` §10.7
