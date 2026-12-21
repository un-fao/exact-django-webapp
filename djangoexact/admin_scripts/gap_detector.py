"""Gap detection for scenario combinations missing from ChangeRecord."""

from minitool.models import ChangeRecord


def detect_gap(module_type, field, from_value, to_value, filters=None):
    """Check whether ChangeRecord data exists for a combination.

    ``filters`` (region/climate/moisture/soil_type lists) narrows the check to
    the contexts the scenario asks for: a capped run can cover the pair but
    miss that slice. Returns True if the combination is a gap (no data).
    """
    if not filters:
        return not ChangeRecord.objects.filter(
            module_type=module_type,
            field=field,
            from_value=from_value,
            to_value=to_value,
        ).exists()

    from admin_scripts.scenario_utils import _build_single_change_q

    change = {
        "module_type": module_type,
        "start": {"field": field, "value": from_value},
        "end": {"field": field, "value": to_value},
    }
    return not ChangeRecord.objects.filter(_build_single_change_q(change, filters)).exists()
