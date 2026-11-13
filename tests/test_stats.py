import math

import pytest

from jaeger_eval import stats


def test_wilson_matches_newcombe_1998_example():
    lo, hi = stats.wilson(81, 263)
    assert (round(lo, 4), round(hi, 4)) == (0.2553, 0.3662)


def test_wilson_edges():
    assert stats.wilson(0, 10)[0] == 0.0
    assert stats.wilson(10, 10)[1] == 1.0
    assert all(math.isnan(x) for x in stats.wilson(0, 0))


def test_newcombe_difference_matches_published_example():
    # Newcombe (1998), example (a): 56/70 vs 48/80, method 10 gives 0.0524 to 0.3339.
    d, lo, hi = stats.newcombe_diff(48, 80, 56, 70)
    assert round(d, 4) == 0.2
    assert (round(lo, 4), round(hi, 4)) == (0.0524, 0.3339)


@pytest.mark.parametrize("table,p", [
    ((3, 1, 1, 3), 0.4857),   # R: fisher.test(matrix(c(3,1,1,3), 2))
    ((3, 0, 0, 3), 0.1),
    ((5, 0, 0, 5), 0.0079),
    ((2, 2, 2, 2), 1.0),
])
def test_fisher_exact_two_sided(table, p):
    assert stats.fisher_exact(*table) == pytest.approx(p, abs=5e-5)


def test_mann_whitney_separated_samples():
    u, p = stats.mann_whitney([1, 2, 3], [4, 5, 6])
    assert u == 0
    # z = (4.5 - 0.5) / sqrt(5.25) under the normal approximation
    assert p == pytest.approx(0.0809, abs=1e-4)


def test_mann_whitney_identical_samples_is_not_significant():
    _, p = stats.mann_whitney([5, 5, 5], [5, 5, 5])
    assert p == 1.0


def test_km_median_with_censoring():
    assert stats.km_median([(1, True), (2, True), (3, True), (9, False)]) == 2
    assert stats.km_median([(9, False), (9, False), (4, True)]) is None
    assert stats.km_median([(3, True), (3, True), (3, True)]) == 3


def test_km_median_uses_censoring_times():
    # Runs censored at steps 1 and 2 leave the risk set before the event at 5,
    # so S(5) = 0 and the median is 5; censoring after 5 gives S(5) = 2/3.
    assert stats.km_median([(5, True), (1, False), (2, False)]) == 5
    assert stats.km_median([(5, True), (8, False), (9, False)]) is None


def test_bootstrap_is_deterministic_and_degenerate_on_constants():
    xs = [7.0] * 20
    assert stats.bootstrap_ci(xs) == (7.0, 7.0)
    ys = [1.0, 2.0, 3.0, 10.0]
    assert stats.bootstrap_ci(ys, seed=1) == stats.bootstrap_ci(ys, seed=1)
    lo, hi = stats.bootstrap_diff_ci([1, 1, 1], [3, 3, 3])
    assert (lo, hi) == (2, 2)
