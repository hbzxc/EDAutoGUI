from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from EDlogger import logger
from PowerplayData import (
    DELIVERY_POWER_STATES,
    PICKUP_POWER_STATES,
    reinforcement_commodity_for,
    spansh_power_name,
)
from ShipTradeStats import ShipTradeStats, build_ship_trade_stats
from SpanshClient import SpanshClient, SpanshError


@dataclass
class PowerplayLoop:
    """Pickup (Stronghold/Fortified) → deliver (friendly) reinforcement loop."""
    power: str
    commodity: str
    pickup_system: str
    pickup_station: str
    pickup_state: str
    deliver_system: str
    deliver_station: str
    deliver_state: str
    distance_ly: float  # pickup → deliver
    origin_ly: float  # current system → pickup
    jumps_est: int
    pickup_arrival_ls: float = 0.0
    deliver_arrival_ls: float = 0.0
    score: float = 0.0

    @property
    def label(self) -> str:
        return (
            f'{self.commodity}: {self.pickup_system}/{self.pickup_station} '
            f'({self.pickup_state}) → {self.deliver_system}/{self.deliver_station} '
            f'({self.deliver_state}) [{self.distance_ly:.1f} ly, ~{self.jumps_est}j]'
        )


@dataclass
class PowerplaySearchResult:
    loops: list[PowerplayLoop] = field(default_factory=list)
    error: str = ''
    power: str = ''
    commodity: str = ''
    stats: ShipTradeStats | None = None


