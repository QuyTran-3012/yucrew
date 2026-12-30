def callbacks(state):
    result = []
    for _ in range(2):
        def label():
            return state["current"]
        result.append(label)
    return result


def first(callbacks):
    return callbacks[0]() if callbacks else None
