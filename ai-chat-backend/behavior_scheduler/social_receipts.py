"""Useful social-tool results for both the visible receipt and model follow-up."""
from .receipt_text import fields, state


def publication(value):
    parts = ['小红书发布：' + state(value.get('status')),
             fields(value, ('task_id', 'title', 'body', 'cover_text', 'error'),
                    labels={'task_id': '发布任务编号', 'body': 'AI写的正文', 'cover_text': '封面文字', 'error': '执行阻碍'})]
    # Account identity, transport verification hashes and device diagnostics
    # remain in xhs_publication/the domain store, not in conversational prose.
    return '\n'.join(p for p in parts if p)


def _target(value):
    parts = [fields(value, ('note_title', 'note_author', 'note_body', 'note_body_scope',
                            'actor_name', 'actor_relationship', 'comment_text'), labels={
        'note_title': '原帖标题', 'note_author': '原帖作者', 'note_body': '原帖文字',
        'note_body_scope': '文字读取范围', 'actor_name': '评论者',
        'actor_relationship': '已核验的关系', 'comment_text': '原评论'})]
    for row in value.get('thread') or []:
        if (row.get('actor_name'), row.get('text')) == (value.get('actor_name'), value.get('comment_text')):
            continue
        parts.append(fields(row, ('actor_name', 'text'), labels={'actor_name': '同帖评论者'}))
    return '\n'.join(p for p in parts if p)


def _interaction(item):
    parts = [fields(item, ('id',), labels={'id': '互动编号'})]
    target = item.get('target')
    if target:
        parts.append(_target(target))
        prior = item.get('existing_reply')
        if prior:
            parts.append(fields(prior, ('state','id','text'), labels={'state':'已有回复状态','id':'原回复任务','text':'已有回复原文'}))
        else:
            parts.append('这个已核对楼层在回复账本中还没有发送记录。')
    else:
        parts.append('仅发现通知，尚未读取原帖与评论。')
        parts.append(fields(item.get('incoming') or {}, ('actor_name', 'notification_text', 'observed_at'),
                            labels={'actor_name': '发起人', 'notification_text': '通知原文', 'observed_at': '发现时间'}))
    reading = item.get('image_reading') or {}
    if reading:
        parts.append('原帖图片独立观察：' + ('已覆盖全部图片' if reading.get('image_coverage') == 'all_gallery_pages_observed'
                                          else '图片覆盖尚不完整或未确认'))
        parts.append('仅限实际取得的静态画面；视频未播放。')
        parts.append(fields(reading, ('state', 'created_at', 'capture_status'), labels={'created_at': '首次图像读取时间'}))
        for page in reading.get('pages') or []:
            parts.append(fields(page, ('page', 'total', 'state', 'captured_at', 'observation', 'visible_text', 'limitations'),
                                labels={'total': '总页数', 'state': '图像读取状态'}))
    return '\n'.join(p for p in parts if p)


def interactions(value):
    parts = ['小红书互动：' + state(value.get('status'))]
    if 'items' in value:
        scope = '回看历史通知' if value.get('scope') == 'history' else '新增通知'
        parts.append(f"本次发现 {len(value['items'])} 条（{scope}）。")
        parts.append(fields(value, ('coverage', 'observed_at'), labels={'observed_at': '发现时间'}))
        if value.get('scope') == 'new' and 'pending_items' in value:
            parts.append('待互动（由早到晚）：')
            for row in value['pending_items']:
                incoming = row['incoming']
                state_text = {'pending':'待处理','in_progress':'已被领取','verify':'只核验原回复'}[row['queue_state']]
                parts.append(f"{incoming.get('source_time') or incoming.get('source_day','')} {incoming['actor_name']} "
                             f"{incoming['notification_text']}（{state_text}，互动编号 {row['id']}）"
                             + (f" 回复任务 {row['reply_id']}" if row.get('reply_id') else ''))
            if not value['pending_items']:
                parts.append('当前没有已记录的待互动。')
        else:
            parts.extend(_interaction(item) for item in value['items'])
    if value.get('interaction'):
        parts.append(_interaction(value['interaction']))
    reply = value.get('xhs_reply')
    if reply:
        parts.append(fields(reply, ('id', 'interaction_id'), labels={'id': '回复任务编号', 'interaction_id': '互动编号'}))
        parts.append(_target(reply.get('target') or {}))
        parts.append('AI写的回复：' + str(reply.get('text') or ''))
        parts.append(fields(reply, ('error',), labels={'error': '执行阻碍'}))
    return '\n'.join(p for p in parts if p)


