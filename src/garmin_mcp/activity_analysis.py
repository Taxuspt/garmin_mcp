"""
Activity analysis via FIT file parsing for Garmin Connect MCP Server

Exposes data not available through the REST API:
- DI2 / electronic shifting events (gear combinations, cadence at shift, shift quality, terrain)
- Advanced cycling dynamics (platform center offset, power phase, left/right balance per record)
- Full per-second time series (power, cadence, HR, speed, altitude, GPS)
- Power Duration Curve (best mean maximal power at key durations)
- Climb detection with VAM, grade analysis, W/kg
- HR drift / cardiac drift (aerobic decoupling)
- Temperature correlation with HR and power
- Variability Index per session and lap
"""
import datetime
import gzip
import io
import json
import math
import os
import zipfile
from typing import Any, Dict, List, Literal, Optional, Tuple, Union

from garmin_mcp.activity_management import sanitize_lap_distance
from garmin_mcp.ids import numeric_id

try:
    import fitparse
    from fitparse.profile import FIELD_TYPES as FIT_FIELD_TYPES
    FITPARSE_AVAILABLE = True
except ImportError:
    FIT_FIELD_TYPES = {}
    FITPARSE_AVAILABLE = False

# The garmin_client will be set by the main file
garmin_client = None


def configure(client):
    """Configure the module with the Garmin client instance"""
    global garmin_client
    garmin_client = client


# ---------------------------------------------------------------------------
# FIT decoding helpers
# ---------------------------------------------------------------------------

def _decode_gear_change(data: int) -> dict:
    """Decode a packed gear_change_data uint32 from a Di2 shift event.

    The FIT profile packs gear information as:
      bits 0-7:   rear gear number (1 = smallest/hardest cog)
      bits 8-15:  rear gear teeth count
      bits 16-23: front gear number (1 = inner/small ring)
      bits 24-31: front gear teeth count
    """
    rear_gear_num = data & 0xFF
    rear_teeth = (data >> 8) & 0xFF
    front_gear_num = (data >> 16) & 0xFF
    front_teeth = (data >> 24) & 0xFF
    return {
        "rear_gear_num": rear_gear_num,
        "front_gear_num": front_gear_num,
        "rear_teeth": rear_teeth if rear_teeth > 0 else None,
        "front_teeth": front_teeth if front_teeth > 0 else None,
    }


def _decode_left_right_balance(value, *, per_record: bool = False) -> Optional[float]:
    """Decode a FIT left_right_balance value to left power percentage.

    Session and lap messages use the uint16 left_right_balance_100 type
    (bit 15 = right, low 14 bits = percent x 100). Record messages use the
    uint8 left_right_balance type (bit 7 = right, low 7 bits = whole percent).
    When the right bit is set the percentage is the right leg's share.
    """
    if value is None:
        return None
    try:
        int_val = int(value)
    except (TypeError, ValueError):
        return None
    if per_record:
        right_dominant = bool(int_val & 0x80)
        pct = float(int_val & 0x7F)
    else:
        right_dominant = bool(int_val & 0x8000)
        pct = (int_val & 0x3FFF) / 100.0
    if pct > 100:
        return None
    if right_dominant:
        return round(100.0 - pct, 1)
    return round(pct, 1)


def _get_field(message, *names):
    """Get the first matching field value from a FIT message."""
    for name in names:
        field = message.get_value(name)
        if field is not None:
            return field
    return None


def _semicircles_to_degrees(value) -> Optional[float]:
    """Convert FIT semicircle coordinates to decimal degrees."""
    if value is None:
        return None
    return round(value * (180.0 / 2**31), 6)


# ---------------------------------------------------------------------------
# Extraction helpers
# ---------------------------------------------------------------------------

def _extract_fit_bytes(raw: bytes) -> bytes:
    """Extract raw FIT bytes from whatever Garmin's download endpoint returns.

    Garmin's ORIGINAL format download returns a ZIP archive containing one or
    more .fit files. Handle that, plus fall back for gzip and raw FIT.
    """
    if raw[:2] == b'PK':
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            fit_names = [n for n in zf.namelist() if n.lower().endswith('.fit')]
            if not fit_names:
                raise ValueError("ZIP archive contains no .fit files")
            return zf.read(fit_names[0])

    if raw[:2] == b'\x1f\x8b':
        return gzip.decompress(raw)

    return raw


def _json_safe_fit_value(value: Any) -> Any:
    """Convert a decoded FIT value to a lossless, JSON-safe representation."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {
            "encoding": "hex",
            "value": bytes(value).hex(),
        }
    if isinstance(value, (list, tuple)):
        return [_json_safe_fit_value(item) for item in value]
    if isinstance(value, dict):
        return {
            str(key): _json_safe_fit_value(item)
            for key, item in value.items()
        }

    # fitparse commonly returns datetime/date values. isoformat retains more
    # information than str() for values with timezone or sub-second precision.
    isoformat = getattr(value, "isoformat", None)
    if callable(isoformat):
        try:
            return isoformat()
        except (TypeError, ValueError):
            pass

    # Enum-like values and Decimal both expose useful string forms. FIT values
    # outside the normal scalar/container types are rare, but must not make an
    # otherwise valid activity impossible to inspect.
    return str(value)


def _fit_field_definition_number(field: Any) -> Optional[int]:
    """Return a FIT field definition number across fitparse object versions."""
    field_def = getattr(field, "field_def", None)
    for candidate in (field, field_def):
        if candidate is None:
            continue
        for attr in ("def_num", "field_def_num", "field_definition_number"):
            value = getattr(candidate, attr, None)
            if isinstance(value, int):
                return value
    return None


# Garmin FIT SDK profile fields that fitparse 1.2.0's bundled profile predates,
# keyed by (message name, field definition number): (name, scale, units).
# Checked against the garmin-fit-sdk 21.218 profile.
_FIT_PROFILE_ADDITIONS = {
    ("record", 108): ("enhanced_respiration_rate", 100, "Breaths/min"),
    ("device_info", 32): ("battery_level", 1, "%"),
    ("session", 38): ("end_position_lat", 1, "semicircles"),
    ("session", 39): ("end_position_long", 1, "semicircles"),
    ("session", 110): ("sport_profile_name", 1, None),
    ("session", 168): ("training_load_peak", 65536, None),
    ("session", 169): ("enhanced_avg_respiration_rate", 100, "Breaths/min"),
    ("session", 170): ("enhanced_max_respiration_rate", 100, "Breaths/min"),
    ("session", 180): ("enhanced_min_respiration_rate", 100, "Breaths/min"),
    ("session", 192): ("workout_feel", 1, None),
    ("session", 193): ("workout_rpe", 1, None),
    ("session", 196): ("metabolic_calories", 1, "kcal"),
    ("session", 211): ("avg_grade_adjusted_speed", 1000, "m/s"),
}


# Undocumented Garmin fields identified by comparing live activities with
# Garmin Connect, keyed like _FIT_PROFILE_ADDITIONS. Garmin can move
# undocumented fields between firmware versions, so each mapping records the
# creator devices (garmin_product, firmware) it was checked on. "confirmed"
# mappings match a Garmin Connect value; "likely" ones rest on how the field
# behaves. Both rename the field. "candidate" mappings keep unknown_<n> and
# are only reported as a candidate_name.
_FENIX_8_FW_24_13 = {"garmin_product": 4536, "software_version": 24.13}
_FENIX_8_FW_24_14 = {"garmin_product": 4536, "software_version": 24.14}  # beta
_FENIX_8_BOTH = [_FENIX_8_FW_24_13, _FENIX_8_FW_24_14]

def _details_match(
    name: str,
    key: str,
    units: Optional[str],
    activities: str,
    scale: int = 1,
    confirmed_on: Optional[List[dict]] = None,
) -> dict:
    """Spec for a record field equal to a Connect activity details series."""
    spec = {
        "name": name,
        "confidence": "confirmed",
        "evidence": (
            f"Equals Connect activity details {key} at every timestamp on "
            f"{activities}."
        ),
        "confirmed_on": confirmed_on or [_FENIX_8_FW_24_13],
    }
    if units is not None:
        spec["units"] = units
    if scale != 1:
        spec["scale"] = scale
    return spec


# Activities the timestamp-aligned checks ran on (get_activity_details).
_ALL_FOUR = "four activities (2026-10-26, 10-28, 10-30, 10-31)"
_OUTDOOR_THREE = "three outdoor runs (2026-10-28, 10-30, 10-31)"
_THREE_WITH_STEP_SPEED_LOSS = "three runs (2026-10-26, 10-30, 10-31)"
_ALL_FOUR_AND_TREADMILL = (
    _ALL_FOUR + " on fw 24.13 and a treadmill run on fw 24.14 (2026-11-01)"
)
_ALL_FOUR_AND_ALL_THREE = (
    _ALL_FOUR + " on fw 24.13 and three activities on fw 24.14 (2026-11-01)"
)


_FIT_OBSERVED_FIELDS = {
    ("record", 90): _details_match(
        "performance_condition",
        "directPerformanceCondition",
        None,
        _OUTDOOR_THREE,
    ),
    ("record", 137): _details_match(
        "potential_stamina",
        "directPotentialStamina",
        "percent",
        _ALL_FOUR_AND_TREADMILL,
        confirmed_on=_FENIX_8_BOTH,
    ),
    ("record", 138): _details_match(
        "available_stamina",
        "directAvailableStamina",
        "percent",
        _ALL_FOUR_AND_TREADMILL,
        confirmed_on=_FENIX_8_BOTH,
    ),
    ("record", 140): _details_match(
        "grade_adjusted_speed",
        "directGradeAdjustedSpeed",
        "m/s",
        _OUTDOOR_THREE,
        scale=1000,
    ),
    ("record", 143): _details_match(
        "body_battery",
        "directBodyBattery",
        "percent",
        _ALL_FOUR_AND_ALL_THREE,
        confirmed_on=_FENIX_8_BOTH,
    ),
    ("record", 146): _details_match(
        "step_speed_loss",
        "directStepSpeedLoss",
        "m/s",
        _THREE_WITH_STEP_SPEED_LOSS,
        scale=10000,
    ),
    ("record", 147): _details_match(
        "step_speed_loss_percent",
        "directStepSpeedLossPercent",
        "percent",
        _THREE_WITH_STEP_SPEED_LOSS,
        scale=100,
    ),
    ("record", 136): {
        "name": "wrist_heart_rate",
        "units": "bpm",
        "confidence": "confirmed",
        "evidence": (
            "Equals heart_rate on every sample recorded without a strap "
            "(3,121 on 2026-10-28, 597 on 10-26, 305 on an 11-01 test with "
            "no strap nearby), is absent on an 11-01 test with wrist heart "
            "rate turned off, and differs from strap heart_rate while both "
            "are on."
        ),
        "confirmed_on": _FENIX_8_BOTH,
    },
    ("record", 144): {
        "name": "strap_heart_rate",
        "units": "bpm",
        "confidence": "confirmed",
        "evidence": (
            "Equals heart_rate on every sample of an 11-01 test with wrist "
            "heart rate turned off and an HRM 600 (fw 5.2) on, and on 99% "
            "of samples with both on. Stops when the strap drops while "
            "wrist_heart_rate continues (2026-10-26) and is absent without "
            "a strap (10-28, 11-01)."
        ),
        "confirmed_on": _FENIX_8_BOTH,
    },
    # Message 140 is not in the FIT SDK; a Garmin forum post describes it as
    # Firstbeat post-activity metrics. Matched against the Connect summary
    # on five activities on fw 24.13 (2026-10-22 to 10-31) and three on fw
    # 24.14 (11-01).
    ("unknown_140", 37): {
        "name": "training_load",
        "scale": 65536,
        "confidence": "confirmed",
        "evidence": (
            "Equals Connect activityTrainingLoad on eight activities "
            "(2026-10-22 to 11-01, 0.13 to 220.5)."
        ),
        "confirmed_on": _FENIX_8_BOTH,
    },
    ("unknown_140", 3): {
        "name": "aerobic_training_load",
        "scale": 65536,
        "confidence": "likely",
        "evidence": (
            "Adds with unknown_38 to training_load on eight activities; "
            "equals it when anaerobic training effect is 0. Connect has no "
            "per-activity split to confirm it."
        ),
        "confirmed_on": _FENIX_8_BOTH,
    },
    ("unknown_140", 38): {
        "name": "anaerobic_training_load",
        "scale": 65536,
        "confidence": "likely",
        "evidence": (
            "Adds with unknown_3 to training_load; nonzero (32.2) only on "
            "2026-10-28, the one run with anaerobic training effect."
        ),
        "confirmed_on": _FENIX_8_BOTH,
    },
    ("unknown_140", 4): {
        "name": "aerobic_training_effect",
        "scale": 10,
        "confidence": "confirmed",
        "evidence": "Equals Connect trainingEffect on eight activities.",
        "confirmed_on": _FENIX_8_BOTH,
    },
    ("unknown_140", 17): {
        "name": "final_performance_condition",
        "confidence": "confirmed",
        "evidence": (
            "Equals the last record performance_condition on four outdoor "
            "runs; 0 on a treadmill run without one."
        ),
        "confirmed_on": [_FENIX_8_FW_24_13],
    },
    ("unknown_140", 20): {
        "name": "anaerobic_training_effect",
        "scale": 10,
        "confidence": "confirmed",
        "evidence": (
            "Equals Connect anaerobicTrainingEffect on eight activities, "
            "including 2.1 on 2026-10-28."
        ),
        "confirmed_on": _FENIX_8_BOTH,
    },
    ("unknown_140", 7): {
        "name": "vo2max",
        "confidence": "candidate",
        "evidence": (
            "Raw x 3.5 / 65536 tracks Connect vo2MaxPreciseValue (40.2 to "
            "40.8) but runs 0.25 to 0.35 low on four runs."
        ),
        "confirmed_on": [_FENIX_8_FW_24_13],
    },
    ("session", 205): {
        "name": "begin_potential_stamina",
        "units": "percent",
        "confidence": "confirmed",
        "evidence": "Equals Connect beginPotentialStamina on seven activities.",
        "confirmed_on": _FENIX_8_BOTH,
    },
    ("session", 206): {
        "name": "end_potential_stamina",
        "units": "percent",
        "confidence": "confirmed",
        "evidence": "Equals Connect endPotentialStamina on seven activities.",
        "confirmed_on": _FENIX_8_BOTH,
    },
    ("session", 207): {
        "name": "min_available_stamina",
        "units": "percent",
        "confidence": "confirmed",
        "evidence": (
            "Equals Connect minAvailableStamina on seven activities, "
            "including 2026-10-28 where it (67) differs from end potential "
            "(77)."
        ),
        "confirmed_on": _FENIX_8_BOTH,
    },
    ("session", 215): {
        "name": "begin_body_battery",
        "confidence": "confirmed",
        "evidence": (
            "Equals the first record body_battery; end minus begin equals "
            "Connect differenceBodyBattery on seven activities."
        ),
        "confirmed_on": _FENIX_8_BOTH,
    },
    ("session", 216): {
        "name": "end_body_battery",
        "confidence": "confirmed",
        "evidence": (
            "Equals the last record body_battery; end minus begin equals "
            "Connect differenceBodyBattery on seven activities."
        ),
        "confirmed_on": _FENIX_8_BOTH,
    },
}


def _fit_field_spec(field: Any, message: Any) -> Optional[Dict[str, Any]]:
    """Return the newer-profile or observed definition of an unknown field."""
    if message is None:
        return None
    name = getattr(field, "name", None)
    if name and not str(name).startswith("unknown"):
        return None
    return _fit_field_spec_for_key((
        str(getattr(message, "name", None) or "").lower(),
        _fit_field_definition_number(field),
    ))


def _fit_field_spec_for_key(key: tuple) -> Optional[Dict[str, Any]]:
    """Return the definition for a (message name, definition number) key."""
    if key in _FIT_PROFILE_ADDITIONS:
        name, scale, units = _FIT_PROFILE_ADDITIONS[key]
        return {
            "name": name,
            "scale": scale,
            "units": units,
            "confidence": "fit_sdk",
            "evidence": "Garmin FIT SDK profile.",
        }
    return _FIT_OBSERVED_FIELDS.get(key)


def _fit_field_alias(field: Any, message: Any) -> Optional[Dict[str, Any]]:
    """Return the spec of a field that is renamed rather than a candidate."""
    spec = _fit_field_spec(field, message)
    if spec is None or spec["confidence"] == "candidate":
        return None
    return spec


def _fit_field_name(field: Any, message: Any = None) -> str:
    """Return a field's FIT name, naming newer-profile and unknown fields."""
    alias = _fit_field_alias(field, message)
    if alias is not None:
        return alias["name"]
    name = getattr(field, "name", None)
    if name:
        return str(name)
    definition_number = _fit_field_definition_number(field)
    return (
        f"unknown_{definition_number}"
        if definition_number is not None
        else "unknown"
    )


