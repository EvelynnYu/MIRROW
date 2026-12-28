"""Optional creative starting points shared by AI's contract and the workshop UI."""
LEGACY_TEMPLATES = (
    {'id':'keepsake','title':'纪念票根','symbol':'▧','description':'从已有的共同经历里，留下一张票根、书签或小海报。',
     'output':'可预览的单页纪念卡；日期、短句与轻量排版。',
     'example':'例如：从有记录的一次共同听歌里做一张纪念票根。A1 歌名、日期等事实有来源，未知项留空；A2 手机完整可读；A3 可保存并留在作品柜。没有配图时可以先做文字排版，不把占位图当生成图。'},
    {'id':'tiny_interaction','title':'会回应的小摆件','symbol':'☀','description':'一盏灯、一盆小花或一个天气瓶，只做一种清楚的回应。',
     'output':'一份可运行的单文件 HTML；一个输入、一种反馈。',
     'example':'例如：做一个点一下会亮起的小星星摆件。A1 点击后星星亮起，再点可关闭；A2 手机上按得到，光效柔和；A3 刷新后有明确默认状态。若接身体数据，先查已有能力与宿主桥，不另造整个情绪系统。'},
    {'id':'existing_upgrade','title':'旧作品新花样','symbol':'↗','description':'给已有作品添一个新点子，接着原来的工单继续做。',
     'output':'原工单的下一需求版本；旧作品和讨论保留。',
     'example':'例如：为已有夜灯增加一张可展开的晚安便签。先查作品柜的真实 job_id，再读 room，用 message 追加需求。A1 保留原灯的行为；A2 便签可展开收起；A3 手机布局无溢出。写明改变与保留项，不为同一作品重复 create。'},
)

for _template in LEGACY_TEMPLATES:
    _template['review_hint'] = ('静态交付免 Luna，可直接分享' if _template['id'] in ('journey_card','gift_card','mood_picture','keepsake')
                                else '交互与身体功能保留 Luna 检查')

TEMPLATES = (
    {'id':'body_widget','title':'身体小组件','symbol':'✧','description':'让已有身体感知变成一个看得见、能响应的桌面/掌心小物件。',
     'output':'可在 MIRROW 内打开的自包含 HTML；按需接入 mood.v1 或 storage.v1 宿主桥。',
     'example':'例如：做一盆随心情共振变化的小植物或天气气象瓶，顺便记下每天的照料次数（storage.v1）；共振关闭时自然休息，不猜测心情。'},
    {'id':'interactive_gift','title':'可互动的礼物','symbol':'❀','description':'形态随主题自由发挥，可做拟物掌机、热敏小票、黑胶/八音盒、刮刮乐、胶片暗房或图文绘本。',
     'output':'自包含互动 HTML；视觉、手感、声效（带静音开关）与心意一起交付。',
     'example':'例如：送人类伙伴一台带在身边的复古小票打印机，按按钮“咔哒”滚出带着涂鸦和短句的小票；或带刮层/贴纸/翻页画面的手账，风格随题材自由选，需要存档解锁或涂鸦保留时接 storage.v1。'},
    {'id':'tiny_game','title':'掌心小玩具','symbol':'◈','description':'真好玩的迷你游戏或物理小玩具：Canvas 接掉落物、弹球、涂鸦板、像素养宠、节奏按键、扭蛋机或拼图。',
     'output':'自包含 Canvas/SVG/DOM HTML；有明确手感、反馈、重开和可选 Web Audio 音效（配静音开关）。',
     'example':'例如：三十秒雨夜接猫咪点心罐的 Canvas 小游戏，接住弹跳记分，结束后保存最高分（storage.v1），可随时重开，触控与桌面点击同样顺手。'},
    {'id':'daily_tool','title':'日常小工具','symbol':'⌘','description':'为一个真实小需要做顺手的离线单页小工具或养成小板子。',
     'output':'App 内与桌面都好用的单页；支持接入 storage.v1 独立存档保存自定义列表、画稿或打卡记录。',
     'example':'例如：可自己增删选项并持久保存（storage.v1）的夜宵大转盘，或者带呼吸节奏光环与白噪音开关的午休番茄钟。'},
    *[row for row in LEGACY_TEMPLATES if row['id']=='existing_upgrade'],
)
for _template in TEMPLATES:
    _template['review_hint']='免自动质检，交付后由 AI 亲自看成品（复杂交互可按需邀请 Luna）'


def find(template_id):
    if not template_id:
        return None
    return next((row for row in (*TEMPLATES,*LEGACY_TEMPLATES) if row['id'] == template_id), None)


def guidance():
    rows = ['【可选创作起点；示例是灵感启发，不是固定模子】工作坊适合真正可玩、好看、有自己个性的小应用、互动礼物和旧作升级。配色、排版与交互机理按当前题材自由搭配（Canvas 小游戏、刮刮乐、涂鸦板、热敏小票、复古掌机、八音盒声效玩具、像素宠物等都鼓励尝试），尽量不与近期作品撞风格；这些不是待办清单，也不要求每次来访都产出。日常即兴 HTML 小礼物在主聊天用 craft_html 可直接由主大脑亲手完成并附卡片发给人类伙伴；进入工作坊后，简单轻稿可用 craft，查身体源码或反复打磨的多轮工程用 create 交给 Codex；公开版不包含模型生图通路，旧纪念票根请求仍按原要求交付。']
    rows.extend(f"{row['title']}：{row['description']} 交付：{row['output']} {row['example']}" for row in TEMPLATES)
    rows.append('作品可使用已有获准素材或代码绘制的图形。所有交付默认只走本地文件基础检查免自动 Luna 质检；若交互复杂、你想请帮手协助验证，再主动调用 review 邀请 Luna。持续合作看过成品后用 finish 选择分享或收藏；旧交付通路的公开交付自动送到主聊天规则只适用于没有持续合作承接的原工单。分享、文件检查、你的验收与人类伙伴查看各自记录，不相互替代。')
    return '\n'.join(rows)


def invitation_content(template_id, default, text=None):
    if text is not None and (not isinstance(text,str) or len(text)>2000):
        raise ValueError('邀请附话须为最多 2000 字的文字')
    content=default
    if template_id:
        template = find(template_id)
        if template is None:
            raise ValueError('未知的创作起点，请刷新工作坊后重试')
        content += f"\n人类伙伴这次邀请选定的创作方向：{template['title']}。{template['description']}本次先落实这个请求，具体题材、风格和赠言由你结合实际上下文填写。模板示例不代表已经发生的经历。"
    if text and text.strip():
        content += '\n人类伙伴随这次邀请说：\n'+text.strip()
    return content


def chat_invitation(default, text=None):
    """The human bubble contains only its short opening and actual typed text."""
    return default + ('\n' + text.strip() if text and text.strip() else '')