def _station_service_names(row: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for svc in row.get('services') or []:
        if isinstance(svc, dict):
            n = svc.get('name') or svc.get('Name')
        else:
            n = svc
        if n:
            names.add(str(n))
    return names


def _is_powerplay_dock(row: dict[str, Any], allow_planetary: bool) -> bool:
    if row.get('is_planetary') and not allow_planetary:
        return False
    services = _station_service_names(row)
    if 'Powerplay' not in services:
        return False
    if 'Dock' not in services and 'dock' not in {s.lower() for s in services}:
        # Some entries only list Autodock
        if 'Autodock' not in services:
            return False
    stype = (row.get('type') or '').lower()
    if 'mega ship' in stype or 'megaship' in stype:
        return False
    if 'fleet carrier' in stype:
        return False
    return True


def _best_station_in_system(
    client: SpanshClient,
    system: str,
    *,
    power: str,
    allow_planetary: bool,
    max_arrival_ls: float,
) -> dict[str, Any] | None:
    """Pick the nearest-to-star Powerplay dock in a system."""
    try:
        data = client.stations_search(
            filters={
                'system_name': {'value': [system]},
                'services': {'value': ['Powerplay']},
            },
            reference_system=system,
            size=40,
            page=0,
            sort=[{'distance_to_arrival': {'direction': 'asc'}}],
        )
    except SpanshError as e:
        logger.warning(f'Powerplay stations in {system}: {e}')
        return None
    candidates: list[tuple[float, dict[str, Any]]] = []
    for row in data.get('results') or []:
        if not _is_powerplay_dock(row, allow_planetary):
            continue
        try:
            arr = float(row.get('distance_to_arrival') or 0)
        except (TypeError, ValueError):
            arr = 0.0
        if max_arrival_ls > 0 and arr > max_arrival_ls:
            continue
        candidates.append((arr, row))
    if not candidates:
        return None
    candidates.sort(key=lambda t: t[0])
    return candidates[0][1]


class PowerplayFinder:
    """Discover reinforcement pickup→delivery station loops via Spansh."""

    def __init__(self, ap, client: SpanshClient | None = None):
        self.ap = ap
        self.client = client or SpanshClient(user_agent='EDAutoGUI-Powerplay/1.0')

    def resolved_power(self) -> str:
        ship = self.ap.jn.ship_state()
        power = (ship.get('powerplay_power') or '').strip()
        if not power:
            power = str(self.ap.config.get('PowerplayPower') or '').strip()
        return power

    def find_loops(
        self,
        stats: ShipTradeStats | None = None,
        progress: Callable[[str], None] | None = None,
    ) -> PowerplaySearchResult:
        def report(msg: str) -> None:
            if progress:
                try:
                    progress(msg)
                except Exception:
                    pass

        stats = stats or build_ship_trade_stats(self.ap)
        out = PowerplaySearchResult(stats=stats)

        power = self.resolved_power()
        if not power:
            out.error = (
                'Pledged Power unknown. Pledge in-game (so the journal logs Powerplay) '
                'or set PowerplayPower in AP.json.'
            )
            return out
        spansh_power = spansh_power_name(power)
        commodity = reinforcement_commodity_for(power)
        if not commodity:
            out.error = f'No reinforcement commodity mapped for Power "{power}".'
            return out
        out.power = power
        out.commodity = commodity

        origin = stats.origin_system
        if not origin:
            out.error = 'Current star system unknown (check journal).'
            return out

        hop = float(stats.trade_jump_range or 0) or float(
            self.ap.config.get('PowerplayDefaultJumpRange', 30) or 30
        )
        max_jumps = int(self.ap.config.get('PowerplayMaxJumps', 3) or 3)
        max_jumps = max(1, min(max_jumps, 8))
        max_ly = hop * max_jumps
        max_arrival = float(self.ap.config.get('PowerplayMaxArrivalLs', 0) or 0)
        allow_planetary = bool(self.ap.config.get('PowerplayAllowPlanetary', False))
        limit = int(self.ap.config.get('PowerplayResultLimit', 20) or 20)
        limit = max(1, min(limit, 50))
        pickup_sys_limit = int(self.ap.config.get('PowerplayPickupSystemLimit', 12) or 12)
        deliver_sys_limit = int(self.ap.config.get('PowerplayDeliverSystemLimit', 20) or 20)

        report(f'Searching {spansh_power} Stronghold/Fortified pickups within {max_ly:.0f} LY…')
        try:
            pickup_data = self.client.systems_search(
                filters={
                    'power': {'value': [spansh_power]},
                    'power_state': {'value': list(PICKUP_POWER_STATES)},
                    'distance': {'max': max_ly},
                },
                reference_system=origin,
                size=pickup_sys_limit,
                page=0,
            )
        except SpanshError as e:
            out.error = f'Spansh pickup search failed: {e}'
            return out

        pickup_systems: list[dict[str, Any]] = []
        for row in pickup_data.get('results') or []:
            ctrl = (row.get('controlling_power') or '').strip()
            powers = row.get('power') or []
            if isinstance(powers, str):
                powers = [powers]
            if ctrl and ctrl != spansh_power and spansh_power not in powers:
                continue
            if ctrl and ctrl != spansh_power:
                # Contested / multi-power — prefer controlling match
                if spansh_power not in powers:
                    continue
            pickup_systems.append(row)

        if not pickup_systems:
            out.error = f'No {spansh_power} Fortified/Stronghold systems within {max_ly:.0f} LY.'
            return out

        report(f'Resolving Power Contact stations for {len(pickup_systems)} pickup systems…')
        pickups: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for sys_row in pickup_systems:
            sys_name = sys_row.get('name') or ''
            if not sys_name:
                continue
            stn = _best_station_in_system(
                self.client,
                sys_name,
                power=spansh_power,
                allow_planetary=allow_planetary,
                max_arrival_ls=max_arrival,
            )
            if stn:
                pickups.append((sys_row, stn))

        if not pickups:
            out.error = 'No dockable Powerplay stations found in nearby Stronghold/Fortified systems.'
            return out

        report(f'Searching friendly delivery systems within {max_ly:.0f} LY…')
        try:
            deliver_data = self.client.systems_search(
                filters={
                    'power': {'value': [spansh_power]},
                    'power_state': {'value': list(DELIVERY_POWER_STATES)},
                    'distance': {'max': max_ly},
                },
                reference_system=origin,
                size=deliver_sys_limit,
                page=0,
            )
        except SpanshError as e:
            out.error = f'Spansh delivery search failed: {e}'
            return out

        deliver_systems: list[dict[str, Any]] = []
        for row in deliver_data.get('results') or []:
            ctrl = (row.get('controlling_power') or '').strip()
            if ctrl and ctrl != spansh_power:
                continue
            deliver_systems.append(row)

        report(f'Resolving delivery stations ({len(deliver_systems)} systems)…')
        deliveries: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for sys_row in deliver_systems:
            sys_name = sys_row.get('name') or ''
            if not sys_name:
                continue
            stn = _best_station_in_system(
                self.client,
                sys_name,
                power=spansh_power,
                allow_planetary=allow_planetary,
                max_arrival_ls=max_arrival,
            )
            if stn:
                deliveries.append((sys_row, stn))

        if not deliveries:
            out.error = 'No dockable Powerplay stations found for delivery.'
            return out

        loops: list[PowerplayLoop] = []
        for p_sys, p_stn in pickups:
            p_name = p_sys.get('name') or ''
            try:
                p_origin_ly = float(p_sys.get('distance') or 0)
            except (TypeError, ValueError):
                p_origin_ly = 0.0
            px = float(p_sys.get('x') or 0)
            py = float(p_sys.get('y') or 0)
            pz = float(p_sys.get('z') or 0)
            try:
                p_arr = float(p_stn.get('distance_to_arrival') or 0)
            except (TypeError, ValueError):
                p_arr = 0.0

            for d_sys, d_stn in deliveries:
                d_name = d_sys.get('name') or ''
                if not d_name or d_name.upper() == p_name.upper():
                    # Cannot reinforce a system with its own supplies
                    continue
                dx = float(d_sys.get('x') or 0)
                dy = float(d_sys.get('y') or 0)
                dz = float(d_sys.get('z') or 0)
                dist = ((dx - px) ** 2 + (dy - py) ** 2 + (dz - pz) ** 2) ** 0.5
                if dist > max_ly * 1.25:
                    continue
                try:
                    d_arr = float(d_stn.get('distance_to_arrival') or 0)
                except (TypeError, ValueError):
                    d_arr = 0.0
                jumps = max(1, int(dist / hop) + (1 if dist % hop > 0.05 else 0)) if hop > 0 else 1
                # Prefer short haul + nearby pickup
                score = dist + 0.35 * p_origin_ly + 0.0001 * (p_arr + d_arr)
                loops.append(
                    PowerplayLoop(
                        power=power,
                        commodity=commodity,
                        pickup_system=p_name,
                        pickup_station=str(p_stn.get('name') or ''),
                        pickup_state=str(p_sys.get('power_state') or ''),
                        deliver_system=d_name,
                        deliver_station=str(d_stn.get('name') or ''),
                        deliver_state=str(d_sys.get('power_state') or ''),
                        distance_ly=dist,
                        origin_ly=p_origin_ly,
                        jumps_est=jumps,
                        pickup_arrival_ls=p_arr,
                        deliver_arrival_ls=d_arr,
                        score=score,
                    )
                )

        loops.sort(key=lambda L: L.score)
        out.loops = loops[:limit]
        if not out.loops:
            out.error = 'No valid pickup→delivery pairs (same-system pairs excluded).'
        else:
            report(f'Found {len(out.loops)} reinforcement loops.')
        return out

    def auto_select(self, loops: list[PowerplayLoop]) -> PowerplayLoop | None:
        return loops[0] if loops else None

    def export_waypoints(
        self,
        loop: PowerplayLoop,
        filepath: str = './waypoints/powerplay_reinforce.json',
    ) -> str:
        """Write Collect → Deliver → REPEAT waypoint JSON."""
        qty = 999  # cargo-resume marker; actual collect takes max allocation
        data = {
            'GlobalShoppingList': {
                'SystemName': '',
                'StationName': '',
                'GalaxyBookmarkType': '',
                'GalaxyBookmarkNumber': 0,
                'SystemBookmarkType': '',
                'SystemBookmarkNumber': 0,
                'SellCommodities': {},
                'BuyCommodities': {},
                'Comment': 'Powerplay reinforcement loop (EDAutoGUI)',
                'UpdateCommodityCount': False,
                'FleetCarrierTransfer': False,
                'Skip': True,
                'Completed': False,
            },
            '1': {
                'SystemName': loop.pickup_system,
                'StationName': loop.pickup_station,
                'GalaxyBookmarkType': '',
                'GalaxyBookmarkNumber': 0,
                'SystemBookmarkType': 'Nav Panel OCR',
                'SystemBookmarkNumber': 1,
                'SellCommodities': {},
                'BuyCommodities': {},
                'CollectPowerReinforcement': True,
                'DeliverPowerReinforcement': False,
                'PowerplayCommodity': loop.commodity,
                'PowerplayPower': loop.power,
                'Comment': f'Collect {loop.commodity} @ {loop.pickup_system} ({loop.pickup_state})',
                'UpdateCommodityCount': False,
                'FleetCarrierTransfer': False,
                'Skip': False,
                'Completed': False,
            },
            '2': {
                'SystemName': loop.deliver_system,
                'StationName': loop.deliver_station,
                'GalaxyBookmarkType': '',
                'GalaxyBookmarkNumber': 0,
                'SystemBookmarkType': 'Nav Panel OCR',
                'SystemBookmarkNumber': 1,
                # SellCommodities used by cargo-resume sync
                'SellCommodities': {loop.commodity: qty},
                'BuyCommodities': {},
                'CollectPowerReinforcement': False,
                'DeliverPowerReinforcement': True,
                'PowerplayCommodity': loop.commodity,
                'PowerplayPower': loop.power,
                'Comment': f'Deliver {loop.commodity} @ {loop.deliver_system} ({loop.deliver_state})',
                'UpdateCommodityCount': False,
                'FleetCarrierTransfer': False,
                'Skip': False,
                'Completed': False,
            },
            '3': {
                'SystemName': 'REPEAT',
                'StationName': '',
                'GalaxyBookmarkType': '',
                'GalaxyBookmarkNumber': 0,
                'SystemBookmarkType': '',
                'SystemBookmarkNumber': 0,
                'SellCommodities': {},
                'BuyCommodities': {},
                'Comment': f'Reinforce loop for {loop.power}',
                'UpdateCommodityCount': False,
                'FleetCarrierTransfer': False,
                'Skip': False,
                'Completed': False,
            },
        }
        os.makedirs(os.path.dirname(os.path.abspath(filepath)) or '.', exist_ok=True)
        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
        logger.info(f'Powerplay reinforce waypoints written: {filepath}')
        return filepath
