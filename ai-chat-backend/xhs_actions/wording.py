"""Literal spans of the delegation, indexed without interpreting what AI wants to do."""
import re

_QUOTED = re.compile(r'「([^「」]+)」|“([^“”]+)”|『([^『』]+)』|《([^《》]+)》')


def literal_sources(*turns):
    sources = {}
    for turn in turns:
        if not isinstance(turn, str) or not turn:
            continue
        for match in _QUOTED.finditer(turn):
            value = next(group for group in match.groups() if group is not None)
            if value not in sources.values():
                sources['q' + str(len(sources) + 1)] = value
    return sources
