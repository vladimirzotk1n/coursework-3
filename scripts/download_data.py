
import argparse
import zipfile
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

from common import ROOT, fetch, load_json, read_map, read_scenarios, save_json, sha256


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.extend(value for key, value in attrs if key == "href" and value)


def extract_single(archive, suffix, target):
    with zipfile.ZipFile(archive) as bundle:
        members = [
            m
            for m in bundle.infolist()
            if m.filename.endswith(suffix) and not m.is_dir()
        ]
        if len(members) != 1 or members[0].file_size > 100_000_000:
            raise ValueError(f"Unexpected archive contents: {archive}")
        Path(target).write_bytes(bundle.read(members[0]))


def download(config):
    manifest_path = ROOT / "data/movingai/manifest.json"
    manifest = load_json(manifest_path) if manifest_path.exists() else {"maps": []}
    entries = {(e["dataset"], e["name"]): e for e in manifest["maps"]}
    cache = ROOT / "data/cache"
    for group in config["datasets"]:
        dataset = group["dataset"]
        if dataset not in ("bg512", "dao", "sc1", "random", "maze", "street", "room"):
            raise ValueError(f"Unknown dataset: {dataset}")
        url = f"https://movingai.com/benchmarks/{dataset}/index.html"
        page = cache / f"{dataset}-index.html"
        fetch(url, page)
        links = Links()
        links.feed(page.read_text())
        names = sorted(
            {Path(link).name[:-8] for link in links.links if link.endswith(".map.zip")}
        )
        requested = names if group["maps"] == "all" else group["maps"]
        for name in requested:
            if name not in names:
                raise ValueError(f"Map {name} missing from official {dataset} index")
            folder = ROOT / "data/movingai" / dataset
            folder.mkdir(parents=True, exist_ok=True)
            entry = {
                "dataset": dataset,
                "name": name,
                "source_index": url,
                "downloaded_utc": datetime.now(timezone.utc).isoformat(),
            }
            for key, remote_suffix, local_suffix in [
                ("map", ".map.zip", ".map"),
                ("scenarios", ".map-scen.zip", ".map.scen"),
            ]:
                remote = name + remote_suffix
                if remote not in links.links:
                    raise ValueError(f"Missing official download link: {remote}")
                archive = cache / dataset / remote
                if not archive.exists():
                    print(f"Download {dataset}/{remote}", flush=True)
                    fetch(urljoin(url, remote), archive)
                target = folder / (name + local_suffix)
                extract_single(archive, ".map" if key == "map" else ".scen", target)
                entry[key] = str(target.relative_to(ROOT))
                entry[key + "_url"] = urljoin(url, remote)
                entry[key + "_archive_sha256"] = sha256(archive)
                entry[key + "_sha256"] = sha256(target)
            width, height, rows = read_map(ROOT / entry["map"])
            entry.update(
                width=width,
                height=height,
                blocked_fraction=1
                - sum(c in ".GS" for r in rows for c in r) / (width * height),
                scenario_count=len(
                    read_scenarios(ROOT / entry["scenarios"], ROOT / entry["map"])
                ),
            )
            entries[dataset, name] = entry
            manifest.update(
                maps=sorted(entries.values(), key=lambda e: (e["dataset"], e["name"])),
                attribution="Moving AI Lab / Nathan Sturtevant; https://movingai.com/benchmarks/grids.html",
                license="Open Data Commons Attribution License 1.0",
            )
            save_json(manifest_path, manifest)
    print(f"Data manifest: {manifest_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Download Moving AI maps and scenarios")
    parser.add_argument("--config", default="configs/comparison.json")
    args = parser.parse_args()
    download(load_json(args.config))
