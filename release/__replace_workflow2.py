import os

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
    'reply-workflow-design.zh-CN.md',
]

for fname in files:
    path = os.path.join('docs', fname)
    if not os.path.exists(path):
        continue
    with open(path, 'r', encoding='utf-8') as f:
        t = f.read()
    n = t.count('工作流')
    t = t.replace('工作流', '大模型')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(t)
    print(f'{fname}: 剩余工作流 {n} 处已替换')
