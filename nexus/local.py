"""Run three local processes. Stop only the children launched here."""

import signal
import subprocess
import sys
import time
from pathlib import Path


def main():
    Path("data").mkdir(exist_ok=True)
    targets = ["127.0.0.1:50052", "127.0.0.1:50053"]
    commands = [
        ["--listen", addr, "--db", f"data/{i}.db"] for i, addr in enumerate(targets)
    ]
    commands.append(["--listen", "127.0.0.1:50051", "--shards", *targets])
    children = []

    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    try:
        for args in commands:
            children.append(
                subprocess.Popen([sys.executable, "-m", "nexus.server", *args])
            )
        while all(child.poll() is None for child in children):
            time.sleep(0.25)
        raise SystemExit("A service exited")
    except KeyboardInterrupt:
        pass
    finally:
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()
            child.wait()


if __name__ == "__main__":
    main()
