"""Day-1 spike: answers the open questions from the project plan empirically.

Run: .venv/bin/python spike/spike.py
"""
import os
import subprocess
import sys
import tempfile
import time

import relate

print("relate version:", getattr(relate, "__version__", "?"))
tmp = tempfile.mkdtemp()
path = os.path.join(tmp, "spike.rl")


def q(conn, stmt, params=None):
    return conn.execute(stmt, params or {}).fetchall()


conn = relate.connect(path)
print("Q1 open .rl: ok", path)

# Basic create + params
q(conn, "CREATE (:A {id: $id})", {"id": "a1"})
q(conn, "MATCH (a:A {id:'a1'}) CREATE (:D {id:'d1'})-[:RESTS_ON]->(a)")
q(conn, "MATCH (d:D {id:'d1'}) CREATE (:D {id:'d2'})-[:RESTS_ON]->(d)")
q(conn, "MATCH (d:D {id:'d2'}) CREATE (:T {id:'t1'})-[:IMPLEMENTS]->(d)")
q(conn, "MATCH (t:T {id:'t1'}) CREATE (:T {id:'t2'})-[:DEPENDS_ON]->(t)")

# Q2 multi-type variable-length
rows = q(conn, """MATCH (a:A {id:'a1'})
MATCH (n)-[:RESTS_ON|IMPLEMENTS|DEPENDS_ON*1..8]->(a)
RETURN DISTINCT n.id AS id ORDER BY id""")
print("Q2 multi-type var-length:", [r["id"] for r in rows])
rows = q(conn, """MATCH (a:A {id:'a1'})
MATCH (n)-[:RESTS_ON|IMPLEMENTS|DEPENDS_ON*0..8]->(a)
RETURN DISTINCT n.id AS id ORDER BY id""")
print("Q2b *0..8 includes self:", [r["id"] for r in rows])
print("Q2c record type:", type(rows[0]), rows[0])

# Q4 date/time
rows = q(conn, "RETURN timestamp() AS ts, datetime() AS dt")
print("Q4 time:", rows[0])

# Q3 transactions: atomic claim pattern
conn.autocommit = False
q(conn, "MATCH (t:T {id:'t2'}) SET t.status='claimed', t.holder='x'")
conn.rollback()
conn.autocommit = True
print("Q3 rollback:", q(conn, "MATCH (t:T {id:'t2'}) RETURN t.status AS s")[0])

# conditional claim in one statement
r = q(conn, """MATCH (t:T {id:'t2'}) WHERE t.holder IS NULL OR t.until < $now
SET t.holder=$agent, t.until=$until RETURN t.id AS id""",
      {"agent": "x", "now": 0, "until": 10})
print("Q3 cond claim 1:", r)
r = q(conn, """MATCH (t:T {id:'t2'}) WHERE t.holder IS NULL OR t.until < $now
SET t.holder=$agent, t.until=$until RETURN t.id AS id""",
      {"agent": "y", "now": 5, "until": 20})
print("Q3 cond claim 2 (should be empty):", r)

# Q5 fulltext
try:
    q(conn, "CREATE FULLTEXT INDEX fact_text FOR (f:Fact) ON EACH [f.text]")
    q(conn, "CREATE (:Fact {id:'f1', text:'Auth uses JWT tokens'})")
    q(conn, "CREATE (:Fact {id:'f2', text:'DBX is Apache licensed'})")
    rows = q(conn, """MATCH (f:Fact) SEARCH f IN (FULLTEXT INDEX fact_text FOR $q LIMIT 5)
SCORE AS score RETURN f.id AS id, score""", {"q": "JWT"})
    print("Q5 fulltext:", rows)
except Exception as e:
    print("Q5 fulltext FAILED:", type(e).__name__, e)

# Constraints
try:
    q(conn, "CREATE CONSTRAINT fact_id FOR (f:Fact) REQUIRE f.id IS UNIQUE")
    print("Q constraint: ok")
except Exception as e:
    print("Q constraint FAILED:", e)

# Q1b second process cannot open while held
code = f"import relate; relate.connect({path!r})"
p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
print("Q1b second process:", "ok" if p.returncode == 0 else p.stderr.strip().splitlines()[-1])
conn.close()

# Q6 reopen persistence
conn = relate.connect(path)
print("Q6 reopen counts:", q(conn, "MATCH (n) RETURN count(n) AS c")[0])
conn.close()

# Q7 perf on 10k nodes: random DAG via UNWIND
import random
random.seed(1)
p2 = os.path.join(tmp, "perf.rl")
conn = relate.connect(p2)
N = 10000
q(conn, "UNWIND range(0, $n-1) AS i CREATE (:N {id: i})", {"n": N})
q(conn, "CREATE INDEX n_id FOR (n:N) ON (n.id)")
edges = []
for i in range(1, N):
    for _ in range(2):
        j = random.randrange(max(0, i - 50), i)
        edges.append({"a": i, "b": j})
t0 = time.time()
q(conn, """UNWIND $e AS e MATCH (a:N {id:e.a}), (b:N {id:e.b})
CREATE (a)-[:RESTS_ON]->(b)""", {"e": edges})
print(f"Q7 load {len(edges)} edges: {time.time()-t0:.2f}s")
t0 = time.time()
rows = q(conn, """MATCH (x:N {id: 9000})
MATCH (n)-[:RESTS_ON|IMPLEMENTS|DEPENDS_ON*1..8]->(x) RETURN count(DISTINCT n) AS c""")
print(f"Q7 var-length from leaf-ish node: {rows[0]} in {time.time()-t0:.2f}s")
t0 = time.time()
rows = q(conn, """MATCH (x:N {id: 5000})
MATCH (n)-[:RESTS_ON|IMPLEMENTS|DEPENDS_ON*1..8]->(x) RETURN count(DISTINCT n) AS c""")
print(f"Q7 var-length from mid node: {rows[0]} in {time.time()-t0:.2f}s")
conn.close()
