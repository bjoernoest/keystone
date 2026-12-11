"""Spike part 2: why is variable-length slow, and is a frontier BFS fast enough?"""
import os
import random
import tempfile
import time

import networkx as nx
import relate

random.seed(1)
tmp = tempfile.mkdtemp()
conn = relate.connect(os.path.join(tmp, "perf.rl"))


def q(stmt, params=None):
    return conn.execute(stmt, params or {}).fetchall()


def timed(label, stmt, params=None):
    t0 = time.time()
    try:
        rows = q(stmt, params)
        print(f"{label}: {rows[:3]} in {time.time()-t0:.2f}s")
    except Exception as e:
        print(f"{label}: FAILED {type(e).__name__}: {e} ({time.time()-t0:.2f}s)")


N = 10000
q("CREATE CONSTRAINT n_id FOR (n:N) REQUIRE n.id IS UNIQUE")
q("UNWIND range(0, $n-1) AS i CREATE (:N {id: i})", {"n": N})
G = nx.DiGraph()
edges = []
for i in range(1, N):
    for _ in range(2):
        j = random.randrange(max(0, i - 50), i)
        edges.append({"a": i, "b": j})
        G.add_edge(i, j)
q("UNWIND $e AS e MATCH (a:N {id:e.a}), (b:N {id:e.b}) CREATE (a)-[:RESTS_ON]->(b)", {"e": edges})

timed("one-hop into 5000", "MATCH (n)-[:RESTS_ON]->(:N {id:5000}) RETURN count(n) AS c")
timed("single type *1..8 anchored right",
      "MATCH (x:N {id:9000}) MATCH (n)-[:RESTS_ON*1..8]->(x) RETURN count(DISTINCT n) AS c")
timed("multi-type, anchored left (reverse arrow)",
      "MATCH (x:N {id:9000}) MATCH (x)<-[:RESTS_ON|IMPLEMENTS|DEPENDS_ON*1..8]-(n) RETURN count(DISTINCT n) AS c")
timed("multi-type 5000 reverse",
      "MATCH (x:N {id:5000}) MATCH (x)<-[:RESTS_ON|IMPLEMENTS|DEPENDS_ON*1..8]-(n) RETURN count(DISTINCT n) AS c")

for start in (9000, 5000):
    exp = {n for n in nx.ancestors(G, start)
           if nx.shortest_path_length(G, n, start) <= 8}
    print(f"networkx ancestors of {start} within 8 hops: {len(exp)}; all ancestors: {len(nx.ancestors(G, start))}")


def bfs(start):
    seen, frontier = {start}, [start]
    while frontier:
        rows = q("UNWIND $ids AS i MATCH (n)-[:RESTS_ON|IMPLEMENTS|DEPENDS_ON]->(:N {id:i}) "
                 "RETURN DISTINCT n.id AS id", {"ids": frontier})
        frontier = [r["id"] for r in rows if r["id"] not in seen]
        seen.update(frontier)
    return seen - {start}


for start in (9000, 5000, 100):
    t0 = time.time()
    res = bfs(start)
    ok = res == nx.ancestors(G, start)
    print(f"frontier BFS from {start}: {len(res)} nodes in {time.time()-t0:.2f}s, matches networkx={ok}")
