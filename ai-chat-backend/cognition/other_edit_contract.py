"""Explicit paragraph edits for fresh other-book jobs; frozen jobs stay v10."""
from .other_extract_contract import PROMPT as LEGACY_PROMPT
from .other_review_contract import REVIEW as LEGACY_REVIEW

VERSION = 'other-delta-v1'

_WRITING = '''二、按实际增删提供正文
每个主题回答一个具体问题。程序保留旧书，由你提出本次的认识增量。
- 默认 operation=add：text 只写新认识及其完整条件；程序在同名栏目末尾追加，旧段落原样保留。已存在的意思无需重复写入，没有增量时 patches:[]。
- 有来源支持修正旧认识时 operation=replace：old_text 逐字复制需要修改的完整旧自然段（可以连续多段），text 给出这些段落的修订正文，reason 说明为什么修订以及哪些旧条件仍有效。base_revision 填目标书的 revision。程序只替换唯一匹配的这些段落，其余段落保留。
- recent 的标题由程序变为 title·近期变化；同名近期栏也按 add/replace 操作。新段落由程序标注自己的来源日期，旧段落的日期保留。
- 日常整理按内容增量更新。旧宽栏目如需要整理，可在明确修正所引用旧段落时重新组织该段；本合同 remove_facets 保持空数组，整栏撤并另行处理。
已有整体印象默认 overview_mode=preserve、overview 留空。确有整体认识改变才 replace，并提供 overview_edit:{old_text,reason} 和 base_revision；old_text 是完整原整体印象。新对象给出限定范围的初步印象。overview 是整体认识，不复述某一详细主题。
每个 facet 写 change（实际新增意思）、time_basis（时间范围依据）和 context（作品、互动或行为条件），并据此确定 basis、stability、period。text 由 助手 以“我”表达具体认识、理由、范围与不确定性；每个主题使用自己的 reference_ids。

'''

# Keep the old contract byte-for-byte available for saved extraction identities.
_start = LEGACY_PROMPT.index('二、按程序真正的写入方式提供正文')
_end = LEGACY_PROMPT.index('三、来源、行为与创作范围')
PROMPT = (LEGACY_PROMPT[:_start] + _WRITING + LEGACY_PROMPT[_end:]).replace(
    '；旧宽栏目中混杂独立问题时，可按第二节只整理结构并保留原认识，不为整理制造增量', '')
PROMPT = PROMPT.replace('"overview_mode":"preserve|replace",',
    '"base_revision":"replace 时填写当前 revision",'
    '"overview_edit":{"old_text":"修改整体印象时的完整旧文","reason":"修订理由"},'
    '"overview_mode":"preserve|replace",').replace('"facets":[{"title":',
    '"facets":[{"operation":"add|replace","old_text":"replace 时填写完整旧段落",'
    '"reason":"replace 的来源与修订理由","title":')

REVIEW = LEGACY_REVIEW + '''
本次使用 other-delta-v1 段落增量合同。edit 是程序计算的实际操作：added_text 是新增正文，removed_text 是明确被替换的旧段落，reason 是提取器的修订理由。
完整 before/after 与 entry_before/entry_after 用于理解语境和检查重复；theme_claims.after 只包含本次需要审核的新文字。grounds/retained 覆盖 theme_claims.after 即可，程序已经原样保留的其余旧文无需重新对照来源。
add 只批准有认识增量的新增段落。replace 同时审核两个方向：新正文是否有依据，以及旧段落中的条件、例外和认识为何可以这样修改。已有认识仍有效的部分应保留于修订正文；仅有新经历而无修正理由时应拒绝 replace，保留原书。
批准 replace 时在该项 findings 增加 replacement:{old_text,reason,n,quote}：old_text 逐字取 edit.removed_text，reason 具体说明修订对旧认识各部分的影响及仍保留的内容，n/quote 绑定支持此次修正的本主题原话。仅复述新认识不构成旧认识可以撤回的理由。add 无需此字段。仍在同一轮内独立批准或拒绝各候选，不改写候选。
'''


def for_stage(state):
    """New work opts in once; an existing preparation keeps its old contract."""
    if state is not None:
        if 'edit_contract' in state:
            return state['edit_contract']
        if any(key in state for key in ('identity', 'prepared', 'extraction_checkpoint')):
            return None
    from .other_theme_contract import VERSION as theme_version
    return theme_version
