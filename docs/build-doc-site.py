# -*- coding: utf-8 -*-
"""从核心 Markdown 文档生成单文件 HTML 文档站（docs/直播助手文档.html）。

用法：python build-doc-site.py
依赖：无（仅标准库）。HTML 运行期使用 marked + mermaid（CDN）。
"""
import html
import os

HERE = os.path.dirname(os.path.abspath(__file__))

# 顺序即文档站章节顺序。
DOCS = [
    ("ch-arch",    "架构图与交互流程",       "系统架构图与关键交互流程，快速理解整体设计",            "architecture-and-interaction.zh-CN.md"),
    ("ch-product", "产品与交互设计",         "管理员开通与管理用户、用户双端配置和统计、Android 直播与设备操作", "live-assistant-product-design.zh-CN.md"),
    ("ch-admin-web",  "管理端 Web 设计",       "平台管理员：开户、授权、分配资源（音色/工作流）、看数据",  "admin-web-design.zh-CN.md"),
    ("ch-merchant-web", "用户端 Web 设计",     "直播用户：直播配置、数据统计、复盘漏答",                "merchant-web-design.zh-CN.md"),
    ("ch-android",   "安卓端设计",             "直播用户：现场开播/停播、设备检查、共享配置",           "android-design.zh-CN.md"),
    ("ch-backend", "后端详细设计",           "当前实现依据：账户、配置、评论、播报、统计、接口及验收",  "backend-design.zh-CN.md"),
    ("ch-tech",    "技术选型",               "各层当前技术选型（后端、存储、评论源、模型、TTS、前端、Android、部署、硬件）", "tech-stack.zh-CN.md"),
    ("ch-workflow","回复决策工作流方案",     "用确定性工作流替代智能体，闭环实现、节点定义与时延预算",  "reply-workflow-design.zh-CN.md"),
    ("ch-narration","商品话术生成流程",     "商品话术生成的统一权威定义：补全核实、逐条确认、追加、音频",  "narration-generation-flow.zh-CN.md"),
    ("ch-reply","弹幕回复流程",     "弹幕回复的统一权威定义：人设、知识库 grounding、去重、不捏造",  "comment-reply-flow.zh-CN.md"),
    ("ch-roadmap", "实施计划与验收记录",     "三端交付路径、当前实现状态与验收证据",                  "implementation-roadmap.zh-CN.md"),
    ("ch-runbook", "运行手册",               "一键启动、部署、接入授权、运维命令",                    "../README.md"),
    ("ch-serial",  "USB 串口通讯协议",       "设备与 MCU 的 CDC 帧格式及 UAC 音频输入输出方向",        "串口通讯协议.md"),
    ("ch-field",   "现场联调与验收",         "房间预检、评论观察、USB 回录、送音时间与观众侧验收",     "field-acceptance.zh-CN.md"),
    ("ch-douyin",  "douyinLive 评论服务部署","固定版本、私网运行、密钥与评论能力预检",                "douyinlive-deployment.zh-CN.md"),
    ("ch-https",   "HTTPS 和 WSS 部署",      "同域 Web、Android、设备通道和私有音频的代理配置与回归",  "https-deployment.zh-CN.md"),
    ("ch-backup",  "试点备份与恢复",         "PostgreSQL 与私有 WAV 备份、恢复校验、旧场次收束",      "backup-restore.zh-CN.md"),
]

