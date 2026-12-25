"""Keep executable source readable without counting inline image bytes as code."""
import base64
import hashlib
import re

INLINE_IMAGE = re.compile(r'data:image/(?:png|jpeg|jpg|webp|gif);base64,[A-Za-z0-9+/=\r\n]+', re.I)


def read(path):
    source=path.read_text(encoding='utf-8')
    images=[]
    def replace(match):
        mime,payload=match.group().split(',',1)
        try:
            data=base64.b64decode(''.join(payload.split()),validate=True)
        except ValueError:
            return match.group()
        identity=f'inline-image-{len(images)+1}'
        images.append({'id':identity,'mime':mime.split(';')[0][5:],
                       'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()})
        return identity
    if path.suffix.lower()=='.html':
        source=INLINE_IMAGE.sub(replace,source)
    if len(source.encode('utf-8'))>100000:
        raise ValueError('作品文本源码超过100KB；内嵌图片编码已单独排除')
    return source,{'images':images,'meaning':'仅在本轮源码副本中用id替代图片编码；浏览器执行原文件。此清单不是像素视觉输入或已通过测试。'}
