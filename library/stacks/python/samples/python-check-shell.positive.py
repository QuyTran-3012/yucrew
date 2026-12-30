import subprocess

def show(name):
    return subprocess.run(["echo", name], check=True)


def status(result):
    return result.returncode == 0


