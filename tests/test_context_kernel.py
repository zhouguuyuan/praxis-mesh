import math
import random

import pytest

from _praxismesh_context_kernel import fuse, vectors as native_vectors
from praxismesh import context, vectors


def _reference_fuse(channels, k):
    scores = {}
    for channel in channels:
        seen = set()
        for rank, item in enumerate(channel, 1):
            if item in seen:
                continue
            seen.add(item)
            scores[item] = scores.get(item, 0) + 1 / (k + rank)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


def _reference_vectors(value, count, dimension):
    if not isinstance(value, list) or len(value) != count:
        raise ValueError("Embedding result count differs from input")
    output = []
    for row in value:
        if not isinstance(row, list) or len(row) != dimension:
            raise ValueError("Embedding dimensions mismatched")
        if any(isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item) for item in row):
            raise ValueError("Embedding values must be finite numbers")
        if not any(row):
            raise ValueError("Zero vectors cannot support cosine retrieval")
        output.append([float(item) for item in row])
    return output


def test_rank_equivalence():
    assert context._fuse is fuse
    rng = random.Random(42)
    cases = [[], [[]], [["b", "b", "a"], ["a", "b"]], [["中"], ["a"], ["€"]], [["\ud800", "\ud801"], ["\ud801", "\ud800"]]]
    cases.extend([[rng.choices("a中文😀cb", k=n) for _ in range(3)] for n in (1, 10, 200)])
    for channels in cases:
        for k in (1, 60, 2**53, 2**64, 10**500):
            assert context.reciprocal_rank_fusion(channels, k) == _reference_fuse(channels, k)
    with pytest.raises(ValueError, match="positive"):
        context.reciprocal_rank_fusion([], 0)


def test_vectors_equivalence():
    assert vectors._vectors is native_vectors

    def result(fn, rows):
        try:
            return fn(rows, 1, 2)
        except (ValueError, OverflowError) as exc:
            return type(exc), str(exc)

    for rows in (None, [], [None], [(1, 2)], [[1]], [[0, -0.0]], [[True, 1]], [["1", 1]],
                 [[float("nan"), 1]], [[1, float("inf")]], [[10**500, 1]], [[-1, 0.1]], [[0, 1e-300]]):
        assert result(native_vectors, rows) == result(_reference_vectors, rows)
