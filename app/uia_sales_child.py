"""Private child entry. Never called by the scheduler directly."""

import json
import sys

from app.adapters.uia_sales import PLATFORMS, RANGES, ReadFailure
from app.uia_process import NAV_MUTEX, Mutex


def main():
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass
    # Parent death before Job assignment closes the pipe. No SDK or input yet.
    if sys.stdin.readline() != "GO\n":
        return 2
    try:
        with Mutex(NAV_MUTEX):
            if sys.argv[1:2] == ["jincheng-scan"]:
                from app.adapters.jincheng_windows_scans import run_jincheng_scan

                mode, argument, seconds = sys.argv[2:]
                result = run_jincheng_scan(mode, argument=argument, seconds=int(seconds))
            else:
                from app.adapters.windows_sales_readers import read_sales

                platform, requested = sys.argv[1:3]
                if platform not in PLATFORMS or requested not in RANGES[platform]:
                    raise ReadFailure("CONFIG_INVALID")
                result = read_sales(platform, requested, wait_open=sys.argv[3:] == ["wait-open"])
    except ReadFailure as exc:
        result = {"error": exc.code, "stop_round": exc.stop_round}
    except Exception:
        result = {"error": "UIA_READ_FAILED", "stop_round": False}
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
