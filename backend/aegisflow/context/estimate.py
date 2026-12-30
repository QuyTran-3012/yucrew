"""Ước lượng token theo byte UTF-8."""


def estimate(text: str) -> int:
    return (len(text.encode("utf-8")) + 2) // 3
