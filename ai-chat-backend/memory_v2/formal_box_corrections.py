"""Cross-box corrections retain the two original message addresses."""
from .formal_box_parts import parts


def position(address):
    return tuple(int(n) for n in address[1:].split(':p'))


def source_pair(rows, earlier_part, later_part):
    def point(address):
        index, part = position(address)
        return {'message_id': rows[index-1].message_id, 'part': part}
    return {'earlier': point(earlier_part), 'later': point(later_part)}


def material(pair, by_id):
    def quote(point):
        index, row = by_id[point['message_id']]
        segment = parts(f's{index}', row.content)[point['part']-1]
        return {'speaker': row.role, 'recorded_at': row.timestamp, 'text': segment['text']}
    return {'先前说法': quote(pair['earlier']), '随后更正': quote(pair['later'])}
