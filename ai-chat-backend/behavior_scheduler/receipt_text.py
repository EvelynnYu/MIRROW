"""Render an already selected public record without changing its fields."""


def fields(value, names, *, labels=None):
    labels = labels or {}
    return "\n".join(f"{labels.get(key, key)}：{value[key]}" for key in names
                     if value.get(key) not in (None, "", [], {}))
