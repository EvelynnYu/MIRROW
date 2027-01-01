"""Versioned Xiaohongshu Android UI selectors and fixed screen markers."""
from __future__ import annotations

XHS_SELECTORS_VERSION = "xhs-android-ui-v1"
XHS_PACKAGE = "com.xingin.xhs"

NICKNAME_RES_ID = f"{XHS_PACKAGE}:id/nickNameTV"
MATRIX_NICKNAME_RES_ID = f"{XHS_PACKAGE}:id/matrixNickNameView"
NOTE_CONTENT_LAYOUT_RES_ID = f"{XHS_PACKAGE}:id/noteContentLayout"
NOTE_CONTENT_TEXT_RES_ID = f"{XHS_PACKAGE}:id/noteContentText"
COMMENT_LAYOUT_RES_ID = f"{XHS_PACKAGE}:id/commentLayout"

COMMENT_LAYOUT_SUFFIX = "/commentLayout"
MATRIX_NICKNAME_SUFFIX = "/matrixNickNameView"
NOTE_CONTENT_TEXT_SUFFIX = "/noteContentText"

CREATION_MARKERS = frozenset({
    "预览", "下一步", "发笔记", "存草稿", "保存草稿",
    "放弃编辑", "放弃修改", "继续编辑", "正在发布", "发送中",
})
SEARCH_TABS = frozenset({"全部", "用户", "商品", "图片", "视频", "地点", "综合", "店铺"})

COMMENT_ENTRY_TEXTS = frozenset({
    "说点什么...", "说点什么…", "说点什么吧...", "说点什么吧…",
    "发条评论...", "发条评论…",
    "留下你的想法吧", "留下你的想法吧...", "留下你的想法吧…",
    "善语结善缘...", "善语结善缘…", "爱评论的人运气都不差",
})
COMMENT_PLACEHOLDERS = COMMENT_ENTRY_TEXTS | frozenset({
    "对视频总结或提问...", "对视频总结或提问…",
})
COMMENT_ENTRY_DESC = "评论框"

VIDEO_PLAYER_DESCS = frozenset({"暂停", "播放"})
VERIFICATION_MARKERS = ("拖动滑块完成拼图", "请完成安全验证", "请输入验证码", "手机号登录")
