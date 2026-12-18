import argparse
import platform
import shlex
import subprocess
from pathlib import Path

from common import ROOT, save_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cxx", default="c++")
    parser.add_argument("--flags", default="-O3 -std=c++17 -DNDEBUG")
    args = parser.parse_args()
    compiler, flags = shlex.split(args.cxx), shlex.split(args.flags)
    build = ROOT / "build"
    build.mkdir(exist_ok=True)
    probe_source = build / "compiler_probe.cpp"
    probe_source.write_text("#include <iostream>\nint main(){std::cout << 1;}\n")

    def probe(extra):
        return subprocess.run(
            compiler
            + flags
            + extra
            + [str(probe_source), "-o", str(build / "compiler_probe")],
            capture_output=True,
            text=True,
        )

    check = probe([])
    extra = []
    if check.returncode and platform.system() == "Darwin" and "-isysroot" not in flags:
        candidates = sorted(
            Path("/Library/Developer/CommandLineTools/SDKs").glob("MacOSX[0-9]*.*.sdk"),
            reverse=True,
        )
        for sdk in candidates:
            attempt = ["-isysroot", str(sdk), "-mmacosx-version-min=15.0"]
            if probe(attempt).returncode == 0:
                extra = attempt
                print(f"Using installed compatible SDK: {sdk}", flush=True)
                break
        else:
            raise SystemExit(check.stderr)
    elif check.returncode:
        raise SystemExit(check.stderr)
    sources = ["src/benchmark.cpp", "src/continuous_visibility.cpp"] + [
        f"build/vendor/{name}.cpp"
        for name in [
            "AnyAngleAlgorithm",
            "ThetaStar",
            "FieldAStar",
            "BlockAStar",
            "SubgoalAA",
            "ANYA",
            "Timer",
        ]
    ]
    command = (
        compiler
        + flags
        + extra
        + ["-DNO_HOG", "-include", "src/compat.h", "-Ibuild/vendor"]
        + sources
        + ["-o", "build/pathbench"]
    )

    print(shlex.join(command), flush=True)
    subprocess.run(command, cwd=ROOT, check=True)
    save_json(
        build / "build_info.json",
        {
            "command": command,
            "platform": platform.platform(),
            "compiler": subprocess.check_output(compiler + ["--version"], text=True),
            "vendor": str(build / "vendor_manifest.json"),
        },
    )


if __name__ == "__main__":
    main()
