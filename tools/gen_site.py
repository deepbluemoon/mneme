"""Generate the GitHub Pages site and LLM text files from README.md, README.ko.md, docs/USAGE.md and pyproject.toml.

Run from anywhere:  python3 tools/gen_site.py
Writes: docs/index.html, docs/ko/index.html, llms.txt, docs/llms.txt, docs/llms-full.txt, docs/sitemap.xml (no lastmod, so the same inputs give the same output).
The version comes from pyproject.toml. Static files (og.png, icon.png, robots.txt, 404.html) are kept as they are.
"""
import html, json, posixpath, re, pathlib, tomllib

ROOT = pathlib.Path(__file__).resolve().parent.parent
BASE = 'https://deepbluemoon.github.io/mneme/'
REPO = 'https://github.com/deepbluemoon/mneme'
VER = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))['project']['version']
SKILLS = 'https://skills.sh/deepbluemoon/mneme/mneme'
e = html.escape

def core_block(readme):
    t = (ROOT / readme).read_text(encoding='utf-8')
    m = re.search(r'```text\n(<mneme-context.*?</mneme-context>(?:\nFull Core:[^\n]*)?)\n```', t, re.S)
    return m.group(1)

def code(s):  # `x` → <code>x</code> (이미 escape된 문자열에)
    return re.sub(r'`([^`]+)`', r'<code>\1</code>', s)

