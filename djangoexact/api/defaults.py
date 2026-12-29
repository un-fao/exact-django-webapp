"""
Default values management for EX-ACT modules.

This module provides classes to handle default value retrieval for all EX-ACT modules.
It implements a Factory pattern through the DefaultsFactory class, which creates appropriate
Defaults objects for different module types.

Key components:
- Defaults: Base class for all default value providers
- DefaultsFactory: Factory class to create appropriate Defaults objects
- Module-specific defaults classes (e.g., GrasslandDefaults, AnnualCroplandDefaults)

Each module-specific defaults class:
1. Inherits from Defaults base class
2. Initializes default values as a SimpleNamespace
3. Implements get_defaults() to populate values from calculators

The pattern enables consistent default value retrieval across the application
while allowing module-specific logic for each module type.

Usage:
    defaults = DefaultsFactory.get_defaults(module_instance)
    # Use defaults.attribute_name to access specific default values
"""

from dataclasses import dataclass
from types import SimpleNamespace
import sys
import api.calculators as calcs
import api.models as api
from api.services import reservoirs
from api.services.solid_waste import module_defaults
from api.services.forest_stock_difference import stock_difference_defaults
from math_model.no_time_dependency_final.hwp_decay import DEFAULT_HALF_LIVES


# TODO: I don't like the way this is implemented. It's too verbose. Review and refactor when time allows it.


def _with_ranges(values, sources):
    """Add published bounds beside defaults copied directly from IPCC rows."""
    for names, source, field in sources:
        if source is None:
            for name in names:
                setattr(values, f"{name}_min", None)
                setattr(values, f"{name}_max", None)
            continue
        if not hasattr(source, f"{field}_min") or not hasattr(source, f"{field}_max"):
            continue
        lower = getattr(source, f"{field}_min")
        upper = getattr(source, f"{field}_max")
        for name in names:
            # A default may have been replaced by a project or activity value.
            matches_source = getattr(values, name) == getattr(source, field)
            setattr(values, f"{name}_min", lower if matches_source else None)
            setattr(values, f"{name}_max", upper if matches_source else None)
    return values


def _found(row):
    """Return the IPCC row, or None when the lookup missed.

    On a miss the calculator keeps the unsaved placeholder it was initialised with
    (pk None, value 0) so a tier-2 input can stand in. Reporting that 0 as the
    default would claim IPCC publishes 0 when it publishes nothing.
    """
    return row if row is not None and row.pk is not None else None


def _found_value(row):
    row = _found(row)
    return row.value if row is not None else None


def _get_defaults_class(class_name: str):
    """Look up a Defaults subclass by name within this module, returning None if not found.

    Keeps lookup restricted to classes defined in this module so callers cannot
    resolve arbitrary identifiers (e.g. builtins) through the factory.
    """
    candidate = getattr(sys.modules[__name__], class_name, None)
    if isinstance(candidate, type) and candidate is not Defaults and issubclass(candidate, Defaults):
        return candidate
    return None


class Defaults:
    def __init__(self, input: api.Module):
        self.input = input
        self.values = SimpleNamespace()
        self.activity = input.parent.activity if getattr(input, "parent", None) else input.activity
        self.climate: api.Climate = self.activity.climate_t2 if self.activity.climate_t2 else self.activity.project.climate
        self.moisture: api.Moisture = self.activity.moisture_t2 if self.activity.moisture_t2 else self.activity.project.moisture
        self.soil_type: api.SoilType = self.activity.project.soil_type

        self.module_start = self.module_w = self.module_wo = self.input
        luc = getattr(self.input, "land_use_change", None)
        if luc:
            self.module_start, self.module_w, self.module_wo = calcs.get_luc_modules(luc)

    def get_defaults(self, calculate=False) -> dict:
        """
        Gets the default tier2 values for a given module.
        """
        raise NotImplementedError(f"get_defaults() method must be implemented for {self.__class__.__name__}.")


class DefaultsFactory:
    """
    Factory class to create a Defaults object for a given module.
    """

    @staticmethod
    def get_defaults(input: api.Module, calculate=False) -> Defaults:
        """
        Creates a Defaults object for a given module.
        """

        module_type = type(input).__name__
        DefaultClass: Defaults = _get_defaults_class(f"{module_type}Defaults")

        if DefaultClass is not None:
            if not input.is_ready():
                values = DefaultClass(input).values
                for name, value in list(vars(values).items()):
                    if name.endswith("_default") and (value is None or isinstance(value, (int, float))):
                        setattr(values, f"{name}_min", None)
                        setattr(values, f"{name}_max", None)
                return values

            return DefaultClass(input).get_defaults(calculate=calculate)
        else:
            raise NotImplementedError(f"Defaults for {module_type} have not been implemented.")


class GrasslandDefaults(Defaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            soc_t2_start_default=0,
            soc_t2_w_default=0,
            soc_t2_wo_default=0,
            agb_t2_start_default=0,
            agb_t2_w_default=0,
            agb_t2_wo_default=0,
            bgb_t2_start_default=0,
            bgb_t2_w_default=0,
            bgb_t2_wo_default=0,
            combustion_factor_t2_start_default=0,
            combustion_factor_t2_w_default=0,
            combustion_factor_t2_wo_default=0,
            flu_t2_start_default=0,
            flu_t2_w_default=0,
            flu_t2_wo_default=0,
            fi_t2_start_default=0,
            fi_t2_w_default=0,
            fi_t2_wo_default=0,
            fmg_t2_start_default=0,
            fmg_t2_w_default=0,
            fmg_t2_wo_default=0,
        )

    def get_defaults(self, calculate=False) -> dict:
        """
        Gets the default tier2 values for a Grassland module.
        """
        self.input: api.Grassland

        defaults = calcs.GrasslandCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        if self.input.land_use_change:
            if self.module_w.__class__.__name__ == "Grassland":
                biomass_ef_start = defaults.biomass_ef_start_w
            elif self.module_wo.__class__.__name__ == "Grassland":
                biomass_ef_start = defaults.biomass_ef_start_wo
            else:
                biomass_ef_start = SimpleNamespace(value=0)
        else:
            biomass_ef_start = defaults.biomass_ef_start_w or defaults.biomass_ef_start_wo

        biomass = defaults.biomass
        bgb_default = biomass.total_biomass_t_c_ha - biomass.agb_t_c_ha if getattr(biomass, "agb_t_c_ha", None) is not None else None

        return _with_ranges(SimpleNamespace(
            soc_t2_start_default=self.input.activity.soc or defaults.soc_start.value,
            soc_t2_w_default=self.input.activity.soc or defaults.soc_w.value,
            soc_t2_wo_default=self.input.activity.soc or defaults.soc_wo.value,
            biomass_t2_start_default=biomass_ef_start.value,
            biomass_t2_w_default=defaults.biomass_ef_w.value,
            biomass_t2_wo_default=defaults.biomass_ef_wo.value,
            combustion_factor_t2_start_default=defaults.cf.value,
            combustion_factor_t2_w_default=defaults.cf.value,
            combustion_factor_t2_wo_default=defaults.cf.value,
            agb_t2_start_default=defaults.biomass.agb_t_c_ha,
            agb_t2_w_default=defaults.biomass.agb_t_c_ha,
            agb_t2_wo_default=defaults.biomass.agb_t_c_ha,
            bgb_t2_start_default=bgb_default,
            bgb_t2_w_default=bgb_default,
            bgb_t2_wo_default=bgb_default,
            flu_t2_start_default=defaults.flu_start.value,
            flu_t2_w_default=defaults.flu_w.value,
            flu_t2_wo_default=defaults.flu_wo.value,
            fi_t2_start_default=defaults.fi_start.value,
            fi_t2_w_default=defaults.fi_w.value,
            fi_t2_wo_default=defaults.fi_wo.value,
            fmg_t2_start_default=defaults.fmg_start.value,
            fmg_t2_w_default=defaults.fmg_w.value,
            fmg_t2_wo_default=defaults.fmg_wo.value,
        ), [
            *(((f"soc_t2_{scenario}_default",), getattr(defaults, f"soc_{scenario}") if not self.input.activity.soc else None, "value") for scenario in ("start", "w", "wo")),
            (('biomass_t2_start_default',), biomass_ef_start, 'value'),
            (('biomass_t2_w_default',), defaults.biomass_ef_w, 'value'),
            (('biomass_t2_wo_default',), defaults.biomass_ef_wo, 'value'),
            (('combustion_factor_t2_start_default', 'combustion_factor_t2_w_default', 'combustion_factor_t2_wo_default'), defaults.cf, 'value'),
            (('flu_t2_start_default',), defaults.flu_start, 'value'),
            (('flu_t2_w_default',), defaults.flu_w, 'value'),
            (('flu_t2_wo_default',), defaults.flu_wo, 'value'),
            (('fi_t2_start_default',), defaults.fi_start, 'value'),
            (('fi_t2_w_default',), defaults.fi_w, 'value'),
            (('fi_t2_wo_default',), defaults.fi_wo, 'value'),
            (('fmg_t2_start_default',), defaults.fmg_start, 'value'),
            (('fmg_t2_w_default',), defaults.fmg_w, 'value'),
            (('fmg_t2_wo_default',), defaults.fmg_wo, 'value'),
        ])


