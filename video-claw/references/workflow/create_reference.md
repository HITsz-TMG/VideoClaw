# 生成参考图

> 本阶段为可选阶段：仅当 `reference_generation.enable=true`（config.yaml 或 `.env` 的
> `VC_REFERENCE_GENERATION__ENABLE`）时出现在主流程中；默认开启。禁用后不调用本阶段，且所有非
> reference 模式会话会被后端阻断。

执行参考图生成阶段（`reference_generation`）：为每个分镜生成参考图。

## 请求

```bash
curl -X POST "http://localhost:8000/api/project/{session_id}/execute/reference_generation" \
  -H "Content-Type: application/json" \
  -d '{"session_id": "xxx"}'
```

## 停点说明

此阶段有 1 个停点：参考图生成完成后需要用户确认。

## 产物结构

```json
{
  "scenes": [
    {
      "id": "1-1",
      "description": "视觉提示词",
      "selected": "code/result/image/xxx/shot_001.png",
      "versions": ["...", "..."],
      "status": "done"
    }
  ]
}
```

> ⚠️ **注意**：由于系统会对生成的参考图进行质量评估（VLM 评分），质量不合格的图会自动触发重新生成。因此，**参考图生成的总次数通常会大于分镜片段的数量**。在监听 SSE 进度时，请以最终 `status: "done"` 的 `asset_complete` 事件为准。

## 实时反馈

在生成过程中，SSE 会发送 `asset_complete` 事件：

```json
{
  "type": "progress",
  "data": {
    "asset_complete": {
      "type": "images",
      "id": "1-1",
      "status": "done",
      "selected": "code/result/image/xxx.png",
      "versions": [...]
    }
  }
}
```

收到此事件后，必须立即下载图片并发送给用户。

## 停点：参考图生成（`reference_generation`）完成，等待用户确认后继续下一阶段

**必须向用户发送消息**，展示每个分镜的参考图：

从 `artifact.scenes[].selected` 获取每个分镜的参考图路径。

**发送消息时必须**：
- 参考 [send_message/feishu.md](../send_message/feishu.md) 发送图片给用户
- 每张参考图需附带分镜编号（如"场景1-分镜1：角色A在咖啡馆"）
- 按分镜 ID 顺序依次发送
- **发送前端 URL**（获取本地 IPv4 地址，构造 `http://{local_ip}:3000/?session={session_id}&stage=reference_generation`）
- 发送完整列表后，询问用户确认

询问内容示例：
> "参考图生成已完成，共 X 张参考图。请确认是否继续生成视频片段？"

## 继续下一阶段

用户确认后调用：

```bash
curl -X POST "http://localhost:8000/api/project/{session_id}/continue"
```

## 常见问题

| 错误 | 原因 | 解决方法 |
|------|------|----------|
| `curl: (7) Failed to connect` | 后端未运行 | 启动后端服务 |
| `asset_complete` 状态为 failed | 图片生成失败（超时/限流） | 可在请求中设置 `"enable_concurrency": false` 降低并发重试 |
| 图片下载失败 | URL 路径错误 | 确认 path 格式为 `code/result/...` |
| SSE 连接断开 | 网络超时 | 使用轮询 `/api/project/{session_id}/status` 继续 |
| 用户不确认 | 用户想修改参考图 | 调用 modify_reference 重新生成 |

---

## 模型不可用（model_unavailable）的上传兜底

当 `execute/reference_generation` 返回 **409** 且 `detail.code == "model_unavailable"`（文生图/图生图模型未注册、供应商缺失或不完整、内置缺 API Key）时：

1. 预检失败不会触发任何生成；阶段条目（scenes）由分镜阶段同步产生，可逐条上传；
2. 提示用户上传自有图片完成本步骤：

```bash
curl -X POST "http://localhost:8000/api/project/{session_id}/artifact/reference_generation/upload_image" \
  -F "item_type=scenes" \
  -F "item_id=seg_01_01" \
  -F "file=@/path/to/local/image.png"
```

3. 上传后条目 `selected` 指向该图片、阶段状态自动重算（全部 `selected` 即 `completed`），可确认进入视频生成阶段；该图会作为视频生成阶段（首帧模式）的首帧输入；
4. 也可在 WebUI 弹窗中点「更换模型」后重试。
