import csv
import hashlib
import json
import math
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALGORITHMS = [
    "astar_euc",
    "astar_oct",
    "theta",
    "lazy_theta",
    "field",
    "block",
    "sub2",
    "anya",
]
LABELS = dict(
    zip(
        ALGORITHMS,
        [
            "A*-Euc",
            "A*-Oct",
            "Theta*",
            "Lazy Theta*",
            "Field A*",
            "Block A*",
            "Sub-2",
            "ANYA",
        ],
    )
)


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_json(path):
    return json.loads(Path(path).read_text())


def save_json(path, value):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def fetch(url, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(path.suffix + ".partial")
    subprocess.run(
        [
            "curl",
            "--fail",
            "--location",
            "--silent",
            "--show-error",
            "--retry",
            "2",
            "--connect-timeout",
            "20",
            "--max-time",
            "180",
            "--output",
            str(partial),
            url,
        ],
        check=True,
    )
    partial.replace(path)


def read_map(path):
    lines = Path(path).read_text().splitlines()
    if len(lines) < 5 or lines[0].strip() != "type octile" or lines[3].strip() != "map":
        raise ValueError(f"Invalid map header: {path}")
    hkey, height = lines[1].split()
    wkey, width = lines[2].split()
    width, height = int(width), int(height)
    rows = lines[4:]
    if (
        hkey != "height"
        or wkey != "width"
        or not (0 < width <= 4092 and 0 < height <= 4092)
    ):
        raise ValueError("Unsupported map dimensions")
    if len(rows) != height or any(
        len(row) != width or set(row) - set(".GS@OTW") for row in rows
    ):
        raise ValueError(f"Invalid map body: {path}")
    return width, height, rows


def corner_valid(rows, x, y):
    h, w = len(rows), len(rows[0])
    return (
        0 <= x <= w
        and 0 <= y <= h
        and any(
            0 <= xx < w and 0 <= yy < h and rows[yy][xx] in ".GS"
            for xx, yy in [(x - 1, y - 1), (x, y - 1), (x - 1, y), (x, y)]
        )
    )


def read_scenarios(path, map_path):
    width, height, rows = read_map(map_path)
    lines = Path(path).read_text().splitlines()
    if not lines or lines[0].strip() not in ("version 1", "version 1.0"):
        raise ValueError(f"Unsupported scenario version: {path}")
    tasks = []
    for index, line in enumerate(lines[1:]):
        if not line.strip():
            continue
        fields = line.split()
        if len(fields) != 9:
            raise ValueError(f"Malformed scenario line {index + 2}")
        bucket, name, sw, sh, sx, sy, gx, gy, ref = fields
        if Path(name).name != Path(map_path).name or (int(sw), int(sh)) != (
            width,
            height,
        ):
            raise ValueError(
                "Scenario map/dimensions do not match; implicit scaling is disabled"
            )
        sx, sy, gx, gy, ref = int(sx), int(sy), int(gx), int(gy), float(ref)
        if (
            not math.isfinite(ref)
            or ref < 0
            or not corner_valid(rows, sx, sy)
            or not corner_valid(rows, gx, gy)
        ):
            raise ValueError(
                f"Invalid scenario endpoints/reference on line {index + 2}"
            )
        tasks.append(
            dict(
                id=index,
                bucket=int(bucket),
                start_x=sx,
                start_y=sy,
                goal_x=gx,
                goal_y=gy,
                grid_reference=ref,
            )
        )
    if not tasks:
        raise ValueError("Empty scenario")
    return tasks


def select_tasks(tasks, limit):
    ordered = sorted(tasks, key=lambda q: (q["bucket"], q["id"]))
    if limit is None or limit == 0 or limit >= len(ordered):
        return ordered
    if limit < 0:
        raise ValueError("Negative query limit")
    return [ordered[((2 * i + 1) * len(ordered)) // (2 * limit)] for i in range(limit)]


def write_queries(path, tasks):
    with Path(path).open("w", newline="") as stream:
        out = csv.DictWriter(
            stream,
            fieldnames=[
                "id",
                "bucket",
                "start_x",
                "start_y",
                "goal_x",
                "goal_y",
                "grid_reference",
            ],
            lineterminator="\n",
        )
        out.writeheader()
        out.writerows(tasks)


def configured_maps(config):
    if "local_maps" in config:
        return [
            {
                **entry,
                "map": str(ROOT / entry["map"]),
                "scenarios": str(ROOT / entry["scenarios"]),
            }
            for entry in config["local_maps"]
        ]
    manifest_path = ROOT / "data/movingai/manifest.json"
    if not manifest_path.exists():
        raise ValueError(
            "Download maps first: python3 scripts/download_data.py --config CONFIG"
        )
    manifest = load_json(manifest_path)
    result = []
    for group in config["datasets"]:
        names = group["maps"]
        matches = [
            entry
            for entry in manifest["maps"]
            if entry["dataset"] == group["dataset"]
            and (names == "all" or entry["name"] in names)
        ]
        if names != "all" and {e["name"] for e in matches} != set(names):
            raise ValueError(f"Missing downloaded maps: {group}")
        if not matches:
            raise ValueError(f"Empty dataset: {group['dataset']}")
        for entry in matches:
            entry = dict(entry)
            if group["dataset"] == "random":
                entry["type"] = "random" + entry["name"].split("-")[1]
            else:
                entry["type"] = group.get("type", group["dataset"])
            for key in ("map", "scenarios"):
                entry[key] = str(ROOT / entry[key])
                if sha256(entry[key]) != entry[key + "_sha256"]:
                    raise ValueError(f"Downloaded data changed: {entry[key]}")
            result.append(entry)
    return result
