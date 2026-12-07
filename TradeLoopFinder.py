from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any

from ArdentClient import ArdentClient, ArdentError, create_trade_market_client
from EDlogger import logger
from MarketParser import MarketParser
from ShipTradeStats import ShipTradeStats, build_ship_trade_stats
from SpanshClient import SpanshClient, SpanshError


@dataclass
class TradeLoop:
    """Buy→sell round-trip candidate (optional return load; REPEAT for looping)."""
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
    # Outbound destination exports (from Spansh) — used for return-leg discovery
    dest_exports: list[str] = field(default_factory=list)
    # Return leg (buy at B, sell at A); optional
    return_commodity: str = ''
    return_buy_price: int = 0
    return_sell_price: int = 0
    return_amount: int = 0
    return_profit_per_ton: int = 0
    return_total_profit: int = 0
    combined_profit: int = 0  # outbound + return totals

    @property
    def label(self) -> str:
        ret = ''
        if self.return_commodity:
            ret = f' | return {self.return_commodity} +{self.return_total_profit:,}'
        return (
            f'{self.commodity}: {self.buy_system}/{self.buy_station} → '
            f'{self.sell_system}/{self.sell_station} '
            f'({self.amount}t, out {self.total_profit:,} cr'
            f'{ret}, combined {self.combined_profit:,}, {self.jumps_out}j/'
            f'{self.distance_ly:.1f}ly, {self.arrival_ls:.0f}ls)'
        )


@dataclass
class TradeLoopSearchResult:
    loops: list[TradeLoop] = field(default_factory=list)
    error: str = ''
    stats: ShipTradeStats | None = None


@dataclass
class TradeRouteLeg:
    """Single buy→sell hop in a multi-hop chain."""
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
    arrival_ls: float = 0.0
    dest_exports: list[str] = field(default_factory=list)

    @classmethod
    def from_loop(cls, loop: TradeLoop) -> TradeRouteLeg:
        return cls(
            commodity=loop.commodity,
            buy_system=loop.buy_system,
            buy_station=loop.buy_station,
            sell_system=loop.sell_system,
            sell_station=loop.sell_station,
            buy_price=loop.buy_price,
            sell_price=loop.sell_price,
            amount=loop.amount,
            profit_per_ton=loop.profit_per_ton,
            total_profit=loop.total_profit,
            distance_ly=loop.distance_ly,
            jumps_out=loop.jumps_out,
            arrival_ls=loop.arrival_ls,
            dest_exports=list(loop.dest_exports or []),
        )

    @property
    def short_label(self) -> str:
        return (
            f'{self.commodity}: {self.buy_system}/{self.buy_station} → '
            f'{self.sell_system}/{self.sell_station}'
        )


@dataclass
class TradeMultiRoute:
    """Greedy chain of buy→sell hops (may revisit earlier stations; no forced close)."""
    legs: list[TradeRouteLeg] = field(default_factory=list)
    total_profit: int = 0
    total_ly: float = 0.0
    total_jumps: int = 0
    score: float = 0.0

    def recompute(self) -> None:
        self.total_profit = sum(int(leg.total_profit) for leg in self.legs)
        self.total_ly = sum(float(leg.distance_ly) for leg in self.legs)
        self.total_jumps = sum(int(leg.jumps_out) for leg in self.legs)
        self.score = float(self.total_profit) / float(max(self.total_jumps, 1))

    @property
    def hop_count(self) -> int:
        return len(self.legs)

    @property
    def route_path(self) -> str:
        if not self.legs:
            return ''
        parts = [f'{self.legs[0].buy_system}/{self.legs[0].buy_station}']
        for leg in self.legs:
            parts.append(f'{leg.sell_system}/{leg.sell_station}')
        return ' → '.join(parts)

    @property
    def commodities(self) -> str:
        return ' | '.join(leg.commodity for leg in self.legs)

    @property
    def label(self) -> str:
        bits = [leg.short_label for leg in self.legs]
        return (
            f'{len(self.legs)}-hop: {" | ".join(bits)} '
            f'(~{self.total_profit:,} cr, {self.total_jumps}j/{self.total_ly:.1f}ly)'
        )


@dataclass
class TradeMultiRouteSearchResult:
    routes: list[TradeMultiRoute] = field(default_factory=list)
    error: str = ''
    stats: ShipTradeStats | None = None


