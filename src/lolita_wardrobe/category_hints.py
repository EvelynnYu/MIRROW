"""Explicit clothing-category words used by wardrobe imports."""
import re

# The purchased SKU takes precedence over a listing advertising several products.
CATEGORIES = (
    ("头饰", r"头饰|头箍|发箍|发带|帽子|贝雷帽|波奈特|(?<![a-z])(?:bnt|kc)(?![a-z])"),
    ("假发", r"假发|发套"), ("袜子", r"袜"), ("鞋", r"鞋|凉拖"),
    ("罩裙", r"罩裙"), ("衬裙", r"衬裙"), ("围裙", r"围裙"),
    ("腰封", r"腰封|束腰"), ("胸衣", r"胸衣"), ("内搭", r"内搭|打底衫"),
    ("衬衫", r"衬衫|衬衣"), ("外搭", r"开衫|罩衫|外搭"),
    ("外套", r"斗篷|外套|大衣"), ("SK", r"半裙|半身裙|(?<![a-z])sk(?![a-z])"),
    ("JSK", r"吊带裙|背心裙|(?<![a-z])jsk(?![a-z])"),
    ("OP", r"(?<![a-z])op(?![a-z])"),
)


def category_hints(text):
    return [cat for cat, pattern in CATEGORIES if re.search(pattern, text, re.I)]
