from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class ShipTradeStats:
    """Ship constraints used for Spansh trade-loop planning."""
    ship_type: str
    ship_display: str
    ship_size: str  # S / M / L / ''
    cargo_capacity: int
    cargo_used: int
    cargo_free: int
    max_jump_range: float | None  # Loadout MaxJumpRange (LY)
    trade_jump_range: float  # LY passed to Spansh max_hop_distance
    requires_large_pad: bool
    origin_system: str
    origin_station: str

    def summary_lines(self) -> list[str]:
        rng = f'{self.max_jump_range:.2f} LY' if self.max_jump_range else 'unknown'
        return [
            f'Ship: {self.ship_display or self.ship_type or "unknown"} (pad {self.ship_size or "?"})',
            f'Cargo: {self.cargo_free}/{self.cargo_capacity} t free',
            f'Max jump range: {rng}',
            f'Trade hop range: {self.trade_jump_range:.2f} LY',
            f'Origin: {self.origin_system or "?"} / {self.origin_station or "(any station)"}',
        ]


def pad_requires_large(ship_size: str | None) -> bool:
    return (ship_size or '').upper() == 'L'


def build_ship_trade_stats(ap) -> ShipTradeStats:
    """Build trade planning stats from journal + Status + AP config."""
    from EDJournal import get_ship_fullname

    ship: dict[str, Any] = ap.jn.ship_state()
    status = ap.status.get_cleaned_data()

    capacity = int(ship.get('cargo_capacity') or 0)
    used_raw = status.get('Cargo')
    try:
        used = int(float(used_raw)) if used_raw is not None else 0
    except (TypeError, ValueError):
        used = 0
    if capacity > 0:
        used = max(0, min(used, capacity))
        free = max(0, capacity - used)
    else:
        free = 0

    max_jr = ship.get('max_jump_range')
    try:
        max_jr_f = float(max_jr) if max_jr is not None else None
    except (TypeError, ValueError):
        max_jr_f = None

    override = float(ap.config.get('TradeJumpRange', 0) or 0)
    if override > 0:
        trade_jr = override
    elif max_jr_f and max_jr_f > 0:
        trade_jr = max_jr_f
    else:
        trade_jr = float(ap.config.get('TradeLoopDefaultJumpRange', 30.0))

    ship_type = (ship.get('type') or '') or ''
    ship_size = (ship.get('ship_size') or '') or ''
    return ShipTradeStats(
        ship_type=ship_type,
        ship_display=get_ship_fullname(ship_type) if ship_type else '',
        ship_size=ship_size,
        cargo_capacity=capacity,
        cargo_used=used,
        cargo_free=free,
        max_jump_range=max_jr_f,
        trade_jump_range=trade_jr,
        requires_large_pad=pad_requires_large(ship_size),
        origin_system=(ship.get('cur_star_system') or '') or '',
        origin_station=(ship.get('cur_station') or '') or '',
    )