def browse(value):
    parts = ['小红书浏览：' + state(value.get('status'))]
    barrier = value.get('barrier') or value.get('error')
    reasons = {'device_disconnected': '专用手机未连接', 'wander_runtime_unavailable': '浏览执行器尚未就绪',
               'profile_listing_stalled': '主页列表停滞，未确认已读到末尾',
               'no_feed_cards': '页面未识别到可读帖子', 'no_new_feed_cards': '当前页面没有新的可读帖子'}
    from wander_manager.xhs_request import TASK_ERRORS
    from wander_manager.xhs_readable_post import OPEN_ERRORS
    reasons.update(TASK_ERRORS)
    reasons.update(OPEN_ERRORS)
    if barrier:
        parts.append('执行阻碍：' + reasons.get(barrier, str(barrier)))
    if value.get('feedback') and value['feedback'] != reasons.get(barrier, str(barrier)):
        parts.append(value['feedback'])
    if value.get('task_id'):
        parts.append('续读任务编号：' + str(value['task_id']))
    if 'can_continue_now' in value:
        parts.append('当前可继续读取：' + ('是' if value['can_continue_now'] else '否'))
    if 'resumable' in value:
        parts.append('此任务可续读：' + ('是' if value['resumable'] else '否'))
    parts.append(fields(value, ('progress', 'coverage', 'limitations'), labels={'progress': '阅读进度'}))
    posts = value.get('posts') or []
    if not posts:
        parts.append(fields(value, ('title', 'content_summary', 'evidence_excerpt', 'source_url', 'aggregate_summary'),
                            labels={'evidence_excerpt': '实际取得的片段', 'source_url': '来源链接', 'aggregate_summary': '已读概况'}))
    for i, post in enumerate(posts, 1):
        parts.append(f"第 {i} 篇：{post['title']}")
        parts.append(fields(post, ('node_id', 'source_id'), labels={'node_id': '评论定位编号', 'source_id': '来源编号'}))
        material = post.get('material') or {}
        # Full selected article/image evidence takes precedence over repeated
        # summaries/excerpts and cross_post_summary_material copies.
        if material.get('article_text'):
            parts.append(fields(material, ('article_text',)))
        else:
            # Image observations may accompany a text excerpt, not replace it.
            summary = material.get('content_summary') or post.get('summary')
            excerpt = post.get('evidence_excerpt')
            parts.append(fields({'summary': summary, 'evidence_excerpt': excerpt if excerpt != summary else ''},
                                ('summary', 'evidence_excerpt'), labels={'evidence_excerpt': '实际取得的片段'}))
        gallery = material.get('gallery') or {}
        if gallery.get('declared_total'):
            page_list = '、'.join(str(page) for page in gallery.get('captured_pages', []))
            parts.append(f"图集共 {gallery['declared_total']} 页，本次取得第 {page_list} 页。" if page_list
                         else f"图集共 {gallery['declared_total']} 页，本次未取得可核验的图片。")
        video_reading = material.get('video_reading') or {}
        if isinstance(video_reading, dict) and video_reading.get('has_material'):
            if video_reading.get('channels_used'):
                parts.append('视频读取通道：' + '、'.join(str(c) for c in video_reading['channels_used']))
            if video_reading.get('diandian_summary'):
                parts.append(str(video_reading.get('diandian_source_note') or '点点视频摘要') + '：'
                             + str(video_reading['diandian_summary']))
            if video_reading.get('audio_transcript'):
                parts.append('视频语音转写：\n' + str(video_reading['audio_transcript']))
            music = video_reading.get('music_analysis') or {}
            if isinstance(music, dict) and music.get('structure_summary'):
                parts.append('视频配乐结构：' + str(music['structure_summary']))
            if video_reading.get('audio_scope') and video_reading.get('audio_scope') not in {'disabled', 'analyzed'}:
                parts.append('音频采集范围：' + str(video_reading.get('audio_note') or video_reading['audio_scope']))
        parts.append(fields(material, ('image_observations', 'retrieved_at', 'coverage', 'limitations')))
        ref = post.get('reliable_source') or {}
        if ref.get('url'):
            parts.append('来源链接：' + ref['url'])
    return '\n'.join(p for p in parts if p)
