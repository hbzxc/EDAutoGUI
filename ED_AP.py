from __future__ import annotations

import math
import threading
import traceback
from math import atan, degrees, tan, radians
import random
from string import Formatter
import time
from time import perf_counter
from tkinter import messagebox
from typing import TypedDict

import cv2

from EDAPColonizeEditor import read_json_file, write_json_file
from EDFSS import EDFSS
from EDPlayerSettings import EDPlayerSettings
from MachineLearning import MachLearn, ModelType
from simple_localization import LocalizationManager

from EDAP_EDMesg_Server import EDMesgServer
from EDGalaxyMap import EDGalaxyMap
from EDGraphicsSettings import EDGraphicsSettings
from EDShipControl import EDShipControl, CompassTargetOffset
from EDStationServicesInShip import EDStationServicesInShip
from EDSystemMap import EDSystemMap
from EDlogger import logging
import Image_Templates
import Screen
import Screen_Regions
from EDWayPoint import *
from EDJournal import *
from EDKeys import *
from EDafk_combat import AFK_Combat
from EDInternalStatusPanel import EDInternalStatusPanel
from NavRouteParser import NavRouteParser
from OCR import OCR
from EDNavigationPanel import EDNavigationPanel
from Overlay import *
from Screen import crop_image_by_pct
from Screen_Regions import Quad
from StatusParser import StatusParser
from Voice import *
from Robigo import *
from TCE_Integration import TceIntegration
from EDAP_data import (
    ship_rpy_sc_50,
    ship_rpy_sc_100,
    GuiFocusNoFocus,
    Flags2SupercruiseAssistActive,
)

"""
File:EDAP.py    EDAutopilot

Description:

Note:
Ideas taken from: https://github.com/skai2/EDAutopilot

Author: sumzer0@yahoo.com
"""


# Exception class used to unroll the call tree to to stop execution
class EDAP_Interrupt(Exception):
    pass


class ScTargetAlignReturn(Enum):
    Lost = 1
    Found = 2
    Disengage = 3
    Failed = 4  # Could not center (max iters / focus) — do not treat as Found


class FSDAssistReturn(Enum):
    Failed = 0  # Failed to reach system
    Partial = 1  # Reached final system, but there is a local destination
    Complete = 2  # Reached final system and there is no local destination


class TargetOffset(TypedDict):
    """
    Dictionary containing target information.
    """
    roll: float
    pit: float
    yaw: float
    occ: bool
    conf: float


class CompassOffset(TypedDict):
    """
    Dictionary containing navigation (compass) information.
    """
    x: float
    y: float
    z: float
    roll: float
    pit: float
    yaw: float
    conf: float  # Confidence of the selected navpoint (ahead or behind)


