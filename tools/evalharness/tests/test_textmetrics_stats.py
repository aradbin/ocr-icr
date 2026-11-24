import math

import pytest
from hypothesis import given
from hypothesis import strategies as st

from evalharness.stats import binomial_cdf, clopper_pearson, percentile
from evalharness.textmetrics import char_errors, edit_distance, graphemes, word_errors


def test_bangla_conjuncts_count_as_one_character() -> None:
    assert graphemes("ক্ষমা") == ["ক্ষ", "মা"]
    assert graphemes("স্ত্রী") == ["স্ত্রী"]
    assert len(graphemes("রহিম")) == 3
    assert char_errors("রহিম", "রহিম") == (0, 3)
    assert char_errors("রহিম", "রহম") == (1, 3)  # one vowel sign missing = one character error


@given(st.text(max_size=20))
def test_ascii_fast_path_matches_full_segmentation(text: str) -> None:
    import unicodedata

    from uniseg.graphemecluster import grapheme_clusters

    assert graphemes(text) == list(grapheme_clusters(unicodedata.normalize("NFC", text)))


def test_cer_and_wer() -> None:
    assert char_errors("01712345678", "01712345679") == (1, 11)
    assert char_errors("ABC", "") == (3, 3)
    assert word_errors("MD RAHIM UDDIN", "MD RAHIM UDIN") == (1, 3)
    assert char_errors("é", "é") == (0, 1)  # NFC-equivalent spellings


@given(st.text(max_size=12), st.text(max_size=12))
def test_edit_distance_properties(a: str, b: str) -> None:
    d = edit_distance(a, b)
    assert d == edit_distance(b, a)
    assert abs(len(a) - len(b)) <= d <= max(len(a), len(b))
    assert (d == 0) == (a == b)


def test_clopper_pearson_known_values() -> None:
    low, high = clopper_pearson(5, 10)
    assert low == pytest.approx(0.1871, abs=1e-4)
    assert high == pytest.approx(0.8129, abs=1e-4)
    # zero errors in 600: upper bound on the error rate is 1 - 0.025^(1/600)
    low, high = clopper_pearson(600, 600)
    assert low == pytest.approx(0.025 ** (1 / 600), abs=1e-6)
    assert high == 1.0
    assert clopper_pearson(0, 0) == (0.0, 1.0)
    with pytest.raises(ValueError, match="0 <= k <= n"):
        clopper_pearson(5, 3)


@given(st.integers(min_value=0, max_value=200), st.integers(min_value=1, max_value=200))
def test_interval_contains_estimate(k: int, n: int) -> None:
    k = min(k, n)
    low, high = clopper_pearson(k, n)
    assert 0 <= low <= k / n <= high <= 1


def test_binomial_cdf_matches_direct_sum() -> None:
    n, p = 30, 0.3
    for k in (0, 5, 15, 25, 30):
        direct = sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k + 1))
        assert binomial_cdf(k, n, p) == pytest.approx(direct, abs=1e-12)


def test_percentile() -> None:
    assert percentile([1, 2, 3, 4], 50) == 2.5
    assert percentile([5], 95) == 5
    assert percentile([0, 10], 95) == pytest.approx(9.5)
    with pytest.raises(ValueError, match="no values"):
        percentile([], 50)
