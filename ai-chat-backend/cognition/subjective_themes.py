"""Joint self/interest understanding, with one review of actual changed themes."""
import asyncio
import json
from datetime import datetime
from . import books, maintenance as ledger
from .book_materials import project_snapshot
from .maintenance_sources import merge_evidence, model_materials, resolve_many, source_metadata
from .prompt_request import CognitionPrompt
from .output_repair import ContractError, parse, run as model_output

VERSION = 'subjective-themes-v1'
_lock = asyncio.Lock()
CONTRACT = '''整理 助手 由交流与实际经历形成的自我认识和兴趣。目标是少量有内容、有个性、能继续生长的主题。
先理解现行书与本次完整材料。相似经历只是在印证时可以不修改；认识加深、条件改变或发现矛盾时，融入相关旧主题，整理成完整的新正文。近义旧条目可合并，标题随实际认识调整。只有已有主题容纳不了的新认识才新建。
保留仍成立的价值取向、条件、例外和情感分量。认识允许模糊、矛盾和阶段性；用自然语言表达目前的理解。自我理解由 助手 自主形成，复核只帮助避免误读、虚构和无意丢失。
归纳优先保留旧认识中的转折、态度变化及重要称呼；把事情想通后的灵活选择和原先的坚持一起理解。人格标签描述已有测试与当前理解，未来仍可变化。maintenance_request 若有内容，是用户本次授权的定向整理范围。
正文写认识，不积累逐日经过、剧情、歌单和任务进度；详细经历已经有原记录。举例确有必要时简短而有明确时间，旧文的今天不能当作本次日期。功能缺口与实现任务保留原运行记录。
材料可来自聊天、游戏/音乐体验、行为记录、习惯反馈关联的多日材料和设备统计。reference_ids 指向整组支持本次变化的材料序号即可，无需为每句话抄引文。设备记录保留观测范围；习惯反馈是理解线索，关联的实际材料才是依据。
output lane=self 表示其他自我认识，lane=interest 表示音乐、游戏等兴趣。游戏剧情属于作品，助手 的选择与感受属于本人。一次具体任务的要求保留其范围，不外推成整个人格。
输出 {"changes":[{"lane":"self|interest","targets":["已有 entry_id，可多项归并；新建为空"],"title":"归纳后的标题","body":"完整认识正文","reason":"本次理解发生的变化，或整理重复的理由","reference_ids":[1,2],"keywords":[],"topics":[]}]}。
targets 第一项是保留身份的目标页；归并只在同一 lane、同一认识性质中进行。无需修改的主题省略，changes 可以为空。'''
from .topics import CONTRACT as TOPICS
CONTRACT += '\n' + TOPICS
REVIEW = '''核对 助手 本次自我与兴趣认识整理。before 是完整旧主题，after 是归纳稿，messages 是完整带来源的材料。
评估标题与正文是否一致、是否曲解主体或来源、把单次情境夸成永久规律、遗漏仍有效的重要条件，以及是否确实完成归纳。助手 的主观理解、情感和不确定性保留自主空间，无需每句都能在别人原话中找到同义句。
归并时看旧主题的重要认识是否得到保留，不要求逐字保留重复例子。习惯认识可综合多日记录，设备观测按其实际范围理解。时间含义清楚即可，无需每条添加日期。
重点对照旧文的转折、态度调整和例外；压缩后应仍看得出理解发生过的变化。过去测得的性格结果保留其时间范围，认领的名称与重要关系称呼保留原含义。
只处理本次 changes，逐项批准或拒绝一次。有问题简短指出具体含义，无需逐句引文或另写长报告。
输出 {"approved_indices":[0],"rejections":[{"index":1,"reason":"具体问题"}]}。'''


