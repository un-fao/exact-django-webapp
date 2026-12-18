import pytest

from math_model.no_time_dependency_final.ghg_emissions_classes import ActivityTypes
from math_model.tests.test_forest_rotation import afforestation_with_rotation

# A 20-year horizon: harvests may fall in any year from 0 to 19. The forest is planted in year 0, so a harvest in
# year 0 has no biomass to remove and books nothing.
TWENTY_YEARS = dict(implementation_time=1, capitalization_time=19)
NO_ROTATION = dict(rotation_recurrence=None)


def harvest_years(activity, **overrides):
    forest = afforestation_with_rotation(**TWENTY_YEARS, **overrides)
    line = next(s for s in forest.result.yearly_emissions_by_sector_by_gas if s.activity == activity)
    return [year for year, e in enumerate(line.emissions) if e.value != 0]


def logging_years(recurrence, start_year):
    return harvest_years(
        ActivityTypes.HWP_LOGGING_AGB, **NO_ROTATION, logging_recurrence=recurrence, logging_year_of_start=start_year, logging_percentage=0.3
    )


@pytest.mark.parametrize(
    "recurrence,start_year,expected",
    [
        (8, 0, [8, 16]),  # 20 is not a multiple of 8: the last harvest, year 16, used to be dropped
        (6, 3, [3, 9, 15]),
        (5, 0, [5, 10, 15]),
        (8, 19, [19]),
    ],
)
def test_logging_harvests_every_recurrence_up_to_the_last_year(recurrence, start_year, expected):
    assert logging_years(recurrence, start_year) == expected


def test_logging_starting_after_the_horizon_harvests_nothing():
    assert logging_years(8, 20) == []


def test_disturbance_strikes_every_recurrence_up_to_the_last_year():
    years = harvest_years(
        ActivityTypes.DISTURBANCE_AGB,
        **NO_ROTATION,
        disturbance_recurrence=[8],
        disturbance_percentage=[0.3],
        disturbance_year_of_start=[0],
        disturbance_percentage_fire=[0],
    )
    assert years == [8, 16]


@pytest.mark.parametrize("start_year", [0, 3])
def test_rotation_harvests_up_to_the_last_year_whatever_the_start_year(start_year):
    years = harvest_years(ActivityTypes.HWP_ROTATION_AGB, rotation_recurrence=6, rotation_start_year=start_year)
    assert years == [6, 12, 18]
