# 提示词改写（可选阶段）

> 本阶段仅在 `h3_rewrite.enable=true`（`config.yaml` 或 `.env` 的 `VC_H3_REWRITE__ENABLE`）时存在，
> 位于参考图阶段与视频生成阶段之间。默认禁用时主流程跳过本阶段。

执行阶段：把每个分镜的镜头描述改写为 MiniMax H3 规范的提示词（原生实现：知识资产内嵌于
`prompts/prompt_rewrite/`，本地 LLM 调用；输入模式由 `video_generation_mode` 与素材角色推导，
改写正文为英文）。

## 前置条件

- 分镜阶段已完成（本阶段按 `segment_id` 逐条改写）。
- `h3_rewrite.enable=true`；未启用时执行会返回明确错误（提示 `VC_H3_REWRITE__ENABLE`）。

## 请求

```bash
curl -X POST "http://localhost:8000/api/project/{session_id}/execute/prompt_rewrite" \
  -H "Content-Type: application/json" \
  -d '{"session_id": "xxx"}'
```

> ⚠️ 每个分镜串行发起一次本地 LLM 调用；确定性校验失败时携带**被拒草稿与违规清单**回喂，最多追加 2 次修订调用（连续两轮问题相同会回退为不带草稿的完整重写），单条目生成调用上限 3 次。开启质量评审（`h3_rewrite.judge_enable`，默认关闭）后每条目额外至多 1 次评审调用。阶段耗时为分钟级，请耐心等待 SSE 进度事件。

## 停点说明

此阶段有 1 个停点：改写完成后需要用户确认。

## 产物结构

```json
{
  "items": [
    {
      "id": "seg_01_01",
      "original_prompt": "改写输入的分镜描述",
      "rewritten_prompt": "H3 规范提示词（英文）",
      "input_mode": "I2VA",
      "duration": 8,
      "continuity": "主体与风格连续性摘要",
      "grounding": {"image_hash": "...", "described": true},
      "status": "done"
    }
  ]
}
```

## 实时反馈

SSE 会逐条发送条目完成事件（事件已带渲染所需字段，便于阶段完成前就能逐条检视）：

```json
{
  "type": "progress",
  "data": {
    "asset_complete": {
      "type": "items", "id": "seg_01_01", "status": "done", "error": null,
      "name": "第1集-片段1", "index": 1, "episode": 1,
      "original_prompt": "…", "input_mode": "I2VA", "duration": 8,
      "continuity": "…", "grounding": {"described": false, "text_only": true},
      "rewritten_prompt": "…", "truncated": false
    }
  }
}
```

说明：改写正文**仅随增量事件传输，不写入服务端持久化的条目 shell**（避免每条完成都全量重写会话文件）。
因此执行中刷新或断线重连后，已完成条目的正文可能回落为状态占位（界面会明示，不会误报“改写结果为空”）；
完整正文以阶段完成后的产物为权威，超过事件传输上限（当前工程默认 8000 字符）时 `truncated=true`。

## 停点：改写完成，等待用户确认后继续下一阶段

向用户展示各分镜的改写结果（`items[].rewritten_prompt`），发送前端 URL
（`http://{local_ip}:3000/?session={session_id}&stage=prompt_rewrite`），询问确认。

## 常用操作

```bash
# 单条重新生成
curl -X POST "http://localhost:8000/api/project/{session_id}/intervene" \
  -H "Content-Type: application/json" \
  -d '{"stage": "prompt_rewrite", "modifications": {"regenerate_items": ["seg_01_01"]}}'

# 按用户修改意见修订（携带上一版提示词与连续性摘要）
curl -X POST "http://localhost:8000/api/project/{session_id}/intervene" \
  -H "Content-Type: application/json" \
  -d '{"stage": "prompt_rewrite", "modifications": {"revise_items": [{"id": "seg_01_01", "instruction": "改成雨天"}]}}'

# 用户直接编辑文本
curl -X PATCH "http://localhost:8000/api/project/{session_id}/artifact/prompt_rewrite" \
  -H "Content-Type: application/json" \
  -d '{"items": [{"id": "seg_01_01", "rewritten_prompt": "用户编辑后的文本"}]}'
```

## 继续下一阶段

用户确认后调用 `POST /api/project/{session_id}/continue`。视频生成阶段会自动使用改写结果；
个别失败条目可直接跳过（视频阶段对失败条目回退默认提示词拼装）。

## 常见问题

| 错误 | 原因 | 解决方法 |
|------|------|----------|
| `提示词改写阶段未启用` | `h3_rewrite.enable=false` | 在设置页「H3 提示词改写」开启，或 `.env` 配置 `VC_H3_REWRITE__ENABLE=true` |
| `结构校验未通过：...` | LLM 输出漏字段/抽象词/标签不一致/关键帧对齐或时间轴不合规 | 系统已自动带草稿回喂重试 ≤2 次；仍失败可单条重新生成 |
| 条目带 `quality.verdict=needs_revision` | 质量评审不达标但硬校验通过（软门槛，不阻塞） | 可直接采用，或按问题清单做单条修订；评审启用时才会出现该字段 |
| 条目 status=failed | LLM 调用失败 / 校验重试耗尽 | 单条重新生成；不阻塞其他条目；视频阶段对失败条目回退默认拼装 |
| `grounding.text_only=true` | VLM 不可用或 grounding 开关关闭 | 改写仍完成（纯文本输入，模式不变）；可配置 `h3_rewrite.vlm_model` 后重试 |