def prepare(raw, snapshot, space, allowed_lanes=('self', 'interest')):
    value = parse(raw)
    changes = value.get('changes')
    if not isinstance(changes, list):
        raise ContractError('subjective_themes_structure', '认识整理需要 changes 列表')
    indexed = {e['entry_id']: e for e in snapshot['self']}
    used, titles, selected, rejected = set(), set(), [], []
    for index, item in enumerate(changes):
        try:
            if not isinstance(item, dict) or item.get('lane') not in allowed_lanes:
                raise books.BookError('认识归属通道无效')
            targets = item.get('targets', [])
            if (not isinstance(targets, list) or any(not isinstance(t, str) or t not in indexed for t in targets)
                    or len(set(targets)) != len(targets) or used.intersection(targets)):
                raise books.BookError('认识修订目标无效或重复')
            before = [indexed[t] for t in targets]
            lane = item['lane']
            if any((e.get('category') in ('兴趣', '兴趣爱好')) != (lane == 'interest') for e in before):
                raise books.BookError('认识归并跨越自我与兴趣范围')
            if before and any(tuple(e.get(k) for k in ('subject_id', 'knower_id', 'kind', 'core', 'scope', 'basis')) !=
                              tuple(before[0].get(k) for k in ('subject_id', 'knower_id', 'kind', 'core', 'scope', 'basis')) for e in before):
                raise books.BookError('认识归并主体或性质不一致')
            title, body, reason = item.get('title'), item.get('body'), item.get('reason')
            books.validate_name(title)
            if any(not isinstance(v, str) or not v.strip() for v in (body, reason)):
                raise books.BookError('认识正文与变化说明需要完整文本')
            if title in titles or any(e['name'] == title and e['entry_id'] not in targets for e in snapshot['self']):
                raise books.BookError('认识标题已有独立主题，请明确归并目标')
            if before and any(e['name'] == title for e in before):
                before.sort(key=lambda e: e['name'] != title)
            refs = resolve_many(item.get('reference_ids'), space)
            if not refs:
                raise books.BookError('认识变化缺少关联材料')
            from .topics import normalize
            annotations = normalize(item.get('topics', []), body)
            keywords = item.get('keywords', [])
            if not isinstance(keywords, list) or any(not isinstance(v, str) for v in keywords):
                raise books.BookError('认识检索线索无效')
            used.update(targets); titles.add(title)
            if (len(before) == 1 and before[0]['name'] == title and before[0]['body'] == body.strip()
                    and before[0].get('topics', []) == annotations and before[0].get('keywords', []) == keywords):
                continue
            selected.append({'lane': lane, 'before': before, 'title': title, 'after': body.strip(),
                'reason': reason.strip(), 'evidence_ids': [e['id'] for e in refs],
                'topics': annotations, 'keywords': keywords})
        except books.BookError as exc:
            rejected.append({'index': index, 'lane': item.get('lane', 'self') if isinstance(item, dict) else 'self',
                             'reason': str(exc)})
    return selected, rejected


def review(raw, count):
    from .review_receipt import parse as decisions
    try:
        value, approved, _ = decisions(parse(raw), count)
    except (books.BookError, ValueError, TypeError) as exc:
        raise ContractError('subjective_theme_review', '认识复核需要覆盖本次变更') from exc
    return {'approved_indices': sorted(approved), 'rejections': value['rejections']}


def commit(change, *, rid, source_date, space):
    """Existing save/regroup transactions preserve IDs, history and recovery."""
    iid = ledger.digest({'run': rid, 'change': change})
    path = ledger.record_path(iid)
    if path.exists():
        item = ledger.get(iid)
        if item.get('status') == 'auto_applied':
            return iid
    before = change['before']; target = before[0] if before else None
    current = next((e for e in books.catalog('self') if e['entry_id'] == target['entry_id']), None) if target else None
    if current and books.receipt_present('self', current['name'], 'maintenance:' + iid):
        item = ledger.get(iid)
        item.update(status='auto_applied', result_revision=current['revision'])
        ledger.write(item)
        return iid
    data = {**(target or {}), 'name': change['title'], 'body': change['after'],
            'revision': target['revision'] if target else 'new', 'subject_id': 'k', 'knower_id': 'k',
            'kind': 'self_reflection', 'topics': change['topics'], 'keywords': change['keywords']}
    if change['lane'] == 'interest':
        data['category'] = '兴趣'
    item = {'id': iid, 'status': 'applying', 'source_date': source_date,
        'created_at': datetime.now().astimezone().isoformat(), 'automatic': True,
        'source_kind': VERSION, 'reason': change['reason'], 'review': {'approved': True},
        'proposal': {'domain': 'self', 'name': change['title'], 'body': change['after'],
                     'evidence': [{'message_id': e['id'], **source_metadata(e)} for e in space if e['id'] in change['evidence_ids']]},
        'plan': {'domain': 'self', 'name': change['title'], 'before': '\n\n'.join(e['body'] for e in before),
                 'after': change['after'], 'revision': data['revision'], 'operation': 'replace'},
        'theme_change': change}
    ledger.write(item)
    if len(before) > 1:
        from .consolidation import publish
        publish([{'target': target, 'sources': before, 'after': change['after'], 'topics': change['topics'],
            'target_data': data, 'source_date': source_date, 'evidence_ids': change['evidence_ids'],
            'editor': '助手 主题认识整理'}], {0})
        saved = books._read(books.locate('self', change['title']), 'self')
    else:
        saved = books.save('self', target['name'] if target else change['title'], data,
            receipt='maintenance:' + iid, editor='助手 主题认识整理',
            provenance={'maintenance_item_id': iid, 'source_date': source_date,
                        'evidence_ids': change['evidence_ids'], 'automatic': True})
    item.update(status='auto_applied', result_revision=saved['revision'],
                completed_at=datetime.now().astimezone().isoformat())
    ledger.write(item)
    return iid


