"""Output paths for perception CLI runs."""
from datetime import datetime
from itertools import count
from pathlib import Path


RESULTS_ROOT = Path("data/perception_results")


def create_run_dir(root: Path, command: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    name = datetime.now().strftime("%Y-%m-%d_%H-%M-%S") + "_" + command
    for index in count(1):
        path = root / (name if index == 1 else f"{name}_{index:03d}")
        try:
            path.mkdir()
        except FileExistsError:
            continue
        return path


def single_result_path(output: Path | None, command: str, filename: str) -> Path:
    if output is not None:
        return output
    return create_run_dir(RESULTS_ROOT, command) / filename
