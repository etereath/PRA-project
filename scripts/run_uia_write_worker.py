"""Run the Windows UIA queue consumer with an opt-in (default empty) action allowlist."""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.uia_write_worker import UiaActionRegistry, UiaWriteWorker

SUPPORTED_PLATFORMS = frozenset({"蚂蚁花团供应商", "锦成", "寻梦"})
SUPPORTED_ACTIONS = frozenset({"UPDATE_PRICE", "UPDATE_EXPOSURE", "SET_ONLINE", "SET_OFFLINE", "RECONCILE"})


def _parse_action_specs(specs):
    grouped: dict[str, set[str]] = defaultdict(set)
    for raw in specs or ():
        platform, sep, action = str(raw).partition(":")
        platform = platform.strip()
        action = action.strip().upper()
        if not sep or platform not in SUPPORTED_PLATFORMS or action not in SUPPORTED_ACTIONS:
            raise ValueError(f"INVALID_ENABLE_ACTION:{raw}")
        grouped[platform].add(action)
    return grouped


def _default_mayi_port_factory(*, mayi_uri_file=None, mayi_credential_config=None):
    def factory():
        from app.adapters.mayi_huatuan_uia_write import LiveMayiUiaWritePort

        credentials = None
        if mayi_credential_config:
            from scripts.read_uia_login_credential import load_login_credentials

            def credentials():
                return load_login_credentials(mayi_credential_config)

        return LiveMayiUiaWritePort(uri_file=mayi_uri_file, credentials=credentials)

    return factory


def _default_jincheng_port_factory(*, runtime_db, seconds=120.0):
    def factory():
        import uiautomation as sdk
        from app.adapters.jincheng_uia_write import JinchengWindowsWritePort
        from app.adapters.jincheng_windows_scans import JinchengDesktop

        sdk.Logger.SetLogFile("")
        return JinchengWindowsWritePort(JinchengDesktop(sdk, seconds=seconds), runtime_db)

    return factory


def _default_xunmeng_port_factory(*, runtime_db):
    if not runtime_db:
        raise ValueError("XUNMENG_RUNTIME_DB_REQUIRED")

    def factory():
        from app.adapters.xunmeng_uia_write import LiveXunmengWritePort

        return LiveXunmengWritePort(runtime_db)

    return factory


def build_registry(
    enabled_specs=(),
    *,
    mayi_uri_file=None,
    mayi_credential_config=None,
    runtime_db=None,
    port_factories=None,
) -> UiaActionRegistry:
    grouped = _parse_action_specs(enabled_specs)
    registry = UiaActionRegistry()
    overrides = dict(port_factories or {})
    if "蚂蚁花团供应商" in grouped:
        from app.adapters.mayi_huatuan_uia_write import register_mayi_uia_handlers

        factory = overrides.get("蚂蚁花团供应商") or _default_mayi_port_factory(
            mayi_uri_file=mayi_uri_file,
            mayi_credential_config=mayi_credential_config,
        )
        register_mayi_uia_handlers(registry, factory, enabled_actions=grouped["蚂蚁花团供应商"])
    if "锦成" in grouped:
        from app.adapters.jincheng_uia_write import register_jincheng_uia_handlers

        factory = overrides.get("锦成")
        if factory is None:
            if not runtime_db:
                raise ValueError("JINCHENG_RUNTIME_DB_REQUIRED")
            factory = _default_jincheng_port_factory(runtime_db=runtime_db)
        register_jincheng_uia_handlers(registry, factory, enabled_actions=grouped["锦成"])
    if "寻梦" in grouped:
        from app.adapters.xunmeng_uia_write import register_xunmeng_uia_handlers

        factory = overrides.get("寻梦")
        if factory is None:
            factory = _default_xunmeng_port_factory(runtime_db=runtime_db)
        register_xunmeng_uia_handlers(registry, factory, enabled_actions=grouped["寻梦"])
    return registry


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue-dir", type=Path, required=True)
    parser.add_argument("--worker-id", default="windows-uia")
    parser.add_argument("--poll-seconds", type=float, default=1.0)
    parser.add_argument("--heartbeat-seconds", type=float, default=5.0)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--max-tasks", type=int)
    parser.add_argument(
        "--enable-action",
        action="append",
        default=[],
        metavar="PLATFORM:ACTION",
        help="Explicitly opt-in one (platform, action) handler; default is empty (all disabled).",
    )
    parser.add_argument("--mayi-uri-file", type=Path)
    parser.add_argument("--mayi-credential-config", type=Path)
    parser.add_argument("--runtime-db", type=Path)
    args = parser.parse_args(argv)
    try:
        registry = build_registry(
            args.enable_action,
            mayi_uri_file=args.mayi_uri_file,
            mayi_credential_config=args.mayi_credential_config,
            runtime_db=args.runtime_db,
        )
    except ValueError as exc:
        parser.error(str(exc))
    worker = UiaWriteWorker(args.queue_dir, worker_id=args.worker_id, registry=registry)
    result = worker.run(
        once=args.once,
        max_tasks=args.max_tasks,
        poll_seconds=args.poll_seconds,
        heartbeat_seconds=args.heartbeat_seconds,
    )
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result["status"] == "STOPPED" else 1


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
