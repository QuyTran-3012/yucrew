def callbacks(names):
    result = []
    for name in names:
        def label(value=name):
            return value
        result.append(label)
    return result


def first(callbacks):
    return callbacks[0]() if callbacks else None