class EDAutopilot:

    # Trip telemetry counter keys for CV nav reliability debugging
    TRIP_TELEMETRY_KEYS = (
        'compass_miss', 'glare_rolls', 'align_fail', 'target_lost', 'occluded',
        'fusion_prefer_nav', 'disengage_hits', 'sun_failsafe', 'dock_ocr_fail',
    )

    def __init__(self, cb, do_thread=True):
        self.config = {}
        self.ship_configs = {
            "Ship_Configs": {},  # Dictionary of ship types with additional settings
        }
        self._sc_sco_active_loop_thread = None
        self._sc_sco_active_loop_enable = False
        self.sc_sco_is_active = 0
        self._sc_sco_active_on_ls = 0
        # Continuous interdiction watch (Status BeingInterdicted + journal Interdicted)
        self._interdiction_monitor_thread = None
        self._interdiction_monitor_enable = False
        self._interdiction_lock = threading.Lock()
        self._interdiction_handling = False
        self._interdiction_needs_resume = False  # main loops should re-align after BG escape
        # Only trust journal Interdicted after Status BeingInterdicted was seen this session
        self._interdiction_pull_seen = False
        self._interdiction_abort = False  # set when assist stops; escape loops exit early
        self._single_waypoint_station = None
        self._single_waypoint_system = None
        self._prev_star_system = None
        self.honk_thread = None
        self.speed_demand = None  # 'Speed0', 'Speed50', 'Speed100', 'SCSpeed0', 'SCSpeed50' or 'SCSpeed100'
        self._tce_integration = None
        self._ocr = None
        self._ocr_lock = threading.Lock()
        self._ocr_warmup_started = False
        self._fss_screen = None
        self._mach_learn = None
        self._sc_disengage_active = False  # Is SC Disengage active
        self._disengage_ocr_hits = 0  # Consecutive OCR matches before latching disengage
        self._disengage_ocr_last_hit_time = 0.0
        self.trip_telemetry = {k: 0 for k in self.TRIP_TELEMETRY_KEYS}
        self.ship_tst_roll_enabled = False
        self.ship_tst_pitch_enabled = False
        self.ship_tst_yaw_enabled = False

        # Load AP.json config
        self.load_config()

        # Load selected language
        self.locale = LocalizationManager('locales', self.config['Language'])

        # config the voice interface
        self.vce = Voice()
        self.vce.v_enabled = self.config['VoiceEnable']
        self.vce.set_voice_id(self.config['VoiceID'])
        self.vce.say("Welcome to Autopilot")

        # set log level based on config input, defaulting to warning
        logger.setLevel(logging.WARNING)
        if self.config['LogINFO']:
            logger.setLevel(logging.INFO)
        if self.config['LogDEBUG']:
            logger.setLevel(logging.DEBUG)

        # initialize all to false
        self.fsd_assist_enabled = False
        self.sc_assist_enabled = False
        self.afk_combat_assist_enabled = False
        self.waypoint_assist_enabled = False
        self.trade_loop_assist_enabled = False
        self.powerplay_reinforce_assist_enabled = False
        self.robigo_assist_enabled = False
        self.dss_assist_enabled = False
        self.single_waypoint_enabled = False
        self.dock_assist_enabled = False
        self.buy_commodities_assist_enabled = False
        self._buy_test_commodity = ''
        self._buy_test_qty = 1
        self.sell_commodities_assist_enabled = False
        self._sell_test_commodity = ''
        self._sell_test_qty = 1

        # Create instance of each of the needed Classes
        self.scr = Screen.Screen(cb)
        self.scr.scaleX = self.config['ScreenScale']
        self.scr.scaleY = self.config['ScreenScale']

        self.gfx_settings = EDGraphicsSettings()
        # Aspect ratio greater than 1920/1080 (1.7777) seems to be the magic cutoff. At > 1920/1080 (1.7777), the FOV
        # appears to be the top of the screen. Looks like FDev made the FOV for 1920x1080 resolution height.
        if self.scr.aspect_ratio >= 1.7777:
            self.ver_fov = round(float(self.gfx_settings.fov), 4)
            logger.debug(f'Vertical FOV: {self.ver_fov} deg (-{self.ver_fov / 2} to {self.ver_fov / 2} deg).')
            self.hor_fov = round(self.ver_fov * self.scr.aspect_ratio, 4)
            logger.debug(f'Horizontal FOV: {self.hor_fov} deg (-{self.hor_fov / 2} to {self.hor_fov / 2} deg).')
        else:
            self.ver_fov = round(float(self.gfx_settings.fov) * (1.7777 / self.scr.aspect_ratio), 4)
            logger.debug(f'Vertical FOV: {self.ver_fov} deg (-{self.ver_fov / 2} to {self.ver_fov / 2}).')
            self.hor_fov = round(self.ver_fov * self.scr.aspect_ratio, 4)
            logger.debug(f'Horizontal FOV: {self.hor_fov} deg (-{self.hor_fov / 2} to {self.hor_fov / 2}).')

        self.player_settings = EDPlayerSettings(cb)

        self.templ = Image_Templates.Image_Templates(self.scr.scaleX, self.scr.scaleY)
        self.scrReg = Screen_Regions.Screen_Regions(self.scr, self.templ)
        self.jn = EDJournal(cb)
        self.keys = EDKeys(cb)
        self.afk_combat = AFK_Combat(self, self.keys, self.jn, self.vce)
        self.waypoint = EDWayPoint(self, cb, self.jn.ship_state()['odyssey'])
        self.robigo = Robigo(self)
        self.status = StatusParser()
        self.nav_route = NavRouteParser()
        self.ship_control = EDShipControl(self, self.scr, self.keys, cb)
        self.internal_panel = EDInternalStatusPanel(self, self.scr, self.keys, cb)
        self.galaxy_map = EDGalaxyMap(self, self.scr, self.keys, cb, self.jn.ship_state()['odyssey'])
        self.system_map = EDSystemMap(self, self.scr, self.keys, cb, self.jn.ship_state()['odyssey'])
        self.stn_svcs_in_ship = EDStationServicesInShip(self, self.scr, self.keys, cb)
        self.nav_panel = EDNavigationPanel(self, self.scr, self.keys, cb)

        self.mesg_server = EDMesgServer(self, cb)
        self.mesg_server.actions_port = self.config['EDMesgActionsPort']
        self.mesg_server.events_port = self.config['EDMesgEventsPort']
        if self.config['EnableEDMesg']:
            self.mesg_server.start_server()

        # Set defaults for data read from ships config
        self.yawrate = 8.0
        self.rollrate = 80.0
        self.pitchrate = 33.0
        self.sunpitchuptime = 0.0

        self.ap_ckb = cb

        self.load_ship_configs()

        self.jump_cnt = 0
        self._eta = 0
        self._str_eta = ''
        self.total_dist_jumped = 0
        self.total_jumps = 0
        self.refuel_cnt = 0
        self.current_ship_type = None
        self.current_ship_cfg = None
        self.gui_loaded = False
        # self._nav_cor_x = 0.0  # Nav Point correction to pitch
        # self._nav_cor_y = 0.0  # Nav Point correction to yaw
        self.target_align_outer_lim = 1.0  # In deg. Anything outside of this range will cause alignment.
        self.target_align_inner_lim = 0.5  # In deg. Will stop alignment when in this range.
        self.align_command_gain = float(self.config.get('AlignCommandGain', 0.55))
        self.align_self_calibrate = bool(self.config.get('AlignSelfCalibrate', False))
        self._fusion_prefer_tar = True  # sticky compass/target fusion preference
        self.debug_show_compass_overlay = False
        self.debug_show_target_overlay = False

        # Overlay vars
        self.ap_state = "Idle"
        self.fss_detected = "nothing found"
        self._overlay_last_snapshot = None  # skip paint when status text unchanged

        # Initialize the Overlay class
        self.overlay = Overlay("", elite=1)
        self.overlay.overlay_setfont(self.config['OverlayTextFont'], self.config['OverlayTextFontSize'])
        self.overlay.overlay_set_pos(self.config['OverlayTextXOffset'], self.config['OverlayTextYOffset'])
        # must be called after we initialized the objects above
        self.update_overlay()

        self.debug_overlay = False
        self.debug_ocr = False
        self.debug_images = False
        self.auto_tune_rpy = False
        self.debug_image_folder = './debug-output/images'
        if not os.path.exists(self.debug_image_folder):
            os.makedirs(self.debug_image_folder)

        # debug window
        self.cv_view = False
        self.cv_view_x = 10
        self.cv_view_y = 10

        # Load waypoints
        # TODO - Enable this at some point to auto load the previous waypoints on startup
        # self.ap_ckb('load_waypoints', self.config['WaypointFilepath'])

        # start the engine thread
        self.terminate = False  # terminate used by the thread to exit its loop
        if do_thread:
            self.ap_thread = kthread.KThread(target=self.engine_loop, name="EDAutopilot")
            self.ap_thread.start()

        # Start thread to delete old log files.
        del_log_files_thread = threading.Thread(target=delete_old_log_files, daemon=True)
        del_log_files_thread.start()

        # Process config[] settings to update classes as necessary
        self.process_config_settings()

    @property
    def tce_integration(self) -> TceIntegration:
        """ Load TCE Integration class when needed. """
        if not self._tce_integration:
            self._tce_integration = TceIntegration(self, self.ap_ckb)
        return self._tce_integration

    @property
    def mach_learn(self) -> MachLearn:
        """ Load Machine Learning class when needed. """
        if not self._mach_learn:
            self._mach_learn = MachLearn(self, self.ap_ckb)
        return self._mach_learn

    @property
    def ocr(self) -> OCR:
        """ Load OCR class when needed (thread-safe with background warmup). """
        if self._ocr is not None:
            return self._ocr
        with self._ocr_lock:
            if self._ocr is None:
                self._ocr = OCR(self, self.scr)
            return self._ocr

    def warmup_ocr_async(self, on_done=None) -> None:
        """Preload PaddleOCR on a daemon thread so the first assist is not stalled.

        @param on_done: Optional callback(msg: str) invoked when warmup finishes
            (success or failure). Caller should marshal to the UI thread if needed.
        """
        if self._ocr is not None or self._ocr_warmup_started:
            return
        self._ocr_warmup_started = True

        def _worker():
            try:
                t0 = perf_counter()
                logger.info('OCR warmup: loading PaddleOCR in background…')
                _ = self.ocr  # constructs OCR + imports/loads paddle models
                elapsed = perf_counter() - t0
                msg = f'OCR ready ({elapsed:.1f}s)'
                logger.info(f'OCR warmup: {msg}')
                if on_done:
                    on_done(msg)
            except Exception as e:
                logger.error(f'OCR warmup failed: {e}')
                self._ocr_warmup_started = False
                if on_done:
                    on_done(f'OCR warmup failed: {e}')

        threading.Thread(target=_worker, name='EDAP-OCR-Warmup', daemon=True).start()

    @property
    def fss_screen(self) -> EDFSS:
        """ Load FSS class when needed. """
        if not self._fss_screen:
            self._fss_screen = EDFSS(self, self.ap_ckb)
        return self._fss_screen

    def update_config(self):
        # Get values from classes
        if self.keys:
            self.config['ActivateEliteEachKey'] = self.keys.activate_window
            self.config['Key_ModDelay'] = self.keys.key_mod_delay
            self.config['Key_DefHoldTime'] = self.keys.key_def_hold_time
            self.config['Key_RepeatDelay'] = self.keys.key_repeat_delay

        if self.waypoint:
            self.config['WaypointFilepath'] = self.waypoint.filename

        # Delete old settings
        self.config.pop('target_align_inertia_pitch_factor', None)
        self.config.pop('target_align_inertia_yaw_factor', None)

        write_json_file(self.config, filepath='./configs/AP.json')

    def load_config(self):
        """ Load AP.Json Config File. """
        # NOTE!!! When adding a new config value below, add the same after read_config() to set
        # a default value or an error will occur reading the new value!
        self.config = {
            "DSSButton": "Primary",  # if anything other than "Primary", it will use the Secondary Fire button for DSS
            "JumpTries": 3,  #
            "NavAlignTries": 3,  #
            "RefuelThreshold": 65,  # if fuel level get below this level, it will attempt refuel
            "FuelThreasholdAbortAP": 10,  # level at which AP will terminate, because we are not scooping well
            "WaitForAutoDockTimer": 240,  # After docking granted, wait this amount of time for us to get docked with autodocking
            "SunBrightThreshold": 125,  # The low level for brightness detection, range 0-255, want to mask out darker items
            "FuelScoopTimeOut": 35,  # number of second to wait for full tank, might mean we are not scooping well or got a small scooper
            "DockingRetries": 30,  # number of time to attempt docking
            "HotKey_StartFSD": "home",  # if going to use other keys, need to look at the python keyboard package
            "HotKey_StartSC": "ins",  # to determine other keynames, make sure these keys are not used in ED bindings
            "HotKey_StartRobigo": "pgup",  #
            "HotKey_StopAllAssists": "end",
            "Robigo_Single_Loop": False,  # True means only 1 loop will executed and then terminate the Robigo, will not perform mission processing
            "EnableRandomness": False,  # add some additional random sleep times to avoid AP detection (0-3sec at specific locations)
            "ActivateEliteEachKey": False,  # Activate Elite window before each key or group of keys
            "OverlayTextEnable": True,  # Draw AP mode/status over the ED client window
            "OverlayTextYOffset": 400,  # offset down the screen to start place overlay text
            "OverlayTextXOffset": 50,  # offset left the screen to start place overlay text
            "OverlayTextFont": "Eurostyle",
            "OverlayTextFontSize": 14,
            "OverlayGraphicEnable": False,  # not implemented yet
            "DiscordWebhook": False,  # discord not implemented yet
            "DiscordWebhookURL": "",
            "DiscordUserID": "",
            "VoiceEnable": False,
            "VoiceID": 1,  # my Windows only have 3 defined (0-2)
            "ElwScannerEnable": False,
            "LogDEBUG": True,  # enable for debug messages
            "LogINFO": True,
            "Enable_CV_View": 0,  # Should CV View be enabled by default
            "ShipConfigFile": None,  # Ship config to load on start - deprecated
            "TargetScale": 1.0,  # Scaling of the target when a system is selected
            "ScreenScale": 1.0,  # Scaling of the target when a system is selected
            "TCEDestinationFilepath": "C:\\TCE\\DUMP\\Destination.json",  # Destination file for TCE
            "TCEInstallationPath": "C:\\TCE",
            "AutomaticLogout": False,  # Logout when we are done with the mission
            "FCDepartureTime": 5.0,  # Extra time to fly away from a Fleet Carrier
            "FCDepartureAngle": 90.0,  # Angle to pitch up when leaving a Fleet Carrier
            "OCDepartureAngle": 90.0,  # Angle to pitch up when leaving an Orbital Construction Site
            "Language": 'en',  # Language (matching ./locales/xx.json file)
            "OCRLanguage": 'en',  # Language for OCR detection (see OCR language doc in \docs)
            "OCRMobile": False,  # Use the mobile (light) version which is smaller and faster, but less accurate.
            "EnableEDMesg": False,
            "EDMesgActionsPort": 15570,
            "EDMesgEventsPort": 15571,
            "DebugOverlay": False,
            "AFKCombat_AttackAtWill": False,
            "HotkeysEnable": False,  # Enable hotkeys
            "WaypointFilepath": "",  # The previous waypoint file path
            "DebugOCR": False,  # For debug, write all OCR data to output folder
            "DebugImages": False,  # For debug, write debug images to output folder
            "Key_ModDelay": 0.01,  # Delay for key modifiers to ensure modifier is detected before/after the key
            "Key_DefHoldTime": 0.2,  # Default hold time for a key press
            "Key_RepeatDelay": 0.1,  # Delay between key press repeats
            "DisengageUseMatch": False,  # For 'Disengage' use old image match instead of OCR
            "target_align_outer_lim": 1.0,  # For test
            "target_align_inner_lim": 0.5,  # For test
            "AlignCommandGain": 0.55,  # Fraction of error to command per align step (damps overshoot)
            "AlignMaxPulseDeg": 3.5,  # Cap commanded deg per fine-align step (remeasure between)
            "AlignMaxIters": 24,  # Abort fine-align oscillation after this many steps
            "AlignOscillateFlips": 3,  # Sign flips before gain cut / settle
            "AlignSelfCalibrate": False,  # On overshoot: update RPY curves (can contaminate rates)
            "Debug_ShowCompassOverlay": False,  # For test
            "Debug_ShowTargetOverlay": False,  # For test
            "GalMap_SystemSelectDelay": 0.5,  # Delay selecting the system when in galaxy map
            "PlanetDepartureSCOTime": 5.0,  # SCO boost time when leaving planet in secs
            "FleetCarrierMonitorCAPIDataPath": "",  # EDMC Fleet Carrier Monitor plugin data export path
            "AutoTuneRPYRates": False,  # Enable auto-tune for RPY rates.
            # CV nav reliability knobs
            "ml_min_conf_compass": 0.50,
            "ml_min_conf_navpoint": 0.50,
            "ml_min_conf_target": 0.50,
            "ml_min_conf_target_occluded": 0.50,
            "fusion_disagree_deg": 2.0,
            "disengage_ocr_sim": 0.35,
            "disengage_ocr_hits_required": 2,
            "occluded_fly_time": 15.0,
            "lost_coast_time": 10.0,
            "sun_dead_ahead_pct": 5.0,
            "UndockWaitTimeout": 120.0,
            # After undock: wait for Advanced Docking Computer to clear the station
            # (landing gear up) before throttle/boost. Prevents boosting in the mailslot.
            "AutolaunchClearTimeout": 90.0,
            "AutolaunchMassLockedTimeout": 120.0,  # Extra wait if still MassLocked after clear timeout
            "AutolaunchMassLockedClearHold": 1.5,  # Seconds MassLocked must stay off before clear
            "AutolaunchMinDelay": 0.0,  # Optional floor before boost (banner OCR is primary)
            "AutolaunchClearExtraDelay": 3.0,
            "AutolaunchOcrSim": 0.40,  # Similarity for "AUTO LAUNCH IN PROGRESS" OCR
            "AutolaunchGoneHits": 2,  # Consecutive OCR misses after seeing banner = ADC done
            "AutolaunchBannerGrace": 20.0,  # Seconds before fallback if banner never seen
            "SupercruiseEngageTimeout": 90.0,  # Bound MassLocked/FSD-jump boost loops
            # Trade loop / shopping market data (Spansh or Ardent)
            "TradeMarketSource": "ardent",  # ardent | spansh — Trade Loops, Shopping, Powerplay fillers
            "TradeJumpRange": 0.0,  # 0 = use Loadout MaxJumpRange
            "TradeLoopDefaultJumpRange": 30.0,  # fallback if Loadout range unknown
            "TradeLoopRouteMode": "roundtrip",  # roundtrip | multihop
            "TradeLoopMaxHops": 3,  # Multi-hop chain length (2–5 buy→sell legs)
            "TradeLoopMaxJumps": 1,  # Max FSD jumps per buy→sell leg (1–5)
            "TradeLoopMaxArrivalLs": 0.0,  # Max sell-station distance-to-arrival in LS (0 = no limit)
            "TradeLoopMinProfitPerTon": 1000,
            "TradeLoopResultLimit": 15,
            "TradeLoopCommodityQueries": 10,  # How many local buyables to query on sell search
            "TradeLoopParallelQueries": 6,  # Concurrent commodity sell/buy requests
            "TradeLoopEnrichTradeRoute": False,  # Spansh-only slow /trade/route job; off by default
            "TradeLoopEnableReturnLeg": True,  # Discover buy-at-B / sell-at-A and rank by combined profit
            "TradeLoopReturnExportsPerDest": 3,  # Max dest export commodities to probe for return
            "TradeLoopReturnDestLimit": 12,  # Max unique destinations to search for return loads
            "TradeLoopAllowPlanetary": False,
            "TradeLoopAllowAsteroidBase": False,  # Often hidden by Nav filters; OCR can't target them
            "TradeLoopAllowPlayerOwned": False,
            "NavPanelMaxScrollRows": 100,  # legacy
            "NavPanelMaxScrollPages": 12,  # Full-panel OCR pages while searching
            "NavPanelPageStep": 6,  # Discrete UI_Down taps between page OCRs (commodities-style)
            "NavPanelScrollTopHold": 1.2,  # Timed Up hold to reach list top
            "NavPanelKeyHold": 0.04,  # UI_Up/Down tap duration while seeking
            "NavPanelDeltaSettle": 0.1,  # Pause after a row delta for HUD to update
            "NavPanelFineSelectSteps": 18,  # Row steps after name is visible
            "TradeLoopAllowPermit": True,
            # Powerplay reinforcement (Spansh discovery + Power Contact)
            "PowerplayPower": "",  # Override pledged Power if journal missing
            "PowerplayDefaultJumpRange": 30.0,
            "PowerplayMaxJumps": 3,
            "PowerplayMaxArrivalLs": 0.0,
            "PowerplayResultLimit": 20,
            "PowerplayAllowPlanetary": False,
            "PowerplayPickupSystemLimit": 12,
            "PowerplayDeliverSystemLimit": 20,
            "PowerplayFillTradeSpace": True,
            # Shopping list → buy stations (same TradeMarketSource as Trade Loops)
            "ShoppingMaxJumps": 5,
            "ShoppingDefaultJumpRange": 30.0,
            "ShoppingMaxArrivalLs": 0.0,
            "ShoppingRequireLargePad": False,
            "ShoppingAllowPlanetary": False,
            "ShoppingAllowPlayerOwned": False,
            "ShoppingAllowAsteroidBase": False,
            "ShoppingParallelQueries": 6,
            "ShoppingOffersPerItem": 25,
            "ShoppingMaxStops": 8,
        }
        # NOTE!!! When adding a new config value above, add the same after read_config() to set
        # a default value or an error will occur reading the new value!

        cnf = read_json_file(filepath='./configs/AP.json')
        # if we read it then point to it, otherwise use the default table above
        if cnf is not None:
            # NOTE!!! Add default values for new entries below!
            defaults = self.config
            for key, val in defaults.items():
                if key not in cnf:
                    cnf[key] = val
            # Accept corrected spelling; keep legacy key as source of truth for writers
            if 'FuelThresholdAbortAP' in cnf and 'FuelThreasholdAbortAP' not in cnf:
                cnf['FuelThreasholdAbortAP'] = cnf['FuelThresholdAbortAP']
            elif 'FuelThresholdAbortAP' in cnf:
                # Prefer explicit corrected value when both present
                cnf['FuelThreasholdAbortAP'] = cnf['FuelThresholdAbortAP']
            self.config = cnf
            logger.debug("read AP json:" + str(cnf))
        else:
            write_json_file(self.config, filepath='./configs/AP.json')

    def load_ship_configs(self):
        """
        Load all the ship configs from the ship_configs.json file.
        @return: N/A
        """
        shp_cnf = read_json_file(filepath='./configs/ship_configs.json')

        # if we read
        # it then point to it, otherwise use the default table above
        if shp_cnf is not None:
            # Add default values for new entries
            if 'Ship_Configs' not in shp_cnf:
                shp_cnf['Ship_Configs'] = dict()
            self.ship_configs = shp_cnf
            logger.debug("read Ships Config json:" + str(shp_cnf))
        else:
            write_json_file(self.ship_configs, filepath='./configs/ship_configs.json')

        # Load ship configuration with proper hierarchy
        if self.jn:
            ship = self.jn.ship_state()['type']
            if ship:
                self.load_ship_configuration(ship)

    def update_ship_configs(self):
        """ Update the user's ship configuration file."""
        # Check if a ship and not a suit (on foot)
        if self.current_ship_type in ship_size_map:
            # Ensure ship entry exists in config
            if self.current_ship_type not in self.ship_configs['Ship_Configs']:
                self.ship_configs['Ship_Configs'][self.current_ship_type] = {}
                logger.debug(f"Created new ship config entry for: {self.current_ship_type}")

            self.current_ship_cfg = self.ship_configs['Ship_Configs'][self.current_ship_type]

            self.current_ship_cfg['PitchRate'] = self.pitchrate
            self.current_ship_cfg['RollRate'] = self.rollrate
            self.current_ship_cfg['YawRate'] = self.yawrate
            self.current_ship_cfg['SunPitchUp+Time'] = self.sunpitchuptime

            write_json_file(self.ship_configs, filepath='./configs/ship_configs.json')
            logger.debug(f"Saved ship config for: {self.current_ship_type}")

    def load_ship_configuration(self, ship_type):
        """ Load ship configuration with the following priority:
            1. User's ship values from ship_configs.json file
            2. Default ship values from default_ships_cfg_sc_50.json file
            3. Hardcoded default values
        """
        self.ap_ckb('log', f"Loading ship configuration for your {ship_type}")

        # Step 1: Use hardcoded defaults
        self.rollrate = 80.0
        self.pitchrate = 33.0
        self.yawrate = 8.0
        self.sunpitchuptime = 0.0
        logger.info(f"Loaded hardcoded default configuration for {ship_type}")

        # Step 2: Try to load defaults from ship file
        if ship_type in ship_rpy_sc_50:
            ship_defaults = ship_rpy_sc_50[ship_type]
            # Use default configuration - this means it's been modified and saved to ship_configs.json
            self.rollrate = ship_defaults.get('RollRate', 80.0)
            self.pitchrate = ship_defaults.get('PitchRate', 33.0)
            self.yawrate = ship_defaults.get('YawRate', 8.0)
            self.sunpitchuptime = ship_defaults.get('SunPitchUp+Time', 0.0)
            logger.info(f"Loaded default configuration for {ship_type} from default ship cfg file")

        # Add empty entry to ship_configs for future customization
        if ship_type not in self.ship_configs['Ship_Configs']:
            self.ship_configs['Ship_Configs'][ship_type] = dict()

        # Step 3: Check if we have custom config in ship_configs.json (skip if forcing defaults)
        current_ship_cfg = self.ship_configs['Ship_Configs'][ship_type]
        # Check if the custom config has actual values (not just empty dict)
        if any(key in current_ship_cfg for key in ['RollRate', 'PitchRate', 'YawRate', 'SunPitchUp+Time']):
            # Field-by-field merge — missing keys keep per-ship defaults, not generic 80/33/8
            self.rollrate = current_ship_cfg.get('RollRate', self.rollrate)
            self.pitchrate = current_ship_cfg.get('PitchRate', self.pitchrate)
            self.yawrate = current_ship_cfg.get('YawRate', self.yawrate)
            self.sunpitchuptime = current_ship_cfg.get('SunPitchUp+Time', self.sunpitchuptime)
            logger.info(f"Loaded your custom configuration for {ship_type} from ship_configs.json")

        # Per-throttle seed rates: SCSpeed100 uses marx 100% table when available
        sc100 = ship_rpy_sc_100.get(ship_type) if isinstance(ship_rpy_sc_100, dict) else None

        for spd_dmd in ['Speed0', 'Speed50', 'Speed100', 'SCSpeed0', 'SCSpeed50', 'SCSpeed100']:
            # Check RPY Calibration
            if spd_dmd not in current_ship_cfg:
                self.ap_ckb('log', "WARNING: Perform Roll/Pitch/Yaw Calibration on this ship.")
                current_ship_cfg[spd_dmd] = dict()

            spd_dmd_dict = current_ship_cfg[spd_dmd]
            # Prefer throttle-appropriate published defaults for multi-ship baselines
            if spd_dmd == 'SCSpeed100' and sc100:
                seed_roll = float(sc100.get('RollRate', self.rollrate))
                seed_pit = float(sc100.get('PitchRate', self.pitchrate))
                seed_yaw = float(sc100.get('YawRate', self.yawrate))
            else:
                seed_roll = float(self.rollrate)
                seed_pit = float(self.pitchrate)
                seed_yaw = float(self.yawrate)

            if 'RollRate' not in spd_dmd_dict:
                self.ap_ckb('log', "WARNING: Perform Roll Calibration on this ship.")
                # Default roll rates at 5, 45 and 90 deg
                spd_dmd_dict['RollRate'] = {"5.0": seed_roll / 2,
                                            "45.0": seed_roll,
                                            "60.0": seed_roll}
            if 'PitchRate' not in spd_dmd_dict:
                self.ap_ckb('log', "WARNING: Perform Pitch Calibration on this ship.")
                # Default pitch rates at 0.5, 30 and 90 deg
                spd_dmd_dict['PitchRate'] = {"0.5": seed_pit / 2,
                                             "30.0": seed_pit,
                                             "60.0": seed_pit}
            if 'YawRate' not in spd_dmd_dict:
                self.ap_ckb('log', "WARNING: Perform Yaw Calibration on this ship.")
                # Default yaw rates at 0.5, 30 and 90 deg
                spd_dmd_dict['YawRate'] = {"0.5": seed_yaw / 2,
                                           "30.0": seed_yaw,
                                           "60.0": seed_yaw}

    def _current_ap_mode(self) -> str:
        """Human-readable name of the assist currently enabled, or Offline."""
        if self.fsd_assist_enabled:
            return "FSD Route Assist"
        if self.robigo_assist_enabled:
            return "Robigo Assist"
        if self.sc_assist_enabled:
            return "SC Assist"
        if self.waypoint_assist_enabled:
            return "Waypoint Assist"
        if self.trade_loop_assist_enabled:
            return "Trade Loop Assist"
        if self.powerplay_reinforce_assist_enabled:
            return "Powerplay Reinforce Assist"
        if self.single_waypoint_enabled:
            return "Single Waypoint Assist"
        if self.afk_combat_assist_enabled:
            return "AFK Combat Assist"
        if self.dss_assist_enabled:
            return "DSS Assist"
        if self.dock_assist_enabled:
            return "Dock Assist"
        if self.buy_commodities_assist_enabled:
            return "Buy Commodities Test"
        if self.sell_commodities_assist_enabled:
            return "Sell Commodities Test"
        return "Offline"

    def update_overlay(self):
        """ Draw the overlay data on the ED Window """
        if not self.config.get('OverlayTextEnable'):
            return

        ap_mode = self._current_ap_mode()
        ap_status = self.ap_state
        if getattr(self, '_interdiction_handling', False):
            ap_status = "Escaping interdiction"

        ship_state = self.jn.ship_state()['status']
        if ship_state is None:
            ship_state = '<init>'

        sclass = self.jn.ship_state()['star_class']
        if sclass is None:
            sclass = "<init>"

        location = self.jn.ship_state()['location']
        if location is None:
            location = "<init>"

        elw_line = None
        if self.config.get("ElwScannerEnable"):
            elw_line = self.fss_detected

        snapshot = (
            ap_mode,
            ap_status,
            ship_state,
            location,
            sclass,
            self.jump_cnt,
            self.total_jumps,
            self._str_eta,
            elw_line,
        )
        if snapshot == getattr(self, '_overlay_last_snapshot', None):
            return
        self._overlay_last_snapshot = snapshot

        # Bright amber so mode/status stay readable on dark ED HUD
        color = (255, 180, 40)
        self.overlay.overlay_text('1', "AP MODE: "+ap_mode, 1, 1, color, -1)
        self.overlay.overlay_text('2', "AP STATUS: "+ap_status, 2, 1, color, -1)
        self.overlay.overlay_text('3', "SHIP STATUS: "+ship_state, 3, 1, color, -1)
        self.overlay.overlay_text('4', "CURRENT SYSTEM: "+location+", "+sclass, 4, 1, color, -1)
        self.overlay.overlay_text('5', "JUMPS: {} of {}".format(self.jump_cnt, self.total_jumps), 5, 1, color, -1)
        self.overlay.overlay_text('6', "ETA (to System): "+self._str_eta, 6, 1, color, -1)
        if elw_line is not None:
            self.overlay.overlay_text('7', "ELW SCANNER: "+elw_line, 7, 1, color, -1)
        self.overlay.overlay_paint()

    def update_ap_status(self, txt):
        self.ap_state = txt
        self.update_overlay()
        self.ap_ckb('statusline', txt)

    def process_config_settings(self):
        """ Update subclasses as necessary with config setting changes. """
        if self.keys:
            self.keys.activate_window = self.config['ActivateEliteEachKey']
            self.keys.key_mod_delay = self.config['Key_ModDelay']
            self.keys.key_def_hold_time = self.config['Key_DefHoldTime']
            self.keys.key_repeat_delay = self.config['Key_RepeatDelay']

        if self.galaxy_map:
            self.galaxy_map.SystemSelectDelay = self.config['GalMap_SystemSelectDelay']

        self.target_align_outer_lim = self.config['target_align_outer_lim']
        self.target_align_inner_lim = self.config['target_align_inner_lim']
        self.align_command_gain = float(self.config.get('AlignCommandGain', 0.55))
        self.align_self_calibrate = bool(self.config.get('AlignSelfCalibrate', False))

        self.cv_view = self.config['Enable_CV_View']
        self.debug_show_compass_overlay = self.config['Debug_ShowCompassOverlay']
        self.debug_show_target_overlay = self.config['Debug_ShowTargetOverlay']
        self.debug_overlay = self.config['DebugOverlay']
        self.debug_ocr = self.config['DebugOCR']
        self.debug_images = self.config['DebugImages']
        self.auto_tune_rpy = self.config['AutoTuneRPYRates']

        # Apply ML confidence floors to Screen_Regions (used by overlays + enforcement)
        if hasattr(self, 'scrReg') and self.scrReg is not None:
            self.scrReg.compass_match_thresh = float(self.config.get('ml_min_conf_compass', 0.50))
            self.scrReg.navpoint_match_thresh = float(self.config.get('ml_min_conf_navpoint', 0.50))
            self.scrReg.target_thresh = float(self.config.get('ml_min_conf_target', 0.50))
            self.scrReg.target_occluded_thresh = float(self.config.get('ml_min_conf_target_occluded', 0.50))
            self.scrReg.sun_dead_ahead_pct = float(self.config.get('sun_dead_ahead_pct', 5.0))

    def reset_trip_telemetry(self):
        """Reset in-memory CV nav counters for a new jump / SC / dock attempt."""
        self.trip_telemetry = {k: 0 for k in self.TRIP_TELEMETRY_KEYS}

    def bump_telemetry(self, key: str, amount: int = 1):
        """Increment a trip telemetry counter."""
        if key in self.trip_telemetry:
            self.trip_telemetry[key] += amount

    def log_trip_telemetry(self, label: str = 'trip'):
        """Flush trip telemetry counters to the log for calibration."""
        parts = [f"{k}={self.trip_telemetry.get(k, 0)}" for k in self.TRIP_TELEMETRY_KEYS]
        msg = f"CV telemetry [{label}]: " + ", ".join(parts)
        logger.info(msg)
        self.ap_ckb('log', msg)

    def draw_match_rect(self, img, pt1, pt2, color, thick):
        """ Draws the matching rectangle within the image. """
        wid = pt2[0]-pt1[0]
        hgt = pt2[1]-pt1[1]

        if wid < 20:
            # cv2.rectangle(screen, pt, (pt[0] + compass_width, pt[1] + compass_height),  (0,0,255), 2)
            cv2.rectangle(img, (int(pt1[0]), int(pt1[1])), (int(pt2[0]), int(pt2[1])), color, thick)
        else:
            len_wid = wid/5
            len_hgt = hgt/5
            half_wid = wid/2
            half_hgt = hgt/2
            tic_len = thick-1
            # top
            cv2.line(img, (int(pt1[0]), int(pt1[1])), (int(pt1[0]+len_wid), int(pt1[1])), color, thick)
            cv2.line(img, (int(pt1[0]+(2*len_wid)), int(pt1[1])), (int(pt1[0]+(3*len_wid)), int(pt1[1])), color, 1)
            cv2.line(img, (int(pt1[0]+(4*len_wid)), int(pt1[1])), (int(pt2[0]), int(pt1[1])), color, thick)
            # top tic
            cv2.line(img, (int(pt1[0]+half_wid), int(pt1[1])), (int(pt1[0]+half_wid), int(pt1[1])-tic_len), color, thick)
            # bot
            cv2.line(img, (int(pt1[0]), int(pt2[1])), (int(pt1[0]+len_wid), int(pt2[1])), color, thick)
            cv2.line(img, (int(pt1[0]+(2*len_wid)), int(pt2[1])), (int(pt1[0]+(3*len_wid)), int(pt2[1])), color, 1)
            cv2.line(img, (int(pt1[0]+(4*len_wid)), int(pt2[1])), (int(pt2[0]), int(pt2[1])), color, thick)
            # bot tic
            cv2.line(img, (int(pt1[0]+half_wid), int(pt2[1])), (int(pt1[0]+half_wid), int(pt2[1])+tic_len), color, thick)
            # left
            cv2.line(img, (int(pt1[0]), int(pt1[1])), (int(pt1[0]), int(pt1[1]+len_hgt)), color, thick)
            cv2.line(img, (int(pt1[0]), int(pt1[1]+(2*len_hgt))), (int(pt1[0]), int(pt1[1]+(3*len_hgt))), color, 1)
            cv2.line(img, (int(pt1[0]), int(pt1[1]+(4*len_hgt))), (int(pt1[0]), int(pt2[1])), color, thick)
            # left tic
            cv2.line(img, (int(pt1[0]), int(pt1[1]+half_hgt)), (int(pt1[0]-tic_len), int(pt1[1]+half_hgt)), color, thick)
            # right
            cv2.line(img, (int(pt2[0]), int(pt1[1])), (int(pt2[0]), int(pt1[1]+len_hgt)), color, thick)
            cv2.line(img, (int(pt2[0]), int(pt1[1]+(2*len_hgt))), (int(pt2[0]), int(pt1[1]+(3*len_hgt))), color, 1)
            cv2.line(img, (int(pt2[0]), int(pt1[1]+(4*len_hgt))), (int(pt2[0]), int(pt2[1])), color, thick)
            # right tic
            cv2.line(img, (int(pt2[0]), int(pt1[1]+half_hgt)), (int(pt2[0]+tic_len), int(pt1[1]+half_hgt)), color, thick)

    def calibrate_region(self, range_low, range_high, range_step, threshold: float, reg_name: str, templ_name: str, no_overlay: bool = False):
        """ Find the best scale value in the given range of scales with the passed in threshold
        @param reg_name:
        @param range_low: Lowest scaling value (0-100%)
        @param range_high: Highest scaling value (0-100%)
        @param range_step: Scaling value step increment (0-100%) for each loop
        @param threshold: The minimum threshold to match (0.0 - 1.0)
        @param templ_name: The region name i.i 'compass' or 'target'
        @param no_overlay: Do not show overlay.
        @return:
        """
        scale = 0
        max_pick = 0
        i = range_low
        while i <= range_high:
            scale_x = float(i / 100)
            scale_y = scale_x

            # reload the templates with this scale value
            self.templ.reload_templates(scale_x, scale_y)

            # do image matching on the compass and the target
            image, (minVal, maxVal, minLoc, maxLoc), match = self.scrReg.match_template_in_region_x3(reg_name, templ_name)

            if not no_overlay:
                border = 10  # border to prevent the box from interfering with future matches
                reg_pos = self.scrReg.reg[reg_name]['rect']
                width = self.scrReg.templates.template[templ_name]['width'] + border + border
                height = self.scrReg.templates.template[templ_name]['height'] + border + border
                left = reg_pos[0] + maxLoc[0] - border
                top = reg_pos[1] + maxLoc[1] - border

                if maxVal > threshold and maxVal > max_pick:
                    # Draw box around region
                    self.overlay.overlay_rect(20, (left, top), (left + width, top + height), (0, 255, 0), 2)
                    self.overlay.overlay_floating_text(20, f'Match: {maxVal:5.4f}(%)', left, top - 25, (0, 255, 0))
                else:
                    # Draw box around region
                    self.overlay.overlay_rect(21, (left, top), (left + width, top + height), (255, 0, 0), 2)
                    self.overlay.overlay_floating_text(21, f'Match: {maxVal:5.4f}(%)', left, top - 25, (255, 0, 0))

                self.overlay.overlay_paint()

            # Check the match percentage
            if maxVal > threshold:
                if maxVal > max_pick:
                    max_pick = maxVal
                    scale = i
                    # self.ap_ckb('log', 'Cal: Found match:' + f'{max_pick:5.4f}' + "% with scale:" + f'{self.scr.scaleX:5.4f}')

            # Next range
            i = i + range_step

        return scale, max_pick

    def calibrate_target(self):
        """ Routine to find the optimal scaling values for the template images. """
        msg = 'Select OK to begin Calibration. You must be in space and have a star system targeted in center screen.'
        self.vce.say(msg)
        ans = messagebox.askokcancel('Calibration', msg)
        if not ans:
            return

        self.ap_ckb('log+vce', 'Calibration starting.')

        set_focus_elite_window()

        # Draw the target and compass regions on the screen
        key = 'target'
        targ_region = self.scrReg.reg[key]
        self.overlay.overlay_rect1('calib_target', targ_region['rect'], (0, 0, 255), 2, -1)
        self.overlay.overlay_floating_text('calib_target', key, targ_region['rect'][0], targ_region['rect'][1], (0, 0, 255), -1)
        self.overlay.overlay_paint()

        # Calibrate system target
        self.calibrate_target_worker()

        # Clean up
        self.overlay.overlay_remove_rect('calib_target')
        self.overlay.overlay_remove_floating_text('calib_target')
        self.overlay.overlay_paint()

        self.ap_ckb('log+vce', 'Calibration complete.')

    def calibrate_target_worker(self):
        """ Calibrate target and screen. """
        range_low = 50  # Minimum scale (30%)
        range_high = 200  # Maximum scale (200%)
        range_step = 1  # Scale increment to step (1%)
        scale_max = 0
        max_val = 0

        # loop through the test twice. Once over the wide scaling range at 1% increments and once over a
        # small scaling range at 0.1% increments.
        # Find out which scale factor meets the highest threshold value.
        for i in range(2):
            threshold = 0.0  # Minimum match is constant. Result will always be the highest match.
            scale, max_pick = self.calibrate_region(range_low, range_high, range_step, threshold, 'target', 'target')
            if scale != 0:
                scale_max = scale
                max_val = max_pick
                range_low = scale - 5  # Current scale - 5%
                range_high = scale + 5  # Current scale + 5%
                range_step = 0.1  # Scale increment to step (0.1%)
                if i == 1:
                    self.ap_ckb('log',
                                f'Target Cal: Best rough match: {max_val:5.4f}(%) at scale: {float(scale_max / 100):5.4f}')
                else:
                    self.ap_ckb('log',
                                f'Target Cal: Best fine match: {max_val:5.4f}(%) at scale: {float(scale_max / 100):5.4f}')

            else:
                break  # no match found with threshold

        # if we found a scaling factor that meets our criteria, then save it to the resolution.json file
        if max_val != 0:
            self.ap_ckb('log', f'Target Cal: Best match: {max_val:5.4f}(%) at scale: {self.scr.scaleX:5.4f}')
            self.scr.scaleX = float(scale_max / 100)
            self.scr.scaleY = self.scr.scaleX
            self.config['ScreenScale'] = round(self.scr.scaleX, 4)

            self.scr.write_config(
                data=None)  # None means the writer will use its own scales variable which we modified
        else:
            self.ap_ckb('log',
                        f'Target Cal: Insufficient matching to meet reliability, max % match: {max_val:5.4f}(%)')

        # reload the templates with the new (or previous value)
        self.templ.reload_templates(self.scr.scaleX, self.scr.scaleY)

    def fss_detect_elw(self, scr_reg):
        """ Go into FSS, check to see if we have a signal waveform in the Earth, Water or Ammonia zone
        if so, announce finding and log the type of world found. """
        # open fss
        self.set_throttle_0()
        sleep(0.1)
        self.keys.send('ExplorationFSSEnter')
        sleep(2.5)

        # look for a circle or signal in this region
        elw_image, (minVal, maxVal, minLoc, maxLoc), match = scr_reg.match_template_in_region('fss', 'elw')
        elw_sig_image, (minVal1, maxVal1, minLoc1, maxLoc1), match = scr_reg.match_template_in_image(elw_image, 'elw_sig')

        # Scale the regions based on the target resolution.
        region = self.fss_screen.reg['analysis']
        img = self.ocr.capture_region_pct(region)

        # Log screenshot for diagnostics/training
        f = get_timestamped_filename(f'[fss_detect_elw] {self.jn.ship_state()["cur_star_system"]}', '', 'png')
        cv2.imwrite(f'{self.debug_image_folder}/{f}', img)

        # dvide the region in thirds.  Earth, then Water, then Ammonio
        wid_div3 = scr_reg.reg['fss']['width']/3

        # Exit out of FSS, we got the images we need to process
        self.keys.send('ExplorationFSSQuit')

        # Uncomment this to show on the ED Window where the region is define.  Must run this file as an App, so uncomment out
        # the main at the bottom of file
        # self.overlay.overlay_rect('fss', (scr_reg.reg['fss']['rect'][0], scr_reg.reg['fss']['rect'][1]),
        #                (scr_reg.reg['fss']['rect'][2],  scr_reg.reg['fss']['rect'][3]), (120, 255, 0),2)
        # self.overlay.overlay_paint()

        if self.cv_view:
            elw_image_d = elw_image.copy()
            elw_image_d = cv2.cvtColor(elw_image_d, cv2.COLOR_GRAY2RGB)
            # self.draw_match_rect(elw_image_d, maxLoc, (maxLoc[0]+15,maxLoc[1]+15), (255,255,255), 1)
            self.draw_match_rect(elw_image_d, maxLoc1, (maxLoc1[0]+15, maxLoc1[1]+25), (0, 0, 255), 1)
            cv2.putText(elw_image_d, f'{maxVal1:5.2f}> .70', (1, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.30, (255, 255, 255), 1, cv2.LINE_AA)
            cv2.imshow('fss', elw_image_d)
            cv2.moveWindow('fss', self.cv_view_x, self.cv_view_y+100)
            cv2.waitKey(30)

        logger.info("elw detected:{0:6.2f} ".format(maxVal)+" sig:{0:6.2f}".format(maxVal1))

        # check if the circle or the signal meets probability number, if so, determine which type by its region
        # if (maxVal > 0.65 or (maxVal1 > 0.60 and maxLoc1[1] < 30) ):
        # only check for single
        if maxVal1 > 0.70 and maxLoc1[1] < 30:
            if maxLoc1[0] < wid_div3:
                sstr = "Earth"
            elif maxLoc1[0] > (wid_div3*2):
                sstr = "Water"
            else:
                sstr = "Ammonia"
            # log the entry into the elw.txt file
            f = open("elw.txt", 'a')
            f.write(self.jn.ship_state()["location"]+", Type: "+sstr +
                    ", Probabilty: {0:3.0f}% ".format((maxVal1*100)) +
                    ", Date: "+str(datetime.now())+str("\n"))
            f.close()
            self.vce.say(sstr+" like world detected ")
            self.fss_detected = sstr+" like world detected "
            logger.info(sstr+" world at: "+str(self.jn.ship_state()["location"]))
        else:
            self.fss_detected = "nothing found"

        self.set_throttle_100()

        return

    def have_destination(self, scr_reg) -> bool:
        """
        Check to see if the compass is on the screen.
        # TODO - remove this and use the status file destination. However, the status file destination does not...
        clear when the destination is unlocked, so it is possible to have the status with a destination and no...
        compass displayed. Don't know a way around this. So this is the best there is at the moment.
        """
        res = self.get_compass_target_offset()
        if res:
            return True
        else:
            return False

    def _interdiction_active(self) -> bool:
        """True if Status or (latched) journal indicates an interdiction needing escape."""
        if self.status.get_flag(FlagsDocked) or self.status.get_flag(FlagsLanded):
            self.jn.ship_state()['interdicted'] = False
            self._interdiction_pull_seen = False
            return False

        # Primary: live Status flag during the pull
        if self.status.get_flag(FlagsBeingInterdicted):
            self._interdiction_pull_seen = True
            return True

        # Secondary: journal after drop — only if we saw the Status pull this assist
        if (
            self._interdiction_pull_seen
            and self.jn.ship_state().get('interdicted')
            and not self.status.get_flag(FlagsSupercruise)
        ):
            return True
        return False

    def _run_interdiction_escape(self) -> bool:
        """Submit → boost through cooldown → re-enter SC. Thread-safe via lock."""
        with self._interdiction_lock:
            if self._interdiction_handling:
                return False
            if not self._interdiction_active():
                return False
            self._interdiction_handling = True

        try:
            self.update_ap_status("Escaping interdiction")
            self.vce.say("Danger. Interdiction detected.")
            self.ap_ckb('log', 'Interdiction detected.')
            logger.warning('Interdiction escape started')

            # Submit while still in SC / FSD charging / actively being pulled
            submit_deadline = time.time() + 45.0
            while time.time() < submit_deadline:
                if self._interdiction_abort or self.terminate:
                    self.keys.release_all_keys()
                    self.update_ap_status("Interdiction escape aborted")
                    return False
                in_pull = self.status.get_flag(FlagsBeingInterdicted)
                in_sc = self.status.get_flag(FlagsSupercruise)
                charging = self.status.get_flag2(Flags2FsdHyperdriveCharging)
                # Classic path: keep submitting until we leave SC (drop completed)
                if not in_sc and not charging and not in_pull:
                    break
                self.set_throttle_0()
                sleep(0.35)

            if self._interdiction_abort or self.terminate:
                self.keys.release_all_keys()
                self.update_ap_status("Interdiction escape aborted")
                return False

            self.update_ap_status("Boosting through FSD cooldown")
            self.set_throttle_100()

            # Boost through FSD cooldown if present (don't burn 15s waiting if absent)
            if self.status.get_flag(FlagsFsdCooldown) or self.status.wait_for_flag_on(
                FlagsFsdCooldown, timeout=3
            ):
                cool_deadline = time.time() + 45.0
                while time.time() < cool_deadline:
                    if self._interdiction_abort or self.terminate:
                        self.keys.release_all_keys()
                        self.update_ap_status("Interdiction escape aborted")
                        return False
                    if not self.status.get_flag(FlagsFsdCooldown):
                        break
                    self.keys.send('UseBoostJuice')
                    sleep(0.4)

            if self._interdiction_abort or self.terminate:
                self.keys.release_all_keys()
                self.update_ap_status("Interdiction escape aborted")
                return False

            if not self.status.get_flag(FlagsSupercruise):
                self.update_ap_status("Re-entering supercruise")
                if not self.sc_engage(True):
                    logger.warning('Interdiction escape: sc_engage failed')
                    self.ap_ckb('log', 'Interdiction: could not re-enter supercruise.')
                    # Still clear latch so we don't spin forever; caller may retry
                    self.jn.ship_state()['interdicted'] = False
                    self._interdiction_pull_seen = False
                    self.update_ap_status("Interdiction escape failed")
                    return False

            self.jn.ship_state()['interdicted'] = False
            self._interdiction_pull_seen = False
            self._interdiction_needs_resume = True
            self.update_ap_status("Resuming after interdiction")
            self.ap_ckb('log', 'Interdiction cleared — resume flight.')
            logger.info('Interdiction escape complete')
            return True
        except Exception:
            logger.exception('Interdiction escape failed')
            self.ap_ckb('log', 'Interdiction escape failed — check ship state.')
            self.update_ap_status("Interdiction escape failed")
            return False
        finally:
            with self._interdiction_lock:
                self._interdiction_handling = False

    def interdiction_check(self) -> bool:
        """Detect/handle interdiction. True if escape ran (or BG monitor already did).

        Call from flight loops so callers can re-align / restore throttle after True.
        A background monitor also runs this while assists are active.
        """
        # If background escape is mid-flight, wait so we don't fight the keyboard
        waited = False
        wait_deadline = time.time() + 60.0
        while True:
            if self._interdiction_abort or self.terminate:
                break
            with self._interdiction_lock:
                busy = self._interdiction_handling
            if not busy:
                break
            if time.time() > wait_deadline:
                logger.warning('interdiction_check: timed out waiting for escape lock')
                break
            waited = True
            sleep(0.1)

        if self._run_interdiction_escape():
            self._interdiction_needs_resume = False
            return True
        if waited or self._interdiction_needs_resume:
            self._interdiction_needs_resume = False
            return True
        return False

    def sleep_check_interdiction(self, seconds: float, interval: float = 0.25) -> bool:
        """Sleep in slices while polling interdiction. Returns True if escape ran."""
        end = time.time() + max(0.0, float(seconds))
        handled = False
        while time.time() < end:
            if self.interdiction_check():
                handled = True
            remaining = end - time.time()
            if remaining <= 0:
                break
            sleep(min(interval, remaining))
        return handled

    @staticmethod
    def _best_ml_match(matches, class_name: str, min_conf: float = 0.0):
        """Pick highest-confidence YOLO box for a class (not the last overwrite)."""
        best = None
        best_pct = -1.0
        if not matches:
            return None
        for ml in matches:
            if ml.class_name != class_name:
                continue
            if ml.match_pct < min_conf:
                continue
            if ml.match_pct > best_pct:
                best = ml
                best_pct = ml.match_pct
        return best

    @staticmethod
    def _navpoint_inside_compass(compass_q: Quad, nav_q: Quad, margin_frac: float = 0.05) -> bool:
        """True if navpoint center lies inside the compass box (with small margin)."""
        if compass_q is None or nav_q is None:
            return False
        if compass_q.width <= 1 or compass_q.height <= 1:
            return False
        cx = (nav_q.left + nav_q.right) * 0.5
        cy = (nav_q.top + nav_q.bottom) * 0.5
        mx = compass_q.width * margin_frac
        my = compass_q.height * margin_frac
        return (
            (compass_q.left - mx) <= cx <= (compass_q.right + mx)
            and (compass_q.top - my) <= cy <= (compass_q.bottom + my)
        )

    def get_nav_offset(self, scr_reg, image=None) -> CompassOffset | None:
        """ Determine the x,y offset from center of the compass of the nav point.
        @param image: Optional pre-captured compass region (BGR/BGRA) for same-frame fusion.
        @return: Returns the x,y,z value as x,y in degrees (-90 to 90) and z as 1 or -1.
        {'x': x.xx, 'y': y.yy, 'z': -1.0|0.0|+1.0,'roll': r.rr, 'pit': p.pp, 'yaw': y.yy} | None
        Where 'roll' is:
           -180deg (6 o'clock anticlockwise) to
            0deg (12 o'clock) to
            180deg (6 o'clock clockwise)
        """
        if image is None:
            full_compass_image = scr_reg.capture_region_percent(self.scr, 'compass')
        else:
            full_compass_image = image
        if full_compass_image is None or getattr(full_compass_image, 'size', 0) == 0:
            return None

        if len(full_compass_image.shape) == 2:
            full_compass_image2 = cv2.cvtColor(full_compass_image, cv2.COLOR_GRAY2BGR)
        elif full_compass_image.shape[2] == 4:
            full_compass_image2 = cv2.cvtColor(full_compass_image, cv2.COLOR_BGRA2BGR)
        else:
            full_compass_image2 = full_compass_image

        compass_floor = float(self.config.get('ml_min_conf_compass', scr_reg.compass_match_thresh))
        nav_floor = float(self.config.get('ml_min_conf_navpoint', scr_reg.navpoint_match_thresh))

        ml_res = self.mach_learn.model_predict(ModelType.Compass, full_compass_image2, '')
        compass_m = self._best_ml_match(ml_res, 'compass', compass_floor)
        nav_m = self._best_ml_match(ml_res, 'navpoint', nav_floor)
        beh_m = self._best_ml_match(ml_res, 'navpoint-behind', nav_floor)

        max_val = compass_m.match_pct if compass_m else 0.0
        compass_quad = compass_m.bounding_quad if compass_m else Quad()
        n_max_val = nav_m.match_pct if nav_m else 0.0
        n_compass_quad = nav_m.bounding_quad if nav_m else Quad()
        b_max_val = beh_m.match_pct if beh_m else 0.0
        b_compass_quad = beh_m.bounding_quad if beh_m else Quad()

        # Prefer navpoints that geometrically sit inside the compass
        if compass_m and nav_m and not self._navpoint_inside_compass(compass_quad, n_compass_quad):
            logger.debug('Rejecting navpoint outside compass bounds')
            n_max_val = 0.0
        if compass_m and beh_m and not self._navpoint_inside_compass(compass_quad, b_compass_quad):
            logger.debug('Rejecting navpoint-behind outside compass bounds')
            b_max_val = 0.0

        # Check compass
        if max_val == 0.0:
            self.bump_telemetry('compass_miss')
            # Log screenshot for diagnostics/training
            if self.debug_images:
                f = get_timestamped_filename('[get_nav_offset] no_compass_match', '', 'png')
                cv2.imwrite(f'{self.debug_image_folder}/{f}', full_compass_image2)
            return None
        # Check navpoint
        if n_max_val == 0.0 and b_max_val == 0.0:
            self.bump_telemetry('compass_miss')
            # Log screenshot for diagnostics/training
            if self.debug_images:
                f = get_timestamped_filename('[get_nav_offset] no_navpoint_match', '', 'png')
                cv2.imwrite(f'{self.debug_image_folder}/{f}', full_compass_image2)
            return None

        # Check if the Nav Point is visible. If not, the Nav Point Behind may be visible
        if n_max_val > b_max_val:
            final_z_pct = 1.0  # Ahead
            nav_conf = n_max_val
        else:
            final_z_pct = -1.0  # Behind
            n_compass_quad = b_compass_quad
            nav_conf = b_max_val

        # get wid/hgt of templates
        # c_left = scr_reg.reg['compass']['rect'][0]
        # c_top = scr_reg.reg['compass']['rect'][1]
        compass_region = Quad.from_rect(scr_reg.reg['compass']['rect'])
        # wid = scr_reg.templates.template['navpoint']['width']
        # hgt = scr_reg.templates.template['navpoint']['height']

        # cut out the compass from the region
        # pad = 5
        # compass_image = Screen.crop_image_pix(full_compass_image, compass_quad)

        # find the nav point within the compass box
        # navpt_image, (n_minVal, n_maxVal, n_minLoc, n_maxLoc), match = scr_reg.match_template_in_image_x3(compass_image, 'navpoint')
        # navpt_image_beh, (n_minVal, n_maxVal_beh, n_minLoc, n_maxLoc_beh), match_beh = scr_reg.match_template_in_image_x3(compass_image, 'navpoint-behind')

        # n_pt = n_maxLoc
        # n_pt_beh = n_maxLoc_beh

        # compass_x_min = 0
        # compass_x_max = compass_quad.get_width() - n_compass_quad.get_width()
        # compass_y_min = 0
        # compass_y_max = compass_quad.get_height() - n_compass_quad.get_height()

        # Check if the Nav Point is visible. If not, the Nav Point Behind may be visible
        # if n_maxVal > scr_reg.navpoint_match_thresh:
        #     final_z_pct = 1.0  # Ahead
        #     n_pt = n_maxLoc
        # else:
        #     final_z_pct = -1.0  # Behind
        #     n_pt = n_maxLoc_beh

        # Continue calc
        final_x_pct = 2*(((n_compass_quad.left-compass_quad.left) / (compass_quad.width - n_compass_quad.width)) - 0.5)  # X as percent (-1.0 to 1.0, 0.0 in the center)
        # final_x_pct = final_x_pct - self._nav_cor_x
        final_x_pct = max(min(final_x_pct, 1.0), -1.0)

        final_y_pct = -2*(((n_compass_quad.top-compass_quad.top) / (compass_quad.height - n_compass_quad.height)) - 0.5)  # Y as percent (-1.0 to 1.0, 0.0 in the center)
        # final_y_pct = final_y_pct - self._nav_cor_y
        final_y_pct = max(min(final_y_pct, 1.0), -1.0)

        # Calc angle in degrees starting at 0 deg at 12 o'clock and increasing clockwise
        # so 3 o'clock is +90° and 9 o'clock is -90°.
        final_roll_deg = 0.0
        if final_x_pct > 0.0:
            final_roll_deg = 90 - degrees(atan(final_y_pct/final_x_pct))
        elif final_x_pct < 0.0:
            final_roll_deg = -90 - degrees(atan(final_y_pct/final_x_pct))
        elif final_y_pct < 0.0:
            final_roll_deg = 180.0

        # 'longitudinal' radius of compass at given 'latitude'
        lng_rad_at_lat = math.cos(math.asin(final_y_pct))
        lng_rad_at_lat = max(lng_rad_at_lat, 0.001)  # Prevent div by zero

        # 'Latitudinal' radius of compass at given 'longitude'
        lat_rad_at_lng = math.sin(math.acos(final_x_pct))
        lat_rad_at_lng = max(lat_rad_at_lng, 0.001)  # Prevent div by zero

        # Pitch and yaw as a % of the max as defined by the compass circle
        pit_pct = max(min(final_y_pct/lat_rad_at_lng, 1.0), -1.0)
        yaw_pct = max(min(final_x_pct/lng_rad_at_lat, 1.0), -1.0)

        if final_z_pct > 0:
            final_pit_deg = (-1 * degrees(math.acos(pit_pct))) + 90  # Y in deg (-90.0 to 90.0, 0.0 in the center)
            final_yaw_deg = (-1 * degrees(math.acos(yaw_pct))) + 90  # X in deg (-90.0 to 90.0, 0.0 in the center)
        else:
            if final_y_pct > 0:
                final_pit_deg = degrees(math.acos(pit_pct)) + 90  # Y in deg (-90.0 to 90.0, 0.0 in the center)
            else:
                final_pit_deg = degrees(math.acos(pit_pct)) - 270  # Y in deg (-90.0 to 90.0, 0.0 in the center)

            if final_x_pct > 0:
                final_yaw_deg = degrees(math.acos(yaw_pct)) + 90  # X in deg (-90.0 to 90.0, 0.0 in the center)
            else:
                final_yaw_deg = degrees(math.acos(yaw_pct)) - 270  # X in deg (-90.0 to 90.0, 0.0 in the center)

        result = {'x': round(final_x_pct, 4), 'y': round(final_y_pct, 4), 'z': round(final_z_pct, 2),
                  'roll': round(final_roll_deg, 2), 'pit': round(final_pit_deg, 2), 'yaw': round(final_yaw_deg, 2),
                  'conf': round(nav_conf, 4)}

        # Draw box around region
        if self.debug_overlay:
            border = 10  # border to prevent the box from interfering with future matches
            # left = c_left + compass_quad.left
            # top = c_top + compass_quad.top
            # Copy compass quad and offset to screen co-ords
            compass_to_screen = copy(compass_quad)
            compass_to_screen.offset(compass_region.left, compass_region.top)
            compass_with_border = copy(compass_to_screen)
            compass_with_border.inflate(border, border)
            nav_to_screen = copy(n_compass_quad)
            nav_to_screen.offset(compass_region.left, compass_region.top)

            self.overlay.overlay_rect('compass', (compass_with_border.left, compass_with_border.top), (compass_with_border.right, compass_with_border.bottom), (0, 255, 0), 2)
            self.overlay.overlay_rect('nav', (nav_to_screen.left, nav_to_screen.top), (nav_to_screen.right, nav_to_screen.bottom), (0, 255, 0), 2)
            self.overlay.overlay_floating_text('compass', f'Com: {max_val:5.2f} > {compass_floor:5.2f}', compass_with_border.left, compass_with_border.top - 85, (0, 255, 0))
            self.overlay.overlay_floating_text('nav', f'Nav: {n_max_val:5.2f} > {nav_floor:5.2f}', compass_with_border.left, compass_with_border.top - 65, (0, 255, 0))
            self.overlay.overlay_floating_text('nav_beh', f'NavB: {b_max_val:5.2f} > {nav_floor:5.2f}', compass_with_border.left, compass_with_border.top - 45, (0, 255, 0))
            self.overlay.overlay_floating_text('compass_rpy', f'r: {round(final_roll_deg, 2)} p: {round(final_pit_deg, 2)} y: {round(final_yaw_deg, 2)}', compass_with_border.left, compass_with_border.bottom, (0, 255, 0))
            self.overlay.overlay_paint()

        if self.cv_view:
            # icompass_image_d = cv2.cvtColor(compass_image_gray, cv2.COLOR_GRAY2RGB)
            icompass_image_d = full_compass_image
            self.draw_match_rect(icompass_image_d, (compass_quad.left, compass_quad.top), (compass_quad.right, compass_quad.bottom), (0, 0, 255), 2)
            # cv2.rectangle(icompass_image_display, pt, (pt[0]+c_wid, pt[1]+c_hgt), (0, 0, 255), 2)
            # self.draw_match_rect(compass_image, n_pt, (n_pt[0] + wid, n_pt[1] + hgt), (255,255,255), 2)
            self.draw_match_rect(icompass_image_d, (n_compass_quad.left, n_compass_quad.top), (n_compass_quad.right, n_compass_quad.bottom), (0, 255, 0), 1)
            # cv2.rectangle(icompass_image_display, (pt[0]+n_pt[0]-pad, pt[1]+n_pt[1]-pad), (pt[0]+n_pt[0] + wid-pad, pt[1]+n_pt[1] + hgt-pad), (0, 0, 255), 2)

            #   dim = (int(destination_width/3), int(destination_height/3))

            #   img = cv2.resize(dst_image, dim, interpolation =cv2.INTER_AREA)
            icompass_image_d = cv2.rectangle(icompass_image_d, (0, 0), (1000, 60), (0, 0, 0), -1)
            cv2.putText(icompass_image_d, f'Compass: {max_val:5.4f} > {scr_reg.compass_match_thresh:5.2f}', (1, 10), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1, cv2.LINE_AA)
            cv2.putText(icompass_image_d, f'Nav Point: {n_max_val:5.4f} > {scr_reg.navpoint_match_thresh:5.2f}', (1, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1, cv2.LINE_AA)
            # cv2.putText(icompass_image_d, f'Result: {result}', (1, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1, cv2.LINE_AA)
            cv2.putText(icompass_image_d, f'x: {final_x_pct:5.2f} y: {final_y_pct:5.2f} z: {final_z_pct:5.2f}', (1, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1, cv2.LINE_AA)
            cv2.putText(icompass_image_d, f'r: {final_roll_deg:5.2f}deg p: {final_pit_deg:5.2f}deg y: {final_yaw_deg:5.2f}deg', (1, 55), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1, cv2.LINE_AA)
            cv2.imshow('compass', icompass_image_d)
            cv2.moveWindow('compass', self.cv_view_x - 400, self.cv_view_y + 600)
            cv2.waitKey(30)

        return result

    def get_target_offset(self, scr_reg, disable_auto_cal: bool = False, image=None) -> TargetOffset | None:
        """ Determine how far off we are from the target being in the middle of the screen
        (in this case the specified region).
        @param image: Optional pre-captured target region (BGR/BGRA) for same-frame fusion.
        @return: {'roll': r.rr, 'pit': p.pp, 'yaw': y.yy, 'occ': True|False}, where all are in degrees
            Where 'roll' is:
            -180deg (6 o'clock anticlockwise) to
             0deg (12 o'clock) to
             180deg (6 o'clock clockwise)
            'occ' is True if the target is occluded, else False
        """
        if image is None:
            dst_image_unfiltered = scr_reg.capture_region_percent(self.scr, 'target')
        else:
            dst_image_unfiltered = image
        if dst_image_unfiltered is None or getattr(dst_image_unfiltered, 'size', 0) == 0:
            return None

        if len(dst_image_unfiltered.shape) == 2:
            target_image2 = cv2.cvtColor(dst_image_unfiltered, cv2.COLOR_GRAY2BGR)
        elif dst_image_unfiltered.shape[2] == 4:
            target_image2 = cv2.cvtColor(dst_image_unfiltered, cv2.COLOR_BGRA2BGR)
        else:
            target_image2 = dst_image_unfiltered

        target_floor = float(self.config.get('ml_min_conf_target', scr_reg.target_thresh))
        occ_floor = float(self.config.get('ml_min_conf_target_occluded', scr_reg.target_occluded_thresh))

        ml_res = self.mach_learn.model_predict(ModelType.Target, target_image2, '')
        tar_m = self._best_ml_match(ml_res, 'target', target_floor)
        occ_m = self._best_ml_match(ml_res, 'target-occluded', occ_floor)

        max_val = tar_m.match_pct if tar_m else 0.0
        maxVal_occ = occ_m.match_pct if occ_m else 0.0
        target_quad = tar_m.bounding_quad if tar_m else Quad()
        target_occ_quad = occ_m.bounding_quad if occ_m else Quad()
        pt = [target_quad.left, target_quad.top] if tar_m else [0.0, 0.0]
        pt_occ = [target_occ_quad.left, target_occ_quad.top] if occ_m else [0.0, 0.0]

        dst_image = target_image2

        # Check if target is occluded
        tar_quad = Quad()
        occluded = False
        tar_conf = 0.0
        sel_pt = [0.0, 0.0]
        if max_val > 0.0 or maxVal_occ > 0.0:
            if max_val >= maxVal_occ:
                sel_pt = pt
                sel_loc = pt
                tar_quad = target_quad
                occluded = False
                tar_conf = max_val
            elif maxVal_occ > max_val:
                sel_pt = pt_occ
                sel_loc = pt_occ
                tar_quad = target_occ_quad
                occluded = True
                tar_conf = maxVal_occ
        else:
            if self.debug_images:
                f = get_timestamped_filename('[get_target_offset] no_target_match', '', 'png')
                cv2.imwrite(f'{self.debug_image_folder}/{f}', dst_image_unfiltered)
            return None

        target_region = Quad.from_rect(scr_reg.reg['target']['rect'])
        # destination_left = scr_reg.reg['target']['rect'][0]
        # destination_top = scr_reg.reg['target']['rect'][1]
        # destination_width = scr_reg.reg['target']['width']
        # destination_height = scr_reg.reg['target']['height']

        # width = scr_reg.templates.template['target']['width']
        # height = scr_reg.templates.template['target']['height']

        target_x_max = self.scr.screen_width - tar_quad.width
        target_y_max = self.scr.screen_height - tar_quad.height

        # X as percent (-1.0 to 1.0, 0.0 in the center)
        final_x_pct = 2.0*(((tar_quad.left+target_region.left) / target_x_max) - 0.5)
        final_x_pct = 100 * max(min(final_x_pct, 1.0), -1.0)

        # Y as percent (-1.0 to 1.0, 0.0 in the center)
        final_y_pct = -2.0*(((tar_quad.top+target_region.top) / target_y_max) - 0.5)
        final_y_pct = 100 * max(min(final_y_pct, 1.0), -1.0)

        final_yaw_deg = final_x_pct / 100 * (self.hor_fov / 2)  # X in deg (-90.0 to 90.0, 0.0 in the center)
        final_pit_deg = final_y_pct / 100 * (self.ver_fov / 2)  # Y in deg (-90.0 to 90.0, 0.0 in the center)

        # Calc angle in degrees starting at 0 deg at 12 o'clock and increasing clockwise
        # so 3 o'clock is +90° and 9 o'clock is -90°.
        final_roll_deg = 0.0
        if final_x_pct > 0.0:
            final_roll_deg = 90 - degrees(atan(radians(final_pit_deg)/radians(final_yaw_deg)))
        elif final_x_pct < 0.0:
            final_roll_deg = -90 - degrees(atan(radians(final_pit_deg)/radians(final_yaw_deg)))
        elif final_y_pct < 0.0:
            final_roll_deg = 180.0

        # Draw box around region
        if self.debug_overlay:
            border = 10  # border to prevent the box from interfering with future matches
            # Copy compass quad and offset to screen co-ords
            target_to_screen = copy(tar_quad)
            target_to_screen.offset(target_region.left, target_region.top)
            target_with_border = copy(target_to_screen)
            target_with_border.inflate(border, border)

            self.overlay.overlay_rect('target', (target_with_border.left, target_with_border.top), (target_with_border.right, target_with_border.bottom), (0, 255, 0), 2)
            self.overlay.overlay_floating_text('target', f'Tar: {max_val:5.2f} > {target_floor:5.2f}', target_with_border.left, target_with_border.top - 45, (0, 255, 0))
            self.overlay.overlay_floating_text('target_occ', f'TarOcc: {maxVal_occ:5.2f} > {occ_floor:5.2f}', target_with_border.left, target_with_border.top - 25, (0, 255, 0))
            self.overlay.overlay_floating_text('target_rpy', f'r: {round(final_roll_deg, 2)} p: {round(final_pit_deg, 2)} y: {round(final_yaw_deg, 2)}', target_with_border.left, target_with_border.top , (0, 255, 0))
            self.overlay.overlay_paint()

        if self.cv_view:
            try:
                self.draw_match_rect(dst_image, sel_pt, (sel_pt[0]+tar_quad.width, sel_pt[1]+tar_quad.height), (0, 0, 255), 2)
                dim = (int(target_region.width/2), int(target_region.height/2))

                img = cv2.resize(dst_image, dim, interpolation=cv2.INTER_AREA)
                img = cv2.rectangle(img, (0, 0), (1000, 25), (0, 0, 0), -1)
                cv2.putText(img, f'{max_val:5.4f} > {target_floor:5.2f}', (1, 10), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1, cv2.LINE_AA)
                cv2.putText(img, f'p: {round(final_pit_deg, 4)} y: {round(final_yaw_deg, 4)}',
                            (1, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1, cv2.LINE_AA)
                cv2.imshow('target', img)
                #cv2.moveWindow('target', self.cv_view_x, self.cv_view_y+425)
            except Exception as e:
                print("exception in getdest: "+str(e))
            cv2.waitKey(30)

        # must be > x to have solid hit, otherwise we are facing wrong way (empty circle)
        # Added max_val ==0 as ML gives any match > 0
        # if max_val == 0 and max_val < scr_reg.target_thresh and maxVal_occ < scr_reg.target_occluded_thresh:
        if max_val > 0.0 or maxVal_occ > 0.0:
            result = {'roll': round(final_roll_deg, 2), 'pit': round(final_pit_deg, 2), 'yaw': round(final_yaw_deg, 2),
                      'occ': occluded, 'conf': round(tar_conf, 4)}
        else:
            if self.debug_images:
                f = get_timestamped_filename('[get_target_offset] no_target_match', '', 'png')
                cv2.imwrite(f'{self.debug_image_folder}/{f}', dst_image_unfiltered)
            result = None

        return result

    def get_compass_target_offset(self) -> CompassTargetOffset | None:
        """
        Gets the Navigation and Target offsets and determines the best match between the two.
        @return: A TypedDict representing the compass and/or target information.
        """
        # Same-frame capture: crop compass + target from one screenshot so fusion
        # does not compare sensors from different moments of ship motion.
        nav_off1 = None
        tar_off1 = None
        full = None
        try:
            full = self.scr.get_screen_full()
        except Exception:
            full = None
        if full is not None and getattr(full, 'size', 0) > 0:
            try:
                compass_pct = self.scrReg.reg_pct.get('compass', {}).get('rect')
                target_pct = self.scrReg.reg_pct.get('target', {}).get('rect')
                if compass_pct and (compass_pct[2] - compass_pct[0]) > 0:
                    compass_img = crop_image_by_pct(full, Quad.from_rect(compass_pct))
                    nav_off1 = self.get_nav_offset(self.scrReg, image=compass_img)
                if target_pct and (target_pct[2] - target_pct[0]) > 0:
                    target_img = crop_image_by_pct(full, Quad.from_rect(target_pct))
                    tar_off1 = self.get_target_offset(self.scrReg, image=target_img)
            except Exception as e:
                logger.debug(f"same-frame fusion crop failed: {e}")
                nav_off1 = None
                tar_off1 = None
        if nav_off1 is None and tar_off1 is None:
            # Fallback: independent region grabs
            nav_off1 = self.get_nav_offset(self.scrReg)
            tar_off1 = self.get_target_offset(self.scrReg)
        if nav_off1 and not tar_off1:
            # Compass detected and not target
            behind = nav_off1['z'] < 0
            result = {'roll': nav_off1['roll'], 'pit': nav_off1['pit'], 'yaw': nav_off1['yaw'],
                      'tar_occ': False, 'tar_behind': behind, 'used_nav': True, 'used_tar': False}
            return result

        elif tar_off1 and not nav_off1:
            # Target detected and not compass
            occ: bool = tar_off1['occ']
            behind = False
            result = {'roll': tar_off1['roll'], 'pit': tar_off1['pit'], 'yaw': tar_off1['yaw'],
                      'tar_occ': occ, 'tar_behind': behind, 'used_nav': False, 'used_tar': True}
            return result

        elif tar_off1 and nav_off1:
            # Target and Compass detected.
            # Visible (non-occluded) HUD target is authoritative for fine centering —
            # ML conf scores across classes are not comparable, and nav "behind" must
            # not override a visible target (false Lost / thrash).
            pit_err = abs(nav_off1['pit'] - tar_off1['pit'])
            yaw_err = abs(nav_off1['yaw'] - tar_off1['yaw'])
            disagree_lim = float(self.config.get('fusion_disagree_deg', 2.0))
            disagree = pit_err > disagree_lim or yaw_err > disagree_lim
            if disagree:
                logger.debug(
                    f'Compass-Target error p: {round(pit_err, 2)}deg y: {round(yaw_err, 2)}deg'
                )

            nav_conf = float(nav_off1.get('conf', 0.0))
            tar_conf = float(tar_off1.get('conf', 0.0))
            occ: bool = bool(tar_off1['occ'])
            behind_nav = nav_off1['z'] < 0

            if not occ:
                use_target = True
            elif disagree and nav_conf > tar_conf + 0.15:
                use_target = False
            else:
                use_target = bool(getattr(self, '_fusion_prefer_tar', True))

            self._fusion_prefer_tar = use_target
            if use_target:
                # Visible target is not behind; occluded may still be ahead of ship
                result = {'roll': tar_off1['roll'], 'pit': tar_off1['pit'], 'yaw': tar_off1['yaw'],
                          'tar_occ': occ, 'tar_behind': False, 'used_nav': False, 'used_tar': True}
                return result
            else:
                self.bump_telemetry('fusion_prefer_nav')
                logger.debug(f'Fusion preferring compass (nav_conf={nav_conf:.2f} tar_conf={tar_conf:.2f})')
                result = {'roll': nav_off1['roll'], 'pit': nav_off1['pit'], 'yaw': nav_off1['yaw'],
                          'tar_occ': False, 'tar_behind': behind_nav, 'used_nav': True, 'used_tar': False}
                return result

        else:
            # Neither Target nor Compass detected
            logger.debug('Found neither Compass nor Target for destination offset.')
            return None

    def sc_disengage_label_up(self, scr_reg) -> bool:
        """ look for messages like "PRESS [J] TO DISENGAGE" or "SUPERCRUISE OVERCHARGE ACTIVE",
         if in this region then return true.
        The aim of this function is to return that a message is there, and then use OCR to determine
        what the message is. This will only use the high CPU usage OCR when necessary."""
        dis_image, (minVal, maxVal, minLoc, maxLoc), match = scr_reg.match_template_in_region('disengage', 'disengage')

        pt = maxLoc

        width = scr_reg.templates.template['disengage']['width']
        height = scr_reg.templates.template['disengage']['height']

        # # Draw box around region
        # reg_rect = scr_reg.reg['disengage']['rect']
        # if self.debug_overlay:
        #     abs_rect = [pt[0] + reg_rect[0], pt[1] + reg_rect[1], pt[0] + reg_rect[0] + width, pt[1] + reg_rect[1] + height]
        #     self.overlay.overlay_rect1('sc_disengage_label_up', abs_rect, (0, 255, 0), 2)
        #     self.overlay.overlay_floating_text('sc_disengage_label_up', f'Match: {maxVal:5.4f} > {scr_reg.disengage_thresh}', abs_rect[0], abs_rect[1] - 25, (0, 255, 0))
        #     self.overlay.overlay_paint()

        if self.cv_view:
            self.draw_match_rect(dis_image, pt, (pt[0] + width, pt[1] + height), (0,255,0), 2)
            dis_image = cv2.rectangle(dis_image, (0, 0), (1000, 25), (0, 0, 0), -1)
            cv2.putText(dis_image, f'{maxVal:5.4f} > {scr_reg.disengage_thresh}', (1, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1, cv2.LINE_AA)
            cv2.imshow('sc_disengage_label_up', dis_image)
            cv2.moveWindow('sc_disengage_label_up', self.cv_view_x-460,self.cv_view_y+575)
            cv2.waitKey(1)

        if maxVal > scr_reg.disengage_thresh:
            return True
        else:
            return False

    def sc_disengage(self, scr_reg) -> bool:
        """ DEPRECATED - Replaced with 'sc_disengage_label_up' and 'sc_disengage_active' using OCR.
        look for the "PRESS [J] TO DISENGAGE" image, if in this region then return true
        """
        dis_image, (minVal, maxVal, minLoc, maxLoc), match = scr_reg.match_template_in_region('disengage', 'disengage')

        pt = maxLoc

        width = scr_reg.templates.template['disengage']['width']
        height = scr_reg.templates.template['disengage']['height']

        # Draw box around region
        if self.debug_overlay:
            abs_rect = scr_reg.reg['disengage']['rect']
            self.overlay.overlay_rect1('sc_disengage', abs_rect, (0, 255, 0), 2)
            self.overlay.overlay_floating_text('sc_disengage', f'Dis: {maxVal:5.4f} > {scr_reg.disengage_thresh}', abs_rect[0], abs_rect[1] - 25, (0, 255, 0))
            self.overlay.overlay_paint()

        if self.cv_view:
            self.draw_match_rect(dis_image, pt, (pt[0] + width, pt[1] + height), (0, 255, 0), 2)
            dis_image = cv2.rectangle(dis_image, (0, 0), (1000, 25), (0, 0, 0), -1)
            cv2.putText(dis_image, f'{maxVal:5.4f} > {scr_reg.disengage_thresh}', (1, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1, cv2.LINE_AA)
            cv2.imshow('disengage', dis_image)
            cv2.moveWindow('disengage', self.cv_view_x-460, self.cv_view_y+575)
            cv2.waitKey(1)

        if maxVal > scr_reg.disengage_thresh:
            # logger.info("'PRESS [] TO DISENGAGE' detected. Disengaging Supercruise")
            # self.ap_ckb('log+vce', "Disengaging Supercruise")
            return True
        else:
            return False

    def sc_disengage_ocr(self, scr_reg) -> bool:
        """Look for PRESS TO DISENGAGE via OCR. Requires consecutive hits before HyperSuper (debounce)."""
        # Do we have cockpit view? If not, return
        if self.status.get_gui_focus() != GuiFocusNoFocus:
            return False

        image = self.scr.get_screen_region(scr_reg.reg['disengage']['rect'])
        # TODO delete this line when COLOR_RGB2BGR is removed from get_screen()
        image = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
        mask = scr_reg.capture_region_filtered(self.scr, 'disengage')
        masked_image = cv2.bitwise_and(image, image, mask=mask)
        image = masked_image

        start_time = None
        if self.debug_overlay:
            start_time = time.time()

        # OCR the selected item
        sim_match = float(self.config.get('disengage_ocr_sim', 0.35))
        hits_required = int(self.config.get('disengage_ocr_hits_required', 2))
        hit_window = 1.5  # seconds between consecutive hits
        sim = 0.0
        ocr_textlist = self.ocr.image_simple_ocr(image, 'disengage')
        if ocr_textlist is not None:
            sim = self.ocr.string_similarity(self.locale["PRESS_TO_DISENGAGE_MSG"], str(ocr_textlist))
            logger.info(f"Disengage similarity with {str(ocr_textlist)} is {sim}")

        now = time.time()
        matched = sim > sim_match
        latched = False
        if matched:
            self.bump_telemetry('disengage_hits')
            if (now - self._disengage_ocr_last_hit_time) <= hit_window:
                self._disengage_ocr_hits += 1
            else:
                self._disengage_ocr_hits = 1
            self._disengage_ocr_last_hit_time = now
            if self.debug_ocr or self.debug_overlay:
                logger.info(f"Disengage debounce hits={self._disengage_ocr_hits}/{hits_required} sim={sim:.3f}")
            if self._disengage_ocr_hits >= hits_required:
                self.ap_ckb('log+vce', 'Disengage Supercruise')
                self.keys.send('HyperSuperCombination')
                self._disengage_ocr_hits = 0
                latched = True
        else:
            # Reset streak if too long since last hit
            if (now - self._disengage_ocr_last_hit_time) > hit_window:
                self._disengage_ocr_hits = 0

        # Draw box around region
        if self.debug_overlay:
            elapsed_time = time.time() - start_time
            abs_rect = scr_reg.reg['disengage']['rect']
            self.overlay.overlay_rect1('sc_disengage_active', abs_rect, (0, 255, 0), 2)
            self.overlay.overlay_floating_text(
                'sc_disengage_active',
                f'Diseng: {str(ocr_textlist)} sim={sim:.2f}>{sim_match:.2f} hits={self._disengage_ocr_hits}/{hits_required} ({round(elapsed_time, 4)}s)',
                abs_rect[0], abs_rect[1] - 25, (0, 255, 0))
            self.overlay.overlay_paint()

        if self.cv_view:
            image = cv2.rectangle(image, (0, 0), (1000, 30), (0, 0, 0), -1)
            cv2.putText(image, f'Text: {str(ocr_textlist)}', (1, 10), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1, cv2.LINE_AA)
            cv2.putText(image, f'Similarity: {sim:5.4f} > {sim_match} hits={self._disengage_ocr_hits}/{hits_required}', (1, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1, cv2.LINE_AA)
            cv2.imshow('disengage2', image)
            cv2.moveWindow('disengage2', self.cv_view_x - 460, self.cv_view_y + 650)
            cv2.waitKey(30)

        return latched

    def start_sco_monitoring(self):
        """ Start Supercruise Overcharge Monitoring. This starts a parallel thread used to detect SCO
        until stop_sco_monitoring if called. """
        self._sc_sco_active_loop_enable = True

        if self._sc_sco_active_loop_thread is None or not self._sc_sco_active_loop_thread.is_alive():
            self._sc_sco_active_loop_thread = threading.Thread(target=self._sc_sco_active_loop, daemon=True)
            self._sc_sco_active_loop_thread.start()

    def stop_sco_monitoring(self):
        """ Stop Supercruise Overcharge Monitoring. """
        self._sc_sco_active_loop_enable = False
        self._disengage_ocr_hits = 0
        self._disengage_ocr_last_hit_time = 0.0

    def start_interdiction_monitoring(self):
        """Background watch for Being Interdicted / journal Interdicted during assists."""
        self._interdiction_abort = False
        self._interdiction_monitor_enable = True
        self._interdiction_pull_seen = False
        # Ignore stale journal Interdicted from earlier in the log session
        try:
            self.jn.ship_state()['interdicted'] = False
        except Exception:
            pass
        if (
            self._interdiction_monitor_thread is None
            or not self._interdiction_monitor_thread.is_alive()
        ):
            self._interdiction_monitor_thread = threading.Thread(
                target=self._interdiction_monitor_loop,
                daemon=True,
                name='interdiction-monitor',
            )
            self._interdiction_monitor_thread.start()
            logger.debug('Interdiction monitor started')

    def stop_interdiction_monitoring(self):
        """Stop background interdiction watch; abort in-flight escape if any."""
        self._interdiction_abort = True
        self._interdiction_monitor_enable = False

    def _interdiction_monitor_loop(self):
        """Poll Status/journal and run escape without waiting for a specific flight loop."""
        while self._interdiction_monitor_enable:
            try:
                if self._interdiction_active() and not self._interdiction_handling:
                    if self._run_interdiction_escape():
                        # Leave needs_resume set so the next interdiction_check() in
                        # the active assist loop can re-align / restore throttle.
                        self.ap_ckb('log', 'Interdiction handled by background monitor')
            except Exception:
                logger.exception('Interdiction monitor error')
            sleep(0.25)
        logger.debug('Interdiction monitor stopped')

    def _sc_sco_active_loop(self):
        """ A loop to determine is Supercruise Overcharge is active.
        This runs on a separate thread monitoring the status in the background. """
        while self._sc_sco_active_loop_enable:
            # deactivate if not in SC
            if not self.status.get_flag(FlagsSupercruise):
                self.stop_sco_monitoring()
                break

            start_time = time.time()

            # Try to determine if the disengage/sco text is there
            sc_sco_is_active_ls = self.sc_sco_is_active

            # Check if SCO active in flags
            self.sc_sco_is_active = self.status.get_flag2(Flags2FsdScoActive)

            if self.sc_sco_is_active and not sc_sco_is_active_ls:
                self.ap_ckb('log+vce', "Supercruise Overcharge activated")
            if sc_sco_is_active_ls and not self.sc_sco_is_active:
                self.ap_ckb('log+vce', "Supercruise Overcharge deactivated")

            # Protection if SCO is active
            if self.sc_sco_is_active:
                if self.status.get_flag(FlagsOverHeating):
                    logger.info("SCO Aborting, overheating")
                    self.ap_ckb('log+vce', "SCO Aborting, overheating")
                    self.keys.send('UseBoostJuice')
                elif self.status.get_flag(FlagsLowFuel):
                    logger.info("SCO Aborting, < 25% fuel")
                    self.ap_ckb('log+vce', "SCO Aborting, < 25% fuel")
                    self.keys.send('UseBoostJuice')
                elif self.jn.ship_state()['fuel_percent'] < self.config['FuelThreasholdAbortAP']:
                    logger.info("SCO Aborting, < users low fuel threshold")
                    self.ap_ckb('log+vce', "SCO Aborting, < users low fuel threshold")
                    self.keys.send('UseBoostJuice')

            # Check SC Disengage, but only when not in SC Overcharge
            if not self.sc_sco_is_active:
                # Enable one or the other!
                # self._sc_disengage_active = self.sc_disengage(self.scrReg)

                # if self.sc_disengage_label_up(scr_reg):
                # If active, latch active flag and let it be reset when out of SC
                if not self._sc_disengage_active:
                    self._sc_disengage_active = self.sc_disengage_ocr(self.scrReg)
            # else:
            #     self._sc_disengage_active = False

            # Sleep upto 1 sec max. If OCR takes > 1 sec, there will be no delay
            elapsed_time = time.time() - start_time
            if elapsed_time < 1.0:
                sleep(1.0 - elapsed_time)

        # Do NOT clear _sc_disengage_active here. Leaving SC often races the main
        # sc_assist loop: if we clear the latch first, the loop treats a successful
        # drop as align_failed and skips dock(), then retries with 100% throttle.
        # sc_assist consumes/clears the latch after handoff.

    def undock(self):
        """ Performs menu action to undock from Station """
        # Go to cockpit view
        self.ship_control.goto_cockpit_view()

        # Now we are on initial menu, we go up to top (which is Refuel)
        self.keys.send('UI_Up', repeat=3)

        # down to Auto Undock and Select it...
        self.keys.send('UI_Down')
        self.keys.send('UI_Down')
        self.keys.send('UI_Select')
        self.set_throttle_0(repeat=2)

        # Performs left menu ops to request docking

    def request_docking(self) -> bool:
        """ Request docking from Nav Panel. Returns False if OCR verification fails. """
        return self.nav_panel.request_docking()

    def _wait_undock_complete(self, timeout: float | None = None) -> bool:
        """Wait until Status.json clears FlagsDocked (and optionally journal reaches in_space).
        Prefer Status flags over Music-track journal transitions (FC undock can hang on Music).
        """
        if timeout is None:
            timeout = float(self.config.get('UndockWaitTimeout', 120.0))
        start = time.time()
        while (time.time() - start) < timeout:
            if not self.status.get_flag(FlagsDocked) and not self.status.get_flag(FlagsLanded):
                # Prefer Status; journal in_space is nice-to-have
                if self.jn.ship_state()['status'] in ('in_space', 'in_supercruise', 'starting_undocking',
                                                      'in_undocking', None):
                    # Give a brief moment for journal to catch up, but don't block on Music
                    if not self.status.get_flag(FlagsDocked):
                        return True
            if not self.status.get_flag(FlagsDocked):
                return True
            sleep(0.5)
        logger.warning(f'Undock wait timed out after {timeout}s (FlagsDocked still set or unclear)')
        return not self.status.get_flag(FlagsDocked)

    def auto_launch_banner_visible(self) -> bool:
        """True while center HUD shows AUTO LAUNCH IN PROGRESS (ADC undocking)."""
        if self.status.get_gui_focus() != GuiFocusNoFocus:
            return False
        try:
            want = self.locale["AUTO_LAUNCH_IN_PROGRESS_MSG"]
        except Exception:
            want = 'AUTO LAUNCH IN PROGRESS'
        sim_match = float(self.config.get('AutolaunchOcrSim', 0.40) or 0.40)

        try:
            # equalize filter → grayscale; OCR expects BGR
            image = self.scrReg.capture_region_filtered(self.scr, 'auto_launch')
            if image is None or getattr(image, 'size', 0) == 0:
                return False
            if len(image.shape) == 2:
                image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)

            ocr_textlist = self.ocr.image_simple_ocr(image, 'auto_launch')
            blob = ''
            if ocr_textlist is not None:
                if isinstance(ocr_textlist, (list, tuple)):
                    blob = ' '.join(str(t) for t in ocr_textlist)
                else:
                    blob = str(ocr_textlist)
            blob_u = blob.upper()
            sim = self.ocr.string_similarity(want, blob_u) if blob_u else 0.0
            # Token fallback: OCR often splits LAUNCH / PROGRESS around the cyan icon
            tokens_ok = (
                'AUTO' in blob_u
                and 'LAUNCH' in blob_u
                and ('PROGRESS' in blob_u or 'IN' in blob_u)
            )
            matched = sim > sim_match or tokens_ok
            if self.debug_ocr or matched:
                logger.info(
                    f"Auto Launch OCR: matched={matched} sim={sim:.3f} text={blob_u!r}"
                )
            if self.debug_overlay:
                abs_rect = self.scrReg.reg['auto_launch']['rect']
                self.overlay.overlay_rect1('auto_launch', abs_rect, (0, 255, 255), 2)
                self.overlay.overlay_floating_text(
                    'auto_launch',
                    f'AL: {blob_u[:40]} sim={sim:.2f}',
                    abs_rect[0],
                    abs_rect[1] - 25,
                    (0, 255, 255),
                )
                self.overlay.overlay_paint()
            return matched
        except Exception as e:
            # Never let OCR/capture faults abort undock / Trade Loop Assist
            logger.debug(f"Auto Launch OCR failed (treating as not visible): {e}")
            return False

    def _wait_autolaunch_clear(self) -> None:
        """Wait until Advanced Docking Computer finishes Auto Launch before we boost.

        Primary signal: center HUD banner "AUTO LAUNCH IN PROGRESS". While it is
        visible, ADC is flying the undock — keep throttle at 0. When the banner
        disappears, ADC has handed control back and it is safe to full-throttle /
        boost out of mass lock.

        Important: do NOT wait for MassLocked to clear while throttle is 0 — that
        never happens next to the station; boost is what clears mass lock.
        """
        timeout = float(self.config.get('AutolaunchClearTimeout', 90.0))
        min_delay = float(self.config.get('AutolaunchMinDelay', 0.0) or 0.0)
        extra = float(self.config.get('AutolaunchClearExtraDelay', 3.0))
        gone_needed = int(self.config.get('AutolaunchGoneHits', 2) or 2)
        gone_needed = max(1, min(gone_needed, 6))
        banner_grace = float(self.config.get('AutolaunchBannerGrace', 20.0) or 20.0)

        self.set_throttle_0()
        self.update_ap_status("Waiting for Auto Launch clear")
        self.ap_ckb('log+vce', 'Waiting for Auto Launch to finish')
        start = time.time()
        cleared = False
        clear_reason = ''
        seen_banner = False
        gone_streak = 0
        last_throttle_zero = start

        logger.info(
            'Auto Launch: waiting for HUD banner "AUTO LAUNCH IN PROGRESS" to clear'
        )

        deadline = start + timeout
        while time.time() < deadline:
            if (time.time() - last_throttle_zero) >= 5.0:
                self.set_throttle_0()
                last_throttle_zero = time.time()

            visible = self.auto_launch_banner_visible()
            if visible:
                if not seen_banner:
                    logger.info('Auto Launch: banner detected — ADC in control')
                    self.ap_ckb('log', 'Auto Launch in progress…')
                seen_banner = True
                gone_streak = 0
            else:
                if seen_banner:
                    gone_streak += 1
                    if gone_streak >= gone_needed:
                        cleared = True
                        clear_reason = (
                            f'AUTO LAUNCH banner gone ({gone_needed} consecutive misses)'
                        )
                        break
                else:
                    # Never saw banner — after grace, fall back to journal leave-undocking
                    elapsed = time.time() - start
                    jn_status = self.jn.ship_state().get('status')
                    gear_down = bool(self.status.get_flag(FlagsLandingGearDown))
                    if (
                        elapsed >= banner_grace
                        and jn_status in ('in_space', 'in_supercruise')
                        and not gear_down
                    ):
                        cleared = True
                        clear_reason = (
                            f'banner never seen; journal {jn_status} after '
                            f'{banner_grace:.0f}s grace'
                        )
                        break

            sleep(0.35)

        if cleared:
            logger.info(f'Auto Launch: clear of station ({clear_reason})')
            self.ap_ckb('log+vce', 'Auto Launch complete — boosting clear')
        else:
            logger.warning(
                f'Auto Launch: clear wait exhausted after {timeout}s '
                f'(seen_banner={seen_banner}, '
                f'jn={self.jn.ship_state().get("status")}); '
                f'proceeding to boost anyway'
            )
            self.ap_ckb('log', 'Auto Launch wait timed out — boosting anyway')

        elapsed = time.time() - start
        if elapsed < min_delay:
            sleep(min_delay - elapsed)
        if extra > 0:
            sleep(extra)

        # Leave throttle alone here — sc_engage() will set 100% and boost.
        logger.info('Auto Launch: ready to boost / engage supercruise')

    def dock(self):
        """ Docking sequence.  Assumes in normal space, will get closer to the Station
        then zero the velocity and execute menu commands to request docking, when granted
        will wait a configurable time for dock.  Perform Refueling and Repair.
        """
        # if not in normal space, give a few more sections as at times it will take a little bit
        if self.jn.ship_state()['status'] != "in_space":
            sleep(3)  # sleep a little longer

        if self.jn.ship_state()['status'] != "in_space":
            logger.error('In dock(), after wait, but still not in_space')

        sleep(5)  # wait 5 seconds to get to 7.5km to request docking
        self.set_throttle_50()

        if self.jn.ship_state()['status'] != "in_space":
            self.set_throttle_0()
            logger.error('In dock(), after long wait, but still not in_space')
            raise Exception('Docking failed (not in space)')

        sleep(12)
        # At this point (of sleep()) we should be < 7.5km from the station.  Go 0 speed
        # if we get docking granted ED's docking computer will take over
        self.set_throttle_0(repeat=2)
        sleep(3)  # Wait for ship to come to stop
        self.ap_ckb('log+vce', "Initiating Docking Procedure")
        self.reset_trip_telemetry()
        # Request docking through Nav panel (OCR-verified; fail closed).
        if not self.nav_panel.request_docking():
            self.bump_telemetry('dock_ocr_fail')
            self.log_trip_telemetry('dock')
            raise Exception('Docking failed (Request Docking OCR verification failed)')
        sleep(1)

        tries = self.config['DockingRetries']
        granted = False
        if self.jn.ship_state()['status'] == "dockinggranted":
            granted = True
        else:
            for i in range(tries):
                if self.jn.ship_state()['no_dock_reason'] == "Distance":
                    self.set_throttle_50()
                    sleep(5)
                    self.set_throttle_0(repeat=2)
                sleep(3)  # Wait for ship to come to stop
                # Request docking through Nav panel.
                if not self.nav_panel.request_docking():
                    self.bump_telemetry('dock_ocr_fail')
                    self.ap_ckb('log', 'Request Docking OCR failed on retry; aborting dock loop.')
                    break
                self.set_throttle_0(repeat=2)

                sleep(1.5)
                if self.jn.ship_state()['status'] == "dockinggranted":
                    granted = True
                    break
                if self.jn.ship_state()['status'] == "dockingdenied":
                    pass

        if not granted:
            self.ap_ckb('log', 'Docking denied: '+str(self.jn.ship_state()['no_dock_reason']))
            logger.warning('Did not get docking authorization, reason:'+str(self.jn.ship_state()['no_dock_reason']))
            self.nav_panel.dump_docking_failure(
                f"not_granted_{self.jn.ship_state().get('no_dock_reason')}",
                ocr_text=str(self.jn.ship_state().get('no_dock_reason')))
            self.log_trip_telemetry('dock')
            raise Exception('Docking failed (Did not get docking authorization)')
        else:
            self.ap_ckb('log+vce', "Docking request granted")
            # allow auto dock to take over
            for i in range(self.config['WaitForAutoDockTimer']):
                sleep(1)
                if self.jn.ship_state()['status'] == "in_station":
                    # go to top item, select (which should be refuel)
                    self.keys.send('UI_Up', hold=3)
                    self.keys.send('UI_Select')  # Refuel
                    sleep(0.5)
                    self.keys.send('UI_Right')  # Repair
                    self.keys.send('UI_Select')
                    sleep(0.5)
                    self.keys.send('UI_Right')  # Ammo
                    self.keys.send('UI_Select')
                    sleep(0.5)
                    self.keys.send("UI_Left", repeat=2)  # back to fuel
                    self.log_trip_telemetry('dock')
                    return

            self.ap_ckb('log', 'Auto dock timer timed out.')
            logger.warning('Auto dock timer timed out. Aborting Docking.')
            self.log_trip_telemetry('dock')
            raise Exception('Docking failed (Auto dock timer timed out)')

    def is_sun_dead_ahead(self, scr_reg):
        pct = scr_reg.sun_percent(scr_reg.screen)
        lim = float(self.config.get('sun_dead_ahead_pct', getattr(scr_reg, 'sun_dead_ahead_pct', 5.0)))
        if self.debug_overlay:
            self.overlay.overlay_floating_text(
                'sun_pct',
                f'Sun: {pct}% > {lim}% (thr={scr_reg.sun_threshold})',
                50, 120, (0, 255, 0))
            self.overlay.overlay_paint()
        return pct > lim

    def sun_avoid(self, scr_reg, scooping: bool):
        """ Use to orient the ship to not be pointing right at the Sun
        Checks brightness in the region in front of us, if brightness exceeds a threshold
        then will pitch up until below threshold.
        @param scooping: Are we scooping this star?
        @param scr_reg:
        @return:
        """
        logger.debug('align= avoid sun')

        sleep(0.5)

        # close to core the 'sky' is very bright with close stars, if we are pitch due to a non-scoopable star
        #  which is dull red, the star field is 'brighter' than the sun, so our sun avoidance could pitch up
        #  endlessly. So we will have a fail_safe_timeout to kick us out of pitch up if we've pitch past 110 degrees,
        #  but we'll add 3 more second for pad in case the user has a higher pitch rate than the vehicle can do
        fail_safe_timeout = (120/self.pitchrate)+3
        starttime = time.time()

        # if sun in front of us, then keep pitching up until it is below us
        while self.is_sun_dead_ahead(scr_reg):
            self.keys.send('PitchUpButton', state=1)

            # check if we are being interdicted
            interdicted = self.interdiction_check()
            if interdicted:
                # Continue journey after interdiction
                self.set_throttle_0()

            # if we are pitching more than N seconds break, may be in high density area star area (close to core)
            if (time.time()-starttime) > fail_safe_timeout:
                logger.debug('sun avoid failsafe timeout')
                self.bump_telemetry('sun_failsafe')
                print("sun avoid failsafe timeout")
                break

        sleep(0.35)                 # up slightly so not to overheat when scooping
        # Some ships heat up too much and need pitch up a little further
        if self.sunpitchuptime > 0.0:
            sleep(self.sunpitchuptime)
        self.keys.send('PitchUpButton', state=0)

        # Some ships run cool so need to pitch down a little if we are scooping
        if scooping and self.sunpitchuptime < 0.0:
            self.keys.send('PitchDownButton', state=1)
            sleep(-1.0 * self.sunpitchuptime)
            self.keys.send('PitchDownButton', state=0)

    def compass_align(self, scr_reg) -> bool:
        """ Use the compass to find the nav point position when in SC or in space.  Will then perform rotation and
        pitching to put the nav point in the middle of the compass, i.e. target right in front of us.
        @return: True if aligned, else False.
        """
        if not self._is_in_supercruise_or_space():
            logger.error('align=err1, nav_align not in super or space')
            raise Exception('nav_align not in super or space')

        self.ap_ckb('log+vce', 'Compass Align')

        consecutive_misses = 0
        # try multiple times to get aligned.  If the sun is shining on console, this it will be hard to match
        # the vehicle should be positioned with the sun below us via the sun_avoid() routine after a jump
        for ii in range(self.config['NavAlignTries']):
            off = self.get_compass_target_offset()
            if off is None:
                consecutive_misses += 1
                self.bump_telemetry('glare_rolls')
                # Escalate glare recovery: roll → pitch nudge → throttle-0 debug snapshot
                if consecutive_misses == 1:
                    self.ap_ckb('log', 'Unable to detect compass. Rolling to new position.')
                    self.ship_control.roll_clockwise_anticlockwise(90)
                elif consecutive_misses == 2:
                    self.ap_ckb('log', 'Compass still missing. Pitch nudge + roll.')
                    self.ship_control.pitch_up_down(15)
                    self.ship_control.roll_clockwise_anticlockwise(90)
                else:
                    self.ap_ckb('log', 'Compass glare recovery: throttle 0 + snapshot.')
                    self.set_throttle_0()
                    if self.debug_images:
                        try:
                            img = scr_reg.capture_region_percent(self.scr, 'compass')
                            f = get_timestamped_filename('[compass_align] glare_miss', '', 'png')
                            cv2.imwrite(f'{self.debug_image_folder}/{f}', img)
                        except Exception:
                            pass
                    self.ship_control.roll_clockwise_anticlockwise(90)
                    consecutive_misses = 0
                    # Restore SCSpeed50 steering — do not leave plant on Speed0 curves
                    self.set_throttle_50()
                # Only count every other miss as a full NavAlignTries burn when escalating
                if consecutive_misses > 0 and consecutive_misses % 2 == 1 and ii > 0:
                    # refund this try loosely by continuing without consuming extra logic
                    pass
                continue

            consecutive_misses = 0
            if self.speed_demand in ('SCSpeed0', 'Speed0'):
                self.set_throttle_50()
            logger.debug(f"Compass position: yaw: {str(off['yaw'])} pit: {str(off['pit'])}")

            # Reduce the closeness as we are using the target instead of compass
            close = 3.0  # in degrees

            # Check if we are close enough already
            if abs(off['yaw']) < close and abs(off['pit']) < close:
                self.ap_ckb('log', 'Compass Align complete')
                return True

            # Increase the closeness as we are using the compass only
            close = 30.0  # in degrees

            # Roll if the nav point is not directly behind us, or in front of us.
            if ((((-180 + close) < off['yaw'] < (0 - close)) or
                 ((0 + close) < off['yaw'] < (180 - close))) and
                    (((-180 + close) < off['pit'] < (0 - close)) or
                     ((0 + close) < off['pit'] < (180 - close)))):

                # Increase the closeness as we are using the compass only
                close = 8.0  # in degrees

                for i in range(20):
                    # Calc roll time based on nav point location
                    if off is None:
                        self.ap_ckb('log', 'Unable to detect compass.')
                        continue
                    if abs(off['roll']) > close and (180 - abs(off['roll']) > close):
                        # Clear the overlays before moving
                        if self.debug_overlay:
                            self.overlay.overlay_remove_rect('compass')
                            self.overlay.overlay_remove_floating_text('compass')
                            self.overlay.overlay_remove_floating_text('nav')
                            self.overlay.overlay_remove_floating_text('nav_beh')
                            self.overlay.overlay_remove_floating_text('compass_rpy')
                            self.overlay.overlay_paint()

                        off = self.ship_control.roll_clockwise_anticlockwise(off['roll'], auto_tune=self.auto_tune_rpy, cur_deg=off['roll'])
                    else:
                        break

            # Pitch + yaw: simultaneous coarse, then single-axis fine if one remains
            close = 3.0  # in degrees
            compass_gain = max(0.35, min(1.0, float(getattr(self, 'align_command_gain', 0.55))))
            # Coarse compass can use larger pulses than fine target align
            compass_pulse = max(8.0, float(self.config.get('AlignMaxPulseDeg', 3.5) or 3.5) * 4.0)

            for i in range(20):
                if off is None:
                    self.ap_ckb('log', 'Unable to detect compass.')
                    continue
                need_pit = abs(off['pit']) > close
                need_yaw = abs(off['yaw']) > close
                if not need_pit and not need_yaw:
                    break

                if self.debug_overlay:
                    self.overlay.overlay_remove_rect('compass')
                    self.overlay.overlay_remove_floating_text('compass')
                    self.overlay.overlay_remove_floating_text('nav')
                    self.overlay.overlay_remove_floating_text('nav_beh')
                    self.overlay.overlay_remove_floating_text('compass_rpy')
                    self.overlay.overlay_paint()

                def _compass_cmd(err: float) -> float:
                    cmd = err * compass_gain
                    cap = compass_pulse if abs(err) >= 15.0 else min(compass_pulse, max(3.0, abs(err) * 0.7))
                    if abs(cmd) > cap:
                        cmd = cap if cmd > 0 else -cap
                    return cmd

                # Simultaneous only for large coarse errors; near-center use one axis
                # at a time so pitch/yaw don't couple and fight each other.
                both_large = (
                    need_pit and need_yaw
                    and abs(off['pit']) >= 20.0
                    and abs(off['yaw']) >= 20.0
                )
                if both_large:
                    off = self.ship_control.pitch_yaw_simultaneous(
                        _compass_cmd(off['pit']), _compass_cmd(off['yaw'])
                    )
                elif need_pit and (not need_yaw or abs(off['pit']) >= abs(off['yaw'])):
                    cmd = _compass_cmd(off['pit'])
                    off = self.ship_control.pitch_up_down(
                        cmd, auto_tune=self.auto_tune_rpy, cur_deg=off['pit']
                    )
                else:
                    cmd = _compass_cmd(off['yaw'])
                    off = self.ship_control.yaw_right_left(
                        cmd, auto_tune=self.auto_tune_rpy, cur_deg=off['yaw']
                    )

            sleep(.1)
            if off is not None:
                logger.debug(f"Compass position: yaw: {str(off['yaw'])} pit: {str(off['pit'])}")

        # Not aligned
        self.bump_telemetry('align_fail')
        self.ap_ckb('log+vce', 'Compass Align failed - exhausted all retries')
        self.log_trip_telemetry('compass_align')
        return False

    def _is_in_supercruise_or_space(self) -> bool:
        """Check if the ship is in supercruise or normal space using both journal state and status.json flags.
        The status.json flags update faster than the journal reader, so we check both to avoid race conditions.
        @return: True if in SC or Space, else False.
        """
        jn_status = self.jn.ship_state()['status']
        if jn_status == 'in_supercruise' or jn_status == 'in_space':
            return True
        if self.status.get_flag(FlagsSupercruise):
            return True
        if (not self.status.get_flag(FlagsDocked) and not self.status.get_flag(FlagsLanded)
                and not self.status.get_flag(FlagsFsdJump) and not self.status.get_flag(FlagsFsdCharging)):
            return True
        return False

    def mnvr_to_target(self, scr_reg):
        """ Maneuver to Target using compass then target before performing a jump."""
        logger.debug('mnvr_to_target entered')

        if not self._is_in_supercruise_or_space():
            for _ in range(10):
                sleep(0.5)
                if self._is_in_supercruise_or_space():
                    break
            else:
                logger.error('align() not in sc or space')
                raise Exception('align() not in sc or space')

        self.sun_avoid(scr_reg, scooping=False)

        self.set_throttle_50()
        res = self.compass_align(scr_reg)
        # Quick calibrate the compass
        # if res:
        #     self.quick_calibrate_compass()

        self.ap_ckb('log+vce', 'Target Align')
        for i in range(5):
            self.set_throttle_50()
            align_res = self.sc_target_align(scr_reg)
            if align_res == ScTargetAlignReturn.Lost:
                self.set_throttle_50()
                self.compass_align(scr_reg)  # Compass Align

            elif align_res == ScTargetAlignReturn.Failed:
                self.set_throttle_50()
                self.compass_align(scr_reg)

            elif align_res == ScTargetAlignReturn.Found:
                self.set_throttle_100()
                return

            elif align_res == ScTargetAlignReturn.Disengage:
                break

        logger.error('mnvr_to_target failed 5 times')
        raise Exception('mnvr_to_target failed 5 times')

    def sc_target_align(self, scr_reg) -> ScTargetAlignReturn:
        """ Align to the target, monitoring for disengage and obscured.
        @param scr_reg: The screen region class.
        @return: A string detailing the reason for the method return. Current return options:
            'lost': Lost target
            'found': Target found
            'disengage': Disengage text found
        """
        target_align_compass_mult = 3  # Multiplier to close and target_align_inner_lim when using compass for align.
        target_align_pit_off = 0.25  # In deg. To keep the target above the center line (prevent it going down out of view).

        target_pit = target_align_pit_off
        target_yaw = 0.0

        # Base limits — never permanently widen from a single compass frame
        base_outer = float(self.target_align_outer_lim)
        base_inner = float(self.target_align_inner_lim)
        base_pit_off = float(target_align_pit_off)

        off = None
        tar_off1: CompassTargetOffset | None = None

        def _limits_for(raw_off: CompassTargetOffset) -> tuple[float, float, float]:
            if raw_off.get('used_nav'):
                return (
                    base_outer * target_align_compass_mult,
                    base_inner * target_align_compass_mult,
                    base_pit_off * target_align_compass_mult,
                )
            return base_outer, base_inner, base_pit_off

        def _apply_pit_bias(raw_off: CompassTargetOffset) -> CompassTargetOffset:
            _, _, pit_off = _limits_for(raw_off)
            o = raw_off.copy()
            o['pit'] = o['pit'] - pit_off
            return o

        # Try to get the target 5 times before quiting
        for i in range(5):
            tar_off1 = self.get_compass_target_offset()
            if tar_off1:
                off = _apply_pit_bias(tar_off1)
                if off['tar_behind']:
                    self.bump_telemetry('target_lost')
                    self.ap_ckb('log', 'Target is behind us')
                    return ScTargetAlignReturn.Lost
                if tar_off1['tar_occ']:
                    self.bump_telemetry('occluded')
                    self.occluded_reposition(scr_reg)
                    self.ap_ckb('log+vce', 'Target Align')

            if self._sc_disengage_active:
                self.stop_sco_monitoring()
                return ScTargetAlignReturn.Disengage

            if off:
                break

        if tar_off1 is None or off is None:
            logger.debug("sc_target_align not finding target")
            self.bump_telemetry('target_lost')
            self.ap_ckb('log', 'Target Align failed - target not found')
            return ScTargetAlignReturn.Lost

        align_gain = max(0.1, min(1.0, float(getattr(self, 'align_command_gain', 0.55))))
        self_cal = bool(getattr(self, 'align_self_calibrate', False))
        reverse_gain = 0.35
        max_pulse = float(self.config.get('AlignMaxPulseDeg', 3.5) or 3.5)
        max_iters = int(self.config.get('AlignMaxIters', 24) or 24)
        osc_limit = int(self.config.get('AlignOscillateFlips', 3) or 3)
        max_pulse = max(0.75, max_pulse)
        max_iters = max(6, min(max_iters, 60))
        osc_limit = max(2, min(osc_limit, 8))

        pit_flips = 0
        yaw_flips = 0
        prev_pit_sign = 0
        prev_yaw_sign = 0
        iter_n = 0
        sticky_axis: str | None = None  # 'pit' | 'yaw' — finish one axis before switching
        centered_hits = 0

        def _cmd_deg(err: float, gain: float, pulse_cap: float) -> float:
            """Proportional command with hard pulse cap — remeasure between small steps."""
            cmd = err * gain
            if abs(err) < 4.0:
                pulse_cap = min(pulse_cap, max(0.75, abs(err) * 0.55))
            if abs(cmd) > pulse_cap:
                cmd = pulse_cap if cmd > 0 else -pulse_cap
            return cmd

        def _sign(v: float) -> int:
            if v > 0.05:
                return 1
            if v < -0.05:
                return -1
            return 0

        def _handle_axis_overshoot(
            axis: str,
            before_err: float,
            after_off: CompassTargetOffset | None,
            commanded: float,
            allow_learn: bool,
            inner_lim: float,
        ) -> CompassTargetOffset | None:
            """If sign flipped: optional learn + small reverse nudge (never during oscillation)."""
            if after_off is None:
                return None
            after_err = after_off['pit'] if axis == 'pit' else after_off['yaw']
            if not (before_err != 0.0 and after_err != 0.0 and (before_err > 0) != (after_err > 0)):
                return after_off

            if self_cal and allow_learn:
                if axis == 'pit':
                    htime = float(getattr(self.ship_control, 'last_htime_pit', 0.0) or 0.0)
                else:
                    htime = float(getattr(self.ship_control, 'last_htime_yaw', 0.0) or 0.0)
                if htime <= 1e-3:
                    htime = float(getattr(self.ship_control, 'last_htime', 0.0) or 0.0)
                act_ang = abs(before_err - after_err)
                if htime > 1e-3 and act_ang > 0.05:
                    rate = self.ship_control._clamp_axis_rate(
                        act_ang / htime, 'Pitch' if axis == 'pit' else 'Yaw'
                    )
                    logger.info(
                        f"Align overshoot {axis}: before={before_err:.2f} after={after_err:.2f} "
                        f"cmd={commanded:.2f} → rate={rate:.2f} deg/s"
                    )
                    if axis == 'pit':
                        self.ship_control.add_to_pitch_curve(act_ang, rate)
                        self.ship_control.add_to_pitch_curve(abs(commanded), rate)
                    else:
                        self.ship_control.add_to_yaw_curve(act_ang, rate)
                        self.ship_control.add_to_yaw_curve(abs(commanded), rate)
                    self.ship_control.persist_rpy_curves()

            if abs(after_err) > inner_lim and pit_flips < osc_limit and yaw_flips < osc_limit:
                rev = _cmd_deg(after_err, reverse_gain, max_pulse * 0.5)
                if abs(rev) < 0.2:
                    return after_off
                logger.debug(f"Align reverse-correct {axis}: {rev:.2f}")
                if axis == 'pit':
                    self.ship_control.pitch_up_down(
                        rev, auto_tune=False, cur_deg=after_err, sense=False
                    )
                else:
                    self.ship_control.yaw_right_left(
                        rev, auto_tune=False, cur_deg=after_err, sense=False
                    )
                rem = self.get_compass_target_offset()
                if rem:
                    return _apply_pit_bias(rem)
            return after_off

        # Align until within band (2-frame confirm). Entry uses outer lim; after the
        # first correction we tighten to inner lim (same hysteresis as before).
        while True:
            _, inner_lim, _ = _limits_for(off)
            exit_lim = base_outer if iter_n == 0 else inner_lim
            # Compass-only readings keep the widened exit tolerance
            if off.get('used_nav'):
                exit_lim = exit_lim * target_align_compass_mult if iter_n == 0 else inner_lim

            if abs(off['yaw']) <= exit_lim and abs(off['pit']) <= exit_lim:
                centered_hits += 1
                if centered_hits >= 2:
                    return ScTargetAlignReturn.Found
                sleep(0.12)
                rem = self.get_compass_target_offset()
                if rem is None:
                    return ScTargetAlignReturn.Lost
                if rem.get('tar_behind'):
                    return ScTargetAlignReturn.Lost
                off = _apply_pit_bias(rem)
                continue
            centered_hits = 0

            # Don't steer while a cockpit panel/map has focus — sensing and keys fight the UI
            if self.status.get_gui_focus() != GuiFocusNoFocus:
                logger.debug('sc_target_align: GuiFocus not cockpit — pausing')
                sleep(0.25)
                if self._sc_disengage_active:
                    self.stop_sco_monitoring()
                    return ScTargetAlignReturn.Disengage
                rem = self.get_compass_target_offset()
                if rem is None:
                    return ScTargetAlignReturn.Lost
                off = _apply_pit_bias(rem)
                continue

            iter_n += 1
            if iter_n > max_iters:
                logger.warning(
                    f"sc_target_align: max iters ({max_iters}) — not centered "
                    f"pit={off['pit']:.2f} yaw={off['yaw']:.2f}"
                )
                self.ap_ckb('log', 'Target Align: failed to center (max steps)')
                self.bump_telemetry('align_fail')
                return ScTargetAlignReturn.Failed

            if self.debug_overlay:
                self.overlay.overlay_remove_rect('compass')
                self.overlay.overlay_remove_floating_text('compass')
                self.overlay.overlay_remove_floating_text('nav')
                self.overlay.overlay_remove_floating_text('nav_beh')
                self.overlay.overlay_remove_floating_text('compass_rpy')
                self.overlay.overlay_remove_rect('target')
                self.overlay.overlay_remove_floating_text('target')
                self.overlay.overlay_remove_floating_text('target_occ')
                self.overlay.overlay_remove_floating_text('target_rpy')
                self.overlay.overlay_paint()

            ps = _sign(off['pit'])
            ys = _sign(off['yaw'])
            if prev_pit_sign and ps and ps != prev_pit_sign:
                pit_flips += 1
            elif ps == prev_pit_sign:
                pit_flips = max(0, pit_flips - 1)
            if prev_yaw_sign and ys and ys != prev_yaw_sign:
                yaw_flips += 1
            elif ys == prev_yaw_sign:
                yaw_flips = max(0, yaw_flips - 1)
            if ps:
                prev_pit_sign = ps
            if ys:
                prev_yaw_sign = ys

            step_gain = align_gain
            step_pulse = max_pulse
            oscillating = pit_flips >= osc_limit or yaw_flips >= osc_limit
            if oscillating:
                step_gain = max(0.2, align_gain * 0.4)
                step_pulse = max(0.75, max_pulse * 0.4)
                logger.info(
                    f"Align oscillation (pit_flips={pit_flips} yaw_flips={yaw_flips}) — "
                    f"damping gain={step_gain:.2f} pulse={step_pulse:.2f}"
                )
                self.ap_ckb('log', 'Target Align: damping overcorrection')
                # Stay at 50% — throttle 0 changes the plant and adds more thrash
                sleep(0.35)
                if max(pit_flips, yaw_flips) >= osc_limit + 2:
                    if abs(off['pit']) < inner_lim * 4 and abs(off['yaw']) < inner_lim * 4:
                        self.ap_ckb('log', 'Target Align: breaking overcorrection loop (near enough)')
                        return ScTargetAlignReturn.Found
                    self.ap_ckb('log', 'Target Align: failed to center (oscillation)')
                    self.bump_telemetry('align_fail')
                    return ScTargetAlignReturn.Failed

            need_pit = abs(off['pit']) > exit_lim
            need_yaw = abs(off['yaw']) > exit_lim

            # Axis stickiness: finish the active axis before switching (unless other is much worse)
            if sticky_axis == 'pit' and need_pit and abs(off['yaw']) < abs(off['pit']) * 1.8:
                do_pit = True
            elif sticky_axis == 'yaw' and need_yaw and abs(off['pit']) < abs(off['yaw']) * 1.8:
                do_pit = False
            else:
                do_pit = need_pit and (not need_yaw or abs(off['pit']) >= abs(off['yaw']))
            if do_pit and need_pit:
                sticky_axis = 'pit'
            elif need_yaw:
                sticky_axis = 'yaw'
                do_pit = False
            else:
                sticky_axis = None
                continue

            logger.debug(
                f"sc_target_align before: pit={off['pit']:.2f} yaw={off['yaw']:.2f} "
                f"axis={sticky_axis} gain={step_gain:.2f} iter={iter_n}"
            )

            moved_axis = sticky_axis
            before_err = off['pit'] if do_pit else off['yaw']
            cmd = _cmd_deg(before_err, step_gain, step_pulse)
            if do_pit:
                self.ship_control.pitch_up_down(
                    cmd,
                    auto_tune=self.auto_tune_rpy and not oscillating,
                    cur_deg=before_err,
                    sense=False,
                )
            else:
                self.ship_control.yaw_right_left(
                    cmd,
                    auto_tune=self.auto_tune_rpy and not oscillating,
                    cur_deg=before_err,
                    sense=False,
                )

            # Single remasure after the pulse (avoid double ML inference)
            tar_off2 = self.get_compass_target_offset()
            if tar_off2 is None:
                logger.debug("sc_target_align lost target")
                self.bump_telemetry('target_lost')
                self.ap_ckb('log', 'Target Align failed - lost target.')
                return ScTargetAlignReturn.Lost
            if tar_off2.get('tar_behind'):
                self.bump_telemetry('target_lost')
                self.ap_ckb('log', 'Target is behind us')
                return ScTargetAlignReturn.Lost

            off = _apply_pit_bias(tar_off2)
            off = _handle_axis_overshoot(
                moved_axis, before_err, off, cmd, allow_learn=not oscillating, inner_lim=inner_lim
            ) or off

            if tar_off2.get('tar_occ'):
                self.bump_telemetry('occluded')
                self.occluded_reposition(scr_reg)
                self.ap_ckb('log+vce', 'Target Align')
                sticky_axis = None

            if self._sc_disengage_active:
                self.stop_sco_monitoring()
                return ScTargetAlignReturn.Disengage

            # Clear stickiness once that axis is inside the band
            if sticky_axis == 'pit' and abs(off['pit']) <= inner_lim:
                sticky_axis = None
            elif sticky_axis == 'yaw' and abs(off['yaw']) <= inner_lim:
                sticky_axis = None

    def occluded_reposition(self, scr_reg):
        """ Reposition when the target is occluded by a planet or other.
        Pitch direction is chosen from current compass/target bearing; fly-away time is configurable.
        Aborts early if the target becomes unoccluded.
        """
        self.ap_ckb('log+vce', 'Target occluded, repositioning.')
        fly_time = float(self.config.get('occluded_fly_time', 15.0))

        # Choose pitch direction from current offset (pitch toward clearing occlusion)
        pitch_dir = -90.0
        off = self.get_compass_target_offset()
        if off is not None:
            # If target/nav is above center, pitch down; if below, pitch up first
            if off.get('pit', 0) < 0:
                pitch_dir = 90.0
            else:
                pitch_dir = -90.0

        self.set_throttle_0()
        self.ship_control.pitch_up_down(pitch_dir)

        # Speed away, polling for unoccluded target
        self.set_throttle_100()
        start = time.time()
        while (time.time() - start) < fly_time:
            sleep(1.0)
            check = self.get_compass_target_offset()
            if check and check.get('used_tar') and not check.get('tar_occ') and not check.get('tar_behind'):
                self.ap_ckb('log', 'Target unoccluded during reposition; aborting fly-away early.')
                break

        self.set_throttle_0()
        self.ship_control.pitch_up_down(-pitch_dir)
        self.compass_align(scr_reg)
        self.set_throttle_50()

    def honk(self):
        # Do the Discovery Scan (Honk)

        if self.status.get_flag(FlagsAnalysisMode):
            if self.config['DSSButton'] == 'Primary':
                logger.debug('position=scanning')
                self.keys.send('PrimaryFire', state=1)
            else:
                logger.debug('position=scanning')
                self.keys.send('SecondaryFire', state=1)

            sleep(7)  # roughly 6 seconds for DSS

            # stop pressing the Scanner button
            if self.config['DSSButton'] == 'Primary':
                logger.debug('position=scanning complete')
                self.keys.send('PrimaryFire', state=0)
            else:
                logger.debug('position=scanning complete')
                self.keys.send('SecondaryFire', state=0)
        else:
            self.ap_ckb('log', 'Not in analysis mode. Skipping discovery scan (honk).')

    def logout(self):
        """ Performs menu action to log out of game """
        self.update_ap_status("Logout")
        self.keys.send_key('Down', SCANCODE["Key_Escape"])
        sleep(0.5)
        self.keys.send_key('Up', SCANCODE["Key_Escape"])
        sleep(0.5)
        self.keys.send('UI_Up')
        sleep(0.5)
        self.keys.send('UI_Select')
        sleep(0.5)
        self.keys.send('UI_Select')
        sleep(0.5)
        self.update_ap_status("Idle")

    def position(self, scr_reg, did_refuel=True):
        """ Position() happens after a refuel and performs
            - accelerate past sun
            - perform Discovery scan
            - perform fss (if enabled)
        @param scr_reg:
        @param did_refuel:
        @return:
        """
        logger.debug('position')
        add_time = 12

        self.set_throttle_100()

        self.vce.say("Passing star")

        # Need time to move past Sun, account for slowed ship if refueled
        pause_time = add_time
        if self.config["EnableRandomness"]:
            pause_time = pause_time+random.randint(0, 3)
        # need time to get away from the Sun so heat will dissipate before we use FSD
        if self.sleep_check_interdiction(pause_time):
            self.set_throttle_100()

        if self.config["ElwScannerEnable"]:
            self.fss_detect_elw(scr_reg)
            if self.config["EnableRandomness"]:
                self.sleep_check_interdiction(random.randint(0, 3))
            self.sleep_check_interdiction(3)
        else:
            # since not doing FSS, need to give a little more time to get away from Sun, for heat
            self.sleep_check_interdiction(5)

        self.vce.say("Maneuvering")

        logger.debug('position=complete')
        return True

    def jump(self, scr_reg):
        """ jump() happens after we are aligned to Target
        TODO: nees to check for Thargoid interdiction and their wave that would shut us down,
        if thargoid, then we wait until reboot and continue on.. go back into FSD and align
        @param scr_reg:
        @return:
        """
        logger.debug('jump')

        self.vce.say("Frameshift Jump")

        # Stop SCO monitoring
        self.stop_sco_monitoring()

        jump_tries = self.config['JumpTries']
        for i in range(jump_tries):

            logger.debug('jump= try:'+str(i))
            if not self._is_in_supercruise_or_space():
                logger.error('Not ready to FSD jump. jump=err1')
                raise Exception('not ready to jump')
            sleep(0.5)
            logger.debug('jump= start fsd')

            # Initiate FSD Jump
            self.keys.send('HyperSuperCombination')

            # Charge / jump waits are long — poll interdiction while waiting
            if self.interdiction_check():
                self.mnvr_to_target(scr_reg)
                continue

            res = self.status.wait_for_flag_on(FlagsFsdCharging, 5)
            if not res:
                logger.error('FSD failed to charge.')
                if self.interdiction_check():
                    self.mnvr_to_target(scr_reg)
                continue

            # Up to ~30s charging — slice with interdiction polls
            jump_started = False
            charge_end = time.time() + 30.0
            while time.time() < charge_end:
                if self.interdiction_check():
                    self.mnvr_to_target(scr_reg)
                    break
                if self.status.get_flag(FlagsFsdJump):
                    jump_started = True
                    break
                sleep(0.25)
            else:
                jump_started = self.status.get_flag(FlagsFsdJump)

            if not jump_started:
                logger.warning('FSD failure to start jump timeout.')
                self.mnvr_to_target(scr_reg)  # attempt realign to target
                continue

            logger.debug('jump= in jump')
            # Wait for jump to complete (long) — keep watching interdiction on drop
            jump_done = False
            jump_end = time.time() + 360.0
            while time.time() < jump_end:
                if not self.status.get_flag(FlagsFsdJump):
                    jump_done = True
                    break
                # Being Interdicted mid-hyperspace is rare; still poll
                if self.status.get_flag(FlagsBeingInterdicted):
                    self.interdiction_check()
                sleep(0.5)
            if not jump_done:
                logger.error('FSD failure to complete jump timeout.')
                continue

            logger.debug('jump= speed 0')
            self.jump_cnt = self.jump_cnt+1
            self.set_throttle_0(repeat=3)  # Let's be triply sure that we set speed to 0% :)
            self.sleep_check_interdiction(1.0)  # stabilize + catch post-drop interdict
            logger.debug('jump=complete')

            # Start SCO monitoring ready when we drop back to SC.
            self.start_sco_monitoring()

            # We completed the jump
            return True

        logger.error(f'FSD Jump failed {jump_tries} times. jump=err2')
        raise Exception("FSD Jump failure")

        # a set of convience routes to pitch, rotate by specified degress

    def refuel(self, scr_reg):
        """ Check if refueling needed, ensure correct start type. """
        # TODO delete this once refuel_new is proven.
        # Check if we have a fuel scoop
        has_fuel_scoop = self.jn.ship_state()['has_fuel_scoop']

        logger.debug('refuel')
        scoopable_stars = ['F', 'O', 'G', 'K', 'B', 'A', 'M']

        if self.jn.ship_state()['status'] != 'in_supercruise':
            logger.error('refuel=err1')
            return False

        is_star_scoopable = self.jn.ship_state()['star_class'] in scoopable_stars

        # if the sun is not scoopable, then set a low low threshold so we can pick up the dull red
        # sun types.  Since we won't scoop it doesn't matter how much we pitch up
        # if scoopable we know white/yellow stars are bright, so set higher threshold, this will allow us to
        #  mast out the galaxy edge (which is bright) and not pitch up too much and avoid scooping
        if is_star_scoopable == False or not has_fuel_scoop:
            scr_reg.set_sun_threshold(25)
        else:
            scr_reg.set_sun_threshold(self.config['SunBrightThreshold'])

        # Lets avoid the sun, shall we
        self.vce.say("Avoiding star")
        self.update_ap_status("Avoiding star")
        self.ap_ckb('log', 'Avoiding star')
        self.sun_avoid(scr_reg, scooping=True)

        if self.jn.ship_state()['fuel_percent'] < self.config['RefuelThreshold'] and is_star_scoopable and has_fuel_scoop:
            logger.debug('refuel= start refuel')
            self.vce.say("Refueling")
            self.ap_ckb('log', 'Refueling')
            self.update_ap_status("Refueling")

            # mnvr into position
            self.set_throttle_100()
            sleep(5)
            self.set_throttle_50()
            sleep(1.7)
            self.set_throttle_0(repeat=3)

            self.refuel_cnt += 1

            # The log will not reflect a FuelScoop until first 5 tons filled, then every 5 tons until complete
            # if we don't scoop first 5 tons with 40 sec break, since not scooping or not fast enough or not at all, then abort
            startime = time.time()
            while not self.jn.ship_state()['is_scooping'] and not self.jn.ship_state()['fuel_percent'] == 100:
                # check if we are being interdicted
                interdicted = self.interdiction_check()
                if interdicted:
                    # Continue journey after interdiction
                    self.set_throttle_0()

                if (time.time() - startime) > int(self.config['FuelScoopTimeOut']):
                    self.vce.say("Refueling abort, insufficient scooping")
                    return False

            logger.debug('refuel= wait for refuel')

            # We started fueling, so lets give it another timeout period to fuel up
            startime = time.time()
            while not self.jn.ship_state()['fuel_percent'] == 100:
                # check if we are being interdicted
                interdicted = self.interdiction_check()
                if interdicted:
                    # Continue journey after interdiction
                    self.set_throttle_0()

                if ((time.time()-startime) > int(self.config['FuelScoopTimeOut'])):
                    self.vce.say("Refueling abort, insufficient scooping")
                    return True
                sleep(1)

            logger.debug('refuel=complete')
            return True

        elif is_star_scoopable == False:
            self.ap_ckb('log', 'Skip refuel - not a fuel star')
            logger.debug('refuel= needed, unsuitable star')
            self.ship_control.pitch_up_down(20)
            return False

        elif self.jn.ship_state()['fuel_percent'] >= self.config['RefuelThreshold']:
            self.ap_ckb('log', 'Skip refuel - fuel level okay')
            logger.debug('refuel= not needed')
            return False

        elif not has_fuel_scoop:
            self.ap_ckb('log', 'Skip refuel - no fuel scoop fitted')
            logger.debug('No fuel scoop fitted.')
            self.ship_control.pitch_up_down(20)
            return False

        else:
            self.ship_control.pitch_up_down(15)  # if not refueling pitch up somemore so we won't heat up
            return False

    def refuel_new(self, scr_reg):
        """ Check if refueling needed, ensure correct start type. """
        # Check if we have a fuel scoop
        has_fuel_scoop = self.jn.ship_state()['has_fuel_scoop']

        logger.debug('refuel')
        scoopable_stars = ['F', 'O', 'G', 'K', 'B', 'A', 'M']

        if self.jn.ship_state()['status'] != 'in_supercruise':
            logger.error('refuel=err1')
            return False

        is_star_scoopable = self.jn.ship_state()['star_class'] in scoopable_stars

        # if the sun is not scoopable, then set a low low threshold so we can pick up the dull red
        # sun types.  Since we won't scoop it doesn't matter how much we pitch up
        # if scoopable we know white/yellow stars are bright, so set higher threshold, this will allow us to
        #  mast out the galaxy edge (which is bright) and not pitch up too much and avoid scooping
        if is_star_scoopable == False or not has_fuel_scoop:
            scr_reg.set_sun_threshold(25)
        else:
            scr_reg.set_sun_threshold(self.config['SunBrightThreshold'])

        # Conditions to avoid refueling
        avoid_star = False
        if not is_star_scoopable:
            self.ap_ckb('log', 'Skip refuel - not a fuel star')
            avoid_star = True

        elif (self.jn.ship_state()['fuel_percent'] == 100 or
                self.jn.ship_state()['fuel_percent'] >= self.config['RefuelThreshold']):
            self.ap_ckb('log', 'Skip refuel - fuel level okay')
            avoid_star = True

        elif not has_fuel_scoop:
            self.ap_ckb('log', 'Skip refuel - no fuel scoop fitted')
            avoid_star = True

        # Check if we are avoiding this star
        if avoid_star:
            # Let's avoid the star, shall we
            self.update_ap_status("Avoiding star")
            self.ap_ckb('log+vce', 'Avoiding star')

            # Avoid star
            self.sun_avoid(scr_reg, scooping=False)
            # Move and additional 20 deg up to avoid scooping
            self.ship_control.pitch_up_down(20)
            return False

        # Continue refueling operation
        self.ap_ckb('log+vce', 'Preparing for refuel')
        self.update_ap_status("Preparing for refuel")
        # Avoid star
        self.sun_avoid(scr_reg, scooping=True)

        # mnvr into position
        self.set_throttle_100()
        sleep(5)
        self.set_throttle_50()
        sleep(1.7)
        self.set_throttle_0(repeat=3)

        self.refuel_cnt += 1

        # The log will not reflect a FuelScoop until first 5 tons filled, then every 5 tons until complete. If we
        # don't scoop first 5 tons with 40 sec break, since not scooping or not fast enough or not at all, then abort.
        startime = time.time()
        while not self.status.get_flag(FlagsScoopingFuel):
            # check if we are being interdicted
            interdicted = self.interdiction_check()
            if interdicted:
                # Continue journey after interdiction
                self.set_throttle_0()

            if (time.time() - startime) > int(self.config['FuelScoopTimeOut']):
                self.vce.say("Refueling abort, insufficient scooping")
                # Always pitch clear of the star even on scoop start timeout
                self.ship_control.pitch_up_down(20)
                return False

        logger.debug('refuel=refueling')
        self.ap_ckb('log+vce', 'Refueling')
        self.update_ap_status("Refueling")

        # We started fueling, so lets give it another timeout period to fuel up
        startime = time.time()
        while not self.jn.ship_state()['fuel_percent'] == 100:
            # check if we are being interdicted
            interdicted = self.interdiction_check()
            if interdicted:
                # Continue journey after interdiction
                self.set_throttle_0()

            if (time.time() - startime) > int(self.config['FuelScoopTimeOut']):
                self.vce.say("Refueling abort, insufficient scooping")
                self.ship_control.pitch_up_down(20)
                return True

            if not self.status.get_flag(FlagsScoopingFuel):
                self.ap_ckb('log', 'Fuel scooping Ended')
                self.ship_control.pitch_up_down(20)
                return True
            sleep(1)

        self.ap_ckb('log', 'Refueling complete')
        self.ship_control.pitch_up_down(20)
        return True

    def waypoint_undock_seq(self, engage_sc: bool = True):
        """Undock / leave pad.

        When engage_sc=True (default): wait for Auto Launch clear (ADC), then boost into SC
        as before — used when destination is already selected.

        When engage_sc=False: undock and return immediately so the caller can select the
        next destination while ADC flies the ship out. Caller must later call
        _wait_autolaunch_clear() then sc_engage(). Fleet carriers and planet-surface
        takeoffs always complete the full departure (no Auto Launch banner to wait on).
        """
        self.update_ap_status("Executing Undocking/Launch")

        # Store current location (on planet or in space)
        on_planet = self.status.get_flag(FlagsHasLatLong)
        on_orbital_construction_site = self.jn.ship_state()['exp_station_type'] == StationType.SpaceConstructionDepot
        fleet_carrier = self.jn.ship_state()['exp_station_type'] == StationType.FleetCarrier
        squadron_fleet_carrier = self.jn.ship_state()['exp_station_type'] == StationType.SquadronCarrier
        starport_outpost = not on_planet and not on_orbital_construction_site and not fleet_carrier and not squadron_fleet_carrier

        # Carriers / surface takeoff have no ADC banner — always finish departure here
        if fleet_carrier or squadron_fleet_carrier:
            engage_sc = True

        # Leave starport or planetary port
        if not on_planet:
            # Check that we are docked
            if self.status.get_flag(FlagsDocked):
                # Check if we have an advanced docking computer
                if not self.jn.ship_state()['has_adv_dock_comp']:
                    self.ap_ckb('log', "Unable to undock. Advanced Docking Computer not fitted.")
                    logger.warning('Unable to undock. Advanced Docking Computer not fitted.')
                    raise Exception('Unable to undock. Advanced Docking Computer not fitted.')

                # Undock from station
                self.undock()

                # Wait until Status clears Docked (do not rely on Music/journal alone — FC can hang)
                if not self._wait_undock_complete():
                    self.ap_ckb('log', 'Undock wait timed out; Status still reports docked.')
                    raise Exception('Undock failed (timeout waiting for FlagsDocked clear)')

                # Starports/outposts/OC: optionally defer Auto Launch wait so dest can be selected
                # while ADC is flying us out
                if (starport_outpost or on_orbital_construction_site) and not engage_sc:
                    self.set_throttle_0()
                    self.update_ap_status("Undocked — Auto Launch in progress")
                    self.ap_ckb('log', 'Undocked; selecting destination while Auto Launch runs')
                    logger.info('Undock: deferred Auto Launch wait / SC engage for destination select')
                    return

                # Starports/outposts/OC: let ADC finish auto-launch before any boost
                if starport_outpost or on_orbital_construction_site:
                    self._wait_autolaunch_clear()

                # If we are on a Fleet Carrier/Squadron Carrier we will pitch up 90 deg and fly away to avoid planet
                if fleet_carrier or squadron_fleet_carrier:
                    self.ap_ckb('log+vce', 'Maneuvering')
                    # The pitch rates are defined in SC, not normal flights, so bump this up a bit
                    self.ship_control.pitch_up_down(self.config['FCDepartureAngle'])

                    self.update_ap_status("Undock Complete, accelerating")

                    # Engage Supercruise
                    self.sc_engage(True)

                    # Wait the configured time before continuing
                    self.ap_ckb('log', 'Flying for configured FC departure time.')
                    sleep(self.config['FCDepartureTime'])

                # If we are on an Orbital Construction Site we will need to pitch up 90 deg to avoid crashes
                if on_orbital_construction_site:
                    self.ap_ckb('log+vce', 'Maneuvering')
                    # The pitch rates are defined in SC, not normal flights, so bump this up a bit
                    self.ship_control.pitch_up_down(self.config['OCDepartureAngle'])

                if starport_outpost or on_orbital_construction_site:
                    # In space (launched from starport or outpost etc.) OR construction site
                    self.update_ap_status("Undock Complete, accelerating")

                    # Engage Supercruise (boost only after auto-launch clear above)
                    self.sc_engage(True)

        elif on_planet:
            # Check if we are on a landing pad (docked), or landed on the planet surface
            if self.status.get_flag(FlagsDocked):
                # We are on a landing pad (docked)
                # Check if we have an advanced docking computer
                if not self.jn.ship_state()['has_adv_dock_comp']:
                    self.ap_ckb('log', "Unable to undock. Advanced Docking Computer not fitted.")
                    logger.warning('Unable to undock. Advanced Docking Computer not fitted.')
                    raise Exception('Unable to undock. Advanced Docking Computer not fitted.')

                # Undock from port
                self.undock()

                # Wait until Status clears Docked (do not rely on Music/journal alone)
                if not self._wait_undock_complete():
                    self.ap_ckb('log', 'Undock wait timed out; Status still reports docked.')
                    raise Exception('Undock failed (timeout waiting for FlagsDocked clear)')

                if not engage_sc:
                    # Defer Auto Launch wait so destination can be selected while ADC flies
                    self.set_throttle_0()
                    self.update_ap_status("Undocked — Auto Launch in progress")
                    self.ap_ckb('log', 'Undocked; selecting destination while Auto Launch runs')
                    logger.info('Undock (planet pad): deferred Auto Launch wait / SC engage')
                    return

                # Planetary ports also use ADC auto-launch out of the pad/slot
                self._wait_autolaunch_clear()
                self.update_ap_status("Undock Complete, accelerating")

            elif self.status.get_flag(FlagsLanded):
                # We are on planet surface (not docked at planet landing pad)
                # Hold UP for takeoff — always complete full departure
                engage_sc = True
                self.keys.send('UpThrustButton', hold=6)
                self.keys.send('LandingGearToggle')
                self.update_ap_status("Takeoff Complete, accelerating")

            if not engage_sc:
                return

            # Undocked or off the surface, so leave planet
            self.set_throttle_50()
            # Wait for throttle to take effect.
            sleep(2.0)

            # The pitch rates are defined in SC, not normal flights, so bump this up a bit
            self.ship_control.pitch_up_down(90)

            # Engage Supercruise
            self.sc_engage(True)

            # Enable SCO. If SCO not fitted, this will do nothing.
            self.keys.send('UseBoostJuice')

            # Wait until out of orbit.
            res = self.status.wait_for_flag_off(FlagsHasLatLong, timeout=60)  # This takes too long to update
            # TODO - wait_for_flag_off(FlagsHasLatLong) takes too long when SCO is active and sends us far from the
            #  planet which is not useful when we are doing exobiology stuff and want to go back to the planet.
            #  The below tries to help do this, but is not very effective. Maybe another flag would be useful?
            # dly = self.config['PlanetDepartureSCOTime']
            # if dly > 0.0:
            #     sleep(dly)

            # TODO - do we need to check if we never leave orbit?

            # Disable SCO. If SCO not fitted, this will do nothing.
            self.keys.send('UseBoostJuice')

    def sc_engage(self, boost: bool) -> bool:
        """ Engages supercruise, then returns us to 50% speed, unless we are in SC already.
        """
        # Check if we are already in SC
        if self.status.get_flag(FlagsSupercruise):
            # Start SCO monitoring
            self.start_sco_monitoring()
            return True

        self.set_throttle_100()
        engage_timeout = float(self.config.get('SupercruiseEngageTimeout', 90.0) or 90.0)

        # While Mass Locked, keep boosting (bounded — never spin forever in the slot).
        mass_start = time.time()
        while self.status.get_flag(FlagsFsdMassLocked):
            if self.terminate or getattr(self, '_interdiction_abort', False):
                self.keys.release_all_keys()
                return False
            if (time.time() - mass_start) >= engage_timeout:
                logger.error(
                    f'sc_engage: still MassLocked after {engage_timeout}s — aborting boost'
                )
                self.set_throttle_0()
                self.ap_ckb('log+vce', 'Mass locked — cannot engage supercruise')
                return False
            if boost:
                self.keys.send('UseBoostJuice')
            sleep(1)

        # Engage Supercruise
        self.keys.send('Supercruise')

        # Start SCO monitoring
        self.start_sco_monitoring()

        # Wait for jump to supercruise, keep boosting.
        jump_start = time.time()
        while not self.status.get_flag(FlagsFsdJump):
            if self.terminate or getattr(self, '_interdiction_abort', False):
                self.keys.release_all_keys()
                return False
            if (time.time() - jump_start) >= engage_timeout:
                logger.error(
                    f'sc_engage: FSD jump not started after {engage_timeout}s'
                )
                self.set_throttle_0()
                self.ap_ckb('log+vce', 'Supercruise engage timed out')
                return False
            if self.status.get_flag(FlagsSupercruise):
                break
            if boost:
                self.keys.send('UseBoostJuice')
            sleep(1)

        # Wait for supercruise
        self.status.wait_for_flag_on(FlagsSupercruise, timeout=30)

        # Revert to 50%
        self.set_throttle_50()

        return True

    def waypoint_assist(self, keys, scr_reg):
        """ Processes the waypoints, performing jumps and sc assist if going to a station
        also can then perform trades if specific in the waypoints file."""
        self.waypoint.waypoint_assist(keys, scr_reg)

    def jump_to_system(self, scr_reg) -> bool:
        """ Jumps to the currently targeted system. Returns True if we successfully travel there, else False. """
        # Disabled the below because when docking, after a system was selected, the status file did not update, so the
        # current status was never updated.
        # # Current in game destination
        # status = self.status.get_cleaned_data()
        # destination_body = status['Destination_Body']  # The body number (0 for prim star)
        # destination_name = status['Destination_Name']  # The system/body/station/settlement name
        #
        # # Check we have a route and that we have a destination to a star (body 0).
        # # We can have one without the other.
        # if destination_body != 0 or destination_name == "":
        #     self.ap_ckb('log', "A valid destination system is not selected.")
        #     return False

        # Check if the current nav route is to the target system
        last_nav_route_sys = self.nav_route.get_last_system().upper()
        if last_nav_route_sys == '':
            self.ap_ckb('log', "A valid destination system is not selected.")
            return False

        # if we are starting the waypoint docked at a station, we need to undock first
        if self.status.get_flag(FlagsDocked) or self.status.get_flag(FlagsLanded):
            self.waypoint_undock_seq()

        # Ensure we are in supercruise
        self.sc_engage(False)

        # Route sent...  FSD Assist to that destination
        fin = self.fsd_assist(scr_reg)
        if fin == FSDAssistReturn.Failed:
            return False

        return True

    def supercruise_to_station(self, scr_reg, station_name: str) -> bool:
        """ Supercruise to the specified target, which may be a station, FC, body, signal source, etc.
        Returns True if we travel successfully travel there, else False. """
        # If waypoint file has a Station Name associated then attempt targeting it
        self.update_ap_status(f"Targeting Station: {station_name}")
        # res = self.nav_panel.lock_destination(station_name)
        # if not res:
        #    return False

        # if we are starting the waypoint docked at a station, we need to undock first
        if self.status.get_flag(FlagsDocked) or self.status.get_flag(FlagsLanded):
            self.waypoint_undock_seq()

        use_sca = bool(self.jn.ship_state().get('has_supercruise_assist'))
        if use_sca:
            # Arm game SCA if not already (OCR path usually did this; bookmarks may not).
            # engage_supercruise_assist early-outs when already armed — do not re-open Nav
            # on a locked '< NAME >' row (that opens Unlock and clears the destination).
            if not self.nav_panel.engage_supercruise_assist(station_name, stop_for_list=True):
                self.ap_ckb('log', "Could not select Supercruise Assist — using custom SC Assist")
                use_sca = False
            if use_sca:
                self.ap_ckb('log', f" - Station: {station_name} (built-in Supercruise Assist)")
                self.update_ap_status(f"SCA to Station: {station_name}")
                return self.sc_assist_native(scr_reg, station_name)

        # Ensure we are in supercruise
        self.sc_engage(False)

        # Successful targeting of Station, lets go to it
        sleep(3)  # Wait for compass to stop flashing blue!
        if self.have_destination(scr_reg):
            self.ap_ckb('log', " - Station: " + station_name)
            self.update_ap_status(f"SC to Station: {station_name}")
            self.sc_assist(scr_reg)
        else:
            self.ap_ckb('log', f" - Could not target station: {station_name}")
            return False

        return True

    def sc_assist_native(self, scr_reg, station_name: str, do_docking: bool = True) -> bool:
        """Travel to a station using the game's Supercruise Assist module.

        Aligns first, engages SC at 50% so SCA can activate, then waits for arrival.
        On interdiction: submit/boost/re-SC, re-select SCA from Nav, realign, continue waiting.
        Falls back to custom sc_assist if compass/target is missing after arming SCA.
        """
        logger.debug("Entered sc_assist_native")
        self.ship_control.goto_cockpit_view()
        self.jn.ship_state()['interdicted'] = False
        self._sc_disengage_active = False

        # Already dropped next to target
        in_sc = bool(self.status.get_flag(FlagsSupercruise))
        mass_locked = bool(self.status.get_flag(FlagsFsdMassLocked))
        if (
            do_docking
            and (not in_sc)
            and (not self.status.get_flag(FlagsDocked))
            and mass_locked
            and self.jn.ship_state().get('status') == 'in_space'
        ):
            self.ap_ckb('log', 'Already at destination drop — starting docking procedure')
            self.set_throttle_0()
            self.dock()
            self.ap_ckb('log+vce', "Docking complete, refueled, repaired and re-armed")
            self.update_ap_status("Docking Complete")
            self.log_trip_telemetry('sc_assist_native')
            return True

        # Align before supercruise / so SCA can enter the blue zone
        sleep(1.5)  # compass settle after destination select
        if not self.have_destination(scr_reg):
            self.ap_ckb('log', "Native SCA: compass not found — falling back to custom SC Assist")
            if not self.status.get_flag(FlagsSupercruise):
                self.sc_engage(False)
            if self.have_destination(scr_reg):
                self.sc_assist(scr_reg, do_docking=do_docking)
                return True
            return False

        self.set_throttle_50()
        self.update_ap_status("Align for SCA")
        self.compass_align(scr_reg)
        self.ap_ckb('log+vce', 'Target Align')
        self.sc_target_align(scr_reg)

        if not self.status.get_flag(FlagsSupercruise):
            self.sc_engage(False)
        else:
            self.start_sco_monitoring()
            self.set_throttle_50()

        # Give SCA a moment to latch (aligned + 50% throttle)
        for _ in range(10):
            if self.status.get_flag2(Flags2SupercruiseAssistActive):
                break
            sleep(0.3)
        if self.status.get_flag2(Flags2SupercruiseAssistActive):
            self.ap_ckb('log+vce', "Supercruise Assist active — waiting for arrival")
        else:
            self.ap_ckb('log', "Supercruise Assist flag not set yet — waiting (keep 50% throttle)")

        self.update_ap_status(f"SCA wait: {station_name}")
        arrived = False
        align_failed = False

        while True:
            sleep(0.25)

            if self._sc_disengage_active:
                logger.info('sc_assist_native: disengage latched — dock handoff')
                self.stop_sco_monitoring()
                self.set_throttle_0()
                arrived = True
                break

            if self.status.get_flag(FlagsDocked) or self.status.get_flag(FlagsLanded):
                arrived = True
                break

            if self.status.get_flag2(Flags2GlideMode):
                logger.debug("sc_assist_native: gliding")
                self.status.wait_for_flag2_off(Flags2GlideMode, 30)
                arrived = True
                break

            if self.status.get_flag(FlagsSupercruise) or self.jn.ship_state()['status'] == 'in_supercruise':
                # Interdiction only interrupts the wait
                if self.interdiction_check():
                    self.ap_ckb('log', "Re-arming Supercruise Assist after interdiction")
                    self.nav_panel.clear_sca_armed()
                    if not self.nav_panel.engage_supercruise_assist(station_name, stop_for_list=True):
                        self.ap_ckb('log', "Could not re-select SCA — falling back to custom SC Assist")
                        self.sc_assist(scr_reg, do_docking=do_docking)
                        return True
                    self.set_throttle_50()
                    if self.have_destination(scr_reg):
                        self.compass_align(scr_reg)
                        self.sc_target_align(scr_reg)
                    self.start_sco_monitoring()
                    self.update_ap_status(f"SCA wait: {station_name}")
                continue

            # Left supercruise without disengage latch
            if self.status.get_flag(FlagsFsdMassLocked) and self.jn.ship_state().get('status') == 'in_space':
                arrived = True
                break

            logger.debug("sc_assist_native: left supercruise unexpectedly")
            align_failed = True
            break

        try:
            if arrived and do_docking and not align_failed:
                sleep(4)
                skip_docking = False
                if not self.jn.ship_state()['has_adv_dock_comp'] and not self.jn.ship_state()['has_std_dock_comp']:
                    self.ap_ckb('log', "Skipping docking. No Docking Computer fitted.")
                    skip_docking = True

                drop_type = self.jn.ship_state().get('SupercruiseDestinationDrop_type')
                if drop_type is not None:
                    if (str(drop_type).startswith("$USS_Type")
                            or "-class Cropper" in str(drop_type)
                            or "-class Hauler" in str(drop_type)
                            or "-class Reformatory" in str(drop_type)
                            or "-class Researcher" in str(drop_type)
                            or "-class Surveyor" in str(drop_type)
                            or "-class Traveller" in str(drop_type)
                            or "-class Tanker" in str(drop_type)):
                        self.ap_ckb('log', "Skipping docking. No docking privilege at MegaShips.")
                        skip_docking = True

                if not skip_docking and not self.status.get_flag(FlagsDocked):
                    self.dock()
                    self.ap_ckb('log+vce', "Docking complete, refueled, repaired and re-armed")
                    self.update_ap_status("Docking Complete")
                else:
                    self.set_throttle_0()
            elif align_failed:
                self.vce.say("Exiting Supercruise, setting throttle to zero")
                self.set_throttle_0()
                self.ap_ckb('log', "Supercruise dropped, terminating native SCA wait")
                return False
            else:
                self.set_throttle_0()
        finally:
            self._sc_disengage_active = False
            self.stop_sco_monitoring()

        self.log_trip_telemetry('sc_assist_native')
        self.ap_ckb('log+vce', "Supercruise Assist complete")
        return True

    def fsd_assist(self, scr_reg) -> FSDAssistReturn:
        """ FSD Route Assist. Jumps repeatedly to the destination system then returns.
        @return: True when arrived in system and no in-system target exists. False when
        arrived in system and an in-system target does exist."""
        # TODO - can we enable this? Seems like a better way
        # nav_route_parser = NavRouteParser()
        logger.debug('self.jn.ship_state='+str(self.jn.ship_state()))

        starttime = time.time()
        starttime -= 20  # to account for first instance not doing positioning

        # TODO - can we enable this? Seems like a better way
        # if nav_route_parser.get_last_system() is not None:
        if self.jn.ship_state()['target']:
            # if we are starting the waypoint docked at a station, we need to undock first
            if self.status.get_flag(FlagsDocked) or self.status.get_flag(FlagsLanded):
                self.update_overlay()
                self.waypoint_undock_seq()

        # If we are already in supercruise (e.g. manual restart), check if the sun is ahead
        # and perform the same post-jump sequence: refuel (which includes sun_avoid with
        # correct brightness threshold), then position to fly past the star
        # TODO - Add this to SC Assist and Waypoint Assist?
        if self._is_in_supercruise_or_space() and self.is_sun_dead_ahead(scr_reg):
            refueled = self.refuel_new(scr_reg)
            self.update_ap_status("Maneuvering")
            self.position(scr_reg, refueled)

        # Keep jumping as long as there is a system to jump to.
        # TODO - can we enable this? Seems like a better way
        # while nav_route_parser.get_last_system() is not None:
        while self.jn.ship_state()['target']:
            self.update_overlay()

            # Background monitor may have escaped — re-align before next jump
            if self.interdiction_check():
                self.set_throttle_50()

            if self.jn.ship_state()['status'] == 'in_space' or self.jn.ship_state()['status'] == 'in_supercruise':
                self.update_ap_status("Align")

                self.mnvr_to_target(scr_reg)
                if self.interdiction_check():
                    continue

                self.update_ap_status("Jump")

                self.jump(scr_reg)

                # update jump counters
                self.total_dist_jumped += self.jn.ship_state()['dist_jumped']
                self.total_jumps = self.jump_cnt + self.jn.ship_state()['jumps_remains']
                
                # reset, upon next Jump the Journal will be updated again, unless last jump,
                # so we need to clear this out
                
                self.jn.ship_state()['jumps_remains'] = 0

                avg_time_jump = (time.time()-starttime) / self.jump_cnt

                self._eta = (self.total_jumps - self.jump_cnt) * avg_time_jump
                self._str_eta = strfdelta(tdelta=self._eta, inputtype='seconds')

                self.update_overlay()

                self.ap_ckb('jumpcount', "Dist: {:,.1f}".format(self.total_dist_jumped)+"ly" +
                            "  Jumps: {}of{}".format(self.jump_cnt, self.total_jumps)+"  @{}s/j".format(int(avg_time_jump)) +
                            "  Fu#: "+str(self.refuel_cnt) + " ETA: "+self._str_eta)
                self.ap_ckb('log', 'ETA (to System): '+self._str_eta)

                # Do the Discovery Scan (Honk)
                self.honk_thread = threading.Thread(target=self.honk, daemon=True)
                self.honk_thread.start()

                # Rotate destination to roughly the top if we have a destination
                # Should make it easier to get to the destination the other side of the star
                off = self.get_compass_target_offset()
                if off:
                    self.ship_control.roll_clockwise_anticlockwise(off['roll'], auto_tune=self.auto_tune_rpy, cur_deg=off['roll'])

                # Refuel
                refueled = self.refuel_new(scr_reg)

                self.update_ap_status("Maneuvering")

                self.position(scr_reg, refueled)

                if self.jn.ship_state()['fuel_percent'] < self.config['FuelThreasholdAbortAP']:
                    self.ap_ckb('log', "AP Aborting, low fuel")
                    self.vce.say("AP Aborting, low fuel")
                    return FSDAssistReturn.Failed

        sleep(2)  # wait until screen stabilizes from possible last positioning

        # if there is no destination defined, we are done
        if not self.have_destination(scr_reg):
            self.set_throttle_0()
            self.ap_ckb('log+vce', f"Destination reached, distance jumped:"+str(int(self.total_dist_jumped))+" lightyears")
            if self.config["AutomaticLogout"]:
                sleep(5)
                self.logout()
            return FSDAssistReturn.Complete
        # else there is a destination in System, so let jump over to SC Assist
        else:
            self.set_throttle_100()
            self.ap_ckb('log+vce', f"System reached, preparing for supercruise")
            sleep(1)
            return FSDAssistReturn.Partial

    def sc_assist(self, scr_reg, do_docking=True):
        """ Supercruise Assist loop to travel to target in system and perform autodock.
        """
        logger.debug("Entered sc_assist")

        # Goto cockpit view
        self.ship_control.goto_cockpit_view()

        align_failed = False
        # see if we have a compass up, if so then we have a target
        if not self.have_destination(scr_reg):
            self.ap_ckb('log', "Quiting SC Assist - Compass not found. Rotate ship and try again.")
            logger.debug("Quiting sc_assist - compass not found")
            return
        # else:
        #     # Quick calibrate the compass
        #     self.quick_calibrate_compass()

        # if we are starting the waypoint docked at a station or landed, we need to undock/takeoff first
        if self.status.get_flag(FlagsDocked) or self.status.get_flag(FlagsLanded):
            self.update_overlay()
            self.waypoint_undock_seq()

        # Already dropped in normal space next to the target (e.g. waypoint retry after a
        # successful drop that skipped dock). Do NOT sc_engage at 100% into the station.
        in_sc = bool(self.status.get_flag(FlagsSupercruise))
        mass_locked = bool(self.status.get_flag(FlagsFsdMassLocked))
        if (
            do_docking
            and (not in_sc)
            and (not self.status.get_flag(FlagsDocked))
            and mass_locked
            and self.jn.ship_state().get('status') == 'in_space'
        ):
            logger.info(
                'sc_assist: already in normal space and MassLocked — '
                'skipping SC engage, running dock()'
            )
            self.ap_ckb('log', 'Already at destination drop — starting docking procedure')
            self.set_throttle_0()
            self._sc_disengage_active = False
            self.dock()
            self.ap_ckb('log+vce', "Docking complete, refueled, repaired and re-armed")
            self.update_ap_status("Docking Complete")
            self.log_trip_telemetry('sc_assist')
            self.ap_ckb('log+vce', "Supercruise Assist complete")
            return

        # Ensure we are in supercruise
        self.sc_engage(False)
        self.jn.ship_state()['interdicted'] = False

        # Ensure we are 50%, don't want the loop of shame
        # Align Nav to target
        self.set_throttle_50()
        res = self.compass_align(scr_reg)  # Compass Align

        self.ap_ckb('log+vce', 'Target Align')
        self.set_throttle_50()
        align_res = self.sc_target_align(scr_reg)

        # Loop forever keeping tight align to target, until we get SC Disengage popup
        while True:
            sleep(0.05)

            # Disengage latch first — never keep aligning after a successful drop.
            # (SCO thread used to clear this latch on SC exit, racing us into align_failed.)
            if self._sc_disengage_active:
                logger.info('sc_assist: disengage latched — dropping to dock handoff')
                self.stop_sco_monitoring()
                self.set_throttle_0()
                break

            if (self.jn.ship_state()['status'] == 'in_supercruise'
                    or self.status.get_flag(FlagsSupercruise)):
                # Pause if player opened a panel — don't fight UI with pitch/yaw
                if self.status.get_gui_focus() != GuiFocusNoFocus:
                    sleep(0.25)
                    continue

                # Align and stay on target. If false is returned, we have lost the target behind us.
                # self.set_speed_50()
                align_res = self.sc_target_align(scr_reg)
                if align_res == ScTargetAlignReturn.Lost:
                    # Coast while polling for reacquisition (not a blind fixed sleep)
                    coast = float(self.config.get('lost_coast_time', 10.0))
                    self.set_throttle_50()
                    self.ap_ckb('log', 'Target lost — coasting and watching for reacquire')
                    t0 = time.time()
                    while (time.time() - t0) < coast:
                        if self._sc_disengage_active:
                            break
                        if self.status.get_gui_focus() != GuiFocusNoFocus:
                            sleep(0.2)
                            continue
                        if not (self.jn.ship_state()['status'] == 'in_supercruise'
                                or self.status.get_flag(FlagsSupercruise)):
                            break
                        check = self.get_compass_target_offset()
                        if check and not check.get('tar_behind'):
                            self.ap_ckb('log', 'Target reacquired during coast')
                            break
                        sleep(0.2)
                    if self._sc_disengage_active:
                        break
                    self.set_throttle_50()
                    self.compass_align(scr_reg)  # Compass Align

                elif align_res == ScTargetAlignReturn.Failed:
                    # Could not center — brief settle then compass realign, don't pretend Found
                    self.ap_ckb('log', 'Target Align failed — compass realign')
                    self.set_throttle_50()
                    sleep(0.5)
                    self.compass_align(scr_reg)

                elif align_res == ScTargetAlignReturn.Found:
                    # Already centered — poll less aggressively than 50ms to cut ML thrash
                    sleep(0.20)

                elif align_res == ScTargetAlignReturn.Disengage:
                    break

            elif self.status.get_flag2(Flags2GlideMode):
                # Gliding - wait to complete
                logger.debug("Gliding")
                self.status.wait_for_flag2_off(Flags2GlideMode, 30)
                break
            else:
                # Dropped from SC without a disengage latch — treat as failure
                logger.debug("No longer in supercruise")
                align_failed = True
                break

            # check if we are being interdicted
            interdicted = self.interdiction_check()
            if interdicted:
                # Continue journey after interdiction
                self.set_throttle_50()
                self.compass_align(scr_reg)  # realign with station

        # if no error, we must have gotten disengage
        try:
            if not align_failed and do_docking:
                sleep(4)  # wait for the journal to catch up

                # Check if this is a target we cannot dock at
                skip_docking = False
                if not self.jn.ship_state()['has_adv_dock_comp'] and not self.jn.ship_state()['has_std_dock_comp']:
                    self.ap_ckb('log', "Skipping docking. No Docking Computer fitted.")
                    skip_docking = True

                if not self.jn.ship_state()['SupercruiseDestinationDrop_type'] is None:
                    if (self.jn.ship_state()['SupercruiseDestinationDrop_type'].startswith("$USS_Type")
                            # Bulk Cruisers
                            or "-class Cropper" in self.jn.ship_state()['SupercruiseDestinationDrop_type']
                            or "-class Hauler" in self.jn.ship_state()['SupercruiseDestinationDrop_type']
                            or "-class Reformatory" in self.jn.ship_state()['SupercruiseDestinationDrop_type']
                            or "-class Researcher" in self.jn.ship_state()['SupercruiseDestinationDrop_type']
                            or "-class Surveyor" in self.jn.ship_state()['SupercruiseDestinationDrop_type']
                            or "-class Traveller" in self.jn.ship_state()['SupercruiseDestinationDrop_type']
                            or "-class Tanker" in self.jn.ship_state()['SupercruiseDestinationDrop_type']):
                        self.ap_ckb('log', "Skipping docking. No docking privilege at MegaShips.")
                        skip_docking = True

                if not skip_docking:
                    # go into docking sequence
                    self.dock()
                    self.ap_ckb('log+vce', "Docking complete, refueled, repaired and re-armed")
                    self.update_ap_status("Docking Complete")
                else:
                    self.set_throttle_0()
            else:
                self.vce.say("Exiting Supercruise, setting throttle to zero")
                self.set_throttle_0()  # make sure we don't continue to land
                self.ap_ckb('log', "Supercruise dropped, terminating SC Assist")
        finally:
            self._sc_disengage_active = False
            self.stop_sco_monitoring()

        self.log_trip_telemetry('sc_assist')
        self.ap_ckb('log+vce', "Supercruise Assist complete")

    def robigo_assist(self):
        self.robigo.loop(self)

    # Simply monitor for Shields down so we can boost away or our fighter got destroyed
    # and thus redeploy another one
    def afk_combat_loop(self):
        while True:
            if not self.afk_combat.check_shields_up():
                set_focus_elite_window()
                self.vce.say("Shields down, evading")
                self.afk_combat.evade()
                # after supercruise the menu is reset to top
                self.afk_combat.launch_fighter()  # at new location launch fighter
                break

            if self.afk_combat.check_fighter_destroyed():
                set_focus_elite_window()
                self.vce.say("Fighter Destroyed, redeploying")
                self.afk_combat.launch_fighter()  # assuming two fighter bays

        self.vce.say("Terminating AFK Combat Assist")

    def dss_assist(self):
        while True:
            sleep(0.5)
            if self.jn.ship_state()['status'] == 'in_supercruise':
                cur_star_system = self.jn.ship_state()['cur_star_system']
                if cur_star_system != self._prev_star_system:
                    self.update_ap_status("DSS Scan")
                    self.ap_ckb('log', 'DSS Scan: '+cur_star_system)
                    set_focus_elite_window()
                    self.honk()
                    self._prev_star_system = cur_star_system
                    self.update_ap_status("Idle")

    def single_waypoint_assist(self):
        """ Travel to a system or station or both."""
        if self._single_waypoint_system == "" and self._single_waypoint_station == "":
            return False

        if self._single_waypoint_system != "":
            self.ap_ckb('log+vce', f"Targeting system {self._single_waypoint_system}.")
            # Select destination in galaxy map based on name
            res = self.galaxy_map.set_gal_map_destination_text(self, self._single_waypoint_system, self.jn.ship_state)
            if res:
                self.ap_ckb('log', f"System has been targeted.")
            else:
                self.ap_ckb('log+vce', f"Unable to target {self._single_waypoint_system} in Galaxy Map.")
                return False

            # Jump to destination
            res = self.jump_to_system(self.scrReg)
            if res is False:
                return False

        if self._single_waypoint_station != "":
            use_sca = bool(self.jn.ship_state().get('has_supercruise_assist'))
            if use_sca:
                self.ap_ckb('log', f"Nav Panel: selecting Supercruise Assist for {self._single_waypoint_station}")
            res = self.nav_panel.target_station(
                self._single_waypoint_station, use_supercruise_assist=use_sca
            )
            if not res:
               return False

            res = self.supercruise_to_station(self.scrReg, self._single_waypoint_station)
            if res is False:
                return False

    def ctype_async_raise(self, thread_obj, exception):
        """ Raising an exception to the engine loop thread, so we can terminate its execution
        if thread was in a sleep, the exception seems to not be delivered
        @param thread_obj:
        @param exception:
        @return:
        """
        found = False
        target_tid = 0
        for tid, tobj in threading._active.items():
            if tobj is thread_obj:
                found = True
                target_tid = tid
                break

        if not found:
            # Thread already exited, nothing to interrupt
            return

        ret = ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_long(target_tid),
                                                         ctypes.py_object(exception))
        # ref: http://docs.python.org/c-api/init.html#PyThreadState_SetAsyncExc
        if ret == 0:
            raise ValueError("Invalid thread ID")
        elif ret > 1:
            # Huh? Why would we notify more than one threads?
            # Because we punch a hole into C level interpreter.
            # So it is better to clean up the mess.
            ctypes.pythonapi.PyThreadState_SetAsyncExc(target_tid, 0)
            raise SystemError("PyThreadState_SetAsyncExc failed")

    #
    # Setter routines for state variables
    #
    def set_fsd_assist(self, enable=True):
        if not enable and self.fsd_assist_enabled:
            if self.ap_thread is not None and self.ap_thread.is_alive():
                self.ctype_async_raise(self.ap_thread, EDAP_Interrupt)
        self.fsd_assist_enabled = enable
        self.update_overlay()

    def set_sc_assist(self, enable=True):
        if not enable and self.sc_assist_enabled:
            if self.ap_thread is not None and self.ap_thread.is_alive():
                self.ctype_async_raise(self.ap_thread, EDAP_Interrupt)
        self.sc_assist_enabled = enable
        self.update_overlay()

    def set_waypoint_assist(self, enable=True):
        if not enable and self.waypoint_assist_enabled:
            if self.ap_thread is not None and self.ap_thread.is_alive():
                self.ctype_async_raise(self.ap_thread, EDAP_Interrupt)
        self.waypoint_assist_enabled = enable
        self.update_overlay()

    def set_trade_loop_assist(self, enable=True):
        """Run the loaded trade_loop.json waypoints (Nav Panel OCR station targeting)."""
        if not enable and self.trade_loop_assist_enabled:
            if self.ap_thread is not None and self.ap_thread.is_alive():
                self.ctype_async_raise(self.ap_thread, EDAP_Interrupt)
        self.trade_loop_assist_enabled = enable
        self.update_overlay()

    def ensure_trade_loop_waypoints(self, filepath: str = './waypoints/trade_loop.json') -> bool:
        """Load trade_loop.json if present; return True when waypoints are ready."""
        import os
        if not os.path.exists(filepath):
            self.ap_ckb('log', f'Trade Loop Assist: missing {filepath}. Apply a loop on the Trade Loops tab first.')
            return False
        ok = self.waypoint.load_waypoint_file(filepath)
        if not ok:
            self.ap_ckb('log', f'Trade Loop Assist: failed to load {filepath}')
            return False
        self.config['WaypointFilepath'] = filepath
        # Clear completed so REPEAT loops can run again after a previous pass
        for key, wp in self.waypoint.waypoints.items():
            if key == 'GlobalShoppingList':
                continue
            if isinstance(wp, dict) and 'Completed' in wp:
                wp['Completed'] = False
        self.waypoint.write_waypoints(data=None, filename=filepath)
        # Resume mid-loop from Cargo.json (e.g. already holding outbound → start at sell WP)
        self.waypoint.sync_trade_loop_from_cargo(filepath)
        return True

    def set_powerplay_reinforce_assist(self, enable=True):
        """Run powerplay_reinforce.json waypoints (collect → deliver via Power Contact)."""
        if not enable and self.powerplay_reinforce_assist_enabled:
            if self.ap_thread is not None and self.ap_thread.is_alive():
                self.ctype_async_raise(self.ap_thread, EDAP_Interrupt)
        self.powerplay_reinforce_assist_enabled = enable
        self.update_overlay()

    def ensure_powerplay_reinforce_waypoints(
        self, filepath: str = './waypoints/powerplay_reinforce.json'
    ) -> bool:
        """Load powerplay_reinforce.json; resume deliver WP if cargo already holds R commodity."""
        import os
        if not os.path.exists(filepath):
            self.ap_ckb(
                'log',
                f'Powerplay Reinforce Assist: missing {filepath}. '
                'Apply a loop on the Powerplay tab first.',
            )
            return False
        ok = self.waypoint.load_waypoint_file(filepath)
        if not ok:
            self.ap_ckb('log', f'Powerplay Reinforce Assist: failed to load {filepath}')
            return False
        self.config['WaypointFilepath'] = filepath
        for key, wp in self.waypoint.waypoints.items():
            if key == 'GlobalShoppingList':
                continue
            if isinstance(wp, dict) and 'Completed' in wp:
                wp['Completed'] = False
        self.waypoint.write_waypoints(data=None, filename=filepath)
        self.waypoint.sync_trade_loop_from_cargo(filepath)
        return True

    def set_robigo_assist(self, enable=True):
        if not enable and self.robigo_assist_enabled:
            if self.ap_thread is not None and self.ap_thread.is_alive():
                self.ctype_async_raise(self.ap_thread, EDAP_Interrupt)
        self.robigo_assist_enabled = enable
        self.update_overlay()

    def set_afk_combat_assist(self, enable=True):
        if not enable and self.afk_combat_assist_enabled:
            if self.ap_thread is not None and self.ap_thread.is_alive():
                self.ctype_async_raise(self.ap_thread, EDAP_Interrupt)
        self.afk_combat_assist_enabled = enable
        self.update_overlay()

    def set_dss_assist(self, enable=True):
        if not enable and self.dss_assist_enabled:
            if self.ap_thread is not None and self.ap_thread.is_alive():
                self.ctype_async_raise(self.ap_thread, EDAP_Interrupt)
        self.dss_assist_enabled = enable
        self.update_overlay()

    def set_single_waypoint_assist(self, system: str, station: str, enable=True):
        if not enable and self.single_waypoint_enabled:
            if self.ap_thread is not None and self.ap_thread.is_alive():
                self.ctype_async_raise(self.ap_thread, EDAP_Interrupt)
        self._single_waypoint_system = system
        self._single_waypoint_station = station
        self.single_waypoint_enabled = enable
        self.update_overlay()

    def test_nav_find_station(self, station_name: str, lock: bool = False) -> bool:
        """Debug/test: open Nav Panel Navigation tab and scroll/OCR for station_name.

        @param station_name: Exact station name as shown in the nav list (OCR fuzzy-matched).
        @param lock: If True, also UI_Select twice to lock destination (same as lock_destination).
        @return: True if the station row was found (and locked when requested).
        """
        name = (station_name or '').strip()
        if not name:
            self.ap_ckb('log', 'Nav Find Station Test: enter a station name first.')
            return False

        self.ap_ckb('log+vce', f'Nav Find Station Test: looking for {name}')
        self.update_ap_status(f'Nav find: {name}')
        opened = self.nav_panel.show_navigation_tab()
        if not opened:
            self.ap_ckb('log', 'Nav Find Station Test: failed to open Navigation tab.')
            return False

        found = self.nav_panel.find_destination_in_list(name)
        if found and lock:
            self.keys.send('UI_Select', repeat=2)
            self.ap_ckb('log', f'Nav Find Station Test: locked {name}')
        elif found:
            self.ap_ckb('log', f'Nav Find Station Test: found {name} (not locked)')
        else:
            self.ap_ckb('log', f'Nav Find Station Test: did not find {name}')

        self.nav_panel.hide_panel()
        self.update_ap_status('Idle')
        return found

    def set_dock_assist(self, enable=True):
        """Enable/disable docking-only test assist."""
        if not enable and self.dock_assist_enabled:
            if self.ap_thread is not None and self.ap_thread.is_alive():
                self.ctype_async_raise(self.ap_thread, EDAP_Interrupt)
        self.dock_assist_enabled = enable
        self.update_overlay()

    def dock_assist(self):
        """Run only the docking procedure for testing (assumes already in normal space near station)."""
        self.update_ap_status("Dock Assist")
        self.ap_ckb('log+vce', 'Starting Dock Assist (docking procedure only)')

        if not self.jn.ship_state()['has_adv_dock_comp'] and not self.jn.ship_state()['has_std_dock_comp']:
            self.ap_ckb('log', 'Dock Assist aborted: no Docking Computer fitted.')
            return

        if self.status.get_flag(FlagsDocked) or self.status.get_flag(FlagsLanded):
            self.ap_ckb('log', 'Dock Assist aborted: already docked/landed.')
            return

        # Focus game and run the existing dock sequence (approach timing + OCR request + autodock wait)
        set_focus_elite_window()
        self.ship_control.goto_cockpit_view()
        self.dock()
        self.ap_ckb('log+vce', 'Dock Assist complete')

    def set_buy_commodities_assist(self, enable=True, commodity: str = '', qty: int = 1):
        """Enable/disable buy-commodities-only test assist."""
        if not enable and self.buy_commodities_assist_enabled:
            if self.ap_thread is not None and self.ap_thread.is_alive():
                self.ctype_async_raise(self.ap_thread, EDAP_Interrupt)
        if enable:
            self._buy_test_commodity = (commodity or '').strip()
            try:
                self._buy_test_qty = max(1, int(qty))
            except (TypeError, ValueError):
                self._buy_test_qty = 1
        self.buy_commodities_assist_enabled = enable
        self.update_overlay()

    def buy_commodities_assist(self):
        """Open Commodities Market and buy one commodity — for Debug/Test only. Must be docked."""
        from time import sleep as _sleep

        self.update_ap_status("Buy Commodities Test")
        name = self._buy_test_commodity
        qty = self._buy_test_qty
        self.ap_ckb('log+vce', f'Starting Buy Commodities Test: {qty} x {name}')

        if not name:
            self.ap_ckb('log', 'Buy Commodities Test aborted: no commodity name.')
            return

        if not (self.status.get_flag(FlagsDocked) or self.status.get_flag(FlagsLanded)):
            self.ap_ckb('log', 'Buy Commodities Test aborted: not docked.')
            return

        services = self.jn.ship_state().get('StationServices')
        if services is not None and 'commodities' not in services:
            self.ap_ckb('log', 'Buy Commodities Test aborted: no commodities market here.')
            return

        set_focus_elite_window()
        market_parser = self.waypoint.market_parser
        market_time_old = ''
        data = market_parser.force_reread()
        if data is not None:
            market_time_old = data.get('timestamp', '')

        opened = self.stn_svcs_in_ship.goto_commodities_market()
        if not opened:
            self.ap_ckb('log', 'Buy Commodities Test failed: could not open Commodities Market.')
            return

        self.ap_ckb('log+vce', 'Downloading commodities data from market.')
        cur_station = (self.jn.ship_state().get('cur_station') or '').upper()
        timeout = float(self.config.get('MarketDownloadTimeout', 45.0))
        if not market_parser.wait_for_update(
            old_timestamp=market_time_old,
            timeout=timeout,
            expected_station=cur_station,
        ):
            self.ap_ckb('log', 'Buy Commodities Test failed: Market.json did not update in time.')
            return

        cargo_capacity = self.jn.ship_state().get('cargo_capacity') or 0
        curr_cargo_qty = int(self.status.get_cleaned_data().get('Cargo') or 0)
        free_cargo = max(0, cargo_capacity - curr_cargo_qty)
        self.ap_ckb('log', f'Free cargo: {free_cargo} (capacity {cargo_capacity})')
        if free_cargo <= 0:
            self.ap_ckb('log', 'Buy Commodities Test aborted: no free cargo space.')
            return

        self.stn_svcs_in_ship.commodities_market.select_buy(self.keys)
        result, bought = self.stn_svcs_in_ship.commodities_market.buy_commodity(
            self.keys, name, qty, free_cargo
        )
        self.ap_ckb('log+vce', f'Buy Commodities Test done: bought {bought} of {name} (ok={result})')
        _sleep(1.0)
        self.ship_control.goto_cockpit_view()

    def set_sell_commodities_assist(self, enable=True, commodity: str = '', qty: int = 1):
        """Enable/disable sell-commodities-only test assist."""
        if not enable and self.sell_commodities_assist_enabled:
            if self.ap_thread is not None and self.ap_thread.is_alive():
                self.ctype_async_raise(self.ap_thread, EDAP_Interrupt)
        if enable:
            self._sell_test_commodity = (commodity or '').strip()
            try:
                self._sell_test_qty = max(1, int(qty))
            except (TypeError, ValueError):
                self._sell_test_qty = 1
        self.sell_commodities_assist_enabled = enable
        self.update_overlay()

    def sell_commodities_assist(self):
        """Open Commodities Market and sell one commodity — for Debug/Test only. Must be docked."""
        from time import sleep as _sleep

        self.update_ap_status("Sell Commodities Test")
        name = self._sell_test_commodity
        qty = self._sell_test_qty
        self.ap_ckb('log+vce', f'Starting Sell Commodities Test: {qty} x {name}')

        if not name:
            self.ap_ckb('log', 'Sell Commodities Test aborted: no commodity name.')
            return

        if not (self.status.get_flag(FlagsDocked) or self.status.get_flag(FlagsLanded)):
            self.ap_ckb('log', 'Sell Commodities Test aborted: not docked.')
            return

        services = self.jn.ship_state().get('StationServices')
        if services is not None and 'commodities' not in services:
            self.ap_ckb('log', 'Sell Commodities Test aborted: no commodities market here.')
            return

        set_focus_elite_window()
        market_parser = self.waypoint.market_parser
        cargo_parser = self.waypoint.cargo_parser
        market_time_old = ''
        data = market_parser.force_reread()
        if data is not None:
            market_time_old = data.get('timestamp', '')

        opened = self.stn_svcs_in_ship.goto_commodities_market()
        if not opened:
            self.ap_ckb('log', 'Sell Commodities Test failed: could not open Commodities Market.')
            return

        self.ap_ckb('log+vce', 'Downloading commodities data from market.')
        cur_station = (self.jn.ship_state().get('cur_station') or '').upper()
        timeout = float(self.config.get('MarketDownloadTimeout', 45.0))
        if not market_parser.wait_for_update(
            old_timestamp=market_time_old,
            timeout=timeout,
            expected_station=cur_station,
        ):
            self.ap_ckb('log', 'Sell Commodities Test failed: Market.json did not update in time.')
            return

        cargo_parser.get_cargo_data()
        cargo_item = cargo_parser.get_item(name)
        if cargo_item is None:
            self.ap_ckb('log', f'Sell Commodities Test aborted: no {name} in cargo.')
            return

        self.stn_svcs_in_ship.commodities_market.select_sell(self.keys)
        result, sold = self.stn_svcs_in_ship.commodities_market.sell_commodity(
            self.keys, name, qty, cargo_parser
        )
        self.ap_ckb('log+vce', f'Sell Commodities Test done: sold {sold} of {name} (ok={result})')
        _sleep(1.0)
        self.ship_control.goto_cockpit_view()

    def set_cv_view(self, enable=True, x=0, y=0):
        self.cv_view = enable
        self.config['Enable_CV_View'] = int(self.cv_view)  # update the config
        self.update_config()  # save the config
        if enable:
            self.cv_view_x = x
            self.cv_view_y = y
        else:
            cv2.destroyAllWindows()
            cv2.waitKey(50)

    def set_randomness(self, enable=False):
        self.config["EnableRandomness"] = enable

    def set_activate_elite_eachkey(self, enable=False):
        self.config["ActivateEliteEachKey"] = enable

    def set_automatic_logout(self, enable=False):
        self.config["AutomaticLogout"] = enable

    def set_overlay(self, enable=False):
        self.config["OverlayTextEnable"] = enable
        self._overlay_last_snapshot = None
        if enable:
            self.update_overlay()
        else:
            self.overlay.overlay_clear()
            self.overlay.overlay_paint()

    def set_voice(self, enable=False):
        if enable:
            self.vce.set_on()
        else:
            self.vce.set_off()

    def set_fss_scan(self, enable=False):
        self.config["ElwScannerEnable"] = enable

    def set_log_error(self, enable=False):
        self.config["LogDEBUG"] = False
        self.config["LogINFO"] = False
        logger.setLevel(logging.ERROR)

    def set_log_debug(self, enable=False):
        self.config["LogDEBUG"] = True
        self.config["LogINFO"] = False
        logger.setLevel(logging.DEBUG)

    def set_log_info(self, enable=False):
        self.config["LogDEBUG"] = False
        self.config["LogINFO"] = True
        logger.setLevel(logging.INFO)

    def quit(self):
        """ quit() is important to call to clean up, if we don't terminate the threads we created the AP will
        hang on exit have then kill python exec.
        @return:
        """
        self.keys.release_all_keys()
        if self.vce != None:
            self.vce.quit()
        if self.overlay != None:
            self.overlay.overlay_quit()
        self.terminate = True

    def engine_loop(self):
        """
        This function will execute in its own thread and will loop forever until the self.terminate flag is set
        @return:
        """
        while not self.terminate:
            # TODO - Remove these show compass/target all the time
            if self.debug_show_compass_overlay:
                self.get_nav_offset(self.scrReg)
            if self.debug_show_target_overlay:
                self.get_target_offset(self.scrReg, True)

            # TODO - Enable for test
            # self.start_sco_monitoring()

            # Ship calibration functions
            if self.ship_tst_roll_enabled:
                self.ship_control.ship_calibrate_roll()
                self.ship_tst_roll_enabled = False
            if self.ship_tst_pitch_enabled:
                self.ship_control.ship_calibrate_pitch()
                self.ship_tst_pitch_enabled = False
            if self.ship_tst_yaw_enabled:
                self.ship_control.ship_calibrate_yaw()
                self.ship_tst_yaw_enabled = False

            if self.fsd_assist_enabled:
                logger.debug("Running fsd_assist")
                set_focus_elite_window()
                self.update_overlay()
                self.jump_cnt = 0
                self.refuel_cnt = 0
                self.total_dist_jumped = 0
                self.total_jumps = 0
                fin = True
                self.start_interdiction_monitoring()
                # could be deep in call tree when user disables FSD, so need to trap that exception
                try:
                    fin = self.fsd_assist(self.scrReg)
                except EDAP_Interrupt:
                    logger.debug("Caught stop exception")
                    self.keys.release_all_keys()
                except Exception as e:
                    logger.debug("FSD Assist trapped generic:"+str(e))
                    print("Trapped generic:"+str(e))
                    traceback.print_exc()
                finally:
                    self.stop_interdiction_monitoring()

                self.stop_sco_monitoring()
                self.fsd_assist_enabled = False
                self.ap_ckb('fsd_stop')
                self.update_overlay()

                # if fsd_assist returned false then we are not finished, meaning we have an in system target
                # defined.  So lets enable Supercruise assist to get us there
                # Note: this is tricky, in normal FSD jumps the target is pretty much on the other side of Sun
                #  when we arrive, but not so when we are in the final system
                if fin == FSDAssistReturn.Partial:
                    self.ap_ckb("sc_start")

                # drop all out debug windows
                # cv2.destroyAllWindows()
                # cv2.waitKey(10)

            elif self.sc_assist_enabled:
                logger.debug("Running sc_assist")
                set_focus_elite_window()
                self.update_overlay()
                self.start_interdiction_monitoring()
                try:
                    self.update_ap_status("SC to Target")
                    self.sc_assist(self.scrReg)
                except EDAP_Interrupt:
                    logger.debug("Caught stop exception")
                    self.keys.release_all_keys()
                except Exception as e:
                    print("Trapped generic:"+str(e))
                    logger.debug("SC Assist trapped generic:"+str(e))
                    traceback.print_exc()
                finally:
                    self.stop_interdiction_monitoring()

                self.stop_sco_monitoring()
                logger.debug("Completed sc_assist")
                self.sc_assist_enabled = False
                self.ap_ckb('sc_stop')
                self.update_overlay()

            elif self.waypoint_assist_enabled:
                logger.debug("Running waypoint_assist")

                set_focus_elite_window()
                self.update_overlay()
                self.jump_cnt = 0
                self.refuel_cnt = 0
                self.total_dist_jumped = 0
                self.total_jumps = 0
                self.start_interdiction_monitoring()
                try:
                    self.waypoint_assist(self.keys, self.scrReg)
                except EDAP_Interrupt:
                    logger.debug("Caught stop exception")
                    self.keys.release_all_keys()
                except Exception as e:
                    print("Trapped generic:"+str(e))
                    logger.debug("Waypoint Assist trapped generic:"+str(e))
                    traceback.print_exc()
                finally:
                    self.stop_interdiction_monitoring()

                self.stop_sco_monitoring()
                self.waypoint_assist_enabled = False
                self.ap_ckb('waypoint_stop')
                self.update_overlay()

            elif self.trade_loop_assist_enabled:
                logger.debug("Running trade_loop_assist")
                set_focus_elite_window()
                self.update_overlay()
                self.jump_cnt = 0
                self.refuel_cnt = 0
                self.total_dist_jumped = 0
                self.total_jumps = 0
                self.start_interdiction_monitoring()
                try:
                    if not self.ensure_trade_loop_waypoints():
                        raise EDAP_Interrupt
                    self.update_ap_status("Trade Loop Assist")
                    self.ap_ckb('log+vce', 'Trade Loop Assist start (Nav Panel OCR stations)')
                    self.waypoint_assist(self.keys, self.scrReg)
                except EDAP_Interrupt:
                    logger.debug("Caught stop exception (trade loop)")
                    self.keys.release_all_keys()
                except Exception as e:
                    print("Trapped generic:" + str(e))
                    logger.debug("Trade Loop Assist trapped generic:" + str(e))
                    traceback.print_exc()
                finally:
                    self.stop_interdiction_monitoring()

                self.stop_sco_monitoring()
                self.trade_loop_assist_enabled = False
                self.ap_ckb('trade_loop_stop')
                self.update_overlay()

            elif self.powerplay_reinforce_assist_enabled:
                logger.debug("Running powerplay_reinforce_assist")
                set_focus_elite_window()
                self.update_overlay()
                self.jump_cnt = 0
                self.refuel_cnt = 0
                self.total_dist_jumped = 0
                self.total_jumps = 0
                self.start_interdiction_monitoring()
                try:
                    if not self.ensure_powerplay_reinforce_waypoints():
                        raise EDAP_Interrupt
                    self.update_ap_status("Powerplay Reinforce Assist")
                    self.ap_ckb('log+vce', 'Powerplay Reinforce Assist start')
                    self.waypoint_assist(self.keys, self.scrReg)
                except EDAP_Interrupt:
                    logger.debug("Caught stop exception (powerplay reinforce)")
                    self.keys.release_all_keys()
                except Exception as e:
                    print("Trapped generic:" + str(e))
                    logger.debug("Powerplay Reinforce Assist trapped generic:" + str(e))
                    traceback.print_exc()
                finally:
                    self.stop_interdiction_monitoring()

                self.stop_sco_monitoring()
                self.powerplay_reinforce_assist_enabled = False
                self.ap_ckb('powerplay_reinforce_stop')
                self.update_overlay()

            elif self.robigo_assist_enabled:
                logger.debug("Running robigo_assist")
                set_focus_elite_window()
                self.update_overlay()
                self.start_interdiction_monitoring()
                try:
                    self.robigo_assist()
                except EDAP_Interrupt:
                    logger.debug("Caught stop exception")
                    self.keys.release_all_keys()
                except Exception as e:
                    print("Trapped generic:"+str(e))
                    logger.debug("Robigo Assist trapped generic:"+str(e))
                    traceback.print_exc()
                finally:
                    self.stop_interdiction_monitoring()

                self.stop_sco_monitoring()
                self.robigo_assist_enabled = False
                self.ap_ckb('robigo_stop')
                self.update_overlay()

            elif self.afk_combat_assist_enabled:
                self.update_overlay()
                try:
                    self.afk_combat_loop()
                except EDAP_Interrupt:
                    logger.debug("Stopping afk_combat")
                    self.keys.release_all_keys()
                except Exception as e:
                    print("Trapped generic:" + str(e))
                    logger.debug("AFK Combat Assist trapped generic:" + str(e))
                    traceback.print_exc()
                finally:
                    self.stop_sco_monitoring()

                self.afk_combat_assist_enabled = False
                self.ap_ckb('afk_stop')
                self.update_overlay()

            elif self.dss_assist_enabled:
                logger.debug("Running dss_assist")
                set_focus_elite_window()
                self.update_overlay()
                try:
                    self.dss_assist()
                except EDAP_Interrupt:
                    logger.debug("Stopping DSS Assist")
                    self.keys.release_all_keys()
                except Exception as e:
                    print("Trapped generic:" + str(e))
                    logger.debug("DSS Assist trapped generic:" + str(e))
                    traceback.print_exc()
                finally:
                    self.keys.release_all_keys()

                self.dss_assist_enabled = False
                self.ap_ckb('dss_stop')
                self.update_overlay()

            elif self.single_waypoint_enabled:
                self.update_overlay()
                self.start_interdiction_monitoring()
                try:
                    self.single_waypoint_assist()
                except EDAP_Interrupt:
                    logger.debug("Stopping Single Waypoint Assist")
                    self.keys.release_all_keys()
                except Exception as e:
                    print("Trapped generic:" + str(e))
                    logger.debug("Single Waypoint Assist trapped generic:" + str(e))
                    traceback.print_exc()
                finally:
                    self.stop_interdiction_monitoring()

                self.stop_sco_monitoring()
                self.single_waypoint_enabled = False
                self.ap_ckb('single_waypoint_stop')
                self.update_overlay()

            elif self.dock_assist_enabled:
                logger.debug("Running dock_assist")
                set_focus_elite_window()
                self.update_overlay()
                try:
                    self.dock_assist()
                except EDAP_Interrupt:
                    logger.debug("Stopping Dock Assist")
                    self.keys.release_all_keys()
                except Exception as e:
                    print("Trapped generic:" + str(e))
                    logger.debug("Dock Assist trapped generic:" + str(e))
                    self.ap_ckb('log', f'Dock Assist failed: {e}')
                    traceback.print_exc()

                self.dock_assist_enabled = False
                self.ap_ckb('dock_stop')
                self.update_overlay()

            elif self.buy_commodities_assist_enabled:
                logger.debug("Running buy_commodities_assist")
                set_focus_elite_window()
                self.update_overlay()
                try:
                    self.buy_commodities_assist()
                except EDAP_Interrupt:
                    logger.debug("Stopping Buy Commodities Test")
                    self.keys.release_all_keys()
                except Exception as e:
                    print("Trapped generic:" + str(e))
                    logger.debug("Buy Commodities Test trapped generic:" + str(e))
                    self.ap_ckb('log', f'Buy Commodities Test failed: {e}')
                    traceback.print_exc()

                self.buy_commodities_assist_enabled = False
                self.ap_ckb('buy_commodities_stop')
                self.update_overlay()

            elif self.sell_commodities_assist_enabled:
                logger.debug("Running sell_commodities_assist")
                set_focus_elite_window()
                self.update_overlay()
                try:
                    self.sell_commodities_assist()
                except EDAP_Interrupt:
                    logger.debug("Stopping Sell Commodities Test")
                    self.keys.release_all_keys()
                except Exception as e:
                    print("Trapped generic:" + str(e))
                    logger.debug("Sell Commodities Test trapped generic:" + str(e))
                    self.ap_ckb('log', f'Sell Commodities Test failed: {e}')
                    traceback.print_exc()

                self.sell_commodities_assist_enabled = False
                self.ap_ckb('sell_commodities_stop')
                self.update_overlay()

            # Check once EDAPGUI loaded to prevent errors logging to the listbox before loaded
            if self.gui_loaded:
                # Check if ship has changed
                ship = self.jn.ship_state()['type']
                # Check if a ship and not a suit (on foot)
                if ship not in ship_size_map:
                    # Clear current ship
                    self.current_ship_type = None
                    self.current_ship_cfg = None
                else:
                    ship_fullname = get_ship_fullname(ship)

                    # Check if ship changed or just loaded
                    if ship != self.current_ship_type:
                        if self.current_ship_type is not None:
                            cur_ship_fullname = get_ship_fullname(self.current_ship_type)
                            self.ap_ckb('log+vce', f"Switched ship from your {cur_ship_fullname} to your {ship_fullname}.")
                        else:
                            self.ap_ckb('log+vce', f"Welcome aboard your {ship_fullname}.")

                        # Check for fuel scoop and advanced docking computer
                        if not self.jn.ship_state()['has_fuel_scoop']:
                            self.ap_ckb('log+vce', f"Warning, your {ship_fullname} is not fitted with a Fuel Scoop.")
                        if not self.jn.ship_state()['has_adv_dock_comp']:
                            self.ap_ckb('log+vce', f"Warning, your {ship_fullname} is not fitted with an Advanced Docking Computer.")
                        if self.jn.ship_state()['has_std_dock_comp']:
                            self.ap_ckb('log+vce', f"Warning, your {ship_fullname} is fitted with a Standard Docking Computer.")
                        if self.jn.ship_state()['has_supercruise_assist']:
                            self.ap_ckb('log+vce', f"Your {ship_fullname} is fitted with a Supercruise Assist module.")

                        # Store ship for change detection BEFORE loading config and GUI update
                        self.current_ship_type = ship

                        # Load ship configuration with proper hierarchy
                        self.load_ship_configuration(ship)

                        # Update current ship config
                        self.current_ship_cfg = self.ship_configs['Ship_Configs'][self.current_ship_type]

                        # Update GUI with ship config
                        self.ap_ckb('update_ship_cfg')

                        # Reload templates for this ship
                        self.templ.reload_templates(self.scr.scaleX, self.scr.scaleY)

            # Idle tick: overlay only when enabled; waitKey only when CV windows are live
            if self.config.get('OverlayTextEnable'):
                self.update_overlay()
            if self.cv_view or self.debug_overlay or self.debug_show_compass_overlay or self.debug_show_target_overlay:
                cv2.waitKey(10)
            # Catch EDAP_Interrupt raised while idle to prevent killing the engine loop
            try:
                sleep(1)
            except EDAP_Interrupt:
                logger.debug("EDAP_Interrupt caught in engine_loop idle")

    def set_throttle_0(self, repeat=1):
        if self.status.get_flag(FlagsSupercruise):
            self.speed_demand = 'SCSpeed0'
            self.ap_ckb('log', f"Setting throttle to 0% (in SC).")
        else:
            self.speed_demand = 'Speed0'
            self.ap_ckb('log', f"Setting throttle to 0%.")

        self.keys.send('SetSpeedZero', repeat)

    def set_throttle_50(self, repeat=1):
        if self.status.get_flag(FlagsSupercruise):
            self.speed_demand = 'SCSpeed50'
            self.ap_ckb('log', f"Setting throttle to 50% (in SC).")
        else:
            self.speed_demand = 'Speed50'
            self.ap_ckb('log', f"Setting throttle to 50%.")

        self.keys.send('SetSpeed50', repeat)

    def set_throttle_100(self, repeat=1):
        if self.status.get_flag(FlagsSupercruise):
            self.speed_demand = 'SCSpeed100'
            self.ap_ckb('log', f"Setting throttle to 100% (in SC).")
        else:
            self.speed_demand = 'Speed100'
            self.ap_ckb('log', f"Setting throttle to 100%.")

        self.keys.send('SetSpeed100', repeat)


def delete_old_log_files():
    """ Deleted old .log files from the main folder."""
    folder = '.'
    n = 5  # days

    current_time = time.time()
    day = 86400  # seconds in a day

    for filename in os.listdir(folder):
        file_path = os.path.join(folder, filename)
        if os.path.isfile(file_path):
            if filename.endswith('.log'):
                file_time = os.path.getmtime(file_path)
                if file_time < current_time - day * n:
                    print(f"Deleting file: '{file_path}'")
                    os.remove(file_path)


def strfdelta(tdelta, fmt='{H:02}h {M:02}m {S:02.0f}s', inputtype='timedelta'):
    """Convert a datetime.timedelta object or a regular number to a custom
    formatted string, just like the stftime() method does for datetime.datetime
    objects.

    The fmt argument allows custom formatting to be specified.  Fields can
    include seconds, minutes, hours, days, and weeks.  Each field is optional.

    Some examples:
        '{D:02}d {H:02}h {M:02}m {S:02.0f}s' --> '05d 08h 04m 02s' (default)
        '{W}w {D}d {H}:{M:02}:{S:02.0f}'     --> '4w 5d 8:04:02'
        '{D:2}d {H:2}:{M:02}:{S:02.0f}'      --> ' 5d  8:04:02'
        '{H}h {S:.0f}s'                       --> '72h 800s'

    The inputtype argument allows tdelta to be a regular number instead of the
    default, which is a datetime.timedelta object.  Valid inputtype strings:
        's', 'seconds',
        'm', 'minutes',
        'h', 'hours',
        'd', 'days',
        'w', 'weeks'
    """

    # Convert tdelta to integer seconds.
    if inputtype == 'timedelta':
        remainder = tdelta.total_seconds()
    elif inputtype in ['s', 'seconds']:
        remainder = float(tdelta)
    elif inputtype in ['m', 'minutes']:
        remainder = float(tdelta)*60
    elif inputtype in ['h', 'hours']:
        remainder = float(tdelta)*3600
    elif inputtype in ['d', 'days']:
        remainder = float(tdelta)*86400
    elif inputtype in ['w', 'weeks']:
        remainder = float(tdelta)*604800
    else:
        remainder = 0.0

    f = Formatter()
    desired_fields = [field_tuple[1] for field_tuple in f.parse(fmt)]
    possible_fields = ('Y', 'm', 'W', 'D', 'H', 'M', 'S', 'mS', 'µS')
    constants = {'Y': 86400*365.24, 'm': 86400*30.44, 'W': 604800, 'D': 86400, 'H': 3600, 'M': 60, 'S': 1, 'mS': 1/pow(10, 3), 'µS': 1/pow(10, 6)}
    values = {}
    for field in possible_fields:
        if field in desired_fields and field in constants:
            quotient, remainder = divmod(remainder, constants[field])
            values[field] = int(quotient) if field != 'S' else quotient + remainder
    return f.format(fmt, **values)


def get_timestamped_filename(prefix: str, suffix: str, extension: str):
    """ Get timestamped filename with milliseconds.
    @return: String in the format of 'prefix yyyy-mm-dd hh-mm-ss.xxx suffix.extension'
    """
    now = datetime.now()
    x = now.strftime("%Y-%m-%d %H-%M-%S.%f")[:-3]  # Date time with mS.
    if prefix != '':
        x = prefix + ' ' + x
    if suffix != '':
        x = x + ' ' + suffix
    x = x + "." + extension
    return x


def dummy_cb(msg, body=None):
    pass


#
# This main is for testing purposes.
#
def main():
    # handle = win32gui.FindWindow(0, "Elite - Dangerous (CLIENT)")
    # if handle != None:
    #    win32gui.SetForegroundWindow(handle)  # put the window in foreground

    delete_old_log_files()

    ed_ap = EDAutopilot(cb=dummy_cb, do_thread=False)

    # for x in range(10):
    #     ed_ap.keys.send('RollLeftButton', 0.04)
    # sleep(1)

    set_focus_elite_window()
    ed_ap.set_throttle_50()
    sleep(0.25)

    tar_off = ed_ap.get_target_offset(ed_ap.scrReg)
    if tar_off:
        off = tar_off
        logger.debug(f"sc_target_align before: pit:{off['pit']} yaw: {off['yaw']} ")

    # ed_ap.rotateLeft(1)
    x = 10
    ed_ap.pitchrate = 16.0
    ed_ap.ship_control.pitch_up_down(-x)

    sleep(.5)

    tar_off = ed_ap.get_target_offset(ed_ap.scrReg)
    if tar_off:
        off = tar_off
        logger.debug(f"sc_target_align after: pit:{off['pit']} yaw: {off['yaw']} ")

    sleep(.5)

    ed_ap.ship_control.pitch_up_down(x)

    # ed_ap.yawLeft(1)

    # for x in range(10):
    #     ed_ap.keys.send('PitchUpButton', 0.04)
    # sleep(1)
    # for x in range(10):
    #     ed_ap.keys.send('YawLeftButton', 0.04)
    #
    #     target_align(scrReg)
    #     print("Calling nav_align")
    #     ed_ap.nav_align(ed_ap.scrReg)
    #     ed_ap.fss_detect_elw(ed_ap.scrReg)
    #
    #     loc = get_destination_offset(scrReg)
    #     print("get_dest: " +str(loc))
    #     loc = get_nav_offset(scrReg)
    #     print("get_nav: " +str(loc))
    #     cv2.waitKey(0)
    #     print("Done nav")
    #     sleep(8)

    # ed_ap.overlay.overlay_quit()


if __name__ == "__main__":
    main()
