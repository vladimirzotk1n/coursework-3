
import argparse
import csv
import json
import math
import statistics as stats
from collections import Counter, defaultdict
from pathlib import Path

from common import ROOT, sha256, ALGORITHMS, LABELS, load_json, read_map, save_json
from geometry import valid_path, visible


def mean(values):
    return stats.fmean(values) if values else None


def percentile(values, p):
    if not values:
        return None
    values = sorted(values)
    position = (len(values) - 1) * p
    left = math.floor(position)
    return values[left] + (values[math.ceil(position)] - values[left]) * (
        position - left
    )


def write_csv(path, rows):
    with Path(path).open("w", newline="") as stream:
        if not rows:
            return
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def collapse(rows, repeats):
    if len(rows) != repeats or {int(r["repeat"]) for r in rows} != set(range(repeats)):
        return None
    result = {}
    for mode, status, length, turns in [
        ("original", "status", "length", "turns"),
        ("smoothed", "smoothed_status", "smoothed_length", "smoothed_turns"),
    ]:
        if any(r[status] != "ok" for r in rows):
            continue
        lengths = [float(r[length]) for r in rows]
        if max(lengths) - min(lengths) > 1e-6 * max(1, max(lengths)):
            raise ValueError("Path length varies across repetitions")
        timing = [
            float(r["search_ms"])
            + (float(r["smoothing_ms"]) if mode == "smoothed" else 0)
            for r in rows
        ]
        result[mode] = {
            "time_ms": stats.median(timing),
            "length": lengths[0],
            "turns": float(rows[0][turns]),
            "expansions": float(rows[0]["expansions"]),
            "generated": float(rows[0]["generated"]),
            "los_checks": float(rows[0]["los_checks"]),
            "smoothing_ms": stats.median(float(r["smoothing_ms"]) for r in rows),
        }
    return result


def paired_summary(rows):
    groups = defaultdict(list)
    before = {(r["map"], r["query_id"], r["algorithm"]): r
              for r in rows if r["mode"] == "original"}
    for row in rows:
        key = row["map"], row["query_id"], row["algorithm"]
        if row["mode"] != "smoothed" or key not in before:
            continue
        category = row["type"]
        labels = ["all", category]
        if category in ("bg512", "sc1", "dao"):
            labels.append("games")
        elif category.startswith("random"):
            labels.append("random")
        for label in dict.fromkeys(labels):
            groups[label, row["algorithm"]].append((before[key], row))
    result = []
    for (group, algorithm), pairs in sorted(groups.items()):
        item = dict(group=group, algorithm=algorithm, paired_queries=len(pairs))
        for index, suffix in enumerate(("before", "after")):
            for field in ("time_ms", "length", "gap_pct", "turns"):
                values = [pair[index][field] for pair in pairs]
                item[f"mean_{field}_{suffix}"] = (
                    mean(values) if None not in values else None
                )
        item["mean_reduction_pct"] = mean([
            100 * (1 - b["length"] / a["length"])
            for a, b in pairs if a["length"] > 0
        ])
        result.append(item)
    return result


def map_path(entry):
    path = Path(entry["map"])
    if entry.get("dataset"):
        local = ROOT / "data/movingai" / entry["dataset"] / path.name
        if local.is_file():
            path = local
    elif not path.exists():
        path = ROOT / "third_party/anyangle" / path.name
    if entry.get("map_sha256") and sha256(path) != entry["map_sha256"]:
        raise ValueError(f"Map checksum mismatch: {path}")
    return path