TEMPLATE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>直播助手 · 文档站</title>
<style>
  :root {
    --bg:#f2f6f3; --ink:#182f29; --muted:#50645b; --line:#dae5de;
    --surface:#fff; --accent:#175a42; --mint:#def2e4; --soft:#eef7f0;
    --caution:#824a14; --code:#0f2b22;
    --sans:"Microsoft YaHei","PingFang SC",system-ui,sans-serif;
    --mono:Consolas,"SFMono-Regular",Menlo,monospace;
  }
  *{box-sizing:border-box}
  html{scroll-behavior:smooth;scroll-padding-top:72px}
  body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.66 var(--sans)}
  a{color:var(--accent);text-underline-offset:.22em}
  [hidden]{display:none!important}

  .site-header{position:sticky;top:0;z-index:50;background:#fff;border-bottom:1px solid var(--line)}
  .header-wrap{max-width:1280px;margin:0 auto;min-height:60px;display:flex;align-items:center;gap:14px;padding:0 20px}
  .brand{display:inline-flex;align-items:center;gap:9px;font-weight:760;text-decoration:none;color:var(--ink);white-space:nowrap}
  .brand-mark{width:30px;height:30px;display:grid;place-items:center;border-radius:8px;background:var(--ink);color:#b9edcd;font-size:14px}
  .header-meta{margin-left:auto;color:var(--muted);font-size:12px;white-space:nowrap}
  .menu-btn{display:none;margin-left:auto;border:1px solid var(--line);background:#fff;border-radius:7px;padding:6px 10px;font:inherit;color:var(--ink);cursor:pointer}

  .layout{display:flex;align-items:flex-start;max-width:1280px;margin:0 auto}
  .sidebar{position:sticky;top:60px;width:252px;flex:none;height:calc(100vh - 60px);overflow-y:auto;padding:18px 12px 44px;border-right:1px solid var(--line)}
  .sidebar h4{font-size:11px;letter-spacing:.08em;color:var(--muted);margin:0 10px 8px}
  .sidebar a{display:block;padding:7px 10px;border-radius:7px;color:var(--muted);text-decoration:none;font-size:13.5px;line-height:1.35}
  .sidebar a:hover{background:var(--soft);color:var(--ink)}
  .sidebar a.active{background:var(--mint);color:var(--accent);font-weight:650}

  .main{flex:1;min-width:0;padding:26px 30px 90px}
  .home{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:12px;margin-bottom:8px}
  .idx-item{display:flex;gap:12px;padding:15px;background:#fff;border:1px solid var(--line);border-radius:12px;text-decoration:none;color:var(--ink);transition:.12s}
  .idx-item:hover{border-color:var(--accent);box-shadow:0 8px 24px #1f472514;transform:translateY(-1px)}
  .idx-no{flex:none;font-weight:760;color:var(--accent);font-size:13px;padding-top:2px;font-variant-numeric:tabular-nums}
  .idx-item strong{font-size:14.5px}
  .idx-item em{display:block;font-style:normal;color:var(--muted);font-size:12px;margin-top:3px;line-height:1.45}

  .chapter{background:#fff;border:1px solid var(--line);border-radius:14px;padding:28px 32px;margin-top:20px;box-shadow:0 10px 30px #1f47250a;overflow-wrap:break-word}
  .chapter h1{font-size:clamp(22px,3vw,30px);letter-spacing:-.03em;line-height:1.25;margin:0 0 6px;padding-bottom:14px;border-bottom:1px solid var(--line)}
  .chapter h2{font-size:21px;margin:34px 0 10px;letter-spacing:-.015em;padding-top:6px}
  .chapter h3{font-size:16.5px;margin:24px 0 8px}
  .chapter h4{font-size:14.5px;margin:18px 0 6px}
  .chapter p{margin:9px 0}
  .chapter ul,.chapter ol{margin:9px 0;padding-left:24px}
  .chapter li{margin:5px 0}
  .chapter table{border-collapse:collapse;width:100%;margin:14px 0;font-size:13.5px;line-height:1.5}
  .chapter th,.chapter td{border:1px solid var(--line);padding:7px 10px;text-align:left;vertical-align:top}
  .chapter th{background:var(--soft);font-weight:650}
  .chapter code{font-family:var(--mono);font-size:.88em;background:var(--soft);border:1px solid #e2ece5;border-radius:4px;padding:1px 5px}
  .chapter pre{background:var(--code);color:#e7f4ec;border-radius:9px;padding:14px 16px;overflow-x:auto;font-size:12.5px;line-height:1.55}
  .chapter pre code{background:none;border:0;color:inherit;padding:0}
  .chapter blockquote{margin:14px 0;padding:10px 16px;border-left:3px solid var(--accent);background:var(--soft);border-radius:0 8px 8px 0;color:#39564b}
  .chapter blockquote p{margin:0}
  .chapter hr{border:0;border-top:1px solid var(--line);margin:22px 0}
  .chapter img{max-width:100%}
  .mermaid{display:flex;justify-content:center;margin:16px 0;overflow-x:auto}
  .mermaid svg{max-width:100%;height:auto}
  .err{color:#9e3830}

  footer{padding:26px 0 60px;color:var(--muted);font-size:12.5px;border-top:1px solid var(--line);margin-top:20px}
  footer .inner{max-width:1280px;margin:0 auto;padding:0 20px;display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}

  @media(max-width:900px){
    .sidebar{display:none}
    .menu-btn{display:inline-block}
    .main{padding:18px 14px 70px}
    .chapter{padding:20px 16px}
  }
  @media print{
    .site-header,.sidebar{display:none}
    .main{padding:0}
    .chapter{box-shadow:none;border:0;page-break-inside:avoid}
  }
</style>
</head>
<body>

<header class="site-header">
  <div class="header-wrap">
    <a class="brand" href="#home"><span class="brand-mark">◈</span><span>直播助手 · 文档站</span></a>
    <span class="header-meta">%%COUNT%% 个章节 · 由 Markdown 生成</span>
    <button class="menu-btn" type="button" id="menuBtn">目录</button>
  </div>
</header>

<div class="layout">
  <nav class="sidebar" id="sidebar">
    <h4>文档目录</h4>
%%NAV%%
  </nav>

  <main class="main" id="main">
    <section class="home" id="home">
%%INDEX%%
    </section>
    <div id="chapters"></div>
  </main>
</div>

<footer><div class="inner">
  <span>直播助手 · 文档站</span>
  <span>由 docs/build-doc-site.py 从核心 Markdown 生成</span>
</div></footer>

%%BLOCKS%%

<script src="https://cdn.jsdelivr.net/npm/marked@11.2.0/marked.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/mermaid@10.9.1/dist/mermaid.min.js"></script>
<script>
(function () {
  function boot() {
    if (typeof marked === 'undefined' || typeof mermaid === 'undefined') {
      document.getElementById('chapters').innerHTML =
        '<p class="err">渲染脚本未能加载（需联网）。可直接查看 Markdown 源文件。</p>';
      return;
    }
    marked.setOptions({ gfm: true, breaks: false, mangle: false, headerIds: true });
    mermaid.initialize({
      startOnLoad: false,
      theme: 'base',
      securityLevel: 'loose',
      fontFamily: '"Microsoft YaHei","PingFang SC",system-ui,sans-serif',
      flowchart: { curve: 'basis', padding: 12, nodeSpacing: 40, rankSpacing: 44 },
      sequence: { actorMargin: 52, mirrorActors: false, boxMargin: 8, messageMargin: 26 },
      themeVariables: {
        primaryColor: '#ffffff', primaryTextColor: '#182f29', primaryBorderColor: '#175a42',
        lineColor: '#50645b', secondaryColor: '#eef7f0', tertiaryColor: '#def2e4',
        noteBkgColor: '#fcf1de', noteTextColor: '#5f4013', noteBorderColor: '#b97a2a',
        actorBkg: '#eef7f0', actorBorder: '#175a42', actorTextColor: '#182f29',
        signalColor: '#50645b', signalTextColor: '#182f29',
        labelBoxBkgColor: '#eef7f0', labelBoxBorderColor: '#175a42',
        activationBkgColor: '#def2e4', activationBorderColor: '#175a42'
      }
    });

    var host = document.getElementById('chapters');
    var templates = Array.prototype.slice.call(document.querySelectorAll('template.md-src'));
    templates.forEach(function (t) {
      var md = t.content.textContent;
      var cid = t.getAttribute('data-id');
      var sec = document.createElement('section');
      sec.className = 'chapter';
      sec.id = cid;
      sec.innerHTML = marked.parse(md);
      sec.querySelectorAll('pre code.language-mermaid').forEach(function (code) {
        var pre = code.parentElement;
        var div = document.createElement('div');
        div.className = 'mermaid';
        div.textContent = code.textContent;
        pre.replaceWith(div);
      });
      host.appendChild(sec);
    });

    var mermaidNodes = host.querySelectorAll('.mermaid');
    if (mermaidNodes.length) { mermaid.run({ nodes: mermaidNodes }); }

    var navLinks = Array.prototype.slice.call(document.querySelectorAll('.sidebar a[data-nav]'));
    var chapters = Array.prototype.slice.call(host.querySelectorAll('.chapter'));
    var observer = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) {
        if (e.isIntersecting) {
          var id = e.target.id;
          navLinks.forEach(function (a) {
            a.classList.toggle('active', a.getAttribute('data-nav') === id);
          });
        }
      });
    }, { rootMargin: '-20% 0px -70% 0px' });
    chapters.forEach(function (c) { observer.observe(c); });

    var btn = document.getElementById('menuBtn');
    var sidebar = document.getElementById('sidebar');
    btn.addEventListener('click', function () {
      if (sidebar.style.display === 'block') {
        sidebar.style.display = 'none';
      } else {
        sidebar.style.display = 'block';
        sidebar.style.position = 'fixed';
        sidebar.style.top = '60px';
        sidebar.style.left = '0';
        sidebar.style.width = 'min(78vw,280px)';
        sidebar.style.height = 'calc(100vh - 60px)';
        sidebar.style.zIndex = '45';
        sidebar.style.background = '#fff';
        sidebar.style.boxShadow = '0 18px 60px #1f472526';
      }
    });
    sidebar.addEventListener('click', function (ev) {
      if (ev.target.tagName === 'A' && window.innerWidth <= 900) { sidebar.style.display = 'none'; }
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
</script>
</body>
</html>
"""


def load(path):
    with open(os.path.join(HERE, path), "r", encoding="utf-8") as f:
        return f.read()


blocks = []
index = []
nav = []
for i, (cid, title, desc, path) in enumerate(DOCS, 1):
    md = load(path)
    blocks.append(
        '<template class="md-src" data-id="{cid}" data-title="{t}">\n{md}\n</template>'.format(
            cid=cid, t=html.escape(title), md=html.escape(md)
        )
    )
    index.append(
        '<a class="idx-item" href="#{cid}"><span class="idx-no">{n:02d}</span>'
        '<span><strong>{t}</strong><em>{d}</em></span></a>'.format(
            cid=cid, n=i, t=html.escape(title), d=html.escape(desc)
        )
    )
    nav.append('<a href="#{cid}" data-nav="{cid}">{t}</a>'.format(
        cid=cid, t=html.escape(title)
    ))

out_html = TEMPLATE.replace("%%BLOCKS%%", "\n".join(blocks))
out_html = out_html.replace("%%INDEX%%", "\n".join(index))
out_html = out_html.replace("%%NAV%%", "\n".join(nav))
out_html = out_html.replace("%%COUNT%%", str(len(DOCS)))

out_path = os.path.join(HERE, "直播助手文档.html")
with open(out_path, "w", encoding="utf-8") as f:
    f.write(out_html)
print("written:", out_path, "chapters:", len(DOCS))