L = {
 'en': dict(
  path='', lang='en', other='ko/', other_label='한국어',
  title='mneme — persistent memory for Claude Code and Codex',
  desc='mneme is persistent memory for Claude Code, Codex, and other AI coding agents. It keeps your prompts in local SQLite, summarizes them per project, and gives each new session a short Core. Open source, MIT, no server.',
  h1='Persistent memory for Claude Code, Codex, and other AI coding agents',
  lede='mneme is persistent memory for Claude Code and Codex. It records the prompts you type in Claude Code, Codex, Cursor, and agy into one local SQLite store, summarizes them per project into decisions, requirements, and solved problems, and Claude Code and Codex receive it automatically when a session starts (other agents can fetch it through the CLI or MCP). You stop re-explaining your stack, your rules, and where you left off. A local MCP memory server lets agents search older prompts when they need details.',
  nav=[('install', 'Install'), ('after', 'What happens'), ('why', 'Why mneme'), ('example', 'Example'), ('faq', 'FAQ')],
  install_h='Install in 30 seconds',
  before='<strong>Before installing.</strong> Installing a plugin or hook consents to history import on first session start. The standalone skill asks once before installing the CLI or running setup. Set `MNEME_IMPORT_HISTORY=off` before first launch to skip history import, or `MNEME_CAPTURE=off` to stop capture and skip skill setup. Core, retrieved records, and records selected for compaction go to the models you use.',
  cc='<strong>Claude Code</strong> — run these two commands in order inside Claude Code.',
  cx='<strong>Codex</strong>', cli='<strong>CLI only</strong>',
  other_inst='Other ways to install (Skills CLI, Cursor and manual hooks, Windows, desktop apps and IDEs): <a href="{r}/blob/main/docs/INSTALL.md">docs/INSTALL.md</a>.',
  after_h='What happens after you install',
  after=[('Collected', 'the prompts you type and the instructions one agent sends another (for example, Claude Code subagent prompts), not the agents\' replies. History import also keeps the paths of files the agent created, edited, moved, or deleted. Everything goes into a local SQLite store. Known secret patterns are redacted before writing. The first session also imports earlier prompts from supported tools.'),
         ('Sent to a model', 'in Claude Code and Codex, each new session starts with a short Core in its context. Records chosen for summarizing go to your summarizer, `claude -p` by default. mneme runs no server of its own.'),
         ('Turn it off', 'start the agent with `MNEME_CAPTURE=off` to stop capture or `MNEME_IMPORT_HISTORY=off` to skip history import. Hide records with `mneme forget` and restore them with `mneme forget --undo`.')],
  first='At the first session after installation, if the store has no summary yet, the imported history has at least 20,000 uncompacted tokens, and there are settled records to summarize, mneme runs a one-time first compaction. It sends most settled records to your summarizer (by default, `claude -p` under your Claude account) and uses input tokens. In one measured example, about 2,300 records used 180,000 input tokens across 11 calls. Later compactions run when uncompacted history exceeds 400,000 tokens. Set `MNEME_COMPACT=off` before launching the agent to disable automatic compaction.',
  why_h='Why mneme',
  why_head=['', 'Built-in agent memory', 'Hand-written CLAUDE.md / AGENTS.md', 'mneme'],
  why=[['Across agents', 'Usually one tool', 'Per repository, copied by hand', 'Claude Code, Codex, Cursor, and agy share one store'],
       ['What is stored', 'Varies by tool', 'What you remember to write', 'Your prompts and agent-to-agent instructions, plus file paths, not full transcripts'],
       ['Where it lives', 'Managed by the vendor', 'Your repository', 'Local SQLite, zero dependencies, no server'],
       ['Project history', 'Varies', 'Only if you keep editing it', 'Per-project summaries that accumulate decisions and solved problems'],
       ['Undo and rebuild', 'Varies', 'Git history', '`mneme forget` / `--undo`, and `mneme rebuild` from the raw inbox']],
  ex_h='Before and after',
  ex_p='<strong>Without mneme</strong>, every new session starts from zero: you re-explain your stack, your rules, and where you left off. <strong>With mneme</strong>, the agent receives a block like this at session start: your working style, the current project\'s history, and your latest prompts. The example uses made-up projects.',
  readme='README.md',
  faq_h='FAQ',
  faq=[('Does mneme send my prompts anywhere?', 'mneme has no server of its own, and records are stored in a local SQLite store. The Core given to a session and records an agent retrieves through MCP are read by that agent\'s model. Records selected for summarizing go to your configured summarizer, `claude -p` by default.'),
       ('Can I use it with both Claude Code and Codex?', 'Yes. Install the plugin in each. Both write to the same store, so work started in Claude Code continues in Codex with the same context.'),
       ('How do I turn it off or delete something?', '`MNEME_CAPTURE=off` stops capture for that session and `MNEME_IMPORT_HISTORY=off` skips history import. `mneme forget` hides selected records and `mneme forget --undo` restores them. Originals are kept, so hidden records can come back.'),
       ('How many tokens does it use?', 'The Core injected at session start is short: up to about 2,500 estimated tokens in Codex and 10,000 UTF-16 code units in Claude Code. The full Core that an agent requests with `mneme context` or MCP has a default estimated budget of 6,000 tokens (`cloud`) or 3,000 (`local`). After a conversation compaction, only the short Core is injected again. The first compaction after installation sends imported history to your summarizer once (see Install).'),
       ('Which tools are supported?', 'Claude Code and Codex: history import, live capture through hooks, and Core at session start. Cursor: history import, live capture, and Core through MCP. agy, VS Code Chat, and Copilot CLI: incremental import and Core through MCP.')],
  links_h='Links', gh='Source on GitHub', sk='mneme on skills.sh', ins='Install guide', lic='MIT license',
  foot='Open source under the MIT license. mneme stores records on your device.'),
 'ko': dict(
  path='ko/', lang='ko', other='../', other_label='English',
  title='mneme — Claude Code·Codex를 위한 지속 메모리',
  desc='mneme는 Claude Code·Codex 등 AI 코딩 에이전트를 위한 지속 메모리입니다. 프롬프트를 내 컴퓨터의 SQLite에 모아 프로젝트별로 요약하고, 새 세션마다 짧은 Core로 넣어 줍니다. MIT 오픈소스, 서버 없음.',
  h1='Claude Code·Codex 등 AI 코딩 에이전트를 위한 지속 메모리',
  lede='mneme는 AI 코딩 에이전트가 세션이 바뀌어도 맥락을 유지하게 해 줍니다. Claude Code, Codex, Cursor, agy에 입력한 프롬프트를 내 컴퓨터의 SQLite 하나에 모으고, 프로젝트별로 결정·요구사항·해결한 문제를 요약합니다. Claude Code와 Codex는 세션을 시작할 때 이 맥락을 자동으로 받고, 다른 에이전트는 CLI나 MCP로 불러옵니다. 오래된 내용이 필요하면 에이전트가 로컬 MCP 서버로 직접 찾아봅니다.',
  nav=[('install', '설치'), ('after', '설치하면'), ('why', '왜 mneme'), ('example', '예시'), ('faq', '자주 묻는 질문')],
  install_h='30초 설치',
  before='<strong>설치 전 확인.</strong> 플러그인·훅 설치는 첫 세션에서 과거 기록을 가져오는 데 동의한 것으로 봅니다. 스킬만 설치하면 CLI 설치나 setup 실행 전에 한 번 동의를 묻습니다. 과거 기록을 끄려면 첫 실행 전 `MNEME_IMPORT_HISTORY=off`를 설정하세요. `MNEME_CAPTURE=off`는 전체 수집과 스킬 설정을 건너뜁니다. Core·조회 결과·압축 대상 원본은 사용하는 모델로 전달됩니다.',
  cc='<strong>Claude Code</strong> — Claude Code에서 아래 두 명령을 순서대로 실행합니다.',
  cx='<strong>Codex</strong>', cli='<strong>CLI만 설치</strong>',
  other_inst='다른 설치 방법(통합 스킬 CLI, Cursor·직접 훅 설정, Windows, 데스크톱 앱·IDE): <a href="{r}/blob/main/docs/INSTALL.ko.md">docs/INSTALL.ko.md</a>.',
  after_h='설치하면 무엇이 일어나나',
  after=[('모으는 것', '내가 입력한 프롬프트와 한 에이전트가 다른 에이전트에 보낸 지시(예: Claude Code 하위 에이전트 지시). 에이전트 답변은 모으지 않습니다. 기록 가져오기는 에이전트가 만들거나 고치거나 옮기거나 지운 파일 경로도 남깁니다. 모두 내 컴퓨터의 SQLite에 저장하고, 알려진 비밀값은 저장 전에 가립니다. 첫 세션에는 지원 도구의 과거 프롬프트도 가져옵니다.'),
         ('모델로 가는 것', 'Claude Code와 Codex에서는 새 세션마다 짧은 Core가 맥락에 들어갑니다. 요약할 기록은 설정한 요약기(기본 `claude -p`)로 갑니다. mneme 자체 서버는 없습니다.'),
         ('끄는 법', '`MNEME_CAPTURE=off`로 에이전트를 시작하면 수집하지 않고, `MNEME_IMPORT_HISTORY=off`면 과거 기록을 가져오지 않습니다. 기록은 `mneme forget`으로 가리고 `mneme forget --undo`로 되살립니다.')],
  first='설치 뒤 첫 세션에서 저장소에 아직 요약이 없고, 가져온 기록의 미압축 분량이 2만 토큰 이상이며 요약할 정착 기록이 있으면 첫 압축이 한 번 실행됩니다. 정착 구간을 지난 기록 대부분을 내 계정의 요약기(기본 `claude -p`)로 보내 입력 토큰을 씁니다. 실측 예시로 기록 약 2,300건에 입력 약 18만 토큰과 요약기 호출 11회가 들었습니다. 이후에는 미압축 기록이 40만 토큰을 넘을 때마다 압축합니다. 에이전트 시작 전에 `MNEME_COMPACT=off`를 설정하면 자동 압축을 끌 수 있습니다.',
  why_h='왜 mneme인가',
  why_head=['', '에이전트 내장 메모리', '손으로 쓰는 CLAUDE.md / AGENTS.md', 'mneme'],
  why=[['여러 에이전트', '보통 도구 하나', '저장소마다 손으로 복사', 'Claude Code·Codex·Cursor·agy가 한 저장소 공유'],
       ['저장하는 것', '도구마다 다름', '기억해서 적은 것', '내 프롬프트와 에이전트 간 지시, 파일 경로. 대화 전체가 아님'],
       ['저장 위치', '업체가 관리', '저장소', '로컬 SQLite, 의존성 0, 서버 없음'],
       ['프로젝트 이력', '도구마다 다름', '계속 고쳐 써야 함', '프로젝트별 요약에 결정·문제-해결이 쌓임'],
       ['지우기·되돌리기', '도구마다 다름', 'git 기록', '`mneme forget` / `--undo`, 원본에서 `mneme rebuild`']],
  ex_h='설치 전과 후',
  ex_p='<strong>mneme가 없으면</strong> 새 세션마다 처음부터 시작합니다. 쓰는 기술, 지켜야 할 규칙, 어디까지 했는지를 다시 설명해야 합니다. <strong>mneme가 있으면</strong> 에이전트가 세션을 시작할 때 아래 같은 블록을 받습니다. 내 작업 방식, 지금 프로젝트의 흐름, 최근 프롬프트입니다. 예시의 프로젝트는 지어낸 것입니다.',
  readme='README.ko.md',
  faq_h='자주 묻는 질문',
  faq=[('내 프롬프트를 어딘가로 보내나요?', 'mneme 자체 서버는 없고, 기록은 내 컴퓨터의 SQLite에 저장합니다. 세션에 넣는 Core와 에이전트가 MCP로 찾아본 기록은 그 에이전트의 모델이 읽습니다. 요약할 기록은 설정한 요약기(기본 `claude -p`)로 전달됩니다.'),
       ('Claude Code와 Codex에서 같이 쓸 수 있나요?', '네. 각각 플러그인을 설치하면 같은 저장소에 씁니다. Claude Code에서 하던 일을 Codex에서 같은 맥락으로 이어 갑니다.'),
       ('어떻게 끄거나 지우나요?', '`MNEME_CAPTURE=off`는 그 세션의 수집을 끄고, `MNEME_IMPORT_HISTORY=off`는 과거 기록 가져오기를 건너뜁니다. `mneme forget`으로 고른 기록을 가리고 `mneme forget --undo`로 되살립니다. 원본은 남아 있어 되살릴 수 있습니다.'),
       ('토큰을 얼마나 쓰나요?', '세션 시작 때 자동으로 넣는 Core는 짧습니다. Codex는 추정 2,500토큰, Claude Code는 UTF-16 코드 단위 10,000개까지입니다. 에이전트가 `mneme context`나 MCP로 부르는 전체 Core의 기본 추정 예산은 6,000토큰(`cloud`), 3,000토큰(`local`)입니다. 대화 압축 뒤에는 짧은 Core만 다시 넣습니다. 설치 뒤 첫 압축은 가져온 기록을 요약기로 한 번 보냅니다(설치 절 참고).'),
       ('어떤 도구를 지원하나요?', 'Claude Code와 Codex는 과거 기록 가져오기, 훅 실시간 수집, 세션 시작 Core를 지원합니다. Cursor는 가져오기와 실시간 수집, MCP로 Core를 씁니다. agy, VS Code Chat, Copilot CLI는 증분 가져오기와 MCP로 Core를 씁니다.')],
  links_h='링크', gh='GitHub 소스', sk='skills.sh의 mneme', ins='설치 안내', lic='MIT 라이선스',
  foot='MIT 라이선스 오픈소스. 기록은 내 기기에 저장됩니다.'),
}

