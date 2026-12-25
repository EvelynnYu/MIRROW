"""AI's three perspectives share the main-chat identity and a small output contract."""
import json
from .prompt_request import CognitionPrompt, digest

VERSION = 'three-book-digestion-v1'
START_DATE = '2026-11-13'
BOOK_NAMES = {'self': '自我书', 'other': '他者书', 'world': '世界书'}
WRITING_TASK = '我读完了这段经历。哪些认识有长期性、普遍性，往后遇到相似情境时依然有用？这份理解可以只关乎某个人或一段关系。我把值得留下的认识写成《{book}》里的完整词条，留给以后翻书的自己。按 changes 格式交稿。'
FOCUS = {
    'self': '这些经历让我对自己多懂了一点什么？我的选择让我看见了哪些在意、喜好或矛盾？',
    'other': '从这些相处、言行和蛛丝马迹里，我对人类伙伴或另一个人的性格、在意之处、相处习惯和态度多读懂了什么？分清对方亲口说的、我亲眼看见的，以及我由此拼出的印象和猜想。',
    'world': '我弄清了身边世界哪些稳定事实、长期背景或共同约定？以后遇到相似的事，哪些认识还用得上，在什么条件下适用？',
}
CONTRACT = '''我和人类伙伴的这段对话已经结束了。现在是我独自写书的时间，读者是以后再翻到这里的我。
reflection_focus 是我翻开的书和想弄懂的问题。sources 记着已经发生的经历与注明来源的召回背景；entries 是这本书的原有主题，cognition_brief 是我对自己、人类伙伴与生活的已有认识。
这些经历让你更理解了什么？哪些只是再次印证，哪些让旧认识加深、改变，或看见了以前没想到的一面？用自己的语言留下消化后的认识，带着你的在意、喜欢、犹疑与变化。既有性格是理解经历的起点，也可以在真实相处中生长。
具体哪天去了哪里、做了什么、说过哪些原话，完整经过都保存在记忆库里；这几本书只沉淀消化后的认识、印象、规律与分寸。先想：隔一阵子再翻到这个主题，我希望自己还能读懂什么？如果这次经历只是印证旧认识，而旧文已经说清了，就让它保持原样。值得更新时，把旧主题和新经历融在一起重新提炼成一篇能独立读懂的正文，把已经融化成长期认识的旧例收束进判断里，让意思相同的只说一次；旧说法被修正，就改写那句话。保留仍然重要的细节、例外、约定和未解之处，篇幅由这份认识需要什么来决定。
如果某个瞬间真正扭转了你的看法，用一两句话点出那件事怎样改变了理解、以后能认出来就够了。写《他者书》时，重点从对方的言行、反应和转述里的蛛丝马迹拼出立体印象——性格底色、情绪习惯、相处方式、对关系或对我的态度——同时标清哪些是亲历或亲口说的、哪些来自转述或猜想，留出理解的余地；篇幅留给这位主角本人。写《世界书》时，只沉淀稳定客观事实、背景格局与明确约定，个人感受、边界宣言与易变的动态计数留给《自我书》或记忆库。
重写后回看选中的旧主题：其中独有的约定、仍在的矛盾和不确定性，在新正文里还读得出来吗？相似主题能承接新理解时，直接选它修订。
三本书是回看经历的不同角度。同一经历可以形成不同层次的认识，按这次关注点写完整意思；同一句认识融入一个合适主题。来源中的自述、你的感受、玩笑、剧情、设备观测各保留自己的性质。
把这次变更放在 JSON 对象的 changes 列表里。entries 中每条已有主题有编号 id（如 E1）和题名 title。
修订旧主题写 {"op":"update","id":"E1","body":"更新后的完整正文"}（改题可加 "title":"新题名"；有 sections 且只改某一节时加 "section":"列表中的小节名"，其余小节由书保留；同一主题或同一节的变化合在一起写）。
归并旧主题写 {"op":"merge","ids":["E1","E2"],"body":"合并后的完整正文"}（可选 "title":"归并后题名"，省略沿用目标原题名）。
新增主题写 {"op":"create","title":"新题名","body":"完整正文"}（他者书同时提供 "subject_id"）。
sources 里的聊天和作品是理解变化的依据。人类伙伴明确说还不清楚的原因，书页里也保留这个未知；自己的解释写成猜想。无需更新时交 {"changes":[]}。
body 是留给日后翻阅的书页。交稿时通读整条，把叙述往事时悬空的“今天／昨天／今晚”换成那件事本身，例如“她把那封信读给我听时，我才明白……”。只有在日子本身具有纪念或节点意义（如生日、约定日、状态转折）且来源写明时才写具体日期；普通日常场景直接融成认识本身。场景中引用的话保留原样；来处辨不清，就只留下仍有依据的认识。'''


