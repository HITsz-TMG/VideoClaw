# 视频资源池运维操作说明

本文面向迁移/生产环境的管理员，说明如何通过外部 HTTP 接口查看和修复视频派发槽位，以及在没有管理页时的手工 SQL runbook 操作。

> 优先使用 HTTP 接口：接口会做管理员鉴权、参数版本校验和审计字段写入。直接 SQL 只建议在接口不可用、且已经确认远端任务终态时使用。
>
> 本文中的 SQL 是**手工运维 runbook，不是应用执行路径**。生产代码、后端启动和迁移都不会调用它；测试只执行独立的 SQL 副本，不会自动拿本文去操作数据库。生产代码不包含 `v_allow_unknown` 等脚本变量。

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

### 资源池配置切换被 `InFlightConfigConflict` 拒绝

现象：

- 后端日志出现 `InFlightConfigConflict: 受管实例仍有在途或未完成收尾，必须先排空`；
- 前端读取资源池失败，`GET /api/video/profiles` 返回 409；
- 甚至把 `video_profiles.yaml` 换回旧版本后仍然失败。

这不是 YAML 语法或 `short_edge` 映射错误。`load_pool_config` 已经完成解析，失败发生在写入新快照前的 `guard_pool`：只要数据库里还有受保护的 attempt，并且新池中对应实例的 `model_id / resource_key / driver / access_mode` 与旧快照不同，或实例被移除，就会拒绝替换。

典型场景：

- 从旧 H3 配置切换到 Pika 实例，旧 attempt 的 `endpoint_snapshot.instance_config.model_id` 与新实例不一致；
- 新池删除了某个实例，但旧 attempt 仍绑定该实例；
- 新池新增了 `pika-sglang-03`，但当前恢复的是只有 01/02 的旧池，03 上的 attempt 找不到实例。

处理顺序：

1. 先查 `GET /api/video/resources/diagnostics`，并确认 `active_slots` / `quarantined` 中的 attempt。
2. 需要保留旧任务时：停止新派发并排空资源池，等待 `inflight=0` 后再切换配置。
3. 旧任务可以放弃时：按本文 §3.8 强制释放所有运行任务，再恢复新的三实例池。
4. 只释放单个隔离槽时，按 §2 的 `quarantine/release` 逐条执行；不要用批量 `release-safe` 处理 `unknown`，它只会释放 `prepared`。
5. 配置成功加载后，再执行 `undrain` / `dispatch/resume`。

排查受保护 attempt 的 SQL：

```sql
SELECT a.attempt_id,
       a.instance_id,
       a.postprocess_state,
       a.endpoint_snapshot->'instance_config' AS old_instance_config,
       s.active_attempt_id
  FROM video_dispatch_attempts a
  LEFT JOIN video_resource_slots s
    ON s.active_attempt_id = a.attempt_id
 WHERE s.active_attempt_id IS NOT NULL
    OR a.postprocess_state IN
       ('download_pending', 'publish_pending', 'needs_review', 'abandoning');
```

## 2. 常用管理接口

除 `cancel` 外，所有写接口都需要管理员身份；`cancel` 允许作业 owner 或管理员调用。

| 操作 | 接口 | 说明 |
|---|---|---|
| 批量释放 prepared 隔离槽 | `POST /api/video/resources/quarantine/release-safe` | 只释放 `prepared`；跳过 unknown/submitting 和带 remote id 的槽 |
| 释放单个隔离槽 | `POST /api/video/resources/quarantine/release` | 绑定 attempt 时必须回传 `expected_attempt_id` 和 `expected_submission_state`；无 attempt 时两者可为空 |
| 取消作业 | `POST /api/video/jobs/{job_id}/cancel` | 通知远端取消；不等于立即释放 |
| 全局停用新派发 | `POST /api/video/dispatch/stop` | 只结束未发送作业，在途继续 |
| 恢复派发 | `POST /api/video/dispatch/resume` | 重新接受新作业，不补跑 |
| 池排空 | `POST /api/video/profiles/{profile_id}/drain` | 不接受新作业，等存量跑完 |
| 池恢复 | `POST /api/video/profiles/{profile_id}/undrain` | 重新接受新作业 |
| 实例排空 | `POST /api/video/instances/{instance_id}/drain` | 只阻止新派发，保留排队作业与原期限；在途作业继续核对 |
| 实例恢复 | `POST /api/video/instances/{instance_id}/undrain` | 重新接受新作业 |

注意：实例排空只阻止该实例参与新派发，所属池的排队作业保留原队列和原期限，在途作业继续核对；不会调用 `fail_profile_queued`。只有显式 `enabled=false` 整池下线，才会以 `pool_unavailable` 结束未派发项。池级 `drain` 同样只暂停新派发，不等同于整池下线。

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

