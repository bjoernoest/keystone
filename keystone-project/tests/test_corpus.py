import json
import sys
from pathlib import Path

from keystone import Policy, blast_radius, independent_support

CORPUS = Path(__file__).resolve().parent.parent / "corpus"
sys.path.insert(0, str(CORPUS))
from science.load import load as load_science  # noqa: E402
from software_demo import result as software_result  # noqa: E402


def test_science_corpus_matches_its_disclosed_expected_counts():
    expected = json.loads((CORPUS / "science" / "corpus.json").read_text())["expected"]
    g = load_science()
    ind = independent_support(g, "C2", Policy(root_kinds=("Dataset",),
                                              support_edges=("SUPPORTED_BY",),
                                              ancestry_edges=("DERIVES_FROM",)))
    assert ind.citation_count == expected["support_edges"] == 7
    assert ind.lines == expected["independent_lines"] == 3
    assert set(ind.roots) == set(expected["independent_roots"])


def test_real_software_package_blast_radius():
    r = software_result()
    br = r["blast"]
    # httpcore -> _http_request -> charge -> sync_invoices -> test_sync
    assert br.targets == ["test:sync"]
    assert "fn:billing.parse_date" not in br.reachable
    assert br.paths["test:sync"].nodes == [
        "pkg:httpcore", "fn:billing._http_request", "fn:billing.charge",
        "fn:billing.sync_invoices", "test:sync"]
    assert br.rerun_order[-1] == "test:sync"
    assert br.unresolved == []
