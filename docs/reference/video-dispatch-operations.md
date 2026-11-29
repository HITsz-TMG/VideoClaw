# 视频资源池运维操作说明

本文面向迁移/生产环境的管理员，说明如何通过外部 HTTP 接口查看和修复视频派发槽位，以及在没有管理页时的 SQL 兜底操作。

> 优先使用 HTTP 接口：接口会做管理员鉴权、参数版本校验和审计字段写入。直接 SQL 只建议在接口不可用、且已经确认远端任务终态时使用。

## 1. 诊断接口

### 查看活动槽、隔离槽和在途数量

```http
GET /api/video/resources/diagnostics
```

管理员权限。返回：

```json
{
  "active_slots": [
    {
      "resource_key": "pika-h3-flex-sgalng-dev-1127-01",
      "attempt_id": "...",
      "quarantine_reason": "submit_unknown",
      "job_id": "...",
      "instance_id": "pika-sglang-01",
      "submission_state": "unknown",
      "remote_job_id": null,
      "job_state": "failed",
      "age_ms": 123456
    }
  ],
  "quarantined": [],
  "inflight": 1,
  "deleting_sources": []
}
```

判断规则：

- `active_slots` 是当前真正占用槽位的 attempt；
- `submission_state=prepared`：尚未取得发送权，可安全释放；
- `submission_state=submitting/unknown` 且 `remote_job_id=null`：可能已提交，必须人工确认；
- `remote_job_id` 非空：先查远端，不能直接释放。

### 查看池状态

```http
GET /api/video/profiles
```

重点字段：

- `state=ready`：至少一个启用、有资格、无活动槽的实例；
- `state=busy`：所有合格实例都有活动槽；
- `state=not_ready`：没有资格有效实例，或池被排空。

## 2. 常用管理接口

除 `cancel` 外，所有写接口都需要管理员身份；`cancel` 允许作业 owner 或管理员调用。

| 操作 | 接口 | 说明 |
|---|---|---|
| 批量释放 prepared 隔离槽 | `POST /api/video/resources/quarantine/release-safe` | 只释放 `prepared`；跳过 unknown/submitting 和带 remote id 的槽 |
| 释放单个隔离槽 | `POST /api/video/resources/quarantine/release` | 需要 `expected_attempt_id` |
| 取消作业 | `POST /api/video/jobs/{job_id}/cancel` | 通知远端取消；不等于立即释放 |
| 全局停用新派发 | `POST /api/video/dispatch/stop` | 只结束未发送作业，在途继续 |
| 恢复派发 | `POST /api/video/dispatch/resume` | 重新接受新作业，不补跑 |
| 池排空 | `POST /api/video/profiles/{profile_id}/drain` | 不接受新作业，等存量跑完 |
| 池恢复 | `POST /api/video/profiles/{profile_id}/undrain` | 重新接受新作业 |
| 实例排空 | `POST /api/video/instances/{instance_id}/drain` | 服务端自动推导所属池；会结束这些池的未派发排队作业 |
| 实例恢复 | `POST /api/video/instances/{instance_id}/undrain` | 重新接受新作业 |

注意：实例排空会由服务端推导该实例所属的资源池，并对这些池调用 `fail_profile_queued`；因此不仅是该实例，所属池中尚未派发的排队作业也可能被置为 failed。维护单实例前应先确认队列影响，或先使用池级排空。

### 批量释放 prepared 隔离槽

只自动释放 `submission_state=prepared` 的槽；`unknown/submitting` 无法证明未发送，必须逐槽核对，带 `remote_job_id` 的槽也会跳过。

```bash
curl -sS -X POST \
  'http://127.0.0.1:8500/api/video/resources/quarantine/release-safe' \
  -H 'Content-Type: application/json' \
  -H 'X-User-Login-Name: <管理员登录名>' \
  -d '{"confirmed":true,"reason":"确认 Pika 端没有对应任务"}'
```

`confirmed=false` 返回 400；非 `prepared` 或有 `remote_job_id` 的槽会进入 `skipped`，不会释放。接口返回 `released`/`skipped` 明细，前端应展示实际数量。

### 释放单个隔离槽

