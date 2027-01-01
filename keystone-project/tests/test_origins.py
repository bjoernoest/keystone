import pytest

from keystone.origins import assign_origins, declared_key, registrable, url_key


def _src(ref, kind="url", **p):
    return {"kind": kind, "ref": ref, **p}


def _count(*sources):
    """Number of distinct origins; a source without one is its own root."""
    got = assign_origins({f"s-{i}": s for i, s in enumerate(sources)})
    return len({got[f"s-{i}"].id if f"s-{i}" in got else f"s-{i}" for i in range(len(sources))})


def _sketch(*bins):
    return "".join(f"{b:04x}" for b in bins)


@pytest.mark.parametrize("address,key", [
    ("https://arxiv.org/abs/2401.01234v2", "arxiv:2401.01234"),
    ("https://arxiv.org/pdf/2401.01234.pdf", "arxiv:2401.01234"),
    ("https://doi.org/10.48550/arXiv.2401.01234", "arxiv:2401.01234"),
    ("https://www.biorxiv.org/content/10.1101/2024.01.02.573900v3.full", "doi:10.1101/2024.01.02.573900"),
    ("https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0123456&x=1", "doi:10.1371/journal.pone.0123456"),
    ("https://www.nature.com/articles/s41586-020-2649-2", "doi:10.1038/s41586-020-2649-2"),
    ("https://raw.githubusercontent.com/Neo4j/x/main/README.md", "github:neo4j"),
    ("https://web.archive.org/web/2020/https://www.acme.com/pr", "site:acme.com"),
    ("https://docs.example.co.uk/a", "site:example.co.uk"),
    ("https://alice.github.io/a", "site:alice.github.io"),
    ("http://127.0.0.1:9/one", "site:127.0.0.1"),
    ("https://www.reddit.com/r/x/1", None),
    ("https://example.com:bad/", "site:example.com"),
])
def test_address_reveals_its_origin(address, key):
    assert url_key(address)[0] == key


def test_registrable_keeps_short_hosts():
    assert registrable("acme.com") == "acme.com" and registrable("localhost") == "localhost"


def test_papers_on_one_server_are_separate_but_versions_are_not():
    assert _count(*[_src(f"https://arxiv.org/abs/2401.0000{i}") for i in range(5)]) == 5
    assert _count(_src("https://arxiv.org/abs/2401.00001v1"), _src("https://arxiv.org/pdf/2401.00001v2")) == 1


def test_one_publisher_is_one_origin_across_subdomains():
    assert _count(_src("https://docs.acme.com/a"), _src("https://www.acme.com/b")) == 1
    assert _count(_src("https://acme.com/a"), _src("https://other.org/b")) == 2


def test_declared_origin_joins_copies_and_the_original():
    pr = "https://acme.com/press/1"
    copies = [_src(f"https://news{i}.com/x", origin=pr) for i in range(4)]
    assert _count(*copies, _src(pr)) == 1
    assert declared_key("doi:10.1000/ABC") == declared_key("https://doi.org/10.1000/abc") == "doi:10.1000/abc"
    assert _count(_src("a.md", "file", origin="Lab  report"), _src("b.md", "file", origin="lab report")) == 1


def test_same_content_is_one_origin():
    assert _count(_src("a.md", "file", hash="h"), _src("copy/a.md", "file", hash="h")) == 1
    assert _count(_src("a.md", "file", hash="MISSING"), _src("b.md", "file", hash="MISSING")) == 2
    common = list(range(64))
    a = _sketch(*common, *range(1000, 1064))
    b = _sketch(*common, *range(2000, 2064))
    c = _sketch(*range(3000, 3128))
    pages = [_src("https://one.com/1", sketch=a), _src("https://two.com/2", sketch=b), _src("https://three.com/3", sketch=c)]
    assert _count(*pages) == 2


def test_unknown_origins_never_add_up():
    posts = [_src(f"https://www.reddit.com/r/x/{i}") for i in range(4)]
    assert _count(*posts) == 1
    assert {o.basis for o in assign_origins(dict(enumerate(posts))).values()} == {"unknown"}
    assert _count(*posts, _src("https://acme.com/a")) == 2


def test_a_copy_on_an_open_host_joins_its_original_without_dragging_other_posts_along():
    s = _sketch(*range(128))
    got = assign_origins({"copy": _src("https://reddit.com/1", sketch=s), "orig": _src("https://acme.com/1", sketch=s),
                          "post": _src("https://reddit.com/2")})
    assert got["copy"].id == got["orig"].id == "origin:acme.com"
    assert got["post"].id == "origin:unknown"


def test_plain_files_and_statements_stay_their_own_root():
    assert assign_origins({"a": _src("a.md", "file", hash="1"), "b": _src("said so", "user")}) == {}
