"""Accept one HTTP/HTTPS URL without launching a browser or making requests."""

from datetime import datetime
import msvcrt
from pathlib import Path
import sys
from urllib.parse import urlsplit


MAX_URL = 16384
LOG_LIMIT = 2 * 1024 * 1024


def record_url(url, directory):
    if len(url) > MAX_URL or any(ord(char) < 32 or ord(char) == 127 for char in url):
        return
    try:
        parsed = urlsplit(url)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
            return
    except ValueError:
        return
    log = directory / "urls.txt"
    line = (datetime.now().astimezone().isoformat(timespec="seconds") + "\t" + url + "\r\n").encode("utf-8", "replace")
    with (directory / "urls.lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        try:
            if log.exists() and log.stat().st_size + len(line) > LOG_LIMIT:
                log.replace(directory / "urls.previous.txt")
            with log.open("ab") as stream:
                stream.write(line)
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


if __name__ == "__main__" and len(sys.argv) == 2:
    try:
        record_url(sys.argv[1], Path(__file__).resolve().parent)
    except OSError:
        # The handler stays silent even when a file is locked or the disk is full.
        pass
