from __future__ import annotations

import json
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any

from EDlogger import logger
from MarketParser import MarketParser
from ShipTradeStats import ShipTradeStats, build_ship_trade_stats
from SpanshClient import SpanshClient, SpanshError


@dataclass
class TradeLoop:
    """Buy→sell round-trip candidate (return via REPEAT)."""
    commodity: str
    buy_system: str
    buy_station: str
    sell_system: str
    sell_station: str
    buy_price: int
    sell_price: int
    amount: int
    profit_per_ton: int
    total_profit: int
    distance_ly: float
    jumps_out: int
    score: float
    arrival_ls: float = 0.0  # Sell station distance-to-arrival (LS from star)
    buy_market_id: int | None = None
    sell_market_id: int | None = None
    source_updated_at: Any = None
    dest_updated_at: Any = None

    @property
    def label(self) -> str:
        return (
            f'{self.commodity}: {self.buy_system}/{self.buy_station} → '
            f'{self.sell_system}/{self.sell_station} '
            f'({self.amount}t, {self.total_profit:,} cr, {self.jumps_out}j/'
            f'{self.distance_ly:.1f}ly, {self.arrival_ls:.0f}ls)'
        )


@dataclass
class TradeLoopSearchResult:
    loops: list[TradeLoop] = field(default_factory=list)
    error: str = ''
    stats: ShipTradeStats | None = None