绑定 attempt 且状态为 `unknown` 时，必须人工确认远端没有对应任务后显式 `force=true`：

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
    "force":true
  }'
```

绑定 attempt 且确定为 `prepared` 时，不需要 force：

```bash
curl -sS -X POST \
  'http://127.0.0.1:8500/api/video/resources/quarantine/release' \
  -H 'Content-Type: application/json' \
  -H 'X-User-Login-Name: <管理员登录名>' \
  -d '{
    "resource_key":"pika-h3-flex-sgalng-dev-1127-01",
    "reason":"确认尚未发送",
    "expected_attempt_id":"从 diagnostics 复制",
    "expected_remote_job_id":null,
    "expected_submission_state":"prepared",
    "force":false
  }'
```

`expected_submission_state` 用于在事务内再次校验状态：绑定 attempt 时必传，批量接口只允许 `prepared`；单槽接口可传 `prepared`、`submitting` 或 `unknown`，但 `submitting/unknown` 必须人工确认远端没有对应任务，否则返回 409 `manual_confirmation_required`。

无 attempt 的隔离槽只清槽，`expected_attempt_id` / `expected_submission_state` 可省略或传 `null`；当前 UI 传 `null/null/false`：

```bash
curl -sS -X POST \
  'http://127.0.0.1:8500/api/video/resources/quarantine/release' \
  -H 'Content-Type: application/json' \
  -H 'X-User-Login-Name: <管理员登录名>' \
  -d '{
    "resource_key":"pika-h3-flex-sgalng-dev-1127-01",
    "reason":"远端已终结，槽只剩隔离标记",
    "expected_attempt_id":null,
    "expected_submission_state":null,
    "expected_remote_job_id":null,
    "force":false
  }'
```

状态在释放前变化时返回 409 `submission_state_mismatch`，不会清槽。有 `remote_job_id` 时，必须先确认远端终态并回传匹配的 `expected_remote_job_id`：缺失返回 `expected_remote_required`，不匹配返回 `remote_job_mismatch`。即使 remote id 匹配，只要 `submission_state` 不是 `terminal/cancelled`，仍须显式 `force=true`：其中 `submitting/unknown` 先返回 `manual_confirmation_required`，其他非终态返回 `remote_unconfirmed`；`force` 不能替代 `expected_remote_job_id`。SQL runbook 仍只允许 `prepared`/`unknown` 并拒绝 `submitting`。

### 取消作业

```bash
curl -sS -X POST \
  'http://127.0.0.1:8500/api/video/jobs/<job_id>/cancel' \
  -H 'X-User-Login-Name: <管理员登录名>'
```

取消接口允许作业 owner 或管理员调用。当前路由不消费 `reason` body；需要审计原因时，请在工单/操作记录中留存。取消是尽力请求远端，槽位只在确认远端终结或管理员核对后才释放。

### 独占 / 共享实例与 metrics

`video_instances[].access_mode` 支持：

- `exclusive`：调度器认为该实例只由本系统使用，依据本地独占账本放行；
- `shared`：实例可能被外部使用，必须有可用的 idle 观测，不能只凭本地空槽派发。

两种模式都可以加入同一个资源池，不需要单独的“共享池”类型；改 `video_instances[].access_mode` 即可。

资格检查的差异：

- `shared` 必须通过 SGLang metrics 的 idle/queue 观测，没有 metrics 时返回 `readonly_check_failed`（缺 `metrics` / `sync_coverage`），禁止共享派发。
- `exclusive` 在真正的独占实例上允许管理员显式声明 `exclusive_declaration=true` 后，没有可用 metrics 也完成只读资格检查；资格证据的 `unverified` 会记录 `metrics`。这不是把 unknown 当成 idle，而是接受独占账本 + 管理员声明。
- 前端「资格检查」按钮只对 `access_mode=exclusive` 弹出“是否独占实例”的确认；确认后才会发送 `exclusive_declaration=true`。`shared` 不弹该确认，仍按 metrics 检查，因此不要用共享实例去点“确认独占”。
- 如果远程 Pika/SGLang 没有 metrics，请把实例声明为 `exclusive`，且只用于确认由本系统独占的 GPU；不要为了通过检查，把仍被其他系统使用的实例声明为 exclusive。

SGLang Cookbook 主要提供 `POST /v1/videos`、`GET /v1/videos/{id}`、`GET /v1/videos/{id}/content` 等视频接口，并不保证存在 metrics 或完整 jobs 列表。没有 metrics 时，shared 模式不能安全判定外部 idle；exclusive 模式是当前支持的无 metrics 路径。

无 metrics 的独占实例配置示例：

```yaml
video_instances:
- instance_id: pika-sglang-01
  model_id: pika-h3-flex-30050
  resource_key: pika-h3-flex-sgalng-dev-1127-01
  access_mode: exclusive
  enabled: true
  driver: sglang_async
  probe:
    kind: sglang_diffusion
    jobs_url: http://53.192.56.195:30050/v1/videos
    metrics_url: ''
    labels:
      role: monolithic
      replica: '*'
