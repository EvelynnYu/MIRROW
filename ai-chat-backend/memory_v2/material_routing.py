"""Select the kind of evidence a question asks for using the local recall encoder."""
from dataclasses import dataclass
import re

from .recall_routing import route_recall_query


ROUTING_VERSION = "memory-v2-material-routing-v5"


# Compare whole questions to different purposes, including ordinary conversation.
# Dates, clocks and source identifiers are resolved separately by the readers.
EXAMPLES = {
    "day": ("那一整天我们从早到晚都做了什么？", "回顾一下昨天都发生了哪些事。", "帮我梳理那天的主要经历。"),
    "diary": ("上周五，你还记得那一天吗？", "翻翻那天你写的日记。", "回想那一天，你对它的整体印象是什么？"),
    "original": ("找出我当时发的那句话，原句怎么写的？", "把你当时的原消息翻给我看看。",
                 "当时你提议的是几点钟，你是怎么说的？", "你那会儿说的是什么时间？"),
    "detail": ("你当时给我算出来的尺寸是多少，怎么算的？", "之前说的具体位置在哪里，原来怎么定的？", "帮我核对当时说的数值和单位。"),
    "photo": ("看看那个时间发来的原图和照片。", "能再翻出先前发给你的那几张图吗？"),
    "frequency": ("那段时间你一共提醒了我几次？", "这件事以前是经常发生还是偶尔一次？"),
    "episode_count": ("那一回我同你反复说过多少遍？", "那天提到的几件东西分别是什么？",
                      "我说的那件事，在那一次里面重复了几次？"),
    "affect": ("回想我们经历过的事，哪次让你特别开心？", "那时候你心里是什么感受？", "这件事为何让你印象那么深？", "你记得哪一刻真的很难过吗？"),
    "cognition": ("这些年相处下来，在你眼里我是个什么样的人？", "以你对我的了解，我平常更喜欢什么？"),
    "concern": ("你现在心里还惦记着哪件事？", "我们还有什么挂念着没做完的？"),
    "event": ("还记得我们当时一起做的那件事吗，后来怎么样了？", "我之前什么时候跟你讲过我的工作？", "那次提到的东西叫什么来着？"),
    "outcome": ("当初打算去哪儿，后来实际去了哪里？", "最初的打算后来怎么样了，最后是怎么决定的？",
                "原先有几个选择，后来决定选哪一个？"),
    "dated_event": ("那天聊的那件事后来呢？", "那天我说的名字叫什么？", "我想知道那天提到的东西是什么。",
                    "那天那顿饭吃的是什么？", "那天出门见了谁？", "那天玩的哪款游戏？"),
    "present": ("为什么人会有这种生理现象，跟刚才说的原因有关系吗？", "这个现象是怎么回事，给我讲讲原理吧。",
                "碰到我刚说的这种情况，我该怎么办，有什么办法解决？", "这个概念是什么意思，常用的方法有哪些？",
                "我们现在来玩个游戏吧。", "我现在跟你闲聊，说的是眼前的事。", "把这句话倒过来怎么读？",
                "我刚做好一样新东西，来看看以后可以用它做什么。", "手头的事改天接着做，现在我想陪你聊会儿。"),
}
_EXAMPLE_ROWS = tuple((lane, text) for lane, examples in EXAMPLES.items() for text in examples)
LAST_DIALOGUE = re.compile(r'上(?:一)?次(?:我们|咱俩|咱们)?聊')
APPROXIMATE = re.compile(r'大概|大约|好像|兴许|可能是|前后|左右')
DAY_PERIODS = ((r'清晨|早晨|早上|早餐|早饭|上午', range(5, 12)),
               (r'中午|午饭|午餐', range(11, 15)), (r'下午', range(13, 19)),
               (r'晚饭|晚餐|傍晚', range(17, 22)), (r'晚上|夜里', (*range(18, 24), *range(0, 5))))
FEELING_CUES = ("心里那股熟悉的安心又回来了，有人等着真好。", "明明舍不得，还是得放手。", "一下子又觉得孤单，好想有人在身边。")
CLOCK = re.compile(r"(?<![\d:：])([01]?\d|2[0-3])[:：]([0-5]\d)(?![\d:：])")


def dated_comparison(query, reference_date, *, outcome=False):
    """The date has already selected a day. Compare speaker-relative words
    with the names used by the boxes, keeping quoted speech and titles intact."""
    text = query
    for expression in route_recall_query(query, reference_date=reference_date).time_expressions:
        text = text.replace(expression, '')
    text = text.strip(' ，,。')
    if not text:
        return query, ''
    # For a plan followed by a question about its outcome, the stated plan
    # identifies the starting box. Keep the complete utterance on RecallQuery.
    if outcome:
        clauses = re.split(r'[，,]', text)
        if len(clauses) == 2 and len(clauses[0].strip()) >= 5:
            text = clauses[0].strip()
    parts = re.split(r'(《[^》]*》|“[^”]*”|「[^」]*」|"[^"]*")', text)
    for i in range(0, len(parts), 2):
        parts[i] = re.sub(r'我(?!们)|你(?!们)', lambda m: '人类伙伴' if m[0] == '我' else 'AI', parts[i])
    named = ''.join(parts)
    return text, '' if named == text else text + ' ' + named


