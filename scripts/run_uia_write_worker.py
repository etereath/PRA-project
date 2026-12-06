"""Run the Windows UIA queue consumer with the default (empty) action allowlist."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.uia_write_worker import UiaWriteWorker


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue-dir", type=Path, required=True)
    parser.add_argument("--worker-id", default="windows-uia")
    parser.add_argument("--poll-seconds", type=float, default=1.0)
    parser.add_argument("--heartbeat-seconds", type=float, default=5.0)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--max-tasks", type=int)
    args = parser.parse_args(argv)
    worker = UiaWriteWorker(args.queue_dir, worker_id=args.worker_id)
    result = worker.run(once=args.once, max_tasks=args.max_tasks,
                        poll_seconds=args.poll_seconds, heartbeat_seconds=args.heartbeat_seconds)
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result["status"] == "STOPPED" else 1


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())

