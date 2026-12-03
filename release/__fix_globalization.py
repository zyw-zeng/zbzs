import os

path = os.path.join('docs', 'backend-globalization-plan.zh-CN.md')
with open(path, 'r', encoding='utf-8') as f:
    t = f.read()

reps = [
    ('workspace_workflows', 'workspace_models'),
    ('workflow_id', 'model_id'),
    ('agent_app_id', 'model_id'),
    ('app_id', 'model_id'),
    ('workflows', 'models'),
    ('WorkflowsView', 'ModelsView'),
    ('/admin/workflows', '/admin/models'),
    ('/workflow', '/model'),
]

for a, b in reps:
    t = t.replace(a, b)

with open(path, 'w', encoding='utf-8') as f:
    f.write(t)
print('backend-globalization-plan 表名/字段名/端点已替换')
