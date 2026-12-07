# Shopping Assist

The **Shopping** tab builds a commodity buy list, finds stations via [Spansh](https://spansh.co.uk) or [Ardent](https://ardent-insight.com) (**Load from** on the tab; shared `TradeMarketSource`), and exports an ordered waypoint file for **Waypoint Assist**.

## Flow

1. Open the **Shopping** tab → **Refresh ship** (needs journal system + cargo capacity).
2. Add commodities (autocomplete) and quantities. Check **Fill cargo** to max that item into remaining free space.
3. Set filters (max jumps, arrival LS, large pad, planetary).
4. **Find Route** — buy-market queries on the selected source, then a greedy multi-stop plan.
5. Review planned stops → **Apply Route** writes `waypoints/shopping_run.json` and loads Waypoints.
6. Enable **Waypoint Assist** (or check **Start … after apply**).

Assist docks, opens the commodities market, and buys each stop’s `BuyCommodities` (existing trade executor). Counts update when `UpdateCommodityCount` is true.

## Config (`AP.json`)

| Key | Default | Meaning |
|---|---|---|
| `ShoppingMaxJumps` | 5 | Search radius ≈ hop × jumps |
| `ShoppingDefaultJumpRange` | 30 | Fallback hop LY if Loadout unknown |
| `ShoppingMaxArrivalLs` | 0 | Max station arrival LS (0 = no limit) |
| `ShoppingRequireLargePad` | false | Force large pad (also auto for L ships via Loadout) |
| `ShoppingAllowPlanetary` | false | Include planetary docks |
| `ShoppingAllowPlayerOwned` | false | Fleet carriers / squadron carriers |
| `ShoppingMaxStops` | 8 | Cap on planned stations |

Hop range reuses **Trade hop range** / `TradeJumpRange` when set.

## Notes

- Spansh prices/stock can lag; live Market.json at the dock is what Assist uses to buy.
- Unfulfilled items (no market in range) are listed in the status line after Find Route.
- v1 planner is greedy (cover many items / closer / cheaper) — not a global optimum.
