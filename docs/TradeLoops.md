# Trade Loops (Spansh)

The **Trade Loops** tab finds **buy→sell** commodity trades from your current station using [Spansh](https://spansh.co.uk/trade) (local `Market.json` + `/commodity/sell`, many destinations), then exports a waypoint file for **Trade Loop Assist** (Main tab).

## Flow

1. Dock at a station with a commodities market (journal must know system + station).
2. Open **Trade Loops**, click **Refresh ship** if needed.
3. Set **Trade hop range (LY)** if you want a laden range lower than Loadout `MaxJumpRange` (0 = use Loadout).
4. Set **Max jumps** (1–5) if you want sell stations farther than one FSD hop (Galaxy Map plots the multi-jump route).
5. **Find Loops** — reads local `Market.json` buyables, then queries Spansh `/commodity/sell` in parallel (many destinations).
6. Select a row (or **Auto-Select Best**) and **Use Selected**.
7. That writes `waypoints/trade_loop.json` and loads it into the Waypoints editor:
   - WP1: buy commodity at current station  
   - WP2: sell at destination  
   - WP3: `REPEAT` (fly back and run again)
8. Enable **Trade Loop Assist** on the Main tab (or check **Start Trade Loop Assist after apply**).

Stations are targeted by **Nav Panel OCR** using the Spansh station names (not System Map bookmark #1).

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
| `TradeJumpRange` | 0 | LY per hop for Spansh (`max_hop_distance`). 0 = use Loadout |
| `TradeLoopDefaultJumpRange` | 30 | Fallback if Loadout range missing |
| `TradeLoopMaxJumps` | 1 | Max FSD jumps to sell (1–5). Expands search to hop-range × jumps; still one buy→sell |
| `TradeLoopMaxArrivalLs` | 0 | Max sell-station distance-to-arrival in light seconds from the star (0 = no limit) |
| `TradeLoopMinProfitPerTon` | 1000 | Filter low-margin trades |
| `TradeLoopResultLimit` | 15 | Max rows listed |
| `TradeLoopCommodityQueries` | 10 | How many local buyables to ask Spansh sell-search about (1–20) |
| `TradeLoopParallelQueries` | 6 | Concurrent Spansh `/commodity/sell` requests (1–10) |
| `TradeLoopEnrichTradeRoute` | false | Also poll Spansh `/trade/route` (slow; adds one “best” route) |
| `TradeLoopAllowPlanetary` | false | Spansh `allow_planetary` |
| `TradeLoopAllowAsteroidBase` | false | Include asteroid bases (often hidden by Nav Panel filters) |
| `TradeLoopAllowPlayerOwned` | false | Spansh player-owned stations |
| `TradeLoopAllowPermit` | true | Allow permit systems |

## Notes

- Spansh `/trade/route` only returns a single “best” route and is slow (job poll); Find Loops uses parallel `/commodity/sell` instead. EDDN is a live push feed, not a query API — Spansh already indexes that data.
- Open the Commodities Market once before Find Loops so `Market.json` is fresh.
- Spansh data depends on community market updates; stale markets can fail in-game.
- Round trips are **one-way cargo** (buy → sell → empty return via REPEAT), not two-way return loads.
- Please be polite to Spansh’s API; avoid spamming Find Loops.
