shared_names = []

def add(name):
    shared_names.append(name)
    return shared_names


def latest(names):
    return names[-1] if names else None

