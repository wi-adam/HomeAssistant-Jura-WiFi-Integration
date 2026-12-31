"""J10 twin command guards for the EF1139 4.0 profile."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from jura_connect import KIND_GRINDER_RATIO, JuraClient, MachineProfile
from jura_connect.client import BREW_REPLY_MATCH

from .recipe import BREW_ARGUMENT_BY_KIND, recipe_from_stored

PROFILE = "EF1139"
HOPPER_ALERTS = frozenset({"left_bean_alert", "right_bean_alert"})
CUP = "coffee_eye_cup_detected"
# In addition to the profile's blocking errors, refuse transient states even
# if the firmware also leaves the coffee-ready bit set.
_UNSAFE = frozenset(
    {
        "welcome",
        "goodbye",
        "heating_up",
        "energy_safe",
        "coffee_rinsing",
        "system_filling",
        "system_emptying",
        "press_rinse",
        "remove_water_tank",
        "remote_screen",
        "locked_keys",
        "open_tap",
        "empty_grounds_rtc",
    }
)


def check_ready(
    client: JuraClient, timeout: float, *, drink: str | None = None
) -> None:
    """Require a full status in this session, immediately before a command."""
    status = client.read_status(timeout=timeout)
    alerts = set(status.active_alerts)
    if (
        len(status.raw) < 8
        or status.errors
        or "coffee_ready" not in alerts
        or alerts & _UNSAFE
        or any(frame.startswith(("@TV:", "@TB")) for frame in client.status_history)
    ):
        raise ValueError("J10 twin has no confirmed idle, ready state")
    if drink is None:
        return
    if CUP not in alerts:
        raise ValueError("Coffee Eye has not confirmed a cup")
    if drink in status.blocked_products or alerts & HOPPER_ALERTS:
        raise ValueError("Resolve the machine alerts before brewing")


def brew_saved(
    client: JuraClient,
    profile: MachineProfile,
    product: str,
    options: Mapping[str, Any],
    *,
    recipe_timeout: float,
    status_timeout: float,
) -> str:
    """Validate the saved recipe, preserving both parts of F2, and send once."""
    if (profile.code, profile.version) != (PROFILE, "4.0"):
        raise ValueError("Unverified J10 twin profile")
    definition = next(
        (p for p in profile.products if p.active and p.name == product), None
    )
    if definition is None:
        raise ValueError("Unknown or inactive product")
    stored = client.read_pmode_product(product, timeout=recipe_timeout)
    if stored is None:
        raise ValueError("No saved recipe returned. Factory fallback disabled")
    raw = bytes.fromhex(stored.blob)
    if len(raw) < 2 or raw[0] != definition.code:
        raise ValueError("Invalid saved product")
    saved = recipe_from_stored(definition, stored.blob)
    values = {}
    for param in definition.params:
        if param.kind == KIND_GRINDER_RATIO:
            # The library treats F2 as a whole byte, ignoring F2_H. Only accept
            # the two grind settings and three splits in the audited profile.
            if param.offset != 1 or raw[1] >> 4 not in (1, 5):
                raise ValueError("Unverified saved grinder setting")
            values[param.kind] = param.encode(raw[1] & 0x0F)
            continue
        arg = BREW_ARGUMENT_BY_KIND.get(param.kind)
        if not arg or arg not in saved:
            raise ValueError(f"Missing or invalid saved {param.kind}")
        values[param.kind] = options.get(arg, saved[arg])
    if definition.kind in {"C", "CM"} and KIND_GRINDER_RATIO not in values:
        raise ValueError("Missing grinder selection")
    if selections := options.get("preselections"):
        plan = profile.plan_preselections(definition, selections)
        if plan.product != definition or plan.byte_overwrites:
            raise ValueError("Cannot preserve this saved recipe")
        recipe = plan.build_recipe_hex(values)
    else:
        recipe = definition.build_recipe_hex(values)
    payload = bytearray.fromhex(recipe)
    if KIND_GRINDER_RATIO in values:
        if payload[1] != raw[1] & 0x0F:
            raise ValueError("Unexpected grinder encoding")
        payload[1] = raw[1]
    check_ready(client, status_timeout, drink=product)
    return client.request(
        f"@TP:{payload.hex().upper()}", match=BREW_REPLY_MATCH, timeout=status_timeout
    )