class TradeLoopFinder:
    """Find buy→sell loops or multi-hop chains from the current market.

    Round-trip mode optionally discovers a return load and ranks by combined profit.
    Multi-hop mode greedily chains outbound legs (Spansh or Ardent),
    allowing later hops to sell back to earlier stations when profitable.

    Market source is `TradeMarketSource` in AP.json (`spansh` | `ardent`).
    """

    def __init__(self, ap, client=None):
        self.ap = ap
        self.client = client or create_trade_market_client(ap)
        self.market_parser = MarketParser()

    def set_market_source(self, source: str | None = None) -> None:
        """Rebuild market client from config or explicit 'spansh' / 'ardent'."""
        if source is not None:
            self.ap.config['TradeMarketSource'] = str(source).strip().lower() or 'ardent'
        self.client = create_trade_market_client(self.ap)

    @property
    def market_source_name(self) -> str:
        return 'Ardent' if isinstance(self.client, ArdentClient) else 'Spansh'

    def _commodity_sell(self, system: str, commodity: str, amount: int, max_ly: float):
        if isinstance(self.client, ArdentClient):
            return self.client.commodity_sell(system, commodity, amount, max_distance=max_ly)
        return self.client.commodity_sell(system, commodity, amount)

    def _commodity_buy(self, system: str, commodity: str, amount: int, max_ly: float):
        if isinstance(self.client, ArdentClient):
            return self.client.commodity_buy(system, commodity, amount, max_distance=max_ly)
        return self.client.commodity_buy(system, commodity, amount)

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
        enable_return = bool(self.ap.config.get('TradeLoopEnableReturnLeg', True))
        return_exports = int(self.ap.config.get('TradeLoopReturnExportsPerDest', 3) or 3)
        return_exports = max(1, min(return_exports, 6))
        return_dest_cap = int(self.ap.config.get('TradeLoopReturnDestLimit', 12) or 12)
        return_dest_cap = max(1, min(return_dest_cap, 25))

        # Local market — open commodities board first so Market.json is fresh
        report('Reading Market.json…')
        market = self.market_parser.force_reread()
        if market is None:
            out.error = 'Market.json missing — open the Commodities Market once, then Find Loops.'
            return out

        # Reject stale/wrong Market.json (must match journal origin)
        mkt_stn = (market.get('StationName') or '').strip()
        mkt_sys = (market.get('StarSystem') or '').strip()
        if not self.market_parser._station_matches(market, stats.origin_station):
            out.error = (
                f'Market.json is for {mkt_stn or "?"} but you are at '
                f'{stats.origin_station or "?"} — open Commodities at this station.'
            )
            return out
        if stats.origin_system and mkt_sys and mkt_sys.upper() != stats.origin_system.upper():
            out.error = (
                f'Market.json is for system {mkt_sys} but journal says '
                f'{stats.origin_system} — open Commodities at this station.'
            )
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

        # Origin import prices (what we can sell back for on the return leg)
        origin_imports = self._origin_import_map(market)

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

        src_name = self.market_source_name

        def _sell_one(name: str, amount: int) -> tuple[str, list[dict[str, Any]] | None, str]:
            try:
                return name, self._commodity_sell(buy_system, name, amount, leg_ly), ''
            except (SpanshError, ArdentError) as e:
                return name, None, str(e)
            except Exception as e:
                logger.exception(f'TradeLoopFinder commodity_sell unexpected for {name}')
                return name, None, str(e)

        report(f'Querying {src_name} sell markets ({total_q} commodities, {parallel} parallel)…')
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
                report(f'{src_name} sell {done_q}/{total_q}: {name}' + (' (failed)' if err else '…'))
                if err or rows is None:
                    errors.append(f'{name}: {err}')
                    logger.warning(f'TradeLoopFinder commodity_sell failed for {name}: {err}')
                    continue
                for row in rows:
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

        # Optional: Spansh /trade/route only (Ardent has no equivalent planner job)
        if enrich_route and isinstance(self.client, SpanshClient):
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

        # Ensure combined_profit baseline = outbound before return enrich
        for loop in loops:
            loop.combined_profit = int(loop.total_profit)
            loop.score = self._score_loop(loop)

        if enable_return and loops:
            report('Discovering return-leg loads…')
            self._enrich_return_legs(
                loops,
                cargo=cargo,
                origin_system=buy_system,
                origin_station=buy_station,
                origin_imports=origin_imports,
                min_profit=min_profit,
                parallel=parallel,
                return_exports=return_exports,
                return_dest_cap=return_dest_cap,
                progress=report,
            )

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
            with_ret = sum(1 for x in out.loops if x.return_commodity)
            logger.info(
                f'TradeLoopFinder found {len(out.loops)} loop(s) '
                f'({with_ret} with return load) from {len(queries)} commodities'
            )
        return out

    @staticmethod
    def _score_loop(loop: TradeLoop) -> float:
        """Rank by combined round-trip profit per jump (out + back)."""
        jumps_rt = max(int(loop.jumps_out) * 2, 1)
        return float(loop.combined_profit) / float(jumps_rt)

    def _origin_import_map(self, market: dict[str, Any]) -> dict[str, tuple[int, int]]:
        """Map commodity → (sell_price at origin, demand) for return sales."""
        out: dict[str, tuple[int, int]] = {}
        for item in market.get('Items') or []:
            name = item.get('Name_Localised') or ''
            if not name:
                continue
            sell_price = int(item.get('SellPrice') or 0)
            demand = int(item.get('Demand') or 0)
            bracket = int(item.get('DemandBracket') or 0)
            if sell_price <= 0:
                continue
            if demand <= 0 and bracket <= 0 and not item.get('Consumer'):
                continue
            out[name] = (sell_price, max(demand, 1))
        return out

    def _enrich_return_legs(
        self,
        loops: list[TradeLoop],
        *,
        cargo: int,
        origin_system: str,
        origin_station: str,
        origin_imports: dict[str, tuple[int, int]],
        min_profit: int,
        parallel: int,
        return_exports: int,
        return_dest_cap: int,
        progress: Callable[[str], None],
    ) -> None:
        """Find best return commodity per destination; fold into combined score."""
        # Rank destinations by best outbound total so we spend API budget on good A→B legs
        dest_best: dict[tuple[str, str], TradeLoop] = {}
        for loop in loops:
            key = (loop.sell_system, loop.sell_station)
            prev = dest_best.get(key)
            if prev is None or loop.total_profit > prev.total_profit:
                dest_best[key] = loop

        ranked_dests = sorted(
            dest_best.values(),
            key=lambda x: x.total_profit,
            reverse=True,
        )[:return_dest_cap]

        # Build buy queries: destination × export commodities
        buy_queries: list[tuple[str, str, str]] = []  # dest_sys, dest_stn, commodity
        seen_q: set[tuple[str, str, str]] = set()
        for loop in ranked_dests:
            exports = list(loop.dest_exports or [])
            if not exports and isinstance(self.client, ArdentClient):
                exports = self.client.system_export_names(loop.sell_system)
                loop.dest_exports = list(exports)
            # Prefer exports the origin will buy
            preferred = [e for e in exports if e in origin_imports]
            candidates = preferred or exports
            # Also try top origin imports even if not listed as Spansh "export" tags
            if not candidates and origin_imports:
                candidates = [
                    n for n, (_sp, dem) in sorted(
                        origin_imports.items(),
                        key=lambda kv: (kv[1][0], kv[1][1]),
                        reverse=True,
                    )[:return_exports]
                ]
            for commodity in candidates[:return_exports]:
                q = (loop.sell_system, loop.sell_station, commodity)
                if q in seen_q:
                    continue
                seen_q.add(q)
                buy_queries.append(q)

        if not buy_queries:
            progress('No return-leg export candidates.')
            return

        # Search radius for return buys (from dest toward origin neighborhood)
        ret_ly = float(self.ap.config.get('TradeJumpRange', 0) or 0) or 50.0
        try:
            ret_ly = max(
                ret_ly,
                float(build_ship_trade_stats(self.ap).trade_jump_range or 50.0)
                * max(1, int(self.ap.config.get('TradeLoopMaxJumps', 1) or 1)),
            )
        except Exception:
            pass

        def _buy_one(dest_sys: str, commodity: str) -> tuple[str, str, list[dict[str, Any]] | None, str]:
            try:
                return dest_sys, commodity, self._commodity_buy(dest_sys, commodity, cargo, ret_ly), ''
            except (SpanshError, ArdentError) as e:
                return dest_sys, commodity, None, str(e)
            except Exception as e:
                logger.exception(f'TradeLoopFinder commodity_buy unexpected for {commodity}@{dest_sys}')
                return dest_sys, commodity, None, str(e)

        # Best return offer per destination station
        best_return: dict[tuple[str, str], dict[str, Any]] = {}
        total_q = len(buy_queries)
        done_q = 0

        with ThreadPoolExecutor(max_workers=parallel) as pool:
            futures = {
                pool.submit(_buy_one, dest_sys, commodity): (dest_sys, dest_stn, commodity)
                for dest_sys, dest_stn, commodity in buy_queries
            }
            for fut in as_completed(futures):
                dest_sys, dest_stn, commodity = futures[fut]
                _sys, _c, rows, err = fut.result()
                done_q += 1
                if done_q == 1 or done_q == total_q or done_q % 4 == 0:
                    progress(f'Return-leg buy search {done_q}/{total_q}…')
                if err or not rows:
                    continue

                matched = None
                for row in rows:
                    if self._row_matches_station(row, dest_sys, dest_stn):
                        matched = row
                        break
                if matched is None:
                    continue

                market_row = None
                for m in matched.get('market') or []:
                    if (m.get('commodity') or '').upper() == commodity.upper():
                        market_row = m
                        break
                if market_row is None:
                    continue

                buy_price = int(market_row.get('buy_price') or 0)
                supply = int(market_row.get('supply') or 0)
                if buy_price <= 0 or supply <= 0:
                    continue

                # What origin pays for this commodity
                if commodity in origin_imports:
                    sell_price, demand = origin_imports[commodity]
                else:
                    # Fallback: Spansh sell search from dest looking for origin
                    sell_price, demand = self._origin_sell_from_spansh(
                        dest_sys, commodity, cargo, origin_system, origin_station
                    )
                    if sell_price <= 0:
                        continue

                profit_t = sell_price - buy_price
                if profit_t < min_profit:
                    continue

                amount = min(cargo, supply)
                if demand > 0:
                    amount = min(amount, demand)
                if amount <= 0:
                    continue

                total = profit_t * amount
                dest_key = (dest_sys, dest_stn)
                prev = best_return.get(dest_key)
                if prev is None or total > prev['total']:
                    best_return[dest_key] = {
                        'commodity': commodity,
                        'buy_price': buy_price,
                        'sell_price': sell_price,
                        'amount': amount,
                        'profit_t': profit_t,
                        'total': total,
                    }

        if not best_return:
            progress('No profitable return loads found (outbound-only ranking).')
            return

        attached = 0
        for loop in loops:
            offer = best_return.get((loop.sell_system, loop.sell_station))
            if not offer:
                continue
            loop.return_commodity = str(offer['commodity'])
            loop.return_buy_price = int(offer['buy_price'])
            loop.return_sell_price = int(offer['sell_price'])
            loop.return_amount = int(offer['amount'])
            loop.return_profit_per_ton = int(offer['profit_t'])
            loop.return_total_profit = int(offer['total'])
            loop.combined_profit = int(loop.total_profit) + int(loop.return_total_profit)
            loop.score = self._score_loop(loop)
            attached += 1

        progress(f'Return loads attached to {attached} outbound loop(s).')

    def _origin_sell_from_spansh(
        self,
        dest_system: str,
        commodity: str,
        cargo: int,
        origin_system: str,
        origin_station: str,
    ) -> tuple[int, int]:
        """Fallback sell price at origin via market sell search from destination."""
        try:
            hop = float(build_ship_trade_stats(self.ap).trade_jump_range or 50.0)
            max_j = max(1, int(self.ap.config.get('TradeLoopMaxJumps', 3) or 3))
            rows = self._commodity_sell(dest_system, commodity, cargo, hop * max_j * 1.5)
        except Exception:
            return 0, 0
        for row in rows or []:
            if not self._row_matches_station(row, origin_system, origin_station):
                continue
            for m in row.get('market') or []:
                if (m.get('commodity') or '').upper() == commodity.upper():
                    return int(m.get('sell_price') or 0), int(m.get('demand') or 0)
        return 0, 0

    @staticmethod
    def _row_matches_station(row: dict[str, Any], system: str, station: str) -> bool:
        rs = (row.get('system_name') or row.get('system') or '').strip().upper()
        rn = (row.get('name') or row.get('station') or '').strip().upper()
        return rs == (system or '').strip().upper() and rn == (station or '').strip().upper()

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
        exports = []
        for e in row.get('export_commodities') or []:
            n = e.get('name') if isinstance(e, dict) else str(e)
            if n:
                exports.append(n)
        loop = TradeLoop(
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
            score=0.0,
            arrival_ls=arrival_ls,
            buy_market_id=buy_market_id,
            sell_market_id=row.get('market_id'),
            dest_updated_at=row.get('market_updated_at'),
            dest_exports=exports,
            combined_profit=total,
        )
        loop.score = self._score_loop(loop)
        return loop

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
            exports = []
            for e in dst.get('export_commodities') or []:
                n = e.get('name') if isinstance(e, dict) else str(e)
                if n:
                    exports.append(n)
            loop = TradeLoop(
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
                score=float(total) / float(max(jumps_out * 2, 1)),
                arrival_ls=arrival_ls,
                buy_market_id=src.get('market_id'),
                sell_market_id=dst.get('market_id'),
                source_updated_at=src.get('market_updated_at'),
                dest_updated_at=dst.get('market_updated_at'),
                dest_exports=exports,
                combined_profit=total,
            )
            out.append(loop)
        return out

    def auto_select(self, loops: list[TradeLoop]) -> TradeLoop | None:
        return loops[0] if loops else None

    def find_best_leg_between_stations(
        self,
        buy_system: str,
        buy_station: str,
        sell_system: str,
        sell_station: str,
        cargo: int,
        *,
        exclude_commodities: set[str] | None = None,
        min_profit: int | None = None,
        max_system_distance: float | None = None,
        progress: Callable[[str], None] | None = None,
    ) -> TradeLoop | None:
        """Best single-commodity trade from buy_station → sell_station (Spansh).

        Used by Powerplay fill-space: pick highest-profit filler between the two
        reinforcement docks. Qty at runtime is still free cargo (waypoint 9999).
        """
        def report(msg: str) -> None:
            if progress:
                try:
                    progress(msg)
                except Exception:
                    pass

        if not buy_system or not buy_station or not sell_system or not sell_station:
            return None
        if (
            buy_system.strip().upper() == sell_system.strip().upper()
            and buy_station.strip().upper() == sell_station.strip().upper()
        ):
            return None

        stats = build_ship_trade_stats(self.ap)
        hop = float(stats.trade_jump_range or 0) or 50.0
        cargo = max(1, int(cargo or stats.cargo_capacity or 100))
        if min_profit is None:
            min_profit = int(self.ap.config.get('TradeLoopMinProfitPerTon', 1000) or 0)
        exclude = {str(c).strip().upper() for c in (exclude_commodities or set()) if c}
        max_jumps = max(1, min(int(self.ap.config.get('TradeLoopMaxJumps', 3) or 3), 5))
        sys_dist = float(max_system_distance) if max_system_distance and max_system_distance > 0 else (
            hop * max_jumps * 1.5
        )
        parallel = max(1, min(int(self.ap.config.get('TradeLoopParallelQueries', 6) or 6), 10))

        src = self.market_source_name
        report(
            f'{src} best trade {buy_system}/{buy_station} → '
            f'{sell_system}/{sell_station}…'
        )

        best: TradeLoop | None = None
        candidate_names: list[str] = []
        rows: list[dict[str, Any]] = []

        # 1) Spansh trade_route — keep rows that land on the peer station
        if isinstance(self.client, SpanshClient):
            try:
                rows = self.client.trade_route(
                    buy_system,
                    buy_station,
                    max_cargo=cargo,
                    max_hop_distance=max(hop, 1.0) * max_jumps,
                    max_hops=max_jumps,
                    requires_large_pad=bool(stats.requires_large_pad),
                    allow_planetary=bool(self.ap.config.get('TradeLoopAllowPlanetary', False)),
                    allow_player_owned=bool(self.ap.config.get('TradeLoopAllowPlayerOwned', False)),
                    max_system_distance=max(sys_dist, 5.0),
                    max_wait=25.0,
                )
            except SpanshError as e:
                logger.warning(f'find_best_leg trade_route failed: {e}')
                rows = []
            except Exception:
                logger.exception('find_best_leg trade_route unexpected')
                rows = []

            for row in rows or []:
                for loop in self._parse_route_row_all(row, hop):
                    if loop.commodity.upper() in exclude:
                        continue
                    if loop.commodity not in candidate_names:
                        candidate_names.append(loop.commodity)
                    if not self._row_matches_station(
                        {
                            'system_name': loop.sell_system,
                            'name': loop.sell_station,
                        },
                        sell_system,
                        sell_station,
                    ):
                        continue
                    if loop.profit_per_ton < min_profit:
                        continue
                    if best is None or loop.total_profit > best.total_profit:
                        best = loop

            if best is not None:
                report(
                    f'Best filler: {best.commodity} '
                    f'(~{best.profit_per_ton:,} cr/t, ~{best.amount}t)'
                )
                return best
        elif isinstance(self.client, ArdentClient):
            # Seed candidates from buy-system exports
            for name in self.client.system_export_names(buy_system):
                if name.upper() not in exclude and name not in candidate_names:
                    candidate_names.append(name)

        # 2) Fallback / Ardent: commodity_sell probe → match peer station
        if not candidate_names:
            report(f'No {src} candidates for fixed station pair.')
            return None

        report(
            f'Probing {len(candidate_names)} exports via {src} sell search…'
        )

        def _sell_one(name: str) -> tuple[str, list[dict[str, Any]] | None]:
            try:
                return name, self._commodity_sell(buy_system, name, cargo, sys_dist)
            except Exception as e:
                logger.warning(f'find_best_leg commodity_sell {name}: {e}')
                return name, None

        buy_prices: dict[str, int] = {}
        # Prefer buy prices from earlier route parse when available
        for row in rows or []:
            for loop in self._parse_route_row_all(row, hop):
                if loop.buy_price > 0:
                    buy_prices.setdefault(loop.commodity, loop.buy_price)

        with ThreadPoolExecutor(max_workers=parallel) as pool:
            futs = {pool.submit(_sell_one, n): n for n in candidate_names[:12]}
            for fut in as_completed(futs):
                name, sell_rows = fut.result()
                if not sell_rows:
                    continue
                matched = None
                for row in sell_rows:
                    if self._row_matches_station(row, sell_system, sell_station):
                        matched = row
                        break
                if matched is None:
                    continue
                buy_price = int(buy_prices.get(name) or 0)
                # If buy price unknown, try commodity_buy at buy station
                if buy_price <= 0:
                    try:
                        brows = self._commodity_buy(buy_system, name, cargo, sys_dist)
                    except Exception:
                        brows = None
                    for brow in brows or []:
                        if not self._row_matches_station(brow, buy_system, buy_station):
                            continue
                        for m in brow.get('market') or []:
                            if (m.get('commodity') or '').upper() == name.upper():
                                buy_price = int(m.get('buy_price') or 0)
                                break
                        if buy_price > 0:
                            break
                if buy_price <= 0:
                    continue
                loop = self._loop_from_sell_row(
                    matched,
                    commodity=name,
                    buy_system=buy_system,
                    buy_station=buy_station,
                    buy_price=buy_price,
                    amount=cargo,
                    ship_hop_ly=hop,
                )
                if loop is None or loop.profit_per_ton < min_profit:
                    continue
                if best is None or loop.total_profit > best.total_profit:
                    best = loop

        if best is not None:
            report(
                f'Best filler (sell probe): {best.commodity} '
                f'(~{best.profit_per_ton:,} cr/t)'
            )
        else:
            report('No profitable filler trade for this station pair.')
        return best

    def find_multi_hop_routes(
        self,
        stats: ShipTradeStats | None = None,
        progress: Callable[[str], None] | None = None,
    ) -> TradeMultiRouteSearchResult:
        """Greedy multi-hop chains from the docked market (Spansh or Ardent)."""
        def report(msg: str) -> None:
            if progress:
                try:
                    progress(msg)
                except Exception:
                    pass

        stats = stats or build_ship_trade_stats(self.ap)
        out = TradeMultiRouteSearchResult(stats=stats)

        max_hops = int(self.ap.config.get('TradeLoopMaxHops', 3) or 3)
        max_hops = max(2, min(max_hops, 5))
        limit = int(self.ap.config.get('TradeLoopResultLimit', 15) or 15)
        limit = max(1, min(limit, 30))
        # Keep seed set small — each seed triggers many API probes when extending
        seed_cap = max(1, min(limit, 8))
        min_profit = int(self.ap.config.get('TradeLoopMinProfitPerTon', 1000) or 0)
        max_jumps = max(1, min(int(self.ap.config.get('TradeLoopMaxJumps', 1) or 1), 5))
        ship_hop_ly = float(stats.trade_jump_range or 0) or 50.0
        leg_ly = ship_hop_ly * max_jumps
        if 'TradeLoopMaxArrivalLs' in self.ap.config:
            max_arrival_ls = float(self.ap.config.get('TradeLoopMaxArrivalLs') or 0)
        else:
            max_arrival_ls = float(self.ap.config.get('TradeLoopMaxDistanceLy', 0) or 0)
        require_large = bool(stats.requires_large_pad)
        allow_planetary = bool(self.ap.config.get('TradeLoopAllowPlanetary', False))
        allow_player = bool(self.ap.config.get('TradeLoopAllowPlayerOwned', False))
        allow_asteroid = bool(self.ap.config.get('TradeLoopAllowAsteroidBase', False))
        export_queries = max(1, min(int(self.ap.config.get('TradeLoopCommodityQueries', 10) or 10), 12))
        parallel = max(1, min(int(self.ap.config.get('TradeLoopParallelQueries', 6) or 6), 10))
        cargo = int(stats.cargo_free or stats.cargo_capacity or 0)
        if cargo <= 0:
            cargo = int(stats.cargo_capacity or 0) or 200

        # Seed hop-1 without return-leg enrich
        prev_return = self.ap.config.get('TradeLoopEnableReturnLeg', True)
        prev_enrich = self.ap.config.get('TradeLoopEnrichTradeRoute', False)
        self.ap.config['TradeLoopEnableReturnLeg'] = False
        self.ap.config['TradeLoopEnrichTradeRoute'] = False
        try:
            report(f'Seeding multi-hop routes (max {max_hops} hops)…')
            seed_result = self.find_loops(stats, progress=progress)
        finally:
            self.ap.config['TradeLoopEnableReturnLeg'] = prev_return
            self.ap.config['TradeLoopEnrichTradeRoute'] = prev_enrich

        out.stats = seed_result.stats or stats
        if seed_result.error and not seed_result.loops:
            out.error = seed_result.error
            return out

        # Rank seeds by outbound profit (find_loops score assumes round-trip jumps×2)
        ranked_seeds = sorted(
            seed_result.loops or [],
            key=lambda L: (int(L.total_profit), int(L.profit_per_ton)),
            reverse=True,
        )
        seeds = ranked_seeds[:seed_cap]
        if not seeds:
            out.error = seed_result.error or 'No outbound legs to seed a multi-hop route.'
            return out

        # Fallback export shortlist when Spansh omits dest_exports (common)
        fallback_exports: list[str] = []
        seen_fb: set[str] = set()
        for loop in ranked_seeds:
            name = (loop.commodity or '').strip()
            key = name.upper()
            if not name or key in seen_fb:
                continue
            seen_fb.add(key)
            fallback_exports.append(name)
        for loop in ranked_seeds:
            for name in loop.dest_exports or []:
                key = (name or '').strip().upper()
                if not key or key in seen_fb:
                    continue
                seen_fb.add(key)
                fallback_exports.append(name.strip())

        # Shared caches across all seed extensions (lock for thread-pool probes)
        buy_cache: dict[tuple[str, str, str], tuple[int, int]] = {}
        sell_cache: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
        export_cache: dict[str, list[str]] = {}
        cache_lock = threading.Lock()

        routes: list[TradeMultiRoute] = []
        for i, seed in enumerate(seeds, start=1):
            report(f'Extending seed {i}/{len(seeds)}: {seed.commodity}…')
            route = TradeMultiRoute(legs=[TradeRouteLeg.from_loop(seed)])
            route.recompute()
            # Only block the commodity just traded (not the whole chain forever).
            # Prior stations stay eligible — A→B→A can beat a forced new system.
            last_commodity = seed.commodity.strip().upper()

            while len(route.legs) < max_hops:
                last = route.legs[-1]
                # Never sell where we are buying this hop; revisiting earlier
                # stations in the chain is allowed when more profitable.
                blocked_stations = {
                    (last.sell_system.strip().upper(), last.sell_station.strip().upper()),
                }
                nxt = self._best_next_multi_hop_leg(
                    from_system=last.sell_system,
                    from_station=last.sell_station,
                    cargo=cargo,
                    export_names=list(last.dest_exports or []),
                    fallback_exports=fallback_exports,
                    export_queries=export_queries,
                    exclude_commodities={last_commodity} if last_commodity else set(),
                    blocked_stations=blocked_stations,
                    min_profit=min_profit,
                    leg_ly=leg_ly,
                    ship_hop_ly=ship_hop_ly,
                    max_jumps=max_jumps,
                    max_arrival_ls=max_arrival_ls,
                    require_large=require_large,
                    allow_planetary=allow_planetary,
                    allow_player=allow_player,
                    allow_asteroid=allow_asteroid,
                    parallel=parallel,
                    buy_cache=buy_cache,
                    sell_cache=sell_cache,
                    export_cache=export_cache,
                    cache_lock=cache_lock,
                    progress=report,
                )
                if nxt is None:
                    break
                route.legs.append(nxt)
                route.recompute()
                last_commodity = nxt.commodity.strip().upper()

            routes.append(route)

        # Prefer real multi-hop chains; demote pure 1-hop seeds
        multi = [r for r in routes if r.hop_count >= 2]
        single = [r for r in routes if r.hop_count < 2]
        multi.sort(key=lambda r: (r.score, r.hop_count, r.total_profit), reverse=True)
        single.sort(key=lambda r: (r.score, r.total_profit), reverse=True)

        # Dedupe by station path
        ordered = multi + single
        deduped: list[TradeMultiRoute] = []
        seen_paths: set[str] = set()
        for route in ordered:
            path_key = route.route_path.strip().upper()
            if path_key in seen_paths:
                continue
            seen_paths.add(path_key)
            deduped.append(route)

        if multi:
            out.routes = [r for r in deduped if r.hop_count >= 2][:limit]
        else:
            # Nothing extended — still return best 1-hop with a clear warning
            out.routes = deduped[:limit]
            out.error = (
                'Could not extend beyond 1 hop (missing destination exports / buy prices). '
                'Try Ardent, raise Max jumps, or lower min profit.'
            )

        if not out.routes:
            out.error = seed_result.error or 'No multi-hop routes found.'
        else:
            logger.info(
                f'TradeLoopFinder multi-hop: {len(out.routes)} route(s) '
                f'({sum(1 for r in out.routes if r.hop_count >= 2)} with ≥2 hops), '
                f'max hops={max_hops}, seeds={len(seeds)}, '
                f'buy_cache={len(buy_cache)} sell_cache={len(sell_cache)}'
            )
        return out

    def _station_export_names(
        self,
        system: str,
        hinted: list[str],
        *,
        station: str | None = None,
        fallback: list[str] | None = None,
        export_cache: dict[str, list[str]] | None = None,
    ) -> list[str]:
        """Export commodity names for a system/station (hints → Ardent → fallback)."""
        cache_key = (
            f'{(system or "").strip().upper()}|{(station or "").strip().upper()}'
        )
        names: list[str] = []
        seen: set[str] = set()

        def _add(n: str) -> None:
            key = (n or '').strip().upper()
            if not key or key in seen:
                return
            seen.add(key)
            names.append(n.strip())

        for n in hinted or []:
            _add(n)

        cached = (export_cache or {}).get(cache_key) if cache_key else None
        if cached is not None:
            for n in cached:
                _add(n)
        elif (system or '').strip() and isinstance(self.client, ArdentClient):
            ardent_names = self.client.system_export_names(system, station=station) or []
            if export_cache is not None:
                export_cache[cache_key] = list(ardent_names)
            for n in ardent_names:
                _add(n)
        elif export_cache is not None and cache_key:
            # Spansh: no system-export endpoint — mark empty so we don't re-query
            export_cache[cache_key] = []

        for n in fallback or []:
            _add(n)
        return names

    def _best_next_multi_hop_leg(
        self,
        *,
        from_system: str,
        from_station: str,
        cargo: int,
        export_names: list[str],
        fallback_exports: list[str],
        export_queries: int,
        exclude_commodities: set[str],
        blocked_stations: set[tuple[str, str]],
        min_profit: int,
        leg_ly: float,
        ship_hop_ly: float,
        max_jumps: int,
        max_arrival_ls: float,
        require_large: bool,
        allow_planetary: bool,
        allow_player: bool,
        allow_asteroid: bool,
        parallel: int,
        buy_cache: dict[tuple[str, str, str], tuple[int, int]],
        sell_cache: dict[tuple[str, str, int], list[dict[str, Any]]],
        export_cache: dict[str, list[str]],
        cache_lock: threading.Lock,
        progress: Callable[[str], None] | None = None,
    ) -> TradeRouteLeg | None:
        """Best outbound hop from a virtual station using known/export commodity list."""
        def report(msg: str) -> None:
            if progress:
                try:
                    progress(msg)
                except Exception:
                    pass

        with cache_lock:
            candidates = [
                n for n in self._station_export_names(
                    from_system,
                    export_names,
                    station=from_station,
                    fallback=fallback_exports,
                    export_cache=export_cache,
                )
                if n.strip().upper() not in exclude_commodities
            ][:export_queries]
        if not candidates:
            report(f'No export candidates at {from_system}/{from_station}.')
            return None

        report(
            f'Probing {len(candidates)} exports from {from_system}/{from_station}…'
        )

        def _probe(name: str) -> tuple[str, TradeRouteLeg | None]:
            try:
                buy_price, supply = self._buy_price_at_station(
                    from_system,
                    from_station,
                    name,
                    cargo,
                    leg_ly,
                    cache=buy_cache,
                    cache_lock=cache_lock,
                )
                if buy_price <= 0:
                    return name, None
                amount = min(cargo, supply) if supply > 0 else cargo
                if amount <= 0:
                    return name, None
                rows = self._cached_commodity_sell(
                    from_system,
                    name,
                    amount,
                    leg_ly,
                    cache=sell_cache,
                    cache_lock=cache_lock,
                )
            except Exception as e:
                logger.warning(f'multi-hop probe {name}@{from_system}: {e}')
                return name, None

            best: TradeRouteLeg | None = None
            for row in rows:
                if require_large and not bool(row.get('has_large_pad')):
                    continue
                if (not allow_planetary) and bool(row.get('is_planetary')):
                    continue
                if (not allow_asteroid) and self._is_asteroid_base(row):
                    continue
                if (not allow_player) and self._is_player_owned(row):
                    continue
                loop = self._loop_from_sell_row(
                    row,
                    commodity=name,
                    buy_system=from_system,
                    buy_station=from_station,
                    buy_price=buy_price,
                    amount=amount,
                    ship_hop_ly=ship_hop_ly,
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
                dest_key = (
                    loop.sell_system.strip().upper(),
                    loop.sell_station.strip().upper(),
                )
                # Block current buy station only; earlier stations may be better sells
                if dest_key in blocked_stations:
                    continue
                leg = TradeRouteLeg.from_loop(loop)
                if best is None or leg.total_profit > best.total_profit:
                    best = leg
            return name, best

        best_leg: TradeRouteLeg | None = None
        with ThreadPoolExecutor(max_workers=parallel) as pool:
            futs = [pool.submit(_probe, name) for name in candidates]
            for fut in as_completed(futs):
                _name, leg = fut.result()
                if leg is None:
                    continue
                if best_leg is None or leg.total_profit > best_leg.total_profit:
                    best_leg = leg
        return best_leg

    def _cached_commodity_sell(
        self,
        system: str,
        commodity: str,
        amount: int,
        max_ly: float,
        *,
        cache: dict[tuple[str, str, int], list[dict[str, Any]]],
        cache_lock: threading.Lock | None = None,
    ) -> list[dict[str, Any]]:
        key = (
            (system or '').strip().upper(),
            (commodity or '').strip().upper(),
            int(amount),
        )
        if cache_lock:
            with cache_lock:
                if key in cache:
                    return cache[key]
        elif key in cache:
            return cache[key]
        try:
            rows = self._commodity_sell(system, commodity, amount, max_ly) or []
        except Exception:
            rows = []
        if cache_lock:
            with cache_lock:
                cache[key] = rows
        else:
            cache[key] = rows
        return rows

    def _buy_price_at_station(
        self,
        system: str,
        station: str,
        commodity: str,
        cargo: int,
        max_ly: float,
        *,
        cache: dict[tuple[str, str, str], tuple[int, int]] | None = None,
        cache_lock: threading.Lock | None = None,
    ) -> tuple[int, int]:
        """Buy price + supply for commodity at a specific station."""
        ckey = (
            (system or '').strip().upper(),
            (station or '').strip().upper(),
            (commodity or '').strip().upper(),
        )
        if cache is not None:
            if cache_lock:
                with cache_lock:
                    if ckey in cache:
                        return cache[ckey]
            elif ckey in cache:
                return cache[ckey]
        price, supply = 0, 0
        # Ardent: direct system/commodity orders (more reliable than nearby-export match)
        if isinstance(self.client, ArdentClient):
            try:
                price, supply = self.client.station_buy_price(system, station, commodity)
            except Exception:
                price, supply = 0, 0
        if price <= 0:
            try:
                rows = self._commodity_buy(system, commodity, cargo, max_ly) or []
            except Exception:
                rows = []
            for row in rows:
                if not self._row_matches_station(row, system, station):
                    continue
                for m in row.get('market') or []:
                    if (m.get('commodity') or '').upper() == commodity.upper():
                        price = int(m.get('buy_price') or 0)
                        supply = int(m.get('supply') or 0)
                        break
                if price > 0:
                    break
        if cache is not None:
            if cache_lock:
                with cache_lock:
                    cache[ckey] = (price, supply)
            else:
                cache[ckey] = (price, supply)
        return price, supply

    def export_waypoints(self, loop: TradeLoop, filepath: str = './waypoints/trade_loop.json') -> str:
        """Write Buy/Sell (optional return) → REPEAT waypoint JSON for EDWayPoint."""
        # WP1 origin: sell return load (if any) then buy outbound
        wp1_sell: dict[str, int] = {}
        wp1_buy = {loop.commodity: int(loop.amount)}
        wp1_comment = f'Buy {loop.commodity} @ {loop.buy_price} cr/t'
        if loop.return_commodity:
            wp1_sell = {loop.return_commodity: int(loop.return_amount)}
            wp1_comment = (
                f'Sell {loop.return_commodity} @ {loop.return_sell_price} cr/t; '
                f'buy {loop.commodity} @ {loop.buy_price} cr/t'
            )

        # WP2 destination: sell outbound then buy return
        wp2_sell = {loop.commodity: int(loop.amount)}
        wp2_buy: dict[str, int] = {}
        wp2_comment = f'Sell {loop.commodity} @ {loop.sell_price} cr/t (~{loop.total_profit:,} cr out)'
        if loop.return_commodity:
            wp2_buy = {loop.return_commodity: int(loop.return_amount)}
            wp2_comment = (
                f'Sell {loop.commodity} @ {loop.sell_price}; '
                f'buy {loop.return_commodity} @ {loop.return_buy_price} '
                f'(~{loop.combined_profit:,} cr round-trip)'
            )

        # Keep quantities stable across REPEAT (do not zero after first pass)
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
                'UpdateCommodityCount': False,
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
                'SellCommodities': wp1_sell,
                'BuyCommodities': wp1_buy,
                'Comment': wp1_comment,
                'UpdateCommodityCount': False,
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
                'SellCommodities': wp2_sell,
                'BuyCommodities': wp2_buy,
                'Comment': wp2_comment,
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
                'Comment': (
                    'Round-trip loop'
                    + (f' (return {loop.return_commodity})' if loop.return_commodity else '')
                ),
                'UpdateCommodityCount': False,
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

    def export_waypoints_multi(
        self,
        route: TradeMultiRoute,
        filepath: str = './waypoints/trade_loop.json',
    ) -> str:
        """Write N-station multi-hop chain + REPEAT for Trade Loop Assist."""
        if not route.legs:
            raise ValueError('Multi-hop route has no legs')

        def _wp(
            system: str,
            station: str,
            sell: dict[str, int],
            buy: dict[str, int],
            comment: str,
            *,
            skip: bool = False,
        ) -> dict[str, Any]:
            return {
                'SystemName': system,
                'StationName': station,
                'GalaxyBookmarkType': '',
                'GalaxyBookmarkNumber': 0,
                'SystemBookmarkType': 'Nav Panel OCR' if system.upper() != 'REPEAT' else '',
                'SystemBookmarkNumber': 1 if system.upper() != 'REPEAT' else 0,
                'SellCommodities': sell,
                'BuyCommodities': buy,
                'Comment': comment,
                'UpdateCommodityCount': False,
                'FleetCarrierTransfer': False,
                'Skip': skip,
                'Completed': False,
            }

        data: dict[str, Any] = {
            'GlobalShoppingList': _wp(
                '',
                '',
                {},
                {},
                'Multi-hop trade route generated by EDAutoGUI',
                skip=True,
            ),
        }
        # Clear nav fields on global list
        data['GlobalShoppingList']['SystemBookmarkType'] = ''
        data['GlobalShoppingList']['SystemBookmarkNumber'] = 0

        legs = route.legs
        # WP1: buy first commodity at origin
        first = legs[0]
        data['1'] = _wp(
            first.buy_system,
            first.buy_station,
            {},
            {first.commodity: int(first.amount)},
            f'Buy {first.commodity} @ {first.buy_price} cr/t (hop 1/{len(legs)})',
        )

        # Intermediate / final sell stations
        for i, leg in enumerate(legs):
            wp_idx = str(i + 2)
            sell = {leg.commodity: int(leg.amount)}
            buy: dict[str, int] = {}
            comment = (
                f'Sell {leg.commodity} @ {leg.sell_price} cr/t '
                f'(~{leg.total_profit:,} cr)'
            )
            if i + 1 < len(legs):
                nxt = legs[i + 1]
                buy = {nxt.commodity: int(nxt.amount)}
                comment = (
                    f'Sell {leg.commodity} @ {leg.sell_price}; '
                    f'buy {nxt.commodity} @ {nxt.buy_price} '
                    f'(hop {i + 2}/{len(legs)})'
                )
            data[wp_idx] = _wp(
                leg.sell_system,
                leg.sell_station,
                sell,
                buy,
                comment,
            )

        repeat_idx = str(len(legs) + 2)
        data[repeat_idx] = _wp(
            'REPEAT',
            '',
            {},
            {},
            f'{len(legs)}-hop multi-hop chain (~{route.total_profit:,} cr)',
        )
        data[repeat_idx]['SystemBookmarkType'] = ''
        data[repeat_idx]['SystemBookmarkNumber'] = 0

        os.makedirs(os.path.dirname(os.path.abspath(filepath)) or '.', exist_ok=True)
        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
        logger.info(f'Multi-hop trade waypoints written: {filepath}')
        return filepath
