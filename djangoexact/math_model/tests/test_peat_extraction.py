"""Off-site CO2 of extracted peat: volume x volume-based carbon fraction (IPCC 2006 Vol. 4 Table 7.5) x 44/12."""

import pytest

from math_model.no_time_dependency_final.ghg_emissions_classes import ActivityTypes
from math_model.no_time_dependency_final.inlands import PeatExtraction

# Tropical row of Table 7.5: 0.26 t C/m3 air-dry peat (volume), 0.34 t C/t air-dry peat (weight).
C_VOLUME, C_WEIGHT = 0.26, 0.34


def peat(mass_tonnes_tier_2=None):
    module = PeatExtraction(
        implementation_time=1,
        capitalization_time=0,
        rate_type="immediate",
        delay=0,
        hectares_start=0,
        hectares_end=25.0,
        percentage_ditches_start=0,
        percentage_ditches_end=0,
        **{f"ef_{gas}_{site}_{kind}": (0.0 if kind == "ref" else None) for gas, site in (("co2", "onsite"), ("ch4", "onsite"), ("n2o", "onsite"), ("doc", "offsite"), ("ch4", "offsite")) for kind in ("ref", "tier_2")},
        methane_constant=27.0,
        nitrous_constant=273.0,
        weight_peat=C_WEIGHT,
        mass_tonnes_tier_2=mass_tonnes_tier_2,
        conversion_factor_volume=C_VOLUME,
        c_fraction_ref=1,
        extraction_height_start=0,
        extraction_height_end=10.0,
    )
    module.calculate_emissions()
    return module


def offsite(module):
    (line,) = [s for s in module.result.yearly_emissions_by_sector_by_gas if s.activity == ActivityTypes.OFFSITE_PEAT]
    return line.emissions[-1].value


def test_volume_carbon_fraction_only():
    # 25 ha x 10 cm/yr = 25,000 m3 of peat a year.
    module = peat()
    assert offsite(module) == pytest.approx(25_000 * C_VOLUME * 44 / 12)
    assert module.peat_density_tier_2_default == C_VOLUME


def test_tier_2_carbon_content_replaces_the_default():
    assert offsite(peat(mass_tonnes_tier_2=0.1)) == pytest.approx(25_000 * 0.1 * 44 / 12)