def summarize(folder):
    folder = Path(folder)
    meta = load_json(folder / "metadata.json")
    algorithms = meta["config"].get("algorithms", ALGORITHMS)
    repeats = meta["config"].get("repeats", 3)
    map_info = {entry["key"]: entry for entry in meta["maps"]}
    records, all_rows = {}, defaultdict(list)
    map_stats, issues = {}, []
    for job in meta["jobs"]:
        key, algorithm = job["map_key"], job["algorithm"]
        if job["status"] != "ok":
            issues.append(
                {
                    "kind": "failed_job",
                    "map": key,
                    "algorithm": algorithm,
                    "detail": job["status"],
                }
            )
            continue
        stamp = (folder / job["raw"]).with_suffix(".job.json")
        if stamp.exists():
            checks = load_json(stamp)
            for field in ("raw", "paths"):
                if sha256(folder / job[field]) != checks[field + "_sha256"]:
                    raise ValueError(f"Checksum mismatch: {job[field]}")
        with (folder / job["raw"]).open() as stream:
            rows = list(csv.DictReader(stream))
        by_query = defaultdict(list)
        for row in rows:
            by_query[int(row["query_id"])].append(row)
        all_rows[key, algorithm] = rows
        map_stats[key, algorithm] = {
            "preprocess_ms": float(rows[0]["preprocess_ms"]),
            "peak_rss": max(float(r["peak_process_rss_mib"]) for r in rows),
        }
        for query_id, samples in by_query.items():
            value = collapse(samples, repeats)
            if value is not None:
                records[key, algorithm, query_id] = value
            for column in ("status", "smoothed_status"):
                for status, count in Counter(r[column] for r in samples).items():
                    if status != "ok":
                        issues.append(
                            {
                                "kind": column,
                                "map": key,
                                "algorithm": algorithm,
                                "query_id": query_id,
                                "detail": status,
                                "measurements": count,
                                "validation": samples[0].get(
                                    "validation"
                                    if column == "status"
                                    else "smoothed_validation"
                                ),
                            }
                        )
        _, _, grid = read_map(map_path(map_info[key]))
        for line in (folder / job["paths"]).read_text().splitlines():
            example = json.loads(line)
            sample = by_query[example["query_id"]][0]
            start = (int(sample["start_x"]), int(sample["start_y"]))
            goal = (int(sample["goal_x"]), int(sample["goal_y"]))
            for field in ("path", "smoothed_path"):
                status_column = "status" if field == "path" else "smoothed_status"
                if (
                    sample[status_column] == "ok"
                    and not valid_path(grid, example[field], start, goal)
                ):
                    raise ValueError(
                        f"Exported path failed validation: {key}, {algorithm}, "
                        f"{example['query_id']}, {field}"
                    )

    groups = defaultdict(list)
    for key, entry in map_info.items():
        groups[entry["type"]].append(key)
    query_rows, aggregate = [], []
    combined = {"all": list(map_info)}
    for key, entry in map_info.items():
        category = entry["type"]
        if category in ("bg512", "sc1", "dao"):
            combined.setdefault("games", []).append(key)
        elif category.startswith("random"):
            combined.setdefault("random", []).append(key)
    overall = []
    for group, keys, target in [
        (group, keys, target)
        for mapping, target in ((groups, aggregate), (combined, overall))
        for group, keys in sorted(mapping.items())
    ]:
        for mode in ("original", "smoothed"):
            cohort = [
                (key, query_id)
                for key in keys
                for query_id in map_info[key]["selected_ids"]
                if all(
                    mode in records.get((key, algorithm, query_id), {})
                    for algorithm in algorithms
                )
            ]
            references, conflicts = {}, set()
            for key, query_id in cohort:
                reference = records.get((key, "anya", query_id), {}).get("original")
                if reference:
                    references[key, query_id] = reference["length"]
                    for algorithm in algorithms:
                        length = records[key, algorithm, query_id][mode]["length"]
                        if length < reference["length"] - max(
                            1e-5, reference["length"] * 1e-5
                        ):
                            conflicts.add((key, query_id))
                            if target is overall:
                                continue
                            issues.append(
                                {
                                    "kind": "reference_conflict",
                                    "map": key,
                                    "algorithm": algorithm,
                                    "query_id": query_id,
                                    "mode": mode,
                                    "length": length,
                                    "anya_length": reference["length"],
                                }
                            )
            base_times = (
                [
                    records[key, "astar_oct", query_id][mode]["time_ms"]
                    for key, query_id in cohort
                ]
                if "astar_oct" in algorithms
                else []
            )
            for algorithm in algorithms:
                values, gaps = [], []
                for key, query_id in cohort:
                    value = records[key, algorithm, query_id][mode]
                    ref = references.get((key, query_id))
                    gap = None
                    if ref is not None and (key, query_id) not in conflicts:
                        gap = (
                            0.0
                            if ref == 0
                            else max(0.0, 100 * (value["length"] / ref - 1))
                        )
                        gaps.append(gap)
                    if target is aggregate:
                        query_rows.append(
                            {
                                "type": group,
                                "map": key,
                                "algorithm": algorithm,
                                "mode": mode,
                                "query_id": query_id,
                                **value,
                                "anya_length": ref,
                                "gap_pct": gap,
                            }
                        )
                    values.append(value)
                times = [v["time_ms"] for v in values]
                measured = [r for key in keys for r in all_rows[key, algorithm]]
                status_column = "status" if mode == "original" else "smoothed_status"
                expected = (
                    sum(map_info[key]["selected_queries"] for key in keys) * repeats
                )
                successful = sum(r[status_column] == "ok" for r in measured)
                preprocessing = [
                    map_stats[key, algorithm]["preprocess_ms"]
                    for key in keys
                    if (key, algorithm) in map_stats
                ]
                rss = [
                    map_stats[key, algorithm]["peak_rss"]
                    for key in keys
                    if (key, algorithm) in map_stats
                ]
                avg_time = mean(times)
                target.append(
                    {
                        "type": group,
                        "algorithm": algorithm,
                        "mode": mode,
                        "maps": len(keys),
                        "planned_queries": expected // repeats,
                        "paired_queries": len(cohort),
                        "completed_measurements": len(measured),
                        "successful_measurements": successful,
                        "success_pct": 100 * successful / expected if expected else 0,
                        "mean_ms": avg_time,
                        "sd_ms": stats.pstdev(times) if times else None,
                        "median_ms": stats.median(times) if times else None,
                        "p95_ms": percentile(times, 0.95),
                        "mean_length": mean([v["length"] for v in values]),
                        "gap_reference_queries": len(gaps),
                        "mean_gap_pct": mean(gaps),
                        "mean_turns": mean([v["turns"] for v in values]),
                        "mean_expansions": mean([v["expansions"] for v in values]),
                        "mean_generated": mean([v["generated"] for v in values]),
                        "mean_los_checks": mean([v["los_checks"] for v in values]),
                        "mean_smoothing_ms": mean([v["smoothing_ms"] for v in values]),
                        "speedup_vs_astar_oct": mean(base_times) / avg_time
                        if base_times and avg_time
                        else None,
                        "mean_preprocess_ms": mean(preprocessing),
                        "mean_peak_process_rss_mib": mean(rss),
                    }
                )
    write_csv(folder / "by_query.csv", query_rows)
    write_csv(folder / "overall.csv", overall)
    write_csv(folder / "paired.csv", paired_summary(query_rows))
    write_csv(folder / "summary.csv", aggregate)
    save_json(folder / "diagnostics.json", issues)
    write_report(folder, meta, aggregate, issues)
    return meta, aggregate, issues


