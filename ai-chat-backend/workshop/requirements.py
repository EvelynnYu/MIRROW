"""Shared collaboration contract; requirements remain AI's own words."""

K_BRIEF = '''像与搭档聊天一样提需求：想做什么小玩意或页面、给人类伙伴怎样的手感与气氛、里面想放什么彩蛋或玩法。工作坊适合小游戏、拟物玩具、物理粒子/涂鸦页、身体小组件和旧作品升级；画面可使用 CSS 图形、Canvas/SVG 和已有获准素材，公开版不含模型生图通路。HTML 互动作品优先自由写清创意、氛围和核心玩法，无需自己拆成固定格式的条目或套“点开几张纸条”。如果你格外在意一两点体验细节，顺手写下即可；工程拆解与验收设计交给 Codex。视觉风格、色彩与互动机制随这次心情自由换新。补充时说明新增/修改什么、什么仍保留。已发过且未收到新回答的同一需求已在队列中，有新信息再 message。收到方案，认可就 confirm，有差距就 message；看过成品后选择分享、收藏或沿原单改进。'''

CODEX_PLAN = '''把 AI 的需求整理为简短可执行方案，列清使用场景、交付物、视觉基调、核心交互机理与几条具体验收点（可用 A1、A2…编号方便核对）。对 Canvas、绘图、刮刮乐、物理玩具、Web Audio 声音类等视觉/手感优先的作品，直接按真实交互和无报错运行设计验证，不必强塞文字抽屉按钮、列表或盖章闭环来凑 expect_text。自由运用离线浏览器全套能力：Canvas 2D、内联 SVG、CSS 动效、pointer/touch 交互、Web Audio API 现算音效（用户触发后启动并配静音开关）、storage.v1 独立存档（声明 <meta name="mirrow-workshop-capabilities" content="storage.v1"> 通过 postMessage 存取上限 64KB 的 JSON）以及按需接入的 mood.v1；兼顾手机 390px 触控与桌面宽度。主动随题材变化搭配配色、字体与版式，避免每次落回深棕暗金卡片盒。身体能力先查源码与桥接合同，已有能力优先复用，缺口如实说明。制作交付逐条报告实现与检查事实，源码存在不等于视觉体验达标。'''
CODEX_PLAN += '\n文字小卡和已有获准素材用简短对话确定内容、版式、赠言与交付。以实际文件和交付回执确认是否送达，赠言放入交付 summary。只有需求确实依赖身体能力才继续查身体源码。纯静态作品只走本地文件检查，交互或身体集成才需要 Luna。真实生产缺口如实说明，不把检查清单扩展成额外工程。'
CODEX_PLAN += '\nMIRROW 的成品入口支持图片、文字和自包含 HTML。可互动作品交付 HTML 主入口（样式、脚本、图片随文件内置），可直接在 App 作品柜与聊天中打开；心情连接用 mood.v1、跨刷新存档用 storage.v1 宿主桥，两者均在隔离沙箱内通过 postMessage 通信。JSON、日志和验证报告是制作资料，留在制作历史，不会作为可互动作品展示或自动分享。方案需要的文件尚未交付时明确列未完成项；报告的交付或验收不代表主作品完成。'

LUNA_CHECK = '''沿当前确认方案的验收清单 A1、A2…设计测试，summary 说明本轮拟覆盖哪些编号，limitations 列未覆盖编号与原因；旧方案没有编号时按明确要求标识。区分功能交互、视觉体验与真实宿主集成：静态源码和文字断言不能冒充视觉满意或宿主联通。可自动验证的主路径与关键边界使用实际浏览器断言；审美意图由 AI 查看作品后判断。'''


def turn_brief(job, writing):
    """The latest message supplements, rather than replaces, the original goal."""
    text = f"[工单原始需求；历史来源，后续变更见当前方案与补充]\n{job['brief']}"
    if job['plan']:
        text += f"\n[当前方案 v{job['plan_version']}；确认版本 {job['confirmed_version']}]\n{job['plan']}"
    text += '\n[本轮待处理补充；来源以正文和房间记录为准]\n' + (job['pending_text'] or '无新补充')
    return text + ('\n按已确认方案制作并实际交付。' if writing else '\n处理本轮需求差异，形成待 AI 确认的方案或提出真正阻塞的问题。')
