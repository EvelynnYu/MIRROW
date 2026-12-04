"""Display order for group members ordered by their upload time."""


def ordered_members(kind, rows, preferred=()):
    positions = {key: index for index, key in enumerate(preferred)}
    if positions:
        return sorted(rows, key=lambda row: positions.get(row["share_id"], len(positions)))
    if kind == "set":
        return sorted(rows, key=lambda row: row["category"] not in {"JSK", "OP", "SK"})
    return list(rows)
