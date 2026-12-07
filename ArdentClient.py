from __future__ import annotations

from typing import Any
from urllib.parse import quote

import requests

from EDlogger import logger

ARDENT_BASE = 'https://api.ardent-insight.com/v2'
DEFAULT_UA = 'EDAutoGUI-TradeLoop/1.0'


class ArdentError(Exception):
    pass


def commodity_slug(name: str) -> str:
    """Ardent path names are alphanumeric lowercase (e.g. Synthetic Meat → syntheticmeat)."""
    return ''.join(ch for ch in (name or '').lower() if ch.isalnum())


def localize_commodity_slug(slug: str, known_names: list[str] | None = None) -> str:
    """Map ardent slug back to a display name when possible."""
    s = commodity_slug(slug)
    if not s:
        return slug or ''
    for name in known_names or []:
        if commodity_slug(name) == s:
            return name
    # Title-case fallback: syntheticmeat → Syntheticmeat (ok for API round-trip)
    return slug


class ArdentClient:
    """Ardent Insight REST client returning Spansh-shaped market rows for TradeLoopFinder.

    Sell search  → nearby importers  (places that buy from you)
    Buy search   → nearby exporters  (places you can buy from)
    """

    def __init__(self, user_agent: str = DEFAULT_UA, timeout: float = 30.0):
        self.session = requests.Session()
        self.session.headers.update({'User-Agent': user_agent})
        self.timeout = timeout
        self._known_commodities: list[str] | None = None

    def set_known_commodities(self, names: list[str]) -> None:
        self._known_commodities = list(names or [])

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = path if path.startswith('http') else f'{ARDENT_BASE}{path}'
        resp = self.session.get(url, params=params or {}, timeout=self.timeout)
        if resp.status_code != 200:
            raise ArdentError(f'Ardent HTTP {resp.status_code}: {resp.text[:200]}')
        return resp.json()

    def commodity_sell(
        self,
        system: str,
        commodity: str,
        amount: int,
        *,
        max_distance: float | None = None,
    ) -> list[dict[str, Any]]:
        """Places that import `commodity` near `system` (you sell there)."""
        slug = commodity_slug(commodity)
        if not system or not slug:
            return []
        dist = int(max(1, min(int(max_distance or 100), 500)))
        path = (
            f'/system/name/{quote(system, safe="")}/commodity/name/'
            f'{quote(slug, safe="")}/nearby/imports'
        )
        params = {
            'minVolume': max(1, int(amount or 1)),
            'minPrice': 1,
            'fleetCarriers': 0,
            'maxDistance': dist,
            'maxDaysAgo': 30,
        }
        logger.info(f'Ardent nearby imports {commodity} near {system} ≤{dist}ly')
        try:
            rows = self._get(path, params)
        except ArdentError:
            raise
        except Exception as e:
            raise ArdentError(str(e)) from e
        if not isinstance(rows, list):
            return []
        return [self._to_spansh_sell_row(r, commodity) for r in rows if isinstance(r, dict)]

    def commodity_buy(
        self,
        system: str,
        commodity: str,
        amount: int,
        *,
        max_distance: float | None = None,
    ) -> list[dict[str, Any]]:
        """Places that export `commodity` near `system` (you buy there)."""
        slug = commodity_slug(commodity)
        if not system or not slug:
            return []
        dist = int(max(1, min(int(max_distance or 100), 500)))
        path = (
            f'/system/name/{quote(system, safe="")}/commodity/name/'
            f'{quote(slug, safe="")}/nearby/exports'
        )
        params = {
            'minVolume': max(1, int(amount or 1)),
            'fleetCarriers': 0,
            'maxDistance': dist,
            'maxDaysAgo': 30,
        }
        logger.info(f'Ardent nearby exports {commodity} near {system} ≤{dist}ly')
        try:
            rows = self._get(path, params)
        except ArdentError:
            raise
        except Exception as e:
            raise ArdentError(str(e)) from e
        if not isinstance(rows, list):
            return []
        return [self._to_spansh_buy_row(r, commodity) for r in rows if isinstance(r, dict)]

    def system_export_names(self, system: str, station: str | None = None) -> list[str]:
        """Localized commodity names exported in `system` (optionally at one station)."""
        if not system:
            return []
        path = f'/system/name/{quote(system, safe="")}/commodities/exports'
        try:
            rows = self._get(path, {'fleetCarriers': 0, 'maxDaysAgo': 30, 'minVolume': 1})
        except Exception as e:
            logger.warning(f'Ardent system exports {system}: {e}')
            return []
        if not isinstance(rows, list):
            return []
        want_stn = (station or '').strip().upper()
        names: list[str] = []
        seen: set[str] = set()
        for r in rows:
            if not isinstance(r, dict):
                continue
            if want_stn:
                row_stn = (r.get('stationName') or r.get('station') or '').strip().upper()
                if row_stn and row_stn != want_stn:
                    continue
            slug = r.get('commodityName') or ''
            name = localize_commodity_slug(slug, self._known_commodities)
            key = name.upper()
            if key in seen:
                continue
            seen.add(key)
            names.append(name)
        # If station filter yielded nothing (schema without stationName), fall back to system-wide
        if want_stn and not names:
            return self.system_export_names(system, station=None)
        return names

    def station_buy_price(
        self,
        system: str,
        station: str,
        commodity: str,
    ) -> tuple[int, int]:
        """Buy price + stock for commodity at a station via system commodity orders."""
        slug = commodity_slug(commodity)
        if not system or not station or not slug:
            return 0, 0
        path = (
            f'/system/name/{quote(system, safe="")}/commodity/name/'
            f'{quote(slug, safe="")}'
        )
        try:
            rows = self._get(path, {'maxDaysAgo': 30})
        except Exception as e:
            logger.debug(f'Ardent station buy {commodity}@{system}/{station}: {e}')
            return 0, 0
        if not isinstance(rows, list):
            # Some responses wrap a single object / {commodities: [...]}
            if isinstance(rows, dict):
                rows = rows.get('commodities') or rows.get('orders') or rows.get('markets') or [rows]
            else:
                return 0, 0
        want = station.strip().upper()
        for r in rows:
            if not isinstance(r, dict):
                continue
            row_stn = (r.get('stationName') or r.get('station') or '').strip().upper()
            if row_stn and row_stn != want:
                continue
            buy = int(r.get('buyPrice') or r.get('buy_price') or 0)
            stock = int(r.get('stock') or r.get('supply') or 0)
            if buy > 0:
                return buy, stock
        return 0, 0

    def _to_spansh_sell_row(self, row: dict[str, Any], commodity: str) -> dict[str, Any]:
        """Normalize Ardent importer row → Spansh commodity_sell result shape."""
        stype = (row.get('stationType') or '') or ''
        pad = int(row.get('maxLandingPadSize') or 0)
        display = commodity
        slug = row.get('commodityName') or ''
        if slug and self._known_commodities:
            display = localize_commodity_slug(slug, self._known_commodities) or commodity
        return {
            'system_name': row.get('systemName') or '',
            'name': row.get('stationName') or '',
            'distance': float(row.get('distance') or 0),
            'distance_to_arrival': float(row.get('distanceToArrival') or 0),
            'has_large_pad': pad >= 3,
            'is_planetary': bool(row.get('bodyId')) or 'planetary' in stype.lower()
            or 'settlement' in stype.lower()
            or 'surface' in stype.lower(),
            'type': stype,
            'market_id': row.get('marketId'),
            'market_updated_at': row.get('updatedAt'),
            'is_fleet_carrier': 'fleet' in stype.lower() or 'carrier' in stype.lower(),
            'market': [
                {
                    'commodity': display,
                    'sell_price': int(row.get('sellPrice') or 0),
                    'demand': int(row.get('demand') or 0),
                    'buy_price': int(row.get('buyPrice') or 0),
                    'supply': int(row.get('stock') or 0),
                }
            ],
            # Populated later for return-leg discovery when needed
            'export_commodities': [],
            '_ardent': True,
        }

    def _to_spansh_buy_row(self, row: dict[str, Any], commodity: str) -> dict[str, Any]:
        """Normalize Ardent exporter row → Spansh commodity_buy result shape."""
        stype = (row.get('stationType') or '') or ''
        pad = int(row.get('maxLandingPadSize') or 0)
        display = commodity
        slug = row.get('commodityName') or ''
        if slug and self._known_commodities:
            display = localize_commodity_slug(slug, self._known_commodities) or commodity
        return {
            'system_name': row.get('systemName') or '',
            'name': row.get('stationName') or '',
            'distance': float(row.get('distance') or 0),
            'distance_to_arrival': float(row.get('distanceToArrival') or 0),
            'has_large_pad': pad >= 3,
            'is_planetary': bool(row.get('bodyId')) or 'planetary' in stype.lower()
            or 'settlement' in stype.lower()
            or 'surface' in stype.lower(),
            'type': stype,
            'market_id': row.get('marketId'),
            'market_updated_at': row.get('updatedAt'),
            'is_fleet_carrier': 'fleet' in stype.lower() or 'carrier' in stype.lower(),
            'market': [
                {
                    'commodity': display,
                    'buy_price': int(row.get('buyPrice') or 0),
                    'supply': int(row.get('stock') or 0),
                    'sell_price': int(row.get('sellPrice') or 0),
                    'demand': int(row.get('demand') or 0),
                }
            ],
            '_ardent': True,
        }


def create_trade_market_client(ap, *, known_commodities: list[str] | None = None):
    """Factory: SpanshClient or ArdentClient from AP config TradeMarketSource."""
    from SpanshClient import SpanshClient

    source = str(getattr(ap, 'config', {}).get('TradeMarketSource', 'ardent') or 'ardent').strip().lower()
    if source != 'spansh':
        client = ArdentClient(user_agent='EDAutoGUI-Ardent/1.0')
        if known_commodities:
            client.set_known_commodities(known_commodities)
        else:
            try:
                import EDAP_data
                client.set_known_commodities(EDAP_data.sorted_commodities())
            except Exception:
                pass
        return client
    return SpanshClient()
