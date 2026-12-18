import math


def visible(rows, a, b, tolerance=2e-5):
    h, w = len(rows), len(rows[0])

    def free(x, y):
        return 0 <= x < w and 0 <= y < h and rows[y][x] in ".GS"

    def point_allowed(x, y):
        if (
            not math.isfinite(x + y)
            or x < -tolerance
            or y < -tolerance
            or x > w + tolerance
            or y > h + tolerance
        ):
            return False
        xs = (
            [round(x) - 1, round(x)]
            if abs(x - round(x)) <= tolerance
            else [math.floor(x)]
        )
        ys = (
            [round(y) - 1, round(y)]
            if abs(y - round(y)) <= tolerance
            else [math.floor(y)]
        )
        return any(free(xx, yy) for xx in xs for yy in ys)

    if not point_allowed(*a) or not point_allowed(*b):
        return False
    cuts = [0.0, 1.0]
    for start, end in zip(a, b):
        if abs(end - start) > 1e-12:
            for boundary in range(
                math.floor(min(start, end)) + 1, math.ceil(max(start, end))
            ):
                t = (boundary - start) / (end - start)
                if 0 < t < 1:
                    cuts.append(t)
    cuts = sorted(set(cuts))
    return all(
        point_allowed(
            a[0] + (b[0] - a[0]) * (left + right) / 2,
            a[1] + (b[1] - a[1]) * (left + right) / 2,
        )
        for left, right in zip(cuts, cuts[1:])
        if right - left > 1e-12
    )


def valid_path(rows, path, start, goal):
    return (
        bool(path)
        and math.dist(path[0], start) < 2e-5
        and math.dist(path[-1], goal) < 2e-5
        and all(visible(rows, a, b) for a, b in zip(path, path[1:]))
    )