```bash
curl -sS -X POST \
  'http://127.0.0.1:8500/api/video/resources/quarantine/release' \
  -H 'Content-Type: application/json' \
  -H 'X-User-Login-Name: <管理员登录名>' \
  -d '{
    "resource_key":"pika-h3-flex-sgalng-dev-1127-01",
    "reason":"已核对 Pika 无对应任务",
    "expected_attempt_id":"从 diagnostics 复制",
    "expected_remote_job_id":null,
    "expected_submission_state":"unknown",
    "force":false
  }'
```

`expected_submission_state` 用于在事务内再次校验状态：批量接口只允许 `prepared`；单槽接口可传 `prepared`、`submitting` 或 `unknown`，但 `submitting/unknown` 必须人工确认远端没有对应任务。SQL 兜底仍只允许 `prepared`/`unknown` 并拒绝 `submitting`。状态在释放前变化时返回 409 `submission_state_mismatch`，不会清槽。有 `remote_job_id` 且未确认远端终态时同样返回 409；不要直接改成 `force=true`，先确认远端。

### 取消作业

```bash
curl -sS -X POST \
  'http://127.0.0.1:8500/api/video/jobs/<job_id>/cancel' \
  -H 'X-User-Login-Name: <管理员登录名>'
```

取消接口允许作业 owner 或管理员调用。当前路由不消费 `reason` body；需要审计原因时，请在工单/操作记录中留存。取消是尽力请求远端，槽位只在确认远端终结或管理员核对后才释放。

## 3. SQL 兜底

### 3.1 连接数据库

后端容器通常不自带 `psql`，使用 PostgreSQL 容器：

```bash
docker exec -it video-claw-postgres \
  psql -U videoclaw -d videoclaw
```

只读查询最安全。

### 3.2 查看活动槽

```sql
SELECT s.resource_key,
       s.active_attempt_id,
       s.quarantine_reason,
       a.job_id,
       a.instance_id,
       a.submission_state,
       a.remote_job_id,
       a.started_at,
       j.state AS job_state
  FROM video_resource_slots s
  LEFT JOIN video_dispatch_attempts a
    ON a.attempt_id = s.active_attempt_id
  LEFT JOIN video_dispatch_jobs j
    ON j.job_id = a.job_id
 WHERE s.active_attempt_id IS NOT NULL
 ORDER BY s.resource_key;
```

### 3.3 查看隔离槽

```sql
SELECT s.resource_key,
       s.quarantine_reason,
       a.job_id,
       a.submission_state,
       a.remote_job_id
  FROM video_resource_slots s
  LEFT JOIN video_dispatch_attempts a
    ON a.attempt_id = s.active_attempt_id
 WHERE s.quarantine_reason IS NOT NULL
 ORDER BY s.resource_key;
```

### 3.4 释放确认无远端任务的槽

仅当 `remote_job_id IS NULL` 且已经确认 Pika 端没有对应任务时使用。把 `<resource_key>` 和 `<attempt_id>` 替换为实际值。下面的事务会在锁内校验隔离状态、remote id、submission state 和目标行；任一条件不满足都会抛异常并回滚。

