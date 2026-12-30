def add(name, names=None):
    if names is None:
        names = []
    names.append(name)
    return names


def latest(names):
    return names[-1] if names else None

