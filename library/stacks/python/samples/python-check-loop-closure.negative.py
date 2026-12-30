# library-expected: B023
def callbacks(names):
    result = []
    for name in names:
        def label():
            return name
        result.append(label)
    return result


def first(callbacks):
    return callbacks[0]() if callbacks else None
