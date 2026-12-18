CXX = c++
CXXFLAGS = -O3 -std=c++17 -DNDEBUG
VENDOR = build/vendor

.PHONY: all prepare test demo fetch experiment report
all: build/pathbench

prepare: $(VENDOR)/.prepared
$(VENDOR)/.prepared: scripts/prepare_vendor.py scripts/common.py $(wildcard third_party/anyangle/*)
	python3 scripts/prepare_vendor.py

build/pathbench: $(VENDOR)/.prepared src/benchmark.cpp src/continuous_visibility.cpp src/compat.h scripts/build.py
	python3 scripts/build.py --cxx "$(CXX)" --flags "$(CXXFLAGS)"

test: all
	python3 -m unittest discover -s tests -v

demo: all
	python3 scripts/run_experiments.py --config configs/demo.json --output results/demo --resume
	python3 scripts/report.py --input results/demo

fetch:
	python3 scripts/download_data.py --config configs/comparison.json

experiment: all
	python3 scripts/run_experiments.py --config configs/comparison.json --output results/comparison --resume
	python3 scripts/report.py --input results/comparison

report:
	python3 scripts/report.py --input results/comparison
