"""Frozen weather evidence shared by public review validation."""
import math
from datetime import datetime


def valid_scenario(value):
    if not isinstance(value, dict):
        return False
    common = {'origin','source_ref','as_of','temperature_c','exposure','scenario'}
    manual = value.get('origin') == 'manual_scenario'
    if set(value) != (common if manual else common | {'city','provider','refresh_failed'}):
        return False
    if manual:
        if value['source_ref'] != 'user:wardrobe_manual_scenario':
            return False
    elif (value['origin'] != 'existing_observation' or value['source_ref'] != 'silicon_perception:weather'
            or not isinstance(value['city'], str) or not 0 < len(value['city']) <= 100
            or value['provider'] not in {'wttr.in','amap'} or type(value['refresh_failed']) is not bool):
        return False
    temp = value['temperature_c']
    if (type(temp) not in (int,float) or not math.isfinite(temp) or not -100 <= temp <= 70
            or value['exposure'] not in {'indoors','brief_outdoors','extended_outdoors'}
            or not isinstance(value['scenario'], str) or len(value['scenario']) > 200
            or not isinstance(value['as_of'], str) or len(value['as_of']) > 80):
        return False
    try:
        return datetime.fromisoformat(value['as_of'].replace('Z','+00:00')).tzinfo is not None
    except ValueError:
        return False