CSS = """:root{--bg:#fbfcfd;--bg2:#f2f4f7;--ink:#14181f;--ink2:#3b4350;--muted:#667085;--rule:#dde2e8;--accent:#2f6fde;--code:#eef1f5}
@media (prefers-color-scheme:dark){:root{--bg:#12151a;--bg2:#1a1e25;--ink:#eef1f5;--ink2:#c7cdd6;--muted:#98a2b3;--rule:#2c323c;--accent:#7aa7ff;--code:#1f242d}}
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.65 system-ui,-apple-system,"Segoe UI","Apple SD Gothic Neo","Noto Sans KR",sans-serif}
a{color:var(--accent)}main,header,footer{max-width:880px;margin:0 auto;padding:0 16px}
header{display:flex;align-items:center;gap:12px;padding-top:20px;flex-wrap:wrap}
header img{width:40px;height:40px;border-radius:9px}header .brand{font-weight:700;font-size:20px;color:var(--ink);text-decoration:none}
header nav{margin-left:auto;display:flex;gap:14px;flex-wrap:wrap;font-size:14px}header nav a{color:var(--ink2);text-decoration:none}header nav a:hover{color:var(--accent)}
h1{font-size:clamp(26px,5vw,38px);line-height:1.2;margin:40px 0 16px;letter-spacing:-.01em}
h2{font-size:24px;margin:48px 0 12px;padding-top:8px;border-top:1px solid var(--rule)}
.lede{font-size:17px;color:var(--ink2)}.cta{display:flex;gap:10px;flex-wrap:wrap;margin:20px 0}
.btn{display:inline-block;padding:9px 16px;border-radius:8px;border:1px solid var(--rule);text-decoration:none;color:var(--ink);font-weight:600;font-size:15px}
.btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}
@media (prefers-color-scheme:dark){.btn.primary{color:#0d1117}}
code{font:0.9em ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;background:var(--code);padding:1px 5px;border-radius:4px;overflow-wrap:anywhere}
pre{background:var(--code);border:1px solid var(--rule);border-radius:8px;padding:12px 14px;overflow-x:auto;font:13.5px/1.55 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
pre code{background:none;padding:0;overflow-wrap:normal}
.note{background:var(--bg2);border-left:3px solid var(--accent);padding:10px 14px;border-radius:0 8px 8px 0;font-size:15px;color:var(--ink2)}
.tbl{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:14.5px;min-width:560px}
th,td{border:1px solid var(--rule);padding:8px 10px;text-align:left;vertical-align:top}th{background:var(--bg2)}td:last-child,th:last-child{font-weight:600}
dt{font-weight:700;margin-top:18px}dd{margin:4px 0 0;color:var(--ink2)}
ul.links{padding-left:20px}footer{color:var(--muted);font-size:14px;padding-top:32px;padding-bottom:40px}
pre.core{max-height:520px}
html:lang(ko) body{word-break:keep-all}"""

