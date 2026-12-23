"""Append-only task artifacts; exclude credentials and model reasoning."""
import json
from datetime import datetime, timezone
from pathlib import Path


class RunAudit:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.sequence = sum(1 for _ in self.directory.glob("[0-9]*_*.json"))

    def __call__(self, event, payload):
        self.sequence += 1
        path = self.directory / f"{self.sequence:03d}_{event}.json"
        path.write_text(json.dumps({"time": datetime.now(timezone.utc).isoformat(),
                                    "event": event, "data": payload},
                                   ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
