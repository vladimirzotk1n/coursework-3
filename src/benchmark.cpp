#include <chrono>
#include <cmath>
#include <fstream>
#include <iomanip>
#include <memory>
#include <sstream>
#include <stdexcept>
#include <string>
#include <sys/resource.h>
#include <vector>
#include "ThetaStar.h"
#include "FieldAStar.h"
#include "BlockAStar.h"
#include "SubgoalAA.h"
#include "ANYA.h"

using Clock = std::chrono::steady_clock;
double milliseconds(Clock::time_point start) {
    return std::chrono::duration<double, std::milli>(Clock::now() - start).count();
}

struct Grid {
    int width = 0, height = 0;
    std::vector<bool> cells;
    bool free(int x, int y) const {
        return x >= 0 && y >= 0 && x < width && y < height && cells[y * width + x];
    }
    bool corner(int x, int y) const {
        return x >= 0 && y >= 0 && x <= width && y <= height &&
            (free(x-1,y-1) || free(x,y-1) || free(x-1,y) || free(x,y));
    }
};

Grid read_map(const std::string& path) {
    std::ifstream in(path);
    if (!in) throw std::runtime_error("Cannot read map: " + path);
    Grid g;
    std::string key, kind;
    if (!(in >> key >> kind) || key != "type" || kind != "octile" ||
        !(in >> key >> g.height) || key != "height" ||
        !(in >> key >> g.width) || key != "width" ||
        !(in >> key) || key != "map" || g.width < 1 || g.height < 1 ||
        g.width > 4092 || g.height > 4092)
        throw std::runtime_error("Invalid map header or dimensions (maximum 4092)");
    std::string row;
    for (int y=0; y<g.height; ++y) {
        if (!(in >> row) || row.size() != static_cast<size_t>(g.width))
            throw std::runtime_error("Invalid map row " + std::to_string(y));
        for (char c : row) {
            if (std::string(".GS@OTW").find(c) == std::string::npos)
                throw std::runtime_error("Unknown terrain symbol");
            g.cells.push_back(c == '.' || c == 'G' || c == 'S');
        }
    }
    if (in >> row) throw std::runtime_error("Extra map rows");
    return g;
}

struct Query { int id, bucket; xyLoc start, goal; double grid_reference; };
std::vector<Query> read_queries(const std::string& path, const Grid& grid) {
    std::ifstream in(path);
    std::string line;
    if (!std::getline(in,line) || line != "id,bucket,start_x,start_y,goal_x,goal_y,grid_reference")
        throw std::runtime_error("Invalid prepared scenario header");
    std::vector<Query> result;
    while (std::getline(in,line)) {
        if (line.empty()) continue;
        for (char& c : line) if (c == ',') c=' ';
        std::istringstream row(line);
        Query q; int sx,sy,gx,gy;
        if (!(row >> q.id >> q.bucket >> sx >> sy >> gx >> gy >> q.grid_reference) ||
            !grid.corner(sx,sy) || !grid.corner(gx,gy))
            throw std::runtime_error("Invalid query: " + line);
        std::string extra;
        if (row >> extra) throw std::runtime_error("Extra query fields");
        q.start = xyLoc(sx,sy); q.goal = xyLoc(gx,gy);
        result.push_back(q);
    }
    if (result.empty()) throw std::runtime_error("No queries");
    return result;
}

struct Result {
    double search_ms=0, smooth_ms=0, length=0, smooth_length=0;
    int expansions=0, generated=0, los=0, turns=0, smooth_turns=0;
    std::string status="no_path", smooth_status="no_path";
    std::string validation="not_checked", smooth_validation="not_checked";
    std::vector<xyLocCont> path, smooth_path;
};

bool independently_visible(const Grid& grid, xyLocCont a, xyLocCont b) {
    constexpr double tolerance=2e-5;
    auto allowed=[&](double x,double y) {
        if(!std::isfinite(x)||!std::isfinite(y)||x < -tolerance||y < -tolerance||
           x > grid.width+tolerance||y > grid.height+tolerance) return false;
        int xs[2]={static_cast<int>(std::floor(x)),static_cast<int>(std::floor(x))};
        int ys[2]={static_cast<int>(std::floor(y)),static_cast<int>(std::floor(y))};
        if(std::abs(x-std::round(x))<=tolerance) { xs[0]=std::lround(x)-1; xs[1]=std::lround(x); }
        if(std::abs(y-std::round(y))<=tolerance) { ys[0]=std::lround(y)-1; ys[1]=std::lround(y); }
        for(int xx:xs) for(int yy:ys) if(grid.free(xx,yy)) return true;
        return false;
    };
    if(!allowed(a.x,a.y)||!allowed(b.x,b.y)) return false;
    std::vector<double> cuts{0,1};
    auto add_cuts=[&](double start,double end) {
        if(std::abs(end-start)<1e-12) return;
        for(int line=std::floor(std::min(start,end))+1;line<std::ceil(std::max(start,end));++line) {
            double t=(line-start)/(end-start);
            if(t>0&&t<1) cuts.push_back(t);
        }
    };
    add_cuts(a.x,b.x); add_cuts(a.y,b.y);
    std::sort(cuts.begin(),cuts.end());
    for(size_t i=1;i<cuts.size();++i) {
        if(cuts[i]-cuts[i-1]<1e-12) continue;
        double t=(cuts[i]+cuts[i-1])/2;
        if(!allowed(a.x+(static_cast<double>(b.x)-a.x)*t,a.y+(static_cast<double>(b.y)-a.y)*t)) return false;
    }
    return true;
}
bool independently_valid(const Grid& grid,const std::vector<xyLocCont>& path,xyLoc start,xyLoc goal) {
    if(path.empty()||std::hypot(path.front().x-start.x,path.front().y-start.y)>2e-5||
       std::hypot(path.back().x-goal.x,path.back().y-goal.y)>2e-5) return false;
    for(size_t i=1;i<path.size();++i) if(!independently_visible(grid,path[i-1],path[i])) return false;
    return true;
}
struct Solver {
    virtual ~Solver() = default;
    virtual Result run(const Query&) = 0;
};

