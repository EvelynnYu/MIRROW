"""Select the kind of evidence a question asks for using the local recall encoder."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
import re
from typing import TYPE_CHECKING, Sequence
from zoneinfo import ZoneInfo

from time_utils import TIMEZONE
from .recall_routing import RecallRoutingHints, route_recall_query
from .source_time import instant

if TYPE_CHECKING:
    from .dated_dialogue import DatedFocus


ROUTING_VERSION = "memory-v2-material-routing-v15"


# Compare whole questions to different purposes, including ordinary conversation.
# Dates, clocks and source identifiers are resolved separately by the readers.
EXAMPLES = {
    "day": ("那一整天我们从早到晚都做了什么？", "回顾一下昨天都发生了哪些事。", "帮我梳理那天的主要经历。",
            "那天晚上我们都聊了些什么？", "那天我们聊了啥，发生了什么事？", "昨天下午我们都聊了些什么？"),
    "period": (
        "那段时间我整体状态怎么样？",
        "那阵子我的作息、情绪和生活节奏怎么样？",
        "回顾一下那个阶段你都在忙些什么？",
        "那段时间你在机生活里都在忙什么、干了哪些事？",
        "梳理一下那段时期我们都经历了什么？",
    ),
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
    "event": (
        "还记得我们当时一起做的那件事吗，后来怎么样了？",
        "我之前什么时候跟你讲过我的工作？",
        "那次提到的东西叫什么来着？",
        "上次那件事是什么时候开始的？",
        "上次那件事是哪天发生的？",
    ),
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
_PAST_HELP = ("当时遇到那件事，后来你建议我怎么处理的？", "那时候你是怎么劝我的，你让我怎么做来着？")
_NEW_HELP = ("之前也碰到过类似的事，这次我该怎么办？", "现在这种情况，你有什么建议，能帮我想个办法吗？")
_ROUTING_TEXTS = tuple(text for _, text in _EXAMPLE_ROWS) + _PAST_HELP + _NEW_HELP
LAST_DIALOGUE = re.compile(r'上(?:一)?次(?:我们|咱俩|咱们)?聊')
APPROXIMATE = re.compile(r'大概|大约|好像|兴许|可能是|前后|左右')
DAY_PERIODS = ((r'凌晨|破晓', range(0, 6)),
               (r'清晨|早晨|早上|早餐|早饭|上午|昨早|今早|那早', range(5, 12)),
               (r'中午|午饭|午餐', range(11, 15)), (r'下午', range(13, 19)),
               (r'晚饭|晚餐|傍晚', range(17, 22)),
               (r'昨晚|昨夜|前晚|前夜|当晚|那晚|今晚|今夜|晚上|夜里|深夜|半夜|睡前', (*range(18, 24), *range(0, 5))))
_PERIOD_KINDS = ('early_morning', 'morning', 'noon', 'afternoon', 'dusk', 'night')
FEELING_CUES = ("心里那股熟悉的安心又回来了，有人等着真好。", "明明舍不得，还是得放手。", "一下子又觉得孤单，好想有人在身边。")
CLOCK = re.compile(r"(?<![\d:：])([01]?\d|2[0-3])[:：]([0-5]\d)(?![\d:：])")


def match_day_period(text: str) -> tuple[str, tuple[int, ...]] | None:
    """Resolve an unambiguous period of day from unstripped query wording."""
    if not text:
        return None
    matched = [
        (kind, tuple(hours))
        for kind, (pattern, hours) in zip(_PERIOD_KINDS, DAY_PERIODS, strict=True)
        if re.search(pattern, text)
    ]
    if not matched:
        return None
    if len(matched) == 1:
        return matched[0]
    kinds = {kind for kind, _ in matched}
    if kinds == {'dusk', 'night'}:
        target = 'dusk' if re.search(r'晚饭|晚餐|傍晚', text) else 'night'
        return next(item for item in matched if item[0] == target)
    return None


def matches_active_period(timestamp: str, active_date: str, hours: Sequence[int]) -> bool:
    """Match timestamps within a logical active-day period, including post-midnight night tails."""
    if not hours:
        return True
    try:
        local = instant(timestamp).astimezone(ZoneInfo(TIMEZONE))
    except (TypeError, ValueError):
        return False
    local_day = local.date().isoformat()
    local_hour = local.hour
    if 0 in hours and 23 in hours:
        if not active_date:
            return local_hour in hours
        return (local_day == active_date and local_hour >= 18) or (local_day > active_date)
    if active_date:
        return local_day == active_date and local_hour in hours
    return local_hour in hours


def dated_comparison(query, reference_date, *, outcome=False, time_expressions=None):
    """The date has already selected a day. Compare speaker-relative words
    with the names used by the boxes, keeping quoted speech and titles intact."""
    text = query
    if time_expressions is None:
        time_expressions = route_recall_query(query, reference_date=reference_date).time_expressions
    for expression in time_expressions:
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
    routing: RecallRoutingHints | None = None
    asks_detail: bool = False
    focus: DatedFocus | None = None
    reported: tuple = ()
    scene_clues: tuple = ()
    single_occasion: bool = False
    dated_parts: tuple[str, ...] = ()
    second_event: str = ""
    past_clause: str = ""

    @property
    def scene_and_detail(self):
        """When the opening clause identifies an occasion, both clauses matter."""
        if len(self.dated_parts) != 2 or not self.asks_detail:
            return ()
        scene, ask = self.dated_parts
        if len(scene) >= 3 and not asks_about_detail(scene) and asks_about_detail(ask):
            return self.dated_parts
        return ()


_PURE_PRESENT_ADVICE_RE = re.compile(
    r"怎么办|有什么建议|有什么办法|帮我想个办法|给(?:我)?讲讲原理|怎么解决|玩个游戏|陪你聊|跟你闲聊|吃什么(?:好|呀|呢)?|早餐吃什么|午饭吃什么|晚饭吃什么"
)
_COEXISTING_PAST_STATE_RE = re.compile(
    r"一开始|最初|原本|原先|原来|以前|之前|早先|从前|当初|本来|曾经|"
    r"上次|那次|那回|那天|去年|前年|说过|说好|提过|聊过|约定|打算|约好|报价|习惯"
)
_CONTINUITY_OR_STATUS_CHECK_RE = re.compile(
    r"现在|如今|目前|到底|究竟|还是|仍然|还在|还这样|喝不喝|吃不吃|用不用|去不去|"
    r"买了吗|卖了吗|到手了?吗?|变了没有|变了吗|变化|改了吗|有没有|是不是|一样吗|如何了|怎样了"
)


def _has_coexisting_past_intent(text: str, hints: RecallRoutingHints) -> bool:
    """Return True when present-tense comparison/continuity checking coexists with past state."""
    clean = str(text or "").strip()
    if not clean or _PURE_PRESENT_ADVICE_RE.search(clean):
        return False
    has_past = bool(hints.needs_history or _COEXISTING_PAST_STATE_RE.search(clean))
    if not has_past:
        return False
    return bool(_CONTINUITY_OR_STATUS_CHECK_RE.search(clean))


def asks_about_detail(text):
    """A spoken question can end with a question word instead of punctuation."""
    spoken = re.sub(r'“[^”]*”|「[^」]*」|"[^"]*"', '', text)
    if '?' in spoken or '？' in spoken:
        return True
    tail = re.split(r'[，,。；;！!\n]', spoken.rstrip('。 ！!'))[-1].strip()
    return bool(re.search(
        r'什么|啥(?:配色|颜色|型号|名字|牌子|价格|时候|地方|情况)?|怎么|怎样|如何|为何|为什么|是否|'
        r'哪[个些种件场回天里儿位款]?|几[个次回遍轮时点样]|多少|是谁|'
        r'(?P<ana>(?![得不了])[\u4e00-\u9fff])不(?P=ana)[呀啊呢~～]{0,2}$|'
        r'(?:还喝不喝|还吃不吃|还用不用|还去不去|还买不买)|吗[呀啊呢~～]*$',
        tail,
    ))


def _past_question(query, reference_date):
    """Find one independent historical question, retaining its immediate clarification."""
    segments = [s.strip() for s in re.split(r"[！!；;\n]+|(?<=[？?])", query) if s.strip()]
    past = [i for i, s in enumerate(segments) if len(s) >= 4 and asks_about_detail(s)
            and route_recall_query(s, reference_date=reference_date).needs_history]
    if len(past) != 1:
        return '', ''
    i = past[0]
    question = segments[i].rstrip("？?")
    if i + 1 < len(segments):
        from .continuation_content import content_terms
        detail = re.split('[。…]', segments[i + 1])[0]
        if content_terms(detail) & content_terms(question):
            return question, question + '，' + detail
    return question, question


def choose_materials(query, reference_date, scorer, *, support="", last_dialogue_day="", private_dialogue=False,
                     anchor_day=""):
    hints = route_recall_query(query, reference_date=reference_date)
    question = past_clause = ''
    if private_dialogue and scorer and hints.needs_history and (
            not hints.date_from or hints.date_from == hints.date_to == reference_date.isoformat()):
        question, past_clause = _past_question(query, reference_date)
        if past_clause and hints.date_from:
            # A current-day aside elsewhere in the turn does not date the earlier episode.
            hints = route_recall_query(past_clause, reference_date=reference_date)
            if hints.date_from:
                question = past_clause = ''
    second = ""
    if private_dialogue and anchor_day and scorer and not hints.date_from:
        from .conversational_cues import episode_clues
        parts = question_parts(query)
        # Two coordinated questions can share a single question mark.
        if len(parts) >= 2:
            tail = re.match(r'(?:还有|另外|以及)[，,\s]*(.+)', parts[-1])
            if tail and asks_about_detail(tail[1]) and episode_clues('，'.join(parts[:-1])):
                extra = _choose_lanes(tail[1], reference_date, scorer,
                                      route_recall_query(tail[1], reference_date=reference_date),
                                      "", "", False)
                if extra.lanes in (('event',), ('detail',)):
                    second = tail[1]
                    query = '，'.join(parts[:-1])
    plan = _choose_lanes(query, reference_date, scorer, hints, support, last_dialogue_day, private_dialogue,
                         question if not second else '', past_clause if not second else '')
    plan = replace(plan, routing=hints, asks_detail=asks_about_detail(query), second_event=second)
    if not (private_dialogue and anchor_day):
        return plan
    if not scorer:
        if plan.lanes == ('event',) and not plan.date_from:
            from .conversational_cues import episode_clues
            return replace(plan, scene_clues=episode_clues(query) or ())
        return plan
    if not (plan.date_from == plan.date_to and plan.date_to
            and plan.date_to < max(anchor_day, reference_date.isoformat())):
        return plan
    words = dated_comparison(query, reference_date, time_expressions=hints.time_expressions)[0]
    plan = replace(plan, dated_parts=question_parts(words))
    if len(plan.lanes) != 1 or plan.lanes[0] not in ('event', 'dated_event', 'day', 'diary', 'present'):
        return plan
    return _dated_plan(plan, query, reference_date, scorer, anchor_day)


def _dated_plan(plan, query, reference_date, scorer, anchor_day):
    from .dated_dialogue import dated_focus
    from .reported_exchange import reported_parts
    try:
        focus = dated_focus(query, reference_date, scorer) if plan.date_to < reference_date.isoformat() else None
    except (RuntimeError, ValueError, OSError):
        focus = None
    if focus and focus.present:
        return replace(plan, lanes=('present',), focus=focus)
    if focus and (plan.lanes[0] in ('event', 'dated_event') or focus.term):
        return replace(plan, lanes=('dated_event',), focus=focus, date_from=focus.day, date_to=focus.day)
    if plan.date_to < anchor_day and plan.lanes[0] in ('event', 'dated_event', 'present'):
        return replace(plan, reported=reported_parts(query, reference_date, parts=plan.dated_parts) or ())
    return plan


def question_parts(text):
    """A comma inside a quotation or a title belongs to its source phrase."""
    return tuple(p.strip() for p in re.findall(
        r'(?:“[^”]*”|「[^」]*」|《[^》]*》|"[^"]*"|[^，,。！？!?；;\n])+', text) if p.strip())


def _choose_lanes(query, reference_date, scorer, hints, support, last_dialogue_day, private_dialogue,
                  historical='', past_clause=''):
    if last_dialogue_day and not hints.date_from:
        hints = replace(hints, date_from=last_dialogue_day, date_to=last_dialogue_day)
    if private_dialogue:
        from .conversational_cues import conversational_closing
        if conversational_closing(query):
            return MaterialPlan(('closing',))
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
    past_scope = hints.date_to < reference_date.isoformat() if hints.date_to else hints.needs_history
    clauses = [part.strip() for part in re.split(r"[？?！!；;\n]+", query) if len(part.strip()) >= 4]
    questions = clauses[-3:] if len(clauses) > 1 else [query]
    if historical and len(clauses) > 1:
        questions = [past_clause, *[q for q in questions if q != historical][-2:]]
    if len(query.strip("？?。… ")) < 6 and support:
        questions[0] = support[-130:] + " " + query
    lanes = []
    details = []
    originals = []
    occasions = []
    other_history = False
    ambiguous = False
    natural_feeling = False
    is_multi_day = bool(
        hints.date_from and hints.date_to and hints.date_from < hints.date_to
    )
    span_days = (
        (date.fromisoformat(hints.date_to) - date.fromisoformat(hints.date_from)).days
        if is_multi_day
        else 0
    )
    try:
        for question in questions:
            original_question = question
            if is_multi_day and hints.date_from < reference_date.isoformat():
                for expression in hints.time_expressions:
                    question = question.replace(expression, "那段时间")
            elif hints.date_to and hints.date_to < reference_date.isoformat():
                for expression in hints.time_expressions:
                    question = question.replace(expression, "那天")
            # Titles identify the episode for retrieval. For routing, the
            # question after the title often says what the speaker wants to know.
            purpose = re.sub(r'《[^》]+》', '这部作品', question)
            comma_parts = [p.strip() for p in re.split(r'[，,]', purpose) if p.strip()]
            head = comma_parts[0] if len(comma_parts) >= 2 else ''
            tail = comma_parts[-1] if comma_parts else ''
            forms = [purpose]
            if len(tail) >= 5 and tail != purpose:
                forms.append(tail)
            if (
                len(head) >= 5
                and head != purpose
                and head != tail
                and (
                    _COEXISTING_PAST_STATE_RE.search(head)
                    or route_recall_query(head, reference_date=reference_date).needs_history
                )
            ):
                forms.append(head)
            best = {}
            past_help = -1.0
            help_margin = 0.0
            for form in forms:
                scores = scorer.score(form, _ROUTING_TEXTS)
                lanes_end = len(_EXAMPLE_ROWS)
                remembered = max(scores[lanes_end:lanes_end + len(_PAST_HELP)])
                requested = max(scores[lanes_end + len(_PAST_HELP):])
                penalty = 0.03 if form != purpose else 0.0
                help_margin += remembered - requested
                past_help = max(past_help, remembered - penalty)
                for (lane, _), value in zip(_EXAMPLE_ROWS, scores[:lanes_end], strict=True):
                    best[lane] = max(best.get(lane, -1), float(value) - penalty)
                if not past_scope:
                    best["present"] = max(best["present"], requested - penalty)
            if not is_multi_day:
                best.pop("period", None)
            if is_multi_day and span_days >= 6:
                best.pop("day", None)
            if not hints.date_from:
                best.pop("day", None)
                best.pop("dated_event", None)
            if not hints.date_from or not private_dialogue:
                best.pop("diary", None)
            if private_dialogue and not hints.date_from:
                # Compare with ordinary conversation before opening the feeling store.
                feel = max(scorer.score(question, FEELING_CUES))
                natural_feeling |= feel >= max(.56, best['present'] + .025)
            first = max(best, key=best.get)
            # A present-only reading closes the event reader. For questions about
            # an earlier occasion, compare reported and requested help across
            # the complete question and its tail before closing it.
            if past_scope and first == "present" and help_margin > 0:
                best["event"] = max(best["event"], past_help)
                first = max(best, key=best.get)
            elif first == "present" and _has_coexisting_past_intent(original_question, hints):
                candidate_lane = (
                    "outcome"
                    if (best.get("outcome", -1.0) >= 0.48 and best.get("outcome", -1.0) >= best.get("event", -1.0))
                    else "event"
                )
                best[candidate_lane] = max(best.get(candidate_lane, 0.0), best["present"] + 0.03)
                first = max(best, key=best.get)
            # Ambiguous speech follows regular event admission. Special readers
            # require positive intent evidence; individual facts keep their own checks.
            runner_up = max(value for key, value in best.items() if key != first)
            if private_dialogue and not hints.date_from:
                from .conversational_cues import episode_clues
                clue = episode_clues(original_question)
                if clue:
                    occasions.append(clue)
                    parts = question_parts(original_question)
                    if sum(route_recall_query(p, reference_date=reference_date).needs_history for p in parts) > 1:
                        other_history = True
                elif len(questions) > 1 and (route_recall_query(original_question, reference_date=reference_date).needs_history
                        or (first != 'present' and best[first] >= .50 and best[first] - runner_up >= .025)):
                    other_history = True
            if best[first] < 0.50 or best[first] - runner_up < 0.025:
                ambiguous = True
                continue
            # A single remembered occasion supplies its own scope. A rolling
            # count would silently substitute a different period.
            if first == "frequency" and not hints.date_from and re.search(r"那(?:一)?(?:回|次|天|晚)|一个.+另一个", purpose):
                first = "episode_count"
            if first == "episode_count" and not asks_about_detail(original_question):
                first = "dated_event" if hints.date_from else "event"
            if first not in lanes:
                lanes.append(first)
            if first in ('event', 'dated_event', 'detail'):
                details.append(question)
            if first == 'original':
                originals.append(question)
    except (RuntimeError, ValueError, OSError):
        lanes = []
        occasions = []
        ambiguous = True
    # A greeting or exclamation can be ambiguous before a clear question.
    # Only fall back to episode search if the whole turn lacked a clear purpose.
    ambiguous = not lanes and ambiguous
    if historical != past_clause and lanes == ['present']:
        lanes = ['event']
    if not lanes:
        lanes = ["event"]
    if len(lanes) > 1 and "present" in lanes:
        lanes.remove("present")
    return MaterialPlan(tuple(lanes), hints.date_from, hints.date_to, ambiguous=ambiguous,
                        past_clause=past_clause,
                        natural_feeling=natural_feeling,
                        scene_clues=occasions[0] if occasions else (),
                        single_occasion=len(occasions) == 1 and not other_history and len(clauses) <= 3,
                        day_detail=details[0] if 'day' in lanes and len(details) == 1 else '',
                        day_original=originals[0] if 'day' in lanes and len(originals) == 1 else '')
