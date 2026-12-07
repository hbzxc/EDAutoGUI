# Settings

## Settings Tab

![Settings](../screen/Settings.png)

## Autopilot
* Sun Bright Threshold : The low level for brightness detection, range 0-255, want to mask out darker items
* Nav Align Tries : How many attempts the ap should make at alignment.
* Jump Tries : How many attempts the ap should make to jump.
* Docking Retries : How many attempts to make to dock.
* Wait For Autodock : After docking granted, wait this amount of time for us to get docked with autodocking
* Enable Randomness
* Automatic logout

## Buttons
* Home - Start FSD Assist
* Ins  - Start SC Assist
* Pg Up - Start Robigo Assist
* End  - Terminate any running assistants (all Main + Debug/Test assists)

Hot keys are now configurable in the config-AP.json file, so you can remap them. Be sure not to use any keys you have mapped in ED.
The hotkey must be in the format 'ctrl+shift+a, s'. This would trigger when the user holds ctrl, shift and "a" at once, releases, and then presses "s". To represent literal commas, pluses, and spaces, use their names ('comma', 'plus', 'space').
For those wanting a detailed list, refer to the [Keyboard](https://github.com/boppreh/keyboard/tree/master) module's [winkeyboard.py](https://github.com/boppreh/keyboard/blob/master/keyboard/_winkeyboard.py) file.

## Fuel
* Refuel Threshold : If fuel level get below this level, it will attempt refuel.
* Scoop Timeout : Number of second to wait for full tank, might mean we are not scooping well or got a small scooper.
* Fuel Threshold Abort : Level at which AP will terminate, because we are not scooping well.

## Overlay
* Enable : Draw live autopilot state over the Elite Dangerous client window (AP mode, current step status, ship status, system, jumps, ETA).
* X Offset : Offset left the screen to start place overlay text.
* Y Offset : Offset down the screen to start place overlay text.
* Font Size : Font size of the overlay.

## Keys
* Modifier Key Delay : Delay for key modifiers to ensure modifier is detected before/after the key.
* Default Hold Time : Default hold time for a key press.
* Repeat Key Delay : Delay between key press repeats.

## Voice
* Enable Voice - Turns on/off voice

## ELW Scanner
* ELW Scanner: will perform FSS scans while FSD Assist is traveling between stars.  If the FSS
    shows a signal in the region of Earth, Water or Ammonia type worlds, it will announce that discovery
    and log it into elw.txt file.  Note: it does not do the FSS scan, you would need to terminate FSD Assist
    and manually perform the detailed FSS scan to get credit.  Or come back later to the elw.txt file
    and go to those systems to perform additional detailed scanning. The elw.txt file looks like:<br>
      _Oochoss BL-M d8-3  %(dot,sig):   0.39,   0.79 Ammonia date: 2022-01-22 11:17:51.338134<br>
       Slegi BG-E c28-2  %(dot,sig):   0.36,   0.75 Water date: 2022-01-22 11:55:30.714843<br>
       Slegi TM-L c24-4  %(dot,sig):   0.31,   0.85 Earth date: 2022-01-22 12:04:47.527793<br>_

## AFK Combat
* Command SLF to Attack at Will

## CV Navigation (AP.json)

These keys live in `configs/AP.json` (defaults are filled on load if missing):

| Key | Default | Purpose |
|-----|---------|---------|
| `ml_min_conf_compass` | 0.50 | YOLO floor for compass ring |
| `ml_min_conf_navpoint` | 0.50 | YOLO floor for navpoint / navpoint-behind |
| `ml_min_conf_target` | 0.50 | YOLO floor for destination reticule |
| `ml_min_conf_target_occluded` | 0.50 | YOLO floor for occluded reticule |
| `fusion_disagree_deg` | 2.0 | Prefer higher-confidence sensor when compass/target pitch/yaw disagree by more than this |
| `disengage_ocr_sim` | 0.35 | OCR similarity for PRESS TO DISENGAGE |
| `disengage_ocr_hits_required` | 2 | Consecutive OCR hits before HyperSuper |
| `occluded_fly_time` | 15.0 | Seconds to fly away during occluded reposition |
| `lost_coast_time` | 10.0 | Coast time after SC target lost before re-align |
| `sun_dead_ahead_pct` | 5.0 | Sun brightness % that triggers pitch-up avoid |
| `UndockWaitTimeout` | 120.0 | Seconds to wait for Status `FlagsDocked` clear after undock |
| `AutolaunchClearTimeout` | 90.0 | Max wait for HUD `AUTO LAUNCH IN PROGRESS` to disappear after undock |
| `AutolaunchOcrSim` | 0.40 | OCR similarity for the Auto Launch center banner |
| `AutolaunchGoneHits` | 2 | Consecutive OCR misses after seeing the banner = ADC done |
| `AutolaunchBannerGrace` | 20.0 | If banner never seen, fall back to journal after this many seconds |
| `AutolaunchMinDelay` | 0.0 | Optional minimum seconds before boost (banner OCR is primary) |
| `AutolaunchClearExtraDelay` | 3.0 | Extra settle time after clear before throttle/boost |
| `SupercruiseEngageTimeout` | 90.0 | Max seconds for MassLocked / FSD-jump boost loops in `sc_engage` |
| `TradeMarketSource` | ardent | `ardent` or `spansh` market backend (Trade Loops / Shopping / PP fillers) |
| `TradeJumpRange` | 0 | Trade hop LY; 0 = use Loadout `MaxJumpRange` |
| `TradeLoopDefaultJumpRange` | 30.0 | Fallback hop LY if Loadout range unknown |
| `TradeLoopRouteMode` | roundtrip | `roundtrip` or `multihop` Trade Loops planner |
| `TradeLoopMaxHops` | 3 | Multi-hop chain length (2–5 buy→sell legs) |
| `TradeLoopMinProfitPerTon` | 1000 | Min profit/ton to list a loop/leg |
| `TradeLoopMaxArrivalLs` | 0 | Max sell-station distance-to-arrival (LS); 0 = no limit |
| `TradeLoopResultLimit` | 15 | Max trade loops shown |
| `TradeLoopCommodityQueries` | 10 | Local buyables to query on Spansh sell search |
| `TradeLoopParallelQueries` | 6 | Concurrent Spansh commodity searches |
| `TradeLoopEnrichTradeRoute` | false | Also run slow Spansh `/trade/route` enrich |
| `TradeLoopEnableReturnLeg` | true | Discover B→A return loads; rank by combined profit |
| `TradeLoopReturnExportsPerDest` | 3 | Dest export commodities probed for return |
| `TradeLoopReturnDestLimit` | 12 | Max destinations searched for return loads |
| `TradeLoopAllowPlanetary` | false | Include planetary markets in Spansh search |
| `TradeLoopAllowAsteroidBase` | false | Include asteroid bases (often hidden in Nav filters) |

See [TradeLoops.md](TradeLoops.md) for the Trade Loops tab.
| `target_align_outer_lim` | 1.0 | Outer SC target align tolerance (deg) |
| `target_align_inner_lim` | 0.5 | Inner SC target align tolerance (deg) |
| `AlignCommandGain` | 0.55 | Fraction of measured error commanded per fine-align step |
| `AlignMaxPulseDeg` | 3.5 | Max degrees commanded per fine-align pulse (remeasure between) |
| `AlignMaxIters` | 24 | Stop fine-align loop after this many steps (breaks thrash) |
| `AlignOscillateFlips` | 3 | Sign flips before gain cut / settle / single-axis mode |
| `AlignSelfCalibrate` | false | On overshoot, write RPY curve points (can contaminate rates) |

Also see [Calibration.md](Calibration.md) for the debug overlay / failure-dump workflow.
