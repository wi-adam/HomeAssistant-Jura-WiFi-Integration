"""Shared conversion of stored recipes to validated library parameters."""

from __future__ import annotations

from jura_connect import (
    KIND_BYPASS,
    KIND_COFFEE_STRENGTH,
    KIND_MILK_AMOUNT,
    KIND_MILK_BREAK,
    KIND_MILK_FOAM_AMOUNT,
    KIND_TEMPERATURE,
    KIND_WATER_AMOUNT,
    ProductDef,
    ProductParam,
)

# Millilitre parameters travel as one byte of 5 ml ticks.
ML_PER_TICK = 5

# The recipe parameters of a drink and the keyword with which ``JuraClient.brew``
# takes each of them. The grinder parameters are left to the defaults of the
# library for other models. EF1139 handles its packed F2 separately.
BREW_ARGUMENT_BY_KIND = {
    KIND_COFFEE_STRENGTH: "strength",
    KIND_WATER_AMOUNT: "ml",
    KIND_TEMPERATURE: "temperature",
    KIND_MILK_AMOUNT: "milk",
    KIND_MILK_FOAM_AMOUNT: "milk_foam",
    KIND_MILK_BREAK: "milk_break",
    KIND_BYPASS: "bypass",
}


def _decode_parameter(param: ProductParam, raw: int) -> int | None:
    """Return the value in XML units that the library encodes to the byte ``raw``.

    This is the inverse of :meth:`ProductParam.encode`. Millilitre parameters are
    stored in ticks, everything else as it is; trying both and keeping the one
    that encodes back to ``raw`` leaves no room for a wrong guess. ``None`` if the
    byte is not a valid value for the parameter.
    """
    for candidate in (raw, raw * ML_PER_TICK):
        try:
            if param.encode(candidate) == raw:
                return candidate
        except ValueError:
            continue
    return None


def recipe_from_stored(definition: ProductDef, stored: str) -> dict[str, int]:
    """Turn the recipe stored on the machine into ``JuraClient.brew`` arguments.

    ``stored`` is the hex payload the machine returns for a drink (``@TM:41``).
    It uses the byte layout of the brew command, so the byte of every parameter is
    read at the offset the machine profile gives for it. Parameters that are
    missing or hold a value the profile does not accept are left out; the library
    then takes its default for them.
    """
    try:
        blob = bytes.fromhex(stored)
    except ValueError:
        return {}
    arguments: dict[str, int] = {}
    for param in definition.params:
        keyword = BREW_ARGUMENT_BY_KIND.get(param.kind)
        if keyword is None or param.offset >= len(blob):
            continue
        value = _decode_parameter(param, blob[param.offset])
        if value is not None:
            arguments[keyword] = value
    return arguments
