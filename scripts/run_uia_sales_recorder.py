"""Checkout entry point; also available as pra-sales-recorder after install."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.uia_sales_recorder import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