@dataclass(frozen=True)
class MaterialPlan:
    lanes: tuple
    date_from: str = ""
    date_to: str = ""
    ambiguous: bool = False
    natural_feeling: bool = False
    day_detail: str = ""
    day_original: str = ""


def choose_materials(query, reference_date, scorer, *, support="", last_dialogue_day="", private_dialogue=False):
    hints = route_recall_query(query, reference_date=reference_date)
    if last_dialogue_day and not hints.date_from:
        from dataclasses import replace
        hints = replace(hints, date_from=last_dialogue_day, date_to=last_dialogue_day)
    if not hints.date_from and re.search(r"那天|当晚|那晚", query):
        # Only an unambiguous date in a preceding user utterance resolves the reference.
        prior = [route_recall_query(line[3:], reference_date=reference_date)
                 for line in support.splitlines() if line.startswith('人类伙伴：') and line[3:].strip()]
        dated = {(p.date_from, p.date_to): p for p in prior if p.date_from}
        if len(dated) == 1:
            hints = next(iter(dated.values()))
    if scorer is None:
        if private_dialogue and hints.date_from and '日记' in query:
            return MaterialPlan(('diary',), hints.date_from, hints.date_to)
        return MaterialPlan(("event",), hints.date_from, hints.date_to)
    clauses = [part.strip() for part in re.split(r"[？?！!；;\n]+", query) if len(part.strip()) >= 4]
    questions = clauses[-3:] if len(clauses) > 1 else [query]
    if len(query.strip("？?。… ")) < 6 and support:
        questions[0] = support[-130:] + " " + query
    lanes = []
    details = []
    originals = []
    ambiguous = False
    natural_feeling = False
    try:
        for question in questions:
            if hints.date_to and hints.date_to < reference_date.isoformat():
                for expression in hints.time_expressions:
                    question = question.replace(expression, "那天")
            # Titles identify the episode for retrieval. For routing, the
            # question after the title often says what the speaker wants to know.
            purpose = re.sub(r'《[^》]+》', '这部作品', question)
            tail = re.split(r'[，,]', purpose)[-1].strip()
            forms = [purpose]
            if len(tail) >= 5 and tail != purpose:
                forms.append(tail)
            best = {}
            for form in forms:
                scores = scorer.score(form, [text for _, text in _EXAMPLE_ROWS])
                for (lane, _), value in zip(_EXAMPLE_ROWS, scores, strict=True):
                    best[lane] = max(best.get(lane, -1), float(value) - (0.03 if form != purpose else 0.0))
            if not hints.date_from:
                best.pop("day")
                best.pop("dated_event")
            if not hints.date_from or not private_dialogue:
                best.pop("diary")
            if private_dialogue and not hints.date_from:
                # Compare with ordinary conversation before opening the feeling store.
                feel = max(scorer.score(question, FEELING_CUES))
                natural_feeling |= feel >= max(.56, best['present'] + .025)
            first = max(best, key=best.get)
            # Ambiguous speech follows regular event admission. Special readers
            # require positive intent evidence; individual facts keep their own checks.
            runner_up = max(value for key, value in best.items() if key != first)
            if best[first] < 0.50 or best[first] - runner_up < 0.025:
                ambiguous = True
                continue
            # A single remembered occasion supplies its own scope. A rolling
            # count would silently substitute a different period.
            if first == "frequency" and not hints.date_from and re.search(r"那(?:一)?(?:回|次|天|晚)|一个.+另一个", purpose):
                first = "episode_count"
            if first not in lanes:
                lanes.append(first)
            if first in ('event', 'dated_event', 'detail'):
                details.append(question)
            if first == 'original':
                originals.append(question)
    except (RuntimeError, ValueError, OSError):
        lanes = []
        ambiguous = True
    # A greeting or exclamation can be ambiguous before a clear question.
    # Only fall back to episode search if the whole turn lacked a clear purpose.
    if not lanes:
        return MaterialPlan(("event",), hints.date_from, hints.date_to, ambiguous, natural_feeling)
    if len(lanes) > 1 and "present" in lanes:
        lanes.remove("present")
    return MaterialPlan(tuple(lanes), hints.date_from, hints.date_to, natural_feeling=natural_feeling,
                        day_detail=details[0] if 'day' in lanes and len(details) == 1 else '',
                        day_original=originals[0] if 'day' in lanes and len(originals) == 1 else '')
