import os

files = [
    'backend-design.zh-CN.md',
    'live-assistant-product-design.zh-CN.md',
    'admin-web-design.zh-CN.md',
    'merchant-web-design.zh-CN.md',
    'implementation-roadmap.zh-CN.md',
    'field-acceptance.zh-CN.md',
    'backend-globalization-plan.zh-CN.md',
]

reps = [
    ('百炼应用 ID', '模型 ID'),
    ('应用 ID', '模型 ID'),
    ('百炼应用调用', '百炼大模型调用'),
    ('百炼应用 ', '百炼大模型 '),
]

for fname in files:
    path = os.path.join('docs', fname)
    if not os.path.exists(path):
        continue
    with open(path, 'r', encoding='utf-8') as f:
        t = f.read()
    n = t.count('应用 ID') + t.count('应用调用')
    for a, b in reps:
        t = t.replace(a, b)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(t)
    print(f'{fname}: 应用ID/应用调用 共 {n} 处处理')
