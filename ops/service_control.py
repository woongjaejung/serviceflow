"""Local operator pause switch. It does not stop in-flight work or create a backup."""

import argparse
import json
from pathlib import Path

from serviceflow.settings import Settings

MARKER = "serviceflow-operator-pause-v1\n"


def set_pause(path: Path, paused: bool) -> None:
    if path.is_symlink():
        raise ValueError("refuse symlink control file")
    if paused:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            return
        with path.open("x", encoding="utf-8") as stream:
            stream.write(MARKER)
        path.chmod(0o600)
    elif path.exists():
        if path.read_text() != MARKER:
            raise ValueError("unrecognized pause file; inspect before removing")
        path.unlink()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("pause", "resume", "status"))
    args = parser.parse_args()
    path = Path(Settings().write_pause_file)
    if args.command != "status":
        set_pause(path, args.command == "pause")
    print(
        json.dumps(
            {
                "writes_paused": path.exists(),
                "scope": "new_api_writes_and_worker_claims",
                "inflight_drained": False,
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