```

`probe.labels.role` 必须与 `/metrics` 实际标签一致；`replica` 支持三种写法：

- 精确值，例如 `tcp://127.0.0.1:5595`；
- 通配符，例如 `tcp://127.0.0.1:*`；
- `'*'` 或留空，按 role 匹配。

Pika-H3-Flex 的 `replica` 是内部地址，端口每次部署可能变化，因此建议使用 `'*'`。如果同一 role 下匹配到多个 replica，探针会按歧义拒绝，不能把多个副本的计数混在一起。

保存后重新加载资源池，点击「资格检查」并在确认框中选择“确认独占实例”。如果 `access_mode` 仍是 `shared`，即使使用同一个确认框也不会跳过 metrics 检查。

## 3. 手工 SQL runbook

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

仅当 `remote_job_id IS NULL` 且已经确认 Pika 端没有对应任务时使用。把 `<resource_key>` 替换为实际值；绑定 attempt 时把 `v_attempt_id` 改为实际 ID，无 attempt 时保持 `NULL`。下面的事务在锁内校验隔离状态、attempt 绑定、remote id、submission state 和目标行；任一条件不满足都会抛异常并回滚。

```sql
BEGIN;

DO $$
DECLARE
  v_resource_key text := '<resource_key>';
  -- 无 attempt 时保持 NULL；绑定 attempt 时改为实际 attempt_id。
  v_attempt_id text := NULL;
  -- unknown 只有在人工核对远端无任务后才改为 true；prepared 保持 false。
  v_allow_unknown boolean := false;
  v_slot record;
  v_attempt record;
  v_job_id text;
BEGIN
  SELECT s.resource_key, s.active_attempt_id, s.quarantine_reason
    INTO v_slot
    FROM video_resource_slots s
   WHERE s.resource_key = v_resource_key
   FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'target slot not found: %', v_resource_key;
  END IF;
  IF v_slot.quarantine_reason IS NULL THEN
    RAISE EXCEPTION 'slot is not quarantined: %', v_resource_key;
  END IF;
  IF v_slot.active_attempt_id IS DISTINCT FROM v_attempt_id THEN
    RAISE EXCEPTION 'slot attempt mismatch: %, %', v_resource_key, v_attempt_id;
  END IF;

  IF v_attempt_id IS NULL THEN
    UPDATE video_resource_slots
       SET active_attempt_id = NULL,
           token = NULL,
           boot_id = NULL,
           heartbeat_at = NULL,
           quarantine_reason = NULL
     WHERE resource_key = v_resource_key
       AND active_attempt_id IS NULL
       AND quarantine_reason IS NOT NULL;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'unbound slot changed concurrently; retry after refresh';
    END IF;
  ELSE
    SELECT a.job_id INTO v_job_id
      FROM video_dispatch_attempts a
     WHERE a.attempt_id = v_attempt_id;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'attempt not found: %', v_attempt_id;
    END IF;
    PERFORM job_id FROM video_dispatch_jobs WHERE job_id = v_job_id FOR UPDATE;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'job not found: %', v_job_id;
    END IF;

    SELECT job_id, submission_state, remote_job_id
      INTO v_attempt
      FROM video_dispatch_attempts
     WHERE attempt_id = v_attempt_id
     FOR UPDATE;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'attempt not found: %', v_attempt_id;
    END IF;
    IF v_attempt.job_id IS DISTINCT FROM v_job_id THEN
      RAISE EXCEPTION 'attempt job mismatch: %', v_attempt_id;
    END IF;
    IF v_attempt.remote_job_id IS NOT NULL THEN
      RAISE EXCEPTION 'remote_job_id is present; query remote terminal state first';
    END IF;
    IF v_attempt.submission_state IS NULL
       OR v_attempt.submission_state NOT IN ('prepared', 'unknown') THEN
      RAISE EXCEPTION 'submission_state % is not releasable by this script', v_attempt.submission_state;
    END IF;
    IF v_attempt.submission_state = 'unknown' AND NOT v_allow_unknown THEN
      RAISE EXCEPTION 'unknown requires explicit manual confirmation';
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
       AND active_attempt_id = v_attempt_id
       AND quarantine_reason IS NOT NULL;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'slot attempt changed concurrently; retry after refresh';
    END IF;
  END IF;
END $$;

COMMIT;
```

`prepared` 可证明尚未发送；`unknown` 仅在人工核对 Pika 端没有对应任务后，把 `v_allow_unknown` 改为 `true` 才允许执行。SQL 会拒绝 `submitting`，因为该状态可能已经 POST 成功；不要对 `remote_job_id` 非空的槽执行这段 SQL。无 attempt 时 `v_attempt_id` 保持 `NULL`，只对仍为空的 slot 做条件清理，不访问 job/attempt。锁顺序仍为 `slot -> job -> attempt`（无 attempt 分支只锁 slot）。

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

