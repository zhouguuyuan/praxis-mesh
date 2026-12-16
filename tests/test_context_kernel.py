import random

import pytest

from praxismesh import context, vectors


def test_rank_equivalence(monkeypatch):
    kernel = pytest.importorskip("praxismesh_context_kernel")
    assert context._fuse is kernel.fuse
    rng = random.Random(42)
    cases = [[], [[]], [["b", "b", "a"], ["a", "b"]], [["中"], ["a"], ["€"]], [["\ud800"]]]
    cases.extend([[rng.choices("a中文😀cb", k=n) for _ in range(3)] for n in (1, 10, 200)])
    for channels in cases:
        for k in (1, 60, 2**64):
            monkeypatch.setattr(context, "_fuse", None)
            expected = context.reciprocal_rank_fusion(channels, k)
            monkeypatch.setattr(context, "_fuse", kernel.fuse)
            assert context.reciprocal_rank_fusion(channels, k) == expected
    with pytest.raises(ValueError, match="positive"):
        context.reciprocal_rank_fusion([], 0)


def test_vectors_equivalence():
    kernel = pytest.importorskip("praxismesh_context_kernel")
    assert vectors._vectors is kernel.vectors

    def result(fn, rows):
        try:
            return fn(rows, 1, 2)
        except (ValueError, OverflowError) as exc:
            return type(exc), str(exc)

    for rows in (None, [], [None], [(1, 2)], [[1]], [[0, -0.0]], [[True, 1]], [["1", 1]],
                 [[float("nan"), 1]], [[1, float("inf")]], [[10**500, 1]], [[-1, 0.1]], [[0, 1e-300]]):
        assert result(vectors._vectors, rows) == result(vectors._python_vectors, rows)
