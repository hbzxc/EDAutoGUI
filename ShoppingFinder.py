from __future__ import annotations

import json
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any

from ArdentClient import ArdentClient, ArdentError, create_trade_market_client
from EDlogger import logger
from ShipTradeStats import ShipTradeStats, build_ship_trade_stats
from SpanshClient import SpanshError


@dataclass
class ShoppingItemRequest:
    """One line on the user shopping list."""
    name: str
    quantity: int  # 0 or >=9999 → fill remaining cargo at that stop
    fill_cargo: bool = False

    @property
    def wants_fill(self) -> bool:
        return bool(self.fill_cargo) or int(self.quantity or 0) <= 0 or int(self.quantity) >= 9999


@dataclass
class ShoppingOffer:
    """A Spansh buy-market hit for one commodity."""
    commodity: str
    system: str
    station: str
    buy_price: int
    supply: int
    distance_ly: float
    arrival_ls: float
    has_large_pad: bool
    is_planetary: bool
    station_type: str
    market_updated_at: Any = None


@dataclass
class ShoppingStop:
    system: str
    station: str
    buys: dict[str, int] = field(default_factory=dict)  # commodity → qty
    buy_prices: dict[str, int] = field(default_factory=dict)
    distance_ly: float = 0.0  # from previous stop / origin
    arrival_ls: float = 0.0
    jumps_est: int = 0

    @property
    def label(self) -> str:
        items = ', '.join(f'{n}×{q}' for n, q in self.buys.items())
        return f'{self.system} / {self.station}: {items}'


@dataclass
class ShoppingRoute:
    stops: list[ShoppingStop] = field(default_factory=list)
    unfulfilled: list[str] = field(default_factory=list)
    error: str = ''
    stats: ShipTradeStats | None = None

    @property
    def label(self) -> str:
        if not self.stops:
            return '(empty route)'
        n_items = sum(len(s.buys) for s in self.stops)
        return f'{len(self.stops)} stop(s), {n_items} line(s)'


