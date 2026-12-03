# 后端音色 / 大模型全局化迁移方案

> 目标：把「音色」「大模型」从**按商户维度**迁到**全局资源 + 分配关系**，对齐文档与原型（`admin-web-design.zh-CN.md` 的「音色管理 / 大模型配置」全局页 + 用户详情「能力分配」）。
> 原则：分阶段、纯新增优先、每阶段可独立验证、不改坏已跑通的后端。

## 一、现状（代码实况）

| 资源 | 现状 |
| --- | --- |
| 音色 | `voice_profiles` 表按 workspace（`workspace_id` FK，唯一约束 `(workspace_id, provider_voice_id)`），管理员经 `POST /admin/users/{id}/voice-profiles` 逐商户录入 |
| 大模型 | 只是 `live_settings.model_id`（字符串）+ `agent_provider`，按 workspace 存，无「大模型」实体 |
| 默认音色 | `live_settings.voice_profile_id` 指向本 workspace 的音色 |

## 二、目标模型

- `voice_profiles`：去掉 `workspace_id`，唯一约束改为 `provider_voice_id`（全局音色池）。
- 新增 `workspace_voice_assignments`（`workspace_id` + `voice_profile_id`，唯一对，`enabled`）——商户可用音色。
- 新增 `models`（`id`、`name`、`model_id`、`enabled`、`revision`）——全局大模型（多条）。
- 新增 `workspace_models`（`workspace_id` + `model_id`，workspace 唯一）——商户绑定大模型。
- `live_settings`：删掉 `model_id`，改由 `workspace_models` 决定；`voice_profile_id`（默认音色）指向全局池中**已分配**的音色。

## 三、迁移步骤（分阶段）

| 阶段 | 内容 | 是否破坏现有 |
| --- | --- | --- |
| 1 | 新增 `models` + `workspace_models` 表 + 迁移 | 否（纯新增）|
| 2 | 新增 `workspace_voice_assignments` 表 + 迁移 | 否 |
| 3 | 数据回填：现有 `voice_profiles` 去重并入全局池 + 回填分配表；`model_id` 迁为 `models` 记录 + 绑定 | 否（只读回填）|
| 4 | 改 `voice_profiles` 结构（去 `workspace_id`）+ 迁移 | 是（需停写窗口）|
| 5 | 删 `live_settings.model_id` | 是 |
| 6 | 新端点 + 改现有端点 + 测试 | 是 |

## 四、新端点

**管理端（全局资源）**
- `GET /admin/voices`、`POST /admin/voices`（录入：provider / provider_voice_id / label / model）
- `PATCH /admin/voices/{id}`（停用 / 恢复，`enabled`）
- `GET /admin/models`、`POST /admin/models`（录入：name / model_id）
- `PATCH /admin/models/{id}`（停用 / 恢复）

**管理端（分配，替代原逐商户录入）**
- `GET/PUT /admin/users/{id}/voice-assignments`（勾选可用音色）
- `GET/PUT /admin/users/{id}/model`（指定大模型）

**商户端**
- `GET /voice-profiles` 改为返回「已分配且启用」的音色
- `PATCH /settings` 的 `voice_profile_id` 校验改为「须在已分配集合内」

## 五、前端对应

- `VoicesView`（音色管理）→ `GET/POST /admin/voices` + `PATCH /admin/voices/{id}`
- `ModelsView`（大模型配置）→ `GET/POST /admin/models` + `PATCH /admin/models/{id}`
- `UserDetailView` 能力分配 → `GET/PUT /admin/users/{id}/voice-assignments` + `/model`

## 六、风险与注意

1. 阶段 4/5 需**停写窗口**执行迁移 + 回填，避免丢失商户现有音色/大模型配置。
2. 现有 merchant 选择音色的逻辑（`merchant.py`、`worker.py` 的 `enabled_voice`）需同步改为「从分配集合取」。
3. 现有 `admin_voice_profiles.py`（逐商户录入）在迁移后被 `voice-assignments` 端点取代，需保留过渡兼容或明确废弃。
4. 迁移要配套单元/集成测试，覆盖「分配后商户可见」「停用后默认音色被清」「撤销授权清分配」等边界。
