"""One configured credential, consumed in memory by the local UIA adapter."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path


def load_login_credentials(config_path):
    config = json.loads(Path(config_path).read_text(encoding="utf-8-sig"))
    module_path = Path(__file__).resolve().parents[1] / "shadowbot/test2/shadowbot_credentials.py"
    spec = importlib.util.spec_from_file_location("pra_uia_credentials", module_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    provider = module.WindowsCredentialManagerProvider(config.get("login_credential_target", ""))
    return provider.get_login_credentials()


def main():
    if os.environ.get("PRA_UIA_CREDENTIAL_MEMORY_PIPE") != "1" or len(sys.argv) != 2:
        return 2
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass
    try:
        credentials = load_login_credentials(sys.argv[1])
        sys.stdout.write(json.dumps({"account": credentials.account, "password": credentials.password}, ensure_ascii=False))
        sys.stdout.flush()
        return 0
    except Exception:
        # No config path/target, account, secret, raw traceback or tree output.
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
