"""Swim stroke, equipment and drill IDs, and how to check them.

Used by the pool builder (swimming.py), the upload validator (workouts.py),
the structure lint (workout_analysis.py) and the workout://reference/structure
resource, so the four can never disagree. The maps are Garmin's own
dictionaries (garmin_workout_types.py). IDs outside them are passed through
with a warning, never rejected, because Garmin adds entries over time.
"""
from garmin_mcp.garmin_workout_types import DRILL_TYPES, EQUIPMENT_TYPES, STROKE_TYPES

# Friendly names accepted by the builder's "stroke" / "equipment" shorthands.
STROKE_ALIASES = {
    "none": 0, "choice": 0,
    "any": 1, "any_stroke": 1,
    "back": 2, "backstroke": 2, "costas": 2,
    "breast": 3, "breaststroke": 3, "brucos": 3, "bruços": 3,
    "drill": 4, "tecnica": 4, "técnica": 4, "exercicio": 4, "exercício": 4,
    "fly": 5, "butterfly": 5, "mariposa": 5, "borboleta": 5,
    "free": 6, "freestyle": 6, "crawl": 6, "livres": 6,
    "im": 7, "medley": 7, "individual_medley": 7, "estilos": 7,
    "mixed": 8, "misto": 8,
    "im_by_round": 9, "individual_medley_by_round": 9,
    "reverse_im_by_round": 10, "reverse_individual_medley_by_round": 10,
}

EQUIPMENT_ALIASES = {
    "none": 0,
    "fins": 1, "barbatanas": 1, "aletas": 1,
    "kickboard": 2, "board": 2, "prancha": 2,
    "paddles": 3, "palas": 3, "palmares": 3,
    "pull_buoy": 4, "buoy": 4, "pullbuoy": 4,
    "snorkel": 5, "tubo": 5,
}

DRILL_ALIASES = {
    "kick": 1, "pernas": 1, "pontape": 1, "pontapé": 1,
    "pull": 2, "bracos": 2, "braços": 2,
    "drill": 3,
}

ENUM_FIELDS = {
    "strokeType": ("strokeTypeId", "strokeTypeKey", STROKE_TYPES),
    "equipmentType": ("equipmentTypeId", "equipmentTypeKey", EQUIPMENT_TYPES),
    "drillType": ("drillTypeId", "drillTypeKey", DRILL_TYPES),
}


def _resolve(value, aliases, mapping, label):
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a name or an integer ID, got {value!r}")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip().lower().replace("-", "_").replace(" ", "_")
        if text.isdigit():
            return int(text)
        if text in aliases:
            return aliases[text]
        names = sorted(k for k in aliases if k not in ("none",))
        raise ValueError(f"Unknown {label} {value!r}; use one of {names} or an integer ID")
    raise ValueError(f"{label} must be a name or an integer ID, got {value!r}")


def stroke_block(value) -> dict:
    """Full strokeType block from an ID or a friendly name."""
    ident = _resolve(value, STROKE_ALIASES, STROKE_TYPES, "stroke")
    return {"strokeTypeId": ident, "strokeTypeKey": STROKE_TYPES.get(ident), "displayOrder": ident}


def equipment_block(value) -> dict:
    """Full equipmentType block from an ID or a friendly name."""
    ident = _resolve(value, EQUIPMENT_ALIASES, EQUIPMENT_TYPES, "equipment")
    return {"equipmentTypeId": ident, "equipmentTypeKey": EQUIPMENT_TYPES.get(ident), "displayOrder": ident}


def drill_block(value) -> dict:
    """Full drillType block (kick, pull, drill) from an ID or a friendly name."""
    ident = _resolve(value, DRILL_ALIASES, DRILL_TYPES, "drill type")
    return {"drillTypeId": ident, "drillTypeKey": DRILL_TYPES.get(ident), "displayOrder": ident}


def check_enum_block(field: str, block: dict, path: str, repair: bool = True) -> list[dict]:
    """Check one strokeType/equipmentType/drillType block against the shared map.

    Returns lint-style issues ({code, path, message, severity}). A key that
    contradicts a known ID is an error. An ID outside the map is a warning.
    With repair=True a missing or null key (or ID) is filled in from the map,
    so {"equipmentTypeId": 1} uploads as fins instead of failing.
    """
    id_field, key_field, mapping = ENUM_FIELDS[field]
    reverse = {v: k for k, v in mapping.items() if v is not None}
    where = f"{path}.{field}"
    issues = []

    def issue(code, message, severity):
        issues.append({"code": code, "path": where, "message": message, "severity": severity})

    ident, key = block.get(id_field), block.get(key_field)
    if isinstance(ident, str) and ident.strip().isdigit():
        ident = int(ident)
        if repair:
            block[id_field] = ident
    if ident is not None and (isinstance(ident, bool) or not isinstance(ident, int)):
        issue(f"INVALID_{field.upper()}", f"{id_field} must be an integer, got {ident!r}", "error")
        return issues

    if ident is None:
        if key is None:
            return issues
        if key in reverse:
            if repair:
                block[id_field] = reverse[key]
                block.setdefault("displayOrder", reverse[key])
            return issues
        issue(f"UNKNOWN_{field.upper()}", f"{key_field} {key!r} is not in the verified map and has no {id_field}", "warning")
        return issues

    if ident in mapping:
        expected = mapping[ident]
        if key is not None and key != expected:
            issue(f"{field.upper()}_MISMATCH",
                  f"{id_field} {ident} is {expected!r} but {key_field} is {key!r}", "error")
        elif repair:
            block[key_field] = expected
            block.setdefault("displayOrder", ident)
        return issues

    if key is not None and key in reverse:
        issue(f"{field.upper()}_MISMATCH",
              f"{key_field} {key!r} is {id_field} {reverse[key]}, not {ident}", "error")
        return issues
    issue(f"UNKNOWN_{field.upper()}",
          f"{id_field} {ident} is not in the verified map {sorted(mapping)}; Garmin may store it "
          "differently than intended. Check it with get_workout_by_id(raw=true) after upload.",
          "warning")
    return issues


def reference() -> dict:
    """The swim enum section of workout://reference/structure."""
    return {
        "strokeType": {str(k): v for k, v in STROKE_TYPES.items()},
        "stroke_shape": ("{strokeTypeId, strokeTypeKey, displayOrder}; displayOrder equals the ID. "
                         "0 (or omitted) leaves the stroke to the swimmer; 1 any_stroke shows as a generic stroke."),
        "equipmentType": {str(k): v for k, v in EQUIPMENT_TYPES.items()},
        "equipment_shape": ("{equipmentTypeId, equipmentTypeKey, displayOrder}. A known ID needs its exact key or no key: "
                            "a missing or null key is filled in, a different key is rejected. Omitted means none (0)."),
        "drillType": {str(k): v for k, v in DRILL_TYPES.items()},
        "drill_shape": ("{drillTypeId, drillTypeKey, displayOrder}, with strokeType 4 (drill). In Garmin's dictionary; "
                        "not yet read back from a stored workout."),
        "unknown_ids": ("IDs outside these maps are uploaded with a warning, not rejected. "
                        "get_workout_types lists every ID Garmin defines and what changed since this map."),
        "aliases": {"stroke": sorted(STROKE_ALIASES), "equipment": sorted(EQUIPMENT_ALIASES),
                    "drill_type": sorted(DRILL_ALIASES)},
    }
