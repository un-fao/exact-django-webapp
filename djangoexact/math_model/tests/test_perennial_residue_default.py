"""The perennial residue default comes from the AGB growth rate, never from the user's Tier 2 residue value."""

import pytest

from math_model.no_time_dependency_final.ghg_emissions_classes import ActivityTypes, GasTypes
from math_model.tests.test_hwp_inflows import perennial

# perennial() uses agb_rate_default=2.0 (tC/ha/yr): half of it as dry matter.
EXPECTED_DEFAULT = 2.0 * 0.5 / 0.47


@pytest.mark.parametrize("t_biomass_tier_2", [None, 9.0])
def test_residue_default_ignores_tier_2_residue(t_biomass_tier_2):
    module = perennial(agb_start=10.0, agb_end=10.0, bgb_end=5.0, t_biomass_tier_2=t_biomass_tier_2)
    assert module.residue_availability_tier_2_default == pytest.approx(EXPECTED_DEFAULT)


def test_residue_default_follows_tier_2_growth_rate():
    module = perennial(agb_start=10.0, agb_end=10.0, bgb_end=5.0, agb_rate_tier_2=4.0)
    assert module.residue_availability_tier_2_default == pytest.approx(4.0 * 0.5 / 0.47)


def test_start_year_burning_is_the_yearly_average_on_the_start_hectares():
    """10 ha burnt every 2 years: 9 t/ha x EF x combustion factor 0.5 / 2 years x GWP / 1000."""
    module = perennial(agb_start=10.0, agb_end=10.0, bgb_end=5.0, t_biomass_tier_2=9.0, residue_burnt=True, fire_periodicity_tier_2=2.0)
    rows = {row.gas_type: row.value for row in module.inventory.emissions_by_sector_by_gas if row.activity == ActivityTypes.RESIDUE_BURNING}
    assert rows == {
        GasTypes.N2O: pytest.approx(9 * 0.07 * 0.5 / 2 * 273 / 1000 * 10),
        GasTypes.CH4: pytest.approx(9 * 2.7 * 0.5 / 2 * 27 / 1000 * 10),
    }
