from plumbline.sources import SKETCH_BINS, _article, text_sketch


def _same(a, b):
    pairs = [(a[i:i + 4], b[i:i + 4]) for i in range(0, len(a), 4)]
    used = [p for p in pairs if p != ("----", "----")]
    return sum(x == y for x, y in used) / len(used)


def test_sketch_measures_shared_text():
    words = [f"w{i}" for i in range(400)]
    base = text_sketch(" ".join(words))
    assert len(base) == 4 * SKETCH_BINS
    assert _same(base, text_sketch(" ".join(words).upper())) == 1
    assert _same(base, text_sketch(" ".join(words + [f"x{i}" for i in range(200)]))) > 0.4
    assert _same(base, text_sketch(" ".join(f"y{i}" for i in range(400)))) < 0.1


def test_short_text_has_no_sketch():
    assert text_sketch("too short to compare") is None


def test_page_furniture_is_left_out():
    got = _article("<HEAD>t</HEAD><nav class=x>menu</nav><p>story</p><svg><footer>legal</footer> end")
    assert "story" in got and "end" in got
    assert not any(w in got for w in ("menu", "legal", ">t<"))
