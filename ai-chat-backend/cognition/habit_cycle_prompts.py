"""Versioned examples for new cycles; saved cycles retain their original wires."""
import json

LEGACY_VERSION = 'habit-cycle-prompts-v2'
PATCH_VERSION = 'habit-cycle-prompts-v3'
VERSION = 'habit-cycle-prompts-v4'


def uses_patches(version):
    return version in {PATCH_VERSION, VERSION}


def output_limit(version):
    return 8192 if version in {VERSION, 'habit-once-v1'} else 4096


def extraction(contract, version):
    if version is None:
        return contract
    if version not in {VERSION, PATCH_VERSION, LEGACY_VERSION}:
        raise ValueError('cycle_prompt_version_unknown')
    start = contract.index('每个请求返回一项 habit_reviews:')
    end = contract.index('supported_no_change 选择', start)
    example = {'habit_reviews':[{'q':1,'outcome':'supported_no_change',
        'claims':[{'t':1,'claim':'目标 text 中语义完整的连续原文', 'evidence':[{'n':1}]}], 'sources':[]}]}
    result = (contract[:start] + '返回一个 JSON 对象，habit_reviews 是数组，本请求恰好一项：\n' +
        json.dumps(example, ensure_ascii=False) + '\n' + contract[end:] +
        '\n当前闭环只复核既有认识，outcome 为 supported_no_change 或 insufficient。'
        'claim 取自 targets[t].text；证据从 messages 选择。每份报告最多 32 条认识，只列有完整依据的认识。'
        '需要改书的材料保留为未获支持，本阶段没有事实写入动作。'
        '\n没有可支持的完整旧认识时返回：' +
        json.dumps({'habit_reviews':[{'q':1,'outcome':'insufficient','claims':[],'sources':[]}]},ensure_ascii=False))
    if version == VERSION:
        result += ('\n本次优先围绕请求 dimension 选择相关旧认识；未绑定目标时，完整目录仍为允许范围，'
                   '选择本次材料确实支持的具体认识即可，无需逐页遍历。'
                   'claim 从所选 targets[t].text 连续逐字复制，保留原标点和限定；'
                   'messages 原话仅用于 evidence，不能代替旧书 claim。'
                   '同一目标的同一 claim 只列一次，将支持它的消息编号去重合并到 evidence。')
    return result


def review(contract, version):
    if version is None:
        return contract
    if version not in {VERSION, PATCH_VERSION, LEGACY_VERSION}:
        raise ValueError('cycle_prompt_version_unknown')
    example = {'contract':'habit-scoped-review-v2','checks':[{
        'id':'对应 case.id 原样复制','checked_statement':'对应 case.statement 原样复制',
        'verdict':'supported_claim_found','issue':'missing_evidence','finding':'具体哪条完整旧认识由哪些原话支持',
        'basis':[{'n':1,'quote':'消息中的连续原文'}],
        'counterexample':{'t':1,'claim':'目标 text 中保留完整限定的连续原文','evidence':[{'n':1}]}}]}
    result = contract + ('\n以下示例仅适用于 kind=no_supported_claim：发现可支持旧认识时，finding 的解释须同时落实为 counterexample 字段；'
        '以下是完整返回结构，实际编号和原文取自本请求：\n' + json.dumps(example,ensure_ascii=False) +
        '\nmaterial_insufficient 与 claim 审核不填 counterexample。旧认识仅有部分条件获支持时，'
        '先核对是否存在独立成立的完整子句；解释中承认关键条件没有证据时，该完整认识不能判 supported。')
    if uses_patches(version):
        result = result.replace('已记录量能证明下限，不因未观测部分未知而否定已知事实。',
            '数量记录能证明同一数量命题的下限；statement 内的各项事实、条件和频率仍分别需要依据。'
            '只支持部分事实时，对整句给出缺口，并指出可独立成立的更窄旧文片段。')
        result = result.replace(',"quote":"消息中连续原文"', '')
        result = result.replace(', "quote": "消息中的连续原文"', '')
        result += ('\n本版 basis 只选择完整消息编号 [{"n":1}]，程序从冻结材料取得原文、说话人和时间。'
                   '所选编号仍须实际支持判断；supported 的依据范围取本 case 的 selected_evidence，'
                   '若其显式选择局部引文，程序保留所选引文范围，完整消息仍作语境。'
                   '每个输入 case.id 都须有独立结论；不得以一条结论代替其他 case。')
    if version == VERSION:
        result += ('\nkind=claim 时，完整 messages 中发现新的支持来源，而该 n 未在本 case.selected_evidence 中时，'
                   '返回 verdict=insufficient、issue=missing_evidence，在 basis 指出待补选的 n；'
                   '候选补选后再独立复审。counterexample.claim 同样从 targets[t].text 连续逐字复制，'
                   '保留原标点和完整限定，messages 仅作证据。')
    return result
