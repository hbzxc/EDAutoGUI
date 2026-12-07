# Powerplay Reinforcement Assist

The **Powerplay** tab finds **reinforcement** pickup→delivery loops for your pledged Power using [Spansh](https://spansh.co.uk) system/station search, then exports a waypoint file for **Powerplay Reinforce Assist** (Main tab).

## Flow

1. Be pledged to a Power (journal `Powerplay` event) or set **Pledged Power override** / `PowerplayPower` in `AP.json`.
2. Open the **Powerplay** tab → **Refresh** → **Find Loops**.
3. Select one row (or **Auto-Select Best**) → **Use Selected**.
4. That writes `waypoints/powerplay_reinforce.json` and loads the Waypoints editor:
   - WP1: collect reinforcement commodity at a Fortified/Stronghold **Power Contact**
   - WP2: deliver at a friendly system Power Contact (not the pickup system)
   - WP3: `REPEAT`
5. Enable **Powerplay Reinforce Assist** on the Main tab (or check **Start … after apply**).

Travel uses the same FSD / Nav Panel OCR / Supercruise Assist path as Trade Loop Assist. Station actions use **Power Contact**, then optionally the **commodities market** to fill leftover cargo.

### Fill remaining cargo (market)

When **Use Selected** exports a loop (and `PowerplayFillTradeSpace` is true, default), Spansh picks the **highest cr/t trade** between the pickup and delivery stations each way:

| Waypoint | Order |
|---|---|
| WP1 pickup | Sell return filler (if any) → **Collect** reinforcement → Buy outbound filler (fill free space) |
| WP2 deliver | Sell outbound filler → **Deliver** reinforcement → Buy return filler |

Buy/sell qty is **9999** (max / free cargo). Reinforcement cargo is never sold on the market.

### Resume from cargo

If `Cargo.json` already holds the reinforcement commodity, Assist resumes at the **deliver** waypoint (keyed off `PowerplayCommodity`, not market Sell lists).

## Game rules (v1)

| Step | Where | What |
|---|---|---|
| Pickup | Your Power **Fortified** or **Stronghold** | Allocated reinforcement commodity from Power Contact |
| Deliver | Your Power **Exploited / Fortified / Stronghold** | Same commodity to Power Contact — **not** the pickup system |

Commodity names are Power-specific (e.g. Edmund Mahon → *Alliance Legislative Contract*). See `PowerplayData.py`.

## Config (`AP.json`)

| Key | Default | Meaning |
|---|---|---|
| `PowerplayPower` | `""` | Override pledged Power if journal missing |
| `PowerplayDefaultJumpRange` | 30 | Fallback hop LY if Loadout unknown |
| `PowerplayMaxJumps` | 3 | Search radius ≈ hop × jumps |
| `PowerplayMaxArrivalLs` | 0 | Max station arrival LS (0 = no limit) |
| `PowerplayResultLimit` | 20 | Max rows listed |
| `PowerplayAllowPlanetary` | false | Include planetary docks |
| `PowerplayPickupSystemLimit` | 12 | Spansh pickup systems queried |
| `PowerplayDeliverSystemLimit` | 20 | Spansh delivery systems queried |
| `PowerplayFillTradeSpace` | true | Bake best Spansh filler trades into Buy/Sell for leftover cargo |

Hop range reuses **Trade hop range** / `TradeJumpRange` from the ship summary (0 = Loadout). Filler min profit reuses `TradeLoopMinProfitPerTon`.

## Notes

- Spansh Powerplay data can lag; quiet systems may be missing or stale.
- Power Contact UI layouts vary by station — calibrate `power_contact*` regions if OCR misses.
- Allocation refreshes on a timer; empty allocation fails collect (Assist logs and stops that pass).
- Acquisition / Undermining are out of scope for v1.
