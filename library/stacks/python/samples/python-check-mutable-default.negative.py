# library-expected: B006
def add(name, names=[]):
    names.append(name)
    return names


def latest(names):
    return names[-1] if names else None


