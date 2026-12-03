import subprocess, json, os

env = dict(os.environ)
env.update({
    'BAILIAN_CALLER_TYPE': 'agent',
    'BAILIAN_CALLER_NAME': 'codex',
    'BAILIAN_SKILL_NAME': 'bailian-cli',
    'BAILIAN_SKILL_VERSION': '2.16.0',
})

biz = json.dumps({"product": "轻行椅", "fact": "轻量便携，可折叠，含收纳袋，适合露营", "position": 1}, ensure_ascii=True)
cmd = ['bl.cmd', 'flow-agent', 'call', '--app-id', 'ea161d51b8e54e17a20c9ea7a8d4c0f0',
       '--prompt', 'generate', '--biz-params', biz, '--output', 'json']

r = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding='utf-8')
print('EXIT', r.returncode)
print('STDOUT:', r.stdout[:3000])
if r.stderr:
    print('STDERR:', r.stderr[:1500])