def number(value, precision=3):
    return "—" if value is None else f"{value:.{precision}f}"


def write_report(folder, meta, rows, issues):
    config = meta["config"]
    lines = [
        "# Сравнение алгоритмов поиска пути",
        "",
        "Исследовательская выборка на авторском коде Tansel Uras и Sven Koenig (SoCS 2015).",
        "",
        f"Набор: {config.get('description', '')}",
        "",
        f"Карт: {len(meta['maps'])}; задач: {sum(m['selected_queries'] for m in meta['maps'])}; повторов: {config.get('repeats', 3)}; прогревочных проходов: {config.get('warmup_passes', 1)}.",
        "",
        f"Окружение: {meta['platform']}, {meta['machine']}.",
        "",
        "Для каждой задачи сначала берётся медиана времени по повторам. Среднее, медиана и P95 в таблицах рассчитаны по этим значениям. В каждой группе используются одинаковые успешно проверенные задачи всех выбранных алгоритмов. Число таких задач указано отдельно. Успешность считается по всем запланированным измерениям; отсутствующие и аварийные задания не исчезают из знаменателя.",
        "",
        "Отклонение длины вычислено относительно исходного пути ANYA для той же задачи. Значения .scen относятся к другой модели движения и служат только исходными метаданными. Поиск включает восстановление пути; ввод, проверка, сохранение и предобработка исключены. Время после сглаживания включает поиск и сглаживание.",
        "",
        "## Данные",
        "",
        "| Тип | Карта | Задач | SHA-256 карты (начало) |",
        "|---|---|---:|---|",
    ]
    adaptations = meta.get("build", {}).get("adaptations", [])
    if "field" in config.get("algorithms", ALGORITHMS) and any(
        "continuous_visibility.cpp" in item for item in adaptations
    ):
        lines[2] += (
            " Для Field A* исправлена проверка видимости отрезков с дробными "
            "координатами при сглаживании и оценке пути. Поиск оставлен без изменений."
        )
    for entry in meta["maps"]:
        lines.append(
            f"| {entry['type']} | {entry['name']} | {entry['selected_queries']} | {entry['map_sha256'][:16]} |"
        )
    for mode, title in [
        ("original", "До сглаживания"),
        ("smoothed", "После сглаживания"),
    ]:
        lines += [
            "",
            f"## {title}",
            "",
            "| Тип карт | Алгоритм | Общих задач | Успех, % | Среднее, мс | Медиана, мс | P95, мс | Δ длины, % | Повороты | Ускорение к A*-Oct |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for row in rows:
            if row["mode"] == mode:
                lines.append(
                    f"| {row['type']} | {LABELS[row['algorithm']]} | {row['paired_queries']} | {number(row['success_pct'], 1)} | {number(row['mean_ms'])} | {number(row['median_ms'])} | {number(row['p95_ms'])} | {number(row['mean_gap_pct'], 4)} | {number(row['mean_turns'], 2)} | {number(row['speedup_vs_astar_oct'], 2)} |"
                )
    lines += [
        "",
        "## Подготовка и память",
        "",
        "Конструктор алгоритма включает общие структуры карты и специфическую предобработку. Он измерен один раз на карту. RSS — максимум памяти отдельного процесса, включая карту, служебные структуры и поиск; это не точный размер структур алгоритма. Значения усреднены по картам группы.",
        "",
        "| Тип | Алгоритм | Подготовка, мс | Пиковый RSS процесса, МиБ |",
        "|---|---|---:|---:|",
    ]
    for row in rows:
        if row["mode"] == "original":
            lines.append(
                f"| {row['type']} | {LABELS[row['algorithm']]} | {number(row['mean_preprocess_ms'])} | {number(row['mean_peak_process_rss_mib'], 2)} |"
            )
    lines += ["", "## Наблюдения на этой выборке", ""]
    for group in sorted({r["type"] for r in rows}):
        selected = [
            r
            for r in rows
            if r["type"] == group
            and r["mode"] == "smoothed"
            and r["mean_ms"] is not None
        ]
        if selected:
            best = min(selected, key=lambda r: r["mean_ms"])
            lines.append(
                f"- {group}: минимальное среднее время со сглаживанием у {LABELS[best['algorithm']]} ({number(best['mean_ms'])} мс); сравнение по {best['paired_queries']} общим задачам."
            )
    lines += [
        "",
        "Эти наблюдения относятся к выбранным картам и задачам. Они не доказывают превосходство на всём классе карт и не воспроизводят полностью численные результаты статьи. Для расширения выборки используйте configs/full.json.",
        "",
        "## Проверки",
        "",
        f"Диагностических записей: {len(issues)}. Полный список: [diagnostics.json](diagnostics.json).",
    ]
    if issues:
        counts = Counter(i["kind"] for i in issues)
        lines += [
            "",
            ", ".join(f"{key}: {count}" for key, count in sorted(counts.items())),
            "",
            "Конфликты с эталоном исключают соответствующие задачи из расчёта отклонения длины. Ошибки и тайм-ауты требуют просмотра журналов; частичные CSV не учитываются.",
        ]
        independent = [
            i for i in issues if i.get("validation") == "independent_check_failed"
        ]
        if independent:
            lines += [
                "",
                f"В {len(independent)} сочетаниях «карта, задача, алгоритм, режим» встроенная проверка приняла путь, который независимая геометрическая проверка отклонила. Эти пути не участвуют в сравнении качества.",
            ]
    lines += [
        "",
        "## Файлы",
        "",
        "- [paired.csv](paired.csv) — сравнение до и после сглаживания на одних и тех же задачах.",
        "- [summary.csv](summary.csv): итоговые показатели до и после сглаживания.",
        "- [by_query.csv](by_query.csv): показатели отдельных общих задач.",
        "- [metadata.json](metadata.json): конфигурация, окружение, исходные строки сценариев, параметры сборки и контрольные суммы.",
        "- raw/: все завершённые измерения; paths/: примеры путей; logs/: журналы.",
        "- figures/: графики и примеры маршрутов, если установлена matplotlib.",
        "",
        "Источники и методика приведены в [README](../../README.md).",
        "",
    ]
    (folder / "REPORT.md").write_text("\n".join(lines))


def plot(folder, meta, rows):
    try:
        import os

        os.environ.setdefault(
            "MPLCONFIGDIR", str(Path(folder).resolve() / ".matplotlib")
        )
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import numpy as np
    except ImportError:
        print(
            "Tables ready. For figures install requirements.txt and rerun with --plots."
        )
        return
    figures = folder / "figures"
    figures.mkdir(exist_ok=True)
    plt.rcParams.update({"font.size": 10, "savefig.dpi": 180})
    groups = sorted({r["type"] for r in rows})
    fig, axes = plt.subplots(1, 2, figsize=(13, 5), layout="constrained")
    colors = dict(zip(ALGORITHMS, plt.get_cmap("tab10").colors))
    for algorithm in ALGORITHMS:
        chosen = [
            next(
                (
                    r
                    for r in rows
                    if r["type"] == group
                    and r["algorithm"] == algorithm
                    and r["mode"] == "original"
                ),
                {},
            )
            for group in groups
        ]
        if not any(chosen):
            continue
        axes[0].plot(
            groups,
            [r.get("mean_ms") or np.nan for r in chosen],
            "o-",
            label=LABELS[algorithm],
            color=colors[algorithm],
        )
        axes[1].plot(
            groups,
            [
                r.get("mean_gap_pct") if r.get("mean_gap_pct") is not None else np.nan
                for r in chosen
            ],
            "o-",
            label=LABELS[algorithm],
            color=colors[algorithm],
        )
    axes[0].set(ylabel="Среднее время поиска, мс", yscale="log", title="Время поиска")
    axes[1].set(ylabel="Отклонение от длины ANYA, %", title="Качество исходного пути")
    for ax in axes:
        ax.tick_params(axis="x", labelrotation=35)
        ax.grid(alpha=0.25)
    axes[1].legend(fontsize=8)
    for suffix in ("png", "pdf"):
        fig.savefig(figures / f"comparison.{suffix}")
    plt.close(fig)
    ncols = 3
    nrows = math.ceil(len(groups) / ncols)
    fig, axes = plt.subplots(
        nrows, ncols, figsize=(13, 4 * nrows), squeeze=False, layout="constrained"
    )
    for ax, group in zip(axes.flat, groups):
        for r in rows:
            if (
                r["type"] == group
                and r["mode"] == "smoothed"
                and r["mean_ms"] is not None
                and r["mean_gap_pct"] is not None
            ):
                ax.scatter(
                    r["mean_ms"], r["mean_gap_pct"], color=colors[r["algorithm"]]
                )
                ax.annotate(
                    LABELS[r["algorithm"]],
                    (r["mean_ms"], r["mean_gap_pct"]),
                    fontsize=7,
                    xytext=(3, 3),
                    textcoords="offset points",
                )
        ax.set(
            title=group,
            xlabel="Поиск + сглаживание, мс",
            ylabel="Отклонение длины, %",
            xscale="log",
        )
        ax.grid(alpha=0.2)
    for ax in list(axes.flat)[len(groups) :]:
        ax.set_visible(False)
    for suffix in ("png", "pdf"):
        fig.savefig(figures / f"tradeoff.{suffix}")
    plt.close(fig)
    for entry in meta["maps"]:
        key = entry["key"]
        examples = []
        for job in meta["jobs"]:
            if job["map_key"] == key and job["status"] == "ok":
                lines = (folder / job["paths"]).read_text().splitlines()
                if lines:
                    example = json.loads(lines[-1])
                    with (folder / job["raw"]).open() as stream:
                        matching = next(
                            r
                            for r in csv.DictReader(stream)
                            if int(r["query_id"]) == example["query_id"]
                        )
                    example["smoothed_status"] = matching["smoothed_status"]
                    examples.append(example)
        if not examples:
            continue
        _, _, grid = read_map(map_path(entry))
        image = np.array([[0 if c in ".GS" else 1 for c in row] for row in grid])
        all_points = [
            p for e in examples for field in ("path", "smoothed_path") for p in e[field]
        ]
        if all_points:
            xmin, xmax = min(p[0] for p in all_points), max(p[0] for p in all_points)
            ymin, ymax = min(p[1] for p in all_points), max(p[1] for p in all_points)
            pad = max(4, 0.1 * max(xmax - xmin, ymax - ymin))
        fig, axes = plt.subplots(2, 4, figsize=(14, 8), layout="constrained")
        for ax, example in zip(
            axes.flat, sorted(examples, key=lambda e: ALGORITHMS.index(e["algorithm"]))
        ):
            ax.imshow(
                image,
                cmap="Greys",
                vmin=0,
                vmax=1,
                origin="upper",
                extent=(0, image.shape[1], image.shape[0], 0),
                interpolation="nearest",
            )
            for field, color in [("path", "#1766b4"), ("smoothed_path", "#dc5c22")]:
                points = example[field]
                if points:
                    ax.plot(
                        *zip(*points),
                        color=color,
                        linewidth=1.5,
                        label="исходный" if field == "path" else "сглаженный",
                    )
            if all_points:
                ax.set_xlim(max(0, xmin - pad), min(image.shape[1], xmax + pad))
                ax.set_ylim(min(image.shape[0], ymax + pad), max(0, ymin - pad))
            if example["path"]:
                ax.scatter(*example["path"][0], c="#188638", s=14, zorder=4)
                ax.scatter(*example["path"][-1], c="#a82020", s=14, zorder=4)
            ax.set_title(LABELS[example["algorithm"]], fontsize=10)
        for ax in list(axes.flat)[len(examples) :]:
            ax.set_visible(False)
        axes.flat[0].legend(fontsize=7)
        fig.suptitle(f"{entry['name']}: задача {examples[0]['query_id']}")
        fig.savefig(figures / f"paths_{key}.png")
        plt.close(fig)
    for job in meta["jobs"]:
        if job["status"] != "ok":
            continue
        entry = next(e for e in meta["maps"] if e["key"] == job["map_key"])
        _, _, grid = read_map(map_path(entry))
        rejected = None
        for line in (folder / job["paths"]).read_text().splitlines():
            example = json.loads(line)
            for a, b in zip(example["smoothed_path"], example["smoothed_path"][1:]):
                if not visible(grid, a, b):
                    rejected = (example, a, b)
                    break
            if rejected:
                break
        if not rejected:
            continue
        example, a, b = rejected
        image = np.array([[0 if c in ".GS" else 1 for c in row] for row in grid])
        fig, ax = plt.subplots(figsize=(7, 6), layout="constrained")
        ax.imshow(
            image,
            cmap="Greys",
            vmin=0,
            vmax=1,
            origin="upper",
            extent=(0, image.shape[1], image.shape[0], 0),
            interpolation="nearest",
        )
        for field, color, label in [
            ("path", "#1766b4", "Исходный путь"),
            ("smoothed_path", "#dc5c22", "Сглаженный путь"),
        ]:
            if example[field]:
                ax.plot(
                    *zip(*example[field]),
                    color=color,
                    marker="o",
                    markersize=3,
                    label=label,
                )
        ax.plot(
            [a[0], b[0]],
            [a[1], b[1]],
            color="red",
            linewidth=3,
            label="Пересечение препятствия",
        )
        ax.set_xlim(math.floor(min(a[0], b[0])) - 2, math.ceil(max(a[0], b[0])) + 2)
        ax.set_ylim(math.ceil(max(a[1], b[1])) + 2, math.floor(min(a[1], b[1])) - 2)
        ax.set_xticks(
            range(math.floor(min(a[0], b[0])) - 2, math.ceil(max(a[0], b[0])) + 3)
        )
        ax.set_yticks(
            range(math.floor(min(a[1], b[1])) - 2, math.ceil(max(a[1], b[1])) + 3)
        )
        ax.grid(alpha=0.4)
        ax.legend(fontsize=8)
        ax.set_title(
            f"{LABELS[example['algorithm']]}: отклонённый сглаженный путь\n{entry['name']}, задача {example['query_id']}"
        )
        fig.savefig(figures / "rejected_smoothing.png")
        plt.close(fig)
        break
    print(f"Figures: {figures}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default="results/comparison")
    parser.add_argument("--plots", action="store_true")
    args = parser.parse_args()
    folder = Path(args.input).resolve()
    meta, rows, issues = summarize(folder)
    if args.plots:
        plot(folder, meta, rows)
    print(f"Report: {folder / 'REPORT.md'}; diagnostics: {len(issues)}")