class TradeLoopFinder:
    """Find buy→sell loops from the current market via Spansh commodity sell search.

    Note: Spansh `/trade/route` returns a single best route (not a candidate list).
    We therefore query `/commodity/sell` for each buyable commodity to list many options.
    """

    def __init__(self, ap, client: SpanshClient | None = None):
        self.ap = ap
        self.client = client or SpanshClient()
        self.market_parser = MarketParser()

    def find_loops(
        self,
        stats: ShipTradeStats | None = None,
        progress: Callable[[str], None] | None = None,
    ) -> TradeLoopSearchResult:
        def report(msg: str) -> None:
            if progress:
                try:
                    progress(msg)
                except Exception:
                    pass

        stats = stats or build_ship_trade_stats(self.ap)
        out = TradeLoopSearchResult(stats=stats)

        if not stats.origin_system:
            out.error = 'Current star system unknown (check journal).'
            return out
        if not stats.origin_station:
            out.error = 'Current station unknown — dock at a market to plan a loop from here.'
            return out

        cargo = int(stats.cargo_free or stats.cargo_capacity or 0)
        if cargo <= 0:
            cargo = int(stats.cargo_capacity or 0)
        if cargo <= 0:
            out.error = 'Cargo capacity unknown — open the ship once so Loadout is logged.'
            return out

        max_jumps = int(self.ap.config.get('TradeLoopMaxJumps', 1) or 1)
        max_jumps = max(1, min(max_jumps, 5))
        # Max station distance-to-arrival (LS from the arrival star), not system LY
        if 'TradeLoopMaxArrivalLs' in self.ap.config:
            max_arrival_ls = float(self.ap.config.get('TradeLoopMaxArrivalLs') or 0)
        else:
            # Migrate old misnamed LY key (was always intended as arrival LS)
            max_arrival_ls = float(self.ap.config.get('TradeLoopMaxDistanceLy', 0) or 0)
        min_profit = int(self.ap.config.get('TradeLoopMinProfitPerTon', 1000) or 0)
        limit = int(self.ap.config.get('TradeLoopResultLimit', 15) or 15)
        ship_hop_ly = float(stats.trade_jump_range)
        # System search radius from hop range × max jumps (independent of arrival LS)
        leg_ly = ship_hop_ly * max_jumps if ship_hop_ly > 0 else 50.0

        require_large = bool(stats.requires_large_pad)
        allow_planetary = bool(self.ap.config.get('TradeLoopAllowPlanetary', False))
        allow_player = bool(self.ap.config.get('TradeLoopAllowPlayerOwned', False))
        # Asteroid bases are often hidden by Nav Panel filters → OCR targeting fails
        allow_asteroid = bool(self.ap.config.get('TradeLoopAllowAsteroidBase', False))
        commodity_queries = int(self.ap.config.get('TradeLoopCommodityQueries', 10) or 10)
        commodity_queries = max(1, min(commodity_queries, 20))
        parallel = int(self.ap.config.get('TradeLoopParallelQueries', 6) or 6)
        parallel = max(1, min(parallel, 10))
        enrich_route = bool(self.ap.config.get('TradeLoopEnrichTradeRoute', False))
        sells_per_commodity = max(limit, 10)

        # Local market — open commodities board first so Market.json is fresh
        report('Reading Market.json…')
        market = self.market_parser.force_reread()
        if market is None:
            out.error = 'Market.json missing — open the Commodities Market once, then Find Loops.'
            return out

        buyables = self.market_parser.get_buyable_items() or []
        # Prefer real exports: high stock bracket, buy under mean, enough stock for a hold
        buyables = [b for b in buyables if int(b.get('Stock') or 0) > 0 and int(b.get('BuyPrice') or 0) > 0]
        buyables.sort(
            key=lambda b: (
                int(b.get('StockBracket') or 0),
                int(b.get('MeanPrice') or 0) - int(b.get('BuyPrice') or 0),
                int(b.get('Stock') or 0),
            ),
            reverse=True,
        )
        buyables = buyables[:commodity_queries]
        if not buyables:
            out.error = 'No buyable commodities in Market.json (open the market and retry).'
            return out

        buy_system = stats.origin_system
        buy_station = stats.origin_station
        buy_market_id = market.get('MarketID')

        queries: list[tuple[str, int, int]] = []
        for item in buyables:
            name = item.get('Name_Localised') or ''
            if not name:
                continue
            buy_price = int(item.get('BuyPrice') or 0)
            stock = int(item.get('Stock') or 0)
            amount = min(cargo, stock)
            if amount <= 0 or buy_price <= 0:
                continue
            queries.append((name, buy_price, amount))

        loops: list[TradeLoop] = []
        seen: set[tuple[str, str, str]] = set()
        errors: list[str] = []
        total_q = len(queries)
        done_q = 0

        def _sell_one(name: str, amount: int) -> tuple[str, list[dict[str, Any]] | None, str]:
            try:
                return name, self.client.commodity_sell(buy_system, name, amount), ''
            except SpanshError as e:
                return name, None, str(e)
            except Exception as e:
                logger.exception(f'TradeLoopFinder commodity_sell unexpected for {name}')
                return name, None, str(e)

        report(f'Querying Spansh sell markets ({total_q} commodities, {parallel} parallel)…')
        buy_by_name = {n: (bp, amt) for n, bp, amt in queries}

        with ThreadPoolExecutor(max_workers=parallel) as pool:
            futures = {
                pool.submit(_sell_one, name, amount): name
                for name, _buy_price, amount in queries
            }
            for fut in as_completed(futures):
                name, rows, err = fut.result()
                done_q += 1
                buy_price, amount = buy_by_name[name]
                report(f'Spansh sell {done_q}/{total_q}: {name}' + (' (failed)' if err else '…'))
                if err or rows is None:
                    errors.append(f'{name}: {err}')
                    logger.warning(f'TradeLoopFinder commodity_sell failed for {name}: {err}')
                    continue
                for row in rows[:sells_per_commodity]:
                    loop = self._loop_from_sell_row(
                        row,
                        commodity=name,
                        buy_system=buy_system,
                        buy_station=buy_station,
                        buy_price=buy_price,
                        amount=amount,
                        ship_hop_ly=ship_hop_ly,
                        buy_market_id=buy_market_id,
                    )
                    if loop is None:
                        continue
                    if loop.profit_per_ton < min_profit:
                        continue
                    if max_arrival_ls > 0 and loop.arrival_ls > max_arrival_ls:
                        continue
                    if loop.distance_ly > leg_ly + 0.05:
                        continue
                    if loop.jumps_out > max_jumps:
                        continue
                    if require_large and not bool(row.get('has_large_pad')):
                        continue
                    if (not allow_planetary) and bool(row.get('is_planetary')):
                        continue
                    if (not allow_asteroid) and self._is_asteroid_base(row):
                        continue
                    if (not allow_player) and self._is_player_owned(row):
                        continue
                    key = (loop.commodity, loop.sell_system, loop.sell_station)
                    if key in seen:
                        continue
                    seen.add(key)
                    loops.append(loop)

        # Optional: Spansh /trade/route is a slow polled job and only adds one "best" route
        if enrich_route:
            report('Enriching with Spansh best trade route…')
            try:
                raw = self.client.trade_route(
                    buy_system,
                    buy_station,
                    max_cargo=cargo,
                    max_hop_distance=leg_ly,
                    max_hops=1,
                    requires_large_pad=require_large,
                    allow_planetary=allow_planetary,
                    allow_player_owned=allow_player,
                    permit=bool(self.ap.config.get('TradeLoopAllowPermit', True)),
                    max_system_distance=leg_ly if leg_ly > 0 else 10_000_000,
                    max_wait=45.0,
                )
                for row in raw:
                    for loop in self._parse_route_row_all(row, ship_hop_ly):
                        if loop.profit_per_ton < min_profit:
                            continue
                        if max_arrival_ls > 0 and loop.arrival_ls > max_arrival_ls:
                            continue
                        if loop.distance_ly > leg_ly + 0.05:
                            continue
                        if loop.jumps_out > max_jumps:
                            continue
                        key = (loop.commodity, loop.sell_system, loop.sell_station)
                        if key in seen:
                            continue
                        seen.add(key)
                        loops.append(loop)
            except Exception as e:
                logger.debug(f'TradeLoopFinder optional trade_route enrich skipped: {e}')

        report('Scoring results…')
        loops.sort(key=lambda x: x.score, reverse=True)
        out.loops = loops[:limit]
        if not out.loops:
            detail = '; '.join(errors[:3]) if errors else ''
            out.error = (
                'No qualifying loops found '
                '(try raising Max jumps / lowering min profit'
                + (f': {detail}' if detail else '')
                + ').'
            )
        else:
            logger.info(f'TradeLoopFinder found {len(out.loops)} loop(s) from {len(queries)} commodities')
        return out

    @staticmethod
    def _is_player_owned(row: dict[str, Any]) -> bool:
        stype = (row.get('type') or '').lower()
        return 'fleet carrier' in stype or 'squadron' in stype or bool(row.get('is_fleet_carrier'))

    @staticmethod
    def _is_asteroid_base(row: dict[str, Any]) -> bool:
        stype = (row.get('type') or '').lower()
        return 'asteroid' in stype

    def _loop_from_sell_row(
        self,
        row: dict[str, Any],
        *,
        commodity: str,
        buy_system: str,
        buy_station: str,
        buy_price: int,
        amount: int,
        ship_hop_ly: float,
        buy_market_id: Any = None,
    ) -> TradeLoop | None:
        sell_system = row.get('system_name') or row.get('system') or ''
        sell_station = row.get('name') or row.get('station') or ''
        if not sell_system or not sell_station:
            return None
        if sell_system == buy_system and sell_station == buy_station:
            return None

        market_row = None
        for m in row.get('market') or []:
            if (m.get('commodity') or '').upper() == commodity.upper():
                market_row = m
                break
        if market_row is None:
            return None

        sell_price = int(market_row.get('sell_price') or 0)
        demand = int(market_row.get('demand') or 0)
        if sell_price <= 0:
            return None
        profit_t = sell_price - buy_price
        if profit_t <= 0:
            return None

        act_amount = amount
        if demand > 0:
            act_amount = min(act_amount, demand)
        if act_amount <= 0:
            return None

        distance = float(row.get('distance') or 0.0)
        arrival_ls = float(row.get('distance_to_arrival') or 0.0)
        jumps_out = 1
        if ship_hop_ly > 0 and distance > 0:
            jumps_out = max(1, int((distance + ship_hop_ly - 0.01) // ship_hop_ly))
        total = profit_t * act_amount
        score = total / max(jumps_out, 1)
        return TradeLoop(
            commodity=commodity,
            buy_system=buy_system,
            buy_station=buy_station,
            sell_system=sell_system,
            sell_station=sell_station,
            buy_price=buy_price,
            sell_price=sell_price,
            amount=act_amount,
            profit_per_ton=profit_t,
            total_profit=total,
            distance_ly=distance,
            jumps_out=jumps_out,
            score=score,
            arrival_ls=arrival_ls,
            buy_market_id=buy_market_id,
            sell_market_id=row.get('market_id'),
            dest_updated_at=row.get('market_updated_at'),
        )

    @staticmethod
    def _parse_route_row_all(row: dict[str, Any], hop_ly: float) -> list[TradeLoop]:
        """Expand Spansh trade/route row into one loop per commodity cargo slot."""
        commodities = row.get('commodities') or []
        src = row.get('source') or {}
        dst = row.get('destination') or {}
        buy_system = src.get('system') or ''
        sell_system = dst.get('system') or ''
        buy_station = src.get('station') or ''
        sell_station = dst.get('station') or ''
        if not buy_system or not sell_system:
            return []
        if buy_system == sell_system and buy_station == sell_station:
            return []
        distance = float(row.get('distance') or 0.0)
        arrival_ls = float(
            dst.get('distance_to_arrival')
            or row.get('distance_to_arrival')
            or 0.0
        )
        jumps_out = 1
        if hop_ly > 0 and distance > 0:
            jumps_out = max(1, int((distance + hop_ly - 0.01) // hop_ly))
        out: list[TradeLoop] = []
        for c in commodities:
            name = c.get('name') or ''
            if not name:
                continue
            src_c = c.get('source_commodity') or {}
            dst_c = c.get('destination_commodity') or {}
            amount = int(c.get('amount') or 0)
            profit_t = int(c.get('profit') or 0)
            total = int(c.get('total_profit') or (profit_t * amount))
            buy_price = int(src_c.get('buy_price') or 0)
            sell_price = int(dst_c.get('sell_price') or 0)
            if amount <= 0 or profit_t <= 0:
                continue
            out.append(TradeLoop(
                commodity=name,
                buy_system=buy_system,
                buy_station=buy_station,
                sell_system=sell_system,
                sell_station=sell_station,
                buy_price=buy_price,
                sell_price=sell_price,
                amount=amount,
                profit_per_ton=profit_t,
                total_profit=total,
                distance_ly=distance,
                jumps_out=jumps_out,
                score=total / max(jumps_out, 1),
                arrival_ls=arrival_ls,
                buy_market_id=src.get('market_id'),
                sell_market_id=dst.get('market_id'),
                source_updated_at=src.get('market_updated_at'),
                dest_updated_at=dst.get('market_updated_at'),
            ))
        return out

    def auto_select(self, loops: list[TradeLoop]) -> TradeLoop | None:
        return loops[0] if loops else None

    def export_waypoints(self, loop: TradeLoop, filepath: str = './waypoints/trade_loop.json') -> str:
        """Write Buy → Sell → REPEAT waypoint JSON compatible with EDWayPoint."""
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
                'Comment': 'Trade loop generated by EDAutoGUI',
                'UpdateCommodityCount': True,
                'FleetCarrierTransfer': False,
                'Skip': True,
                'Completed': False,
            },
            '1': {
                'SystemName': loop.buy_system,
                'StationName': loop.buy_station,
                'GalaxyBookmarkType': '',
                'GalaxyBookmarkNumber': 0,
                'SystemBookmarkType': 'Nav Panel OCR',
                'SystemBookmarkNumber': 1,
                'SellCommodities': {},
                'BuyCommodities': {loop.commodity: int(loop.amount)},
                'Comment': f'Buy {loop.commodity} @ {loop.buy_price} cr/t',
                'UpdateCommodityCount': True,
                'FleetCarrierTransfer': False,
                'Skip': False,
                'Completed': False,
            },
            '2': {
                'SystemName': loop.sell_system,
                'StationName': loop.sell_station,
                'GalaxyBookmarkType': '',
                'GalaxyBookmarkNumber': 0,
                'SystemBookmarkType': 'Nav Panel OCR',
                'SystemBookmarkNumber': 1,
                'SellCommodities': {loop.commodity: 0},
                'BuyCommodities': {},
                'Comment': f'Sell {loop.commodity} @ {loop.sell_price} cr/t (~{loop.total_profit:,} cr)',
                'UpdateCommodityCount': True,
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
                'Comment': 'Round-trip loop',
                'UpdateCommodityCount': True,
                'FleetCarrierTransfer': False,
                'Skip': False,
                'Completed': False,
            },
        }
        os.makedirs(os.path.dirname(os.path.abspath(filepath)) or '.', exist_ok=True)
        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
        logger.info(f'Trade loop waypoints written: {filepath}')
        return filepath
