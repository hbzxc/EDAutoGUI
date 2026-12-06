"""Powerplay 2.0 allocated-resource commodity names (ship transport)."""

from __future__ import annotations

# Reinforcement (R) commodities by pledged Power (CMDR Kraag / ED Wiki tables).
# Spansh may use "A. Lavigny-Duval"; journal often uses "Arissa Lavigny-Duval".
REINFORCEMENT_COMMODITY: dict[str, str] = {
    'Aisling Duval': 'Aisling Sealed Contract',
    'Archon Delaine': 'Unmarked Military Supplies',
    'Arissa Lavigny-Duval': 'Lavigny Garrison Supplies',
    'A. Lavigny-Duval': 'Lavigny Garrison Supplies',
    'Denton Patreus': 'Patreus Field Supplies',
    'Edmund Mahon': 'Alliance Legislative Contract',
    'Felicia Winters': 'Liberal Federal Packages',
    'Jerome Archer': "Archer's Field Supplies",
    'Li Yong-Rui': 'Sirius Industrial Equipment',
    'Nakato Kaine': 'Kaine Aid Supplies',
    'Pranav Antal': 'Utopian Supplies',
    'Yuri Grom': 'Grom Military Supplies',
    'Zemina Torval': 'Torval Deeds',
}

# Canonical Spansh / filter names for each power
POWER_CANONICAL: dict[str, str] = {
    'Aisling Duval': 'Aisling Duval',
    'Archon Delaine': 'Archon Delaine',
    'Arissa Lavigny-Duval': 'A. Lavigny-Duval',
    'A. Lavigny-Duval': 'A. Lavigny-Duval',
    'Denton Patreus': 'Denton Patreus',
    'Edmund Mahon': 'Edmund Mahon',
    'Felicia Winters': 'Felicia Winters',
    'Jerome Archer': 'Jerome Archer',
    'Li Yong-Rui': 'Li Yong-Rui',
    'Nakato Kaine': 'Nakato Kaine',
    'Pranav Antal': 'Pranav Antal',
    'Yuri Grom': 'Yuri Grom',
    'Zemina Torval': 'Zemina Torval',
}

PICKUP_POWER_STATES = ('Stronghold', 'Fortified')
DELIVERY_POWER_STATES = ('Exploited', 'Fortified', 'Stronghold')


def reinforcement_commodity_for(power: str) -> str:
    """Return reinforcement commodity localised English name for a Power."""
    if not power:
        return ''
    if power in REINFORCEMENT_COMMODITY:
        return REINFORCEMENT_COMMODITY[power]
    # Case-insensitive fallback
    for key, name in REINFORCEMENT_COMMODITY.items():
        if key.upper() == power.upper():
            return name
    return ''


def spansh_power_name(power: str) -> str:
    """Map journal Power name to Spansh filter value."""
    if not power:
        return ''
    if power in POWER_CANONICAL:
        return POWER_CANONICAL[power]
    for key, canon in POWER_CANONICAL.items():
        if key.upper() == power.upper():
            return canon
    return power