class ShoppingFinder:
    """Find stations to buy a shopping list and order a greedy multi-stop route."""

    def __init__(self, ap, client=None):
        self.ap = ap
        self.client = client or create_trade_market_client(ap)

    def set_market_source(self, source: str | None = None) -> None:
        if source is not None:
            self.ap.config['TradeMarketSource'] = str(source).strip().lower() or 'ardent'
        self.client = create_trade_market_client(self.ap)

    @property
    def market_source_name(self) -> str:
        return 'Ardent' if isinstance(self.client, ArdentClient) else 'Spansh'

    def plan_route(
        self,
        items: list[ShoppingItemRequest],
        stats: ShipTradeStats | None = None,
        progress: Callable[[str], None] | None = None,
    ) -> ShoppingRoute:
        def report(msg: str) -> None:
            if progress:
                try:
                    progress(msg)
                except Exception:
                    pass

        stats = stats or build_ship_trade_stats(self.ap)
        out = ShoppingRoute(stats=stats)

        cleaned = [i for i in items if (i.name or '').strip()]
        if not cleaned:
            out.error = 'Add at least one commodity to the shopping list.'
            return out
        if not stats.origin_system:
            out.error = 'Current star system unknown (check journal).'
            return out

        cargo_free = int(stats.cargo_free or 0)
        cargo_cap = int(stats.cargo_capacity or 0)
        if cargo_free <= 0 and cargo_cap > 0:
            out.error = 'No free cargo space — sell or unload first.'
            return out
        if cargo_free <= 0:
            cargo_free = cargo_cap or 200

        max_jumps = max(1, min(int(self.ap.config.get('ShoppingMaxJumps', 5) or 5), 8))
        hop = float(stats.trade_jump_range or 0) or float(
            self.ap.config.get('ShoppingDefaultJumpRange', 30) or 30
        )
        leg_ly = hop * max_jumps
        max_arrival = float(self.ap.config.get('ShoppingMaxArrivalLs', 0) or 0)
        require_large = bool(stats.requires_large_pad) or bool(
            self.ap.config.get('ShoppingRequireLargePad', False)
        )
        allow_planetary = bool(self.ap.config.get('ShoppingAllowPlanetary', False))
        allow_player = bool(self.ap.config.get('ShoppingAllowPlayerOwned', False))
        allow_asteroid = bool(self.ap.config.get('ShoppingAllowAsteroidBase', False))
        parallel = max(1, min(int(self.ap.config.get('ShoppingParallelQueries', 6) or 6), 10))
        per_item_limit = max(5, min(int(self.ap.config.get('ShoppingOffersPerItem', 25) or 25), 50))

        # Remaining demand
        remaining: dict[str, ShoppingItemRequest] = {}
        for it in cleaned:
            name = it.name.strip()
            remaining[name] = ShoppingItemRequest(
                name=name,
                quantity=int(it.quantity or 0),
                fill_cargo=bool(it.fill_cargo),
            )

        # Offers keyed by commodity
        offers_by_item: dict[str, list[ShoppingOffer]] = {n: [] for n in remaining}

        src_name = self.market_source_name

        def _buy_one(name: str, amount: int) -> tuple[str, list[dict[str, Any]] | None, str]:
            try:
                if isinstance(self.client, ArdentClient):
                    rows = self.client.commodity_buy(
                        stats.origin_system, name, amount, max_distance=leg_ly
                    )
                else:
                    rows = self.client.commodity_buy(stats.origin_system, name, amount)
                return name, rows, ''
            except (SpanshError, ArdentError) as e:
                return name, None, str(e)
            except Exception as e:
                logger.exception(f'ShoppingFinder commodity_buy unexpected for {name}')
                return name, None, str(e)

        report(f'Querying {src_name} buy markets ({len(remaining)} commodities)…')
        query_amounts = {}
        for name, req in remaining.items():
            if req.wants_fill:
                query_amounts[name] = max(1, cargo_free)
            else:
                query_amounts[name] = max(1, min(int(req.quantity), cargo_free))

        with ThreadPoolExecutor(max_workers=parallel) as pool:
            futs = {
                pool.submit(_buy_one, name, amt): name
                for name, amt in query_amounts.items()
            }
            done = 0
            total = len(futs)
            for fut in as_completed(futs):
                name, rows, err = fut.result()
                done += 1
                report(f'{src_name} buy {done}/{total}: {name}' + (' (failed)' if err else '…'))
                if err or not rows:
                    if err:
                        logger.warning(f'ShoppingFinder buy failed for {name}: {err}')
                    continue
                for row in rows:
                    offer = self._offer_from_row(row, name)
                    if offer is None:
                        continue
                    if offer.distance_ly > leg_ly + 0.05:
                        continue
                    if max_arrival > 0 and offer.arrival_ls > max_arrival:
                        continue
                    if require_large and not offer.has_large_pad:
                        continue
                    if (not allow_planetary) and offer.is_planetary:
                        continue
                    if (not allow_player) and self._is_player_owned(offer):
                        continue
                    if (not allow_asteroid) and self._is_asteroid_base(offer):
                        continue
                    if offer.supply <= 0 or offer.buy_price <= 0:
                        continue
                    offers_by_item[name].append(offer)
                offers_by_item[name].sort(key=lambda o: (o.buy_price, o.distance_ly, o.arrival_ls))
                offers_by_item[name] = offers_by_item[name][:per_item_limit]

        # Drop items with no offers
        for name in list(remaining.keys()):
            if not offers_by_item.get(name):
                out.unfulfilled.append(name)
                remaining.pop(name, None)

        if not remaining:
            out.error = (
                'No buy markets found for the shopping list '
                '(widen jumps / arrival LS, or check Spansh).'
            )
            return out

        # Greedy multi-stop from current system
        cur_sys = stats.origin_system
        hops_ly = hop if hop > 0 else 30.0
        cargo_left = cargo_free
        max_stops = max(1, min(int(self.ap.config.get('ShoppingMaxStops', 8) or 8), 15))

        while remaining and len(out.stops) < max_stops and cargo_left > 0:
            report(f'Planning stop {len(out.stops) + 1} ({len(remaining)} item(s) left)…')
            station_score: dict[tuple[str, str], dict[str, Any]] = {}

            for name, req in remaining.items():
                need = cargo_left if req.wants_fill else min(int(req.quantity), cargo_left)
                if need <= 0:
                    continue
                for offer in offers_by_item.get(name) or []:
                    # Re-rank distance from current position (Spansh distances are from origin)
                    # Approximate: use offer.distance_ly only for first hop; later hops
                    # still use origin-based distance as a weak signal + prefer same system.
                    key = (offer.system, offer.station)
                    slot = station_score.setdefault(
                        key,
                        {
                            'offer_samples': {},
                            'system': offer.system,
                            'station': offer.station,
                            'arrival_ls': offer.arrival_ls,
                            'distance_ly': offer.distance_ly,
                        },
                    )
                    can = min(need, int(offer.supply))
                    if can <= 0:
                        continue
                    prev = slot['offer_samples'].get(name)
                    if prev is None or offer.buy_price < prev.buy_price:
                        slot['offer_samples'][name] = offer

            if not station_score:
                break

            best_key = None
            best_val = None
            for key, slot in station_score.items():
                samples: dict[str, ShoppingOffer] = slot['offer_samples']
                if not samples:
                    continue
                n_items = len(samples)
                avg_price = sum(o.buy_price for o in samples.values()) / n_items
                dist = float(slot['distance_ly'] or 0)
                # Same-system bonus when already traveling
                same_sys = 1.0 if slot['system'].upper() == (cur_sys or '').upper() else 0.0
                # Higher is better: cover more items, closer, cheaper
                score = (
                    n_items * 100_000.0
                    + same_sys * 50_000.0
                    - dist * 200.0
                    - avg_price
                    - float(slot['arrival_ls'] or 0) * 0.01
                )
                if best_val is None or score > best_val:
                    best_val = score
                    best_key = key

            if best_key is None:
                break

            slot = station_score[best_key]
            samples: dict[str, ShoppingOffer] = slot['offer_samples']
            stop = ShoppingStop(
                system=slot['system'],
                station=slot['station'],
                distance_ly=float(slot['distance_ly'] or 0),
                arrival_ls=float(slot['arrival_ls'] or 0),
                jumps_est=max(1, int((float(slot['distance_ly'] or 0) + hops_ly - 0.01) // hops_ly))
                if hops_ly > 0
                else 1,
            )

            # Assign items — fill items last so exact qtys take space first
            ordered = sorted(
                samples.keys(),
                key=lambda n: (1 if remaining[n].wants_fill else 0, remaining[n].name),
            )
            for name in ordered:
                if cargo_left <= 0:
                    break
                req = remaining[name]
                offer = samples[name]
                if req.wants_fill:
                    qty = min(cargo_left, int(offer.supply), 9999)
                else:
                    qty = min(int(req.quantity), cargo_left, int(offer.supply))
                if qty <= 0:
                    continue
                stop.buys[name] = qty
                stop.buy_prices[name] = int(offer.buy_price)
                cargo_left -= qty
                if req.wants_fill or qty >= int(req.quantity):
                    remaining.pop(name, None)
                else:
                    remaining[name] = ShoppingItemRequest(
                        name=name,
                        quantity=int(req.quantity) - qty,
                        fill_cargo=False,
                    )

            if stop.buys:
                out.stops.append(stop)
                cur_sys = stop.system
            else:
                break

        for name in remaining:
            if name not in out.unfulfilled:
                out.unfulfilled.append(name)

        if not out.stops:
            out.error = 'Could not build a shopping route from Spansh results.'
        else:
            report(
                f'Route: {len(out.stops)} stop(s)'
                + (f'; unfulfilled: {", ".join(out.unfulfilled)}' if out.unfulfilled else '')
            )
        return out

    def export_waypoints(
        self,
        route: ShoppingRoute,
        filepath: str = './waypoints/shopping_run.json',
    ) -> str:
        """Write Buy-only station waypoints for Waypoint Assist."""
        data: dict[str, Any] = {
            'GlobalShoppingList': {
                'SystemName': '',
                'StationName': '',
                'GalaxyBookmarkType': '',
                'GalaxyBookmarkNumber': 0,
                'SystemBookmarkType': '',
                'SystemBookmarkNumber': 0,
                'SellCommodities': {},
                'BuyCommodities': {},
                'Comment': 'Shopping run (EDAutoGUI)',
                'UpdateCommodityCount': True,
                'FleetCarrierTransfer': False,
                'Skip': True,
                'Completed': False,
            },
        }
        for i, stop in enumerate(route.stops, start=1):
            parts = [
                f'{n}×{q} @{stop.buy_prices.get(n, "?")}cr'
                for n, q in stop.buys.items()
            ]
            data[str(i)] = {
                'SystemName': stop.system,
                'StationName': stop.station,
                'GalaxyBookmarkType': '',
                'GalaxyBookmarkNumber': 0,
                'SystemBookmarkType': 'Nav Panel OCR',
                'SystemBookmarkNumber': 1,
                'SellCommodities': {},
                'BuyCommodities': dict(stop.buys),
                'Comment': f'Shop: {"; ".join(parts)}',
                'UpdateCommodityCount': True,
                'FleetCarrierTransfer': False,
                'Skip': False,
                'Completed': False,
            }
        data[str(len(route.stops) + 1)] = {
            'SystemName': '',
            'StationName': '',
            'GalaxyBookmarkType': '',
            'GalaxyBookmarkNumber': 0,
            'SystemBookmarkType': '',
            'SystemBookmarkNumber': 0,
            'SellCommodities': {},
            'BuyCommodities': {},
            'Comment': 'End of shopping run',
            'UpdateCommodityCount': False,
            'FleetCarrierTransfer': False,
            'Skip': True,
            'Completed': False,
        }
        os.makedirs(os.path.dirname(os.path.abspath(filepath)) or '.', exist_ok=True)
        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
        logger.info(f'Shopping waypoints written: {filepath} ({len(route.stops)} stops)')
        return filepath

    @staticmethod
    def _offer_from_row(row: dict[str, Any], commodity: str) -> ShoppingOffer | None:
        system = (row.get('system_name') or row.get('system') or '').strip()
        station = (row.get('name') or row.get('station') or '').strip()
        if not system or not station:
            return None
        market_row = None
        for m in row.get('market') or []:
            if (m.get('commodity') or '').upper() == commodity.upper():
                market_row = m
                break
        if market_row is None and row.get('market'):
            # Sometimes single-entry market without name match noise
            market_row = (row.get('market') or [None])[0]
        if not isinstance(market_row, dict):
            return None
        buy_price = int(market_row.get('buy_price') or 0)
        supply = int(market_row.get('supply') or 0)
        try:
            dist = float(row.get('distance') or 0)
        except (TypeError, ValueError):
            dist = 0.0
        try:
            arrival = float(row.get('distance_to_arrival') or 0)
        except (TypeError, ValueError):
            arrival = 0.0
        stype = (row.get('type') or '') or ''
        return ShoppingOffer(
            commodity=commodity,
            system=system,
            station=station,
            buy_price=buy_price,
            supply=supply,
            distance_ly=dist,
            arrival_ls=arrival,
            has_large_pad=bool(row.get('has_large_pad')),
            is_planetary=bool(row.get('is_planetary')),
            station_type=stype,
            market_updated_at=row.get('market_updated_at'),
        )

    @staticmethod
    def _is_player_owned(offer: ShoppingOffer) -> bool:
        stype = (offer.station_type or '').lower()
        return 'fleet carrier' in stype or 'squadron' in stype

    @staticmethod
    def _is_asteroid_base(offer: ShoppingOffer) -> bool:
        return 'asteroid' in (offer.station_type or '').lower()