template<class Algorithm> class Adapter final : public Algorithm, public Solver {
    const Grid& grid_;
public:
    template<class... Args> explicit Adapter(const Grid& grid,Args&&... args) : Algorithm(std::forward<Args>(args)...),grid_(grid) {}
    Result run(const Query& q) override {
        this->StartStatistics(q.start,q.goal);
        Result r;
        std::vector<xyLoc> discrete, smoothed;
        std::vector<xyLocCont> continuous, smoothed_cont;
        const auto start = Clock::now();
        double returned_cost;
        if (this->UsingXYLocCont())
            returned_cost = this->FindXYLocContPath(q.start,q.goal,continuous);
        else
            returned_cost = this->FindXYLocPath(q.start,q.goal,discrete);
        r.search_ms = milliseconds(start);
        r.expansions=this->num_expansions_; r.generated=this->num_generated_; r.los=this->num_los_checks_;
        bool found = returned_cost < INFINITE_COST && std::isfinite(returned_cost);
        if (!found) return r;
        if (this->UsingXYLocCont()) {
            r.length=this->EvaluatePath(continuous,true);
            r.path=continuous;
        } else {
            r.length=this->EvaluatePath(discrete,true);
            for (auto p : discrete) r.path.emplace_back(p);
        }
        r.turns=this->num_heading_changes_;
        r.status=(r.length < INFINITE_COST && std::isfinite(r.length)) ? "ok" : "invalid_path";
        r.validation=r.status=="ok" ? "passed" : "author_check_failed";
        if(r.status=="ok" && !independently_valid(grid_,r.path,q.start,q.goal)) {
            r.status="invalid_path"; r.validation="independent_check_failed";
        }
        if (r.status != "ok") { r.smooth_status="invalid_path"; return r; }
        const auto smoothing_start=Clock::now();
        if (this->UsingXYLocCont()) this->SmoothPath(continuous,smoothed_cont);
        else this->SmoothPath(discrete,smoothed);
        r.smooth_ms=milliseconds(smoothing_start);
        if (this->UsingXYLocCont()) {
            r.smooth_length=this->EvaluatePath(smoothed_cont,true);
            r.smooth_path=smoothed_cont;
        } else {
            r.smooth_length=this->EvaluatePath(smoothed,true);
            for (auto p : smoothed) r.smooth_path.emplace_back(p);
        }
        r.smooth_turns=this->num_heading_changes_;
        r.smooth_status=(r.smooth_length < INFINITE_COST && std::isfinite(r.smooth_length)) ? "ok" : "invalid_path";
        r.smooth_validation=r.smooth_status=="ok" ? "passed" : "author_check_failed";
        if(r.smooth_status=="ok" && !independently_valid(grid_,r.smooth_path,q.start,q.goal)) {
            r.smooth_status="invalid_path"; r.smooth_validation="independent_check_failed";
        }
        return r;
    }
};

std::unique_ptr<Solver> make_solver(const std::string& name, Grid& g) {
    if (name=="astar_euc") return std::make_unique<Adapter<ThetaStar>>(g,g.cells,g.width,g.height,A_STAR_EUC);
    if (name=="astar_oct") return std::make_unique<Adapter<ThetaStar>>(g,g.cells,g.width,g.height,A_STAR_OCT);
    if (name=="theta") return std::make_unique<Adapter<ThetaStar>>(g,g.cells,g.width,g.height,THETA_STAR);
    if (name=="lazy_theta") return std::make_unique<Adapter<ThetaStar>>(g,g.cells,g.width,g.height,LAZY_THETA_STAR);
    if (name=="field") return std::make_unique<Adapter<FieldAStar>>(g,g.cells,g.width,g.height);
    if (name=="block") return std::make_unique<Adapter<BlockAStar>>(g,g.cells,g.width,g.height,5);
    if (name=="sub2") return std::make_unique<Adapter<SubgoalAA>>(g,g.cells,g.width,g.height,2,SUBGOAL_THETA_STAR);
    if (name=="anya") return std::make_unique<Adapter<ANYA>>(g,g.cells,g.width,g.height);
    throw std::runtime_error("Unknown algorithm: " + name);
}

