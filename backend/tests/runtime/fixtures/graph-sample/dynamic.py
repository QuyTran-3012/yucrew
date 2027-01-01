import core


def dynamic():
    name = "changed"
    return getattr(core, name)(3)
