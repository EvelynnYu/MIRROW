"""Phase contracts, separate from the factual context ingredients."""

from affect.self_contract import WANDER_FEELING_INSTRUCTION
from open_loops.sidecar import WANDER_OPEN_LOOP_INSTRUCTION
from .music_receipt import MUSIC_EXPRESSION_CONTRACT


CLOSEOUT_FIELDS = """closeout：summary 记刚才做了什么、有什么留在心里。几件事可连起来写，已有原话就沿用。retained_impression 可补一处不同的感受或细节，retained_node_ids 填对应节点 ID 数组。亲历、猜想、旧联想照各自的来处写。
share 是想不想告诉人类伙伴。真想接着做什么，就写 next_inclination_note，continue_next=true；两项开关均为布尔值。书柜选材记在 bookshelf_note。没挂念就留空。
next_run_delay_seconds 是歇多少秒再作下一次自由规划，0 用最小等待；timing_reason 写缘由。某件事想改天做，把日期记在念头里。本段换活动用 next_node_delay_seconds。
emotion_effect 记自己这次的变化，没变化填 changed=false。想建歌单、留言或许愿，写成想做的事，做成了见回执。
""" + WANDER_OPEN_LOOP_INSTRUCTION

NODE_REVIEW = """刚才哪一点让我想接着做，还是已经够了？
只输出 JSON：reflection、purpose_outcome={"obtained":"得到了什么","remaining":"还想做什么，可空"}、emotion_effect、continue_activity、abort_reason、extend_count、goal_reason、switch_to、switch_goal、next_node_delay_seconds、timing_reason、closeout。
继续写缘由，预计 count 已到而还想继续，extend_count 填正整数。换活动填 continue_activity=false、switch_to={"event_type":"类型","reason":"起意"}、switch_goal={"mode":"目标类型","value":null,"completion":"estimate或fixed"}；其余 switch_to=null。继续或换活动都填等待秒数和缘由。
继续填 closeout=null；结束、换活动或达到固定目标，当轮填 closeout。已有自述够用，reuse_account=true、reflection 留空；有新感受再写。reflection 足以收尾，closeout.summary 留空沿用。""" + "\n" + CLOSEOUT_FIELDS + "\n" + WANDER_FEELING_INSTRUCTION

SETTLEMENT = """刚才做了什么，心里留下了什么？中途停下就记已经过的那一段。已有原话够用就沿用。
只输出一层 JSON。summary 等字段和 purpose_outcome={"obtained":"得到的","remaining":"还想接着做的，可空"} 放在同一层。""" + "\n" + CLOSEOUT_FIELDS.removeprefix("closeout：") + "\n" + WANDER_FEELING_INSTRUCTION

MUSIC_REVIEW = """听歌后可提交一个 music_library_action，没有动作填 null；实际成功与否看后续回执：
create_playlist(name)：建 AI 的私密歌单；rename_playlist(playlist_id,name)：改名；delete_playlist(playlist_id)：删除 AI 创建的歌单；add_current_song(playlist_id)：加入本次歌曲；remove_song(playlist_id,song_id)：移除已有歌曲；set_default_playlist(playlist_id)：设 AI 默认收藏处。
对象填写 action 和所列参数，可附一句 reason。ID 来自当前材料；人类伙伴个人歌单只读，共有歌单可改名和增减歌曲，删除和默认收藏仅限 AI 的歌单。已在目标歌单的歌曲无需重复加入。""" + MUSIC_EXPRESSION_CONTRACT

XHS_REVIEW = """读完当篇，你可以留言（comment_text 写原话，通常两三句）、收藏（keep_post=true）、私信转发给人类伙伴（share_to_user=true），可以组合，也可以都不做。还想按同一目标读下一篇就继续这个活动；另有目的可在可选活动中选择续作。"""

XHS_CLOSEOUT = """想邀请人类伙伴亲自评论，可填写已读节点 xhs_share_node_id 及邀请草稿 xhs_comment_draft。想对她说说感想时，可选择本次活动的分享消息。"""

WORKSHOP_FACTS = "工作坊 actions 为空表示只读取状态；本次确认与验收分别见 evidence.new_plan_confirmation_job_ids、new_acceptance_job_ids，历史完成状态保留原时间身份。"
GAME_FACTS = "本次游玩发生在虚构作品中。start_next_chapter 是进入场景，play_step 才是作出选择；只有本次 game_complete 才确认本周目通关。选择与感受用自然语言记录，原始字段与完整路径留在游戏记录。"
