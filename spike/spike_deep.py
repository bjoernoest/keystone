import os, random, tempfile, time
import relate
random.seed(1)
conn = relate.connect(os.path.join(tempfile.mkdtemp(), "d.rl"))
q = lambda s, p=None: conn.execute(s, p or {}).fetchall()
N = 10000
q("CREATE CONSTRAINT n_id FOR (n:N) REQUIRE n.id IS UNIQUE")
q("UNWIND range(0, $n-1) AS i CREATE (:N {id: i})", {"n": N})
e = [{"a": i, "b": random.randrange(max(0, i-50), i)} for i in range(1, N) for _ in range(2)]
q("UNWIND $e AS e MATCH (a:N {id:e.a}), (b:N {id:e.b}) CREATE (a)-[:RESTS_ON]->(b)", {"e": e})
for cap in (8, 32, 100, 500):
    t0 = time.time()
    try:
        r = q(f"MATCH (x:N {{id:100}}) MATCH (x)<-[:RESTS_ON|IMPLEMENTS|DEPENDS_ON*1..{cap}]-(n) RETURN count(DISTINCT n) AS c")
        print(cap, r, f"{time.time()-t0:.2f}s")
    except Exception as ex:
        print(cap, "FAILED", ex, f"{time.time()-t0:.2f}s")
    if time.time()-t0 > 20: break
