import time

def poll():
    time.sleep(1)
    return "ready"


def status(value):
    return value == "ready"