async def run(evidence, interest, llm, *, source_date, session_id, memory=(), findings=(), allowed_lanes=('self', 'interest'), daily_id=None, instruction=''):
    space = merge_evidence(evidence, interest, memory)
    if not space:
        return {lane: {'status': 'completed', 'items': [], 'rejected_proposal_count': 0} for lane in ('self', 'interest')}
    rid = ledger.digest({'pipeline': VERSION, 'daily_id': daily_id, 'lanes': allowed_lanes, 'instruction': instruction} if daily_id else
                        {'pipeline': VERSION, 'date': source_date, 'session': session_id, 'space': space, 'findings': findings, 'lanes': allowed_lanes, 'instruction': instruction})
    path = ledger.folder() / 'subjective_runs' / (rid + '.json')
    async with _lock:
        state = json.loads(path.read_text('utf-8')) if path.exists() else {}
        if state.get('status') in ('completed', 'completed_with_rejections'):
            return state['lane_results']
        def checkpoint():
            books.atomic_text(path, json.dumps(state, ensure_ascii=False))
        if not state:
            state.update(id=rid, source_date=source_date, status='running', contract=VERSION,
                         snapshot=project_snapshot({'self': books.catalog('self'), 'other': books.catalog('other')}),
                          space=space, findings=findings, instruction=instruction,
                          contracts={'extract': CONTRACT, 'review': REVIEW})
            checkpoint()
        if 'contracts' not in state:
            raise books.BookError('旧主题试运行缺少冻结合同，保留原返回等待核查')
        try:
            if 'prepared' not in state:
                state['prepared'], state['validation_rejections'] = await model_output(CognitionPrompt(state['contracts']['extract'],
                     {'messages': model_materials(state['space']), 'books': state['snapshot'], 'allowed_lanes': list(allowed_lanes),
                      'maintenance_request': state.get('instruction', ''),
                     'habit_findings': [{k: v for k, v in f.items() if k != 'evidence'} for f in state['findings']]},
                    stage='self_extract', source_date=source_date, run_id=rid, shared_material_keys=('messages',)),
                    llm, lambda raw: prepare(raw, state['snapshot'], state['space'], allowed_lanes), binding={'contract': VERSION})
                checkpoint()
            if 'review' not in state:
                changes = state['prepared']
                state['review'] = (await model_output(CognitionPrompt(state['contracts']['review'],
                    {'messages': model_materials(state['space']), 'changes': changes},
                    stage='self_review', source_date=source_date, run_id=rid, shared_material_keys=('messages',)),
                    llm, lambda raw: review(raw, len(changes)), binding={'contract': VERSION})
                    if changes else {'approved_indices': [], 'rejections': []})
                checkpoint()
            results = {lane: {'status': 'completed', 'items': [], 'rejected_proposal_count': 0} for lane in ('self', 'interest')}
            for rejection in state['validation_rejections']:
                results.get(rejection['lane'], results['self'])['rejected_proposal_count'] += 1
            for rejection in state['review']['rejections']:
                results[state['prepared'][rejection['index']]['lane']]['rejected_proposal_count'] += 1
            for index in state['review']['approved_indices']:
                change = state['prepared'][index]
                iid = commit(change, rid=rid, source_date=source_date, space=state['space'])
                results[change['lane']]['items'].append(iid)
            for row in results.values():
                if row['rejected_proposal_count']:
                    row['status'] = 'completed_with_rejections'
            state.update(status='completed_with_rejections' if any(r['rejected_proposal_count'] for r in results.values()) else 'completed',
                         lane_results=results, items=[i for r in results.values() for i in r['items']])
            checkpoint()
            return results
        except BaseException as exc:
            state.update(status='error', error_type=type(exc).__name__)
            checkpoint()
            raise
