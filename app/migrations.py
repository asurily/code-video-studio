from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from app.repository import Repository


def database_url() -> str:
    base_dir = Path(__file__).resolve().parent.parent
    data_dir = Path(os.environ.get("CVS_DATA_DIR", base_dir / "data"))
    return os.environ.get("CVS_DATABASE_URL", str(data_dir / "studio.db"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Code Video Studio schema migration tool")
    parser.add_argument("command", choices=["upgrade", "status"], nargs="?", default="upgrade")
    args = parser.parse_args()

    repository = Repository(database_url())
    status = repository.migration_status()
    if args.command == "upgrade" and not status["up_to_date"]:
        raise SystemExit("database schema upgrade did not reach the expected version")
    print(json.dumps(status, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

