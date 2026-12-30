# library-expected: S602
import subprocess

def show(name):
    return subprocess.run("echo " + name, shell=True, check=True)


def status(result):
    return result.returncode == 0