### 3.8 强制释放全部运行任务（仅迁移/废弃环境）

> **高风险**：本节会把所有未终态 attempt 标为 `terminal`，把所有未成功/未取消 job 标为 `failed`，并清空所有活动槽和隔离标记。远端 Pika 任务可能仍在运行并继续占用 GPU；本操作不会取消远端任务。仅在迁移、测试或已确认旧任务可丢弃时使用，执行前先备份三张表。

1. 先停止新派发：

```bash
curl -sS -X POST \
  'http://127.0.0.1:8500/api/video/dispatch/stop' \
  -H 'X-User-Login-Name: <管理员登录名>'
```

2. 备份数据库（示例）：

```bash
docker exec -it video-claw-postgres \
  pg_dump -U videoclaw -d videoclaw \
  -t video_dispatch_jobs \
  -t video_dispatch_attempts \
  -t video_resource_slots \
  > /tmp/video-dispatch-before-force-release.sql
```

3. 在一个事务中强制收口所有受保护 attempt、未终态 job 和槽位：

```sql
BEGIN;

LOCK TABLE video_resource_slots, video_dispatch_attempts, video_dispatch_jobs
  IN EXCLUSIVE MODE;

CREATE TEMP TABLE vc_force_release_attempts ON COMMIT DROP AS
SELECT a.attempt_id, a.job_id
  FROM video_dispatch_attempts a
 WHERE a.submission_state NOT IN ('terminal', 'cancelled')
    OR a.postprocess_state IN
       ('download_pending', 'publish_pending', 'needs_review', 'abandoning');

UPDATE video_dispatch_attempts a
   SET submission_state = 'terminal',
       finished_at = (EXTRACT(EPOCH FROM clock_timestamp()) * 1000)::bigint,
       postprocess_state = 'discarded',
       error_json = '{"reason":"admin_force_release_all"}'::jsonb
 WHERE a.attempt_id IN (SELECT attempt_id FROM vc_force_release_attempts);

UPDATE video_dispatch_jobs j
   SET state = 'failed',
       error_json = '{"error_code":"admin_force_release_all","reason":"管理员强制释放全部运行任务"}'::jsonb
 WHERE j.job_id IN (SELECT job_id FROM vc_force_release_attempts)
   AND j.state NOT IN ('succeeded', 'cancelled');

UPDATE video_resource_slots
   SET active_attempt_id = NULL,
       token = NULL,
       boot_id = NULL,
       heartbeat_at = NULL,
       quarantine_reason = NULL
 WHERE active_attempt_id IS NOT NULL
    OR quarantine_reason IS NOT NULL;

COMMIT;
```

4. 重启后端，清除进程内的派发状态，再恢复开关：

```bash
docker compose restart backend

curl -sS -X POST \
  'http://127.0.0.1:8500/api/video/dispatch/resume' \
  -H 'X-User-Login-Name: <管理员登录名>'
```

如果之前排空过池或实例，还需要调用 `undrain`。随后重新加载 `video_profiles.yaml`，确认 `GET /api/video/resources/diagnostics` 的 `inflight=0`，且 `GET /api/video/profiles` 返回 200。

不要用 `DELETE FROM video_dispatch_jobs` 或删除 attempt 行代替本节；保留 job/attempt 行和错误原因，便于审计与后续排查。

## 4. 推荐处理顺序

1. `GET /api/video/resources/diagnostics`；
2. 对 `remote_job_id=null` 的失败隔离槽确认 Pika 无任务；
3. `prepared` 使用批量 `release-safe`；`unknown` 使用单槽 `release` 逐条确认；
4. 如果 `/api/video/profiles` 仍因池配置切换返回 409，按 §1 的受保护 attempt 查询确认冲突；旧任务可放弃时按 §3.8 强制释放；
5. 再查 `GET /api/video/profiles`，确认 `state=ready`；
6. 如果仍有 `busy`，不要删除池，先看 `active_slots` 是否还被真实作业占用。

## 5. 安全边界

- 不提供任意 SQL 执行接口：它会把管理员 API 变成数据库后门；
- 批量接口只释放 `prepared`；`unknown/submitting` 必须逐槽人工核对；
- 除 `cancel` 外写操作必须带管理员身份；
- `X-User-Login-Name` 是项目既有的可信输入，管理员名单不暴露；这是项目既定边界，不要求增加新的鉴权机制；
- release 只处理槽位账本，不会删除池配置、模型配置或对象存储数据；
- 有 `remote_job_id` 的槽必须先查远端终态，`force` 只用于确认远端不可能继续运行的事故处理。