void write_points(std::ostream& out, const std::vector<xyLocCont>& path) {
    out << '[';
    for (size_t i=0;i<path.size();++i) { if(i) out << ','; out << '[' << path[i].x << ',' << path[i].y << ']'; }
    out << ']';
}
double peak_rss_mib() {
    rusage usage{}; getrusage(RUSAGE_SELF,&usage);
#ifdef __APPLE__
    return usage.ru_maxrss / (1024.0*1024.0);
#else
    return usage.ru_maxrss / 1024.0;
#endif
}

int main(int argc, char** argv) try {
    std::string map, queries, output, algorithm, paths;
    int repeat=3, warmup=1, path_limit=3;
    for (int i=1;i<argc;++i) {
        std::string arg=argv[i];
        if (arg=="--list") { std::cout << "astar_euc astar_oct theta lazy_theta field block sub2 anya\n"; return 0; }
        if (arg=="--help") {
            std::cout << "pathbench --map MAP --queries CSV --algorithm NAME --output CSV [--repeat 3 --warmup 1 --paths JSONL --path-limit 3]\n"; return 0;
        }
        if (i+1==argc) throw std::runtime_error("Missing argument value");
        std::string value=argv[++i];
        if(arg=="--map") map=value;
        else if(arg=="--queries") queries=value;
        else if(arg=="--output") output=value;
        else if(arg=="--algorithm") algorithm=value;
        else if(arg=="--paths") paths=value;
        else if(arg=="--repeat") repeat=std::stoi(value);
        else if(arg=="--warmup") warmup=std::stoi(value);
        else if(arg=="--path-limit") path_limit=std::stoi(value);
        else throw std::runtime_error("Unknown option: " + arg);
    }
    if(map.empty()||queries.empty()||output.empty()||algorithm.empty()||repeat<1||warmup<0||path_limit<0)
        throw std::runtime_error("Invalid arguments (see --help)");
    auto grid=read_map(map);
    auto tasks=read_queries(queries,grid);
    std::ofstream csv(output);
    if (!csv) throw std::runtime_error("Cannot write CSV: " + output);
    std::ofstream jsonl;
    if (!paths.empty()) { jsonl.open(paths); if(!jsonl) throw std::runtime_error("Cannot write paths"); }
    csv << std::setprecision(12);
    jsonl << std::setprecision(12);
    const auto preprocess_start=Clock::now();
    auto solver=make_solver(algorithm,grid);
    double preprocess_ms=milliseconds(preprocess_start);
    csv << "algorithm,query_id,repeat,bucket,start_x,start_y,goal_x,goal_y,grid_reference,status,smoothed_status,validation,smoothed_validation,search_ms,smoothing_ms,length,smoothed_length,expansions,generated,los_checks,turns,smoothed_turns,preprocess_ms,peak_process_rss_mib\n";
    for(int pass=0;pass<warmup;++pass) for(const auto& q:tasks) solver->run(q);
    for(int rep=0;rep<repeat;++rep) {
        for(size_t index=0;index<tasks.size();++index) {
            const auto& q=tasks[index]; auto r=solver->run(q);
            csv << algorithm << ',' << q.id << ',' << rep << ',' << q.bucket << ','
                << q.start.x << ',' << q.start.y << ',' << q.goal.x << ',' << q.goal.y << ',' << q.grid_reference << ','
                << r.status << ',' << r.smooth_status << ',' << r.validation << ',' << r.smooth_validation << ',' << r.search_ms << ',' << r.smooth_ms << ',';
            if(r.status=="ok") csv << r.length;
            csv << ',';
            if(r.smooth_status=="ok") csv << r.smooth_length;
            csv << ',' << r.expansions << ',' << r.generated << ',' << r.los << ',' << r.turns << ',' << r.smooth_turns
                << ',' << preprocess_ms << ',' << peak_rss_mib() << '\n';
            if(rep==0 && static_cast<int>(index)<path_limit && jsonl.is_open()) {
                jsonl << "{\"algorithm\":\"" << algorithm << "\",\"query_id\":" << q.id << ",\"status\":\"" << r.status << "\",\"path\":";
                write_points(jsonl,r.path); jsonl << ",\"smoothed_path\":"; write_points(jsonl,r.smooth_path); jsonl << "}\n";
            }
        }
        csv.flush();
    }
    if(!csv) throw std::runtime_error("CSV write failed");
    return 0;
} catch (const std::exception& e) {
    std::cerr << "pathbench: " << e.what() << '\n'; return 2;
}
