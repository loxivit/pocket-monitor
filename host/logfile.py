"""The log file. Users post it in public bug reports, so what identifies them is taken
out on the way in: IP addresses and the user's folder name."""
import re

VERSION = "1.0.0"  # of the PC app: the first line of every log and the tray menu show it

_IP = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
_USER = re.compile(r'([\\/](?:users|home)[\\/]+)[^\\/\r\n"]+', re.I)


def scrub(text):
    return _USER.sub(r"\1[user]", _IP.sub("[IP]", text))


class LogFile:
    """Stands in for sys.stdout / sys.stderr."""
    def __init__(self, path):
        self.f = open(path, "a", buffering=1, encoding="utf-8")

    def write(self, text):
        self.f.write(scrub(text))
        return len(text)

    def flush(self):
        self.f.flush()