def page(k):
    d = L[k]; url = BASE + d['path']; icon = ('../' if k == 'ko' else '') + 'icon.png'
    faq_ld = {'@context': 'https://schema.org', '@type': 'FAQPage', 'inLanguage': d['lang'],
              'mainEntity': [{'@type': 'Question', 'name': q, 'acceptedAnswer': {'@type': 'Answer', 'text': a.replace('`', '')}} for q, a in d['faq']]}
    app_ld = {'@context': 'https://schema.org', '@type': 'SoftwareApplication', 'name': 'mneme', 'description': d['desc'],
              'url': url, 'applicationCategory': 'DeveloperApplication', 'operatingSystem': 'macOS, Linux, Windows',
              'offers': {'@type': 'Offer', 'price': '0', 'priceCurrency': 'USD'}, 'license': 'https://opensource.org/licenses/MIT',
              'softwareVersion': VER, 'codeRepository': REPO, 'programmingLanguage': 'Python', 'image': BASE + 'og.png', 'inLanguage': d['lang']}
    j = lambda o: json.dumps(o, ensure_ascii=False, indent=1).replace('</', '<\\/')
    T = lambda s: code(e(s, quote=False))  # 평문 + `code`
    after = ''.join(f'<li><strong>{e(a)}:</strong> {T(b)}</li>' for a, b in d['after'])
    why = '<tr>' + ''.join(f'<th scope="col">{e(h)}</th>' for h in d['why_head']) + '</tr>' + ''.join(
        '<tr><th scope="row">' + e(r[0]) + '</th>' + ''.join(f'<td>{T(c)}</td>' for c in r[1:]) + '</tr>' for r in d['why'])
    faq = ''.join(f'<dt>{e(q)}</dt><dd>{T(a)}</dd>' for q, a in d['faq'])
    nav = ''.join(f'<a href="#{i}">{e(t)}</a>' for i, t in d['nav'])
    return f'''<!doctype html>
<html lang="{d['lang']}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(d['title'])}</title>
<meta name="description" content="{e(d['desc'])}">
<link rel="canonical" href="{url}">
<link rel="alternate" hreflang="en" href="{BASE}">
<link rel="alternate" hreflang="ko" href="{BASE}ko/">
<link rel="alternate" hreflang="x-default" href="{BASE}">
<link rel="icon" href="{icon}" type="image/png">
<meta name="color-scheme" content="light dark">
<meta property="og:type" content="website">
<meta property="og:site_name" content="mneme">
<meta property="og:title" content="{e(d['title'])}">
<meta property="og:description" content="{e(d['desc'])}">
<meta property="og:url" content="{url}">
<meta property="og:image" content="{BASE}og.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:locale" content="{'ko_KR' if k == 'ko' else 'en_US'}">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{e(d['title'])}">
<meta name="twitter:description" content="{e(d['desc'])}">
<meta name="twitter:image" content="{BASE}og.png">
<script type="application/ld+json">
{j(app_ld)}
</script>
<script type="application/ld+json">
{j(faq_ld)}
</script>
<style>
{CSS}
</style>
</head>
<body>
<header>
<img src="{icon}" alt="" width="40" height="40"><a class="brand" href="{url}">mneme</a>
<nav aria-label="Sections">{nav}<a href="{d['other']}" hreflang="{'en' if k == 'ko' else 'ko'}" lang="{'en' if k == 'ko' else 'ko'}">{d['other_label']}</a></nav>
</header>
<main>
<h1>{e(d['h1'])}</h1>
<p class="lede">{T(d['lede'])}</p>
<p class="cta"><a class="btn primary" href="#install">{e(d['install_h'])}</a><a class="btn" href="{REPO}">GitHub</a><a class="btn" href="{SKILLS}">skills.sh</a></p>

<h2 id="install">{e(d['install_h'])}</h2>
<p class="note">{code(d['before'])}</p>
<p>{d['cc']}</p>
<pre><code>/plugin marketplace add deepbluemoon/mneme</code></pre>
<pre><code>/plugin install mneme@mneme</code></pre>
<p>{d['cx']}</p>
<pre><code>codex plugin marketplace add deepbluemoon/mneme &amp;&amp; codex plugin add mneme@mneme</code></pre>
<p>{d['cli']}</p>
<pre><code>uv tool install git+https://github.com/deepbluemoon/mneme@v{VER}</code></pre>
<p>{d['other_inst'].format(r=REPO)}</p>

<h2 id="after">{e(d['after_h'])}</h2>
<ul>{after}</ul>
<p>{T(d['first'])}</p>

<h2 id="why">{e(d['why_h'])}</h2>
<div class="tbl"><table>{why}</table></div>

<h2 id="example">{e(d['ex_h'])}</h2>
<p>{d['ex_p']}</p>
<pre class="core"><code>{e(core_block(d['readme']), quote=False)}</code></pre>

<h2 id="faq">{e(d['faq_h'])}</h2>
<dl>{faq}</dl>

<h2 id="links">{e(d['links_h'])}</h2>
<ul class="links">
<li><a href="{REPO}">{e(d['gh'])}</a></li>
<li><a href="{SKILLS}">{e(d['sk'])}</a></li>
<li><a href="{REPO}/blob/main/docs/{'INSTALL.ko.md' if k == 'ko' else 'INSTALL.md'}">{e(d['ins'])}</a></li>
<li><a href="{REPO}/blob/main/LICENSE">{e(d['lic'])}</a></li>
</ul>
</main>
<footer>mneme v{VER} · {e(d['foot'])}</footer>
</body>
</html>
'''