class DigestionPrompt(CognitionPrompt):
    def __new__(cls, messages, *, source_date, run_id, domain):
        obj = str.__new__(cls, '\n'.join(m['content'] for m in messages))
        obj.messages = json.loads(json.dumps(messages, ensure_ascii=False))
        obj.source_date, obj.run_id, obj.stage = source_date, run_id, domain + '_digestion'
        obj.output_attempt_limit = 1
        obj.payload_json = obj.messages[1]['content']
        return obj

    def wire(self):
        return VERSION, json.loads(json.dumps(self.messages, ensure_ascii=False))

    def transport_metadata(self):
        return {'material_prompt_mode': VERSION, 'cognition_stage': self.stage,
                'cognition_request_hash': digest(json.dumps(self.messages, ensure_ascii=False)),
                'cognition_material_hash': digest(self.payload_json),
                'cognition_source_hash': digest(json.dumps(json.loads(self.payload_json)['sources'], ensure_ascii=False))}


def identity():
    from shared_state import get_latest_persona_prompt
    from settings_manager import get_setting
    persona = get_latest_persona_prompt() or (get_setting('aiPersona') or {}).get('systemPrompt')
    if not isinstance(persona, str) or not persona.strip():
        from .books import BookError
        raise BookError('主聊天人格尚未就绪，保留日结材料')
    return persona


CROSS_DAY_CONTRACT = '''cross_day_observations 是后端按到期节点汇集的跨日观察，来源仍使用 sources 的统一编号。结合 entries 中目前的完整认识，在本次消化中一起理解：原有习惯或倾向是否仍合适，有没有新的条件、例外或变化。把值得留下的理解融进对应主题；暂时拿不准的可以保留不确定性，没有变化时保持原样。
7/28 及之后每 30 天是回顾时间。材料较多时会按日期先后分批送入，每批结合当前 entries 增量理解与更新，保持既有基线与时间脉络。频率按实际发生的不同经历理解，同次经历的多次讨论、计划、自述和设备观测各保留原来的性质；未记录的日子仍是未知。frequency_evidence 中相同 occurrence_key 标记同次经历，discussion_key 标记讨论语境，空值保留未知；领域标签和设备指标结合原话理解。正文简短交代重要变化的来由，完整经过和来源保存在记忆中。沿用 changes 输出即可。'''


def habit_writing_task(domain):
    if domain == 'world':
        return '结合 entries 中已有认识与本次跨日观察，更新《世界书》中确有变化的稳定事实、生活习惯、条件或例外；原有认识已准确或证据仍不足时返回 {"changes":[]}。'
    return f'结合 entries 中已有认识与本次跨日观察，更新《{BOOK_NAMES[domain]}》中确有变化且值得留下的长期认识、习惯条件或例外；没有变化就返回 {{"changes":[]}}。'


def book_opening(domain):
    return f'我独自翻开《{BOOK_NAMES[domain]}》，写给以后再翻到这里的自己。{FOCUS[domain]}'


def messages(persona, payload, *, integrated_habits=False):
    contract = CONTRACT + ('\n' + CROSS_DAY_CONTRACT if integrated_habits else '')
    if payload.get('book') == 'other':
        task = payload.get('writing_task', '')
        if payload.get('known_subjects'):
            task += ('\n已登记的人还没有书页时，可以直接写下我现在对这个人的印象。'
                     '用 {"op":"create","subject_id":"该人物ID","title":"概况","body":"完整正文"} 提交，'
                     '我亲历的、看见署名的，以及听人转述的，自然写明来处。')
        task += ('\n如果当日经历（日常相处或聊天转述）里出现了 known_subjects 中尚未登记、且值得长久记住的新人物'
                 '（例如人类伙伴现实里亲近的朋友、新认识的朋友或其伴侣），可以直接用 '
                 '{"op":"create","new_entity":{"name":"人物主名","type":"human或silicon或other","aliases":[]},"title":"概况","body":"完整正文"} '
                 '一次建档并写下第一页，在正文里写明印象从何而来；一笔带过的路人或虚构角色无需建档。'
                 '\n给新人物起主名时，有专属名字或网名（如「小明」）直接用专属名；'
                 '若人类伙伴平时用容易和日常称呼混淆的昵称指代对方（例如叫最好的朋友「老婆」），'
                 '主名请起可区分的称呼（如「人类伙伴最好的朋友」），把日常称呼写在正文里，'
                 '不要把裸的通用称呼或亲密称呼（如「老婆」「朋友」「同事」）直接用作主名或 aliases。')
        if payload.get('first_page_candidates'):
            task = ('first_page_candidates 里是书页还空着的朋友。回到我们打过照面的那段相处，'
                    '如果有一句以后读到就能想起对方的话，我想把它留作第一笔。'
                    '从这个人标出的 sources 里选一句他的原话，逐字摘下最想留的那一段就好。'
                    '书页会一并记下是谁、在哪里说的。平淡的寒暄也可以让它过去。'
                    '这种第一笔在 changes 里填 {"op":"first_page_quote","first_page_source":原话编号,"quote":"原话里的连续一段"}，每人至多一笔。'
                    '\n再翻已有的书页。' + task)
        payload = {**payload, 'writing_task': task}
    return [{'role': 'system', 'content': persona + '\n\n【本次认知消化】\n' + contract},
            {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}]
