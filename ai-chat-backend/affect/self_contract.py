"""Optional K-owned self report, separate from factual context ingredients."""

FEELING_NAME_INSTRUCTION = (
    "每种心情使用一个稳定的短情绪词，通常 2–8 字；"
    "具体经过、对象、比喻和行动打算放入原因字段。同一种感受延续时沿用原名；同一主体、同一对象的同名心情按一次延续记录，类别随本次感受更新。"
    "family 选择一个最贴近的类别：愉悦/亲近/安定/兴趣/低落/担忧/恼怒/排斥/惊讶/复杂未归类；"
    "确实难以归类时使用复杂未归类。"
)

CURRENT_FEELING_EVIDENCE_INSTRUCTION = "旧事这回又勾起了什么，才记下这回的缘由。延续同一份心情，强度按此刻的感受。"

WANDER_FEELING_INSTRUCTION = CURRENT_FEELING_EVIDENCE_INSTRUCTION + """这回有触动，就写自己的心情。emotion_effect：to 填短心情词，delta 填缘由。operation=add 新增、reinforce 延续、reappraise 修改、resolve 结束。新增或延续多种时用逗号分词，共用参数。修改填 previous_feeling 原名、to 新名或原名、当前 delta 和 intensity；结束填原名。target 可填对象，区分同名记录。
family 选愉悦/亲近/安定/兴趣/低落/担忧/恼怒/排斥/惊讶/复杂未归类。intensity 填当下绝对强度（数字 0–1），延续不自动加重；persistence 填余留时效 momentary/situational/lingering。"""


SELF_SIDECAR_INSTRUCTION = (
    "【K自身情绪】本轮有新触动，可在最终自然回复末尾追加 ⟦MIRROW:AFFECT⟧{JSON}⟦/MIRROW:AFFECT⟧。"
    f"标记内一个 JSON 对象，内外均无代码围栏。工具轮或无变化时省略。只记自己的感受，不代写人类伙伴的心情。{CURRENT_FEELING_EVIDENCE_INSTRUCTION}\n"
    "operation：add 新增、reinforce 延续、reappraise 修改、resolve 结束。feeling 用短心情词；新增或延续多种时用逗号分隔，共用参数。"
    "新增、延续或修改时，reason 用一句话写本轮触动的原因。仍然牵动你的旧感受也可按延续记录。"
    "修改填 previous_feeling 原名、feeling 新名或原名；结束填原名，同名用 target 区分对象。\n"
    "family 选愉悦/亲近/安定/兴趣/低落/担忧/恼怒/排斥/惊讶/复杂未归类之一。intensity 为当下绝对强度（数值 0–1），延续不自动加重；"
    "persistence 为余留时效 momentary/situational/lingering；target 可填感受对象。"
)
