import glob, os, re

# 活跃文档（排除历史方案 + API 文档）
files = [
    'backend-design.zh-CN.md',
    'live-assistant-product-design.zh-CN.md',
    'admin-web-design.zh-CN.md',
    'merchant-web-design.zh-CN.md',
    'android-design.zh-CN.md',
    'architecture-and-interaction.zh-CN.md',
    'tech-stack.zh-CN.md',
    'README.md',
    'implementation-roadmap.zh-CN.md',
    'field-acceptance.zh-CN.md',
    'backend-globalization-plan.zh-CN.md',
    'realtime-sse.zh-CN.md',
]

# 短语替换（按优先级，长短语在前避免重复替换）
replacements = [
    ('百炼工作流应用', '百炼大模型 API'),
    ('百炼工作流', '百炼大模型'),
    ('工作流应用', '大模型 API'),
    ('工作流配置', '大模型配置'),
    ('工作流判定', '大模型判定'),
    ('工作流调用', '大模型调用'),
    ('工作流任务', '大模型任务'),
    ('工作流阶段', '模型阶段'),
    ('工作流生成', '大模型生成'),
    ('绑定工作流', '绑定大模型'),
    ('指定工作流', '指定大模型'),
    ('停用工作流', '停用大模型'),
    ('使用中的工作流', '使用中的大模型'),
    ('全局工作流', '全局大模型'),
    ('工作流由', '大模型由'),
    ('工作流等', '大模型等'),
    ('和工作流', '和大模型'),
    ('、工作流', '、大模型'),
]

for fname in files:
    path = os.path.join('docs', fname)
    if not os.path.exists(path):
        continue
    with open(path, 'r', encoding='utf-8') as f:
        t = f.read()
    orig = t
    for a, b in replacements:
        t = t.replace(a, b)
    if t != orig:
        with open(path, 'w', encoding='utf-8') as f:
            f.write(t)
        n = orig.count('工作流')
        print(f'{fname}: 工作流 {n} -> {t.count("工作流")}')
    else:
        print(f'{fname}: 无变化')
