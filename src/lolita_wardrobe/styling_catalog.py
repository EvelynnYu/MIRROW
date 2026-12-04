"""Frozen, complete candidate catalogues and numbered image sheets for wardrobe hosts."""
from collections import defaultdict
from io import BytesIO
from math import ceil, sqrt
from PIL import Image, ImageDraw, ImageFont, ImageOps

SHEET_SIZE = 16
MAIN_DRESS_CATEGORIES = frozenset({'JSK', 'OP', 'SK'})
_CATEGORY_LABELS = dict(zip(
    'JSK OP SK 胸衣 衬衫 内搭 打底裙 衬裙 裙撑 外搭 外套 围裙 罩裙 腰封 假发 头饰 耳饰 颈饰 手饰 袜子 鞋 包'.split(),
    'JSK|OP|SK|Bodice|Blouse|Inner top|Slip|Underskirt|Petticoat|Outer layer|Coat|Apron|Overskirt|Waist cincher|Wig|Headwear|Earrings|Neckwear|Wristwear|Socks|Shoes|Bag'.split('|'),
))
_CATEGORY_ORDER = {category: index for index, category in enumerate(_CATEGORY_LABELS)}

def garment_order(item):
    category = item['category']
    return _CATEGORY_ORDER.get(category, len(_CATEGORY_ORDER)), category, str(item.get('id', ''))


def selection_slot(category):
    """Return the mutually-exclusive selection slot for a current invitation."""
    return '主体裙' if category in MAIN_DRESS_CATEGORIES else category

def select_candidates(fixed, inventory, seed):
    """Freeze every compatible item with a source image, in a stable category order."""
    del seed  # Kept in the API so existing callers retain their invitation identity contract.
    if sum(item['category'] in MAIN_DRESS_CATEGORIES for item in fixed) > 1:
        raise ValueError('一套搭配只能固定一件主裙')
    chosen = list(fixed)
    used = {i['id'] for i in chosen}
    occupied = {selection_slot(item['category']) for item in fixed}
    for item in inventory:
        if item.get('image_path') and item['id'] not in used and selection_slot(item['category']) not in occupied:
            chosen.append(item)
            used.add(item['id'])
    return sorted(chosen, key=garment_order)

def _sheet_font():
    for name in ('msyh.ttc', 'NotoSansCJK-Regular.ttc', 'PingFang.ttc', 'wqy-zenhei.ttc'):
        try:
            return ImageFont.truetype(name, 26), True
        except OSError:
            continue
    try:
        return ImageFont.truetype('DejaVuSans.ttf', 26), False
    except OSError:
        return ImageFont.load_default(), False

def category_pages(rows):
    pages = defaultdict(list)
    for number, item in enumerate(rows, 1):
        pages[item['category']].append((number, item))
    result = []
    for category, entries in pages.items():
        total = ceil(len(entries) / SHEET_SIZE)
        for page in range(total):
            label = category if total == 1 else f'{category} · {page + 1}/{total}'
            result.append((label, entries[page * SHEET_SIZE:(page + 1) * SHEET_SIZE]))
    return result


CELL_WIDTH, CELL_HEIGHT, MARGIN, HEADER = 240, 246, 12, 44


def sheet_cell(count, index):
    columns = ceil(sqrt(count))
    return MARGIN + index % columns * CELL_WIDTH, MARGIN + HEADER + index // columns * CELL_HEIGHT


def category_sheet(category, entries, source, fixed_ids=()):
    count = len(entries)
    columns = ceil(sqrt(count))
    width = MARGIN*2 + columns*CELL_WIDTH
    height = MARGIN*2 + HEADER + ceil(count/columns)*CELL_HEIGHT
    canvas = Image.new('RGB',(width,height),'#faf7f4')
    draw = ImageDraw.Draw(canvas)
    font,localized = _sheet_font()
    draw.rounded_rectangle((MARGIN,MARGIN,width-MARGIN,MARGIN+HEADER-5),radius=7,fill='#513c4d')
    base, separator, page = category.partition(' · ')
    heading = category if localized else _CATEGORY_LABELS.get(base, 'Other') + (f' · {page}' if separator else '')
    draw.text((MARGIN+12,MARGIN+18),heading,
              font=font,anchor='lm',fill='white')
    for index,(number,item) in enumerate(entries):
        x,y = sheet_cell(count,index)
        draw.rounded_rectangle((x+2,y+2,x+CELL_WIDTH-3,y+CELL_HEIGHT-4),radius=6,fill='white')
        with Image.open(source(item['image_path'])) as im:
            thumb = ImageOps.exif_transpose(im).convert('RGBA')
            thumb.thumbnail((CELL_WIDTH-12,CELL_HEIGHT-54))
            canvas.paste(thumb,(x+(CELL_WIDTH-thumb.width)//2,y+5+(CELL_HEIGHT-54-thumb.height)//2),thumb)
        caption = f'{number:02}'
        if item['id'] in fixed_ids:
            draw.rounded_rectangle((x+7,y+CELL_HEIGHT-45,x+154,y+CELL_HEIGHT-8),radius=8,fill='#f1d7da')
            caption += '  主选' if localized else '  Fixed'
        draw.text((x+12,y+CELL_HEIGHT-27),caption,font=font,anchor='lm',fill='#392c37')
    buf=BytesIO()
    canvas.save(buf,'JPEG',quality=88)
    return buf.getvalue()


def contact_sheets(rows, source, fixed_ids=()):
    return [(category,category_sheet(category,entries,source,fixed_ids))
            for category,entries in category_pages(rows)]
