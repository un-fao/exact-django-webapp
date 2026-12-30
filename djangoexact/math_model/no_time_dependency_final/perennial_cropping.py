import math
import traceback

from numpy import inf

from .general_functions import (
    breakdown_proportionally_to_values,
    soil_emissions,
    som_emissions,
    compute_half_year_cumulative_n_year_maturity,
    compute_yearly_or_half_year_cumulative,
    biomass_emissions
    
)
from .ghg_inventory_class import InventoryPerGasPerActivity
from .ghg_emissions_classes import (
    ActivityTypes,
    Emission,
    GasTypes,
    Result,
    YearlyGasActivityEmissionSet,
)

from .generalized_modules import LandModule
from typing import Optional
from dataclasses import dataclass


@dataclass(kw_only=True)
class PerennialCropland(LandModule):
    # The removed trees are part of the BIOMASS stock loss line.
    HWP_INFLOW_ALREADY_EMITTED = True
    # AGB is in tC; dry matter is tC / 0.47, as for the residue biomass in calculate_residue.
    HWP_INFLOW_CARBON_FRACTION = 0.47

    nitrous_constant: float
    methane_constant: float
    residue_burnt: float
    emission_factor_burning_nitrous_residue: float
    ef_nitrous_som: float
    emission_factor_burning_methane: float
    combustion_factor: float
    fire_periodicity_default: float
    fire_periodicity_tier_2: Optional[float] = None
    t_biomass_tier_2: Optional[float] = None
    agb_rate_default: float
    agb_rate_tier_2: Optional[float] = None
    agb_maximum_c_tier_2: Optional[float] = None
    agb_maximum_c: float
    bgb_rate_default: float
    bgb_rate_tier_2: Optional[float] = None
    end_module_has_growth: bool
    # The start trees are cleared (complete renewal or change of system): the AGB lost feeds wood products.
    hwp_woody_loss: bool = False
    
    # NOTE: Add specific AGB and BGB and t2 values
    agb_start_default: float
    agb_start_tier_2: Optional[float] = None
    bgb_start_default: Optional[float] = None
    bgb_start_tier_2: Optional[float] = None
    
    agb_end_default: Optional[float] = None
    agb_end_tier_2: Optional[float] = None
    bgb_end_default: Optional[float] = None
    bgb_end_tier_2: Optional[float] = None

    def __post_init__(self):
        super().__post_init__()

        # Tier 2 value
        self.residue_availability_tier_2_default = None
                
        self.agb_start = self.agb_start_default if self.agb_start_tier_2 is None else self.agb_start_tier_2
        self.agb_rate = self.agb_rate_default * 44 / 12 if self.agb_rate_tier_2 is None else self.agb_rate_tier_2 * 44 / 12

        # NOTE: This is the amount of bgb evaluated at the start based on the agb start compared to the agb rate growth (number of years of growth)
        self.years_growth_bgb = self.agb_start/self.agb_rate
        self.bgb_rate = self.bgb_rate_default * 44 / 12 if self.bgb_rate_tier_2 is None else self.bgb_rate_tier_2 * 44 / 12
        self.bgb_start = self.bgb_rate * self.years_growth_bgb if self.bgb_start_tier_2 is None else self.bgb_start_tier_2

        self.agb_end = self.agb_end_default if self.agb_end_tier_2 is None else self.agb_end_tier_2
        self.bgb_end = self.bgb_end_default if self.bgb_end_tier_2 is None else self.bgb_end_tier_2
        
        self.biomass_start = self.agb_start + self.bgb_start
        # I evaluate biomass end if there is growth in the end module
        if self.end_module_has_growth:
            # If agb_end or bgb_end is not provided, we assume that the biomass end is 0
            self.biomass_end = None
        else:
            # If both agb_end and bgb_end are provided, we calculate the biomass end
            self.biomass_end = self.agb_end + self.bgb_end

    def calculate_emissions(
        self,
    ):
        def calculate_residue():
            try:
                fire_periodicity = self.fire_periodicity_default if self.fire_periodicity_tier_2 is None else self.fire_periodicity_tier_2
                ag_tc = self.agb_rate_default if self.agb_rate_tier_2 is None else self.agb_rate_tier_2
                # The default never echoes the user's Tier 2 residue value; the computation below still uses it.
                self.residue_availability_tier_2_default = ag_tc * 0.5 / 0.47
                t_biomass = self.residue_availability_tier_2_default if self.t_biomass_tier_2 is None else self.t_biomass_tier_2

                ################## COMPUTATION OF AMOUNT OF KG OF METHANE ###################

                kg_methane = t_biomass * self.emission_factor_burning_methane * self.combustion_factor / fire_periodicity if self.residue_burnt else 0

                #################### COMPUTATION OF AMOUNT OF KG OF NITROUS ######################

                kg_nitrous = t_biomass * self.emission_factor_burning_nitrous_residue * self.combustion_factor / fire_periodicity if self.residue_burnt else 0

                #################### COMPUTATION OF TOTAL NITROUS AND METHANE EMISSIONS ######################

                nitrous_component = kg_nitrous * self.nitrous_constant / 1000
                methane_component = kg_methane * self.methane_constant / 1000

                total_nitrous = sum(self.hectares_total) * nitrous_component 
                total_methane = sum(self.hectares_total) * methane_component

                yearly_nitrous_emissions = breakdown_proportionally_to_values(total_nitrous, self.hectares_total)
                yearly_methane_emissions = breakdown_proportionally_to_values(total_methane, self.hectares_total)

                nitrous_emission_set = YearlyGasActivityEmissionSet(0, GasTypes.N2O, [Emission(e, GasTypes.N2O) for e in yearly_nitrous_emissions], ActivityTypes.RESIDUE_BURNING, delay=self.delay)
                methane_emission_set = YearlyGasActivityEmissionSet(0, GasTypes.CH4, [Emission(e, GasTypes.CH4) for e in yearly_methane_emissions], ActivityTypes.RESIDUE_BURNING, delay=self.delay)
                
                self.result.yearly_emissions_by_sector_by_gas.append(nitrous_emission_set)
                self.result.yearly_emissions_by_sector_by_gas.append(methane_emission_set)

                self.inventory.emissions_by_sector_by_gas(InventoryPerGasPerActivity(GasTypes.N2O, nitrous_component * self.hectares_start, ActivityTypes.RESIDUE_BURNING))
                self.inventory.emissions_by_sector_by_gas(InventoryPerGasPerActivity(GasTypes.CH4, methane_component * self.hectares_start, ActivityTypes.RESIDUE_BURNING))
            except Exception as e:
                traceback.print_exc()

        def calculate_som():
            try:
                if self.calculate_soc_som:
                    yearly_som_emissions, total_som_emissions = som_emissions(self.soc_end, self.soc_start, self.ef_nitrous_som, self.nitrous_constant, self.hectares_before_20)

                    som_emission_set = YearlyGasActivityEmissionSet(0, GasTypes.N2O, [Emission(e, GasTypes.N2O) for e in yearly_som_emissions], ActivityTypes.SOM, delay=self.delay)
                    self.result.yearly_emissions_by_sector_by_gas.append(som_emission_set)
                self.inventory.emissions_by_sector_by_gas(InventoryPerGasPerActivity(GasTypes.N2O,0,ActivityTypes.SOM))

            except Exception as e:
                traceback.print_exc()
                raise e

        def calculate_soil():
            try:
                if self.calculate_soc_som:
                    yearly_soil_emissions, total_soil_emissions = soil_emissions(self.soc_start, self.soc_end, self.hectares_total, self.hectares_start, self.hectares_end, self.hectares_before_20)

                    soil_emission_set = YearlyGasActivityEmissionSet(0, GasTypes.CO2, [Emission(e, GasTypes.CO2) for e in yearly_soil_emissions], ActivityTypes.SOIL_CO2_CHANGE, delay=self.delay)
                    self.result.yearly_emissions_by_sector_by_gas.append(soil_emission_set)
                self.inventory.emissions_by_sector_by_gas(InventoryPerGasPerActivity(GasTypes.CO2,self.soc_start * self.hectares_start*44/12, ActivityTypes.SOIL_CO2_CHANGE))

            except Exception as e:
                traceback.print_exc()
                raise e

        def calculate_biomass_emissions():

            # NOTE: should this be calculated only for main season?
            try:
                if self.calculate_biomass:
                    if not self.end_module_has_growth:
                        # NOTE: This means that we have received values for both (or we have tier 2 values for both)
                        emissions_biomass_yearly, emissions_biomass_total = biomass_emissions(self.biomass_start, self.biomass_end, self.hectares_start, self.hectares_end, self.rate_type, self.implementation_time, self.capitalization_time)

                        biomass_emission_set = YearlyGasActivityEmissionSet(0, GasTypes.CO2, [Emission(e, GasTypes.CO2) for e in emissions_biomass_yearly], ActivityTypes.BIOMASS, delay=self.delay)
                        self.result.yearly_emissions_by_sector_by_gas.append(biomass_emission_set)

                        # Only this tabulated branch can lose start AGB; the growth branch below only adds to it.
                        if self.hwp_woody_loss and self.agb_end < self.agb_start:
                            self.hwp_inflow_co2, _ = biomass_emissions(self.agb_start, self.agb_end, self.hectares_start, self.hectares_end, self.rate_type, self.implementation_time, self.capitalization_time)

                    else:
                        # NOTE: In this case we are in the situation where biomass_final has to be calculated and is not tabulated
                        agb_rate = self.agb_rate_default * 44 / 12 if self.agb_rate_tier_2 is None else self.agb_rate_tier_2 * 44 / 12
                        bgb_rate = self.bgb_rate_default * 44 / 12 if self.bgb_rate_tier_2 is None else self.bgb_rate_tier_2 * 44 / 12

                        # A user-supplied tier-2 max AGB is an explicit cap even when
                        # it is exactly 0.0. "None" means "not provided" (fall back to
                        # the IPCC/default behaviour); "0.0" means "the cap
                        # really is zero" and must be honoured
                        cap_provided = self.agb_maximum_c_tier_2 is not None

                        if cap_provided:
                            max_agb = self.agb_maximum_c_tier_2 * 44 / 12
                        elif self.agb_rate_tier_2:
                            # agb_maximum_c_tier_2 not provided: max_agb == 0 here is
                            # a deliberate "no cap" sentinel, not a real cap
                            max_agb = 0 if self.agb_rate_default < self.agb_rate_tier_2 else self.agb_maximum_c * 44 / 12
                        else:
                            max_agb = self.agb_maximum_c * 44 / 12

                        biomass_accumulation_rate = agb_rate + bgb_rate

                        # Ensures a provided cap (incl. 0.0) applies the tabular clamp; only
                        # the "no cap" sentinel (max_agb == 0 and not user-provided)
                        # takes the uncapped path
                        capped = cap_provided or max_agb != 0

                        max_years_growth = math.floor((max_agb - self.agb_start * (44/12)) / agb_rate) if capped else self.implementation_time + self.capitalization_time
                        if max_years_growth < 0:
                            # NOTE: This means that the biomass_start is already greater than the maximum agb, so we have to return an error
                            raise ValueError("The biomass_start is greater than the maximum agb in one of the Project scenarios, which is not allowed. Check tier 2 values")

                        # BREAKDOWN THE HECTARES FOR MAX YEARS GROWTH
                        hectares_before_n, hectares_after_n = compute_half_year_cumulative_n_year_maturity(self.hectares_start, self.hectares_end, self.implementation_time, self.capitalization_time, self.rate_type, number_of_years=int(max_years_growth))

                        calculated = self.biomass_start + biomass_accumulation_rate * sum(self.hectares_total) 
                        tabular = ((max_agb - self.agb_start * (44/12)) + bgb_rate * max_years_growth) * self.hectares_end

                        total = -min(calculated, tabular) if (capped and self.hectares_end != 0) else -calculated


                        # NOTE: maybe this should be broken down over max_years_growth or over all years of project depending on whether calculated or tabular is used
                        yearly_bio_emissions = breakdown_proportionally_to_values(total, hectares_before_n)

                        biomass_emission_set = YearlyGasActivityEmissionSet(0, GasTypes.CO2, [Emission(e, GasTypes.CO2) for e in yearly_bio_emissions], ActivityTypes.BIOMASS, delay=self.delay)
                        self.result.yearly_emissions_by_sector_by_gas.append(biomass_emission_set)
                else:
                    pass

                # TODO: Do wherever we have the same biomass emissions logic in other land modules
                inventory = InventoryPerGasPerActivity(GasTypes.CO2,self.biomass_start * self.hectares_start * 44/12, ActivityTypes.BIOMASS)
                self.inventory.emissions_by_sector_by_gas(inventory)

            except Exception as e:
                traceback.print_exc()
                raise e

        calculate_residue()
        calculate_som()
        calculate_soil()
        calculate_biomass_emissions()