LLMS = """# mneme

> mneme is persistent memory for Claude Code, Codex, and other AI coding agents: it keeps the prompts you type in local SQLite, summarizes them per project, and gives each new session a short Core.

mneme records the prompts you type in Claude Code, Codex, Cursor, and agy (not the agents' replies) into one local SQLite store, redacting known secret patterns before writing. It summarizes them per project into decisions, requirements, and solved problems. Claude Code and Codex receive this Core automatically at session start; other agents fetch it through the CLI or a local MCP server, which can also search older prompts. mneme runs no server of its own; compaction sends selected records to your summarizer (`claude -p` by default). Open source under the MIT license, Python 3.11+, zero dependencies. Current version: {VER}.

## Install

- [Install in 30 seconds]({R}#install-in-30-seconds): Claude Code and Codex plugin commands, what is collected, what is sent to a model, first-compaction cost
- [Other ways to install]({R}/blob/main/docs/INSTALL.md): Skills CLI, standalone CLI (`uv tool install git+{R}@v{VER}`), Cursor and manual hooks, Windows, desktop apps and IDEs

## Usage

- [Usage]({R}#%EF%B8%8F-usage): CLI commands such as `mneme context`, `mneme search`, `mneme forget`, `mneme project alias`, `mneme compact`
- [How it works]({R}#-how-it-works): capture, import, summarization, Core injection, MCP tools
- [Supported tools]({R}#-supported-tools): history import, live capture, and Core per tool
- [Import and upgrade details (Korean)]({R}/blob/main/docs/USAGE.md): per-tool import behavior and upgrade steps

## Configuration

- [Configuration]({R}#%EF%B8%8F-configuration): environment variables such as `MNEME_HOME`, `MNEME_CAPTURE`, `MNEME_SUMMARIZER`, `MNEME_COMPACT_*`

## Privacy

- [Privacy]({R}#-privacy): local storage, consent to import, data sent to models, redaction, sync
- [Skip capture or import]({R}#skip-capture-or-import): `MNEME_IMPORT_HISTORY=off`, `#nomneme`, `MNEME_CAPTURE=off`, excluded sessions

## FAQ

- [FAQ]({R}#faq): where prompts go, using Claude Code and Codex together, turning it off, token use, supported tools
- [Troubleshooting]({R}#-troubleshooting): missing context, MCP approval, snapshot errors, legacy schema

## Optional

- [Website]({B}/): product overview in English ([Korean]({B}/ko/))
- [Full text for LLMs]({B}/llms-full.txt): README and the import guide in one plain-text file
- [Korean README]({R}/blob/main/README.ko.md)
"""

