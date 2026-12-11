import textwrap

from keystone import blast_radius
from keystone.ingest_repo import ingest_repo


def _repo(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "__init__.py").write_text("")
    (tmp_path / "app" / "util.py").write_text(textwrap.dedent("""
        import networkx

        def graph():
            return networkx.DiGraph()
    """))
    (tmp_path / "app" / "core.py").write_text(textwrap.dedent("""
        from app import util
        from app.util import graph

        def run():
            return graph()

        def via_module():
            return util.graph()

        def lazy(name):
            return getattr(util, name)()

        def main():
            run()

        if __name__ == "__main__":
            main()
    """))
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_core.py").write_text(textwrap.dedent("""
        from app.core import run

        def test_run():
            assert run() is not None
    """))
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "app"\n[project.scripts]\napp = "app.core:main"\n')
    return tmp_path


def test_repo_graph_resolves_calls_tests_entry_points_and_packages(tmp_path):
    g = ingest_repo(_repo(tmp_path))
    try:
        calls = {(e["src"], e["dst"]) for e in g.edges("CALLS")}
        assert ("fn:app.core.run", "fn:app.util.graph") in calls
        assert ("fn:app.core.via_module", "fn:app.util.graph") in calls
        assert ("test:test_core.test_run", "fn:app.core.run") in calls
        assert {"ep:cli:app", "ep:main:app.core"} <= {n["id"] for n in g.nodes("EntryPoint")}
        assert ("fn:app.util.graph", "pkg:networkx") in {(e["src"], e["dst"]) for e in g.edges("USES")}
    finally:
        g.close()


def test_blast_of_a_package_reaches_tests_and_reports_dynamic_calls(tmp_path):
    g = ingest_repo(_repo(tmp_path))
    try:
        br = blast_radius(g, "pkg:networkx")
        assert "test:test_core.test_run" in br.targets
        assert "ep:cli:app" in br.targets
        assert any("getattr" in u["detail"] for u in br.unresolved)
        assert not br.must_targets  # static analysis only: nothing is runtime-observed
    finally:
        g.close()
