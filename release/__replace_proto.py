import os

path = 'docs/android-live-assistant-prototype.zh-CN.html'
with open(path, 'r', encoding='utf-8') as f:
    t = f.read()

n_before = t.count('工作流') + t.count('workflow') + t.count('Workflow')

# 1. 中文文案
t = t.replace('百炼应用 ID', '模型 ID')
t = t.replace('工作流', '大模型')

# 2. 英文变量名（大小写分开，保证 renderWorkflow->renderModel 等）
t = t.replace('Workflow', 'Model')
t = t.replace('workflow', 'model')

with open(path, 'w', encoding='utf-8') as f:
    f.write(t)

n_after = t.count('工作流') + t.count('workflow') + t.count('Workflow')
print(f'替换前相关词 {n_before} 处 -> 替换后 {n_after} 处')
print('剩余"工作流":', t.count('工作流'))
print('剩余"workflow":', t.count('workflow'))
