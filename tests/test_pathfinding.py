import csv
import heapq
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"scripts"))
from common import sha256, ALGORITHMS, corner_valid, select_tasks, write_queries
from geometry import visible, valid_path
from report import paired_summary, map_path, collapse, percentile, summarize


def shortest(rows,start,goal,grid_only=False):
    h,w=len(rows),len(rows[0])
    vertices=[(x,y) for y in range(h+1) for x in range(w+1) if corner_valid(rows,x,y)]
    distances={start:0.0}
    queue=[(0.0,start)]
    while queue:
        length,u=heapq.heappop(queue)
        if length>distances[u]+1e-10: continue
        if u==goal: return length
        for v in vertices:
            if u==v or (grid_only and max(abs(u[0]-v[0]),abs(u[1]-v[1]))>1): continue
            if visible(rows,u,v):
                candidate=length+math.dist(u,v)
                if candidate<distances.get(v,math.inf)-1e-10:
                    distances[v]=candidate
                    heapq.heappush(queue,(candidate,v))
    return math.inf


class GeometryTests(unittest.TestCase):
    def test_boundary_rules(self):
        self.assertTrue(visible([".@","@."],(0,0),(2,2)))
        self.assertFalse(visible([".@","@."],(0,2),(2,0)))
        self.assertFalse(visible(["@@",".."],(1,0),(1,1)))
        self.assertTrue(visible(["..","@@"],(0,1),(2,1)))
        self.assertFalse(visible([".@."],(0,0.5),(3,0.5)))
        self.assertFalse(visible(["..."],(-1,0),(2,0)))
        self.assertFalse(visible(["......","....@.","@.@...","...@..","......","......"],
                                 (3,4),(2,2.317810059)))

    def test_stratified_selection(self):
        tasks=[{"id":i,"bucket":i//10} for i in range(100)]
        selection=select_tasks(tasks,10)
        self.assertEqual([q["bucket"] for q in selection],list(range(10)))
        self.assertEqual(select_tasks(tasks,0),tasks)

    def test_collapse_failed_repeat_is_not_success(self):
        row=dict(repeat="0",status="ok",smoothed_status="ok",length="3",smoothed_length="3",
                 turns="0",smoothed_turns="0",search_ms="2",smoothing_ms="1",expansions="2",generated="3",los_checks="0")
        failure={**row,"repeat":"1","status":"invalid_path","smoothed_status":"invalid_path"}
        self.assertEqual(collapse([row,failure],2),{})
        self.assertIsNone(collapse([row],2))
        self.assertEqual(percentile([1,2,3],.95),2.9)


class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary=tempfile.TemporaryDirectory()
        cls.folder=Path(cls.temporary.name)

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def execute(self,rows,tasks,algorithm):
        map_path=self.folder/"test.map"
        map_path.write_text(f"type octile\nheight {len(rows)}\nwidth {len(rows[0])}\nmap\n"+"\n".join(rows)+"\n")
        queries=[dict(id=i,bucket=0,start_x=s[0],start_y=s[1],goal_x=g[0],goal_y=g[1],grid_reference=0)
                 for i,(s,g) in enumerate(tasks)]
        query_path=self.folder/"queries.csv"
        write_queries(query_path,queries)
        output=self.folder/"out.csv"
        paths=self.folder/"out.jsonl"
        process=subprocess.run([str(ROOT/"build/pathbench"),"--map",str(map_path),"--queries",str(query_path),
                                "--algorithm",algorithm,"--output",str(output),"--paths",str(paths),
                                "--path-limit",str(len(tasks)),"--repeat","2","--warmup","1"],
                               capture_output=True,text=True,timeout=30)
        self.assertEqual(process.returncode,0,process.stdout+process.stderr)
        with output.open() as stream: measurements=list(csv.DictReader(stream))
        examples=[json.loads(line) for line in paths.read_text().splitlines()]
        return measurements,examples

    def test_all_algorithms_and_independent_optima(self):
        fixtures=[
            (["....."]*5,[((0,0),(5,3)),((2,2),(2,2)),((5,5),(0,0))]),
            ([".....","..@..","..@..","..@..","....."],[((0,2),(5,2)),((5,5),(0,0))]),
            (["..@..","..@..","..@..","..@..","..@.."],[((0,2),(5,2))]),
            ([".@","@."],[((0,0),(2,2))]),
            (["...@..",".@.@..",".@....","...@@.","......"],[((0,0),(6,5)),((6,1),(0,4))])]
        for rows,tasks in fixtures:
            optimal=[shortest(rows,s,g) for s,g in tasks]
            grid_optimal=[shortest(rows,s,g,True) for s,g in tasks]
            for algorithm in ALGORITHMS:
                with self.subTest(algorithm=algorithm,rows=rows):
                    measurements,examples=self.execute(rows,tasks,algorithm)
                    self.assertEqual(len(measurements),2*len(tasks))
                    for r in measurements:
                        index=int(r["query_id"])
                        if math.isinf(optimal[index]):
                            self.assertEqual(r["status"],"no_path")
                            self.assertEqual(r["length"],"")
                            continue
                        self.assertEqual(r["status"],"ok")
                        self.assertEqual(r["smoothed_status"],"ok")
                        length=float(r["length"])
                        self.assertGreaterEqual(length+2e-5,optimal[index])
                        self.assertLessEqual(float(r["smoothed_length"]),length+2e-5)
                        if algorithm=="anya": self.assertAlmostEqual(length,optimal[index],delta=2e-5)
                        if algorithm.startswith("astar"): self.assertAlmostEqual(length,grid_optimal[index],delta=2e-5)
                    for example in examples:
                        i=example["query_id"]
                        if math.isinf(optimal[i]): continue
                        for field in ("path","smoothed_path"):
                            self.assertTrue(valid_path(rows,example[field],*tasks[i]),example)

    def test_field_smoothing_checks_fractional_end_segments(self):
        grid = ["......", "....@.", "@.@...", "...@..", "......", "......"]
        tasks = [((0, 1), (6, 5)), ((6, 5), (0, 1))]
        for transpose in (False, True):
            rows = ["".join(col) for col in zip(*grid)] if transpose else grid
            for mirror in (False, True):
                def transform(point):
                    x, y = reversed(point) if transpose else point
                    return (6 - x if mirror else x, y)

                cases = [(transform(a), transform(b)) for a, b in tasks]
                terrain = [r[::-1] for r in rows] if mirror else rows
                with self.subTest(transpose=transpose, mirror=mirror):
                    measurements, examples = self.execute(terrain, cases, "field")
                    for row in measurements:
                        self.assertEqual(row["status"], "ok")
                        self.assertEqual(row["smoothed_status"], "ok")
                        self.assertLess(float(row["smoothed_length"]), float(row["length"]))
                    for example in examples:
                        start, goal = cases[example["query_id"]]
                        self.assertTrue(valid_path(terrain, example["smoothed_path"], start, goal))

    def test_invalid_cli(self):
        process=subprocess.run([str(ROOT/"build/pathbench")],capture_output=True,text=True)
        self.assertEqual(process.returncode,2)


class ReportTests(unittest.TestCase):
    def test_map_checksum(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "grid.map"
            path.write_text("original")
            entry = {"map": str(path), "map_sha256": sha256(path)}
            self.assertEqual(map_path(entry), path)
            path.write_text("changed")
            with self.assertRaisesRegex(ValueError, "checksum"):
                map_path(entry)

    def test_smoothing_pairs_only_matching_map_and_query(self):
        def row(name, mode, length):
            return dict(map=name, query_id=1, algorithm="field", type="random20",
                        mode=mode, length=length, gap_pct=None, turns=1, time_ms=2)
        rows = [row("a", "original", 10), row("b", "original", 200),
                row("a", "smoothed", 9), row("c", "smoothed", 5)]
        result = paired_summary(rows)
        self.assertEqual({r["group"] for r in result}, {"all", "random", "random20"})
        for r in result:
            self.assertEqual(r["paired_queries"], 1)
            self.assertEqual(r["mean_length_before"], 10)
            self.assertAlmostEqual(r["mean_reduction_pct"], 10)
            self.assertIsNone(r["mean_gap_pct_after"])


    def test_failed_job_does_not_supply_partial_measurements(self):
        with tempfile.TemporaryDirectory() as directory:
            folder=Path(directory)
            map_path=folder/"tiny.map"
            map_path.write_text("type octile\nheight 1\nwidth 1\nmap\n.\n")
            metadata={"config":{"algorithms":["astar_oct","anya"],"repeats":3},
                      "platform":"test","machine":"test", "maps":[
                          {"key":"test__tiny","name":"tiny","type":"test","map":str(map_path),
                           "map_sha256":sha256(map_path),"selected_ids":[0],"selected_queries":1}],"jobs":[]}
            row=dict(query_id="0",repeat="0",status="ok",smoothed_status="ok",length="1",smoothed_length="1",
                     turns="0",smoothed_turns="0",search_ms="2",smoothing_ms="1",expansions="2",generated="3",
                     los_checks="0",preprocess_ms="5",peak_process_rss_mib="20",start_x="0",start_y="0",goal_x="1",goal_y="0")
            for algorithm,status in [("astar_oct","ok"),("anya","timeout")]:
                path=folder/(algorithm+".csv")
                with path.open("w",newline="") as stream:
                    writer=csv.DictWriter(stream,fieldnames=list(row))
                    writer.writeheader()
                    writer.writerows([{**row,"repeat":str(i)} for i in range(3 if status=="ok" else 1)])
                (folder/(algorithm+".jsonl")).write_text("")
                metadata["jobs"].append(dict(map_key="test__tiny",algorithm=algorithm,status=status,
                                             raw=path.name,paths=algorithm+".jsonl"))
            (folder/"metadata.json").write_text(json.dumps(metadata))
            _,rows,issues=summarize(folder)
            self.assertTrue(any(issue["kind"]=="failed_job" for issue in issues))
            self.assertEqual({row["paired_queries"] for row in rows},{0})
            for result in rows:
                self.assertIsNone(result["mean_ms"])
                self.assertEqual(result["success_pct"],100 if result["algorithm"]=="astar_oct" else 0)


if __name__=="__main__": unittest.main()
