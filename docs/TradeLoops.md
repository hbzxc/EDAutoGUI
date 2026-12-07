# Trade Loops

The **Trade Loops** tab finds **buy→sell** commodity trades from your current station using either [Spansh](https://spansh.co.uk/trade) or [Ardent Insight](https://ardent-insight.com) (local `Market.json` + sell/buy search), then exports a waypoint file for **Trade Loop Assist** (Main tab).

Use **Load from** on the tab to pick **Ardent** (default; nearby imports/exports) or **Spansh**. The choice is stored as `TradeMarketSource` and also applies to Shopping and Powerplay filler trades.

**Route mode**:

- **Round-trip** (default) — classic A↔B with optional return load.
- **Multi-hop** — greedy chain: buy→sell→buy→sell across stations (works with Spansh or Ardent; no Spansh trade-planner job). Set **Max hops** (2–5). Later hops may sell back to earlier stations when that is more profitable (e.g. A→B→A).

## Flow

1. Dock at a station with a commodities market (journal must know system + station).
2. Open **Trade Loops**, click **Refresh ship** if needed.
3. Set **Trade hop range (LY)** if you want a laden range lower than Loadout `MaxJumpRange` (0 = use Loadout).
4. Set **Max jumps** (1–5) if you want sell stations farther than one FSD hop (Galaxy Map plots the multi-jump route).
5. Pick **Route mode**. For Multi-hop, set **Max hops**.
6. **Find Loops** — Round-trip: local `Market.json` buyables → sell search → optional return load. Multi-hop: same seed outbound legs, then greedily extend using destination exports.
7. Select a row (or **Auto-Select Best**) and **Use Selected**.
8. That writes `waypoints/trade_loop.json` and loads it into the Waypoints editor:
   - Round-trip: WP1 buy (+ sell return), WP2 sell (+ buy return), WP3 `REPEAT`
   - Multi-hop: one waypoint per station (sell previous / buy next), then `REPEAT`
9. Enable **Trade Loop Assist** on the Main tab (or check **Start Trade Loop Assist after apply**).

Stations are targeted by **Nav Panel OCR** using the Spansh station names (not System Map bookmark #1). If the ship has a **Supercruise Assist** module, Nav selects SCA (one right of Lock Destination), aligns, then waits for arrival; otherwise it locks the destination and uses the custom SC Assist flight loop.

### Resume from cargo

When **Trade Loop Assist** starts, it reads `Cargo.json` and resumes at the station waypoint whose `SellCommodities` match what you are already carrying (most matching tons wins). Empty hold or no match → start at WP1 as usual. Example: holding the outbound commodity skips the buy station and goes straight to the sell destination.

## Ship data used

| Field | Source |
|---|---|
| Cargo free / capacity | `Status.json` Cargo + journal Loadout `CargoCapacity` |
| Pad size | journal ship type → S/M/L (`requires_large_pad` when L) |
| Max jump range | journal Loadout `MaxJumpRange` |
| Trade hop range | `TradeJumpRange` config/UI, else MaxJumpRange, else `TradeLoopDefaultJumpRange` |
| Origin | journal `cur_star_system` / `cur_station` |

## Config (`AP.json`)

| Key | Default | Meaning |
|---|---|---|
| `TradeMarketSource` | ardent | `ardent` or `spansh` — market API for Find Loops / Shopping / PP fillers |
| `TradeJumpRange` | 0 | LY per hop for search radius. 0 = use Loadout |
| `TradeLoopDefaultJumpRange` | 30 | Fallback if Loadout range missing |
| `TradeLoopRouteMode` | roundtrip | `roundtrip` or `multihop` |
| `TradeLoopMaxHops` | 3 | Multi-hop only: max buy→sell legs (2–5) |
| `TradeLoopMaxJumps` | 1 | Max FSD jumps per buy→sell leg (1–5). Expands search to hop-range × jumps |
| `TradeLoopMaxArrivalLs` | 0 | Max sell-station distance-to-arrival in light seconds from the star (0 = no limit) |
| `TradeLoopMinProfitPerTon` | 1000 | Filter low-margin trades |
| `TradeLoopResultLimit` | 15 | Max rows listed |
| `TradeLoopCommodityQueries` | 10 | How many local buyables to ask Spansh sell-search about (1–20) |
| `TradeLoopParallelQueries` | 6 | Concurrent Spansh commodity requests (1–10) |
| `TradeLoopEnrichTradeRoute` | false | Also poll Spansh `/trade/route` (slow; adds one “best” route) |
| `TradeLoopEnableReturnLeg` | true | Discover return loads and rank by combined profit |
| `TradeLoopReturnExportsPerDest` | 3 | Max destination export commodities probed per station |
| `TradeLoopReturnDestLimit` | 12 | Max unique destinations searched for return loads |
| `TradeLoopAllowPlanetary` | false | Spansh `allow_planetary` |
| `TradeLoopAllowAsteroidBase` | false | Include asteroid bases (often hidden by Nav Panel filters) |
| `TradeLoopAllowPlayerOwned` | false | Spansh player-owned stations |
| `TradeLoopAllowPermit` | true | Allow permit systems |

## Notes

- Spansh `/trade/route` only returns a single “best” route and is slow (job poll); Find Loops uses parallel `/commodity/sell` + `/commodity/buy` instead. EDDN is a live push feed, not a query API — Spansh already indexes that data.
- Open the Commodities Market once before Find Loops so `Market.json` is fresh (needed for outbound buy prices and origin sell prices on the return).
- Spansh data depends on community market updates; stale markets can fail in-game.
- Round-trip ranking score = **combined profit / (jumps × 2)** so return loads raise a loop’s place in the list.
- Multi-hop ranking score = **total chain profit / total jumps**; chains are not forced closed, but next-hop search may revisit prior stations if they beat a new destination (only the current buy station is blocked).
- Multi-hop prefers routes with **≥2 hops**; if nothing extends, 1-hop seeds are shown with a warning. Spansh often omits station export lists — the planner falls back to probing seed commodities as possible next buys (Ardent can list system exports directly).
- Multi-hop `REPEAT` flies empty from the last sell station back to WP1 when the chain does not already end there; that reposition is intentional so Assist can cycle the chain.
- Trade Loop Assist uses current cargo to pick the next sell station on start (partial loops resume without restarting from WP1).
- Please be polite to Spansh’s API; avoid spamming Find Loops.
