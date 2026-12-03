# 后端 `reply_action` handoff → fallback 迁移方案

> 目标：把决策动作 `reply_action` 从 `speak/handoff/ignore` 迁到 `speak/fallback/ignore`，对齐文档/原型（无「转人工」，兜底话术替代）。并新增「兜底话术」实体。

## 一、语义映射（关键）

| 现状 | 目标 | 说明 |
| --- | --- | --- |
| `handoff`（保护类：投诉/隐私/安全）| **`ignore`**（静默）| 保护类评论永远静默，不兜底 |
| `handoff`（ambiguous_faq / ambiguous_fact）| `fallback`（兜底话术）| 候选多条 |
| `handoff`（no_match）| `fallback` | 无匹配 |
| `handoff`（fact_expired）| `fallback` | 事实到期 |
| `handoff`（model_abstained / model_cancelled / model_timeout / model_evidence_changed）| `fallback` | 模型弃权/超时等 |

**核心改动点**（`reply_decisions.py:85-124` 的 `determine_reply`）：
- 第 88 行 `ReplyDecision("handoff", reason)`（`protected_comment_reason`）→ `ReplyDecision("ignore", reason)`。
- 第 97/116/120/122 行 `ReplyDecision("handoff", …)` → `ReplyDecision("fallback", …)`。

## 二、影响范围（grep 实测 55 处）

| 文件 | 改动 |
| --- | --- |
| `reply_decisions.py` | 上述语义映射 |
| `runtime.py`（184/608）| `decision="handoff"`/`reply_action="handoff"` → `"fallback"` |
| `worker.py`（230/250/427/772）| `handoff` → `fallback` |
| `comment_outcomes.py`（13/29/34/35）| OUTCOMES 枚举 + 聚合 `"handoff"` → `"fallback"` |
| `runtime_reports.py`（588）| `reply_action == "handoff"` → `"fallback"` |
| `reply_preview.py`（57/136/155）| `Literal["handoff"]` + 规则 → `fallback` |
| 测试（10 文件）| `handoff` → `fallback`；保护类断言 → `ignore` |

## 三、新增「兜底话术」实体

- 表 `fallback_replies`：`workspace_id`、`text`、`published_revision`、`enabled`、`rate_limit`（如每分钟 ≤ N 次）。
- 端点：商户 `GET/PUT /fallback`（发布/撤回）；管理员详情只读展示。
- 决策时 `fallback` → 取当前已发布兜底话术 + 限频；无兜底或超限 → 静默（`ignore`）。

## 四、执行顺序（每步可独立验证 + 跑测试）

1. 纯改名：`handoff` → `fallback`（`reply_action` 值 + 聚合 + 报告 + 预览），保护类先临时也进 `fallback`。
2. 语义：保护类（`protected_comment_reason`）→ `ignore`，同步改保护类测试断言。
3. 新增 `fallback_replies` 表 + 迁移 + 商户端点。
4. 决策引擎 `fallback` 动作接线兜底话术 + 限频。
5. 前端（Vue 商户端）加「兜底话术」配置 + Android 对齐。

## 五、风险

1. `reply_action` 是**持久化字段**（`CommentEvent.reply_action`），改值影响历史数据聚合与报告。demo 库可重建，生产需数据迁移脚本。
2. 保护类 `ignore` 与 `fallback` 的边界要准确，否则保护类评论会被错误兜底（已明确：保护类永远 `ignore`）。
3. `handoff` 语义里「人工」相关的文案/上报（`comment_outcomes` 的「其他转人工」「保护转人工」）需同步改。
