from __future__ import annotations

import time
from typing import Any
from urllib.parse import quote

import requests

from EDlogger import logger

SPANSH_BASE = 'https://spansh.co.uk/api'
DEFAULT_UA = 'EDAutoGUI-TradeLoop/1.0'


class SpanshError(Exception):
    pass


class SpanshClient:
    """Thin Spansh HTTP client for trade routes and neutron-style routing."""

    def __init__(self, user_agent: str = DEFAULT_UA, timeout: float = 30.0):
        self.session = requests.Session()
        self.session.headers.update({'User-Agent': user_agent})
        self.timeout = timeout

    def _get(self, path: str, **kwargs) -> requests.Response:
        url = path if path.startswith('http') else f'{SPANSH_BASE}{path}'
        return self.session.get(url, timeout=self.timeout, **kwargs)

    def _post_form(self, path: str, data: dict[str, Any]) -> requests.Response:
        url = path if path.startswith('http') else f'{SPANSH_BASE}{path}'
        return self.session.post(url, data=data, timeout=self.timeout)

    def _post_json(self, path: str, payload: dict[str, Any]) -> requests.Response:
        url = path if path.startswith('http') else f'{SPANSH_BASE}{path}'
        return self.session.post(url, json=payload, timeout=self.timeout)

    def poll_job(self, job_id: str, max_wait: float = 90.0, interval: float = 1.0) -> dict[str, Any]:
        """Poll /api/results/{job} until complete or timeout."""
        deadline = time.time() + max_wait
        last_text = ''
        while time.time() < deadline:
            resp = self._get(f'/results/{job_id}')
            last_text = resp.text
            if resp.status_code == 202:
                time.sleep(interval)
                continue
            if resp.status_code != 200:
                raise SpanshError(f'Spansh job {job_id} failed: HTTP {resp.status_code} {resp.text[:200]}')
            data = resp.json()
            state = (data.get('state') or '').lower()
            status = (data.get('status') or '').lower()
            if state == 'completed' or status == 'ok' or 'result' in data:
                return data
            time.sleep(interval)
        raise SpanshError(f'Spansh job {job_id} timed out after {max_wait}s ({last_text[:120]})')

    def search_stations(self, query: str) -> list[dict[str, Any]]:
        """Autocomplete stations: GET /api/stations?q=..."""
        resp = self._get('/stations', params={'q': query})
        if resp.status_code != 200:
            raise SpanshError(f'Station search failed: HTTP {resp.status_code}')
        data = resp.json()
        if isinstance(data, list):
            return data
        return data.get('results') or data.get('stations') or []

    def search(self, query: str) -> dict[str, Any]:
        resp = self._get('/search', params={'q': query})
        if resp.status_code != 200:
            raise SpanshError(f'Search failed: HTTP {resp.status_code}')
        return resp.json()

    def commodity_buy(self, system: str, commodity: str, amount: int) -> list[dict[str, Any]]:
        path = f'/commodity/buy/{quote(system, safe="")}/{quote(commodity, safe="")}/{int(amount)}'
        resp = self._get(path)
        if resp.status_code != 200:
            raise SpanshError(f'Commodity buy search failed: HTTP {resp.status_code}')
        return (resp.json() or {}).get('results') or []

    def commodity_sell(self, system: str, commodity: str, amount: int) -> list[dict[str, Any]]:
        path = f'/commodity/sell/{quote(system, safe="")}/{quote(commodity, safe="")}/{int(amount)}'
        resp = self._get(path)
        if resp.status_code != 200:
            raise SpanshError(f'Commodity sell search failed: HTTP {resp.status_code}')
        return (resp.json() or {}).get('results') or []

    def trade_route(
        self,
        system: str,
        station: str,
        *,
        max_cargo: int,
        max_hop_distance: float,
        max_hops: int = 1,
        starting_capital: int = 999_999_999,
        requires_large_pad: bool = False,
        allow_planetary: bool = False,
        allow_player_owned: bool = False,
        allow_restricted_access: bool = False,
        allow_prohibited: bool = False,
        permit: bool = True,
        unique: bool = False,
        max_system_distance: float = 10_000_000,
        max_wait: float = 90.0,
    ) -> list[dict[str, Any]]:
        """
        Submit Spansh trade planner job (same fields as https://spansh.co.uk/trade).
        Returns the result list (one-hop trades when max_hops=1).
        """
        if not system or not station:
            raise SpanshError('trade_route requires system and station')

        data = {
            'system': system,
            'station': station,
            'max_cargo': int(max_cargo),
            'max_hop_distance': float(max_hop_distance),
            'max_hops': int(max_hops),
            'starting_capital': int(starting_capital),
            'requires_large_pad': 1 if requires_large_pad else 0,
            'allow_planetary': 1 if allow_planetary else 0,
            'allow_player_owned': 1 if allow_player_owned else 0,
            'allow_restricted_access': 1 if allow_restricted_access else 0,
            'allow_prohibited': 1 if allow_prohibited else 0,
            'permit': 1 if permit else 0,
            'unique': 1 if unique else 0,
            'max_system_distance': float(max_system_distance),
        }
        logger.info(
            f'Spansh trade_route from {system}/{station} cargo={max_cargo} '
            f'hop_ly={max_hop_distance} hops={max_hops} large_pad={requires_large_pad}'
        )
        resp = self._post_form('/trade/route', data)
        if resp.status_code == 400:
            raise SpanshError(resp.json().get('error') if resp.text else 'Invalid trade request')
        if resp.status_code != 202:
            raise SpanshError(f'Trade route submit failed: HTTP {resp.status_code} {resp.text[:200]}')
        job = (resp.json() or {}).get('job')
        if not job:
            raise SpanshError('Trade route submit returned no job id')
        result = self.poll_job(job, max_wait=max_wait)
        rows = result.get('result')
        if rows is None:
            return []
        if isinstance(rows, dict):
            return [rows]
        return list(rows)

    def plot_route(
        self,
        source: str,
        destination: str,
        jump_range: float,
        efficiency: int = 60,
        max_wait: float = 60.0,
    ) -> list[dict[str, Any]]:
        """Neutron/generic ship route: POST /api/route then poll results."""
        resp = self._post_form('/route', {
            'from': source,
            'to': destination,
            'range': float(jump_range),
            'efficiency': int(efficiency),
        })
        if resp.status_code not in (200, 202):
            raise SpanshError(f'Route submit failed: HTTP {resp.status_code} {resp.text[:200]}')
        payload = resp.json() or {}
        if resp.status_code == 200 and 'result' in payload:
            result = payload['result']
        else:
            job = payload.get('job')
            if not job:
                raise SpanshError('Route submit returned no job id')
            payload = self.poll_job(job, max_wait=max_wait)
            result = payload.get('result') or {}
        jumps = result.get('system_jumps') or result.get('jumps') or []
        if isinstance(jumps, dict):
            return [jumps]
        return list(jumps)

    def systems_search(
        self,
        *,
        filters: dict[str, Any],
        reference_system: str | None = None,
        reference_coords: dict[str, float] | None = None,
        size: int = 25,
        page: int = 0,
        sort: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """POST /api/systems/search — Powerplay-aware system discovery."""
        payload: dict[str, Any] = {
            'filters': filters or {},
            'size': max(1, min(int(size), 100)),
            'page': max(0, int(page)),
            'sort': sort or [{'distance': {'direction': 'asc'}}],
        }
        if reference_system:
            payload['reference_system'] = reference_system
        if reference_coords:
            payload['reference_coords'] = reference_coords
        resp = self._post_json('/systems/search', payload)
        if resp.status_code != 200:
            raise SpanshError(f'Systems search failed: HTTP {resp.status_code} {resp.text[:200]}')
        return resp.json() or {}

    def stations_search(
        self,
        *,
        filters: dict[str, Any],
        reference_system: str | None = None,
        reference_coords: dict[str, float] | None = None,
        size: int = 25,
        page: int = 0,
        sort: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """POST /api/stations/search — dockable Power Contact stations."""
        payload: dict[str, Any] = {
            'filters': filters or {},
            'size': max(1, min(int(size), 100)),
            'page': max(0, int(page)),
            'sort': sort or [{'distance': {'direction': 'asc'}}],
        }
        if reference_system:
            payload['reference_system'] = reference_system
        if reference_coords:
            payload['reference_coords'] = reference_coords
        resp = self._post_json('/stations/search', payload)
        if resp.status_code != 200:
            raise SpanshError(f'Stations search failed: HTTP {resp.status_code} {resp.text[:200]}')
        return resp.json() or {}