class AnnualCroplandDefaults(Defaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            soc_t2_start_default=0,
            soc_t2_w_default=0,
            soc_t2_wo_default=0,
            fi_t2_start_default=0,
            fi_t2_w_default=0,
            fi_t2_wo_default=0,
            fmg_t2_start_default=0,
            fmg_t2_w_default=0,
            fmg_t2_wo_default=0,
            flu_t2_start_default=0,
            flu_t2_w_default=0,
            flu_t2_wo_default=0,
            biomass_t2_start_default=0,
            biomass_t2_w_default=0,
            biomass_t2_wo_default=0,
            residue_availability_t2_start_default=0,
            residue_availability_t2_w_default=0,
            residue_availability_t2_wo_default=0,
            minor_biomass_t2_start_default=0,
            minor_biomass_t2_w_default=0,
            minor_biomass_t2_wo_default=0,
            minor_residue_availability_t2_start_default=0,
            minor_residue_availability_t2_w_default=0,
            minor_residue_availability_t2_wo_default=0,
            yield_t2_start_default=0,
            yield_t2_w_default=0,
            yield_t2_wo_default=0,
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.AnnualCropland

        defaults = calcs.AnnualCropCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        if self.input.land_use_change:
            if self.module_w.__class__.__name__ == "AnnualCropland":
                biomass_ef_start = defaults.biomass_ef_start_w
            elif self.module_wo.__class__.__name__ == "AnnualCropland":
                biomass_ef_start = defaults.biomass_ef_start_wo
            else:
                biomass_ef_start = SimpleNamespace(value=0)
        else:
            biomass_ef_start = defaults.biomass_ef_start_w or defaults.biomass_ef_start_wo

        return _with_ranges(SimpleNamespace(
            soc_t2_start_default=self.input.activity.soc or defaults.soc_start.value,
            soc_t2_w_default=self.input.activity.soc or defaults.soc_w.value,
            soc_t2_wo_default=self.input.activity.soc or defaults.soc_wo.value,
            fi_t2_start_default=defaults.fi_start.value,
            fi_t2_w_default=defaults.fi_w.value,
            fi_t2_wo_default=defaults.fi_wo.value,
            fmg_t2_start_default=defaults.fmg_start.value,
            fmg_t2_w_default=defaults.fmg_w.value,
            fmg_t2_wo_default=defaults.fmg_wo.value,
            flu_t2_start_default=defaults.flu_start.value,
            flu_t2_w_default=defaults.flu_w.value,
            flu_t2_wo_default=defaults.flu_wo.value,
            biomass_t2_start_default=biomass_ef_start.value,
            biomass_t2_w_default=defaults.biomass_ef_w.value,
            biomass_t2_wo_default=defaults.biomass_ef_wo.value,
            residue_availability_t2_start_default=defaults.residue_availability_t2_start.value,
            residue_availability_t2_w_default=defaults.residue_availability_t2_w.value,
            residue_availability_t2_wo_default=defaults.residue_availability_t2_wo.value,
            minor_residue_availability_t2_start_default=defaults.minor_residue_availability_t2_start.value,
            minor_residue_availability_t2_w_default=defaults.minor_residue_availability_t2_w.value,
            minor_residue_availability_t2_wo_default=defaults.minor_residue_availability_t2_wo.value,
            minor_biomass_t2_start_default=defaults.minor_biomass_start.value,
            minor_biomass_t2_w_default=defaults.minor_biomass_w.value,
            minor_biomass_t2_wo_default=defaults.minor_biomass_wo.value,
            yield_t2_start_default=defaults.crop_yield_start.average,
            yield_t2_w_default=defaults.crop_yield_w.average,
            yield_t2_wo_default=defaults.crop_yield_wo.average,
        ), [
            *(((f"soc_t2_{scenario}_default",), getattr(defaults, f"soc_{scenario}") if not self.input.activity.soc else None, "value") for scenario in ("start", "w", "wo")),
            (('biomass_t2_start_default',), biomass_ef_start, 'value'),
            (('fi_t2_start_default',), defaults.fi_start, 'value'),
            (('fi_t2_w_default',), defaults.fi_w, 'value'),
            (('fi_t2_wo_default',), defaults.fi_wo, 'value'),
            (('fmg_t2_start_default',), defaults.fmg_start, 'value'),
            (('fmg_t2_w_default',), defaults.fmg_w, 'value'),
            (('fmg_t2_wo_default',), defaults.fmg_wo, 'value'),
            (('flu_t2_start_default',), defaults.flu_start, 'value'),
            (('flu_t2_w_default',), defaults.flu_w, 'value'),
            (('flu_t2_wo_default',), defaults.flu_wo, 'value'),
            (('biomass_t2_w_default',), defaults.biomass_ef_w, 'value'),
            (('biomass_t2_wo_default',), defaults.biomass_ef_wo, 'value'),
            (('residue_availability_t2_start_default',), defaults.residue_availability_t2_start, 'value'),
            (('residue_availability_t2_w_default',), defaults.residue_availability_t2_w, 'value'),
            (('residue_availability_t2_wo_default',), defaults.residue_availability_t2_wo, 'value'),
            (('minor_residue_availability_t2_start_default',), defaults.minor_residue_availability_t2_start, 'value'),
            (('minor_residue_availability_t2_w_default',), defaults.minor_residue_availability_t2_w, 'value'),
            (('minor_residue_availability_t2_wo_default',), defaults.minor_residue_availability_t2_wo, 'value'),
            (('minor_biomass_t2_start_default',), defaults.minor_biomass_start, 'value'),
            (('minor_biomass_t2_w_default',), defaults.minor_biomass_w, 'value'),
            (('minor_biomass_t2_wo_default',), defaults.minor_biomass_wo, 'value'),
        ])


class PerennialCroplandDefaults(Defaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            soc_t2_start_default=0,
            soc_t2_w_default=0,
            soc_t2_wo_default=0,
            agb_t2_start_default=0,
            agb_t2_w_default=0,
            agb_t2_wo_default=0,
            agb_rate_t2_start_default=0,
            agb_rate_t2_w_default=0,
            agb_rate_t2_wo_default=0,
            agb_max_t2_start_default=0,
            agb_max_t2_w_default=0,
            agb_max_t2_wo_default=0,
            bgb_t2_start_default=0,
            bgb_t2_w_default=0,
            bgb_t2_wo_default=0,
            flu_t2_start_default=0,
            flu_t2_w_default=0,
            flu_t2_wo_default=0,
            fi_t2_start_default=0,
            fi_t2_w_default=0,
            fi_t2_wo_default=0,
            fmg_t2_start_default=0,
            fmg_t2_w_default=0,
            fmg_t2_wo_default=0,
            residue_burned_t2_start_default=0,
            residue_burned_t2_w_default=0,
            residue_burned_t2_wo_default=0,
            fire_periodicity_t2_start_default=0,
            fire_periodicity_t2_w_default=0,
            fire_periodicity_t2_wo_default=0,
            biomass_t2_start_default=0,
            biomass_t2_w_default=0,
            biomass_t2_wo_default=0,
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.PerennialCropland

        defaults = calcs.PerennialCropCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        # Scenarios the module doesn't run borrow a neighbour's max AGB, picked once so value and range agree.
        agb_max_w = defaults.agb_max_w_default if self.input.is_with() else defaults.agb_max_wo_default
        if self.input.is_start():
            agb_max_start = defaults.agb_max_start_default
        else:
            agb_max_start = defaults.agb_max_w_default if _found_value(defaults.agb_max_w_default) else defaults.agb_max_wo_default

        return _with_ranges(SimpleNamespace(
            soc_t2_start_default=self.input.activity.soc or defaults.soc_start.value,
            soc_t2_w_default=self.input.activity.soc or defaults.soc_w.value,
            soc_t2_wo_default=self.input.activity.soc or defaults.soc_wo.value,
            agb_t2_start_default=defaults.agb_start_default.value if self.input.is_start() else defaults.biomass_ef_start_w.value or defaults.biomass_ef_start_wo.value,
            agb_rate_t2_start_default=_found_value(defaults.agb_rate_start_default),
            agb_rate_t2_w_default=_found_value(defaults.agb_rate_w_default),
            agb_rate_t2_wo_default=_found_value(defaults.agb_rate_wo_default),
            agb_max_t2_start_default=_found_value(agb_max_start),
            agb_max_t2_w_default=_found_value(agb_max_w),
            agb_max_t2_wo_default=_found_value(defaults.agb_max_wo_default),
            bgb_t2_start_default=_found_value(defaults.bgb_start_default) if self.input.is_start() else 0,
            bgb_t2_w_default=_found_value(defaults.bgb_w_default) if self.input.is_with() else 0,
            bgb_t2_wo_default=_found_value(defaults.bgb_wo_default) if self.input.is_without() else 0,
            flu_t2_start_default=defaults.flu_start.value,
            flu_t2_w_default=defaults.flu_w.value,
            flu_t2_wo_default=defaults.flu_wo.value,
            fi_t2_start_default=defaults.fi_start.value,
            fi_t2_w_default=defaults.fi_w.value,
            fi_t2_wo_default=defaults.fi_wo.value,
            fmg_t2_start_default=defaults.fmg_start.value,
            fmg_t2_w_default=defaults.fmg_w.value,
            fmg_t2_wo_default=defaults.fmg_wo.value,
            fire_periodicity_t2_start_default=defaults.default_fire_periodicity.value,
            fire_periodicity_t2_w_default=defaults.default_fire_periodicity.value,
            fire_periodicity_t2_wo_default=defaults.default_fire_periodicity.value,
            biomass_t2_start_default=defaults.biomass_ef_start.value,
            biomass_t2_w_default=defaults.biomass_ef_w.value,
            biomass_t2_wo_default=defaults.biomass_ef_wo.value,
            residue_availability_t2_start_default=defaults.residue_availability_t2_start.value,
            residue_availability_t2_w_default=defaults.residue_availability_t2_w.value,
            residue_availability_t2_wo_default=defaults.residue_availability_t2_wo.value,
        ), [
            *(((f"soc_t2_{scenario}_default",), getattr(defaults, f"soc_{scenario}") if not self.input.activity.soc else None, "value") for scenario in ("start", "w", "wo")),
            (('agb_t2_start_default',), defaults.agb_start_default if self.input.is_start() else defaults.biomass_ef_start_w if defaults.biomass_ef_start_w.value else defaults.biomass_ef_start_wo, 'value'),
            (('agb_max_t2_start_default',), _found(agb_max_start), 'value'),
            (('agb_max_t2_w_default',), _found(agb_max_w), 'value'),
            (('agb_max_t2_wo_default',), _found(defaults.agb_max_wo_default), 'value'),
            (('bgb_t2_start_default',), _found(defaults.bgb_start_default) if self.input.is_start() else None, 'value'),
            (('bgb_t2_w_default',), _found(defaults.bgb_w_default) if self.input.is_with() else None, 'value'),
            (('bgb_t2_wo_default',), _found(defaults.bgb_wo_default) if self.input.is_without() else None, 'value'),
            (('agb_rate_t2_start_default',), _found(defaults.agb_rate_start_default), 'value'),
            (('agb_rate_t2_w_default',), _found(defaults.agb_rate_w_default), 'value'),
            (('agb_rate_t2_wo_default',), _found(defaults.agb_rate_wo_default), 'value'),
            (('flu_t2_start_default',), defaults.flu_start, 'value'),
            (('flu_t2_w_default',), defaults.flu_w, 'value'),
            (('flu_t2_wo_default',), defaults.flu_wo, 'value'),
            (('fi_t2_start_default',), defaults.fi_start, 'value'),
            (('fi_t2_w_default',), defaults.fi_w, 'value'),
            (('fi_t2_wo_default',), defaults.fi_wo, 'value'),
            (('fmg_t2_start_default',), defaults.fmg_start, 'value'),
            (('fmg_t2_w_default',), defaults.fmg_w, 'value'),
            (('fmg_t2_wo_default',), defaults.fmg_wo, 'value'),
            (('fire_periodicity_t2_start_default', 'fire_periodicity_t2_w_default', 'fire_periodicity_t2_wo_default'), defaults.default_fire_periodicity, 'value'),
            (('biomass_t2_start_default',), defaults.biomass_ef_start, 'value'),
            (('biomass_t2_w_default',), defaults.biomass_ef_w, 'value'),
            (('biomass_t2_wo_default',), defaults.biomass_ef_wo, 'value'),
            (('residue_availability_t2_start_default',), defaults.residue_availability_t2_start, 'value'),
            (('residue_availability_t2_w_default',), defaults.residue_availability_t2_w, 'value'),
            (('residue_availability_t2_wo_default',), defaults.residue_availability_t2_wo, 'value'),
        ])


class MinorSeasonPerennialCroplandDefaults(PerennialCroplandDefaults):
    pass


class FloodedRiceDefaults(Defaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            soc_t2_start_default=0,
            soc_t2_w_default=0,
            soc_t2_wo_default=0,
            flu_t2_start_default=0,
            flu_t2_w_default=0,
            flu_t2_wo_default=0,
            biomass_t2_start_default=0,
            biomass_t2_w_default=0,
            biomass_t2_wo_default=0,
            fmg_t2_start_default=0,
            fmg_t2_w_default=0,
            fmg_t2_wo_default=0,
            fi_t2_start_default=0,
            fi_t2_w_default=0,
            fi_t2_wo_default=0,
            efc_t2_start_default=0,
            efc_t2_w_default=0,
            efc_t2_wo_default=0,
            sfw_t2_start_default=0,
            sfw_t2_w_default=0,
            sfw_t2_wo_default=0,
            sfp_t2_start_default=0,
            sfp_t2_w_default=0,
            sfp_t2_wo_default=0,
            efi_t2_start_default=0,
            efi_t2_w_default=0,
            efi_t2_wo_default=0,
            sfo_t2_start_defaults=0,
            sfo_t2_w_defaults=0,
            sfo_t2_wo_defaults=0,
            rice_straw_t2_start_default=0,
            rice_straw_t2_w_default=0,
            rice_straw_t2_wo_default=0,
            crop_yield_t2_start_default=0,
            crop_yield_t2_w_default=0,
            crop_yield_t2_wo_default=0,
            cultivation_period_t2_start_default=0,
            cultivation_period_t2_w_default=0,
            cultivation_period_t2_wo_default=0,
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.FloodedRice

        defaults = calcs.FloodedRiceSeasonCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        if self.input.land_use_change:
            self.module_start, self.module_w, self.module_wo = calcs.get_luc_modules(self.input.land_use_change)
            if self.module_w.__class__.__name__ == "FloodedRice":
                biomass_ef_start = defaults.biomass_ef_start_w
            elif self.module_wo.__class__.__name__ == "FloodedRice":
                biomass_ef_start = defaults.biomass_ef_start_wo
            else:
                biomass_ef_start = SimpleNamespace(value=0)
        else:
            # NOTE: Ugly and maybe wrong, but maybe not.
            biomass_ef_start = defaults.biomass_ef_start_w or defaults.biomass_ef_start_wo

        return _with_ranges(SimpleNamespace(
            soc_t2_start_default=defaults.activity.soc or defaults.soc.value,
            soc_t2_w_default=defaults.activity.soc or defaults.soc.value,
            soc_t2_wo_default=defaults.activity.soc or defaults.soc.value,
            flu_t2_start_default=defaults.flu_start.value,
            flu_t2_w_default=defaults.flu_w.value,
            flu_t2_wo_default=defaults.flu_wo.value,
            # TODO: Biomass will be yield+rice_straw (to be included in the model)
            biomass_t2_start_default=biomass_ef_start.value,
            biomass_t2_w_default=defaults.biomass_ef_w.value,
            biomass_t2_wo_default=defaults.biomass_ef_wo.value,
            fmg_t2_start_default=defaults.fmg_start.value,
            fmg_t2_w_default=defaults.fmg_w.value,
            fmg_t2_wo_default=defaults.fmg_wo.value,
            fi_t2_start_default=defaults.fi_start.value,
            fi_t2_w_default=defaults.fi_w.value,
            fi_t2_wo_default=defaults.fi_wo.value,
            efc_t2_start_default=defaults.efc_default.value,
            efc_t2_w_default=defaults.efc_default.value,
            efc_t2_wo_default=defaults.efc_default.value,
            sfw_t2_start_default=defaults.sfw_start_default.value,
            sfw_t2_w_default=defaults.sfw_w_default.value,
            sfw_t2_wo_default=defaults.sfw_wo_default.value,
            sfp_t2_start_default=defaults.sfp_start_default.value,
            sfp_t2_w_default=defaults.sfp_w_default.value,
            sfp_t2_wo_default=defaults.sfp_wo_default.value,
            efi_t2_start_default=defaults.efi_start_default.value,
            efi_t2_w_default=defaults.efi_w_default.value,
            efi_t2_wo_default=defaults.efi_wo_default.value,
            sfo_t2_start_default=defaults.sfo_start_default.value,
            sfo_t2_w_default=defaults.sfo_w_default.value,
            sfo_t2_wo_default=defaults.sfo_wo_default.value,
            rice_straw_t2_start_default=defaults.straw_burned_start_default.value,
            rice_straw_t2_w_default=defaults.straw_burned_w_default.value,
            rice_straw_t2_wo_default=defaults.straw_burned_wo_default.value,
            crop_yield_t2_start_default=defaults.yield_default.value,
            crop_yield_t2_w_default=defaults.yield_default.value,
            crop_yield_t2_wo_default=defaults.yield_default.value,
            cultivation_period_t2_start_default=defaults.efc_default.cultivation_period,
            cultivation_period_t2_w_default=defaults.efc_default.cultivation_period,
            cultivation_period_t2_wo_default=defaults.efc_default.cultivation_period,
        ), [
            (("soc_t2_start_default", "soc_t2_w_default", "soc_t2_wo_default"), defaults.soc if not defaults.activity.soc else None, "value"),
            (('flu_t2_start_default',), defaults.flu_start, 'value'),
            (('flu_t2_w_default',), defaults.flu_w, 'value'),
            (('flu_t2_wo_default',), defaults.flu_wo, 'value'),
            (('biomass_t2_start_default',), biomass_ef_start, 'value'),
            (('biomass_t2_w_default',), defaults.biomass_ef_w, 'value'),
            (('biomass_t2_wo_default',), defaults.biomass_ef_wo, 'value'),
            (('fmg_t2_start_default',), defaults.fmg_start, 'value'),
            (('fmg_t2_w_default',), defaults.fmg_w, 'value'),
            (('fmg_t2_wo_default',), defaults.fmg_wo, 'value'),
            (('fi_t2_start_default',), defaults.fi_start, 'value'),
            (('fi_t2_w_default',), defaults.fi_w, 'value'),
            (('fi_t2_wo_default',), defaults.fi_wo, 'value'),
            (('efc_t2_start_default', 'efc_t2_w_default', 'efc_t2_wo_default'), defaults.efc_default, 'value'),
            (('sfw_t2_start_default',), defaults.sfw_start_default, 'value'),
            (('sfw_t2_w_default',), defaults.sfw_w_default, 'value'),
            (('sfw_t2_wo_default',), defaults.sfw_wo_default, 'value'),
            (('sfp_t2_start_default',), defaults.sfp_start_default, 'value'),
            (('sfp_t2_w_default',), defaults.sfp_w_default, 'value'),
            (('sfp_t2_wo_default',), defaults.sfp_wo_default, 'value'),
            (('efi_t2_start_default',), defaults.efi_start_default, 'value'),
            (('efi_t2_w_default',), defaults.efi_w_default, 'value'),
            (('efi_t2_wo_default',), defaults.efi_wo_default, 'value'),
            (('sfo_t2_start_default',), defaults.sfo_start_default, 'value'),
            (('sfo_t2_w_default',), defaults.sfo_w_default, 'value'),
            (('sfo_t2_wo_default',), defaults.sfo_wo_default, 'value'),
            (('rice_straw_t2_start_default',), defaults.straw_burned_start_default, 'value'),
            (('rice_straw_t2_w_default',), defaults.straw_burned_w_default, 'value'),
            (('rice_straw_t2_wo_default',), defaults.straw_burned_wo_default, 'value'),
            (('crop_yield_t2_start_default', 'crop_yield_t2_w_default', 'crop_yield_t2_wo_default'), defaults.yield_default, 'value'),
            (('cultivation_period_t2_start_default', 'cultivation_period_t2_w_default', 'cultivation_period_t2_wo_default'), defaults.efc_default, 'cultivation_period'),
        ])


class MinorSeasonFloodedRiceDefaults(FloodedRiceDefaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

    def get_defaults(self, calculate=False) -> dict:
        return super().get_defaults(calculate)


class LivestockDefaults(Defaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            enteric_fermentation_t2_start_default=0,
            enteric_fermentation_t2_w_default=0,
            enteric_fermentation_t2_wo_default=0,
            prp_percentage_t2_start_default=0,
            prp_percentage_t2_w_default=0,
            prp_percentage_t2_wo_default=0,
            prp_ch4_t2_start_default=0,
            prp_ch4_t2_w_default=0,
            prp_ch4_t2_wo_default=0,
            prp_n2o_t2_start_default=0,
            prp_n2o_t2_w_default=0,
            prp_n2o_t2_wo_default=0,
            emission_factor_ch4_t2_start_default=0,
            emission_factor_ch4_t2_w_default=0,
            emission_factor_ch4_t2_wo_default=0,
            emission_factor_n2o_t2_start_default=0,
            emission_factor_n2o_t2_w_default=0,
            emission_factor_n2o_t2_wo_default=0,
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.Livestock

        defaults = calcs.LivestockCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        return _with_ranges(SimpleNamespace(
            enteric_fermentation_t2_start_default=defaults.enteric_ch4_start.value,
            enteric_fermentation_t2_w_default=defaults.enteric_ch4_w.value,
            enteric_fermentation_t2_wo_default=defaults.enteric_ch4_wo.value,
            prp_percentage_t2_start_default=defaults.animal_waste_prp_start.value,
            prp_percentage_t2_w_default=defaults.animal_waste_prp_w.value,
            prp_percentage_t2_wo_default=defaults.animal_waste_prp_wo.value,
            prp_ch4_t2_start_default=defaults.math_w.percentage_prp_start_tier_2_default or defaults.math_wo.percentage_prp_start_tier_2_default,
            prp_ch4_t2_w_default=defaults.math_w.percentage_prp_end_tier_2_default,
            prp_ch4_t2_wo_default=defaults.math_wo.percentage_prp_end_tier_2_default,
            prp_n2o_t2_start_default=defaults.math_w.n2o_prp_direct_head_start_tier_2_default or defaults.math_wo.n2o_prp_direct_head_start_tier_2_default,
            prp_n2o_t2_w_default=defaults.math_w.n2o_prp_direct_head_end_tier_2_default,
            prp_n2o_t2_wo_default=defaults.math_wo.n2o_prp_direct_head_end_tier_2_default,
            emission_factor_ch4_t2_start_default=sum(defaults.math_w.ch4_system_head_start_tier_2_default) or sum(defaults.math_wo.ch4_system_head_start_tier_2_default),
            emission_factor_ch4_t2_w_default=sum(defaults.math_w.ch4_system_head_end_tier_2_default),
            emission_factor_ch4_t2_wo_default=sum(defaults.math_wo.ch4_system_head_end_tier_2_default),
            emission_factor_n2o_t2_start_default=sum(defaults.math_w.n2o_system_direct_head_start_tier_2_default) or sum(defaults.math_wo.n2o_system_direct_head_start_tier_2_default),
            emission_factor_n2o_t2_w_default=sum(defaults.math_w.n2o_system_direct_head_end_tier_2_default),
            emission_factor_n2o_t2_wo_default=sum(defaults.math_wo.n2o_system_direct_head_end_tier_2_default),
        ), [
            (('enteric_fermentation_t2_start_default',), defaults.enteric_ch4_start, 'value'),
            (('enteric_fermentation_t2_w_default',), defaults.enteric_ch4_w, 'value'),
            (('enteric_fermentation_t2_wo_default',), defaults.enteric_ch4_wo, 'value'),
            (('prp_percentage_t2_start_default',), defaults.animal_waste_prp_start, 'value'),
            (('prp_percentage_t2_w_default',), defaults.animal_waste_prp_w, 'value'),
            (('prp_percentage_t2_wo_default',), defaults.animal_waste_prp_wo, 'value'),
        ])


class ElectricityDefaults(Defaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            ef_source_default=0,
            energy_ef_t2_start_default=0,
            energy_ef_t2_w_default=0,
            energy_ef_t2_wo_default=0,
            transmission_loss_start_default=0,
            transmission_loss_w_default=0,
            transmission_loss_wo_default=0,
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.Electricity

        defaults = calcs.ElectricityCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        return _with_ranges(SimpleNamespace(
            ef_source_default=defaults.electricity_ef_default.country.name,
            energy_ef_t2_start_default=defaults.electricity_ef_selected.value,
            energy_ef_t2_w_default=defaults.electricity_ef_selected.value,
            energy_ef_t2_wo_default=defaults.electricity_ef_selected.value,
            transmission_loss_start_default=defaults.TRANSMISSION_LOSS,
            transmission_loss_w_default=defaults.TRANSMISSION_LOSS,
            transmission_loss_wo_default=defaults.TRANSMISSION_LOSS,
        ), [
            (('energy_ef_t2_start_default', 'energy_ef_t2_w_default', 'energy_ef_t2_wo_default'), defaults.electricity_ef_selected, 'value'),
        ])


class FuelDefaults(Defaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            energy_ef_co2_t2_start_default=None,
            energy_ef_ch4_t2_start_default=None,
            energy_ef_n2o_t2_start_default=None,
            energy_ef_co2_t2_w_default=None,
            energy_ef_ch4_t2_w_default=None,
            energy_ef_n2o_t2_w_default=None,
            energy_ef_co2_t2_wo_default=None,
            energy_ef_ch4_t2_wo_default=None,
            energy_ef_n2o_t2_wo_default=None,
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.Fuel

        defaults = calcs.FuelCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        return _with_ranges(SimpleNamespace(
            energy_ef_co2_t2_start_default=defaults.energy_ef_default_start.co2,
            energy_ef_ch4_t2_start_default=defaults.energy_ef_default_start.ch4,
            energy_ef_n2o_t2_start_default=defaults.energy_ef_default_start.n2o,
            energy_ef_co2_t2_w_default=defaults.energy_ef_default_w.co2,
            energy_ef_ch4_t2_w_default=defaults.energy_ef_default_w.ch4,
            energy_ef_n2o_t2_w_default=defaults.energy_ef_default_w.n2o,
            energy_ef_co2_t2_wo_default=defaults.energy_ef_default_wo.co2,
            energy_ef_ch4_t2_wo_default=defaults.energy_ef_default_wo.ch4,
            energy_ef_n2o_t2_wo_default=defaults.energy_ef_default_wo.n2o,
        ), [
            (('energy_ef_co2_t2_start_default',), defaults.energy_ef_default_start, 'co2'),
            (('energy_ef_ch4_t2_start_default',), defaults.energy_ef_default_start, 'ch4'),
            (('energy_ef_n2o_t2_start_default',), defaults.energy_ef_default_start, 'n2o'),
            (('energy_ef_co2_t2_w_default',), defaults.energy_ef_default_w, 'co2'),
            (('energy_ef_ch4_t2_w_default',), defaults.energy_ef_default_w, 'ch4'),
            (('energy_ef_n2o_t2_w_default',), defaults.energy_ef_default_w, 'n2o'),
            (('energy_ef_co2_t2_wo_default',), defaults.energy_ef_default_wo, 'co2'),
            (('energy_ef_ch4_t2_wo_default',), defaults.energy_ef_default_wo, 'ch4'),
            (('energy_ef_n2o_t2_wo_default',), defaults.energy_ef_default_wo, 'n2o'),
        ])


class InputEntryDefaults(Defaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            co2_emissions_t2_default=None,
            n2o_emissions_t2_default=None,
            co2_e_emissions_t2_default=None,
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.InputEntry

        defaults = calcs.InputEntryCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        if defaults.ef:
            if defaults.ef.co2_value:
                self.values.co2_emissions_t2_default = defaults.ef.co2_value
            if defaults.ef.n2o_value:
                self.values.n2o_emissions_t2_default = defaults.ef.n2o_value
            if defaults.ef.co2_eq_value:
                self.values.co2_e_emissions_t2_default = defaults.ef.co2_eq_value

        return _with_ranges(self.values, [
            (('co2_emissions_t2_default',), defaults.ef, 'co2_value'),
            (('n2o_emissions_t2_default',), defaults.ef, 'n2o_value'),
            (('co2_e_emissions_t2_default',), defaults.ef, 'co2_eq_value'),
        ])


class LargeFisheryDefaults(Defaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            energy_ef_co2_t2_start_default=0,
            energy_ef_co2_t2_w_default=0,
            energy_ef_co2_t2_wo_default=0,
            energy_ef_n2o_t2_start_default=0,
            energy_ef_n2o_t2_w_default=0,
            energy_ef_n2o_t2_wo_default=0,
            energy_ef_ch4_t2_start_default=0,
            energy_ef_ch4_t2_w_default=0,
            energy_ef_ch4_t2_wo_default=0,
            refrigerant_lost_per_tonne_t2_start_default=0,
            refrigerant_lost_per_tonne_t2_w_default=0,
            refrigerant_lost_per_tonne_t2_wo_default=0,
            refrigerant_gwp_t2_start_default=0,
            refrigerant_gwp_t2_w_default=0,
            refrigerant_gwp_t2_wo_default=0,
            tonnes_of_ice_t2_start_default=0,
            tonnes_of_ice_t2_w_default=0,
            tonnes_of_ice_t2_wo_default=0,
            inshore_ice_production_kwh_per_tonne_t2_start_default=0,
            inshore_ice_production_kwh_per_tonne_t2_w_default=0,
            inshore_ice_production_kwh_per_tonne_t2_wo_default=0,
            fui_t2_start_default=0,
            fui_t2_w_default=0,
            fui_t2_wo_default=0,
            electricity_ef_t2_default=0,
            country_t2_default=None
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.LargeFishery

        defaults = calcs.LargeFisheryCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        return SimpleNamespace(
            energy_ef_co2_t2_start_default=defaults.energy_ef_default_co2,
            energy_ef_co2_t2_w_default=defaults.energy_ef_default_co2,
            energy_ef_co2_t2_wo_default=defaults.energy_ef_default_co2,
            energy_ef_n2o_t2_start_default=defaults.energy_ef_default_n2o,
            energy_ef_n2o_t2_w_default=defaults.energy_ef_default_n2o,
            energy_ef_n2o_t2_wo_default=defaults.energy_ef_default_n2o,
            energy_ef_ch4_t2_start_default=defaults.energy_ef_default_ch4,
            energy_ef_ch4_t2_w_default=defaults.energy_ef_default_ch4,
            energy_ef_ch4_t2_wo_default=defaults.energy_ef_default_ch4,
            refrigerant_lost_per_tonne_t2_start_default=defaults.lost_refrigerant_default,
            refrigerant_lost_per_tonne_t2_w_default=defaults.lost_refrigerant_default,
            refrigerant_lost_per_tonne_t2_wo_default=defaults.lost_refrigerant_default,
            refrigerant_gwp_t2_start_default=defaults.refrigerant_gwp_ef.value,
            refrigerant_gwp_t2_w_default=defaults.refrigerant_gwp_ef.value,
            refrigerant_gwp_t2_wo_default=defaults.refrigerant_gwp_ef.value,
            tonnes_of_ice_t2_start_default=defaults.tonnes_ice_default,
            tonnes_of_ice_t2_w_default=defaults.tonnes_ice_default,
            tonnes_of_ice_t2_wo_default=defaults.tonnes_ice_default,
            inshore_ice_production_kwh_per_tonne_t2_start_default=defaults.kw_tonnes,
            inshore_ice_production_kwh_per_tonne_t2_w_default=defaults.kw_tonnes,
            inshore_ice_production_kwh_per_tonne_t2_wo_default=defaults.kw_tonnes,
            fui_t2_start_default=defaults.fui_default_start,
            fui_t2_w_default=defaults.fui_default_w,
            fui_t2_wo_default=defaults.fui_default_wo,
            electricity_ef_t2_default=defaults.electricity_ef_value,
            country_t2_default=defaults.country.name
        )


class SmallFisheryDefaults(Defaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            energy_ef_co2_t2_start_default=0,
            energy_ef_co2_t2_w_default=0,
            energy_ef_co2_t2_wo_default=0,
            energy_ef_n2o_t2_start_default=0,
            energy_ef_n2o_t2_w_default=0,
            energy_ef_n2o_t2_wo_default=0,
            energy_ef_ch4_t2_start_default=0,
            energy_ef_ch4_t2_w_default=0,
            energy_ef_ch4_t2_wo_default=0,
            refrigerant_lost_per_tonne_t2_start_default=0,
            refrigerant_lost_per_tonne_t2_w_default=0,
            refrigerant_lost_per_tonne_t2_wo_default=0,
            refrigerant_gwp_t2_start_default=0,
            refrigerant_gwp_t2_w_default=0,
            refrigerant_gwp_t2_wo_default=0,
            tonnes_of_ice_t2_start_default=0,
            tonnes_of_ice_t2_w_default=0,
            tonnes_of_ice_t2_wo_default=0,
            inshore_ice_production_kwh_per_tonne_t2_start_default=0,
            inshore_ice_production_kwh_per_tonne_t2_w_default=0,
            inshore_ice_production_kwh_per_tonne_t2_wo_default=0,
            fui_t2_start_default=0,
            fui_t2_w_default=0,
            fui_t2_wo_default=0,
            electricity_ef_t2_default=0,
            country_t2_default=None
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.SmallFishery

        defaults = calcs.SmallFisheryCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        return SimpleNamespace(
            energy_ef_co2_t2_start_default=defaults.energy_ef_default_co2,
            energy_ef_co2_t2_w_default=defaults.energy_ef_default_co2,
            energy_ef_co2_t2_wo_default=defaults.energy_ef_default_co2,
            energy_ef_n2o_t2_start_default=defaults.energy_ef_default_n2o,
            energy_ef_n2o_t2_w_default=defaults.energy_ef_default_n2o,
            energy_ef_n2o_t2_wo_default=defaults.energy_ef_default_n2o,
            energy_ef_ch4_t2_start_default=defaults.energy_ef_default_ch4,
            energy_ef_ch4_t2_w_default=defaults.energy_ef_default_ch4,
            energy_ef_ch4_t2_wo_default=defaults.energy_ef_default_ch4,
            refrigerant_lost_per_tonne_t2_start_default=defaults.lost_refrigerant_default,
            refrigerant_lost_per_tonne_t2_w_default=defaults.lost_refrigerant_default,
            refrigerant_lost_per_tonne_t2_wo_default=defaults.lost_refrigerant_default,
            refrigerant_gwp_t2_start_default=defaults.refrigerant_gwp_ef.value,
            refrigerant_gwp_t2_w_default=defaults.refrigerant_gwp_ef.value,
            refrigerant_gwp_t2_wo_default=defaults.refrigerant_gwp_ef.value,
            tonnes_of_ice_t2_start_default=defaults.tonnes_ice_default,
            tonnes_of_ice_t2_w_default=defaults.tonnes_ice_default,
            tonnes_of_ice_t2_wo_default=defaults.tonnes_ice_default,
            inshore_ice_production_kwh_per_tonne_t2_start_default=defaults.kw_tonnes,
            inshore_ice_production_kwh_per_tonne_t2_w_default=defaults.kw_tonnes,
            inshore_ice_production_kwh_per_tonne_t2_wo_default=defaults.kw_tonnes,
            fui_t2_start_default=defaults.fui_start,
            fui_t2_w_default=defaults.fui_w,
            fui_t2_wo_default=defaults.fui_wo,
            electricity_ef_t2_default=defaults.electricity_ef_value,
            country_t2_default=defaults.country.name
        )


class IrrigationSystemDefaults(Defaults):
    def __init__(self, input: calcs.IrrigationSystem):
        super().__init__(input)

        self.values = SimpleNamespace(
            ef_t2_start_default=0,
            ef_t2_w_default=0,
            ef_t2_wo_default=0,
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.IrrigationSystem

        defaults = calcs.IrrigationSystemCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        return _with_ranges(SimpleNamespace(
            ef_t2_start_default=defaults.ef.value,
            ef_t2_w_default=defaults.ef.value,
            ef_t2_wo_default=defaults.ef.value,
        ), [
            (('ef_t2_start_default', 'ef_t2_w_default', 'ef_t2_wo_default'), defaults.ef, 'value'),
        ])


@dataclass
class IrrigationPhaseDefaults(Defaults):
    input: api.IrrigationPhase

    ef_co2_t2_start_default: float = None
    ef_co2_t2_w_default: float = None
    ef_co2_t2_wo_default: float = None
    ef_n2o_t2_start_default: float = None
    ef_n2o_t2_w_default: float = None
    ef_n2o_t2_wo_default: float = None
    ef_ch4_t2_start_default: float = None
    ef_ch4_t2_w_default: float = None
    ef_ch4_t2_wo_default: float = None
    transmission_loss_t2_start_default: float = None
    transmission_loss_t2_w_default: float = None
    transmission_loss_t2_wo_default: float = None
    average_pressure_t2_default: float = None
    total_dynamic_head_t2_default: float = None
    pumping_efficiency_t2_start_default: float = None
    pumping_efficiency_t2_w_default: float = None
    pumping_efficiency_t2_wo_default: float = None

    defaults: calcs.IrrigationPhaseCalculator = None

    def __post_init__(self):
        # @dataclass generates an __init__ that bypasses Defaults.__init__, so set
        # self.values here too (DefaultsFactory returns it for not-yet-ready modules).
        self.values = SimpleNamespace()
        self.defaults: calcs.IrrigationPhaseCalculator = calcs.CalculatorFactory().get_calculator(self.input)(self.input)

    def get_defaults(self, calculate=False) -> dict:
        self.defaults.get_defaults(calculate=calculate)

        self.ef_co2_t2_start_default = self.defaults.ef_default_start.co2
        self.ef_co2_t2_w_default = self.defaults.ef_default_w.co2
        self.ef_co2_t2_wo_default = self.defaults.ef_default_wo.co2
        self.ef_n2o_t2_start_default = self.defaults.ef_default_start.n2o
        self.ef_n2o_t2_w_default = self.defaults.ef_default_w.n2o
        self.ef_n2o_t2_wo_default = self.defaults.ef_default_wo.n2o
        self.ef_ch4_t2_start_default = self.defaults.ef_default_start.ch4
        self.ef_ch4_t2_w_default = self.defaults.ef_default_wo.ch4
        self.ef_ch4_t2_wo_default = self.defaults.ef_default_wo.ch4
        self.transmission_loss_t2_start_default = self.defaults.transportation_loss_default.value
        self.transmission_loss_t2_w_default = self.defaults.transportation_loss_default.value
        self.transmission_loss_t2_wo_default = self.defaults.transportation_loss_default.value
        self.average_pressure_t2_default = self.defaults.pressure_default.avg_pressure
        self.total_dynamic_head_t2_default = self.defaults.pressure_default.head
        self.pumping_efficiency_t2_start_default = self.defaults.pumping_efficiency_default.value
        self.pumping_efficiency_t2_w_default = self.defaults.pumping_efficiency_default.value
        self.pumping_efficiency_t2_wo_default = self.defaults.pumping_efficiency_default.value

        values = SimpleNamespace(**{key: getattr(self, key) for key in self.__dataclass_fields__ if key.endswith("_default")})
        sources = []
        for scenario in ("start", "w", "wo"):
            for gas in ("co2", "n2o", "ch4"):
                displayed_scenario = "wo" if gas == "ch4" and scenario == "w" else scenario
                fuel = getattr(self.input, f"fuel_type_{displayed_scenario}")
                if fuel.name_en in ("Renewable", "Electricity"):
                    continue
                displayed_energy = getattr(self.defaults, f"energy_calculator_{displayed_scenario}")
                row = getattr(displayed_energy, f"energy_ef_default_{displayed_scenario}")
                sources.append(((f"ef_{gas}_t2_{scenario}_default",), row, gas))
        return _with_ranges(values, sources).__dict__


class SettlementDefaults(Defaults):
    def __init__(self, input: calcs.Settlement):
        super().__init__(input)

        self.values = SimpleNamespace(
            soc_t2_start_default=0,
            soc_t2_w_default=0,
            soc_t2_wo_default=0,
            flu_t2_start_default=0,
            flu_t2_w_default=0,
            flu_t2_wo_default=0,
            fi_t2_start_default=0,
            fi_t2_w_default=0,
            fi_t2_wo_default=0,
            fmg_t2_start_default=0,
            fmg_t2_w_default=0,
            fmg_t2_wo_default=0,
            agb_t2_start_default=0,
            agb_t2_w_default=0,
            agb_t2_wo_default=0,
            bgb_t2_start_default=0,
            bgb_t2_w_default=0,
            bgb_t2_wo_default=0,
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.Settlement

        defaults = calcs.SettlementCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        return _with_ranges(SimpleNamespace(
            soc_t2_start_default=self.input.activity.soc or defaults.soc_start.value,
            soc_t2_w_default=self.input.activity.soc or defaults.soc_w.value,
            soc_t2_wo_default=self.input.activity.soc or defaults.soc_wo.value,
            flu_t2_start_default=defaults.flu_start.value,
            flu_t2_w_default=defaults.flu_w.value,
            flu_t2_wo_default=defaults.flu_wo.value,
            fi_t2_start_default=defaults.fi_start.value,
            fi_t2_w_default=defaults.fi_w.value,
            fi_t2_wo_default=defaults.fi_wo.value,
            fmg_t2_start_default=defaults.fmg_start.value,
            fmg_t2_w_default=defaults.fmg_w.value,
            fmg_t2_wo_default=defaults.fmg_wo.value,
            biomass_t2_start_default=defaults.biomass_ef_start.value,
            biomass_t2_w_default=defaults.biomass_ef_w.value,
            biomass_t2_wo_default=defaults.biomass_ef_wo.value,
        ), [
            *(((f"soc_t2_{scenario}_default",), getattr(defaults, f"soc_{scenario}") if not self.input.activity.soc else None, "value") for scenario in ("start", "w", "wo")),
            (('flu_t2_start_default',), defaults.flu_start, 'value'),
            (('flu_t2_w_default',), defaults.flu_w, 'value'),
            (('flu_t2_wo_default',), defaults.flu_wo, 'value'),
            (('fi_t2_start_default',), defaults.fi_start, 'value'),
            (('fi_t2_w_default',), defaults.fi_w, 'value'),
            (('fi_t2_wo_default',), defaults.fi_wo, 'value'),
            (('fmg_t2_start_default',), defaults.fmg_start, 'value'),
            (('fmg_t2_w_default',), defaults.fmg_w, 'value'),
            (('fmg_t2_wo_default',), defaults.fmg_wo, 'value'),
            (('biomass_t2_start_default',), defaults.biomass_ef_start, 'value'),
            (('biomass_t2_w_default',), defaults.biomass_ef_w, 'value'),
            (('biomass_t2_wo_default',), defaults.biomass_ef_wo, 'value'),
        ])


class CoastalWetlandDefaults(Defaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            agb_t2_start_default=0,
            agb_t2_w_default=0,
            agb_t2_wo_default=0,
            bgb_t2_start_default=0,
            bgb_t2_w_default=0,
            bgb_t2_wo_default=0,
            soc_t2_start_default=0,
            soc_t2_w_default=0,
            soc_t2_wo_default=0,
            pc_c_lost_after_excavation_t2_start_default=0,
            pc_c_lost_after_excavation_t2_w_default=0,
            pc_c_lost_after_excavation_t2_wo_default=0,
            drainage_ef_t2_start_default=0,
            drainage_ef_t2_w_default=0,
            drainage_ef_t2_wo_default=0,
            co2_rewetting_t2_start_default=0,
            co2_rewetting_t2_w_default=0,
            co2_rewetting_t2_wo_default=0,
            ch4_rewetting_t2_start_default=0,
            ch4_rewetting_t2_w_default=0,
            ch4_rewetting_t2_wo_default=0,
            avg_salinity_t2_default=0,
            soil_type_t2_default=None,
            litter_t2_default=0,
            deadwood_t2_default=0,
            litter_t2_start_default=0,
            litter_t2_w_default=0,
            litter_t2_wo_default=0,
            deadwood_t2_start_default=0,
            deadwood_t2_w_default=0,
            deadwood_t2_wo_default=0,
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.CoastalWetland

        defaults = calcs.CoastalWetlandCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        return _with_ranges(SimpleNamespace(
            agb_t2_start_default=defaults.agb_default.value,
            agb_t2_w_default=defaults.agb_default.value,
            agb_t2_wo_default=defaults.agb_default.value,
            bgb_t2_start_default=defaults.bgb_default.value,
            bgb_t2_w_default=defaults.bgb_default.value,
            bgb_t2_wo_default=defaults.bgb_default.value,
            soc_t2_start_default=defaults.soil_1m.value,
            soc_t2_w_default=defaults.soil_1m.value,
            soc_t2_wo_default=defaults.soil_1m.value,
            pc_c_lost_after_excavation_t2_start_default=defaults.pc_c_lost_excavation.value,
            pc_c_lost_after_excavation_t2_w_default=defaults.pc_c_lost_excavation.value,
            pc_c_lost_after_excavation_t2_wo_default=defaults.pc_c_lost_excavation.value,
            drainage_ef_t2_start_default=defaults.ef_drainage.value,
            drainage_ef_t2_w_default=defaults.ef_drainage.value,
            drainage_ef_t2_wo_default=defaults.ef_drainage.value,
            co2_rewetting_t2_start_default=defaults.rewetting_c.value,
            co2_rewetting_t2_w_default=defaults.rewetting_c.value,
            co2_rewetting_t2_wo_default=defaults.rewetting_c.value,
            ch4_rewetting_t2_start_default=defaults.rewetting_ch4.value,
            ch4_rewetting_t2_w_default=defaults.rewetting_ch4.value,
            ch4_rewetting_t2_wo_default=defaults.rewetting_ch4.value,
            avg_salinity_t2_default=defaults.salinity_type.value,
            soil_type_t2_default=defaults.soil_type_name,
            litter_t2_default=defaults.litter.value,
            deadwood_t2_default=defaults.dw.value,
            litter_t2_start_default=defaults.litter.value,
            litter_t2_w_default=defaults.litter.value,
            litter_t2_wo_default=defaults.litter.value,
            deadwood_t2_start_default=defaults.dw.value,
            deadwood_t2_w_default=defaults.dw.value,
            deadwood_t2_wo_default=defaults.dw.value,
        ), [
            (('agb_t2_start_default', 'agb_t2_w_default', 'agb_t2_wo_default'), defaults.agb_default, 'value'),
            (('bgb_t2_start_default', 'bgb_t2_w_default', 'bgb_t2_wo_default'), defaults.bgb_default, 'value'),
            (('soc_t2_start_default', 'soc_t2_w_default', 'soc_t2_wo_default'), defaults.soil_1m, 'value'),
            (('pc_c_lost_after_excavation_t2_start_default', 'pc_c_lost_after_excavation_t2_w_default', 'pc_c_lost_after_excavation_t2_wo_default'), defaults.pc_c_lost_excavation, 'value'),
            (('drainage_ef_t2_start_default', 'drainage_ef_t2_w_default', 'drainage_ef_t2_wo_default'), defaults.ef_drainage, 'value'),
            (('co2_rewetting_t2_start_default', 'co2_rewetting_t2_w_default', 'co2_rewetting_t2_wo_default'), defaults.rewetting_c, 'value'),
            (('ch4_rewetting_t2_start_default', 'ch4_rewetting_t2_w_default', 'ch4_rewetting_t2_wo_default'), defaults.rewetting_ch4, 'value'),
            (('avg_salinity_t2_default',), defaults.salinity_type, 'value'),
            (('litter_t2_default', 'litter_t2_start_default', 'litter_t2_w_default', 'litter_t2_wo_default'), defaults.litter, 'value'),
            (('deadwood_t2_default', 'deadwood_t2_start_default', 'deadwood_t2_w_default', 'deadwood_t2_wo_default'), defaults.dw, 'value'),
        ])


class WaterbodyDefaults(Defaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            ch4_ef_t2_start_default=0,
            ch4_ef_t2_w_default=0,
            ch4_ef_t2_wo_default=0,
            alpha_t2_start_default=0,
            alpha_t2_w_default=0,
            alpha_t2_wo_default=0,
            mean_annual_t2_start_default=0,
            mean_annual_t2_w_default=0,
            mean_annual_t2_wo_default=0,
            rd_t2_default=None,
            **dict.fromkeys(self.RESERVOIR_AGE_EFS),
        )

    # Read-only Tier 1 reservoir EFs by age class (kg CH4/ha/yr, t CO2-C/ha/yr): the calculation switches
    # from the <= 20 y to the > 20 y values as the reservoir ages, so the single CH4 default above is not all of it.
    RESERVOIR_AGE_EFS = {
        "ch4_ef_age_le_20_default": "ch4_age_le_20",
        "ch4_ef_age_gt_20_default": "ch4_age_gt_20",
        "co2_c_ef_age_le_20_default": "co2_c_age_le_20",
    }

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.Waterbody

        defaults = calcs.WaterbodyCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        alpha = {s: getattr(defaults, f"trophic_state_{s}").value for s in ("start", "w", "wo")}
        age_efs = dict.fromkeys(self.RESERVOIR_AGE_EFS)
        if self.input.is_reservoir():
            ch4_ef = reservoirs.ch4_ef_at_start(self.input, defaults.reservoir_ef)
            rd_t2 = reservoirs.RD_DEFAULT
            alpha = {s: reservoirs.class_alpha(getattr(defaults, f"trophic_state_{s}")) for s in alpha}
            age_efs = {name: getattr(defaults.reservoir_ef, field) for name, field in self.RESERVOIR_AGE_EFS.items()}
        else:
            ch4_ef = defaults.methane_emission_factor.value
            rd_t2 = None

        return _with_ranges(SimpleNamespace(
            **age_efs,
            ch4_ef_t2_start_default=ch4_ef,
            ch4_ef_t2_w_default=ch4_ef,
            ch4_ef_t2_wo_default=ch4_ef,
            alpha_t2_start_default=alpha["start"],
            alpha_t2_w_default=alpha["w"],
            alpha_t2_wo_default=alpha["wo"],
            mean_annual_t2_start_default=defaults.trophic_state_start.chloa,
            mean_annual_t2_w_default=defaults.trophic_state_w.chloa,
            mean_annual_t2_wo_default=defaults.trophic_state_wo.chloa,
            rd_t2_default=rd_t2,
        ), [
            (('ch4_ef_t2_start_default', 'ch4_ef_t2_w_default', 'ch4_ef_t2_wo_default'), defaults.methane_emission_factor, 'value'),
            (('alpha_t2_start_default',), defaults.trophic_state_start, 'value'),
            (('alpha_t2_w_default',), defaults.trophic_state_w, 'value'),
            (('alpha_t2_wo_default',), defaults.trophic_state_wo, 'value'),
            (('mean_annual_t2_start_default',), defaults.trophic_state_start, 'chloa'),
            (('mean_annual_t2_w_default',), defaults.trophic_state_w, 'chloa'),
            (('mean_annual_t2_wo_default',), defaults.trophic_state_wo, 'chloa'),
        ])


class OrganicSoilDefaults(Defaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            onsite_co2_drainage_t2_start_default=0,
            onsite_co2_drainage_t2_w_default=0,
            onsite_co2_drainage_t2_wo_default=0,
            onsite_ch4_drainage_t2_start_default=0,
            onsite_ch4_drainage_t2_w_default=0,
            onsite_ch4_drainage_t2_wo_default=0,
            onsite_n2o_drainage_t2_start_default=0,
            onsite_n2o_drainage_t2_w_default=0,
            onsite_n2o_drainage_t2_wo_default=0,
            offsite_doc_drainage_t2_start_default=0,
            offsite_doc_drainage_t2_w_default=0,
            offsite_doc_drainage_t2_wo_default=0,
            offsite_ch4_drainage_t2_start_default=0,
            offsite_ch4_drainage_t2_w_default=0,
            offsite_ch4_drainage_t2_wo_default=0,
            onsite_co2_rewetting_t2_start_default=0,
            onsite_co2_rewetting_t2_w_default=0,
            onsite_co2_rewetting_t2_wo_default=0,
            onsite_ch4_rewetting_t2_start_default=0,
            onsite_ch4_rewetting_t2_w_default=0,
            onsite_ch4_rewetting_t2_wo_default=0,
            onsite_n2o_rewetting_t2_start_default=0,
            onsite_n2o_rewetting_t2_w_default=0,
            onsite_n2o_rewetting_t2_wo_default=0,
            offsite_doc_rewetting_t2_start_default=0,
            offsite_doc_rewetting_t2_w_default=0,
            offsite_doc_rewetting_t2_wo_default=0,
            mean_dry_matter_t2_start_default=0,
            mean_dry_matter_t2_w_default=0,
            mean_dry_matter_t2_wo_default=0,
            fire_on_soil_co2_t2_start_default=0,
            fire_on_soil_co2_t2_w_default=0,
            fire_on_soil_co2_t2_wo_default=0,
            fire_on_soil_co_t2_start_default=0,
            fire_on_soil_co_t2_w_default=0,
            fire_on_soil_co_t2_wo_default=0,
            fire_on_soil_ch4_t2_start_default=0,
            fire_on_soil_ch4_t2_w_default=0,
            fire_on_soil_ch4_t2_wo_default=0,
            onsite_co2_peat_t2_start_default=0,
            onsite_co2_peat_t2_w_default=0,
            onsite_co2_peat_t2_wo_default=0,
            onsite_ch4_peat_t2_start_default=0,
            onsite_ch4_peat_t2_w_default=0,
            onsite_ch4_peat_t2_wo_default=0,
            onsite_n2o_peat_t2_start_default=0,
            onsite_n2o_peat_t2_w_default=0,
            onsite_n2o_peat_t2_wo_default=0,
            offsite_doc_peat_t2_start_default=0,
            offsite_doc_peat_t2_w_default=0,
            offsite_doc_peat_t2_wo_default=0,
            offsite_ch4_peat_t2_start_default=0,
            offsite_ch4_peat_t2_w_default=0,
            offsite_ch4_peat_t2_wo_default=0,
            peat_density_t2_start_default=0,
            peat_density_t2_w_default=0,
            peat_density_t2_wo_default=0,
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.OrganicSoil

        defaults = calcs.OrganicSoilCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        return _with_ranges(SimpleNamespace(
            onsite_co2_drainage_t2_start_default=defaults.ef_onsite_start.co2,
            onsite_co2_drainage_t2_w_default=defaults.ef_onsite_w.co2,
            onsite_co2_drainage_t2_wo_default=defaults.ef_onsite_wo.co2,
            onsite_ch4_drainage_t2_start_default=defaults.ef_onsite_start.ch4,
            onsite_ch4_drainage_t2_w_default=defaults.ef_onsite_w.ch4,
            onsite_ch4_drainage_t2_wo_default=defaults.ef_onsite_wo.ch4,
            onsite_n2o_drainage_t2_start_default=defaults.ef_onsite_start.n2o,
            onsite_n2o_drainage_t2_w_default=defaults.ef_onsite_w.n2o,
            onsite_n2o_drainage_t2_wo_default=defaults.ef_onsite_wo.n2o,
            offsite_doc_drainage_t2_start_default=defaults.ef_offsite_start.doc,
            offsite_doc_drainage_t2_w_default=defaults.ef_offsite_w.doc,
            offsite_doc_drainage_t2_wo_default=defaults.ef_offsite_wo.doc,
            offsite_ch4_drainage_t2_start_default=defaults.ef_offsite_start.ch4,
            offsite_ch4_drainage_t2_w_default=defaults.ef_offsite_w.ch4,
            offsite_ch4_drainage_t2_wo_default=defaults.ef_offsite_wo.ch4,
            onsite_co2_rewetting_t2_start_default=defaults.rewetting_start.co2,
            onsite_co2_rewetting_t2_w_default=defaults.rewetting_w.co2,
            onsite_co2_rewetting_t2_wo_default=defaults.rewetting_wo.co2,
            onsite_ch4_rewetting_t2_start_default=defaults.rewetting_start.ch4,
            onsite_ch4_rewetting_t2_w_default=defaults.rewetting_w.ch4,
            onsite_ch4_rewetting_t2_wo_default=defaults.rewetting_wo.ch4,
            onsite_n2o_rewetting_t2_start_default=defaults.rewetting_start.n2o,
            onsite_n2o_rewetting_t2_w_default=defaults.rewetting_w.n2o,
            onsite_n2o_rewetting_t2_wo_default=defaults.rewetting_wo.n2o,
            offsite_doc_rewetting_t2_start_default=defaults.rewetting_start.doc,
            offsite_doc_rewetting_t2_w_default=defaults.rewetting_w.doc,
            offsite_doc_rewetting_t2_wo_default=defaults.rewetting_wo.doc,
            mean_dry_matter_t2_start_default=0,
            mean_dry_matter_t2_w_default=defaults.dry_matter_w.value,
            mean_dry_matter_t2_wo_default=defaults.dry_matter_wo.value,
            fire_on_soil_co2_t2_start_default=defaults.fire_ref.co2,
            fire_on_soil_co2_t2_w_default=defaults.fire_ref.co2,
            fire_on_soil_co2_t2_wo_default=defaults.fire_ref.co2,
            fire_on_soil_co_t2_start_default=defaults.fire_ref.co,
            fire_on_soil_co_t2_w_default=defaults.fire_ref.co,
            fire_on_soil_co_t2_wo_default=defaults.fire_ref.co,
            fire_on_soil_ch4_t2_start_default=defaults.fire_ref.ch4,
            fire_on_soil_ch4_t2_w_default=defaults.fire_ref.ch4,
            fire_on_soil_ch4_t2_wo_default=defaults.fire_ref.ch4,
            onsite_co2_peat_t2_start_default=0,
            onsite_co2_peat_t2_w_default=defaults.onsite_ef_w.co2,
            onsite_co2_peat_t2_wo_default=defaults.onsite_ef_wo.co2,
            onsite_ch4_peat_t2_start_default=0,
            onsite_ch4_peat_t2_w_default=defaults.onsite_ef_w.ch4,
            onsite_ch4_peat_t2_wo_default=defaults.onsite_ef_wo.ch4,
            onsite_n2o_peat_t2_start_default=0,
            onsite_n2o_peat_t2_w_default=defaults.onsite_ef_w.n2o,
            onsite_n2o_peat_t2_wo_default=defaults.onsite_ef_wo.n2o,
            offsite_doc_peat_t2_start_default=0,
            offsite_doc_peat_t2_w_default=defaults.offsite_ef_w.doc,
            offsite_doc_peat_t2_wo_default=defaults.offsite_ef_wo.doc,
            offsite_ch4_peat_t2_start_default=0,
            offsite_ch4_peat_t2_w_default=defaults.offsite_ef_w.ch4,
            offsite_ch4_peat_t2_wo_default=defaults.offsite_ef_wo.ch4,
            peat_density_t2_start_default=0,
            peat_density_t2_w_default=defaults.peat_extraction_math_w.peat_density_tier_2_default if defaults.peat_extraction_math_w else 0,
            peat_density_t2_wo_default=defaults.peat_extraction_math_wo.peat_density_tier_2_default if defaults.peat_extraction_math_wo else 0,
        ), [
            (('onsite_co2_drainage_t2_start_default',), defaults.ef_onsite_start, 'co2'),
            (('onsite_co2_drainage_t2_w_default',), defaults.ef_onsite_w, 'co2'),
            (('onsite_co2_drainage_t2_wo_default',), defaults.ef_onsite_wo, 'co2'),
            (('onsite_ch4_drainage_t2_start_default',), defaults.ef_onsite_start, 'ch4'),
            (('onsite_ch4_drainage_t2_w_default',), defaults.ef_onsite_w, 'ch4'),
            (('onsite_ch4_drainage_t2_wo_default',), defaults.ef_onsite_wo, 'ch4'),
            (('onsite_n2o_drainage_t2_start_default',), defaults.ef_onsite_start, 'n2o'),
            (('onsite_n2o_drainage_t2_w_default',), defaults.ef_onsite_w, 'n2o'),
            (('onsite_n2o_drainage_t2_wo_default',), defaults.ef_onsite_wo, 'n2o'),
            (('offsite_doc_drainage_t2_start_default',), defaults.ef_offsite_start, 'doc'),
            (('offsite_doc_drainage_t2_w_default',), defaults.ef_offsite_w, 'doc'),
            (('offsite_doc_drainage_t2_wo_default',), defaults.ef_offsite_wo, 'doc'),
            (('offsite_ch4_drainage_t2_start_default',), defaults.ef_offsite_start, 'ch4'),
            (('offsite_ch4_drainage_t2_w_default',), defaults.ef_offsite_w, 'ch4'),
            (('offsite_ch4_drainage_t2_wo_default',), defaults.ef_offsite_wo, 'ch4'),
            (('onsite_co2_rewetting_t2_start_default',), defaults.rewetting_start, 'co2'),
            (('onsite_co2_rewetting_t2_w_default',), defaults.rewetting_w, 'co2'),
            (('onsite_co2_rewetting_t2_wo_default',), defaults.rewetting_wo, 'co2'),
            (('onsite_ch4_rewetting_t2_start_default',), defaults.rewetting_start, 'ch4'),
            (('onsite_ch4_rewetting_t2_w_default',), defaults.rewetting_w, 'ch4'),
            (('onsite_ch4_rewetting_t2_wo_default',), defaults.rewetting_wo, 'ch4'),
            (('onsite_n2o_rewetting_t2_start_default',), defaults.rewetting_start, 'n2o'),
            (('onsite_n2o_rewetting_t2_w_default',), defaults.rewetting_w, 'n2o'),
            (('onsite_n2o_rewetting_t2_wo_default',), defaults.rewetting_wo, 'n2o'),
            (('offsite_doc_rewetting_t2_start_default',), defaults.rewetting_start, 'doc'),
            (('offsite_doc_rewetting_t2_w_default',), defaults.rewetting_w, 'doc'),
            (('offsite_doc_rewetting_t2_wo_default',), defaults.rewetting_wo, 'doc'),
            (('mean_dry_matter_t2_w_default',), defaults.dry_matter_w, 'value'),
            (('mean_dry_matter_t2_wo_default',), defaults.dry_matter_wo, 'value'),
            (('fire_on_soil_co2_t2_start_default', 'fire_on_soil_co2_t2_w_default', 'fire_on_soil_co2_t2_wo_default'), defaults.fire_ref, 'co2'),
            (('fire_on_soil_co_t2_start_default', 'fire_on_soil_co_t2_w_default', 'fire_on_soil_co_t2_wo_default'), defaults.fire_ref, 'co'),
            (('fire_on_soil_ch4_t2_start_default', 'fire_on_soil_ch4_t2_w_default', 'fire_on_soil_ch4_t2_wo_default'), defaults.fire_ref, 'ch4'),
            (('onsite_co2_peat_t2_w_default',), defaults.onsite_ef_w, 'co2'),
            (('onsite_co2_peat_t2_wo_default',), defaults.onsite_ef_wo, 'co2'),
            (('onsite_ch4_peat_t2_w_default',), defaults.onsite_ef_w, 'ch4'),
            (('onsite_ch4_peat_t2_wo_default',), defaults.onsite_ef_wo, 'ch4'),
            (('onsite_n2o_peat_t2_w_default',), defaults.onsite_ef_w, 'n2o'),
            (('onsite_n2o_peat_t2_wo_default',), defaults.onsite_ef_wo, 'n2o'),
            (('offsite_doc_peat_t2_w_default',), defaults.offsite_ef_w, 'doc'),
            (('offsite_doc_peat_t2_wo_default',), defaults.offsite_ef_wo, 'doc'),
            (('offsite_ch4_peat_t2_w_default',), defaults.offsite_ef_w, 'ch4'),
            (('offsite_ch4_peat_t2_wo_default',), defaults.offsite_ef_wo, 'ch4'),
        ])


class AquacultureDefaults(Defaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            electricity_ef_t2_start_default=0,
            electricity_ef_t2_w_default=0,
            electricity_ef_t2_wo_default=0,
            n2o_from_production_t2_start_default=0,
            n2o_from_production_t2_w_default=0,
            n2o_from_production_t2_wo_default=0,
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.Aquaculture

        defaults = calcs.AquacultureCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        return SimpleNamespace(
            # TODO: 14/01/2025 meeting with Lorenzo: electricity must be aligned with energy logic
            electricity_ef_t2_start_default=defaults.elec.operating_margin,
            electricity_ef_t2_w_default=defaults.elec.operating_margin,
            electricity_ef_t2_wo_default=defaults.elec.operating_margin,
            n2o_from_production_t2_start_default=defaults.NITROUS_EF_DEFAULT,
            n2o_from_production_t2_w_default=defaults.NITROUS_EF_DEFAULT,
            n2o_from_production_t2_wo_default=defaults.NITROUS_EF_DEFAULT,
        )


class OtherLandDefaults(Defaults):  # TODO: Rename to OtherLand
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            soc_t2_start_default=0,
            soc_t2_w_default=0,
            soc_t2_wo_default=0,
            flu_t2_start_default=0,
            flu_t2_w_default=0,
            flu_t2_wo_default=0,
            fi_t2_start_default=0,
            fi_t2_w_default=0,
            fi_t2_wo_default=0,
            fmg_t2_start_default=0,
            fmg_t2_w_default=0,
            fmg_t2_wo_default=0,
            agb_t2_start_default=0,
            agb_t2_w_default=0,
            agb_t2_wo_default=0,
            bgb_t2_start_default=0,
            bgb_t2_w_default=0,
            bgb_t2_wo_default=0,
            biomass_t2_start_default=0,
            biomass_t2_w_default=0,
            biomass_t2_wo_default=0,
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.OtherLand

        defaults = calcs.OtherLandCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        return _with_ranges(SimpleNamespace(
            soc_t2_start_default=self.input.activity.soc or defaults.soc.value,
            soc_t2_w_default=self.input.activity.soc or defaults.soc.value,
            soc_t2_wo_default=self.input.activity.soc or defaults.soc.value,
            flu_t2_start_default=defaults.flu_start.value,
            flu_t2_w_default=defaults.flu_w.value,
            flu_t2_wo_default=defaults.flu_wo.value,
            fi_t2_start_default=defaults.fi_start.value,
            fi_t2_w_default=defaults.fi_w.value,
            fi_t2_wo_default=defaults.fi_wo.value,
            fmg_t2_start_default=defaults.fmg_start.value,
            fmg_t2_w_default=defaults.fmg_w.value,
            fmg_t2_wo_default=defaults.fmg_wo.value,
            biomass_t2_start_default=defaults.biomass_ef_start.value,
            biomass_t2_w_default=defaults.biomass_ef_w.value,
            biomass_t2_wo_default=defaults.biomass_ef_wo.value,
        ), [
            (("soc_t2_start_default", "soc_t2_w_default", "soc_t2_wo_default"), defaults.soc if not self.input.activity.soc else None, "value"),
            (('flu_t2_start_default',), defaults.flu_start, 'value'),
            (('flu_t2_w_default',), defaults.flu_w, 'value'),
            (('flu_t2_wo_default',), defaults.flu_wo, 'value'),
            (('fi_t2_start_default',), defaults.fi_start, 'value'),
            (('fi_t2_w_default',), defaults.fi_w, 'value'),
            (('fi_t2_wo_default',), defaults.fi_wo, 'value'),
            (('fmg_t2_start_default',), defaults.fmg_start, 'value'),
            (('fmg_t2_w_default',), defaults.fmg_w, 'value'),
            (('fmg_t2_wo_default',), defaults.fmg_wo, 'value'),
            (('biomass_t2_start_default',), defaults.biomass_ef_start, 'value'),
            (('biomass_t2_w_default',), defaults.biomass_ef_w, 'value'),
            (('biomass_t2_wo_default',), defaults.biomass_ef_wo, 'value'),
        ])


class RoadDefaults(Defaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            ef_t2_start_default=0,
            ef_t2_w_default=0,
            ef_t2_wo_default=0,
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.Road

        defaults = calcs.RoadCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        return _with_ranges(SimpleNamespace(
            ef_t2_start_default=defaults.ef.value,
            ef_t2_w_default=defaults.ef.value,
            ef_t2_wo_default=defaults.ef.value,
        ), [
            (('ef_t2_start_default', 'ef_t2_w_default', 'ef_t2_wo_default'), defaults.ef, 'value'),
        ])


class BuildingDefaults(Defaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            ef_t2_start_default=0,
            ef_t2_w_default=0,
            ef_t2_wo_default=0,
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.Building

        defaults = calcs.BuildingCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        return _with_ranges(SimpleNamespace(
            ef_t2_start_default=defaults.ef.value,
            ef_t2_w_default=defaults.ef.value,
            ef_t2_wo_default=defaults.ef.value,
        ), [
            (('ef_t2_start_default', 'ef_t2_w_default', 'ef_t2_wo_default'), defaults.ef, 'value'),
        ])


class OtherInfrastructureDefaults(Defaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            ef_t2_start_default=0,
            ef_t2_w_default=0,
            ef_t2_wo_default=0,
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.OtherInfrastructure

        defaults = calcs.OtherInfrastructureCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        return _with_ranges(SimpleNamespace(
            ef_t2_start_default=defaults.ef.value,
            ef_t2_w_default=defaults.ef.value,
            ef_t2_wo_default=defaults.ef.value,
        ), [
            (('ef_t2_start_default', 'ef_t2_w_default', 'ef_t2_wo_default'), defaults.ef, 'value'),
        ])


class SetAsideDefaults(Defaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            soc_t2_start_default=0,
            soc_t2_w_default=0,
            soc_t2_wo_default=0,
            flu_t2_start_default=0,
            flu_t2_w_default=0,
            flu_t2_wo_default=0,
            fi_t2_start_default=0,
            fi_t2_w_default=0,
            fi_t2_wo_default=0,
            fmg_t2_start_default=0,
            fmg_t2_w_default=0,
            fmg_t2_wo_default=0,
            agb_t2_start_default=0,
            agb_t2_w_default=0,
            agb_t2_wo_default=0,
            bgb_t2_start_default=0,
            bgb_t2_w_default=0,
            bgb_t2_wo_default=0,
            biomass_t2_start_default=0,
            biomass_t2_w_default=0,
            biomass_t2_wo_default=0,
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.SetAside

        defaults = calcs.SetAsideCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        biomass_ef_start = max(defaults.biomass_ef_w.value or 0, defaults.biomass_ef_wo.value or 0)

        return _with_ranges(SimpleNamespace(
            soc_t2_start_default=self.input.activity.soc or defaults.soc.value,
            soc_t2_w_default=self.input.activity.soc or defaults.soc.value,
            soc_t2_wo_default=self.input.activity.soc or defaults.soc.value,
            flu_t2_start_default=defaults.flu_start.value,
            flu_t2_w_default=defaults.flu_w.value,
            flu_t2_wo_default=defaults.flu_wo.value,
            fi_t2_start_default=defaults.fi_start.value,
            fi_t2_w_default=defaults.fi_w.value,
            fi_t2_wo_default=defaults.fi_wo.value,
            fmg_t2_start_default=defaults.fmg_start.value,
            fmg_t2_w_default=defaults.fmg_w.value,
            fmg_t2_wo_default=defaults.fmg_wo.value,
            biomass_t2_start_default=biomass_ef_start,
            biomass_t2_w_default=defaults.biomass_ef_w.value,
            biomass_t2_wo_default=defaults.biomass_ef_wo.value,
        ), [
            (("soc_t2_start_default", "soc_t2_w_default", "soc_t2_wo_default"), defaults.soc if not self.input.activity.soc else None, "value"),
            (('flu_t2_start_default',), defaults.flu_start, 'value'),
            (('flu_t2_w_default',), defaults.flu_w, 'value'),
            (('flu_t2_wo_default',), defaults.flu_wo, 'value'),
            (('fi_t2_start_default',), defaults.fi_start, 'value'),
            (('fi_t2_w_default',), defaults.fi_w, 'value'),
            (('fi_t2_wo_default',), defaults.fi_wo, 'value'),
            (('fmg_t2_start_default',), defaults.fmg_start, 'value'),
            (('fmg_t2_w_default',), defaults.fmg_w, 'value'),
            (('fmg_t2_wo_default',), defaults.fmg_wo, 'value'),
            (('biomass_t2_w_default',), defaults.biomass_ef_w, 'value'),
            (('biomass_t2_wo_default',), defaults.biomass_ef_wo, 'value'),
        ])


class EnergyDefaults(Defaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            ef_t2_start_default=0,
            ef_t2_w_default=0,
            ef_t2_wo_default=0,
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.Energy

        defaults = calcs.EnergyCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        return SimpleNamespace()


class IrrigationDefaults(Defaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            ef_t2_start_default=0,
            ef_t2_w_default=0,
            ef_t2_wo_default=0,
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.Irrigation

        defaults = calcs.IrrigationCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        return SimpleNamespace()


class InputDefaults(Defaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            co2_emissions_t2_default=0,
            n2o_emissions_t2_default=0,
            co2_e_emissions_t2_default=0,
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.Input

        defaults = calcs.InputCalculator(self.input)
        defaults.get_defaults(calculate=calculate)

        return SimpleNamespace()


class ForestManagementDefaults(Defaults):
    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.values = SimpleNamespace(
            soc_t2_start_default=0,
            soc_t2_w_default=0,
            soc_t2_wo_default=0,
            flu_t2_start_default=0,
            flu_t2_w_default=0,
            flu_t2_wo_default=0,
            fi_t2_start_default=0,
            fi_t2_w_default=0,
            fi_t2_wo_default=0,
            fmg_t2_start_default=0,
            fmg_t2_w_default=0,
            fmg_t2_wo_default=0,
            litter_t2_start_default=0,
            litter_t2_w_default=0,
            litter_t2_wo_default=0,
            deadwood_t2_start_default=0,
            deadwood_t2_w_default=0,
            deadwood_t2_wo_default=0,
            agb_t2_start_default=0,
            agb_t2_w_default=0,
            agb_t2_wo_default=0,
            agb_max_t2_start_default=0,
            agb_max_t2_w_default=0,
            agb_max_t2_wo_default=0,
            agb_growth_rate_le_20_yrs_t2_start_default=0,
            agb_growth_rate_le_20_yrs_t2_w_default=0,
            agb_growth_rate_le_20_yrs_t2_wo_default=0,
            agb_growth_rate_gt_20_yrs_t2_start_default=0,
            agb_growth_rate_gt_20_yrs_t2_w_default=0,
            agb_growth_rate_gt_20_yrs_t2_wo_default=0,
            bgb_t2_start_default=0,
            bgb_t2_w_default=0,
            bgb_t2_wo_default=0,
            bgb_max_t2_start_default=0,
            bgb_max_t2_w_default=0,
            bgb_max_t2_wo_default=0,
            bgb_growth_rate_le_20_yrs_t2_start_default=0,
            bgb_growth_rate_le_20_yrs_t2_w_default=0,
            bgb_growth_rate_le_20_yrs_t2_wo_default=0,
            bgb_growth_rate_gt_20_yrs_t2_start_default=0,
            bgb_growth_rate_gt_20_yrs_t2_w_default=0,
            bgb_growth_rate_gt_20_yrs_t2_wo_default=0,
            rotation_start_year_t2_start_default=0,
            rotation_start_year_t2_w_default=0,
            rotation_start_year_t2_wo_default=0,
            logging_start_year_t2_start_default=0,
            logging_start_year_t2_w_default=0,
            logging_start_year_t2_wo_default=0,
            logging_dry_matter_logged_t2_start_default=0,
            logging_dry_matter_logged_t2_w_default=0,
            logging_dry_matter_logged_t2_wo_default=0,
            degradation_dry_matter_impacted_t2_start_default=0,
            degradation_dry_matter_impacted_t2_w_default=0,
            degradation_dry_matter_impacted_t2_wo_default=0,
        )
        # Computed here too because DefaultsFactory returns self.values for a module that is not ready, which is
        # exactly when the stock inputs still need prefilling.
        self.stock_defaults = stock_difference_defaults(input)
        vars(self.values).update(self.stock_defaults)

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.ForestManagement

        if self.input.is_stock_difference():
            # The gain-loss path below raises on missing growth / root-to-shoot data that stock difference never uses.
            return SimpleNamespace(**self.stock_defaults)

        defaults = calcs.ForestManagementCalculator(self.input)
        defaults.get_defaults(calculate=True)

        agb_start = 0
        bgb_start = 0
        bgb_w = 0
        bgb_wo = 0
        bgb_growth_before_20_yrs_w = 0
        bgb_growth_before_20_yrs_wo = 0
        bgb_growth_after_20_yrs_w = 0
        bgb_growth_after_20_yrs_wo = 0

        if defaults.agb_start_w is not None:
            agb_start = defaults.agb_start_w
        elif defaults.agb_start_wo is not None:
            agb_start = defaults.agb_start_wo
        
        if defaults.rshoot_after_20_yrs is not None and defaults.agb_start_w is not None:
            bgb_start = defaults.agb_start_w * defaults.rshoot_after_20_yrs.value
        elif defaults.rshoot_after_20_yrs is not None and defaults.agb_start_wo is not None:
            bgb_start = defaults.agb_start_wo * defaults.rshoot_after_20_yrs.value

        if defaults.rshoot_after_20_yrs is not None and defaults.agb_max_w is not None:
            bgb_w = defaults.agb_max_w * defaults.rshoot_after_20_yrs.value

        if defaults.rshoot_after_20_yrs is not None and defaults.agb_max_wo is not None:
            bgb_wo = defaults.agb_max_wo * defaults.rshoot_after_20_yrs.value

        if self.input.data_source is not None and self.input.data_source.short_name == "FRA":
            bgb_start = defaults.bgb_start_start
            bgb_w = defaults.bgb_start_w
            bgb_wo = defaults.bgb_start_wo

        if defaults.rshoot_before_20_yrs is not None and defaults.agb_growth_under_20_w is not None:
            bgb_growth_before_20_yrs_w = defaults.agb_growth_under_20_w * defaults.rshoot_before_20_yrs.value

        if defaults.rshoot_before_20_yrs is not None and defaults.agb_growth_under_20_wo is not None:
            bgb_growth_before_20_yrs_wo = defaults.agb_growth_under_20_wo * defaults.rshoot_before_20_yrs.value

        if defaults.rshoot_after_20_yrs is not None and defaults.agb_growth_over_20_w is not None:
            bgb_growth_after_20_yrs_w = defaults.agb_growth_over_20_w * defaults.rshoot_after_20_yrs.value

        if defaults.rshoot_after_20_yrs is not None and defaults.agb_growth_over_20_wo is not None:
            bgb_growth_after_20_yrs_wo = defaults.agb_growth_over_20_wo * defaults.rshoot_after_20_yrs.value

        bgb_max_start = 0
        bgb_max_w = 0
        bgb_max_wo = 0

        if defaults.bgb_max_start is not None:
            bgb_max_start = defaults.bgb_max_start

        if defaults.bgb_max_w is not None:
            bgb_max_w = defaults.bgb_max_w

        if defaults.bgb_max_wo is not None:
            bgb_max_wo = defaults.bgb_max_wo

        return _with_ranges(SimpleNamespace(
            **self.stock_defaults,
            soc_t2_start_default=self.input.activity.soc or defaults.soc_start.value,
            soc_t2_w_default=self.input.activity.soc or defaults.soc_w.value,
            soc_t2_wo_default=self.input.activity.soc or defaults.soc_wo.value,
            flu_t2_start_default=defaults.flu_start.value,
            flu_t2_w_default=defaults.flu_w.value,
            flu_t2_wo_default=defaults.flu_wo.value,
            fi_t2_start_default=defaults.fi_start.value,
            fi_t2_w_default=defaults.fi_w.value,
            fi_t2_wo_default=defaults.fi_wo.value,
            fmg_t2_start_default=defaults.fmg_start.value,
            fmg_t2_w_default=defaults.fmg_w.value,
            fmg_t2_wo_default=defaults.fmg_wo.value,
            litter_t2_start_default=defaults.litter_dw_start_w.litter,
            litter_t2_w_default=defaults.litter_dw.litter,
            litter_t2_wo_default=defaults.litter_dw.litter,
            deadwood_t2_start_default=defaults.litter_dw_start_w.dw,
            deadwood_t2_w_default=defaults.litter_dw.dw,
            deadwood_t2_wo_default=defaults.litter_dw.dw,
            agb_t2_start_default=agb_start if self.input.is_start() else defaults.biomass_ef_start_w.value or defaults.biomass_ef_start_wo.value,
            agb_t2_w_default=defaults.agb_max_w if self.input.is_with() else defaults.biomass_ef_w.value,
            agb_t2_wo_default=defaults.agb_max_wo if self.input.is_without() else defaults.biomass_ef_wo.value,
            agb_max_t2_start_default=defaults.agb_max_w if self.input.is_start() else defaults.agb_max_wo,
            agb_max_t2_w_default=defaults.agb_max_w if self.input.is_with() else defaults.agb_max_wo,
            agb_max_t2_wo_default=defaults.agb_max_wo if self.input.is_without() else defaults.agb_max_wo,
            bgb_t2_start_default=bgb_start if self.input.is_start() else 0,
            bgb_t2_w_default=bgb_w if self.input.is_with() else 0,
            bgb_t2_wo_default=bgb_wo if self.input.is_without() else 0,
            bgb_max_t2_start_default=bgb_max_start,
            bgb_max_t2_w_default=bgb_max_w,
            bgb_max_t2_wo_default=bgb_max_wo,
            agb_growth_rate_le_20_yrs_t2_start_default=0,
            agb_growth_rate_le_20_yrs_t2_w_default=defaults.agb_growth_under_20_w,
            agb_growth_rate_le_20_yrs_t2_wo_default=defaults.agb_growth_under_20_wo,
            agb_growth_rate_gt_20_yrs_t2_start_default=0,
            agb_growth_rate_gt_20_yrs_t2_w_default=defaults.agb_growth_over_20_w,
            agb_growth_rate_gt_20_yrs_t2_wo_default=defaults.agb_growth_over_20_wo,
            bgb_growth_rate_le_20_yrs_t2_start_default=0,
            bgb_growth_rate_le_20_yrs_t2_w_default=bgb_growth_before_20_yrs_w,
            bgb_growth_rate_le_20_yrs_t2_wo_default=bgb_growth_before_20_yrs_wo,
            bgb_growth_rate_gt_20_yrs_t2_start_default=0,
            bgb_growth_rate_gt_20_yrs_t2_w_default=bgb_growth_after_20_yrs_w,
            bgb_growth_rate_gt_20_yrs_t2_wo_default=bgb_growth_after_20_yrs_wo,
            rotation_start_year_t2_start_default=defaults.activity.start_year_t2 - defaults.project.start_year_of_activities if defaults.activity.start_year_t2 else 0,
            rotation_start_year_t2_w_default=defaults.activity.start_year_t2 - defaults.project.start_year_of_activities if defaults.activity.start_year_t2 else 0,
            rotation_start_year_t2_wo_default=defaults.activity.start_year_t2 - defaults.project.start_year_of_activities if defaults.activity.start_year_t2 else 0,
            logging_start_year_t2_start_default=defaults.activity.start_year_t2 - defaults.project.start_year_of_activities if defaults.activity.start_year_t2 else 0,
            logging_start_year_t2_w_default=defaults.activity.start_year_t2 - defaults.project.start_year_of_activities if defaults.activity.start_year_t2 else 0,
            logging_start_year_t2_wo_default=defaults.activity.start_year_t2 - defaults.project.start_year_of_activities if defaults.activity.start_year_t2 else 0,
            # TODO: This was removed. Will be added again, so do not remove from database model yet
            # logging_dry_matter_logged_start_default=0,
            # logging_dry_matter_logged_w_default=0,
            # logging_dry_matter_logged_wo_default=0,
            # degradation_dry_matter_impacted_start_default=0,
            # degradation_dry_matter_impacted_w_default=0,
            # degradation_dry_matter_impacted_wo_default=0,
        ), [
            *(((f"soc_t2_{scenario}_default",), getattr(defaults, f"soc_{scenario}") if not self.input.activity.soc else None, "value") for scenario in ("start", "w", "wo")),
            (('flu_t2_start_default',), defaults.flu_start, 'value'),
            (('flu_t2_w_default',), defaults.flu_w, 'value'),
            (('flu_t2_wo_default',), defaults.flu_wo, 'value'),
            (('fi_t2_start_default',), defaults.fi_start, 'value'),
            (('fi_t2_w_default',), defaults.fi_w, 'value'),
            (('fi_t2_wo_default',), defaults.fi_wo, 'value'),
            (('fmg_t2_start_default',), defaults.fmg_start, 'value'),
            (('fmg_t2_w_default',), defaults.fmg_w, 'value'),
            (('fmg_t2_wo_default',), defaults.fmg_wo, 'value'),
            (('litter_t2_start_default',), defaults.litter_dw_start_w, 'litter'),
            (('litter_t2_w_default', 'litter_t2_wo_default'), defaults.litter_dw, 'litter'),
            (('deadwood_t2_start_default',), defaults.litter_dw_start_w, 'dw'),
            (('deadwood_t2_w_default', 'deadwood_t2_wo_default'), defaults.litter_dw, 'dw'),
            (('agb_t2_start_default',), None if self.input.is_start() else defaults.biomass_ef_start_w if defaults.biomass_ef_start_w.value else defaults.biomass_ef_start_wo, 'value'),
            (('agb_t2_w_default',), None if self.input.is_with() else defaults.biomass_ef_w, 'value'),
            (('agb_t2_wo_default',), None if self.input.is_without() else defaults.biomass_ef_wo, 'value'),
        ])


class ForestDisturbanceDefaults(Defaults):
    start_year_t2_start_default = 0
    start_year_t2_w_default = 0
    start_year_t2_wo_default = 0

    def __init__(self, input: calcs.Module):
        super().__init__(input)

        self.start_year_t2_start_default = 0
        self.start_year_t2_w_default = 0
        self.start_year_t2_wo_default = 0

        self.values = SimpleNamespace(
            start_year_t2_start_default=0,
            start_year_t2_w_default=0,
            start_year_t2_wo_default=0,
        )

    def get_defaults(self, calculate=False) -> dict:
        self.input: api.ForestDisturbance

        self.start_year_t2_start_default = self.input.start_year_t2_start
        self.start_year_t2_w_default = self.input.start_year_t2_w
        self.start_year_t2_wo_default = self.input.start_year_t2_wo

        return SimpleNamespace(
            start_year_t2_start_default=self.start_year_t2_start_default,
            start_year_t2_w_default=self.start_year_t2_w_default,
            start_year_t2_wo_default=self.start_year_t2_wo_default,
        )


class SolidWasteDefaults(Defaults):
    """Tier 1 treatment factors and crop sources (yield, production); needed before the module is ready."""

    def __init__(self, input: calcs.Module):
        super().__init__(input)
        self.values = SimpleNamespace(**module_defaults(input))

    def get_defaults(self, calculate=False) -> SimpleNamespace:
        return self.values


class HarvestedWoodProductsDefaults(Defaults):
    """IPCC 2019 Refinement Vol. 4 ch. 12 Table 12.3 Tier 1 half-lives (years), the same in every scenario."""

    def __init__(self, input: calcs.Module):
        super().__init__(input)
        self.values = SimpleNamespace(
            **{f"half_life_{product}_t2_{scenario}_default": value for product, value in DEFAULT_HALF_LIVES.items() for scenario in ("start", "w", "wo")}
        )

    def get_defaults(self, calculate=False) -> SimpleNamespace:
        return self.values


@dataclass
class ValueChainEntryEnergyDefaultsMixin(Defaults):
    class Meta:
        # Define the default values to return to the frontend
        abstract = True
        defaults = [
            "emission_factor_t2_start_default",
            "emission_factor_t2_w_default",
            "emission_factor_t2_wo_default",
            "energy_ef_co2_t2_start_default",
            "energy_ef_ch4_t2_start_default",
            "energy_ef_n2o_t2_start_default",
            "energy_ef_co2_t2_w_default",
            "energy_ef_ch4_t2_w_default",
            "energy_ef_n2o_t2_w_default",
            "energy_ef_co2_t2_wo_default",
            "energy_ef_ch4_t2_wo_default",
            "energy_ef_n2o_t2_wo_default",
            "electricity_ef_t2_w_default",
            "electricity_ef_t2_wo_default",
            "country_t2_default",
        ]

    input: api.ValueChainSubmodule
    emission_factor_t2_start_default = None
    emission_factor_t2_w_default = None
    emission_factor_t2_wo_default = None
    energy_ef_co2_t2_start_default = None
    energy_ef_ch4_t2_start_default = None
    energy_ef_n2o_t2_start_default = None
    energy_ef_co2_t2_w_default = None
    energy_ef_ch4_t2_w_default = None
    energy_ef_n2o_t2_w_default = None
    energy_ef_co2_t2_wo_default = None
    energy_ef_ch4_t2_wo_default = None
    energy_ef_n2o_t2_wo_default = None
    electricity_ef_t2_w_default = None
    electricity_ef_t2_wo_default = None
    country_t2_default = None
    defaults: calcs.BaseValueChainCalculator = None

    def __post_init__(self):
        # @dataclass generates an __init__ that bypasses Defaults.__init__, so set
        # self.values here too (DefaultsFactory returns it for not-yet-ready modules).
        self.values = SimpleNamespace()
        self.defaults: calcs.BaseValueChainCalculator = calcs.CalculatorFactory().get_calculator(self.input)(self.input)

    def get_defaults(self, calculate=False) -> dict:
        self.defaults.get_defaults(calculate=calculate)

        if self.input.is_start():
            energy_calculator_start = self.defaults.energy_calculator_w if self.input.is_with() else self.defaults.energy_calculator_wo
            self.electricity_ef_t2_start_default = energy_calculator_start.electricity_ef_selected_start.value
            self.country_t2_default = energy_calculator_start.country.name
            self.energy_ef_co2_t2_start_default = energy_calculator_start.energy_ef_default_start.co2
            self.energy_ef_ch4_t2_start_default = energy_calculator_start.energy_ef_default_start.ch4
            self.energy_ef_n2o_t2_start_default = energy_calculator_start.energy_ef_default_start.n2o

        if self.input.is_with():
            self.electricity_ef_t2_w_default = self.defaults.energy_calculator_w.electricity_ef_selected_w.value
            self.country_t2_default = self.defaults.energy_calculator_w.country.name
            self.energy_ef_co2_t2_w_default = self.defaults.energy_calculator_w.energy_ef_default_w.co2
            self.energy_ef_ch4_t2_w_default = self.defaults.energy_calculator_w.energy_ef_default_w.ch4
            self.energy_ef_n2o_t2_w_default = self.defaults.energy_calculator_w.energy_ef_default_w.n2o

        if self.input.is_without():
            self.electricity_ef_t2_wo_default = self.defaults.energy_calculator_wo.electricity_ef_selected_wo.value
            self.country_t2_default = self.defaults.energy_calculator_wo.country.name
            self.energy_ef_co2_t2_wo_default = self.defaults.energy_calculator_wo.energy_ef_default_wo.co2
            self.energy_ef_ch4_t2_wo_default = self.defaults.energy_calculator_wo.energy_ef_default_wo.ch4
            self.energy_ef_n2o_t2_wo_default = self.defaults.energy_calculator_wo.energy_ef_default_wo.n2o

        foo = self.get_defaults_for_frontend()
        return foo

    def get_defaults_for_frontend(self) -> dict:
        values = SimpleNamespace(**{key: getattr(self, key) for key in self.Meta.defaults})
        sources = []
        for scenario, calculator in (
            ("start", self.defaults.energy_calculator_w if self.input.is_with() else self.defaults.energy_calculator_wo),
            ("w", self.defaults.energy_calculator_w),
            ("wo", self.defaults.energy_calculator_wo),
        ):
            if calculator is None:
                continue
            for gas in ("co2", "ch4", "n2o"):
                sources.append(((f"energy_ef_{gas}_t2_{scenario}_default",), getattr(calculator, f"energy_ef_default_{scenario}"), gas))
        return _with_ranges(values, sources).__dict__


class StorageEntryDefaults(ValueChainEntryEnergyDefaultsMixin):
    def __init__(self, input: calcs.Module):
        super().__init__(input)
        self.defaults: calcs.StorageEntryCalculator

    def get_defaults(self, calculate=False) -> dict:
        super().get_defaults(calculate=calculate)

        self.emission_factor_t2_start_default = self.defaults.refrigerant_ef_start.value
        self.emission_factor_t2_w_default = self.defaults.refrigerant_ef_w.value
        self.emission_factor_t2_wo_default = self.defaults.refrigerant_ef_wo.value

        return self.get_defaults_for_frontend()


class TransportEntryDefaults(ValueChainEntryEnergyDefaultsMixin):
    def __init__(self, input: calcs.Module):
        super().__init__(input)
        self.input: api.TransportEntry
        self.defaults: calcs.TransportEntryCalculator


class ProcessingEntryDefaults(ValueChainEntryEnergyDefaultsMixin):
    def __init__(self, input: calcs.Module):
        super().__init__(input)
        self.input: api.Processing
        self.defaults: calcs.ProcessingEntryCalculator


class PackagingEntryDefaults(ValueChainEntryEnergyDefaultsMixin):
    def __init__(self, input: calcs.Module):
        super().__init__(input)
        self.input: api.Packaging
        self.defaults: calcs.PackagingEntryCalculator

    def get_defaults(self, calculate=False) -> dict:
        super().get_defaults(calculate=calculate)

        self.emission_factor_t2_start_default = self.defaults.packaging_ef_start.value
        self.emission_factor_t2_w_default = self.defaults.packaging_ef_w.value
        self.emission_factor_t2_wo_default = self.defaults.packaging_ef_wo.value

        return self.get_defaults_for_frontend()


class ValueChainParentDefaults(Defaults):
    """
    Value chain parents (Storage, Transport, Processing, Packaging) hold no tier 2
    fields; their defaults live on each entry's own /defaults/ endpoint.
    """

    def get_defaults(self, calculate=False) -> SimpleNamespace:
        return SimpleNamespace()


StorageDefaults = TransportDefaults = ProcessingDefaults = PackagingDefaults = ValueChainParentDefaults


@dataclass
class EnergyEntryDefaults(Defaults):
    input: api.EnergyEntry

    country_t2_default = None
    electricity_ef_t2_start_default = None
    electricity_ef_t2_w_default = None
    electricity_ef_t2_wo_default = None
    transmission_loss_t2_start_default = None
    transmission_loss_t2_w_default = None
    transmission_loss_t2_wo_default = None
    energy_ef_co2_t2_start_default = None
    energy_ef_ch4_t2_start_default = None
    energy_ef_n2o_t2_start_default = None
    energy_ef_co2_t2_w_default = None
    energy_ef_ch4_t2_w_default = None
    energy_ef_n2o_t2_w_default = None
    energy_ef_co2_t2_wo_default = None
    energy_ef_ch4_t2_wo_default = None
    energy_ef_n2o_t2_wo_default = None

    defaults: calcs.EnergyEntryCalculator = None

    class Meta:
        # Define the default values to return to the frontend
        defaults = [
            "country_t2_default",
            "electricity_ef_t2_start_default",
            "electricity_ef_t2_w_default",
            "electricity_ef_t2_wo_default",
            "transmission_loss_t2_start_default",
            "transmission_loss_t2_w_default",
            "transmission_loss_t2_wo_default",
            "energy_ef_co2_t2_start_default",
            "energy_ef_ch4_t2_start_default",
            "energy_ef_n2o_t2_start_default",
            "energy_ef_co2_t2_w_default",
            "energy_ef_ch4_t2_w_default",
            "energy_ef_n2o_t2_w_default",
            "energy_ef_co2_t2_wo_default",
            "energy_ef_ch4_t2_wo_default",
            "energy_ef_n2o_t2_wo_default",
        ]

    def __post_init__(self):
        # @dataclass generates an __init__ that bypasses Defaults.__init__, so set
        # self.values here too (DefaultsFactory returns it for not-yet-ready modules).
        self.values = SimpleNamespace()
        self.defaults: calcs.EnergyEntryCalculator = calcs.CalculatorFactory().get_calculator(self.input)(self.input)

    def get_defaults(self, calculate=False) -> dict:
        self.defaults.get_defaults(calculate=calculate)

        # TODO: Remove this when the naming is streamlined
        self.country_t2_default = self.defaults.country.name
        self.electricity_ef_t2_start_default = self.defaults.electricity_ef_selected_start.value
        self.electricity_ef_t2_w_default = self.defaults.electricity_ef_selected_w.value
        self.electricity_ef_t2_wo_default = self.defaults.electricity_ef_selected_wo.value
        self.transmission_loss_t2_start_default = self.defaults.TRANSMISSION_LOSS
        self.transmission_loss_t2_w_default = self.defaults.TRANSMISSION_LOSS
        self.transmission_loss_t2_wo_default = self.defaults.TRANSMISSION_LOSS
        self.energy_ef_co2_t2_start_default = self.defaults.energy_ef_default_start.co2
        self.energy_ef_ch4_t2_start_default = self.defaults.energy_ef_default_start.ch4
        self.energy_ef_n2o_t2_start_default = self.defaults.energy_ef_default_start.n2o
        self.energy_ef_co2_t2_w_default = self.defaults.energy_ef_default_w.co2
        self.energy_ef_ch4_t2_w_default = self.defaults.energy_ef_default_w.ch4
        self.energy_ef_n2o_t2_w_default = self.defaults.energy_ef_default_w.n2o
        self.energy_ef_co2_t2_wo_default = self.defaults.energy_ef_default_wo.co2
        self.energy_ef_ch4_t2_wo_default = self.defaults.energy_ef_default_wo.ch4
        self.energy_ef_n2o_t2_wo_default = self.defaults.energy_ef_default_wo.n2o

        values = SimpleNamespace(**{key: getattr(self, key) for key in self.Meta.defaults})
        sources = [
            ((f"energy_ef_{gas}_t2_{scenario}_default",), getattr(self.defaults, f"energy_ef_default_{scenario}"), gas)
            for scenario in ("start", "w", "wo") for gas in ("co2", "ch4", "n2o")
        ]
        return _with_ranges(values, sources).__dict__
