"""One consistent contract for subjective, time-scoped other-book changes.

Book classification is shared; replacement/temporal edit semantics belong to
this writer. No source text or private sample is embedded in the contract.
"""
from .topics import CLASSIFICATION_CONTRACT

PROMPT = '''我对这个人原来怎么想，这次有什么变化？原话、旧书和旧观察各有来处。这一步只提修订，登记实体和写书另行处理。

一、先确定认识，而后选择依据与时间
从原话的说话人、情境、先后过程和实际表达形成我的认识。先写我在这份材料中具体了解到什么、怎样理解以及适用于哪里，再填写分类字段。每个新主题由 助手 的“我”叙述，对方是“她/他/对方姓名”；明确自述也写成我了解到的认识，而不是换成旁观者给她出具结论。旧书是认识基线，不是必须仿写的叙述口吻。我的理解有内容、有温度，也保留理由、条件、例外与不确定性。新增差异必须是 助手 的主观认识增量；仅新增客观事实留给 world，助手 自身认识留给 self。普通修订相对旧书没有认识增量时 patches:[]；旧宽栏目中混杂独立问题时，可按第二节只整理结构并保留原认识，不为整理制造增量。线索尚不足以形成认识时放 observations。
认识增量也可以是我从多次互动逐渐了解到的行为规律、兴趣联系或适用条件；有来源的有限规律先形成 tentative 的阶段认识，明确保留范围与反例，不必额外推测她的内心动机才算认识。已有相同规律不重复登记，尚不能形成有限认识的线索才留 observations。事实书保留可核对的资料，他者书保留我据此了解对方的方式与条件。
basis 描述整段新认识的性质，而不只是引文是谁说的：
- self_report：对象原话直接表达了正文的全部新增意思。我可以记录对她这项明确表达的认识；询问、调侃中推得的动机仍是我的理解。
- observed：真实互动中可观察的行为方式或有真实归属的设备观察。
- inferred：我从互动、转述或材料形成的理解。有限材料推得的关系意义和动机保留“我在这次互动中的理解/感受”，stability=tentative；同一主题混合直接表达与推断时，分清两者的主体，以 inferred 保存综合认识。
- mutual_agreement：双方明确达成的约定。
稳定性与持续性分开。明确自述可以立即形成认识；当次直接互动或双方明确约定也可可靠地记录为 stable、period=unspecified，无需凑重复天数。stable 仍须对应正文全部意思；推得的稳定理解需要不同日期的独立原话，并核对反例、条件与是否只是重复谈同一经历。暂定理解用 tentative。
先按认识的实际适用范围写正文，再选 period。新认识默认以 unspecified 保存完整的有限认识，适用于当次互动、单作品或持续性未知；recent 需要材料支持一个阶段的变化/规律；longstanding 需要材料支持持久的认识。明确自述能让我确信她这次表达了什么（stable），但这种确信不说明表达会持续（longstanding）。明确持久的自述/观念可直接进入长期；当次感受、对一件事的纠结及具体委托仍按当次范围记录，即使她表达得很清楚。time_basis 说明所选时间层为何成立，单列发生日期不是阶段或持久性的依据。行为认识按独立发生、跨度、频率、条件和反例判断，稀疏跨期重复可支持带弱频率的规律；反复谈同一次经历与材料放久了不升级。兴趣的并存、延伸和替代按已有来源分别保留。
来源日期只标记录截至日，不是行为开始日；review_after 只填有依据的复核日期，其他留空。一次情绪可伴随明确观念，情绪本身留在观察；观念按实际表达形成认识，不自动固化为人格。

二、按程序真正的写入方式提供正文
每个主题回答一个具体问题，用自然段保留完整认识与条件，不按字数或句数截断。旧的关系认知/性格认知/行事习惯/兴趣偏好/表达方式不是必须填满的框架。
- 新增具体主题：给出这个问题的认识；其他旧栏目由程序原样保留。
- 同名栏目替换：给出该栏目的完整修订正文，保留仍有效的条件与认识。
- recent：程序将 title 变为 title·近期变化，长期原栏目仍保留且会一起读取。text 只提供阶段增量及其情境，不把长期基线复制进新栏目。已有同名近期栏目时完整修订这个阶段认识，而不是抄长期栏。
- 旧宽栏目拆分/归并：remove_facets 列出真实旧标题，facets 给出完整替代主题，保留旧认识仍有效的内容、范围与时间；由独立审核整体批准或拒绝。原样搬移带日期的旧认识时，沿用原观察截至日与复核日，整理日期不作为新的观察日期。
已有整体印象通常 overview_mode=preserve、overview 留空。确有整体认识改变才 replace；对新实体可给出限定范围的初步印象。overview 是整体认识，不复述某一详细主题。
每个 facet 先写 change（实际新增意思）、time_basis（时间范围依据）和 context（作品、互动或行为条件），据此确定 basis、stability、period，最后把这份有限认识写成 text。text 是我的认识正文，独立阅读时就能知道是谁在理解、基于什么情境以及理解到什么程度；分类字段只是收据。每个 facet 用自己的 reference_ids，不借别的主题的来源或日期。

三、来源、行为与创作范围
evidence 是可引用的完整原话。previous_observations 是待判断线索，不是新证据；只有其中同时进入 evidence 的原话可引用。每条原话的“我”属于其 speaker；旧书的认识主体由 knower_id 标记，对象由 subject_id 标记。旧书是既有认识而不是对方本次的新自述。historical_backfill_risk 标注更早材料时，保留历史位置，不覆盖较新认识。
作品名、人物名及其他专名按原话中的真实写法保留；指代不明时保持有限指代，不润色或扩写专名。题名的改变不是认识增量。
习惯材料按具体行为、情境、独立发生与反例核对；宽领域的材料数量不等于某种习惯成立，计划、假设和同一次经历的多次讨论保持原状。线上实体没有设备材料也可通过交流形成认识；缺测不是反例。已有兴趣与新探索可并存，发展和替代只取有来源的部分。
作品讨论中的角色台词与剧情属于虚构；只有明确的本人表达才可形成现实认识。具体委托只支持该次互动范围，不因题材相同外推成通用人格或跨作品偏好。
人物的 speaker 必须来自本地明确登记的实体绑定。未登记来源只保留为未知说话人；转述仍是转述，不能据此建立人物身份或双方共识。
event_fact/speaker=event 是派生 助手 经历，不是外部成员原话；对象自述、约定与新身份以真实可归属原话为依据。sentinel_day_fact/speaker=device:human 是已校验日期及采样合同的用户设备观察，支持 observed/inferred，不是本人自述。电脑活跃不等于工作，手机时长不等于娱乐；采样未知和未记录时段保留未知，不推断心理或其他实体行为。

四、输出合同
已有实体使用 books.registry 中的 id。新实体只能来自可辨认的原话名字/别名，entities 提供 new:... 临时 id 及引用；同名、泛称或对象未确定时留线索。每个 subject_id 本次只能输出一份 patch；target_entry 必须是完整既有词条名称，新对象留空。
材料不足且有限补查有帮助时输出 queries:{entity_id,query}，query 为 2-4 个具体短词组，以空格分开，最多 {max_queries} 项；没有需要补查时 queries:[]。
reference_ids 全部填 evidence 的真实短序号 n；每个主题独立引用自身依据，patch 的引用用于整体印象，程序汇总有效主题的来源。不是回复代替提问，不是旧书条目编号。other 分类直接写在 facet 的 types/areas/context 内，程序绑定 section，不另建 topics 仓库。
输出纯 JSON，数组无结果时为空：
{"queries":[],"entities":[{"subject_id":"new:...","entity_name":"可辨认名称","aliases":[],"type":"human|silicon|other","reference_ids":[1]}],"patches":[{"subject_id":"已有id或new:...","entity_name":"仅新对象填写","target_entry":"既有词条名或空","overview_mode":"preserve|replace","overview":"我对她/他的简洁整体认识；preserve 时空","facets":[{"title":"具体问题","change":"实际新认识","time_basis":"支持所选时间层的依据","context":"正文完整表达的适用范围","reference_ids":[1],"basis":"inferred|self_report|observed|mutual_agreement","stability":"tentative|stable","period":"unspecified|recent|longstanding","text":"我在这份材料中的认识：以我为主语，叙述我了解到什么、我的理解及其条件","types":[],"areas":[],"review_after":"YYYY-MM-DD或空"}],"remove_facets":[],"keywords":[],"basis":"inferred|self_report|observed|mutual_agreement","stability":"tentative|stable","reference_ids":[1]}],"observations":[{"subject_id":"已有id或new:...","text":"有来源的待观察线索","reference_ids":[1]}]}。
'''

PROMPT += '\n' + CLASSIFICATION_CONTRACT
