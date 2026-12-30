import subprocess

def show():
    return subprocess.run(["sh", "-c", "echo ready"], check=True)


def status(result):
    return result.returncode == 0


