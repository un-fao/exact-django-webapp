import numpy as np
import pytest

from math_model.no_time_dependency_final.general_functions import calculate_logging_effect, calculate_rotation_effect

YEARS = 20


def growing_forest():
    delta = np.full((1, YEARS), 10.0)
    return np.cumsum(delta, axis=1), delta


@pytest.mark.parametrize("start_year,expected", [(0, [0, 8, 16]), (3, [3, 11, 19]), (4, [4, 12]), (20, []), (21, [])])
def test_logging_reaches_the_last_recurrence_in_the_horizon(start_year, expected):
    agb, delta = growing_forest()
    _, impact, _, _ = calculate_logging_effect(agb, delta, 1000.0, 8, start_year, 0.25)
    assert np.nonzero(impact.sum(axis=0))[0].tolist() == expected


def test_rotation_reaches_the_last_recurrence_in_the_horizon():
    agb, delta = growing_forest()
    _, rotation, _, _ = calculate_rotation_effect(agb, delta, 1000.0, 8, 0)
    assert np.nonzero(rotation.sum(axis=0))[0].tolist() == [0, 8, 16]
