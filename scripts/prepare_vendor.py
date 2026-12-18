
import tarfile
from pathlib import Path

from common import ROOT, fetch, save_json, sha256

URL = "https://idm-lab.org/code/anyangle.tar"
ARCHIVE_SHA256 = "3e83d6972a85fbb2b83cac24efd09cade99fdf9c1d39417a5e72006585966413"


def main():
    source = ROOT / "third_party/anyangle"
    archive = ROOT / "third_party/archives/anyangle.tar"
    if not archive.exists():
        fetch(URL, archive)
    if sha256(archive) != ARCHIVE_SHA256:
        raise SystemExit(f"Unexpected SHA-256 for {archive}")
    source.mkdir(parents=True, exist_ok=True)
    target = ROOT / "build/vendor"
    target.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as bundle:
        for member in bundle:
            if not member.isfile() or Path(member.name).name != member.name:
                raise SystemExit(f"Unexpected archive entry: {member.name}")
            data = bundle.extractfile(member).read()
            original = source / member.name
            if not original.exists():
                original.write_bytes(data)
            elif original.read_bytes() != data:
                raise SystemExit(f"Modified upstream file: {member.name}")
            (target / member.name).write_bytes(data)
    path = target / "ANYAIndexTable.h"
    original = path.read_text()
    patched = original.replace("#include <ext/hash_map>", "#include <unordered_map>")
    patched = patched.replace("__gnu_cxx::hash_map<", "std::unordered_map<")
    if patched == original:
        raise SystemExit("Expected hash_map compatibility patch did not apply")
    path.write_text(patched)
    path = target / "FieldAStar.cpp"
    text = path.read_text()
    for expression in (
        "ceil(l.x - 1 - EPSILON)",
        "floor(l.x + 1 + EPSILON)",
        "ceil(l.y - 1 - EPSILON)",
        "floor(l.y + 1 + EPSILON)",
    ):
        text = text.replace(expression, f"static_cast<float>({expression})")
    path.write_text(text)
    path = target / "AnyAngleAlgorithm.cpp"
    text = path.read_text()
    start = text.index("bool AnyAngleAlgorithm::LineOfSight(xyLocCont l1, xyLocCont l2)")
    end = text.index("cost AnyAngleAlgorithm::SmoothPath(", start)
    path.write_text(text[:start] + text[end:])
    manifest = {
        "source_url": URL,
        "archive_sha256": ARCHIVE_SHA256,
        "adaptations": [
            "ANYAIndexTable.h: GNU hash_map replaced with C++ unordered_map",
            "FieldAStar.cpp: explicit float conversions for modern C++ list initialization",
            "Field A*: continuous LineOfSight replaced by grid traversal in src/continuous_visibility.cpp",
            "Missing standard headers supplied through src/compat.h",
        ],
        "original_sources_verified": True,
    }
    save_json(target.parent / "vendor_manifest.json", manifest)
    (target / ".prepared").touch()
    print("Author sources verified; build copy prepared.")


if __name__ == "__main__":
    main()
