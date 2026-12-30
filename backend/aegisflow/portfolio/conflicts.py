"""So sánh phạm vi file của các plan."""

from aegisflow.context.globs import overlaps


def overlap(a: tuple[str, ...], b: tuple[str, ...]) -> tuple[tuple[tuple[str, str], ...], int]:
    """Các cặp mẫu có thể chỉ cùng một file; trả tối đa 20 cặp kèm tổng số."""
    pairs = tuple((left, right) for left in a for right in b if overlaps(left, right))
    return pairs[:20], len(pairs)
