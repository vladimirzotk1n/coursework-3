#include <cmath>
#include "AnyAngleAlgorithm.h"

bool AnyAngleAlgorithm::LineOfSight(xyLocCont a, xyLocCont b)
{
#ifdef ANY_ANGLE_STATISTICS
    ++num_los_checks_;
#endif
    const auto inside = [this](xyLocCont p) {
        return p.x >= 0 && p.y >= 0 && p.x <= width_ - 2 && p.y <= height_ - 2;
    };
    if (!inside(a) || !inside(b)) return false;

    const double dx = double(b.x) - a.x, dy = double(b.y) - a.y;
    const int sx = (dx > 0) - (dx < 0), sy = (dy > 0) - (dy < 0);
    const auto first = [](double coordinate, int step) {
        return step < 0 ? int(std::ceil(coordinate)) - 1 : int(std::floor(coordinate));
    };
    int x = first(a.x, sx), y = first(a.y, sy);
    const int last_x = first(b.x, -sx), last_y = first(b.y, -sy);
    const bool vertical_edge = sx == 0 && x == a.x;
    const bool horizontal_edge = sy == 0 && y == a.y;

    for (;;) {
        if (!IsTraversable(x + 1, y + 1) &&
            !(vertical_edge && IsTraversable(x, y + 1)) &&
            !(horizontal_edge && IsTraversable(x + 1, y)) &&
            !(vertical_edge && horizontal_edge && IsTraversable(x, y)))
            return false;
        if (x == last_x && y == last_y) return true;

        if (x == last_x) {
            y += sy;
        } else if (y == last_y) {
            x += sx;
        } else {
            const double tx = std::abs((x + (sx > 0)) - double(a.x)) * std::abs(dy);
            const double ty = std::abs((y + (sy > 0)) - double(a.y)) * std::abs(dx);
            if (tx <= ty) x += sx;
            if (ty <= tx) y += sy;
        }
    }
}