def absolute_links(text, file):
    """Rewrite relative Markdown links in `file` (a repository path) to GitHub URLs."""
    def fix(m):
        target = m.group(1)
        if re.match(r'[a-z]+:', target):
            return m.group(0)
        path, _, anchor = target.partition('#')
        path = posixpath.normpath(posixpath.join(posixpath.dirname(file), path)) if path else file
        return f']({REPO}/blob/main/{path}{"#" + anchor if anchor else ""})'
    return re.sub(r'\]\(([^)\s]+)\)', fix, text)

def llms_full():
    r = (ROOT / 'README.md').read_text(encoding='utf-8')
    r = '\n'.join(l for l in r.split('\n') if not re.match(r'\s*(\[!\[|!\[|<div|</div>|<img|<details>|</details>)', l))
    r = re.sub(r'<summary>(.*?)</summary>', lambda m: re.sub('<[^>]+>', '', m.group(1)), r)
    r = re.sub(r'@v\d+\.\d+\.\d+', f'@v{VER}', r)  # README의 고정 설치 태그를 pyproject 버전에 맞춘다
    u = (ROOT / 'docs' / 'USAGE.md').read_text(encoding='utf-8')
    hdr = (f"mneme — full text for LLMs\nSource: {REPO} (README.md and docs/USAGE.md, version {VER})\n"
           f"Website: {BASE}\n\n")
    return (hdr + "=== README.md ===\n\n" + absolute_links(r.strip(), 'README.md') +
            "\n\n=== docs/USAGE.md (import and upgrade details, Korean) ===\n\n" + absolute_links(u.strip(), 'docs/USAGE.md') + "\n")

def sitemap():
    alt = ''.join(f'    <xhtml:link rel="alternate" hreflang="{h}" href="{BASE}{p}"/>\n' for h, p in (('en', ''), ('ko', 'ko/'), ('x-default', '')))
    # lastmod는 넣지 않는다: 같은 입력이면 같은 출력
    urls = ''.join(f'  <url>\n    <loc>{BASE}{p}</loc>\n{alt}  </url>\n' for p in ('', 'ko/'))
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
            'xmlns:xhtml="http://www.w3.org/1999/xhtml">\n' + urls + '</urlset>\n')

def main():
    out = {ROOT / 'docs' / L[k]['path'] / 'index.html': page(k) for k in L}
    llms = LLMS.format(VER=VER, R=REPO, B=BASE.rstrip('/'))
    out[ROOT / 'llms.txt'] = llms
    out[ROOT / 'docs' / 'llms.txt'] = llms
    out[ROOT / 'docs' / 'llms-full.txt'] = llms_full()
    out[ROOT / 'docs' / 'sitemap.xml'] = sitemap()
    for path, text in out.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        print(path.relative_to(ROOT))

if __name__ == '__main__':
    main()
