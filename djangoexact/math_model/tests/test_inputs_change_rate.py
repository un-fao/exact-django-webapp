"""Roads and new irrigation: the one-off emission is spread by the units added each year, whatever the change rate."""

import pytest

from math_model.no_time_dependency_final.inputs import NewIrrigation, Roads

TIMES = {"implementation_time": 5, "capitalization_time": 15, "delay": 0}


def yearly(module):
    module.calculate_emissions()
    return module.emissions_total_yearly


def test_immediate_roads_emit_everything_in_year_one():
    values = yearly(Roads(**TIMES, rate_type="immediate", ef_ipcc=2000.0, units_end=10.0))
    assert values[0] == pytest.approx(20.0)
    assert sum(values) == pytest.approx(20.0)


def test_immediate_new_irrigation_emits_everything_in_year_one():
    values = yearly(NewIrrigation(**TIMES, rate_type="immediate", ef_ref=1000.0, units_start=4.0, units_end=10.0))
    assert values[0] == pytest.approx(6.0)
    assert sum(values) == pytest.approx(6.0)


@pytest.mark.parametrize("rate_type", ["linear", "exponential"])
def test_gradual_rates_spread_the_total_over_implementation(rate_type):
    values = yearly(NewIrrigation(**TIMES, rate_type=rate_type, ef_ref=1000.0, units_start=4.0, units_end=10.0))
    assert sum(values) == pytest.approx(6.0)
    assert all(v > 0 for v in values[:5]) and all(v == pytest.approx(0) for v in values[5:])
