import json

with open(r'E:\ai\zbzs\release\__canvas_now.json', 'r', encoding='utf-8') as f:
    j = json.load(f)

nodes = {n['id']: n for n in j['nodes']}
start = nodes['Start_cO8c']
llm = nodes['LLM_vwWp']
script = nodes['Script_Uvwb']
end = nodes['End_WzWt']

# ============ 1. 开始节点：product、fact、position ============
start['config']['outputParams'] = [
    {'key': 'product', 'type': 'String', 'desc': '商品名称'},
    {'key': 'fact', 'type': 'String', 'desc': '商品事实/卖点'},
    {'key': 'position', 'type': 'Number', 'desc': '话术序号(1-15)'},
]
ui = json.loads(start['config']['nodeParam']['triggerList'][0]['uiConfig'])
ui['inputParams'] = [
    {'key': 'product', 'type': 'String', 'desc': '商品名称'},
    {'key': 'fact', 'type': 'String', 'desc': '商品事实/卖点'},
    {'key': 'position', 'type': 'Number', 'desc': '话术序号(1-15)'},
]
start['config']['nodeParam']['triggerList'][0]['uiConfig'] = json.dumps(ui, ensure_ascii=False)

# ============ 2. 大模型提示词：一场完整直播话术 ============
prompt = (
    "你是专业的电商直播带货主播。根据商品名、商品事实和话术序号，写出一场完整直播的话术（从开场到收尾完整走一遍）。\n\n"
    "- 商品名：${开始/product}\n"
    "- 商品事实：${开始/fact}\n"
    "- 话术序号：第 ${开始/position} 场（共 15 场，每场从不同角度切入，避免重复）\n\n"
    "严格规则：\n"
    "1. 写一段完整、连贯、口语化的直播话术（约 80-150 字），像真人主播做一场短直播：开场欢迎 → 介绍卖点 → 优惠 → 催单 → 收尾。\n"
    "2. 在话术文本里直接嵌入情绪标签：开场用 [excited]，卖点用 [amazed]，优惠/催单用 [excited]，收尾用自然语气（不加标签）。标签作用于其后的文本直到下一个标签。\n"
    "3. 只基于给定事实表达，不新增事实、不虚构、不报具体价格数字、不碰库存/售后承诺。\n"
    "4. 每场从不同角度切入（第1场整体介绍、第2场侧重设计、第3场侧重使用场景……），15 场不重复。\n"
    "5. 只输出 JSON，不要解释、不要 Markdown 代码块。\n\n"
    "输出格式（严格 JSON）：\n"
    '{"text": "[excited]开场欢迎... [amazed]介绍卖点... [excited]催单..."}'
)
llm['config']['nodeParam']['sysPromptContent'] = prompt
llm['config']['inputParams'] = []

# ============ 3. 脚本节点：校验 text ============
script['config']['inputParams'] = [
    {'key': 'result', 'type': 'String', 'valueFrom': 'refer', 'value': '${大模型1/result}'},
]
script['config']['outputParams'] = [
    {'key': 'text', 'type': 'String', 'desc': '完整直播话术文本(含情绪标签)'},
]
script['config']['nodeParam']['scriptContent'] = (
    'function main(params) {\n'
    '  const raw = params.result || "";\n'
    '  let obj;\n'
    '  try { obj = typeof raw === "string" ? JSON.parse(raw) : raw; } catch (e) { obj = null; }\n'
    '  const text = String((obj && obj.text) || "").slice(0, 300);\n'
    '  return { text: text };\n'
    '}'
)

# ============ 4. 结束节点：输出 text ============
end['config']['nodeParam']['outputType'] = 'text'
end['config']['nodeParam']['textTemplate'] = '${脚本1/text}'
end['config']['nodeParam']['jsonParams'] = []
end['config']['outputParams'] = [
    {'key': 'text', 'type': 'String', 'desc': '完整直播话术'},
]

with open(r'E:\ai\zbzs\release\__canvas_single.json', 'w', encoding='utf-8') as f:
    json.dump(j, f, ensure_ascii=True, indent=2)

print('OK')
print('开始变量:', json.dumps(start['config']['outputParams'], ensure_ascii=False))
print('提示词前80:', prompt[:80])
print('结束输出:', json.dumps(end['config']['nodeParam']['jsonParams'], ensure_ascii=False))
