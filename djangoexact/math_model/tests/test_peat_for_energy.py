"""Peat burned for energy books no off-site CO2 under peat extraction (it belongs to the Energy sector)."""

from math_model.no_time_dependency_final.ghg_emissions_classes import ActivityTypes
from math_model.no_time_dependency_final.inlands import PeatExtraction


def offsite(**flags):
    module = PeatExtraction(
        implementation_time=1,
        capitalization_time=1,
        rate_type="linear",
        delay=0,
        hectares_start=25.0,
        hectares_end=25.0,
        percentage_ditches_start=0,
        percentage_ditches_end=0,
        **{f"ef_{gas}_{site}_{kind}": (0.0 if kind == "ref" else None) for gas, site in (("co2", "onsite"), ("ch4", "onsite"), ("n2o", "onsite"), ("doc", "offsite"), ("ch4", "offsite")) for kind in ("ref", "tier_2")},
        methane_constant=27.0,
        nitrous_constant=273.0,
        weight_peat=1.0,
        mass_tonnes_tier_2=None,
        conversion_factor_volume=0.26,
        c_fraction_ref=1,
        extraction_height_start=10.0,
        extraction_height_end=10.0,
        **flags,
    )
    module.calculate_emissions()
    (line,) = [s for s in module.result.yearly_emissions_by_sector_by_gas if s.activity == ActivityTypes.OFFSITE_PEAT]
    return [e.value for e in line.emissions]


def test_horticultural_peat_emits_off_site():
    assert all(value > 0 for value in offsite())


def test_peat_for_energy_emits_nothing_off_site():
    assert offsite(peat_for_energy_start=True, peat_for_energy_end=True) == [0, 0]


def test_switching_to_energy_phases_the_off_site_co2_out():
    both = offsite()
    switched = offsite(peat_for_energy_end=True)
    assert switched[-1] == 0
    assert 0 < switched[0] < both[0]