```sql
BEGIN;

DO $$
DECLARE
  v_resource_key text := '<resource_key>';
  v_attempt_id text := '<attempt_id>';
  v_slot record;
  v_attempt record;
BEGIN
  SELECT s.resource_key, s.active_attempt_id, s.quarantine_reason
    INTO v_slot
    FROM video_resource_slots s
    JOIN video_dispatch_attempts a
      ON a.attempt_id = s.active_attempt_id
   WHERE s.resource_key = v_resource_key
     AND s.active_attempt_id = v_attempt_id
   FOR UPDATE OF s, a;

  IF NOT FOUND THEN
    RAISE EXCEPTION 'target slot/attempt not found: %, %', v_resource_key, v_attempt_id;
  END IF;
  IF v_slot.quarantine_reason IS NULL THEN
    RAISE EXCEPTION 'slot is not quarantined: %', v_resource_key;
  END IF;

  SELECT job_id, submission_state, remote_job_id
    INTO v_attempt
    FROM video_dispatch_attempts
   WHERE attempt_id = v_attempt_id
   FOR UPDATE;

  IF NOT FOUND THEN
    RAISE EXCEPTION 'attempt not found: %', v_attempt_id;
  END IF;
  IF v_attempt.remote_job_id IS NOT NULL THEN
    RAISE EXCEPTION 'remote_job_id is present; query remote terminal state first';
  END IF;
  IF v_attempt.submission_state IS NULL
     OR v_attempt.submission_state NOT IN ('prepared', 'unknown') THEN
    RAISE EXCEPTION 'submission_state % is not releasable by this script', v_attempt.submission_state;
  END IF;

  UPDATE video_dispatch_attempts
     SET submission_state = 'terminal',
         finished_at = (EXTRACT(EPOCH FROM clock_timestamp()) * 1000)::bigint,
         error_json = '{"reason":"admin_sql_released"}'::jsonb
   WHERE attempt_id = v_attempt_id
     AND submission_state = v_attempt.submission_state;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'attempt state changed concurrently; retry after refresh';
  END IF;

  UPDATE video_dispatch_jobs
     SET state = 'failed',
         error_json = '{"error_code":"admin_sql_released","reason":"管理员核对后释放"}'::jsonb
   WHERE job_id = v_attempt.job_id
     AND state NOT IN ('succeeded', 'cancelled');

  UPDATE video_resource_slots
     SET active_attempt_id = NULL,
         token = NULL,
         boot_id = NULL,
         heartbeat_at = NULL,
         quarantine_reason = NULL
   WHERE resource_key = v_resource_key
     AND active_attempt_id = v_attempt_id;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'slot attempt changed concurrently; retry after refresh';
  END IF;
END $$;

COMMIT;
```

`prepared` 可证明尚未发送；`unknown` 仅在人工核对 Pika 端没有对应任务后才允许执行。SQL 会拒绝 `submitting`，因为该状态可能已经 POST 成功。不要对 `remote_job_id` 非空的槽执行这段 SQL。

### 3.5 查看/清除全局停用标记

```sql
SELECT key, value
  FROM schema_meta
 WHERE key = 'video_dispatch_stopped';
```

优先使用 `POST /api/video/dispatch/resume`。应急 SQL 只能删除持久标记，**当前进程的 `_stopped` 仍保持 true**；执行后还必须调用 resume 或重启后端，不能仅凭 SQL 认为已恢复派发：

```sql
DELETE FROM schema_meta WHERE key = 'video_dispatch_stopped';
```

### 3.6 查看排空标记

```sql
SELECT key, value
  FROM schema_meta
 WHERE key LIKE 'video_draining_profile:%'
    OR key LIKE 'video_draining_instance:%';
```

优先使用池/实例的 `undrain` 接口；不要直接删除标记后不检查在途作业。

### 3.7 清理测试/废弃数据

不要对生产库执行整表 `TRUNCATE`、整桶删除或 `DELETE FROM video_dispatch_jobs`。这些操作会破坏槽位账本和审计链。需要清理时先导出相关 job/attempt/slot 行，再按业务对象删除。

## 4. 推荐处理顺序

1. `GET /api/video/resources/diagnostics`；
2. 对 `remote_job_id=null` 的失败隔离槽确认 Pika 无任务；
3. `prepared` 使用批量 `release-safe`；`unknown` 使用单槽 `release` 逐条确认；
4. 再查 `GET /api/video/profiles`，确认 `state=ready`；
5. 如果仍有 `busy`，不要删除池，先看 `active_slots` 是否还被真实作业占用。

## 5. 安全边界

- 不提供任意 SQL 执行接口：它会把管理员 API 变成数据库后门；
- 批量接口只释放 `prepared`；`unknown/submitting` 必须逐槽人工核对；
- 除 `cancel` 外写操作必须带管理员身份；
- `X-User-Login-Name` 是项目既有的可信输入，管理员名单不暴露；这是项目既定边界，不要求增加新的鉴权机制；
- release 只处理槽位账本，不会删除池配置、模型配置或对象存储数据；
- 有 `remote_job_id` 的槽必须先查远端终态，`force` 只用于确认远端不可能继续运行的事故处理。