def _fit_profile_label(value: Any, raw_value: Any, values: Any) -> Any:
    """Resolve one FIT enum label from either decoded or raw profile values."""
    if not isinstance(values, dict):
        return None

    for candidate in (raw_value, value):
        # FIT profile enum keys are numeric codes. fitparse may also expose the
        # already-decoded string label; container values are handled by the
        # caller and must not be used as dictionary keys.
        if not isinstance(candidate, (int, str)):
            continue
        if candidate in values:
            return values[candidate]

    # fitparse renders known enum values before exposing FieldData.value. Keep
    # that decoded label rather than requiring consumers to reverse-map it.
    if isinstance(value, str) and value in values.values():
        return value
    return None


def _map_fit_profile_values(
    value: Any,
    raw_value: Any,
    values: Any,
) -> tuple[bool, Any]:
    """Map scalar/array FIT values through profile labels when possible."""
    value_is_sequence = isinstance(value, (list, tuple))
    raw_is_sequence = isinstance(raw_value, (list, tuple))
    if not value_is_sequence and not raw_is_sequence:
        mapped = _fit_profile_label(value, raw_value, values)
        return mapped is not None, mapped

    decoded_values = list(value) if value_is_sequence else [value]
    raw_values = list(raw_value) if raw_is_sequence else [raw_value]
    value_count = max(len(decoded_values), len(raw_values))
    mapped_values = []
    for index in range(value_count):
        decoded_item = decoded_values[index] if index < len(decoded_values) else None
        raw_item = raw_values[index] if index < len(raw_values) else None
        mapped_values.append(_fit_profile_label(decoded_item, raw_item, values))
    return any(item is not None for item in mapped_values), mapped_values


_FIT_CONTEXTUAL_ENUM_FIELDS = {
    # FIT stores exercise-name values as uint16 because their enum type depends
    # on a sibling exercise category. These are standard FIT profile messages,
    # not Garmin Connect API fields.
    ("set", "category_subtype"): (
        "category",
        "exercise_category",
        "{selector}_exercise_name",
    ),
    ("exercise_title", "exercise_name"): (
        "exercise_category",
        "exercise_category",
        "{selector}_exercise_name",
    ),
}


def _contextual_fit_value_names(field: Any, message: Any) -> tuple[bool, Any]:
    """Resolve standard FIT enums whose type depends on a sibling field."""
    if message is None:
        return False, None

    message_name = str(getattr(message, "name", None) or "").lower()
    field_name = str(getattr(field, "name", None) or "").lower()
    context = _FIT_CONTEXTUAL_ENUM_FIELDS.get(
        (message_name, field_name)
    )
    if context is None:
        return False, None
    selector_field_name, selector_type_name, value_type_template = context

    selector_field = next(
        (
            candidate
            for candidate in getattr(message, "fields", [])
            if str(getattr(candidate, "name", None) or "").lower()
            == selector_field_name
        ),
        None,
    )
    if selector_field is None:
        return False, None

    selector_type = FIT_FIELD_TYPES.get(selector_type_name)
    selector_values = getattr(selector_type, "values", {})
    selectors = getattr(selector_field, "value", None)
    raw_selectors = getattr(selector_field, "raw_value", None)
    has_selector_names, selector_names = _map_fit_profile_values(
        selectors,
        raw_selectors,
        selector_values,
    )
    if not has_selector_names:
        return False, None

    subtypes = getattr(field, "value", None)
    raw_subtypes = getattr(field, "raw_value", None)
    subtype_is_sequence = isinstance(subtypes, (list, tuple))
    raw_subtype_is_sequence = isinstance(raw_subtypes, (list, tuple))
    if not isinstance(selector_names, list):
        selector_names = [selector_names]
    if not subtype_is_sequence:
        subtypes = [subtypes]
    else:
        subtypes = list(subtypes)
    if not raw_subtype_is_sequence:
        raw_subtypes = [raw_subtypes]
    else:
        raw_subtypes = list(raw_subtypes)

    subtype_names: List[Optional[str]] = []
    value_count = max(len(subtypes), len(raw_subtypes))
    for index in range(value_count):
        subtype = subtypes[index] if index < len(subtypes) else None
        raw_subtype = raw_subtypes[index] if index < len(raw_subtypes) else None
        selector_name = (
            selector_names[index] if index < len(selector_names) else None
        )
        subtype_type = FIT_FIELD_TYPES.get(
            value_type_template.format(selector=selector_name)
        )
        subtype_values = getattr(subtype_type, "values", {})
        subtype_names.append(_fit_profile_label(subtype, raw_subtype, subtype_values))

    has_names = any(name is not None for name in subtype_names)
    if not subtype_is_sequence and not raw_subtype_is_sequence:
        return has_names, subtype_names[0] if subtype_names else None
    return has_names, subtype_names


def _serialize_fit_field(field: Any, message: Any = None) -> Dict[str, Any]:
    """Serialize one fitparse FieldData without curating fields by sport."""
    definition_number = _fit_field_definition_number(field)
    value = getattr(field, "value", None)
    units = getattr(field, "units", None)
    spec = _fit_field_spec(field, message)
    alias = _fit_field_alias(field, message)
    if alias is not None:
        units = alias.get("units", units)
        scale = alias.get("scale", 1)
        # fitparse leaves unknown fields unscaled.
        if (
            scale != 1
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
        ):
            value = value / scale

    # fitparse decodes FIT date_time fields as naive UTC datetimes. Label them,
    # so they can't be read as local time. local_date_time fields
    # (local_timestamp) are the watch's wall clock and stay unlabeled.
    if (
        isinstance(value, datetime.datetime)
        and value.tzinfo is None
        and getattr(getattr(field, "type", None), "name", None) == "date_time"
    ):
        value = value.replace(tzinfo=datetime.timezone.utc)
    serialized: Dict[str, Any] = {
        "name": _fit_field_name(field, message),
        "value": _json_safe_fit_value(value),
    }
    if spec is not None and definition_number is not None:
        raw_name = f"unknown_{definition_number}"
        if alias is not None:
            serialized["raw_name"] = raw_name
            serialized["alias_confidence"] = alias["confidence"]
        else:
            serialized["candidate_name"] = spec["name"]

    if units is not None:
        serialized["units"] = str(units)
    if definition_number is not None:
        serialized["definition_number"] = definition_number

    for source_attr, output_key in (
        ("base_type", "base_type"),
        ("type", "profile_type"),
    ):
        metadata = getattr(field, source_attr, None)
        metadata_name = getattr(metadata, "name", None)
        if isinstance(metadata_name, str):
            serialized[output_key] = metadata_name

    field_type = getattr(field, "field_type", None)
    if isinstance(field_type, str):
        serialized["field_type"] = field_type

    value = getattr(field, "value", None)
    raw_value = getattr(field, "raw_value", None)
    profile_values = getattr(getattr(field, "type", None), "values", None)
    has_value_names, value_names = _map_fit_profile_values(
        value,
        raw_value,
        profile_values,
    )
    if not has_value_names:
        has_value_names, value_names = _contextual_fit_value_names(field, message)
    if has_value_names:
        serialized[
            "value_names" if isinstance(value_names, list) else "value_name"
        ] = value_names

    # Retain the pre-scaled profile value as well as the decoded/scaled value.
    # This matters when profiles change or a consumer needs to audit decoding.
    if hasattr(field, "raw_value"):
        serialized["raw_value"] = _json_safe_fit_value(field.raw_value)

    return serialized


def _fit_global_message_number(message: Any) -> Optional[int]:
    """Return a message's global FIT profile number when the decoder exposes it."""
    candidates = [
        message,
        getattr(message, "definition", None),
        getattr(message, "_definition", None),
    ]
    for candidate in candidates:
        if candidate is None:
            continue
        for attr in ("mesg_num", "global_mesg_num", "global_message_number"):
            value = getattr(candidate, attr, None)
            if isinstance(value, int):
                return value
    return None


# Every get_activity_fit_messages response stays under this many characters so
# a large page cannot exceed what MCP clients accept in one tool result.
FIT_MESSAGES_MAX_RESPONSE_CHARS = 1_000_000

FitMessagesFormat = Literal["verbose", "compact", "columnar", "device_summary"]


def _dump_fit_messages_result(
    result: Dict[str, Any], output_format: str
) -> str:
    """Serialize a FIT messages result; only verbose output is indented."""
    if output_format == "verbose":
        return json.dumps(result, indent=2, ensure_ascii=False)
    return json.dumps(result, separators=(",", ":"), ensure_ascii=False)


