# VideoClaw 提交区间代码评审报告（第七轮）

- **评审日期**：2026-11-26。
- **显式范围**：`7e1c7498bda9a05b0a136bcfb3fa67f95d10d3b6^..d65d0eb03e50055ba0e6d99bd3db554850ef73e2`，包含用户指定的起始提交 `7e1c749`；其父提交 `123f62a` 是第六轮报告的终点。
- **规模**：141 个提交；区间净差异为 352 个文件，+83865/−9089。审查基线固定为 `d65d0eb`，不是仅审最后一笔提交。
- **重点**：[视频生成自动调度与实例池方案-2026-11-19.md](file:///home/wmd/projects/VideoClaw/docs/designs/视频生成自动调度与实例池方案-2026-11-19.md)、[Handoff 7：视频资源池调度 M3 验收记录](file:///home/wmd/projects/VideoClaw/docs/handoffs/Handoff%207：视频资源池调度%20M3%20验收记录.md)，以及实现提交 `4b79cfb`、归档记录提交 `9961439` 和前后相关接线。
- **方法**：一次 CodeReview 子代理覆盖完整性、正确性和影响面，结合 Git 差异、历史、blame、HEAD 源码、调用链和测试断言；主线程另行回源抽查 V01/V04/V05/V11/V14/V17/V18/V19 等具体证据。资源池主题深审，其他主题定向抽样；不声称逐行审完全部 352 个文件或每个提交。
- **证据边界**：本次为静态审查，未执行测试、构建、浏览器、迁移、探活、模型请求或容器操作。历史 PASS、工件勾选和提交说明中的实测记录均标为历史证据，不冒充本次验证。下文运行行为为源码可推导场景，尚未在部署环境复现。
- **修改范围**：仅新增本报告；未修改业务代码、测试、原方案、Handoff、OpenSpec、配置、部署或 `docs/INDEX.md`，未提交 Git。开始审查时工作区干净。
- **编号**：本轮代码问题 V01—V19，规格/文档冲突 D01；旧项明确标注“第六轮”，不重复计入本轮问题数。P1 为核心可用性、资源安全或持久性问题，上线前须修；P2 为限定场景功能或契约一致性问题。

## 修复更新

2026-11-30 R5—R9 修复成立；第十次外部复审及其 R10b—R10e 补审新增的 4 项 P1、14 项 P2 也已完成本地修复：最终 verbose 全量 **1372 passed**、release 定向 **15 passed**，前端 Node **9 passed**、静态检查/构建自描述日志及 standalone Browser 取证通过，当前恢复至 **25/27、待用户审核**。R5 的 14/296/1329 仍缺原始日志，不作独立复跑证据；不自行宣布 V01—V19/D01 全部关闭，也不同步生产。详见 [change 验证记录](../../openspec/changes/video-dispatch-review-hardening/VERIFICATION.md)。

| 问题 | 修正组 | 隔离实施状态 |
|---|---|---|
| V01 / V02 / V19 | M1 | 本地修复完成，待审核：可信 owner/source/canonical、manual grant、clip_map；受管 t2va 真实配置→bridge→Fake POST 已通过 |
| V03—V08 | M2 | 本地修复完成，待审核：原子停止、排空证明、disabled 收尾、跨 boot 持久待办恢复、原 endpoint/配置保护；N1 legacy job 收口与 N3 原子媒体写入已补 |
| V09—V12 | M3 | 本地修复完成，待审核：最终新观测及原子 epoch、vLLM sync 指标、服务端资格证据、真实 job_id；资格检查按 instance_id 键控，仅同实例互斥；probe/check 共享观测代际，旧结果不覆盖新缓存 |
| V13—V18 | M4 | 本地修复完成，待审核：冻结契约、最终 HTTP 参数、多值缺省拒绝、首尾帧、公平轮转、维护/下线、429、fallback；N4 严格整数、零 ready 优先级、sandbox issues/异常透传、显式 18 位上限与 `/api/project/start` 预检已补 |
| D01 | M5 | 本地修复完成，待审核：异步 202/幂等/owner/恢复；受管无参考 t2va 按方案 A 闭环；N2 补偿异常重试、调用前 CAS intent/次数、history 列表/详情统一过滤、用户 DELETE job→record 守卫及最终 CAS record 校验已补；DELETE/入队串行化、needs_review 管理员出口、attempt 级对象隔离、abandoning fencing、终态 task 解析与轮询单飞/工具隔离已闭环 |

上述状态仅适用于隔离实现和本轮本地测试，不是生产上线放行。当前为待用户审核，不自行宣布全部关闭；生产源码同步、006/007 DDL、restart、真实实例资格/sync 覆盖/取消排空均未执行；代码已提交隔离分支 `fix/video-dispatch-review-hardening`（`6c05a8b`），尚未合并 `main`、未归档。第六轮问题在本区间内已有的源码修复另列第五节；“本地修复完成”不等于真机验收通过。

### 第六次外部复审新增阻断项（R6 已本地修复）

| 编号 | 级别 | 结论 |
|---|---|---|
| R6-P1 | P1 | 已修：统一进程 boot_id，cleanup 依据持久 publication_intent 推迟在途 prepared；并发/崩溃反例通过 |
| R6-P2 | P1 | 已修：DELETE 首次查询前获取入队 advisory lock；确定性交错通过 |
| R6-P3 | P1 | 已修：管理员 list/retry/abandon、审计与清理完成后解除保护；重试不重发/放弃/越权反例通过 |
| R6-P4 | P1 | 已修：三处改分块 SHA-256，删除 file_digest API 的反例通过；未冒充 Python 3.9 实跑 |
| R6-P5 | P2 | 已修：18 位显式上限，关闭解释器转换上限仍拒绝 |
| R6-P6 | P2 | 已修：start 创建 session 前共享预检，19/5000 位真实 HTTP 均返回 400 |

R5 两项本身成立；R6 六项本地修复与回归通过，原始日志见 `tmp_verify/r6_*.log`。整体仍待用户审核，生产/真机验收保持阻断。

### 第七次外部复审新增阻断项（R7 已本地修复）

| 编号 | 级别 | 结论 |
|---|---|---|
| R7-P0 | P0 | 已修：007 增加 object_operations.attempt_id，retry/abandon/cleanup 按 attempt 或 receipt IDs 精确隔离；同 execution 兄弟 prepared/retained 不受影响 |
| R7-P1 | P1 | 已修：持久 abandoning + fencing token，retry/postprocess/publisher CAS 默认拒绝，破坏性操作前复核；并发反例通过 |
| R7-P1 | P1 | 已修：ProjectStartRequest mode=before 严格整数，24.0/True 真实 HTTP 均 400 且不创建 session |
| R7-P2 | P2 | 已修：当前 postprocess_boot_id 同步刷新本地 attempt；跨 boot 发布 operation.boot_id/attempt_id 断言通过 |
| R7-P2 | P2 | 已修：仅全部错误均为视频整数时才映射 400，混合 validation 保留完整 422 |

R7 原始日志见 `tmp_verify/r7_*.log`；007 只在隔离测试库执行，生产 DDL 未执行。

### 第八次外部复审追加项（R8 已本地修复）

| 编号 | 级别 | 结论 |
|---|---|---|
| R8-P1 | P2 | 已修：sandbox task 深链成功/失败/取消终态均复位 loading、清 activeVideoJob；成功详情失败也结束终态。三态 Browser 截图与按钮断言通过 |
| R8-P2 | P2 | 已修：ProbeService.check 按 instance_id 键控，仅同实例拒绝，不同实例可并发；finally 释放与两项并发反例通过 |

R8 原始日志见 `tmp_verify/r8_*.log`；取消场景最终复跑失败 HTTP=0、控制台错误=0。

### 第九次外部复审追加项（R9 已本地修复）

| 编号 | 级别 | 结论 |
|---|---|---|
| R9-P1 | P1 | 已修：视频轮询仅 activeTool=video 运行，切离取消，终态不污染其他工具 |
| R9-P2 | P1 | 已修：详情业务失败、网络异常、非 JSON 均统一终态清理 |
| R9-P3 | P1 | 已修：owner 校验 task 解析支持 job_id/record_id，终态刷新恢复成功/失败/取消 |
| R9-P4 | P2 | 已修：poll 单飞+请求序号，终态停轮询；Node 2/2，Browser 最大并发1 |
| R9-P5 | P2 | 已修：probe/check 实例观测代际 fencing，旧 probe 不覆盖新 check |
| R9-P6 | P2 | 已修：review CAS 检查返回值，取消竞争显式补偿 discarded，不误报 needs_review |

R9 原始日志见 `tmp_verify/r9_*.log`；预览媒体 404 为 Fake API 未提供 `/code` 媒体体，不是产品逻辑回归。

### 第十次外部复审追加项（R10 已本地修复）

| 编号 | 级别 | 结论 |
|---|---|---|
| R10-P1 补偿后续 CAS | P1 | 已修：预算耗尽、重试写回、失败耗尽和最终 discarded CAS 全部检查返回值；冲突重读 attempt/job 后退出，不误报 needs_review/failed、不删除下载输出或排队 cleanup。4 个参数化反例通过 |
| R10-P2 迟到取消响应 | P1 | 已修：cancelVideoJob 同时校验 activeTool、job_id、取消代次；同源 Browser 验证迟到成功/失败不污染 LLM、不覆盖新作业 B |
| R10-P3 history-first 深链 | P1 | 已修：深链 effect 不再依赖 history，使用 historyRef；loaded ref 仅在输入/终态成功应用后写入。Browser history 约 327ms、task 约 1521ms，仍恢复输入与作业卡片 |
| R10-P2 3.3a 释放边界 | P2 | 已修：语义合并主工作区 `9523c10` 并加强预期状态必传、submitting/unknown 显式确认、slot→job→attempt 锁序与条件更新 rowcount；runbook SQL 明确为手工运维脚本 |
| R10b-P1 无 attempt UI 释放 | P1 | 已修：UI 仅绑定 attempt 时发送预期状态/force，服务端仅绑定 attempt 时比较；无 attempt 隔离槽在设置页成功释放，审计请求体两个预期字段均为 null、force=false |
| R10b-P2 runbook 口径 | P2 | 已修：测试改名 runbook SQL，文档注明非应用执行路径；增加无 attempt slot-only 分支与测试，锁序/校验一致；release 定向日志与前端 Node 日志落盘 |
| R10c-P2 Fake/runbook/证据 | P2 | 已修：Fake release 按真实 repo 顺序/错误码补齐；unknown 示例 force=true、补 prepared 示例与 null 语义；绑定槽 NULL attempt、无 attempt stale attempt、remote expected 缺失/错误反例通过；verbose 全量（命令/HEAD/node id）及前端四类原始日志落盘 |
| R10d-P2 Fake/runbook/证据 | P2 | 已修：Fake 先 required state 后 attempt mismatch，409 body 含 code/reason，日志含 remote/reason；补 release-safe 模拟；runbook 明确 remote id 匹配后仍需 force；最终 Fake 重跑 UI/四个冲突/批量/诊断；前端四类日志含完整路径/HEAD/日期/exit |
| R10e-P2 release-safe/standalone/顺序 | P2 | 已修：Fake 打印 release-safe 请求与 released/skipped，final diagnostics 与隔离槽 2 截图齐备；真实 standalone server.js 复跑；runbook 明确 manual_confirmation 先于 remote_unconfirmed |

R10 原始日志见 `tmp_verify/r10_*.log`、`tmp_verify/r10b_*.log`、`tmp_verify/r10c_*.log`、`tmp_verify/r10d_*.log`；最终 standalone Browser 截图 `r10_deeplink_history_first.png`、`r10_cancel_tool_success.png`、`r10_cancel_tool_failure.png`、`r10_cancel_new_job.png`、`r10e_settings_before.png`、`r10e_settings_release.png`、`r10e_settings_after_safe.png`。首次预览构建/默认终态导致的失败已重建或延长 Fake 时序后复跑，最终只采用复跑证据。

## 一、结论与风险总表

**不建议将基线 `d65d0eb` 按“视频资源池自动调度已完整交付”验收上线。**

确认 19 项代码问题：12 项 P1、7 项 P2；另有 1 项 P2 规格/文档冲突。最主要的阻塞是生产受管入口、停止/排空和重启恢复闭环，以及 shared 探针与资格证据的可信性。

| 编号 | 级别 | 问题 | 归因提交 |
|---|---|---|---|
| V01 | P1 | 受管同步桥漏传物化身份，生产派发失败 | `4b79cfb` |
| V02 | P1 | 工作流 manual 受管生成未接调度授权 | `4b79cfb` 引入底层守卫后的接线遗漏 |
| V03 | P1 | 全局停止凭过期 prepared 状态释放已获发送权的槽 | `4b79cfb` |
| V04 | P1 | API failure 被当作取消排空确认，允许提前释放槽 | `4b79cfb` |
| V05 | P1 | env 关闭后不创建 runtime，在途恢复与收尾一起关闭 | `4b79cfb` |
| V06 | P1 | 仅有隔离在途时后台不核对，重启遗留不能自动收口 | `4b79cfb` |
| V07 | P1 | GPU 槽释放后的下载/发布没有重启恢复入口 | `4b79cfb` |
| V08 | P1 | 在途查询和下载使用当前配置，地址可以漂移 | `4b79cfb` |
| V09 | P1 | shared 提交前确认复用限频缓存，没有独立刷新 | `4b79cfb` |
| V10 | P1 | vLLM shared 探针仅扫描异步列表，遗漏外部 sync | `4b79cfb` |
| V11 | P1 | 资格检查按钮自报全部成功，后端直接认可 | `4b79cfb` |
| V12 | P2 | 真实资格诊断混淆 request_key 与实际 job_id | `4b79cfb` |
| V13 | P2 | 输出参数兼容性和原契约快照未形成派发约束 | `4b79cfb` |
| V14 | P2 | 首尾帧预检被折叠为首帧，执行契约失配 | `4b79cfb` |
| V15 | P2 | 公平游标每轮重建，缺少跨轮用户及用户内会话轮转 | `4b79cfb` |
| V16 | P2 | 单实例 drain 误用整池下线逻辑，失败其他实例可处理的队列 | `4b79cfb` |
| V17 | P2 | ACTION_RETRY 未导入，队列满的 429 预检被异常吞掉 | `4b79cfb` |
| V18 | P2 | fallback 按 ID 排序，忽略管理员配置列表顺序 | `4b79cfb` |
| V19 | P1 | manual 全量生成读取未绑定的 clip_map | `da258c8` |
| D01 | P2，规格 | sandbox 异步 job_id 方案与同步降级交付口径未统一 | `4b79cfb` 实现、`9961439` 归档记录 |

### 1.1 已核实、应保留的正确实现

- auto 已绕过具体模型选择和单模型线程池并发来源；执行容量按合格去重槽、批次策略快照、当前策略及全局策略计算。未发现“auto 仍被模型 concurrency=1 固定串行化”的问题。
- repository 的预留事务、唯一资源槽、token 和条件释放是有效基础，不应为修接线而移除。
- 底层缺 grant 拒绝受管直连的方向正确；V02 应修业务接线，不能删除守卫。
- `reset_stop_event` 确实对同一会话 Event 调 `.clear()`，但 HEAD 同时为每个 `_StageRun` 保留独立停止令牌；`stop_session` 设置这些令牌，执行检查持续读取。因此不单凭 `.clear()` 报告旧工作流复活。
- `_active_sessions`、停止事件、SSE 等仍是进程内状态，应用存在单进程检查；引入数据库槽位没有使系统获得多后端 worker 支持。

### 1.2 后续提交与资源池接线关系

- `4f609b6` 增加剧本锁和 cast 重解析，没有替换资源池预检及派发入口。
- `6b6cf7f` 修改评分关闭时的 VLM 必需性，没有改变视频资源池接线。
- `d65d0eb` 修改阶段动作、重生成及 H3 门控，未修复上述资源池问题；其下游失效处理有持久化空产物及执行收口，不能误报为简单 `pop` 后未持久化。
- `563b157` 实际未修改 `workflow.py` 或 `orchestrator.py`；该提交为 7 文件、+161/−65，涉及 `script_agent.py`、测试、文档和包括 `WorkflowPanel.tsx` 在内的前端文件。
- 以上仅核实接线关系，不等于已完成最新 H3/阶段动作的所有运行组合验收。

## 二、方案与实现对照矩阵

“已实现”表示静态接线或算法存在，不表示本次运行通过。“部分实现”也可能包含尚未完整核实的边界，不能据此推断另有未编号代码缺陷。

| 方案章节 | 状态 | HEAD 对照与边界 |
|---|---|---|
| §0—1：内部调度、默认 auto、单后端、共享尽力避忙 | 部分实现 | 基本方向成立；入口、探针和恢复缺口阻止完整保证。 |
| §2：设计时点源码与推理服务依据 | 历史依据 | 不等于 HEAD 验收记录；远端版本与实际服务语义未复验。 |
| §3.1：profile 即 pool，同模式固定生成契约 | 部分实现 | 配置结构存在；完整输出参数约束见 V13。 |
| §3.2：实例引用模型/provider，提交查询下载固定地址 | 与方案冲突 | 引用已接入，但 transport 每次解析当前模型配置，见 V08。 |
| §3.3：resource_key 单槽、别名及跨池互斥 | 部分实现 | 唯一资源键、事务预留和条件释放存在；运行竞态见 V03/V04。 |
| §4.1：默认 auto、显式 manual、auto 不消费具体模型 | 部分实现 | auto 主链成立；manual 受管接线见 V02，全量 manual 另受 V19 阻断。 |
| §4.1.1：显式偏好、推荐、fallback、不跨池 | 部分实现 | 固定池及执行来源已接入；fallback 配置顺序见 V18。 |
| §4.1.2：开启/就绪/可派发分离、零就绪先拒绝 | 部分实现 | 状态模型和预检存在；资格、首尾帧及满队列问题见 V11/V14/V17。 |
| §4.1.3：占位值、禁用草稿、启用前校验 | 已实现，静态 | 字段检查及草稿边界存在；未进行实际网络拒绝复验。 |
| §4.2：独立 YAML、env 来源、修订保存、空默认 | 部分实现 | 独立加载、摘要修订、原子保存存在；在途变更保护见 V08。 |
| §4.3：八实例四池教学样例 | 已实现，样例层 | 不代表八台真实实例部署、资格或容量验收。 |
| §5.1：可信身份、canonical 输入、批次快照 | 部分实现 | workflow auto 有相应字段；bridge 漏身份/输入见 V01，原契约快照见 V13。 |
| §5.2：用户间、用户内会话轮转 | 与方案冲突 | 只有单轮局部 owner 轮转；跨轮及会话轮转见 V15。 |
| §5.2.1：auto 动态容量，不按模型 concurrency | 已实现，算法层 | `_execution_limit`、执行级 active 计数和 grant gate 已接入；完整契约筛选另见 V13。 |
| §5.3：等待与生成超时分离、原子整批拒绝 | 部分实现 | 队列期限及 repository 整批容量约束存在；HTTP 满队列预检见 V17。 |
| §5.4：临时不可用等待、整池下线提前失败 | 部分实现 | 部分路径区分正确；实例 drain 失败整池队列见 V16，停止发送边界见 V03。 |
| §6.1：exclusive/shared 分档 | 部分实现 | 正常 exclusive 不被 unknown 阻塞，shared 有两次 idle；最终刷新见 V09。 |
| §6.2：vLLM sync 覆盖、SGLang diffusion 指标 | 与方案冲突 | SGLang 指标路径存在；vLLM shared 仅查异步列表，见 V10。 |
| §6.3：singleflight、限频、预算、提交前复查 | 部分实现 | 限频和缓存存在；最终复查被缓存替代，见 V09。 |
| §7.1：jobs/attempts/slots、迁移 | 已实现，静态 | 003 三表、004/005 Pipeline 字段存在；未发现确定的新迁移语法或幂等性缺陷，未执行迁移。 |
| §7.2：原子预留、HTTP 事务外、发送权检查 | 部分实现 | reserve/begin_submission 有事务保护；全局停止未复用原子撤销，见 V03。 |
| §7.3：业务终态与资源终态分离 | 部分实现 | unknown、隔离和持槽逻辑存在；排空证据及脱槽下载恢复见 V04/V07。 |
| §8.1：vLLM 默认 async、受管固定创建形态 | 已实现，静态 | 提交、查询、下载已拆分；真实端点接受性没有本次证据。 |
| §8.2：未知提交不重发、下载失败只重试下载 | 部分实现 | 提交分类及进程内下载重试存在；下载跨重启恢复见 V07。 |
| §9.1：停止业务、在途持槽、迟到结果防护 | 部分实现 | run 级停止令牌存在；资源释放边界见 V03/V04。 |
| §9.2：恢复账本后开放、已知 ID 后台核对 | 与方案冲突 | 启动保留旧槽，但 quarantine-only 不驱动核对，见 V06；下载残留见 V07。 |
| §9.3：关闭仅停新派发、实例维护、排空后改地址 | 与方案冲突 | env 关闭移除 runtime、配置可漂移、实例 drain 扩大范围，见 V05/V08/V16。 |
| §10.1：普通用户默认 auto、池提示、结构化错误 | 部分实现 | 页面与错误组件存在；浏览器行为未复验，预检缺陷见 V14/V17。 |
| §10.2：管理员在线管理、资格与真实测试分开 | 部分实现 | 配置编辑、动作和权限存在；资格按钮不执行检查，真实诊断见 V11/V12。 |
| §10.3：require_admin、expected_revision、独立保存 | 部分实现 | 写权限和文件 CAS 存在；不能替代在途配置依赖保护，见 V08。 |
| §10.4：可恢复状态、sandbox 异步入口 | 与方案冲突 | 工作流/Pipeline 状态接入存在；sandbox 为同步降级，见 D01。 |
| §10.4.1：池响应、观测和容量摘要 | 部分实现 | 响应及聚合代码存在；字段齐备不证明完整参数兼容和 shared 可派发语义正确。 |
| §10.4.2：409/429、统一 detail、未受理不造执行 | 部分实现 | 结构化错误基础存在；V14/V17 使部分请求不能获得约定预检结果。 |
| §10.5：owner、管理权限、去敏、探针非生成 | 部分核实 | 新管理写权限及作业归属检查存在；既有配置出口全面去敏未全量核实，不追加推测性漏洞。 |
| §11：Pika/custom worker | 未实现，明确后续范围 | 方案明确首期不部署 worker，不计当期代码缺陷。 |
| §12 A/B：资源底座、调度、界面 | 部分实现 | 大量基础已落地，但本轮阻塞项未关闭。 |
| §12 C/D：真机接入、后续 worker/优化 | 部分实现／后续范围 | Handoff 明确真实资格、sync 覆盖、取消排空未完成；本次未复验。 |
| §13.1：G01—G08 设计和样例校验 | 已实现，校验资产层 | 脚本证明文档/样例约束，不证明生产调度；本次未执行。 |
| §13.2：功能和 F8 验收矩阵 | 部分实现 | 有真实 repository/Agent 测试，但部分 F8 断言不对应完整规格，见第四节。 |
| §14：公平排队、可靠占位、自动派发完整效果 | 部分实现 | 当前实现及历史 PASS 不能证明完整交付。 |

## 三、问题详情

### 3.1 资源池相关 P1

### V01：受管同步桥漏传物化身份，生产派发失败

- **级别／归因／置信度**：P1；`4b79cfb`；高。
- **证据**：[video_managed_bridge.py L123—152](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_managed_bridge.py#L123-L152)、[video_generation_service.py L378—406](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_generation_service.py#L378-L406)、[video_dispatch_media.py L35—40](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_dispatch_media.py#L35-L40)。
- **触发与根因**：sandbox、Pipeline 或模型测试的受管请求通过选池后，bridge 调用真实 `generation.submit`，只传哈希 owner，没有传 `owner_login`，也没有填入 `BatchVideoItem` 的 canonical 媒体字段。真实 submit 写出 `canonical_media` 字典，生产 bootstrap 注入的 preparer 随后因空 `owner_login` 抛出“派发快照缺少 owner_login”。
- **影响**：上述生产受管路径在 POST 前失败，即使没有图片也会进入身份检查。FakeGeneration 测试不经过这一链路。
- **修复建议**：bridge 传入可信登录名，完整传递归一化媒体引用，由统一 preparer 刷新签名和物化；不能跳过 owner 检查或删除 canonical 快照规避问题。

### V02：工作流 manual 受管生成未接调度授权

- **级别／归因／置信度**：P1；`4b79cfb`；高。
- **证据**：[video_agent.py L87—110](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/agents/video_agent.py#L87-L110)、[video_agent.py L962—974](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/agents/video_agent.py#L962-L974)、[video_client.py L223—239](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/models/video_client.py#L223-L239)。
- **触发与根因**：用户明确选择 manual，重生成使用已纳管模型的片段。manual 保留旧 `_generate_one → _generate_video_with_doctor → client.generate_video` 路径，没有取得 grant；底层新增守卫确定拒绝，报“受管视频调用缺少调度授权”。
- **影响**：方案要求“手动指定受管模型仍共享同一槽”的接线未实现，引导提供的 manual 路径不能正常调用受管资源；全量 manual 另受 V19 阻断。
- **修复建议**：将工作流 manual 受管生成接入统一单实例调度入口，保留 manual 模型选择及资源硬上限；合法池外模型保留直连路径，不移除 grant 守卫。

### V03：全局停止凭过期 prepared 状态释放已获发送权的槽

- **级别／归因／置信度**：P1；`4b79cfb`；高。
- **证据**：[video_dispatch_service.py L1958—1979](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_dispatch_service.py#L1958-L1979)、[发送边界 L1008—1057](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_dispatch_service.py#L1008-L1057)。
- **触发与根因**：停止线程先读到 prepared attempt，派发线程随后通过 `begin_submission` 取得发送权，停止线程仍依据旧读结果 release 槽、标终态并失败 job。`stop_all` 的进程锁未覆盖派发发送边界，允许这一交错。
- **影响**：已发送或即将发送的尝试失去槽位；恢复派发后同一资源可接受新任务，而旧任务仍可能运行，破坏项目内单槽互斥。
- **修复建议**：使用 repository 的 `cancel_prepared_attempt` 在事务内复核并撤销；只有成功撤销的未发送项才结账。撤销失败必须作为在途持槽核对；停用与最终发送授权共享明确闸门。

### V04：API failure 被当作取消排空确认，允许提前释放槽

- **级别／归因／置信度**：P1；`4b79cfb`；高，远端版本语义运行待验。
- **证据**：[video_dispatch_transport.py L151—170](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_dispatch_transport.py#L151-L170)、[取消记录 L1748—1755](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_dispatch_service.py#L1748-L1755)、[failure 释放 L1293—1305](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_dispatch_service.py#L1293-L1305)。
- **触发与根因**：取消后 API 返回 `failed`，但引擎仍在运行，例如方案记录的 SGLang scheduler 超时。transport 将任意 failure 视为确认，service 写入 cancelled attempt；后续 failure 核对凭该标记即可在 `drain_confirmed=false` 时释放槽。
- **影响**：停止业务后仍在计算的 GPU 被重新分配。transport 还把 404 当排空证据，与方案及生命周期模块相反；本项不声称单次 404 必立即释放。
- **修复建议**：区分取消请求被接受、API 终态和引擎排空证据；只有驱动验证的排空/终止证据才能形成释放凭据，failed/deleted/404 保持待核对。

### V05：env 关闭后不创建 runtime，在途恢复与收尾一起关闭

- **级别／归因／置信度**：P1；`4b79cfb`；高。
- **证据**：[video_dispatch_bootstrap.py L33—38](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_dispatch_bootstrap.py#L33-L38)；方案 §9.3 明确关闭只停新派发，在途继续安全核对。
- **触发与根因**：有远端在途任务时关闭 `VC_VIDEO_DISPATCH__ENABLED` 并重建后端。bootstrap 直接返回 `None`，跳过账本恢复、队列结账和后台查询/下载。
- **影响**：关闭连必要收尾一起关闭，旧槽和任务无人核对，未发送队列也没有按 `dispatch_disabled` 收口。
- **修复建议**：禁用时仍构造恢复/收尾 runtime，禁止新受理和派发，幂等停止未发送项，继续处理已提交或未知尝试；在途结清后才能完全移除 runtime。

### V06：仅有隔离在途时后台不核对，重启遗留不能自动收口

- **级别／归因／置信度**：P1；`4b79cfb`；高。
- **证据**：[video_dispatch_service.py L398—406](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_dispatch_service.py#L398-L406)、[video_dispatch_runtime.py L72—86](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_dispatch_runtime.py#L72-L86)、[恢复槽 L378—405](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/db/repositories/video_dispatch.py#L378-L405)。
- **触发与根因**：重启将旧 boot 槽设为 quarantine，尝试有合法 remote ID，但没有新 queued job。`has_pending_work` 排除 quarantine，runtime 不调用 reconcile。
- **影响**：可查询的远端任务不能自动确认结束和回收资源；是否核对依赖后来出现新的非隔离工作，违背重启收尾语义。
- **修复建议**：将有 remote ID、仍需安全收尾的隔离尝试纳入 pending 和周期核对；无法查询的隔离项保留人工核对，不靠 TTL 释放或重发。

### V07：GPU 槽释放后的下载/发布没有重启恢复入口

- **级别／归因／置信度**：P1；`4b79cfb`；高。
- **证据**：[video_dispatch_service.py L1371—1405](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_dispatch_service.py#L1371-L1405)、[repository 扫描 L706—740](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/db/repositories/video_dispatch.py#L706-L740)。
- **触发与根因**：远端成功后先终结 attempt 并释放槽，再写 downloading、下载和发布。这一窗口进程退出后，恢复/核对扫描只连接仍被 slot 引用的 attempt，脱槽任务不会再处理。
- **影响**：已生成结果遗留为 downloading 或其他未收口状态，无法自动完成下载/持久化；进程内下载重试不能处理崩溃恢复。
- **修复建议**：持久化独立下载/发布待办及原远端定位，提供不依赖 GPU 槽的恢复扫描；恢复不重新生成，也不把旧执行结果自动晋升为新执行产物。

### V08：在途查询和下载使用当前配置，地址可以漂移

- **级别／归因／置信度**：P1；`4b79cfb`；高。
- **证据**：[endpoint 快照 L954—964](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_dispatch_service.py#L954-L964)、[video_dispatch_transport.py L38—64](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_dispatch_transport.py#L38-L64)、[配置保存 L400—420](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/api/routers/video_resources.py#L400-L420)。
- **触发与根因**：远端已受理后修改 provider 地址、模型引用或实例配置。attempt 的 endpoint snapshot 只有 model_id/access_mode/driver；poll/download/cancel 每次重新解析当前注册表，保存 API 没有在途排空依赖检查。
- **影响**：旧 remote ID 被查询到新实例，结果无法取得或取消发往错误服务。配置 revision/CAS 防编辑覆盖，不等于固定远端作业归属。
- **修复建议**：冻结在途有效 endpoint 定位及凭据版本语义，未排空时拒绝相关原地变更/删除；不得把明文凭据暴露到普通状态和日志。

### V09：shared 提交前确认复用限频缓存，没有独立刷新

- **级别／归因／置信度**：P1；`4b79cfb`；高。
- **证据**：[提交确认 L1212—1224](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_dispatch_service.py#L1212-L1224)、[video_probe_service.py L86—93](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_probe_service.py#L86-L93)、[缓存返回 L118—127](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_probe_service.py#L118-L127)。
- **触发与根因**：第二次 idle 后立即预留并确认，确认仍调用同一 on-demand observer；5 秒限频通常不发新请求，只返回缓存。最终检查不要求新观测 epoch，而且发生在输入物化之前。
- **影响**：预留后、提交前额外刷新未发生，可能使用物化前的旧 idle 提交。不是把一次缓存伪造成两次 idle：已有 epoch 去重，缺的是额外最终独立确认。
- **修复建议**：输入准备完成后、发送前安排独立探测阶段，验证覆盖、新鲜度及本轮观测；缓存命中不能算最终刷新，继续明确 shared 仅尽力避忙。

### V10：vLLM shared 探针仅扫描异步列表，遗漏外部 sync

- **级别／归因／置信度**：P1；`4b79cfb`；高，真机覆盖运行待验。
- **证据**：[video_probe_service.py L195—216](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_probe_service.py#L195-L216)。
- **触发与根因**：其他工具在共享 vLLM 实例上调用 sync。驱动只扫描 jobs_url，没有读取 metrics_url；异步列表为空可以返回 idle。方案明确 sync 不进入该作业列表，要求经验证的 running/waiting 指标覆盖。
- **影响**：两次列表 idle 或再次列表查询也无法发现既有 sync 负载，shared 把忙资源当可用。这不是方案接受的“探测后外部抢先提交”，而是探测本身不覆盖已有执行。
- **修复建议**：接入经版本验证的 `vllm_omni:num_requests_running/waiting` 及覆盖证据；指标缺失或无法覆盖实际调用路径时为 unknown，不参加 shared 自动派发。

### V11：资格检查按钮自报全部成功，后端直接认可

- **级别／归因／置信度**：P1；`4b79cfb`；高。
- **证据**：[VideoPoolSection.tsx L127—132](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/frontend/components/settings/VideoPoolSection.tsx#L127-L132)、[资格接口 L481—552](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/api/routers/video_resources.py#L481-L552)、[video_qualification.py L71—75](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_qualification.py#L71-L75)。
- **触发与根因**：管理员点“资格检查”，UI 直接提交 config/probe/jobs/metrics/download 全部 true、confirmed=true、generate_test=false。服务端不执行这些网络和下载检查，直接保存资格；资格构造只要求非空 checks 全 true。
- **影响**：未经检查的服务被登记为当前 revision/boot 下的合格资源，exclusive 可以获得派发资格，shared 覆盖也未证明。这是证据真实性问题，不是普通用户越权。
- **修复建议**：只读资格检查由服务端执行并生成证据，按驱动验证必需项目、sync 覆盖及遗留状态；人工独占声明与实测结果分开，真实生成测试单列确认和费用提示。

### 3.2 资源池相关 P2

### V12：真实资格诊断混淆 request_key 与实际 job_id

- **级别／归因／置信度**：P2；`4b79cfb`；高。
- **证据**：[video_qualification_runner.py L97—135](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_qualification_runner.py#L97-L135)、[repository 入队 L1112—1145](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/db/repositories/video_dispatch.py#L1112-L1145)。
- **触发与根因**：真实生成诊断创建 `qualify-…` 标识，仅传为 request_key，未传 job_id，也未消费 enqueue 返回值。repository 生成另一个实际 job_id，runner 用旧标识查询，报“诊断作业在调度账本中丢失”。
- **影响**：诊断不能成功确认；异常 finally 删除输入图片，却未收口实际入队任务，存在残留作业风险。
- **修复建议**：使用 enqueue 返回的真实 job_id 查询、取消和返回；异常时安全取消真实任务，未确认停止前保留它仍需使用的输入。

### V13：输出参数兼容性和原契约快照未形成派发约束

- **级别／归因／置信度**：P2；`4b79cfb`；高。
- **证据**：[兼容性 L457—484](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_dispatch_service.py#L457-L484)、[快照 L381—406](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_generation_service.py#L381-L406)、[Agent 输出参数 L798—803](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/agents/video_agent.py#L798-L803)。
- **触发与根因**：池仅声明 16:9 等能力，请求其他画幅、分辨率或帧率。选池只检查 mode 键存在，parameters 原样保存，Agent 原样发送这些参数；submit 未保存完整 `contract.contract`，派发成员交集未据原输出契约过滤。
- **影响**：本应 `pool_incompatible` 的请求被受理；排队期间变更契约后缺少原契约约束，可能在错误能力上派发或得到非约定输出。
- **修复建议**：统一解析有效输出契约，预检、Agent、快照及成员筛选消费同一结果。时长归一化已有实现，本项不能概括为“所有参数都未归一”。

### V14：首尾帧预检被折叠为首帧，执行契约失配

- **级别／归因／置信度**：P2；`4b79cfb`；高。
- **证据**：[workflow.py L163—164](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/api/routers/workflow.py#L163-L164)。
- **触发与根因**：提交 `start_end_frame`，预检把除 reference 外的方式全部变为 first_frame；Agent 则保留 start_end_frame。
- **影响**：仅支持首尾帧的池被误拒，仅支持首帧的池可能通过预检后执行失败。
- **修复建议**：复用统一生成方式解析，保留合法首尾帧模式，集中验证枚举；不能在预检局部二分处理。

### V15：公平游标每轮重建，缺少跨轮用户及用户内会话轮转

- **级别／归因／置信度**：P2；`4b79cfb`；高。
- **证据**：[owner 队列 L655—674](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_dispatch_service.py#L655-L674)、[候选选择 L779—799](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_dispatch_service.py#L779-L799)。
- **触发与根因**：单槽先入队多片段大项目，再加入其他用户小项目。每个 tick 按 FIFO 等待项重建 owner deque，旧 owner 再次排首位；用户内直接取最早兼容 job，未做会话轮转。
- **影响**：后来用户不能从下一释放的兼容槽参与；同用户早期大会话也可挡住其他会话。单轮不同 owner 断言不能证明跨轮公平。
- **修复建议**：维护跨 tick 用户游标及用户内会话游标，只在有兼容等待项的候选间轮转；保留单用户充分利用剩余槽的行为。

### V16：单实例 drain 误用整池下线逻辑

- **级别／归因／置信度**：P2；`4b79cfb`；高。
- **证据**：[video_dispatch_service.py L1900—1912](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_dispatch_service.py#L1900-L1912)。
- **触发与根因**：双实例池临时 drain 一个实例，方法对所有相关 profile 调用 `fail_profile_queued`，使用整池下线语义。
- **影响**：另一实例仍可处理的未派发项也全部失败；即使暂时无可用成员，也未按原期限有限等待。profile drain 同样采用提前失败行为。
- **修复建议**：实例维护只停止目标实例新派发，保留池队列和原期限；整池下线才提前失败，区分临时 drain 与 `profile.enabled=false`，同步恢复逻辑和测试。

### V17：ACTION_RETRY 未导入，队列满的 429 预检被异常吞掉

- **级别／归因／置信度**：P2；`4b79cfb`；高。
- **证据**：[workflow.py L145—205](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/api/routers/workflow.py#L145-L205)，尤其 L199 使用未导入标识、L204—205 吞异常。
- **触发与根因**：队列已满时构造 detail 使用未导入 `ACTION_RETRY`，NameError 被宽泛 except 吞掉，继续预检及启动。
- **影响**：不是直接 500，而是受理前 429 失效，执行启动后才由 enqueue 拒绝，破坏“未受理不创建视频执行”。
- **修复建议**：补齐本地导入并缩小异常捕获，避免将编程错误当可忽略的容量查询失败；测试断言 429、执行数和 job 数不变。

### V18：fallback 按 ID 排序，忽略管理员配置列表顺序

- **级别／归因／置信度**：P2；`4b79cfb`；高。
- **证据**：[video_pool_selection.py L58—59](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_pool_selection.py#L58-L59)、[fallback L85—90](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_pool_selection.py#L85-L90)。
- **触发与根因**：无推荐或推荐不可用，管理员按优先级排列多个就绪兼容池，候选却被转为 set 并按 ID 字典序排序。
- **影响**：配置列表重排无效，实际 fallback 与方案确定性优先级不符。
- **修复建议**：传递有序 profile 候选，集合仅用于成员判断；按原列表选首个就绪兼容池。

### 3.3 规格/文档冲突

### D01：sandbox 异步 job_id 方案与同步降级交付口径未统一

- **级别／归因／置信度**：P2，规格；`4b79cfb` 实现、`9961439` 归档记录；高。
- **证据**：[方案 L623—625](file:///home/wmd/projects/VideoClaw/docs/designs/视频生成自动调度与实例池方案-2026-11-19.md#L623-L625)、[Handoff L25—31](file:///home/wmd/projects/VideoClaw/docs/handoffs/Handoff%207：视频资源池调度%20M3%20验收记录.md#L25-L31)、[sandbox.py L489—509](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/api/routers/sandbox.py#L489-L509)、[同步等待桥 L163—172](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/video_managed_bridge.py#L163-L172)。
- **触发与根因**：按设计验收 sandbox 快速返回本地 job_id、轮询及刷新恢复。实际入口在线程池内同步等到结束；Handoff 将该降级关闭，设计仍保留异步要求。
- **影响**：没有设计承诺的异步受理和恢复契约，同步请求长期占共享阻塞线程；不能将降级视为原方案完整实现。
- **修复建议**：优先补设计要求；若产品明确接受降级，同步设计、接口、前端及验收矩阵，列明缺失能力和批准依据。历史关闭记录不能替代本次实施授权或验证。

### 3.4 其余提交的高信号问题

### V19：manual 全量生成读取未绑定的 clip_map

- **级别／归因／置信度**：P1；`da258c8`；高。
- **证据**：[video_agent.py L1020—1025](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/agents/video_agent.py#L1020-L1025)、[正常全量 L1137—1147](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/agents/video_agent.py#L1137-L1147)。
- **触发与根因**：manual 首次全量生成，至少一个片段无已有版本。`clip_map` 仅在 `regenerate_clips` 分支赋值，正常全量闭包调用 `clip_map.get`，触发未绑定自由变量的 NameError。blame 确认该读取由本区间 `da258c8` 引入。
- **影响**：模型调用前阻断全量生成，既影响池外 manual，也影响未显式走 auto 的相应路径。
- **修复建议**：读取 video_clips 后统一建立映射，删除分支内重复初始化；补首次全量及已有/无已有片段混合用例。

DB-only、剧本质检/锁、GUIP、媒体、分镜进度、观测和缓存等其他主题的抽样中，本次未再定稿额外高置信新问题；这不是这些主题全量无缺陷的结论。

## 四、测试有效性和历史验收证据

### 4.1 有价值的证明

[test_video_dispatch_agent_auto.py L180—280](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/tests/test_video_dispatch_agent_auto.py#L180-L280) 使用真实 Agent、DispatchService、repository 和 runtime，将 `_select_video_model` 设为 forbidden，断言首轮三在途、三等待、随后六片段完成及重生成。它对 auto 不消费具体模型、多槽利用率提供有效回归资产。

repository、容量、迁移及提交分类测试不能因其他接线缺陷被整体否定。以上均未在本次运行。

### 4.2 具体的假绿边界

| 测试资产 | 可见断言实际证明 | 不能据此证明 |
|---|---|---|
| [test_video_managed_bridge.py L17—29](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/tests/test_video_managed_bridge.py#L17-L29) | FakeGeneration 记参数并直接造成功 | 未经过真实 submit/preparer，掩盖 V01。 |
| [test_video_dispatch_agent_auto.py L376—437](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/tests/test_video_dispatch_agent_auto.py#L376-L437) | 两个 bridge 在真实调度/repository 下共享槽 | service 未注入生产 preparer，不能关闭 V01。 |
| [test_video_qualification_runner.py L17—29](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/tests/test_video_qualification_runner.py#L17-L29) | Fake 记录诊断参数、制造结果 | Fake 把 request_key 当 job_id，get_job 不校验 ID，掩盖 V12。 |
| [F8-A L157—169](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/tests/test_video_dispatch_concurrency.py#L157-L169) | 两槽使用、14 queued、两个不同 resource | 入队顺序调用，不是规格要求的同步提交屏障。 |
| [F8-B L172—188](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/tests/test_video_dispatch_concurrency.py#L172-L188) | 四池首轮 8 POST、队列空 | 未完成结果，也未断言 owner/execution/result 一一对应。 |
| [F8-C L191—202](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/tests/test_video_dispatch_concurrency.py#L191-L202) | 无资格任务入队后不派发 | 实际创建 8 jobs，不是零就绪 HTTP 拒绝且新增 job=0。 |
| [F8-D L221—233](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/tests/test_video_dispatch_concurrency.py#L221-L233) | drain_profile 失败等待队列 | 未验临时实例维护等待、原期限、在途持槽，反而固化混合语义。 |
| [F8-E L205—218](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/tests/test_video_dispatch_concurrency.py#L205-L218) | 首轮四个不同 owner | 无释放屏障分轮观察、后来用户、用户内会话或重复幂等提交，不能关闭 V15。 |

此处针对可见断言的覆盖边界，不是断言全部新增测试是假绿，也不是声称历史测试未执行。

### 4.3 Handoff 和设计校验器的使用限制

- Handoff 记载的全量 `1094 passed`、fixture 连续两轮通过、OpenSpec 校验、重启和界面取证，均属“提交说明所述，本次未复验”。
- Handoff L25 明确保留真实实例资格、idle→busy→idle、sync 覆盖和取消排空未完成，不能据此放行真机完整验收。
- Handoff L6 写“不包含前端/浏览器/F8”，L21/L28 又记载 F8 和前端覆盖；L32 写已归档，L34 仍写未提交、未归档。应按时间/阶段拆分历史与当前状态，不能直接当成一致的最终验收表。本次未修改该文。
- G01—G08 设计校验器只验证文档和固定教学样例，不导入生产调度器，不能证明 HTTP 预检、生产媒体接线或并发效果。

### 4.4 pytest 不是只读操作

[conftest.py L29—98](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/tests/conftest.py#L29-L98) 创建/复用测试数据库、初始化 schema 和测试桶，执行 TRUNCATE/DELETE；对象和目录 fixture 也写删数据。[L148—156](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/tests/conftest.py#L148-L156) 清理整个 `RESULT_DIR/tests` 父目录，而非单次 UUID 目录。

本次未执行 pytest。后续即使只用 Fake 模型，也应先确认测试数据库、桶、对象前缀及目录隔离，并取得隔离测试数据写删授权；不可称为只读复验，还需避免并行测试互删目录。

## 五、第六轮未修项核实表

对照：[第六轮报告](file:///home/wmd/projects/VideoClaw/docs/reviews/code-review-4cbadf9-to-123f62a.md#L23-L47)。18 项有明确源码修复证据、4 项部分核实、D01 无法判定。部分核实不等于已确认残余 bug；所有项均未在本次运行复验。

| 第六轮项 | 本次状态 | 修复提交与 HEAD 证据 |
|---|---|---|
| R01 上传剧本 owner 校验 | 静态已修复 | `7e1c749`；[workflow.py L574—578](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/api/routers/workflow.py#L574-L578) 创建前校验上传归属。 |
| R02 Pipeline/sandbox 正式 DB 与媒体写入 | 静态已修复 | `7e1c749`；[storage.py L150—158](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/pipelines/storage.py#L150-L158) 正式创建 DB 行，完成及 sandbox 发布接已有存储链；V01 为后来新增接线问题。 |
| R03 人工上传、PATCH、跨阶段提交 | 部分修复／核实 | `7e1c749`；[orchestrator.py L573—612](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/orchestrator.py#L573-L612) 统一副本变更/CAS 已建立，未逐入口全量核实。 |
| R04 不可变对象及同名重跑 | 部分修复／核实 | `7e1c749`；[workflow_store.py L343—388](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/workflow_store.py#L343-L388) manifest 发布和 canonical 替换已接入；所有产出/失败补偿入口未全量核实。 |
| R05 JSON 优先恢复 | 静态已修复 | `7e1c749`；[orchestrator.py L520—533](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/orchestrator.py#L520-L533) DB 为权威，不用旧 JSON 压过 DB。 |
| R06 认领撤销、重复导入覆盖 | 静态已修复 | `7e1c749`；[legacy_import.py L530—572](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/db/legacy_import.py#L530-L572) 认领和导入分离，insert-if-absent 保留既有元数据。 |
| R07 快照注入与物化顺序 | 静态已修复 | `7e1c749`；[orchestrator.py L2987—3033](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/orchestrator.py#L2987-L3033) 完整快照后按阶段/目标物化实际消费字段。 |
| R08 预览覆盖等待期间正文 | 静态已修复 | `7e1c749`，`d4d2007` 扩至质检；[orchestrator.py L3284—3306](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/orchestrator.py#L3284-L3306) 比较当前指纹，仅合并预览层。 |
| R09 媒体字典变 set | 静态已修复 | `7e1c749`；[media_refs.py L275—279](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/media_refs.py#L275-L279) 保留 sub_key。 |
| R10 trusted 丢失 | 静态已修复 | `7e1c749`；[media_refs.py L210—224](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/media_refs.py#L210-L224) 保留 materialize 返回类型。 |
| R11 推理裸网关 URL | 部分修复／核实 | `7e1c749`；[orchestrator.py L3045—3070](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/orchestrator.py#L3045-L3070) 推理专用 presign/staging，sandbox 音频也调整；跨机可达及所有适配器消费未复验。 |
| R12 sandbox 可选图片变必填 | 静态已修复 | `7e1c749`；[sandbox.py L489—525](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/api/routers/sandbox.py#L489-L525) 空图片保持可选。 |
| R13 新增阶段2手改未重新确认 | 部分修复／核实 | `7e1c749`；[script_agent.py L562—635](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/agents/script_agent.py#L562-L635) 重比当前冲突、绑定已展示签名；最终锁内提交竞争窗口未完整核实。 |
| R14 action 标注未消费 | 静态已修复 | `7e1c749`；[storyboard_agent.py L768—787](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/agents/storyboard_agent.py#L768-L787) 消费 action 标注。 |
| R15 手改正文仍用旧标注 | 静态已修复 | `7e1c749`；[orchestrator.py L4098—4109](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/orchestrator.py#L4098-L4109) 按最终合并正文重建范围和标注。 |
| R16 空间/收藏选中间视频 | 静态已修复 | `7e1c749`；[space_service.py L179—188](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/space_service.py#L179-L188) 明确 final/权威输出优先。 |
| R17 files/all-files 无范围区别 | 静态已修复 | `7e1c749`；[legacy_import.py L366—368](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/db/legacy_import.py#L366-L368)、[L574—586](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/db/legacy_import.py#L574-L586) owner 筛选和全量确认分开。 |
| R18 local 索引不能增量转 MinIO | 静态已修复 | `7e1c749`；[legacy_import.py L432—440](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/db/legacy_import.py#L432-L440) 上传核验后原位更新 storage。 |
| R19 首次上传失败无 local 回退 | 静态已修复 | `7e1c749`；[legacy_import.py L404—409](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/db/legacy_import.py#L404-L409) 建立/保留 local 行。 |
| R20 running 标记失败不释放执行权 | 静态已修复 | `7e1c749`；[orchestrator.py L2894—2960](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/backend/core/orchestrator.py#L2894-L2960) 异常释放执行权，外层另注销 run。 |
| R21 single 身份分裂 | 静态已修复 | `7e1c749`、`978ccc3` 纯内存 GUIP；[identityState.ts L39—49](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/frontend/lib/identityState.ts#L39-L49) single 固定 local。 |
| R22 Pipeline EventSource 无身份头 | 静态已修复 | `7e1c749`；[workflowApi.ts L522—582](file:///home/wmd/projects/VideoClaw/video-claw/video-claw/frontend/lib/workflowApi.ts#L522-L582) apiFetch SSE 带身份、取消及跨 chunk 帧处理。 |
| D01 删除409却要求runner停写 | 无法判定 | 原项指向未保证 Git 跟踪的本地 OpenSpec，未取得可核对的 HEAD 工件版本，不能用代码或目录检索代替关闭。 |

## 六、运行待验清单

下列均未执行，不属于本次仅审查和报告写入的授权。容器名来自历史记录，本次未确认运行状态和容器源码版本。

### 6.1 前置门槛

- 后端只使用项目已有 Docker 镜像/容器，不在宿主机运行，不触发镜像构建、重建、拉取或另建测试镜像。
- 核实容器源码对应待验提交、工作目录 `/app` 和 Python 路径 `/app/.venv/bin/python`；现有环境不满足时先说明方案，不绕过。
- 确认测试数据库、桶、对象前缀和 RESULT/TEMP 目录隔离，取得必要的测试数据写删授权，避免并行 fixture 互删。
- Fake 只替换模型产出端及必要时钟，不绕过 API、身份、preparer、repository、runtime、发布和恢复边界；lifespan/qualification 不得触达真实模型。
- 先补缺失关闭断言，再复跑套件；复跑现有绿测试不能直接关闭本报告。修改测试、依赖、Dockerfile、Compose 或启动脚本均需另行授权，其中环境文件遵循修改前先形成方案并获明确同意的规则。

### 6.2 必须补齐的关闭断言

| 分组 | 问题 | 运行待验断言 |
|---|---|---|
| 生产入口 | V01/V02/V19 | 真实 generation/preparer/repository 全链，仅替换模型 HTTP；manual 首次全量及重生成、bridge owner/canonical 正确、同资源最大重叠=1。 |
| 停止/取消 | V03/V04 | 发送权边界屏障；停止不释放已获权 attempt；failed/deleted/404 且引擎忙时持槽，旧 token 不释放新槽。 |
| 启停恢复 | V05/V06 | env false 重启继续在途核对；quarantine-only 且有 remote ID、无新队列也能周期收口；不重发、不复活旧业务。 |
| 下载持久化 | V07 | 释放槽、写 downloading、下载、发布各边界模拟退出；恢复仅下载/发布，不增生成 POST，旧结果不晋升新执行。 |
| 热更新 | V08 | 在途改地址/resource_key/模型引用/凭据语义被拒绝；原实例处理查询、下载及取消。 |
| shared/资格 | V09—V12 | 两次独立 idle 加最终新网络观测；外部 sync 指标 busy、缺指标 unknown；资格来自实际检查；诊断用真实 job_id、异常无残留。 |
| 契约/预检 | V13/V14/V17/V18 | 不兼容参数受理前拒绝；保留首尾帧；队列满429且不创建执行；fallback 保序；旧批次契约不漂移。 |
| 公平/维护 | V15/V16 | 单槽大项目后加入小项目，从下一释放槽轮转；同 owner 多会话轮转；实例 drain 保留队列和期限，整池下线才失败。 |
| 前端/隔离 | D01及相关旧项 | 真实页面 HTTP/SSE/轮询、刷新和切会话；双 owner 查询；未受理不伪 running；明确 sandbox 异步或经批准降级契约。 |
| 第六轮闭环 | R03/R04/R11/R13 | 人工入口持久化、同名重跑不可变、跨机无共享盘取媒体、最终提交竞争窗口。 |

### 6.3 既有容器内建议命令

只有在上述前置门槛满足并另获授权后才可执行；以下是现有测试资产的复跑入口，不是已具备所有关闭断言的复现命令：

```bash
docker exec -w /app video-claw-backend /app/.venv/bin/python -B -m pytest -p no:cacheprovider tests/test_video_managed_bridge.py tests/test_video_dispatch_agent_auto.py tests/test_video_dispatch_media.py
```

```bash
docker exec -w /app video-claw-backend /app/.venv/bin/python -B -m pytest -p no:cacheprovider tests/test_video_dispatch_repo.py tests/test_video_dispatch_service.py tests/test_video_dispatch_lifespan.py tests/test_video_dispatch_auto_lifespan.py
```

```bash
docker exec -w /app video-claw-backend /app/.venv/bin/python -B -m pytest -p no:cacheprovider tests/test_video_instance_probe.py tests/test_video_probe_service.py tests/test_video_qualification_runner.py
```

```bash
docker exec -w /app video-claw-backend /app/.venv/bin/python -B -m pytest -p no:cacheprovider tests/test_video_dispatch_preflight.py tests/test_video_dispatch_capacity.py tests/test_video_dispatch_concurrency.py
```

若容器不存在、源码版本不符、依赖不足或隔离无法保证，应停下回报，不自行更新/构建环境。真实实例 idle→busy→idle、sync 覆盖、取消排空和协议接受性需要独立授权及服务版本取证，本报告不提供直接产生模型费用的操作命令。

## 七、后续推进建议与授权边界

### 7.1 建议修复分组和顺序

1. **入口可用性：V01、V02、V19。** 恢复真实业务路径，不削弱 owner/grant 守卫换取表面成功。
2. **资源与持久化安全：V03—V08。** 统一发送权、停止撤销、排空证据、在途 endpoint 和下载恢复。
3. **探针与资格可信性：V09—V12。** 关闭前不按完整 shared 能力验收，不把按钮写入资格当真机证据。
4. **契约及调度行为：V13—V18。** 联合修复参数兼容、公平、维护、预检及确定性选池。
5. **前端与验收口径：D01、F8 映射、Handoff 和第六轮部分核实项。** 最后整理一致的归档及完整交付声明。

### 7.2 可继续做的只读工作

- 深核第六轮 R03/R04/R11/R13 的剩余入口和最终提交窗口。
- 映射 `4f3b0a0`、video-params、prompt-freshness/H3 到资源池契约的消费链。
- 对最新阶段动作、cast 重解析、grounding-cache 和观测提交继续定向深审。
- 建立“方案要求 → 真实入口 → 关键断言 → 提交 → 运行证据”的映射，避免以文件名或 PASS 总数代替覆盖证明。

### 7.3 授权范围

本次授权为代码审查和将结果写入 `docs/reviews/`，已仅新增本报告。业务代码、测试、原方案、Handoff、OpenSpec、配置或部署修改，测试数据写删、容器操作及真实探活/生成均未在本次执行；后续实施需另获明确授权，不默认把修复建议转为实施。

### 7.4 验收门槛

- 本轮 P1 全部关闭；P2 修复或有逐项批准的范围调整，不能整体勾选关闭。
- Fake 不绕过被测接线；F8 包含同步提交/完成屏障、跨轮顺序、幂等和 owner/execution/result 映射。
- 真机资格、sync 覆盖、取消排空及单后端约束有独立证据。
- 每项记录修复提交、环境/源码版本、命令、退出状态及必要账本/网络证据；仅静态修改仍标“运行待验”。

### 7.5 必须停下回报的条件

发现真实模型端点、测试数据未隔离、需改镜像/依赖或基础环境、容器源码不符、涉及迁移/清理真实数据、扩大多进程部署或服务语义与方案冲突时，立即说明并请求授权；不能通过自动重试、切协议、清槽或改 manual 绕过不确定状态。
