"""Chọn tối đa năm model; kiểm lại chỉ các model đang được bật."""


def models_to_check(form, defaults, known=None):
    cli = "claude" if form["provider"] == "anthropic" else "codex"
    fallback = {(kind, tier): model for kind, tier, model in defaults}
    automatic = tuple(fallback.get((cli, tier)) for tier in ("cheap", "strong"))
    if known is not None and known:
        allowed = tuple(name for name, enabled in known if enabled is True)
        candidates = (*(name for name in automatic if name in allowed), *allowed)
    else:
        candidates = form.get("models") or automatic
    return tuple(dict.fromkeys(name for name in candidates if name is not None))[:5]