def _compact_fit_fields(fields: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Map serialized fields to {name: value}, dropping null values.

    A repeated name keeps its first value; later ones are keyed
    name@definition_number so no decoded value is lost.
    """
    compact: Dict[str, Any] = {}
    for field in fields:
        if field["value"] is None:
            continue
        key = field["name"]
        if key in compact:
            key = f"{key}@{field.get('definition_number')}"
        compact[key] = field["value"]
    return compact


def _estimated_message_chars(message: Dict[str, Any], output_format: str) -> int:
    """Estimate one message's contribution to the dumped response."""
    if output_format == "verbose":
        text = json.dumps(message, indent=2, ensure_ascii=False)
        # Messages sit two levels deep in the indented response.
        return len(text) + 4 * (text.count("\n") + 1) + 2
    if output_format == "columnar":
        # Each value appears once in its column; keys appear once per page.
        return sum(
            len(json.dumps(value, ensure_ascii=False)) + 1
            for value in message["fields"].values()
        ) + len(str(message["message_index"])) + 1
    return len(
        json.dumps(message, separators=(",", ":"), ensure_ascii=False)
    ) + 1


def _columnar_fit_messages(messages: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Pivot compact messages into per-type column arrays.

    The message_index column is the message's position in the file; a FIT
    message_index field (definition 254, e.g. on laps) is keyed
    message_index@254 so the two cannot share a column.
    """
    columns: Dict[str, Dict[str, List[Any]]] = {}
    for message in messages:
        table = columns.setdefault(message["type"], {"message_index": []})
        row_count = len(table["message_index"])
        table["message_index"].append(message["message_index"])
        for name, value in message["fields"].items():
            if name == "message_index":
                name = "message_index@254"
            column = table.setdefault(name, [None] * row_count)
            column.append(value)
        for column in table.values():
            if len(column) == row_count:
                column.append(None)
    return columns


def _fit_creator_device(fit_messages: List[Any]) -> Optional[Dict[str, Any]]:
    """Return the recording device's product and firmware from device_info."""
    for message in fit_messages:
        if str(getattr(message, "name", None) or "") != "device_info":
            continue
        values = {
            getattr(field, "name", None): getattr(field, "value", None)
            for field in getattr(message, "fields", [])
        }
        if values.get("device_index") in ("creator", 0):
            return {
                "garmin_product": values.get("garmin_product"),
                "software_version": values.get("software_version"),
            }
    return None


def _describe_fit_field_alias(
    spec: Dict[str, Any],
    raw_name: str,
    creator: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Describe one alias or candidate for the response's field_aliases."""
    description: Dict[str, Any] = {
        "raw": raw_name,
        "confidence": spec["confidence"],
        "evidence": spec["evidence"],
    }
    if spec["confidence"] == "candidate":
        description["candidate_name"] = spec["name"]
    if "confirmed_on" in spec:
        description["confirmed_on"] = spec["confirmed_on"]
        description["unconfirmed_firmware"] = creator not in spec["confirmed_on"]
    return description


# Garmin products seen on the account this summary was built against; others
# are reported by number only.
_GARMIN_PRODUCT_NAMES = {1570: "tempe", 4536: "fenix 8", 4607: "HRM 600"}

# device_info.device_type is ble_device_type when source_type is
# bluetooth_low_energy (Garmin FIT SDK profile 21.223). fitparse's profile
# predates the subfield and leaves the number.
_FIT_BLE_DEVICE_TYPES = {
    0: "connected_gps",
    1: "heart_rate",
    2: "bike_power",
    3: "bike_speed_cadence",
    4: "bike_speed",
    5: "bike_cadence",
    6: "footpod",
    7: "bike_trainer",
}

# With wrist heart rate off, a fenix 8 rewrote the strap's device_info every
# 1 to 3 seconds; announcements this close together are one connection.
_FIT_SENSOR_STREAM_GAP_S = 3


def _fit_sensor_serial(values: Dict[str, Any]) -> Any:
    """Return a device_info serial number, or None if it is a placeholder.

    The same per-second stream gave the strap serials with only the top
    three bits set (0x20000000 to 0xE0000000) between real ones.
    """
    serial = values.get("serial_number")
    if isinstance(serial, int) and serial & 0x1FFFFFFF == 0:
        return None
    return serial


def _count_fit_connects(timestamps: List[Any]) -> int:
    """Count runs of announcements more than a stream gap apart."""
    connects = 0
    previous = None
    for timestamp in timestamps:
        if (
            previous is None
            or not isinstance(timestamp, datetime.datetime)
            or not isinstance(previous, datetime.datetime)
            or (timestamp - previous).total_seconds() > _FIT_SENSOR_STREAM_GAP_S
        ):
            connects += 1
        previous = timestamp
    return connects


def _fit_message_values(message: Any) -> Dict[str, Any]:
    """Map a message's field names (aliases included) to their first value."""
    values: Dict[str, Any] = {}
    for field in getattr(message, "fields", []):
        values.setdefault(
            _fit_field_name(field, message), getattr(field, "value", None)
        )
    return values


def _summarize_fit_heart_rate(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Count heart_rate and strap-only HR samples across the record stream."""
    start = next(
        (r["timestamp"] for r in records if r.get("timestamp") is not None),
        None,
    )
    strap = [r for r in records if r.get("strap_heart_rate") is not None]
    summary: Dict[str, Any] = {
        "records": len(records),
        "heart_rate_samples": sum(
            r.get("heart_rate") is not None for r in records
        ),
        "strap_heart_rate_samples": len(strap),
    }
    if strap:
        summary["strap_matches_heart_rate"] = sum(
            r["strap_heart_rate"] == r.get("heart_rate") for r in strap
        )
        if start is not None and isinstance(start, datetime.datetime):
            elapsed = [
                int((r["timestamp"] - start).total_seconds())
                for r in strap
                if isinstance(r.get("timestamp"), datetime.datetime)
            ]
            if elapsed:
                summary["strap_first_elapsed_s"] = elapsed[0]
                summary["strap_last_elapsed_s"] = elapsed[-1]
    return summary


def _fit_watch_utc_offset(fit_messages: List[Any]) -> Optional[datetime.timedelta]:
    """The watch's UTC offset, from the activity message, or None.

    FIT timestamps are UTC. The activity message also carries
    local_timestamp, the watch's wall clock at the same instant, so their
    difference is the offset the watch was using when the activity ended.
    It is rounded to the minute and must be a real-world offset (within
    -12:00..+14:00), otherwise it is treated as unknown.
    """
    for message in fit_messages:
        if str(getattr(message, "name", None) or "") != "activity":
            continue
        values = _fit_message_values(message)
        utc = values.get("timestamp")
        local = values.get("local_timestamp")
        if not isinstance(utc, datetime.datetime) or not isinstance(
            local, datetime.datetime
        ):
            continue
        if utc.tzinfo is not None or local.tzinfo is not None:
            continue
        minutes = round((local - utc).total_seconds() / 60)
        if -12 * 60 <= minutes <= 14 * 60:
            return datetime.timedelta(minutes=minutes)
    return None


def _format_utc_offset(offset: datetime.timedelta) -> str:
    minutes = int(offset.total_seconds() // 60)
    sign = "-" if minutes < 0 else "+"
    hours, mins = divmod(abs(minutes), 60)
    return f"{sign}{hours:02d}:{mins:02d}"


def _fit_zoned_times(
    name: str, value: Any, watch_offset: Optional[datetime.timedelta]
) -> Dict[str, Any]:
    """name_gmt (UTC) and, when the watch offset is known, name_local.

    Both are ISO 8601 with an explicit offset. A value that isn't a naive
    FIT datetime is passed through under name_gmt unchanged.
    """
    if not isinstance(value, datetime.datetime) or value.tzinfo is not None:
        return {f"{name}_gmt": _json_safe_fit_value(value)}
    utc = value.replace(tzinfo=datetime.timezone.utc)
    times = {f"{name}_gmt": utc.isoformat()}
    if watch_offset is not None:
        times[f"{name}_local"] = utc.astimezone(
            datetime.timezone(watch_offset)
        ).isoformat()
    return times


def _summarize_fit_devices(
    fit_messages: List[Any], creator: Optional[Dict[str, Any]]
) -> Dict[str, Any]:
    """Summarize external sensors from device_info, one row per channel.

    A row is one serial number on one source (ANT+, BLE) as one sensor type.
    The watch writes device_info for every sensor at the start and end of an
    activity and again whenever a sensor connects, so a sensor's connects are
    its distinct device_info timestamps outside the closing burst, with
    announcements a few seconds apart counted once. Rows are
    not merged: a strap that reports over several channels or serials shows
    as several rows, with a note.
    """
    device_infos = [
        _fit_message_values(message)
        for message in fit_messages
        if str(getattr(message, "name", None) or "") == "device_info"
    ]
    creator_timestamps = [
        values.get("timestamp")
        for values in device_infos
        if values.get("device_index") in ("creator", 0)
    ]
    # Only a second creator burst marks the end of the activity.
    end_timestamp = creator_timestamps[-1] if len(creator_timestamps) > 1 else None

    def sensor_type(values: Dict[str, Any]) -> Any:
        for name in ("antplus_device_type", "ble_device_type", "device_type"):
            value = values.get(name)
            if value is None:
                continue
            if (
                values.get("source_type") == "bluetooth_low_energy"
                and isinstance(value, int)
                and not isinstance(value, bool)
            ):
                return _FIT_BLE_DEVICE_TYPES.get(value, value)
            return value
        return None

    external = [
        values for values in device_infos
        if values.get("source_type") not in (None, "local")
    ]
    # Some ANT+ announcements omit the serial; take it from the same channel.
    serial_by_channel: Dict[tuple, Any] = {}
    for values in external:
        channel = (
            values.get("device_index"),
            values.get("source_type"),
            sensor_type(values),
        )
        if _fit_sensor_serial(values) is not None:
            serial_by_channel.setdefault(channel, _fit_sensor_serial(values))

    rows: Dict[tuple, Dict[str, Any]] = {}
    for values in external:
        kind = sensor_type(values)
        source = values.get("source_type")
        serial = _fit_sensor_serial(values)
        if serial is None:
            serial = serial_by_channel.get(
                (values.get("device_index"), source, kind)
            )
        row = rows.setdefault((serial, source, kind), {
            "serial_number": serial,
            "source_type": source,
            "sensor_type": kind,
            "device_indexes": [],
            "timestamps": [],
            "battery_status": [],
            "battery_level": [],
        })
        product = values.get("garmin_product") or values.get("product")
        if product is not None:
            row["product"] = product
            if product in _GARMIN_PRODUCT_NAMES:
                row["product_name"] = _GARMIN_PRODUCT_NAMES[product]
        for name in ("manufacturer", "software_version"):
            if values.get(name) is not None:
                row[name] = values[name]
        if values.get("device_index") not in row["device_indexes"]:
            row["device_indexes"].append(values.get("device_index"))
        if values.get("timestamp") not in row["timestamps"]:
            row["timestamps"].append(values.get("timestamp"))
        for name in ("battery_status", "battery_level"):
            if values.get(name) is not None:
                row[name].append(values[name])

    watch_offset = _fit_watch_utc_offset(fit_messages)

    sensors = []
    for row in rows.values():
        timestamps = row.pop("timestamps")
        connects = [t for t in timestamps if t != end_timestamp]
        for name, value in (("first_seen", timestamps[0]), ("last_seen", timestamps[-1])):
            row.update(_fit_zoned_times(name, value, watch_offset))
        row["connects"] = _count_fit_connects(connects)
        row["reconnects"] = max(row["connects"] - 1, 0)
        if end_timestamp is not None:
            row["present_at_end"] = end_timestamp in timestamps
        for name in ("battery_status", "battery_level"):
            readings = row.pop(name)
            if readings:
                row[f"{name}_first"] = readings[0]
                row[f"{name}_last"] = readings[-1]
        sensors.append(row)

    notes = []
    sources_by_serial: Dict[Any, set] = {}
    serials_by_product: Dict[Any, set] = {}
    for row in sensors:
        if row["serial_number"] is None:
            continue
        sources_by_serial.setdefault(row["serial_number"], set()).add(
            f"{row['source_type']}/{row['sensor_type']}"
        )
        if "product" in row:
            serials_by_product.setdefault(row["product"], set()).add(
                row["serial_number"]
            )
    for row in sensors:
        if row["serial_number"] is not None and len(row["device_indexes"]) > 1:
            notes.append(
                f"Serial {row['serial_number']} reports on device indexes "
                f"{', '.join(str(i) for i in row['device_indexes'])} "
                f"({row['source_type']}/{row['sensor_type']})."
            )
    for serial, sources in sources_by_serial.items():
        if len(sources) > 1:
            notes.append(
                f"Serial {serial} reports on {len(sources)} channels: "
                f"{', '.join(sorted(sources))}."
            )
    for product, serials in serials_by_product.items():
        if len(serials) > 1:
            name = _GARMIN_PRODUCT_NAMES.get(product, f"product {product}")
            notes.append(
                f"{name} reports {len(serials)} serial numbers "
                f"({', '.join(str(s) for s in sorted(serials))}); one physical "
                "device can announce more than one."
            )

    summary: Dict[str, Any] = {"sensors": sensors}
    if watch_offset is not None:
        summary["watch_utc_offset"] = _format_utc_offset(watch_offset)
    if creator is not None:
        summary["creator"] = {
            **creator,
            "product_name": _GARMIN_PRODUCT_NAMES.get(creator["garmin_product"]),
        }
    records = [
        _fit_message_values(message)
        for message in fit_messages
        if str(getattr(message, "name", None) or "") == "record"
    ]
    if records:
        summary["heart_rate"] = _summarize_fit_heart_rate(records)
    if notes:
        summary["notes"] = notes
    field_aliases = {}
    for message_name, definition_number in (("device_info", 32), ("record", 144)):
        spec = _fit_field_spec_for_key((message_name, definition_number))
        field_aliases[f"{message_name}.{spec['name']}"] = _describe_fit_field_alias(
            spec, f"unknown_{definition_number}", creator
        )
    summary["field_aliases"] = field_aliases
    return summary


def _parse_fit_messages(
    raw: bytes,
    *,
    message_types: Optional[List[str]] = None,
    include_records: bool = False,
    message_offset: int = 0,
    message_limit: int = 1000,
    fields: Optional[List[str]] = None,
    output_format: FitMessagesFormat = "verbose",
    max_response_chars: int = FIT_MESSAGES_MAX_RESPONSE_CHARS,
    every_n: int = 1,
) -> Dict[str, Any]:
    """Parse all FIT messages/fields with safe high-frequency pagination.

    Non-record messages are never curated: every message and every field
    emitted by fitparse is returned. The high-frequency ``record`` stream is
    counted but omitted by default. Other message types with more than 100
    instances are also inventoried but omitted from unfiltered default results.
    Explicitly filtered results use general pagination so a long activity
    cannot accidentally exceed MCP result limits. A page also ends early once
    its estimated size reaches max_response_chars.

    fields keeps only the named fields (plus timestamp) in each message.
    "compact" returns each message's fields as {name: value} without nulls or
    decoder metadata; "columnar" also pivots them into per-type arrays.

    every_n keeps every nth record message (the first, then every nth after
    it); other message types are never downsampled.
    """
    if message_offset < 0:
        raise ValueError("message_offset must be at least 0")
    if not 1 <= message_limit <= 5000:
        raise ValueError("message_limit must be between 1 and 5000")
    if not 1 <= every_n <= 3600:
        raise ValueError("every_n must be between 1 and 3600")
    if output_format not in ("verbose", "compact", "columnar", "device_summary"):
        raise ValueError(
            'output_format must be "verbose", "compact", "columnar", '
            'or "device_summary"'
        )

    selected_fields = None
    if fields is not None:
        selected_fields = {
            str(field_name).strip().lower()
            for field_name in fields
            if str(field_name).strip()
        }
        selected_fields.add("timestamp")

    def field_is_selected(field: Any, message: Any) -> bool:
        if selected_fields is None:
            return True
        if _fit_field_name(field, message).lower() in selected_fields:
            return True
        # Callers may keep using unknown_NNN after a field gains a name.
        definition_number = _fit_field_definition_number(field)
        return f"unknown_{definition_number}" in selected_fields

    selected_types = None
    if message_types is not None:
        selected_types = {
            str(message_type).strip().lower()
            for message_type in message_types
            if str(message_type).strip()
        }
    records_selected = selected_types is None or "record" in selected_types

    fit_bytes = _extract_fit_bytes(raw)
    fitfile = fitparse.FitFile(io.BytesIO(fit_bytes))
    fit_messages = list(fitfile.get_messages())
    message_counts: Dict[str, int] = {}
    creator = _fit_creator_device(fit_messages)
    field_aliases: Dict[str, Dict[str, Any]] = {}

    # Inventory without constructing JSON-shaped copies. Only the requested
    # page is serialized below.
    for message in fit_messages:
        message_type = str(getattr(message, "name", None) or "unknown")
        message_counts[message_type] = message_counts.get(message_type, 0) + 1

    if output_format == "device_summary":
        return {
            "fit_size_bytes": len(fit_bytes),
            "message_counts": message_counts,
            "format": output_format,
            **_summarize_fit_devices(fit_messages, creator),
        }

    # An unfiltered request should be useful as an inventory without returning
    # thousands of vendor-specific samples whose semantics are not yet known.
    # Explicit message_types opts a caller into those types, still behind the
    # general message_limit pagination below.
    omitted_high_frequency_types: Dict[str, int] = {}
    if selected_types is None:
        omitted_high_frequency_types = {
            message_type: count
            for message_type, count in message_counts.items()
            if message_type.lower() != "record" and count > 100
        }
    def message_type_is_eligible(message_type: str) -> bool:
        normalized_type = message_type.lower()
        if normalized_type == "record" and (
            not include_records or not records_selected
        ):
            return False
        if selected_types is not None and normalized_type not in selected_types:
            return False
        return message_type not in omitted_high_frequency_types

    def eligible_count(message_type: str, count: int) -> int:
        if message_type.lower() == "record":
            return -(-count // every_n)
        return count

    def is_strided_out(message_type: str, type_index: int) -> bool:
        return message_type.lower() == "record" and type_index % every_n != 0

    total_eligible_count = sum(
        eligible_count(message_type, count)
        for message_type, count in message_counts.items()
        if message_type_is_eligible(message_type)
    )
    page_end = message_offset + message_limit
    messages: List[Dict[str, Any]] = []
    units: Dict[str, Dict[str, str]] = {}
    eligible_index = 0
    seen_type_counts: Dict[str, int] = {}
    # Reserve room for the inventory, pagination, and units envelope.
    size_budget = max_response_chars - 2 * len(json.dumps(message_counts)) - 4096
    page_chars = 0
    truncated_by_size = False
    for message_index, message in enumerate(fit_messages):
        message_type = str(getattr(message, "name", None) or "unknown")
        type_index = seen_type_counts.get(message_type, 0)
        seen_type_counts[message_type] = type_index + 1
        if not message_type_is_eligible(message_type) or is_strided_out(
            message_type, type_index
        ):
            continue

        if message_offset <= eligible_index < page_end:
            selected_message_fields = [
                field
                for field in getattr(message, "fields", [])
                if field_is_selected(field, message)
            ]
            serialized_fields = [
                _serialize_fit_field(field, message)
                for field in selected_message_fields
            ]
            for field, serialized_field in zip(
                selected_message_fields, serialized_fields
            ):
                raw_name = serialized_field.get("raw_name")
                if raw_name is None and "candidate_name" in serialized_field:
                    raw_name = serialized_field["name"]
                alias_key = f"{message_type}.{serialized_field['name']}"
                if raw_name and alias_key not in field_aliases:
                    field_aliases[alias_key] = _describe_fit_field_alias(
                        _fit_field_spec(field, message), raw_name, creator
                    )
            serialized_message: Dict[str, Any] = {
                "message_index": message_index,
                "type_index": type_index,
                "type": message_type,
            }
            if output_format == "verbose":
                # A list rather than an object preserves duplicate/unknown field
                # definitions instead of overwriting fields that share a name.
                serialized_message["fields"] = serialized_fields
                global_message_number = _fit_global_message_number(message)
                if global_message_number is not None:
                    serialized_message["global_message_number"] = (
                        global_message_number
                    )
            else:
                serialized_message["fields"] = _compact_fit_fields(
                    serialized_fields
                )

            message_chars = _estimated_message_chars(
                serialized_message, output_format
            )
            if messages and page_chars + message_chars > size_budget:
                truncated_by_size = True
                break
            page_chars += message_chars
            messages.append(serialized_message)
            if output_format != "verbose":
                type_units = units.setdefault(message_type, {})
                for field in serialized_fields:
                    if "units" in field and field["value"] is not None:
                        type_units.setdefault(field["name"], field["units"])
        eligible_index += 1
        if eligible_index >= page_end:
            break

    returned_counts: Dict[str, int] = {}
    for message in messages:
        message_type = message["type"]
        returned_counts[message_type] = returned_counts.get(message_type, 0) + 1

    record_count = sum(
        count
        for message_type, count in message_counts.items()
        if message_type.lower() == "record"
    )
    records_included = include_records and records_selected
    returned_record_count = sum(
        count
        for message_type, count in returned_counts.items()
        if message_type.lower() == "record"
    )
    record_stream: Dict[str, Any] = {
        "included": records_included,
        "total_count": record_count,
        "returned_count": returned_record_count,
    }
    if every_n > 1:
        record_stream["every_n"] = every_n
    if not include_records and records_selected and record_count:
        record_stream["hint"] = (
            "Set include_records=true and use message pagination to retrieve records."
        )

    pagination: Dict[str, Any] = {
        "total_eligible_count": total_eligible_count,
        "returned_count": len(messages),
        "offset": message_offset,
        "limit": message_limit,
    }
    if message_offset + len(messages) < total_eligible_count:
        pagination["next_offset"] = message_offset + len(messages)
    if truncated_by_size:
        pagination["truncated_by_size"] = True
        pagination["hint"] = (
            "Page ended early to stay under "
            f"{FIT_MESSAGES_MAX_RESPONSE_CHARS} characters. "
            "Continue from next_offset, or narrow it with fields and "
            'output_format="columnar".'
        )

    result: Dict[str, Any] = {
        "fit_size_bytes": len(fit_bytes),
        "message_counts": message_counts,
        "returned_message_counts": returned_counts,
        "record_stream": record_stream,
        "pagination": pagination,
    }
    if output_format != "verbose":
        result["format"] = output_format
        result["units"] = {
            message_type: type_units
            for message_type, type_units in units.items()
            if type_units
        }
    if output_format == "columnar":
        result["columns"] = _columnar_fit_messages(messages)
    else:
        result["messages"] = messages
    if field_aliases:
        result["field_aliases"] = field_aliases
    if omitted_high_frequency_types:
        result["omitted_high_frequency_message_types"] = {
            message_type: {
                "count": count,
                "hint": (
                    f"Request message_types=['{message_type}'] and follow pagination."
                ),
            }
            for message_type, count in omitted_high_frequency_types.items()
        }
    return result


# ---------------------------------------------------------------------------
# Download directory config (for download_activity_file / set_fit_download_dir)
# ---------------------------------------------------------------------------

# Garmin parentTypeId for parent activity types, so a parent filter keeps
# subtypes whose typeKey lacks the parent name (e.g. virtual_run -> running).
_PARENT_TYPE_IDS = {"running": 1, "cycling": 2}

_DEFAULT_FIT_CONFIG = "~/.garminconnect_fit_config.json"


def _get_fit_config_path() -> str:
    """Path to the JSON config that stores the default download directory."""
    return os.getenv("GARMIN_FIT_CONFIG") or _DEFAULT_FIT_CONFIG


def _read_fit_config() -> dict:
    """Read the FIT download config. Returns {} if missing or invalid."""
    path = os.path.expanduser(_get_fit_config_path())
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def _write_fit_config(dir_path: str) -> None:
    """Persist the default download directory to the JSON config."""
    path = os.path.expanduser(_get_fit_config_path())
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    cfg = _read_fit_config()
    cfg["download_dir"] = dir_path
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


def _resolve_download_dir(output_dir: Optional[str]) -> Optional[str]:
    """Resolve the directory for saving activity files (first match wins):

    1. output_dir argument (one-off; not persisted)
    2. GARMIN_FIT_DOWNLOAD_DIR environment variable
    3. persisted config (download_dir)
    Returns an absolute path, or None when nothing is configured.
    """
    if output_dir:
        return os.path.abspath(os.path.expanduser(output_dir))
    env_dir = os.getenv("GARMIN_FIT_DOWNLOAD_DIR")
    if env_dir:
        return os.path.abspath(os.path.expanduser(env_dir))
    cfg_dir = _read_fit_config().get("download_dir")
    if cfg_dir:
        return os.path.abspath(os.path.expanduser(cfg_dir))
    return None


def _safe_avg(values: list) -> Optional[float]:
    """Return mean of a list of numbers, or None if empty."""
    vals = [v for v in values if v is not None]
    if not vals:
        return None
    return sum(vals) / len(vals)


def _safe_round(value, ndigits: int = 1) -> Optional[float]:
    if value is None:
        return None
    return round(value, ndigits)


def _parse_fit_timestamp(value) -> Optional[datetime.datetime]:
    """Parse a FIT timestamp (datetime or its str()) as naive UTC, or None."""
    if isinstance(value, datetime.datetime):
        ts = value
    else:
        if not value:
            return None
        try:
            ts = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
    if ts.tzinfo is not None:
        ts = ts.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return ts


# ---------------------------------------------------------------------------
# Power Duration Curve (Mean Maximal Power)
# ---------------------------------------------------------------------------

_PDC_DURATIONS_S = [5, 30, 60, 300, 600, 1200, 3600]
_PDC_LABELS = ["5s", "30s", "1min", "5min", "10min", "20min", "60min"]


def _compute_power_duration_curve(records: List[Dict]) -> Optional[Dict]:
    """Compute best mean maximal power for standard durations.

    Uses a sliding window over power resampled to 1 Hz from the record
    timestamps (records without timestamps are taken as 1 s each).
    O(n * num_durations) — efficient for rides up to ~8 hours.
    """
    powers = [r.get("power_w") for r in records]
    if not any(p is not None for p in powers):
        return None

    # Fill None gaps with 0 (coasting) for window computation. Each sample is
    # held until the next record; a pause counts as 0 W rather than inventing
    # power, and zeros beyond the longest window cannot change any result.
    filled: List[float] = []
    for p, gap in zip(powers, _record_gaps_s(records)):
        held = _held_seconds(gap)
        filled.extend([p if p is not None else 0] * held)
        filled.extend([0] * min(gap - held, _PDC_DURATIONS_S[-1]))
    n = len(filled)
    if n == 0:
        return None

    # Precompute prefix sums for O(1) window queries
    prefix = [0] * (n + 1)
    for i, p in enumerate(filled):
        prefix[i + 1] = prefix[i] + p

    curve: Dict[str, Any] = {}
    for duration_s, label in zip(_PDC_DURATIONS_S, _PDC_LABELS):
        if n < duration_s:
            continue
        best = 0
        for i in range(n - duration_s + 1):
            window_sum = prefix[i + duration_s] - prefix[i]
            if window_sum > best:
                best = window_sum
        best_avg = best / duration_s
        if best_avg > 0:
            curve[label] = round(best_avg)

    return curve if curve else None


# ---------------------------------------------------------------------------
# Record timing (smart recording, pauses)
# ---------------------------------------------------------------------------

# Smart recording writes a record every few seconds (up to ~8 s); a longer gap
# between records is a pause (auto-pause, a stop), not slow sampling.
_MAX_RECORD_GAP_S = 10


def _record_gaps_s(records: List[Dict]) -> List[int]:
    """Seconds from each record to the next, from the record timestamps.

    The last record gets the preceding sampling interval. Falls back to 1 s
    per record (the 1 Hz assumption) when a timestamp is missing or
    unparseable or the timestamps go backwards.
    """
    times = [_parse_fit_timestamp(r.get("timestamp")) for r in records]
    if any(t is None for t in times):
        return [1] * len(records)
    gaps = [int((b - a).total_seconds()) for a, b in zip(times, times[1:])]
    if any(g < 0 for g in gaps):
        return [1] * len(records)
    if not records:
        return []
    return gaps + [_held_seconds(gaps[-1]) if gaps else 1]


def _held_seconds(gap_s: int) -> int:
    """Seconds a record's values hold for: its gap to the next record, or only
    1 s when that gap is a pause, so paused time is not attributed to it."""
    return gap_s if gap_s <= _MAX_RECORD_GAP_S else 1


def _record_seconds(records: List[Dict]) -> List[int]:
    """Seconds each record covers (1 per record for 1 Hz files)."""
    return [_held_seconds(gap) for gap in _record_gaps_s(records)]


def _seconds_by_timestamp(records: List[Dict], timer_stops: List) -> Dict[str, int]:
    """Seconds covered by the records of each timestamp, at least 1.

    When several records share a timestamp, only the last has its seconds in
    _record_seconds. A record is not held past a timer stop, so a pause counts
    as one even if it is shorter than _MAX_RECORD_GAP_S.
    """
    seconds = {}
    for rec, held in zip(records, _record_seconds(records)):
        if held > 1:
            start = _parse_fit_timestamp(rec["timestamp"])
            for stop in timer_stops:
                if stop and stop >= start:
                    held = min(held, int((stop - start).total_seconds()))
        seconds[rec["timestamp"]] = held or 1
    return seconds


# ---------------------------------------------------------------------------
# Grade derivation (devices that don't write the record `grade` field)
# ---------------------------------------------------------------------------

# Derive grade over a distance window centred on each record: long enough to
# smooth barometric/GPS altitude noise, short enough to follow real terrain.
_GRADE_WINDOW_M = 100.0
# Skip records whose window covers less distance than this (stopped, or the
# very start of the ride) -- a tiny distance turns altitude noise into huge grades.
_GRADE_MIN_SPAN_M = 20.0
_GRADE_CLAMP_PCT = 40.0
# Below this share of records carrying a device grade, treat it as absent.
_MIN_DEVICE_GRADE_SHARE = 0.05


def _derive_grades(records: List[Dict]) -> Optional[str]:
    """Fill missing record grade_pct from altitude and cumulative distance.

    Device-provided grade is kept when present on enough records. Otherwise
    each record without a grade gets delta-altitude / delta-distance over a
    _GRADE_WINDOW_M window centred on it, clamped to +/-_GRADE_CLAMP_PCT.

    Returns "device" or "derived" for where record grades came from, or None
    when no record ends up with a grade (e.g. no altitude or distance).
    """
    device_count = sum(1 for r in records if r.get("grade_pct") is not None)
    if records and device_count >= _MIN_DEVICE_GRADE_SHARE * len(records):
        return "device"

    points = [
        (i, float(r["distance_m"]), float(r["altitude_m"]))
        for i, r in enumerate(records)
        if r.get("distance_m") is not None and r.get("altitude_m") is not None
    ]
    half = _GRADE_WINDOW_M / 2
    derived = 0
    lo = hi = 0
    for idx, dist, _alt in points:
        while lo < len(points) - 1 and points[lo][1] < dist - half:
            lo += 1
        hi = max(hi, lo)
        while hi + 1 < len(points) and points[hi + 1][1] <= dist + half:
            hi += 1
        span = points[hi][1] - points[lo][1]
        if span < _GRADE_MIN_SPAN_M or records[idx].get("grade_pct") is not None:
            continue
        grade = (points[hi][2] - points[lo][2]) / span * 100
        records[idx]["grade_pct"] = round(
            max(-_GRADE_CLAMP_PCT, min(_GRADE_CLAMP_PCT, grade)), 2
        )
        derived += 1

    if derived:
        return "derived"
    return "device" if device_count else None


def _fill_shift_grades(shift_record_counts: List[tuple], records: List[Dict]) -> None:
    """Set grade_at_shift_pct from the nearest preceding record with a grade.

    shift_record_counts pairs each shift with how many records had been
    parsed when it occurred. Shifts that already carry a grade are kept.
    """
    last_grades: List[Optional[float]] = []
    last: Optional[float] = None
    for rec in records:
        if rec.get("grade_pct") is not None:
            last = rec["grade_pct"]
        last_grades.append(last)
    for shift, n_records in shift_record_counts:
        if "grade_at_shift_pct" in shift or n_records == 0:
            continue
        grade = last_grades[n_records - 1]
        if grade is not None:
            shift["grade_at_shift_pct"] = round(grade, 1)


# ---------------------------------------------------------------------------
# Climb detection + VAM
# ---------------------------------------------------------------------------

def _detect_climbs(
    records: List[Dict],
    min_elevation_gain_m: float = 50.0,
    min_avg_grade_pct: float = 3.0,
    min_duration_s: int = 120,
) -> List[Dict]:
    """Segment the ride into climbs based on sustained positive grade.

    A climb starts when grade rises above min_avg_grade_pct and ends when it
    drops back below it for more than 30 seconds.
    """
    if not records:
        return []

    climbs = []
    in_climb = False
    climb_start_idx = 0
    flat_start_idx = None
    flat_s = 0
    FLAT_TOLERANCE_S = 30
    held_s = _record_seconds(records)

    for i, rec in enumerate(records):
        grade = rec.get("grade_pct")
        if grade is None:
            continue

        if not in_climb:
            if grade >= min_avg_grade_pct:
                in_climb = True
                climb_start_idx = i
                flat_start_idx = None
                flat_s = 0
        else:
            if grade < min_avg_grade_pct:
                if flat_start_idx is None:
                    flat_start_idx = i
                flat_s += held_s[i]
                if flat_s > FLAT_TOLERANCE_S:
                    # End the climb at where the flat started
                    end_idx = flat_start_idx - 1
                    climb = _summarize_climb(records, climb_start_idx, end_idx, held_s)
                    if (climb.get("elevation_gain_m", 0) >= min_elevation_gain_m and
                            climb.get("duration_s", 0) >= min_duration_s):
                        climbs.append(climb)
                    in_climb = False
                    flat_start_idx = None
                    flat_s = 0
            else:
                flat_start_idx = None
                flat_s = 0

    # Close any open climb at end of ride
    if in_climb:
        climb = _summarize_climb(records, climb_start_idx, len(records) - 1, held_s)
        if (climb.get("elevation_gain_m", 0) >= min_elevation_gain_m and
                climb.get("duration_s", 0) >= min_duration_s):
            climbs.append(climb)

    return climbs


def _summarize_climb(
    records: List[Dict], start_idx: int, end_idx: int, held_s: List[int]
) -> Dict:
    """Compute aggregate stats for a climb segment.

    held_s gives the seconds each record covers (see _record_gaps_s).
    """
    segment = records[start_idx:end_idx + 1]
    if not segment:
        return {}

    segment_held_s = held_s[start_idx:end_idx + 1]
    duration_s = sum(segment_held_s)
    start_alt = segment[0].get("altitude_m")
    end_alt = segment[-1].get("altitude_m")
    elevation_gain = (end_alt - start_alt) if (start_alt is not None and end_alt is not None) else None

    grades = [r["grade_pct"] for r in segment if r.get("grade_pct") is not None]
    speeds = [
        (r["speed_mps"], held) for r, held in zip(segment, segment_held_s)
        if r.get("speed_mps") is not None
    ]
    start_dist = segment[0].get("distance_m")
    end_dist = segment[-1].get("distance_m")

    result: Dict[str, Any] = {
        "start_time": segment[0].get("timestamp", ""),
        "end_time": segment[-1].get("timestamp", ""),
        "duration_s": duration_s,
    }

    if elevation_gain is not None:
        result["elevation_gain_m"] = round(elevation_gain, 1)
        if duration_s > 0:
            result["vam_m_per_hr"] = round((elevation_gain / duration_s) * 3600)

    if start_dist is not None and end_dist is not None:
        result["distance_m"] = round(end_dist - start_dist)  # cumulative odometer
    elif speeds:
        total_dist = sum(s * held for s, held in speeds)  # m/s * s = m per record
        result["distance_m"] = round(total_dist)

    for field, output, digits in (
        ("grade_pct", "avg_grade_pct", 1),
        ("power_w", "avg_power_w", 0),
        ("cadence_rpm", "avg_cadence_rpm", 0),
        ("heart_rate_bpm", "avg_hr_bpm", 0),
    ):
        samples = [(r[field], held) for r, held in zip(segment, segment_held_s)
                   if r.get(field) is not None and held > 0]
        duration = sum(held for _, held in samples)
        if duration:
            average = sum(value * held for value, held in samples) / duration
            result[output] = round(average, digits) if digits else round(average)

    if grades:
        result["max_grade_pct"] = round(max(grades), 1)

    return result


# ---------------------------------------------------------------------------
# Grade analysis
# ---------------------------------------------------------------------------

def _grade_analysis(records: List[Dict]) -> Optional[Dict]:
    """Bin per-second records by grade and report avg power/cadence/HR per bin."""
    bins = {
        "descending": {"label": "descending (<-3%)", "records": [], "time_s": 0},
        "flat": {"label": "flat (-3% to 3%)", "records": [], "time_s": 0},
        "gentle": {"label": "gentle (3-6%)", "records": [], "time_s": 0},
        "moderate": {"label": "moderate (6-9%)", "records": [], "time_s": 0},
        "steep": {"label": "steep (>9%)", "records": [], "time_s": 0},
    }

    has_grade = False
    for rec, held in zip(records, _record_seconds(records)):
        grade = rec.get("grade_pct")
        if grade is None:
            continue
        has_grade = True
        if grade < -3:
            bucket = "descending"
        elif grade < 3:
            bucket = "flat"
        elif grade < 6:
            bucket = "gentle"
        elif grade < 9:
            bucket = "moderate"
        else:
            bucket = "steep"
        bins[bucket]["records"].append((rec, held))
        bins[bucket]["time_s"] += held

    if not has_grade:
        return None

    result = {}
    for key, data in bins.items():
        recs = data["records"]
        if not recs:
            continue
        entry: Dict[str, Any] = {"time_s": data["time_s"]}
        for field, output in (
            ("power_w", "avg_power_w"),
            ("cadence_rpm", "avg_cadence_rpm"),
            ("heart_rate_bpm", "avg_hr_bpm"),
        ):
            samples = [(r[field], held) for r, held in recs if r.get(field) is not None and held > 0]
            duration = sum(held for _, held in samples)
            if duration:
                entry[output] = round(sum(value * held for value, held in samples) / duration)
        result[key] = entry

    return result if result else None


# ---------------------------------------------------------------------------
# HR drift / cardiac drift (aerobic decoupling)
# ---------------------------------------------------------------------------

def _compute_hr_drift(records: List[Dict]) -> Optional[Dict]:
    """Compute aerobic decoupling (HR drift vs. power over the ride).

    Splits the valid recorded time into equal halves and weights power and HR
    by the duration each sample covers. Missing samples and paused time do not
    count towards either half.
    Drift % = change in ratio from first to second half.
    Negative drift = HR increased relative to power (decoupling = less efficient).
    """
    MIN_DURATION_S = 3600  # require ≥60 min of data (by timestamps, not record count)

    filtered = []
    filtered_s = 0
    for r, held in zip(records, _record_seconds(records)):
        if (r.get("power_w") is not None and r.get("heart_rate_bpm") is not None
                and r["heart_rate_bpm"] > 0):
            filtered.append((r, held))
            filtered_s += held

    if filtered_s < MIN_DURATION_S:
        return None

    midpoint = filtered_s / 2
    elapsed = 0
    # The duration factors cancel in the ratio of the two weighted averages.
    totals = [[0.0, 0.0], [0.0, 0.0]]
    for record, held in filtered:
        first_s = max(0, min(held, midpoint - elapsed))
        for total, duration in zip(totals, (first_s, held - first_s)):
            total[0] += record["power_w"] * duration
            total[1] += record["heart_rate_bpm"] * duration
        elapsed += held

    def power_hr_ratio(total):
        return total[0] / total[1] if total[1] else None

    r1, r2 = (power_hr_ratio(total) for total in totals)

    if r1 is None or r2 is None or r1 == 0:
        return None

    drift_pct = ((r2 - r1) / r1) * 100

    # Only negative drift (HR rising relative to power) is decoupling.
    if abs(drift_pct) < 5:
        interpretation = "well_coupled"
    elif drift_pct > 0:
        interpretation = "power_increased_vs_hr"
    elif drift_pct > -10:
        interpretation = "moderate_drift"
    else:
        interpretation = "significant_decoupling"

    return {
        "hr_drift_pct": round(drift_pct, 1),
        "first_half_power_hr_ratio": round(r1, 3),
        "second_half_power_hr_ratio": round(r2, 3),
        "interpretation": interpretation,
        "note": (
            "Negative drift = HR increased vs power (decoupling); below -10% suggests "
            "aerobic base is limiting factor. Positive drift = power increased vs HR "
            "(not decoupling)."
        ),
    }


# ---------------------------------------------------------------------------
# Temperature correlation
# ---------------------------------------------------------------------------

def _compute_temperature_stats(records: List[Dict]) -> Optional[Dict]:
    """Summarize temperature and its relationship to HR and power."""
    temps = [r["temperature_c"] for r in records if r.get("temperature_c") is not None]
    if not temps:
        return None

    samples = [(r, held) for r, held in zip(records, _record_seconds(records))
               if r.get("temperature_c") is not None and held > 0]
    if not samples:
        # Identical timestamps provide no durations; retain the sample-based
        # fallback instead of dividing by zero or discarding the summary.
        samples = [(r, 1) for r in records if r.get("temperature_c") is not None]
    total_s = sum(held for _, held in samples)
    avg_temp = sum(r["temperature_c"] * held for r, held in samples) / total_s
    temp_min = min(temps)
    temp_max = max(temps)

    # Select equal-duration thirds, sharing a boundary proportionally across
    # equal temperatures so their original record order cannot bias a result.
    groups: Dict[Any, list] = {}
    for record, held in samples:
        groups.setdefault(record["temperature_c"], []).append((record, held))

    def third_averages(start: float, end: float) -> tuple:
        weighted = {"heart_rate_bpm": [0.0, 0.0], "power_w": [0.0, 0.0]}
        position = 0.0
        for temperature in sorted(groups):
            group = groups[temperature]
            group_s = sum(held for _, held in group)
            overlap = max(0.0, min(position + group_s, end) - max(position, start))
            fraction = overlap / group_s
            for record, held in group:
                duration = held * fraction
                for field, (value_sum, seconds) in weighted.items():
                    value = record.get(field)
                    if value is not None and (field != "heart_rate_bpm" or value):
                        weighted[field] = [value_sum + value * duration, seconds + duration]
            position += group_s
        return tuple(_safe_round(value_sum / seconds) if seconds else None
                     for value_sum, seconds in weighted.values())

    third = total_s / 3
    cool_hr, cool_power = third_averages(0, third)
    hot_hr, hot_power = third_averages(total_s - third, total_s)

    result: Dict[str, Any] = {
        "avg_temp_c": _safe_round(avg_temp),
        "min_temp_c": temp_min,
        "max_temp_c": temp_max,
        "temp_range_c": round(temp_max - temp_min, 1),
    }
    if cool_hr is not None:
        result["avg_hr_coolest_third_bpm"] = cool_hr
    if hot_hr is not None:
        result["avg_hr_hottest_third_bpm"] = hot_hr
    if cool_power is not None:
        result["avg_power_coolest_third_w"] = cool_power
    if hot_power is not None:
        result["avg_power_hottest_third_w"] = hot_power

    return result


# ---------------------------------------------------------------------------
# Weight / W/kg lookup
# ---------------------------------------------------------------------------

# Look this far back for a weigh-in: most people don't weigh in on ride days.
_WEIGHT_LOOKBACK_DAYS = 90


def _get_rider_weight_kg(activity_date_str: str) -> Optional[Tuple[float, str]]:
    """Return (weight_kg, weigh_in_date) of the latest weigh-in on or before
    the activity date, looking back up to _WEIGHT_LOOKBACK_DAYS days."""
    if garmin_client is None:
        return None
    try:
        activity_date = datetime.date.fromisoformat(activity_date_str)
        start_date = activity_date - datetime.timedelta(days=_WEIGHT_LOOKBACK_DAYS)
        data = garmin_client.get_body_composition(
            start_date.isoformat(), activity_date.isoformat()
        )
        weight_list = (data or {}).get("dateWeightList") or []
        readings = [
            (entry.get("calendarDate"), entry.get("date"), entry.get("weight"))
            for entry in weight_list
            if isinstance(entry, dict)
        ]
        readings = [
            (day, measured_ms, weight_g) for day, measured_ms, weight_g in readings
            if day and weight_g and day <= activity_date_str
        ]
        if not readings:
            return None
        # Latest day wins; same-day weigh-ins go by measurement time (epoch ms),
        # not by weight.
        day, _, weight_g = max(
            readings,
            key=lambda r: (
                r[0], r[1] if isinstance(r[1], (int, float)) else float("-inf")
            ),
        )
        return round(weight_g / 1000.0, 2), day
    except Exception:
        pass
    return None


def _activity_local_date(activity_id) -> Optional[str]:
    """Local start date (YYYY-MM-DD) from the activity summary, or None."""
    if garmin_client is None:
        return None
    try:
        activity = garmin_client.get_activity(activity_id)
        summary = activity.get("summaryDTO") if isinstance(activity, dict) else None
        start_local = summary.get("startTimeLocal") if isinstance(summary, dict) else None
        if isinstance(start_local, str):
            return datetime.date.fromisoformat(start_local[:10]).isoformat()
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# Shift summary
# ---------------------------------------------------------------------------

def _compute_shift_summary(shifts: list) -> dict:
    """Compute aggregate statistics over all shift events."""
    if not shifts:
        return {"total_shifts": 0, "note": "No DI2 shift events found in FIT file"}

    quality_counts: Dict[str, int] = {
        "proactive": 0, "reactive": 0, "coasting": 0, "spun_out": 0, "unknown": 0
    }
    terrain_quality: Dict[str, Dict[str, int]] = {
        "climbing": {"proactive": 0, "reactive": 0, "coasting": 0, "spun_out": 0, "unknown": 0},
        "flat": {"proactive": 0, "reactive": 0, "coasting": 0, "spun_out": 0, "unknown": 0},
        "descending": {"proactive": 0, "reactive": 0, "coasting": 0, "spun_out": 0, "unknown": 0},
    }
    front_shifts = 0
    rear_shifts = 0
    gear_usage: dict = {}
    cadences_at_shift = []

    # Burst detection: 3+ shifts within 10 seconds count as one episode, then
    # skip past that burst. Shifts without a parseable timestamp are ignored.
    BURST_MIN_SHIFTS = 3
    BURST_WINDOW_S = 10
    shift_times = sorted(
        t for t in (_parse_fit_timestamp(s.get("timestamp")) for s in shifts) if t is not None
    )
    panic_bursts = 0
    burst_i = 0
    while burst_i < len(shift_times):
        burst_end = burst_i
        while (burst_end + 1 < len(shift_times) and
               (shift_times[burst_end + 1] - shift_times[burst_i]).total_seconds() <= BURST_WINDOW_S):
            burst_end += 1
        if burst_end - burst_i + 1 >= BURST_MIN_SHIFTS:
            panic_bursts += 1
            burst_i = burst_end + 1
        else:
            burst_i += 1

    for s in shifts:
        quality = s.get("quality", "unknown")
        quality_counts[quality] = quality_counts.get(quality, 0) + 1

        # Terrain classification
        grade = s.get("grade_at_shift_pct")
        if grade is not None:
            if grade >= 3:
                terrain = "climbing"
            elif grade <= -3:
                terrain = "descending"
            else:
                terrain = "flat"
        else:
            terrain = "flat"  # default
        terrain_quality[terrain][quality] = terrain_quality[terrain].get(quality, 0) + 1

        event = s.get("event", "")
        if "front" in event:
            front_shifts += 1
        else:
            rear_shifts += 1

        combo = s.get("gear_combo")
        if combo:
            gear_usage[combo] = gear_usage.get(combo, 0) + 1

        cad = s.get("cadence_at_shift_rpm")
        if cad is not None:
            cadences_at_shift.append(cad)

    total = len(shifts)
    proactive = quality_counts.get("proactive", 0)
    reactive = quality_counts.get("reactive", 0)

    summary: Dict[str, Any] = {
        "total_shifts": total,
        "front_shifts": front_shifts,
        "rear_shifts": rear_shifts,
        "proactive_shifts": proactive,
        "reactive_shifts": reactive,
        "coasting_shifts": quality_counts.get("coasting", 0),
        "spun_out_shifts": quality_counts.get("spun_out", 0),
        "proactive_pct": round(proactive / total * 100, 1) if total else 0,
        "reactive_pct": round(reactive / total * 100, 1) if total else 0,
        "panic_burst_episodes": panic_bursts,
        "gear_usage": dict(sorted(gear_usage.items(), key=lambda x: -x[1])),
    }

    # Include terrain breakdown only if grade data was present
    has_terrain_data = any(s.get("grade_at_shift_pct") is not None for s in shifts)
    if has_terrain_data:
        terrain_summary = {}
        for terrain, counts in terrain_quality.items():
            t_total = sum(counts.values())
            if t_total > 0:
                terrain_summary[terrain] = {
                    "total": t_total,
                    "proactive": counts.get("proactive", 0),
                    "reactive": counts.get("reactive", 0),
                    "reactive_pct": round(counts.get("reactive", 0) / t_total * 100, 1),
                }
        if terrain_summary:
            summary["by_terrain"] = terrain_summary

    if cadences_at_shift:
        summary["avg_cadence_at_shift_rpm"] = round(
            sum(cadences_at_shift) / len(cadences_at_shift), 1
        )
        summary["min_cadence_at_shift_rpm"] = min(cadences_at_shift)
        summary["max_cadence_at_shift_rpm"] = max(cadences_at_shift)

    return summary


# ---------------------------------------------------------------------------
# Main FIT parsing logic
# ---------------------------------------------------------------------------

def _compute_hrv_metrics(rr_intervals_s: List[float]) -> Optional[Dict]:
    """Compute standard time-domain HRV metrics from R-R intervals (seconds).

    Returns RMSSD, SDNN, pNN50, mean R-R, and count. These are the standard
    intra-workout HRV metrics used in sports science and HRV-guided training
    platforms (HRV4Training, Elite HRV, Polar's recovery metrics, etc.).

    Requires at least 10 R-R intervals to produce stable results.
    """
    if len(rr_intervals_s) < 10:
        return None

    rr_ms = [r * 1000.0 for r in rr_intervals_s]
    diffs = [rr_ms[i + 1] - rr_ms[i] for i in range(len(rr_ms) - 1)]

    # RMSSD: root mean square of successive differences
    squared = [d * d for d in diffs]
    rmssd = (sum(squared) / len(squared)) ** 0.5 if squared else 0.0

    # SDNN: standard deviation of all N-N intervals
    mean_rr = sum(rr_ms) / len(rr_ms)
    sdnn = (sum((r - mean_rr) ** 2 for r in rr_ms) / (len(rr_ms) - 1)) ** 0.5 if len(rr_ms) > 1 else 0.0

    # pNN50: percentage of pairs differing by more than 50 ms
    nn50 = sum(1 for d in diffs if abs(d) > 50.0)
    pnn50 = 100.0 * nn50 / len(diffs) if diffs else 0.0

    return {
        "rmssd_ms": round(rmssd, 1),
        "sdnn_ms": round(sdnn, 1),
        "pnn50_pct": round(pnn50, 2),
        "mean_rr_ms": round(mean_rr, 1),
        "mean_hr_bpm": round(60000.0 / mean_rr, 1) if mean_rr > 0 else None,
        "rr_count": len(rr_ms),
    }


_FIT_EPOCH = datetime.datetime(1989, 12, 31)
# Real-world UTC offsets span UTC-12:00 .. UTC+14:00.
_MIN_UTC_OFFSET_MIN = -12 * 60
_MAX_UTC_OFFSET_MIN = 14 * 60


def _fit_utc_offset(timestamp, local_timestamp) -> Optional[datetime.timedelta]:
    """Watch UTC offset from a FIT ``activity`` message, or None.

    ``timestamp`` is UTC; ``local_timestamp`` is the same instant on the
    watch's local clock (a naive datetime, or raw seconds since the FIT epoch).
    """
    utc = _parse_fit_timestamp(timestamp)
    if isinstance(local_timestamp, (int, float)) and not isinstance(local_timestamp, bool):
        local = _FIT_EPOCH + datetime.timedelta(seconds=local_timestamp)
    elif isinstance(local_timestamp, datetime.datetime):
        local = local_timestamp.replace(tzinfo=None)
    else:
        local = _parse_fit_timestamp(local_timestamp)
    if utc is None or local is None:
        return None
    minutes = round((local - utc).total_seconds() / 60)
    if not _MIN_UTC_OFFSET_MIN <= minutes <= _MAX_UTC_OFFSET_MIN:
        return None
    return datetime.timedelta(minutes=minutes)


def _curate_session(message) -> Dict[str, Any]:
    """Curate one FIT ``session`` message into the tool's session summary."""
    session = {
        "sport": _get_field(message, "sport"),
        "sub_sport": _get_field(message, "sub_sport"),
        "start_time": str(_get_field(message, "start_time") or ""),
        "total_elapsed_time_s": _get_field(message, "total_elapsed_time"),
        "total_timer_time_s": _get_field(message, "total_timer_time"),
        "total_distance_m": _get_field(message, "total_distance"),
        "total_calories": _get_field(message, "total_calories"),
        "avg_speed_mps": _get_field(message, "enhanced_avg_speed", "avg_speed"),
        "max_speed_mps": _get_field(message, "enhanced_max_speed", "max_speed"),
        "avg_power_w": _get_field(message, "avg_power"),
        "max_power_w": _get_field(message, "max_power"),
        "normalized_power_w": _get_field(message, "normalized_power"),
        "avg_cadence_rpm": _get_field(message, "avg_cadence"),
        "max_cadence_rpm": _get_field(message, "max_cadence"),
        "avg_heart_rate_bpm": _get_field(message, "avg_heart_rate"),
        "max_heart_rate_bpm": _get_field(message, "max_heart_rate"),
        "total_ascent_m": _get_field(message, "total_ascent"),
        "total_descent_m": _get_field(message, "total_descent"),
        "total_training_effect": _get_field(message, "total_training_effect"),
        "avg_left_pco_mm": _get_field(message, "avg_left_pco"),
        "avg_right_pco_mm": _get_field(message, "avg_right_pco"),
        "avg_left_torque_effectiveness_pct": _get_field(message, "avg_left_torque_effectiveness"),
        "avg_right_torque_effectiveness_pct": _get_field(message, "avg_right_torque_effectiveness"),
        "avg_left_pedal_smoothness_pct": _get_field(message, "avg_left_pedal_smoothness"),
        "avg_right_pedal_smoothness_pct": _get_field(message, "avg_right_pedal_smoothness"),
    }
    # FIT power_phase_type indexes 0/1 are the start/end angles.
    for side in ("left", "right"):
        phase = _get_field(message, f"avg_{side}_power_phase")
        if isinstance(phase, (list, tuple)):
            if phase:
                session[f"avg_{side}_power_phase_start_deg"] = phase[0]
            if len(phase) > 1:
                session[f"avg_{side}_power_phase_end_deg"] = phase[1]
        elif phase is not None:
            session[f"avg_{side}_power_phase_start_deg"] = phase
    balance_raw = _get_field(message, "left_right_balance")
    session["avg_left_power_pct"] = _decode_left_right_balance(balance_raw)
    if session["avg_left_power_pct"] is not None:
        session["avg_right_power_pct"] = round(100.0 - session["avg_left_power_pct"], 1)
    session = {k: v for k, v in session.items() if v is not None}

    # Variability Index
    np_w = session.get("normalized_power_w")
    avg_w = session.get("avg_power_w")
    if np_w and avg_w and avg_w > 0:
        session["variability_index"] = round(np_w / avg_w, 3)
    return session


def _primary_session_index(sessions: List[Dict]) -> int:
    """Leg of a multisport file to analyse: the only cycling leg, else the longest."""
    cycling = [i for i, s in enumerate(sessions) if s.get("sport") == "cycling"]
    if len(cycling) == 1:
        return cycling[0]
    return max(
        range(len(sessions)),
        key=lambda i: sessions[i].get("total_elapsed_time_s") or 0,
    )


def _records_in_session(records: List[Dict], session: Dict) -> Optional[List[Dict]]:
    """Records within the session's [start_time, start_time + elapsed) window.

    Returns None when the window or any record timestamp cannot be determined.
    """
    start = _parse_fit_timestamp(session.get("start_time"))
    elapsed = session.get("total_elapsed_time_s")
    if start is None or not elapsed:
        return None
    end = start + datetime.timedelta(seconds=float(elapsed))
    times = [_parse_fit_timestamp(r.get("timestamp")) for r in records]
    if any(t is None for t in times):
        return None
    return [r for r, t in zip(records, times) if start <= t < end]


def _parse_fit(fit_bytes: bytes, include_records: bool) -> dict:
    """Parse a FIT file and extract structured cycling data."""
    fit_bytes = _extract_fit_bytes(fit_bytes)
    fitfile = fitparse.FitFile(io.BytesIO(fit_bytes))

    sessions: List[Dict] = []
    laps: List[Dict] = []
    shifts: List[Dict] = []
    records: List[Dict] = []
    # (shift, number of records parsed before it) -- to fill derived grades
    shift_record_counts: List[tuple] = []
    # When the timer stopped, to tell a short pause from slow sampling
    timer_stops: List[Optional[datetime.datetime]] = []
    # R-R intervals from the FIT 'hrv' message type, paired with the timestamp
    # of the most recent record message so we can bucket them per lap later.
    # Requires "Log HRV" enabled on the watch AND a chest strap paired.
    rr_pairs: List[tuple] = []  # (record_timestamp, rr_seconds)
    last_record_ts = None
    # Watch UTC offset, from the FIT 'activity' message
    utc_offset: Optional[datetime.timedelta] = None

    # Track last values for context at shift time
    last_cadence: Optional[float] = None
    last_grade: Optional[float] = None

    for message in fitfile.get_messages():
        msg_type = message.name

        # ------------------------------------------------------------------
        # Session summary
        # ------------------------------------------------------------------
        if msg_type == "session":
            sessions.append(_curate_session(message))

        # ------------------------------------------------------------------
        # Activity summary: UTC timestamp + local timestamp give the offset
        # ------------------------------------------------------------------
        elif msg_type == "activity":
            offset = _fit_utc_offset(
                _get_field(message, "timestamp"),
                _get_field(message, "local_timestamp"),
            )
            if offset is not None:
                utc_offset = offset

        # ------------------------------------------------------------------
        # Lap data
        # ------------------------------------------------------------------
        elif msg_type == "lap":
            lap: Dict[str, Any] = {
                "lap_number": len(laps) + 1,
                "start_time": str(_get_field(message, "start_time") or ""),
                "total_elapsed_time_s": _get_field(message, "total_elapsed_time"),
                "total_distance_m": _get_field(message, "total_distance"),
                "avg_speed_mps": _get_field(message, "enhanced_avg_speed", "avg_speed"),
                "avg_power_w": _get_field(message, "avg_power"),
                "normalized_power_w": _get_field(message, "normalized_power"),
                "avg_cadence_rpm": _get_field(message, "avg_cadence"),
                "avg_heart_rate_bpm": _get_field(message, "avg_heart_rate"),
                "avg_left_pco_mm": _get_field(message, "avg_left_pco"),
                "avg_right_pco_mm": _get_field(message, "avg_right_pco"),
                "avg_left_torque_effectiveness_pct": _get_field(message, "avg_left_torque_effectiveness"),
                "avg_right_torque_effectiveness_pct": _get_field(message, "avg_right_torque_effectiveness"),
                "avg_left_pedal_smoothness_pct": _get_field(message, "avg_left_pedal_smoothness"),
                "avg_right_pedal_smoothness_pct": _get_field(message, "avg_right_pedal_smoothness"),
                "total_ascent_m": _get_field(message, "total_ascent"),
                "total_descent_m": _get_field(message, "total_descent"),
            }
            if lap["total_distance_m"] is not None and sanitize_lap_distance(lap["total_distance_m"]) is None:
                lap["total_distance_m"] = None
                lap["distance_invalid"] = True
            balance_raw = _get_field(message, "left_right_balance")
            left_pct = _decode_left_right_balance(balance_raw)
            if left_pct is not None:
                lap["avg_left_power_pct"] = left_pct
                lap["avg_right_power_pct"] = round(100.0 - left_pct, 1)
            lap = {k: v for k, v in lap.items() if v is not None}

            # Variability Index per lap
            np_w = lap.get("normalized_power_w")
            avg_w = lap.get("avg_power_w")
            if np_w and avg_w and avg_w > 0:
                lap["variability_index"] = round(np_w / avg_w, 3)

            laps.append(lap)

        # ------------------------------------------------------------------
        # DI2 / electronic shifting events
        # ------------------------------------------------------------------
        elif msg_type == "event":
            event_type = _get_field(message, "event")
            if event_type == "timer" and str(_get_field(message, "event_type")).startswith("stop"):
                timer_stops.append(_parse_fit_timestamp(_get_field(message, "timestamp")))
            if event_type in ("rear_gear_change", "front_gear_change", "gear_change"):
                gear_data_raw = _get_field(message, "gear_change_data", "data")
                timestamp = _get_field(message, "timestamp")

                shift_entry: Dict[str, Any] = {
                    "timestamp": str(timestamp or ""),
                    "event": str(event_type),
                    "cadence_at_shift_rpm": last_cadence,
                }

                if last_grade is not None:
                    shift_entry["grade_at_shift_pct"] = round(last_grade, 1)

                if gear_data_raw is not None:
                    try:
                        decoded = _decode_gear_change(int(gear_data_raw))
                        shift_entry.update(decoded)
                        ft = decoded.get("front_teeth")
                        rt = decoded.get("rear_teeth")
                        if ft and rt:
                            shift_entry["gear_combo"] = f"{ft}/{rt}t"
                    except (TypeError, ValueError):
                        shift_entry["gear_change_data_raw"] = str(gear_data_raw)

                # Classify shift quality
                cad = last_cadence
                if cad is not None:
                    if cad == 0:
                        shift_entry["quality"] = "coasting"
                    elif cad < 70:
                        shift_entry["quality"] = "reactive"
                    elif cad > 100:
                        shift_entry["quality"] = "spun_out"
                    else:
                        shift_entry["quality"] = "proactive"
                else:
                    shift_entry["quality"] = "unknown"

                shift_entry = {k: v for k, v in shift_entry.items() if v is not None}
                shifts.append(shift_entry)
                shift_record_counts.append((shift_entry, len(records)))

        # ------------------------------------------------------------------
        # Per-second records
        # ------------------------------------------------------------------
        elif msg_type == "record":
            cadence = _get_field(message, "cadence")
            if cadence is not None:
                last_cadence = cadence

            grade = _get_field(message, "grade")
            if grade is not None:
                last_grade = grade

            # Track timestamp for HRV bucketing
            ts = _get_field(message, "timestamp")
            if ts is not None:
                last_record_ts = ts

            record: Dict[str, Any] = {
                "timestamp": str(_get_field(message, "timestamp") or ""),
                "power_w": _get_field(message, "power"),
                "cadence_rpm": cadence,
                "heart_rate_bpm": _get_field(message, "heart_rate"),
                # Modern Edge/Forerunner units write only the 32-bit enhanced_*
                # fields; the 16-bit legacy ones are absent, so reading only
                # "altitude"/"speed" dropped both from every record.
                "speed_mps": _get_field(message, "enhanced_speed", "speed"),
                "altitude_m": _get_field(message, "enhanced_altitude", "altitude"),
                "distance_m": _get_field(message, "distance"),
                "grade_pct": grade,
                "temperature_c": _get_field(message, "temperature"),
                "lat_deg": _semicircles_to_degrees(_get_field(message, "position_lat")),
                "lon_deg": _semicircles_to_degrees(_get_field(message, "position_long")),
                "left_pco_mm": _get_field(message, "left_pco"),
                "right_pco_mm": _get_field(message, "right_pco"),
                "left_torque_effectiveness_pct": _get_field(message, "left_torque_effectiveness"),
                "right_torque_effectiveness_pct": _get_field(message, "right_torque_effectiveness"),
                "left_pedal_smoothness_pct": _get_field(message, "left_pedal_smoothness"),
                "right_pedal_smoothness_pct": _get_field(message, "right_pedal_smoothness"),
            }
            balance_raw = _get_field(message, "left_right_balance")
            left_pct = _decode_left_right_balance(balance_raw, per_record=True)
            if left_pct is not None:
                record["left_power_pct"] = left_pct
                record["right_power_pct"] = round(100.0 - left_pct, 1)

            left_phase = _get_field(message, "left_power_phase")
            if left_phase:
                try:
                    record["left_power_phase_start_deg"] = left_phase[0]
                    record["left_power_phase_end_deg"] = left_phase[1]
                except (IndexError, TypeError):
                    pass
            right_phase = _get_field(message, "right_power_phase")
            if right_phase:
                try:
                    record["right_power_phase_start_deg"] = right_phase[0]
                    record["right_power_phase_end_deg"] = right_phase[1]
                except (IndexError, TypeError):
                    pass

            record = {k: v for k, v in record.items() if v is not None}
            records.append(record)

        # ------------------------------------------------------------------
        # HRV — R-R intervals (one or more per message in field 'time')
        # ------------------------------------------------------------------
        elif msg_type == "hrv":
            rr_field = _get_field(message, "time")
            if rr_field is None:
                continue
            if not isinstance(rr_field, (list, tuple)):
                rr_field = [rr_field]
            for rr in rr_field:
                # Filter sentinel/invalid values. FIT spec uses ~65.535 s
                # as "no R-R interval detected" filler in fixed-size arrays.
                if rr is not None and 0.2 < rr < 3.0:
                    rr_pairs.append((last_record_ts, float(rr)))

    # ------------------------------------------------------------------
    # Post-parse enrichment
    # ------------------------------------------------------------------

    # A multisport FIT file (triathlon, duathlon) has one session per leg,
    # transitions included, while records and laps span every leg. Summarise
    # one leg and run the record-based analytics on that leg's records only,
    # so e.g. run records never enter the bike power curve.
    multisport = len(sessions) > 1
    analysis_records = records
    if multisport:
        analyzed_index = _primary_session_index(sessions)
        session = dict(sessions[analyzed_index])
        leg = f"leg {analyzed_index} ({session.get('sport', 'unknown')})"
        analysis_records = _records_in_session(records, session)
        if analysis_records is None:
            analysis_records = records
            analysis_note = (
                f"Multisport file: session summarises {leg}, but record "
                "timestamps or the session window are missing, so record-based "
                "analyses cover all legs."
            )
        else:
            analysis_note = (
                f"Multisport file: session and record-based analyses (power "
                f"curve, climbs, grade, HR drift, temperature) cover {leg} "
                "only. See sessions for every leg."
            )
    else:
        session = sessions[0] if sessions else {}

    # FIT start_time is UTC; the ride's local calendar day can differ.
    session_start = _parse_fit_timestamp(session.get("start_time"))
    if utc_offset is not None and session_start is not None:
        session["start_date_local"] = (session_start + utc_offset).date().isoformat()

    # Devices that don't write the record grade field: derive it from
    # altitude + distance so climbs, grade bins and shift terrain still work.
    grade_source = _derive_grades(records) if records else None
    if grade_source == "derived":
        _fill_shift_grades(shift_record_counts, records)

    shift_summary = _compute_shift_summary(shifts)

    # Record-based analytics (computed from per-second data regardless of include_records flag)
    grade_stats = _grade_analysis(analysis_records) if analysis_records else None
    hr_drift = _compute_hr_drift(analysis_records) if analysis_records else None
    temp_stats = _compute_temperature_stats(analysis_records) if analysis_records else None
    climbs = _detect_climbs(analysis_records) if analysis_records else []
    pdc = _compute_power_duration_curve(analysis_records) if analysis_records else None

    if grade_stats:
        session["grade_analysis"] = grade_stats
    if hr_drift:
        session["hr_drift"] = hr_drift
    if temp_stats:
        session["temperature_stats"] = temp_stats

    result: Dict[str, Any] = {
        "session": session,
        "laps": laps,
        "shift_summary": shift_summary,
        "shifts": shifts,
    }

    if multisport:
        result["multisport"] = True
        result["sessions"] = sessions
        result["analyzed_session_index"] = analyzed_index
        result["analysis_note"] = analysis_note

    if climbs:
        result["climbs"] = climbs

    if pdc:
        result["power_duration_curve"] = pdc

    if grade_source:
        result["grade_source"] = grade_source

    # HRV (time-domain) — always include summary if R-R data exists.
    # Raw R-R array only included when include_records=True (can be large).
    # Per-lap average power for activities whose lap message has no native
    # avg_power field (e.g. running with a wrist / Connect IQ power source).
    # Reuse the same time-window bucketing as HRV, averaging record power_w
    # over the seconds each record covers.
    if records and any("avg_power_w" not in lap for lap in laps):
        import datetime as _dt2

        def _parse_iso_pw(s):
            if not s:
                return None
            try:
                return _dt2.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
            except (ValueError, TypeError):
                return None

        held_s = _seconds_by_timestamp(records, timer_stops)
        rec_pw = []
        for r in records:
            pw = r.get("power_w")
            if pw is None:
                continue
            ts_dt = _parse_iso_pw(r.get("timestamp"))
            if ts_dt is not None:
                rec_pw.append((ts_dt, float(pw), held_s[r["timestamp"]]))

        if rec_pw:
            for lap in laps:
                if "avg_power_w" in lap:
                    continue
                lap_start = _parse_iso_pw(lap.get("start_time"))
                elapsed = lap.get("total_elapsed_time_s")
                if lap_start is None or not elapsed:
                    continue
                lap_end = lap_start + _dt2.timedelta(seconds=float(elapsed))
                vals = []
                for ts_dt, pw, held in rec_pw:
                    a, b, t = lap_start, lap_end, ts_dt
                    if a.tzinfo and not t.tzinfo:
                        t = t.replace(tzinfo=a.tzinfo)
                    elif t.tzinfo and not a.tzinfo:
                        a = a.replace(tzinfo=t.tzinfo)
                        b = b.replace(tzinfo=t.tzinfo)
                    if a <= t < b:
                        # The last record can be held past the end of the lap,
                        # which need not fall on a whole second.
                        inside = math.ceil((b - t).total_seconds())
                        vals.append((pw, min(held, inside)))
                if vals:
                    total_s = sum(held for _, held in vals)
                    lap["avg_power_w"] = round(sum(pw * held for pw, held in vals) / total_s)
                    lap["max_power_w"] = round(max(pw for pw, _ in vals))

    # Also compute per-lap HRV by bucketing R-R intervals by timestamp.
    if rr_pairs:
        all_rr = [rr for (_, rr) in rr_pairs]
        hrv_summary = _compute_hrv_metrics(all_rr)
        if hrv_summary:
            result["hrv"] = hrv_summary

        # Per-lap HRV: walk laps in order, derive each lap's [start, end)
        # window from start_time + total_elapsed_time_s, filter R-R pairs.
        import datetime as _dt

        def _parse_iso(s):
            if not s:
                return None
            try:
                # FIT timestamps may be "2026-05-15 02:27:08" or with tz
                return _dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
            except (ValueError, TypeError):
                return None

        for lap in laps:
            lap_start = _parse_iso(lap.get("start_time"))
            elapsed = lap.get("total_elapsed_time_s")
            if lap_start is None or not elapsed:
                continue
            lap_end = lap_start + _dt.timedelta(seconds=float(elapsed))

            # Filter R-R pairs whose record_ts falls within this lap.
            # rr_pairs[i][0] is a datetime-like value from fitparse.
            lap_rr = []
            for ts, rr in rr_pairs:
                ts_dt = ts if isinstance(ts, _dt.datetime) else _parse_iso(ts)
                if ts_dt is None:
                    continue
                # Compare naively if either is tz-naive (FIT timestamps are UTC)
                if lap_start.tzinfo and not ts_dt.tzinfo:
                    ts_dt = ts_dt.replace(tzinfo=lap_start.tzinfo)
                elif ts_dt.tzinfo and not lap_start.tzinfo:
                    lap_start_cmp = lap_start.replace(tzinfo=ts_dt.tzinfo)
                    lap_end_cmp = lap_end.replace(tzinfo=ts_dt.tzinfo)
                    if lap_start_cmp <= ts_dt < lap_end_cmp:
                        lap_rr.append(rr)
                    continue
                if lap_start <= ts_dt < lap_end:
                    lap_rr.append(rr)

            lap_hrv = _compute_hrv_metrics(lap_rr)
            if lap_hrv:
                lap["hrv"] = lap_hrv

        if include_records:
            # Raw stream — list of {timestamp, rr_seconds} for full transparency
            result["rr_intervals_seconds"] = [
                {"timestamp": str(ts) if ts else None, "rr_seconds": rr}
                for (ts, rr) in rr_pairs
            ]

    if include_records:
        result["records"] = records

    return result


# ---------------------------------------------------------------------------
# MCP tool registration
# ---------------------------------------------------------------------------

def register_tools(app):
    """Register all activity analysis tools with the MCP server app"""

    @app.tool()
    async def get_activity_resampled_stream(
        activity_id: int,
        fields: list[str] | None = None,
        resolution: str = "30s",
        time_basis: str = "active",
        offset: int = 0,
        page_size: int = 500,
        expected_source_sha256: str | None = None,
    ) -> str:
        """Read time-weighted 5s/30s/60s bins from one original FIT activity.

        fields: hr (bpm), power (W), speed (m/s), cadence (rpm), temperature (C),
        grade (%), altitude/distance (m). Default: hr, power, speed. Means use
        only observed intervals; altitude/distance use the last observed value.
        Missing values stay absent, never zero-filled. Each bin reports observed
        seconds per field. Active time excludes explicit FIT timer pauses;
        elapsed time keeps them as uncovered time. Not a moving-time estimate.

        No value crosses a pause. Gaps over 5s retain only one nominal sample
        period, with the rest marked missing (a conservative heuristic, not proof
        of sensor failure). Multi-session activities are refused, not merged.
        Limit: 32 MiB decompressed FIT, 100k records, 1000 timer events, 7 days.

        Pagination uses BIN offsets, not FIT message offsets. Keep fields,
        resolution and time_basis unchanged between pages and pass the returned
        source_sha256 as expected_source_sha256 to reject a changed download.
        Each page downloads again; no disk cache or Garmin writes are performed.
        Use get_activity_fit_messages for raw FIT messages and unknown fields.
        """
        import asyncio
        from garmin_mcp import activity_timeline as streams

        try:
            if activity_id <= 0:
                raise streams.ActivityStreamsError("invalid_activity_id", "activity_id must be positive")
            selected = streams.validate_request(
                fields if fields is not None else ["hr", "power", "speed"],
                resolution, time_basis, offset, page_size,
            )
            if expected_source_sha256 is not None and (
                len(expected_source_sha256) != 64 or
                any(c not in "0123456789abcdef" for c in expected_source_sha256)
            ):
                raise streams.ActivityStreamsError("invalid_digest", "expected_source_sha256 must be a lowercase SHA-256 hex digest")
            client = garmin_client

            def read():
                from garminconnect import Garmin
                payload = client.download_activity(activity_id, dl_fmt=Garmin.ActivityDownloadFormat.ORIGINAL)
                if not payload:
                    raise streams.ActivityStreamsError("no_fit_data", "No FIT data returned for this activity")
                timeline = streams.decode_fit_timeline(payload)
                if expected_source_sha256 is not None and timeline.metadata["source_sha256"] != expected_source_sha256:
                    raise streams.ActivityStreamsError("source_changed", "FIT source changed; restart pagination at offset 0")
                return streams.stream_response(activity_id, timeline, selected, resolution,
                                               time_basis, offset=offset, page_size=page_size)

            return json.dumps(await asyncio.to_thread(read), allow_nan=False)
        except streams.ActivityStreamsError as exc:
            return json.dumps({"status": "error", "error": {"code": exc.code, "message": str(exc)}})
        except Exception as exc:
            return json.dumps({"status": "error", "error": {"code": "read_failed", "message": str(exc)}})

    @app.tool()
    async def get_activity_fit_messages(
        activity_id: Union[int, str],
        message_types: Optional[List[str]] = None,
        include_records: bool = False,
        message_offset: int = 0,
        message_limit: int = 1000,
        fields: Optional[List[str]] = None,
        output_format: FitMessagesFormat = "verbose",
        every_n: int = 1,
    ) -> str:
        """Retrieve and generically parse an activity's original FIT file.

        This is the source-of-truth endpoint for original device activity data.
        It returns every message and every field emitted by the FIT decoder
        without applying sport-specific curation. Messages remain in file order,
        and each field includes its decoded value plus units and definition
        number when available. Unknown and duplicate fields are retained.

        Garmin Connect edits made after upload may be stored only in Garmin's
        service and are not necessarily written back into the original FIT file.
        This tool intentionally does not merge those service-side edits.

        High-frequency ``record`` messages are counted but omitted by default.
        Other message types occurring more than 100 times are also inventoried
        but omitted from an unfiltered default response. Request those types
        explicitly with message_types. All returned messages are bounded by
        message_offset/message_limit (maximum 5000 per call); follow
        pagination.next_offset until absent to retrieve the full selected stream.

        Use message_types to return only particular FIT message types while
        message_counts still inventories the complete file. For example, a
        strength workout can usually be inspected efficiently with
        ["session", "lap", "set", "exercise_title"]. Message type names are
        case-insensitive and should use FIT/fitparse snake_case names.

        Verbose records cost several KB each. For a record stream, pass the
        fields you need and output_format="columnar", e.g.
        fields=["heart_rate", "enhanced_respiration_rate"] returns one array
        per field for a whole run in a single page. Fields missing from
        fitparse's profile appear as unknown_<definition number>; record field
        108 is decoded as enhanced_respiration_rate (breaths/min).

        Newer FIT SDK fields are named too (device_info battery_level, session
        respiration and grade-adjusted speed, and others). Some undocumented
        Garmin fields are renamed from live comparison with Garmin Connect.
        Record: performance_condition (unknown_90), potential_stamina (137),
        available_stamina (138), grade_adjusted_speed (140), body_battery
        (143), step_speed_loss (146), step_speed_loss_percent (147),
        wrist_heart_rate (136), and strap_heart_rate (144, HR from a chest
        strap only). Session: begin/end_body_battery,
        begin/end_potential_stamina and min_available_stamina. Message
        unknown_140 (Firstbeat metrics): training_load, its likely
        aerobic/anaerobic_training_load split, aerobic_training_effect,
        anaerobic_training_effect, and final_performance_condition.
        field_aliases
        lists each renamed or candidate field in the response with its raw name, confidence (fit_sdk,
        confirmed, likely, candidate), evidence, and the devices it was
        checked on; unconfirmed_firmware=true means the file came from other
        firmware, where Garmin may have moved the field. Candidates keep their
        unknown_<n> name. fields accepts aliases and unknown_<n> names.

        every_n downsamples the record stream to every nth record, e.g.
        every_n=10 on a 1-second run keeps one sample per 10 records. Other
        message types are never downsampled; pagination counts the
        downsampled stream.

        output_format="device_summary" replaces the messages with a sensor
        health check built from device_info and the record stream: one row
        per sensor serial, source (ANT+ or BLE), and sensor type, with
        product, firmware, battery, connects/reconnects (announcements a
        few seconds apart count once), and whether it was
        still connected at the end, plus heart_rate vs strap_heart_rate
        coverage. Rows are not merged; notes call out one serial on several
        channels or one product under several serials. Each row's
        first_seen_gmt/last_seen_gmt are UTC; first_seen_local/last_seen_local
        use the watch's own UTC offset (watch_utc_offset, from the activity
        message) and are omitted when the file doesn't record it.

        Every response stays under about 1,000,000 characters. A page that
        would exceed it ends early with pagination.truncated_by_size=true and
        next_offset.

        Args:
            activity_id: Garmin activity ID.
            message_types: Optional list of FIT message types to return. Omit to
                           return low-frequency non-record message types.
            include_records: Include the high-frequency record stream (default false).
            message_offset: Zero-based offset within the selected message stream.
            message_limit: Maximum messages returned per call, 1-5000 (default 1000).
            fields: Optional field names to keep in each message (timestamp is
                    always kept). unknown_<n> names are accepted.
            output_format: "verbose" (default; every field with decoder
                           metadata), "compact" ({name: value}, nulls dropped,
                           units listed once), or "columnar" (compact values
                           as per-type arrays under "columns"), or
                           "device_summary" (sensor health; ignores
                           message_types, fields, and pagination).
            every_n: Keep every nth record message, 1-3600 (default 1, all).
        """
        if not FITPARSE_AVAILABLE:
            return (
                "fitparse library is not installed. "
                "Install it with: pip install fitparse"
            )

        try:
            activity_id = int(activity_id)
            from garminconnect import Garmin

            downloaded = garmin_client.download_activity(
                activity_id,
                dl_fmt=Garmin.ActivityDownloadFormat.ORIGINAL,
            )
            if not downloaded:
                return f"No FIT data returned for activity {activity_id}"

            raw = bytes(downloaded)
            try:
                size_budget = FIT_MESSAGES_MAX_RESPONSE_CHARS
                while True:
                    parsed = _parse_fit_messages(
                        raw,
                        message_types=message_types,
                        include_records=include_records,
                        message_offset=message_offset,
                        message_limit=message_limit,
                        fields=fields,
                        output_format=output_format,
                        max_response_chars=size_budget,
                        every_n=every_n,
                    )
                    result = {
                        "activity_id": activity_id,
                        "source": "garmin_original_fit",
                        **parsed,
                    }
                    text = _dump_fit_messages_result(result, output_format)
                    # The page size is estimated; shrink the budget until the
                    # dumped response fits or only one message remains.
                    if (
                        len(text) <= FIT_MESSAGES_MAX_RESPONSE_CHARS
                        or "pagination" not in parsed
                        or parsed["pagination"]["returned_count"] <= 1
                    ):
                        return text
                    size_budget = int(
                        size_budget * FIT_MESSAGES_MAX_RESPONSE_CHARS
                        / len(text) * 0.95
                    )
            except Exception as parse_err:
                return json.dumps({
                    "error": str(parse_err),
                    "activity_id": activity_id,
                    "debug": {
                        "download_size_bytes": len(raw),
                        "first_16_bytes_hex": raw[:16].hex(),
                        "hint": (
                            "1f8b = gzip, 504b = ZIP, 0e10/0c10 = raw FIT, "
                            "3c or 7b = HTML/JSON error from Garmin"
                        ),
                    },
                }, indent=2)
        except Exception as e:
            return f"Error downloading FIT data for activity {activity_id}: {str(e)}"

    @app.tool()
    async def get_activity_fit_data(
        activity_id: Union[int, str],
        include_records: bool = False,
    ) -> str:
        """Download and parse FIT file for an activity to expose advanced cycling data.

        Returns data not available through the standard REST API, including:
        - DI2 / electronic shifting events with cadence at time of shift, grade at shift,
          gear combinations, shift quality classification, and terrain-grouped shift analysis
        - Cycling dynamics per session and lap: platform center offset (PCO), left/right power
          balance, torque effectiveness, pedal smoothness
        - Variability Index (NP / avg_power) per session and lap
        - Climb detection with VAM (vertical ascent rate), avg power/cadence/HR per climb,
          and W/kg per climb (using the latest Garmin weigh-in on or before the ride,
          up to 90 days back; rider_weight_date says which weigh-in was used)
        - Grade-correlated stats: avg power, cadence, HR broken down by terrain steepness
        - Grade comes from the device's per-record grade field when present; otherwise
          it is derived from altitude and distance (~100 m window). grade_source
          ("device" | "derived") says which
        - HR drift / cardiac drift coefficient (aerobic decoupling for rides ≥60 min)
        - Temperature correlation: avg HR/power in hottest vs. coolest portions of ride
        - Power Duration Curve: best mean maximal power at 5s, 30s, 1min, 5min, 10min, 20min, 60min
        - Optional full per-second time series when include_records=True

        Multisport files (triathlon, duathlon) contain one session per leg. For
        these, the response adds multisport=true and a sessions list with every
        leg; session and the record-based analyses (power curve, climbs, grade,
        HR drift, temperature) describe one leg only — the cycling leg if there
        is exactly one, else the longest — given by analyzed_session_index and
        explained in analysis_note. Laps and records still cover all legs.

        Shift quality:
        - proactive: shifted at 70-100 rpm (ideal cadence range)
        - reactive: shifted below 70 rpm (already grinding before shifting)
        - coasting: shifted at 0 rpm (mid-stop or freewheeling)
        - spun_out: shifted above 100 rpm (waited too long in easy gear)

        Note: DI2 data requires Shimano Di2 / SRAM eTap. Cycling dynamics require a
        compatible power meter (e.g., Garmin Rally, Favero Assioma, PowerTap P1 pedals).

        Args:
            activity_id: Garmin activity ID
            include_records: Include full per-second time series (default False).
                             Warning: adds significant data volume for long rides.
        """
        if not FITPARSE_AVAILABLE:
            return (
                "fitparse library is not installed. "
                "Install it with: pip install fitparse"
            )

        try:
            activity_id = int(activity_id)
            from garminconnect import Garmin

            fit_bytes = garmin_client.download_activity(
                activity_id,
                dl_fmt=Garmin.ActivityDownloadFormat.ORIGINAL,
            )

            if not fit_bytes:
                return f"No FIT data returned for activity {activity_id}"

            raw = bytes(fit_bytes)

            try:
                parsed = _parse_fit(raw, include_records=include_records)
            except Exception as parse_err:
                return json.dumps({
                    "error": str(parse_err),
                    "debug": {
                        "total_bytes": len(raw),
                        "first_16_bytes_hex": raw[:16].hex(),
                        "hint": (
                            "1f8b = gzip, 504b = ZIP, 0e10/0c10 = raw FIT, "
                            "3c or 7b = HTML/JSON error from Garmin"
                        ),
                    }
                }, indent=2)

            parsed["activity_id"] = activity_id

            # W/kg: latest weigh-in on or before the ride's local date.
            # Weigh-in calendarDates are local, FIT start_time is UTC.
            session = parsed.get("session") or {}
            activity_date = session.get("start_date_local") or _activity_local_date(
                activity_id
            )
            if not activity_date:
                start_time_str = session.get("start_time", "")
                activity_date = start_time_str[:10] if start_time_str else None
            if activity_date:
                weight = _get_rider_weight_kg(activity_date)
                if weight:
                    weight_kg, weigh_in_date = weight
                    parsed["rider_weight_kg"] = weight_kg
                    parsed["rider_weight_date"] = weigh_in_date
                    # W/kg for session avg power and NP
                    avg_w = session.get("avg_power_w")
                    np_w = session.get("normalized_power_w")
                    if avg_w:
                        session["avg_w_per_kg"] = round(avg_w / weight_kg, 2)
                    if np_w:
                        session["normalized_w_per_kg"] = round(np_w / weight_kg, 2)
                    # W/kg per climb
                    for climb in (parsed.get("climbs") or []):
                        climb_w = climb.get("avg_power_w")
                        if climb_w:
                            climb["avg_w_per_kg"] = round(climb_w / weight_kg, 2)

            return json.dumps(parsed, indent=2, default=str)

        except Exception as e:
            return f"Error downloading FIT data for activity {activity_id}: {str(e)}"

    @app.tool()
    async def analyze_swim_activity(activity_id: Union[int, str], include_lengths: bool = False) -> str:
        """Analyse a pool swim lap by lap: pace, strokes per length and SWOLF.

        Rest laps are listed with their duration. by_workout_step groups the
        swim laps by the structured-workout step they belong to, so prescribed
        and swum paces can be compared.

        A drill entry added at the end to make up lengths the watch missed is
        recorded by Garmin as impossibly fast lengths; it is reported as a
        distance_correction and counted in recorded_distance_m, but not in
        pace or SWOLF. Laps where one length took much longer than the others
        are flagged possible_missed_length.

        Args:
            activity_id: A lap_swimming activity ID
            include_lengths: Also return each length (default false)
        """
        try:
            from garmin_mcp.swim_analysis import analyze_laps
            splits = garmin_client.get_activity_splits(int(activity_id))
            if not splits or not splits.get("lapDTOs"):
                return f"No laps found for activity {activity_id}."
            result = analyze_laps(splits, include_lengths)
            if not result["summary"]["swim_distance_m"]:
                return f"Activity {activity_id} has no pool lengths; is it a lap_swimming activity?"
            return json.dumps({"activity_id": int(activity_id), **result}, indent=2)
        except Exception as e:
            return f"Error analysing swim activity: {str(e)}"

    @app.tool()
    async def estimate_css(num_activities: int = 10) -> str:
        """Estimate critical swim speed (CSS) from recent pool swims.

        Uses clean continuous freestyle laps of 100 m (or 100 yd) or more (no
        drills, mixed strokes, distance corrections, possible missed lengths, or
        steps of the followed workout swum with fins, pull buoy or paddles):
        - critical_speed_fit (preferred): distance = CS * time + D' over the
          best effort at each distance; needs one effort of 300 m or more, and
          only uses efforts that were about equally hard (an easy long swim next
          to hard short ones is left out, and a D' outside 0-60 m is rejected).
        - riegel_extrapolation otherwise: from the best effort (150 m+ preferred)
          predicts 200 m and 400 m times with Riegel's fatigue law (exponent
          1.05, range 1.03-1.08) and applies CSS = (T400 - T200) / 2. Works with
          ordinary 100-200 m repeats.
        per_activity gives one Riegel estimate per session to follow the trend.

        These are estimates from training laps, not a measured CSS: an effort
        that was not near-maximal gives a slower CSS, and 100 m efforts tend
        to give a faster one. Say so when using the result, e.g. as
        create_swim_workout's css_seconds_per_100m.

        Args:
            num_activities: Recent lap_swimming activities to read (default 10, max 30)
        """
        try:
            from garmin_mcp.swim_analysis import estimate_css as _estimate
            num_activities = max(1, min(int(num_activities), 30))
            activities = garmin_client.get_activities(0, num_activities * 2, activitytype="swimming") or []
            pool = [a for a in activities
                    if str((a.get("activityType") or {}).get("typeKey", "")) == "lap_swimming"][:num_activities]
            if not pool:
                return "No lap_swimming activities found."
            from garmin_mcp.swim_analysis import equipment_step_indexes, find_workout_id

            def rate_limited(error):
                text = str(error)
                return getattr(error, "status_code", None) == 429 or "429" in text or "Too Many Requests" in text

            inputs, failed, workouts = [], [], {}
            stopped = None
            for activity in pool:
                activity_id = activity.get("activityId")
                try:
                    splits = garmin_client.get_activity_splits(activity_id)
                except Exception as e:
                    failed.append({"activity_id": activity_id, "error": str(e)})
                    if rate_limited(e):
                        stopped = "Garmin's rate limit (HTTP 429) was hit; the remaining activities were not read."
                        break
                    continue
                entry = {"activity_id": activity_id, "date": (activity.get("startTimeLocal") or "")[:10],
                         "splits": splits}
                if any(lap.get("wktStepIndex") is not None for lap in (splits or {}).get("lapDTOs") or []):
                    try:
                        workout_id = find_workout_id(activity) or find_workout_id(garmin_client.get_activity(activity_id))
                        if workout_id and workout_id not in workouts:
                            workouts[workout_id] = garmin_client.get_workout_by_id(workout_id)
                        if workout_id and isinstance(workouts.get(workout_id), dict):
                            entry["exclude_steps"] = equipment_step_indexes(workouts[workout_id])
                    except Exception as e:
                        entry["workout_error"] = str(e)
                inputs.append(entry)
            if not inputs and failed:
                return json.dumps({"status": "fetch_failed",
                                   "message": stopped or "Could not read the laps of any recent pool swim.",
                                   "failed_activities": failed}, indent=2)
            result = _estimate([{k: v for k, v in x.items() if k != "workout_error"} for x in inputs])
            if failed:
                result["failed_activities"] = failed
            if stopped:
                result["stopped_early"] = stopped
            unchecked = [x["activity_id"] for x in inputs if x.get("workout_error")]
            if unchecked:
                result["equipment_unchecked_activities"] = unchecked
            return json.dumps(result, indent=2)
        except Exception as e:
            return f"Error estimating CSS: {str(e)}"

    @app.tool()
    async def get_power_duration_curve(
        num_activities: int = 20,
        activity_type: str = "cycling",
    ) -> str:
        """Get season-best Power Duration Curve across recent activities.

        Downloads FIT files for recent activities of the requested type and computes best mean maximal
        power at each standard duration. Returns season bests with which activity and date
        each best came from.

        Durations: 5s (sprint), 30s, 1min, 5min (VO2 max proxy), 10min, 20min (FTP proxy), 60min

        Use the 20-minute best × 0.95 as a strong FTP estimate without a formal test.

        Warning: downloads multiple FIT files — may take 30-60 seconds for 20 activities.

        Args:
            num_activities: Number of recent activities matching activity_type to request
                            (default 20, max 50)
            activity_type: Activity type to filter (default "cycling")
        """
        if not FITPARSE_AVAILABLE:
            return "fitparse library is not installed. Install it with: pip install fitparse"

        MAX_ACTIVITIES = 50
        num_activities = min(num_activities, MAX_ACTIVITIES)

        try:
            from garminconnect import Garmin

            # Filter before applying the count so other sports do not consume
            # the requested window on multi-sport accounts.
            requested_type = activity_type.lower()
            activities = garmin_client.get_activities(
                0, num_activities, activitytype=requested_type
            )
            if not activities:
                return "No activities found."

            # Filter by sport type. A parent type also matches its subtypes via
            # parentTypeId (virtual_run, ultra_run -> running; virtual_ride,
            # road_biking -> cycling) even when the subtype's typeKey does not
            # contain the parent's name. "cycling" also matches the *_biking typeKeys;
            # other types must not pull in bike power.
            parent_type_id = _PARENT_TYPE_IDS.get(requested_type)

            def _matches(a):
                a_type = a.get("activityType") or {}
                type_key = str(a_type.get("typeKey", "")).lower()
                parent_id = str(a_type.get("parentTypeId", ""))
                return (
                    requested_type in type_key
                    or requested_type == parent_id
                    or (parent_type_id is not None and parent_id == str(parent_type_id))
                    or (requested_type == "cycling" and "biking" in type_key)
                )

            cycling_activities = [a for a in activities if _matches(a)]

            if not cycling_activities:
                return f"No {activity_type} activities found in the last {num_activities} activities."

            # Season bests: duration_label -> {watts, activity_id, date}
            season_bests: Dict[str, Any] = {}
            processed = 0
            errors = 0
            last_error: Optional[Exception] = None

            for activity in cycling_activities:
                act_id = activity.get("activityId")
                act_date = str(activity.get("startTimeLocal", ""))[:10]
                if not act_id:
                    continue

                try:
                    fit_bytes = garmin_client.download_activity(
                        act_id,
                        dl_fmt=Garmin.ActivityDownloadFormat.ORIGINAL,
                    )
                    if not fit_bytes:
                        raise ValueError(f"No FIT data returned for activity {act_id}")

                    raw = bytes(fit_bytes)
                    extracted = _extract_fit_bytes(raw)
                    fitfile = fitparse.FitFile(io.BytesIO(extracted))

                    # Extract just the power records (with timestamps for 1 Hz resampling)
                    act_records = []
                    for msg in fitfile.get_messages("record"):
                        p = msg.get_value("power")
                        act_records.append({"power_w": p, "timestamp": msg.get_value("timestamp")})

                    pdc = _compute_power_duration_curve(act_records)
                    if pdc:
                        for label, watts in pdc.items():
                            if label not in season_bests or watts > season_bests[label]["watts"]:
                                season_bests[label] = {
                                    "watts": watts,
                                    "activity_id": act_id,
                                    "date": act_date,
                                }
                    processed += 1

                except Exception as e:
                    errors += 1
                    last_error = e
                    continue

            if not season_bests:
                if last_error and not processed:
                    raise last_error
                message = f"No power data found across {processed} activities."
                if errors:
                    message += f" {errors} more could not be read. Last error: {last_error}"
                return message

            # Order by duration
            ordered = {label: season_bests[label] for label in _PDC_LABELS if label in season_bests}

            # FTP estimate from 20min best
            ftp_estimate = None
            if "20min" in ordered:
                ftp_estimate = round(ordered["20min"]["watts"] * 0.95)

            return json.dumps({
                "activities_analyzed": processed,
                "activities_skipped": errors,
                "ftp_estimate_w": ftp_estimate,
                "ftp_note": "Estimated as 95% of 20-minute best power",
                "season_bests": ordered,
            }, indent=2)

        except Exception as e:
            return f"Error computing power duration curve: {str(e)}"

    @app.tool()
    async def download_activity_file(
        activity_id: Union[int, str],
        format: str = "fit",
        output_dir: Optional[str] = None,
    ) -> str:
        """Download an activity and save it to disk as a file.

        Saves the activity in the requested format. Defaults to the original .fit
        file; Garmin also supports gpx, tcx, and csv.

        Directory resolution (first match wins):
          1. output_dir argument (one-off; not persisted)
          2. GARMIN_FIT_DOWNLOAD_DIR environment variable
          3. persisted config (set via set_fit_download_dir)
        If none is configured, returns status "needs_setup" with a suggested
        default (the server's current working directory). In that case, ask the
        user where to save, call set_fit_download_dir(path), then call this tool
        again.

        Files are named "{activity_id}.{ext}" and overwrite any existing file.

        Args:
            activity_id: Garmin activity ID
            format: One of fit, gpx, tcx, csv (default fit)
            output_dir: Optional one-off directory override (not persisted)
        """
        try:
            fmt = str(format).strip().lower()
            from garminconnect import Garmin

            format_map = {
                "fit": Garmin.ActivityDownloadFormat.ORIGINAL,
                "gpx": Garmin.ActivityDownloadFormat.GPX,
                "tcx": Garmin.ActivityDownloadFormat.TCX,
                "csv": Garmin.ActivityDownloadFormat.CSV,
            }
            if fmt not in format_map:
                return json.dumps({
                    "error": f"Invalid format '{format}'.",
                    "valid_formats": list(format_map.keys()),
                }, indent=2)

            download_dir = _resolve_download_dir(output_dir)
            if download_dir is None:
                return json.dumps({
                    "status": "needs_setup",
                    "suggested_default": os.getcwd(),
                    "config_path": os.path.expanduser(_get_fit_config_path()),
                    "message": (
                        "No download directory configured. Ask the user where to "
                        "save activity files (offer the current working directory "
                        "as the default), then call set_fit_download_dir(path) "
                        "before downloading."
                    ),
                }, indent=2)

            activity_id = numeric_id(activity_id, "activity_id")
            os.makedirs(download_dir, exist_ok=True)

            data = garmin_client.download_activity(
                activity_id, dl_fmt=format_map[fmt]
            )
            if not data:
                return f"No {fmt} data returned for activity {activity_id}"

            raw = bytes(data)
            if fmt == "fit":
                try:
                    payload = _extract_fit_bytes(raw)
                except Exception as extract_err:
                    return json.dumps({
                        "error": str(extract_err),
                        "debug": {
                            "total_bytes": len(raw),
                            "first_16_bytes_hex": raw[:16].hex(),
                            "hint": (
                                "1f8b = gzip, 504b = ZIP, 0e10/0c10 = raw FIT, "
                                "3c or 7b = HTML/JSON error from Garmin"
                            ),
                        },
                    }, indent=2)
            else:
                payload = raw

            file_path = os.path.join(download_dir, f"{activity_id}.{fmt}")
            with open(file_path, "wb") as f:
                f.write(payload)

            return json.dumps({
                "activity_id": activity_id,
                "format": fmt,
                "file_path": os.path.abspath(file_path),
                "size_bytes": len(payload),
                "message": "Activity file saved.",
            }, indent=2)

        except Exception as e:
            return f"Error downloading activity {activity_id}: {str(e)}"

    @app.tool()
    async def set_fit_download_dir(path: str) -> str:
        """Set and persist the default directory for downloaded activity files.

        Stores the absolute path in a small JSON config file
        (~/.garminconnect_fit_config.json, overridable via GARMIN_FIT_CONFIG) so
        download_activity_file can save files without asking again.

        Args:
            path: Directory where activity files (.fit/.gpx/.tcx/.csv) are saved.
                  Pass the current working directory to keep files where the
                  server runs.
        """
        try:
            abspath = os.path.abspath(os.path.expanduser(path))
            os.makedirs(abspath, exist_ok=True)
            _write_fit_config(abspath)
            return json.dumps({
                "download_dir": abspath,
                "config_path": os.path.expanduser(_get_fit_config_path()),
                "message": "Default FIT download directory configured.",
            }, indent=2)
        except Exception as e:
            return f"Error setting FIT download directory: {str(e)}"

    return app
