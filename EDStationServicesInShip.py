from __future__ import annotations
import json
import os
from copy import copy

import cv2

from EDJournal import StationType
from CargoParser import CargoParser
from MarketParser import MarketParser
from StatusParser import StatusParser
from time import sleep
from EDlogger import logger
from Screen_Regions import Quad, load_calibrated_regions

"""
File:StationServicesInShip.py    

Description:
  TBD 

Author: Stumpii
"""


class EDStationServicesInShip:
    """ Handles Station Services In Ship. """
    def __init__(self, ed_ap, screen, keys, cb):
        self.ap = ed_ap
        self.ocr = ed_ap.ocr
        self.locale = self.ap.locale
        self.screen = screen
        self.keys = keys
        self.ap_ckb = cb
        self.passenger_lounge = PassengerLounge(self, self.ap, self.ocr, self.keys, self.screen, self.ap_ckb)
        self.commodities_market = CommoditiesMarket(self, self.ap, self.ocr, self.keys, self.screen, self.ap_ckb)
        self.power_contact = PowerContact(self, self.ap, self.ocr, self.keys, self.screen, self.ap_ckb)
        self.status_parser = StatusParser()
        self.market_parser = MarketParser()
        # The rect is top left x, y, and bottom right x, y in fraction of screen resolution
        self.reg = {'commodities_market': {'rect': [0.0, 0.0, 0.25, 0.25]},
                    'station_services': {'rect': [0.10, 0.10, 0.90, 0.85]},
                    'connected_to': {'rect': [0.0, 0.0, 0.25, 0.1]},
                    'title': {'rect': [0.0, 0.0, 1.0, 1.0]},
                    'commodity_column': {'rect': [0.0, 0.0, 1.0, 1.0]},
                    'buy_qty_box': {'rect': [0.0, 0.0, 1.0, 1.0]},
                    'sell_qty_box': {'rect': [0.0, 0.0, 1.0, 1.0]},
                    'commodity_name': {'rect': [0.0, 0.0, 1.0, 1.0]},
                    'power_contact': {'rect': [0.05, 0.08, 0.95, 0.92]},
                    'power_contact_title': {'rect': [0.02, 0.04, 0.55, 0.18]},
                    'power_contact_actions': {'rect': [0.05, 0.20, 0.95, 0.85]},
                    }

        # Load custom regions from file
        load_calibrated_regions('EDStationServicesInShip', self.reg)

    def goto_station_services(self) -> bool:
        """ Goto Station Services. """
        # Go to cockpit view
        self.ap.ship_control.goto_cockpit_view()

        self.keys.send("UI_Up", repeat=3)  # go to very top (refuel line)
        self.keys.send("UI_Down")  # station services
        self.keys.send("UI_Select")  # station services

        if self.ap.debug_overlay:
            stn_svcs = Quad.from_rect(self.reg['station_services']['rect'])
            self.ap.overlay.overlay_quad_pct('stn_svcs', stn_svcs, (0, 255, 0), 2, 5)
            self.ap.overlay.overlay_paint()

        # Wait for screen to appear
        res = self.ocr.wait_for_text(self.ap, [self.locale["STN_SVCS_CONNECTED_TO"]], self.reg['connected_to'], timeout=15)

        # Store image
        # image = self.screen.get_screen_rect_pct(scl_reg['rect'])
        # cv2.imwrite(f'test/station-services/station-services.png', image)

        # Return OCR result.
        return res

    def goto_construction_services(self) -> bool:
        """ Goto Construction Services. This is for an Orbital Construction Site. """
        # Go to cockpit view
        self.ap.ship_control.goto_cockpit_view()

        self.keys.send("UI_Up", repeat=3)  # go to very top (refuel line)
        self.keys.send("UI_Down")  # station services
        self.keys.send("UI_Select")  # station services

        # TODO - replace with OCR from OCR branch?
        sleep(3)  # wait for new menu to finish rendering

        return True

    def determine_commodities_location(self) -> str:
        """ Get the services layout as the layout may be different per station.
        There is probably a better way to do this!
        @return: The string of the positions (i.e. RRD for Right-Right-Down).
        """
        station_type = self.ap.jn.ship_state()['exp_station_type']
        # CONNECTED TO menu is different between stations and fleet carriers
        if station_type == StationType.FleetCarrier:
            # Fleet Carrier COMMODITIES MARKET location top right, with:
            # uni cart, redemption, tritium depot, shipyard, crew lounge
            return "RR"

        elif station_type == StationType.SquadronCarrier:
            # Fleet Carrier COMMODITIES MARKET location top right, with:
            # uni cart, redemption, tritium depot, shipyard, crew lounge
            return "RD"

        elif station_type == StationType.Outpost:
            # Outpost COMMODITIES MARKET location in middle column
            return "R"

        else:
            # Orbital station COMMODITIES MARKET location bottom left
            return "D"

    def goto_commodities_market(self) -> bool:
        """ Go to the COMMODITIES market. """
        # Go down to station services
        res = self.goto_station_services()
        if not res:
            logger.error(
                "Station Services did not open (OCR never matched CONNECTED / locale STN_SVCS_CONNECTED_TO)."
            )
            self.ap_ckb('log', "Failed to open Station Services.")
            return False

        # Try to determine commodities button on the services screen. Have seen it below Mission Board and too
        # right of the mission board.
        nav = self.determine_commodities_location()
        if nav == "":
            logger.warning("Unable to find COMMODITIES MARKET button on Station Services screen.")
            return False

        self.ap_ckb('log+vce', "Connecting to commodities market.")
        logger.info(f"Opening Commodities Market via nav path '{nav}'")

        # Select Commodities Market
        if nav == "RR":
            # Fleet Carrier COMMODITIES MARKET location top right, with:
            # uni cart, redemption, tritium depot, shipyard, crew lounge
            self.keys.send('UI_Right', repeat=2)
            self.keys.send('UI_Select')  # Select Commodities

        elif nav == "RD":
            # Squadron Fleet Carrier COMMODITIES MARKET location right and one down
            self.keys.send('UI_Right')
            self.keys.send('UI_Down')
            self.keys.send('UI_Select')  # Select Commodities

        elif nav == "R":
            # Outpost COMMODITIES MARKET location in middle column
            self.keys.send('UI_Right')
            self.keys.send('UI_Select')  # Select Commodities

        elif nav == "D":
            # Orbital station COMMODITIES MARKET location bottom left
            self.keys.send('UI_Down')
            self.keys.send('UI_Select')  # Select Commodities

        if self.ap.debug_overlay:
            mkt = Quad.from_rect(self.reg['commodities_market']['rect'])
            self.ap.overlay.overlay_quad_pct('commodities_market', mkt, (0, 255, 0), 2, 5)
            self.ap.overlay.overlay_paint()

        # Wait for screen to appear. OCR often misses the large "COMMODITIES MARKET"
        # header and only reads the lines under it (station name + ECONOMY: ...).
        title_texts = [
            self.locale["COMMODITIES_MARKET"],
            "BUY FROM MARKET",
            "ECONOMY",
        ]
        # Prefer a taller top-left strip; calibrated title can sit below the header.
        title_reg = self.reg.get('title') or {'rect': [0.02, 0.05, 0.40, 0.22]}
        res = self.ocr.wait_for_text(self.ap, title_texts, title_reg, timeout=15)
        if not res:
            # Retry with a fixed absolute strip that includes the header on ultrawide
            fallback_reg = {'rect': [0.02, 0.04, 0.40, 0.22]}
            res = self.ocr.wait_for_text(self.ap, title_texts, fallback_reg, timeout=8)
        if not res:
            logger.error(
                "Commodities Market title OCR timed out "
                f"(looking for any of {title_texts})."
            )
            self.ap_ckb('log', "Opened Station Services but Commodities Market title not detected.")
        return res

    @staticmethod
    def sell_to_colonisation_ship(ap):
        """ Sell all cargo to a colonisation/construction ship.
        """
        ap.keys.send('UI_Left', repeat=3)  # Go to table
        ap.keys.send('UI_Down', hold=2)  # Go to bottom
        ap.keys.send('UI_Up')  # Select RESET/CONFIRM TRANSFER/TRANSFER ALL
        ap.keys.send('UI_Left', repeat=2)  # Go to RESET
        ap.keys.send('UI_Right', repeat=2)  # Go to TRANSFER ALL
        ap.keys.send('UI_Select')  # Select TRANSFER ALL
        sleep(0.5)

        ap.keys.send('UI_Left')  # Go to CONFIRM TRANSFER
        ap.keys.send('UI_Select')  # Select CONFIRM TRANSFER
        sleep(2)

        ap.keys.send('UI_Down')  # Go to EXIT
        ap.keys.send('UI_Select')  # Select EXIT

        sleep(2)  # give time to popdown menu


class PowerContact:
    """Station Services → Power Contact: collect / deliver reinforcement cargo."""

    def __init__(self, station_services_in_ship: EDStationServicesInShip, ed_ap, ocr, keys, screen, cb):
        self.parent = station_services_in_ship
        self.ap = ed_ap
        self.ocr = ocr
        self.keys = keys
        self.screen = screen
        self.ap_ckb = cb
        self.locale = ed_ap.locale
        self.cargo_parser = CargoParser()

    def _vision_overlay_enabled(self) -> bool:
        return bool(getattr(self.ap, 'debug_overlay', False) or getattr(self.ap, 'cv_view', False))

    def _draw_region(
        self,
        key: str,
        region: dict,
        label: str,
        color=(0, 255, 0),
        duration: float = 8.0,
    ):
        """Draw OCR region box + floating label when Debug Overlay / CV View is on."""
        if not self._vision_overlay_enabled() or not region or 'rect' not in region:
            return
        try:
            rect = region['rect']
            q = Quad.from_rect(rect)
            self.ap.overlay.overlay_quad_pct(key, q, color, 2, duration)
            abs_rect = self.screen.screen_rect_to_abs(rect)
            self.ap.overlay.overlay_floating_text(
                f'{key}_lbl',
                label,
                abs_rect[0],
                max(0, abs_rect[1] - 22),
                color,
                duration,
            )
            self.ap.overlay.overlay_paint()
        except Exception as e:
            logger.debug(f'Power Contact vision overlay failed ({key}): {e}')

    def _show_cv_crop(self, window_name: str, region: dict, title: str):
        """Optional CV View window for the region crop being OCR'd."""
        if not getattr(self.ap, 'cv_view', False) or not region:
            return
        try:
            img = self.ocr.capture_region_pct(region)
            if img is None or getattr(img, 'size', 0) == 0:
                return
            display = img.copy()
            if len(display.shape) == 2:
                display = cv2.cvtColor(display, cv2.COLOR_GRAY2BGR)
            cv2.rectangle(display, (0, 0), (max(display.shape[1], 320), 20), (0, 0, 0), -1)
            cv2.putText(
                display, title, (4, 14),
                cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1, cv2.LINE_AA,
            )
            cv2.imshow(window_name, display)
            x = getattr(self.ap, 'cv_view_x', 10)
            y = getattr(self.ap, 'cv_view_y', 10)
            offsets = {
                'pp_stn_svcs': (0, 0),
                'pp_title': (0, 240),
                'pp_actions': (420, 0),
            }
            ox, oy = offsets.get(window_name, (0, 0))
            cv2.moveWindow(window_name, x + ox, y + oy)
            cv2.waitKey(1)
        except Exception as e:
            logger.debug(f'Power Contact CV View failed ({window_name}): {e}')

    def _title_texts(self) -> list[str]:
        return [
            self.locale['POWER_CONTACT'],
            'POWER CONTACT',
            'ALLOCATED RESOURCES',
            'REINFORCEMENT',
        ]

    def _action_collect_texts(self) -> list[str]:
        return [
            self.locale['POWER_CONTACT_COLLECT'],
            'COLLECT',
            'TAKE',
            'ACCEPT',
        ]

    def _action_deliver_texts(self) -> list[str]:
        return [
            self.locale['POWER_CONTACT_DELIVER'],
            'DELIVER',
            'HAND IN',
            'TURN IN',
            'DONATE',
        ]

    def _contacts_tile_texts(self) -> list[str]:
        """Station Services tile label (not left-panel Contacts tab)."""
        return [
            self.locale['STN_SVCS_CONTACTS'],
            'CONTACTS',
        ]

    def _ocr_blob_has_contacts(self, region: dict) -> bool:
        self._show_cv_crop('pp_stn_svcs', region, 'OCR: CONTACTS tile')
        img = self.ocr.capture_region_pct(region)
        simple = self.ocr.image_simple_ocr(img, name='stn_svcs_contacts_tile') or []
        blob = ' '.join(str(t) for t in simple).upper()
        return 'CONTACT' in blob  # CONTACTS / CONTACT

    def _ocr_blob_has_power_contact(self, region: dict) -> bool:
        self._show_cv_crop('pp_actions', region, 'OCR: Power Contact list')
        img = self.ocr.capture_region_pct(region)
        simple = self.ocr.image_simple_ocr(img, name='power_contact_list') or []
        blob = ' '.join(str(t) for t in simple).upper()
        if 'POWER' in blob and 'CONTACT' in blob:
            return True
        if 'POWERPLAY' in blob:
            return True
        if 'ALLOCATED' in blob and 'RESOURCE' in blob:
            return True
        return False

    @staticmethod
    def _blob_is_power_contact(blob: str) -> bool:
        u = (blob or '').upper()
        if 'POWER' in u and 'CONTACT' in u:
            return True
        if 'POWERPLAY' in u:
            return True
        return False

    def _highlighted_contact_blob(self, region: dict) -> tuple[str, object]:
        """OCR the solid-orange highlighted Contacts tile. Returns (blob, selected_quad)."""
        img = self.ocr.capture_region_pct(region)
        if img is None or getattr(img, 'size', 0) == 0:
            return '', None
        # Min highlight size ≈ contact tile text block (fraction of the contacts crop)
        item = Quad.from_rect([0.0, 0.0, 0.18, 0.06])
        img_sel, _data, textlist, quad = self.ocr.get_highlighted_item_data(
            img, item, name='contacts_tile'
        )
        if img_sel is not None and getattr(self.ap, 'cv_view', False):
            self._show_cv_crop('pp_actions', region, 'Contacts grid (highlight OCR)')
            try:
                display = img_sel.copy()
                if len(display.shape) == 2:
                    display = cv2.cvtColor(display, cv2.COLOR_GRAY2BGR)
                cv2.imshow('pp_highlight', display)
                cv2.waitKey(1)
            except Exception:
                pass
        blob = ' '.join(str(t) for t in (textlist or [])).upper()
        return blob, quad

    def _select_power_contact_from_contacts_grid(self, list_reg: dict, title_reg: dict) -> bool:
        """Contacts is a 2-column tile grid — navigate until Power Contact is highlighted, then Select.

        Typical layout:
          Administrative | Combat Bond
          Power Contact  | Search and Rescue
          Material Trader| System Colonisation
        """
        # Focus top-left tile (Administrative Contact)
        self.keys.send('UI_Up', repeat=4)
        self.keys.send('UI_Left', repeat=2)
        sleep(0.25)

        # Zigzag the 2-column grid: Left/Right alternate with Down between rows.
        # Empty first move = check starting tile.
        moves = [
            None,
            'UI_Right',
            'UI_Down',
            'UI_Left',
            'UI_Down',
            'UI_Right',
            'UI_Down',
            'UI_Left',
            'UI_Down',
            'UI_Right',
        ]

        for i, move in enumerate(moves):
            if move:
                self.keys.send(move)
                sleep(0.22)

            self._draw_region(
                'pp_actions', list_reg,
                f'Contacts grid — highlight OCR (step {i})',
                (255, 128, 0),
            )
            blob, _quad = self._highlighted_contact_blob(list_reg)
            logger.info(f'Contacts highlight OCR: {blob!r}')

            if blob and 'BACK' in blob and 'CONTACT' not in blob:
                # Landed on footer BACK — nudge up into the grid
                self.keys.send('UI_Up', repeat=2)
                sleep(0.2)
                continue

            if self._blob_is_power_contact(blob):
                self._draw_region(
                    'pp_actions', list_reg,
                    'Highlighted: POWER CONTACT — selecting',
                    (0, 255, 0),
                )
                self.keys.send('UI_Select')
                sleep(0.6)
                if self.ocr.wait_for_text(self.ap, self._title_texts(), title_reg, timeout=6):
                    return True
                self.keys.send('UI_Select')
                sleep(0.45)
                if self.ocr.wait_for_text(self.ap, self._title_texts(), title_reg, timeout=5):
                    return True

            # Fallback: whole-region OCR already sees Power Contact but highlight failed —
            # keep walking; do NOT Select until highlight matches.
            if not blob and self._ocr_blob_has_power_contact(list_reg):
                logger.debug('Power Contact visible in grid but highlight OCR empty — continuing walk')

        return False

    def goto_power_contact(self) -> bool:
        """Station Services → CONTACTS tile → Power Contact (OCR-confirmed).

        Typical orbital layout (e.g. Goldstein Port):
          Mission Board | Shipyard | CONTACTS
          Commodities   |          | Cartographics / Crew Lounge
        From Mission Board (top-left start): UI_Right × 2 lands on CONTACTS.
        """
        res = self.parent.goto_station_services()
        if not res:
            self.ap_ckb('log', 'Failed to open Station Services for Power Contact.')
            return False

        title_reg = self.parent.reg.get('power_contact_title') or {'rect': [0.02, 0.04, 0.55, 0.22]}
        svcs_reg = self.parent.reg.get('station_services') or {'rect': [0.10, 0.10, 0.90, 0.85]}
        actions_reg = self.parent.reg.get('power_contact_actions') or {'rect': [0.05, 0.20, 0.95, 0.85]}

        # Vision: Station Services grid while hunting CONTACTS
        self._draw_region(
            'pp_svcs', svcs_reg,
            'Looking for: CONTACTS tile',
            (0, 255, 0),
        )
        self._show_cv_crop('pp_stn_svcs', svcs_reg, 'Station Services (CONTACTS)')

        # Already inside Power Contact?
        self._draw_region(
            'pp_title', title_reg,
            'Looking for: POWER CONTACT title',
            (0, 200, 255),
        )
        if self.ocr.wait_for_text(self.ap, self._title_texts(), title_reg, timeout=1.5):
            return True

        # --- Step 1: Station Services → CONTACTS tile ---
        # Reset to top-left (Mission Board), then two Right → CONTACTS on standard 3-column layout.
        self.keys.send('UI_Up', repeat=3)
        self.keys.send('UI_Left', repeat=3)
        sleep(0.2)
        self.keys.send('UI_Right', repeat=2, repeat_delay=0.2)
        sleep(0.25)

        self._draw_region(
            'pp_svcs', svcs_reg,
            'OCR: CONTACTS (after Right x2)',
            (0, 255, 0),
        )

        contacts_ok = False
        for text in self._contacts_tile_texts():
            found, _ = self.ocr.is_text_in_region(text, svcs_reg)
            if found:
                contacts_ok = True
                break
        if not contacts_ok:
            contacts_ok = self._ocr_blob_has_contacts(svcs_reg)

        if not contacts_ok:
            # Fallback: walk Right/Down until OCR sees CONTACTS
            logger.info('Contacts tile not at Right×2 — scanning Station Services grid')
            self.keys.send('UI_Up', repeat=3)
            self.keys.send('UI_Left', repeat=3)
            for step in range(8):
                self._draw_region(
                    'pp_svcs', svcs_reg,
                    f'OCR: CONTACTS (scan step {step + 1})',
                    (255, 180, 0),
                )
                if self._ocr_blob_has_contacts(svcs_reg):
                    contacts_ok = True
                    break
                self.keys.send('UI_Right' if step < 4 else 'UI_Down')
                sleep(0.2)

        if not contacts_ok:
            self._draw_region(
                'pp_svcs', svcs_reg,
                'FAIL: CONTACTS tile not found',
                (0, 0, 255),
            )
            self.ap_ckb('log', 'Station Services: CONTACTS tile not found (OCR).')
            logger.error('goto_power_contact: CONTACTS tile OCR failed')
            return False

        self._draw_region(
            'pp_svcs', svcs_reg,
            'Found CONTACTS — selecting',
            (0, 255, 0),
        )
        self.keys.send('UI_Select')
        sleep(0.7)
        self.ap_ckb('log', 'Opened Contacts from Station Services')

        # --- Step 2: Contacts grid → highlight Power Contact tile → open ---
        self._draw_region(
            'pp_title', title_reg,
            'Looking for: POWER CONTACT title (after open)',
            (0, 200, 255),
        )
        self._draw_region(
            'pp_actions', actions_reg,
            'Contacts grid — find POWER CONTACT tile',
            (255, 128, 0),
        )
        self._show_cv_crop('pp_title', title_reg, 'Power Contact title')
        self._show_cv_crop('pp_actions', actions_reg, 'Contacts grid')

        # Already on Power Contact screen? (e.g. previous visit / single-contact station)
        if self.ocr.wait_for_text(self.ap, self._title_texts(), title_reg, timeout=1.5):
            self.ap_ckb('log+vce', 'Connected to Power Contact.')
            return True

        if self._select_power_contact_from_contacts_grid(actions_reg, title_reg):
            self.ap_ckb('log+vce', 'Connected to Power Contact.')
            return True

        self._draw_region(
            'pp_actions', actions_reg,
            'FAIL: Power Contact tile not selected',
            (0, 0, 255),
        )
        self.ap_ckb('log', 'Power Contact not found in Contacts grid (highlight OCR).')
        logger.error('goto_power_contact: Power Contact grid select failed')
        return False

    def _leave_to_cockpit(self):
        self.ap.ship_control.goto_cockpit_view()

    @staticmethod
    def _commodity_match_tokens(commodity: str) -> list[str]:
        """Significant tokens from commodity name for fuzzy OCR match."""
        skip = {'THE', 'AND', 'OF', 'A', 'AN'}
        tokens = []
        for t in (commodity or '').upper().replace('-', ' ').split():
            if len(t) >= 4 and t not in skip:
                tokens.append(t)
        return tokens

    def _region_blob(self, region: dict, name: str = 'pp_region') -> str:
        img = self.ocr.capture_region_pct(region)
        simple = self.ocr.image_simple_ocr(img, name=name) or []
        return ' '.join(str(t) for t in simple).upper()

    def _highlight_blob_in_region(self, region: dict, name: str = 'pp_hl') -> str:
        blob, _ = self._highlighted_contact_blob(region)
        return blob

    def _blob_matches_commodity(self, blob: str, commodity: str) -> bool:
        if not blob or not commodity:
            return False
        u = blob.upper()
        cu = commodity.upper()
        if cu in u:
            return True
        tokens = self._commodity_match_tokens(commodity)
        if not tokens:
            return False
        # Require most significant tokens (e.g. INDUSTRIAL + EQUIPMENT)
        hits = sum(1 for t in tokens if t in u)
        return hits >= min(2, len(tokens)) or (len(tokens) == 1 and hits == 1)

    def collect_reinforcement(self, commodity: str) -> bool:
        """Collect allocated reinforcement resources; verify cargo gains commodity.

        Power Contact pickup UI (sidebar + list):
          1. Left sidebar top → Down once = Collect Allocated Resources
          2. Select to open that panel (required — Down alone does not show the menu)
          3. Right once → CURRENT QUOTA list (usually first row)
          4. Commodity is usually the 2nd row (e.g. Sirius Industrial Equipment)
          5. Select opens qty popup (defaults to CANCEL) → Up to slider →
             Right-hold max → Down to COLLECT → Select
        """
        if not commodity:
            self.ap_ckb('log', 'No reinforcement commodity specified.')
            return False
        if not self.goto_power_contact():
            return False

        self.cargo_parser.force_reread()
        before = self.cargo_parser.get_item_count(commodity)

        actions_reg = self.parent.reg.get('power_contact_actions') or {
            'rect': [0.05, 0.20, 0.95, 0.85]
        }
        title_reg = self.parent.reg.get('power_contact_title') or {
            'rect': [0.02, 0.04, 0.55, 0.22]
        }
        self._draw_region(
            'pp_title', title_reg,
            'Power Contact — Collect',
            (0, 200, 255),
        )
        self._draw_region(
            'pp_actions', actions_reg,
            'Sidebar → Collect Allocated Resources',
            (0, 255, 0),
        )
        self._show_cv_crop('pp_actions', actions_reg, f'Collect: {commodity}')

        # --- Sidebar: top → Down once = Collect Allocated Resources → Select to open ---
        # Icons alone are not OCR'd; the panel text appears only after Select.
        self.keys.send('UI_Left', repeat=3)
        self.keys.send('UI_Up', repeat=10)
        sleep(0.25)
        self.keys.send('UI_Down')
        sleep(0.25)
        self._draw_region(
            'pp_actions', actions_reg,
            'Select → open Collect Allocated Resources',
            (255, 128, 0),
        )
        self.keys.send('UI_Select')
        sleep(0.55)

        opened_collect = False
        for attempt in range(3):
            blob = self._region_blob(actions_reg, 'pp_collect_section')
            logger.info(f'Collect section OCR (attempt {attempt}): {blob[:160]!r}')

            # Reject Deliver-only panel (false positive on ALLOCAT*)
            deliver_only = (
                'DELIVER' in blob
                and 'ALLOCAT' in blob
                and 'COLLECT' not in blob
                and not ('CURRENT' in blob and 'QUOTA' in blob)
            )
            if deliver_only:
                self._draw_region(
                    'pp_actions', actions_reg,
                    'Wrong panel: DELIVER ALLOCATED — moving to Collect',
                    (0, 0, 255),
                )
                logger.warning('Opened Deliver Allocated Resources — correcting to Collect')
                # Back to sidebar, go to top, Down to Collect, Select again
                self.keys.send('UI_Left', repeat=2)
                sleep(0.15)
                self.keys.send('UI_Up', repeat=10)
                sleep(0.15)
                self.keys.send('UI_Down')
                sleep(0.2)
                self.keys.send('UI_Select')
                sleep(0.55)
                continue

            if (
                ('COLLECT' in blob and 'ALLOCAT' in blob)
                or ('CURRENT' in blob and 'QUOTA' in blob)
            ):
                opened_collect = True
                self._draw_region(
                    'pp_actions', actions_reg,
                    'Opened: COLLECT ALLOCATED RESOURCES',
                    (0, 255, 0),
                )
                break

            self._draw_region(
                'pp_actions', actions_reg,
                'Waiting for Collect Allocated panel…',
                (0, 165, 255),
            )
            sleep(0.35)

        if not opened_collect:
            logger.warning(
                'Collect Allocated Resources panel not confirmed by OCR — continuing known path'
            )

        # --- Enter CURRENT QUOTA list (Right) ---
        self.keys.send('UI_Right')
        sleep(0.3)
        self._draw_region(
            'pp_actions', actions_reg,
            f'Quota list — find: {commodity}',
            (255, 128, 0),
        )

        # Walk rows until the *highlighted* row matches the commodity.
        # (Full-panel OCR always sees every quota line — cannot use it for row focus.)
        # Usual layout: Right lands on 1st row; one Down = 2nd (e.g. Sirius Industrial Equipment).
        on_row = False
        for step in range(5):
            hl = self._highlight_blob_in_region(actions_reg, 'pp_quota_row')
            logger.info(f'Quota row {step} highlight={hl!r}')
            if self._blob_matches_commodity(hl, commodity):
                on_row = True
                self._draw_region(
                    'pp_actions', actions_reg,
                    f'On commodity row: {commodity}',
                    (0, 255, 0),
                )
                break
            if step == 0 and not hl:
                # No highlight yet — take the known 2nd-item path
                break
            self.keys.send('UI_Down')
            sleep(0.22)

        if not on_row:
            self._draw_region(
                'pp_actions', actions_reg,
                'Using 2nd quota row (Right + Down×1)',
                (0, 165, 255),
            )
            logger.info(
                f'Selecting 2nd CURRENT QUOTA item for {commodity!r} '
                f'(highlight OCR={on_row})'
            )
            # Re-enter list at first row, then Down to second
            self.keys.send('UI_Left')
            sleep(0.15)
            self.keys.send('UI_Right')
            sleep(0.22)
            self.keys.send('UI_Down')
            sleep(0.22)

        # Open quantity popup (focus defaults to CANCEL — do NOT Select again yet)
        self.keys.send('UI_Select')
        sleep(0.6)
        self._draw_region(
            'pp_actions', actions_reg,
            'Collect popup — Up off CANCEL, max qty, Collect',
            (255, 128, 0),
        )

        # Same pattern as commodities buy: leave bottom button → quantity → max → confirm
        # Popup order (bottom→top): CANCEL → COLLECT → quantity slider (− 0/N +)
        self.keys.send('UI_Up', repeat=3)
        sleep(0.2)
        self.ap_ckb('log+vce', f'Maxing collect quantity for {commodity}')
        self.keys.send('UI_Right', hold=4)  # hold-right maxes the slider like market buy
        sleep(0.15)
        self.keys.send('UI_Down')  # quantity → COLLECT button
        sleep(0.15)
        self.keys.send('UI_Select')  # COLLECT
        sleep(0.55)

        # Wait for cargo update
        gained = False
        after = before
        for _ in range(25):
            sleep(0.4)
            self.cargo_parser.force_reread()
            after = self.cargo_parser.get_item_count(commodity)
            if after > before:
                gained = True
                self.ap_ckb('log+vce', f'Collected {after - before}t {commodity}')
                break

        self._leave_to_cockpit()
        if not gained:
            self.ap_ckb(
                'log',
                f'Collect failed — cargo did not gain {commodity} '
                f'(had {before}, still {after}).',
            )
            return False
        return True

    def deliver_reinforcement(self, commodity: str) -> bool:
        """Deliver reinforcement commodity from cargo at Power Contact.

        Same pattern as collect, but:
          1. Sidebar from top — open each icon until OCR sees Deliver Allocated Resources
             (often the *first* item at delivery stations; do not assume Down×2)
          2. Right → DELIVERABLES list (commodity usually 2nd row, button = HAND IN)
          3. Select opens qty popup (defaults to CANCEL) → Up → max → Down → HAND IN
        """
        if not commodity:
            self.ap_ckb('log', 'No reinforcement commodity specified.')
            return False

        self.cargo_parser.force_reread()
        before = self.cargo_parser.get_item_count(commodity)
        if before <= 0:
            self.ap_ckb('log', f'No {commodity} in cargo to deliver.')
            return False

        if not self.goto_power_contact():
            return False

        actions_reg = self.parent.reg.get('power_contact_actions') or {
            'rect': [0.05, 0.20, 0.95, 0.85]
        }
        title_reg = self.parent.reg.get('power_contact_title') or {
            'rect': [0.02, 0.04, 0.55, 0.22]
        }
        # Full panel — actions_reg starts at y≈0.20 and often clips
        # "DELIVER ALLOCATED RESOURCES", so sidebar OCR misses and Downs past it.
        panel_reg = self.parent.reg.get('power_contact') or {
            'rect': [0.05, 0.08, 0.95, 0.92]
        }
        self._draw_region(
            'pp_title', title_reg,
            'Power Contact — Deliver',
            (0, 200, 255),
        )
        self._draw_region(
            'pp_actions', panel_reg,
            'Sidebar → find Deliver Allocated Resources',
            (0, 255, 0),
        )
        self._show_cv_crop('pp_actions', panel_reg, f'Deliver: {commodity}')

        def _blob_is_deliver_panel(blob: str) -> bool:
            """Deliver panel = DELIVER ALLOCATED / DELIVERABLES / hand-in commodity rows.

            Do NOT treat bare 'HAND IN' as proof — the lower section title
            'HAND IN POWERPLAY RESOURCES' is always visible and the HAND IN
            button is orange-on-orange (OCR often fails or confuses).
            """
            u = (blob or '').upper()
            if 'DELIVER' in u and 'ALLOCAT' in u:
                return True
            if 'DELIVERABLE' in u:  # DELIVERABLES header
                return True
            # Hand-in rows: "SIRIUS INDUSTRIAL EQUIPMENT FROM SYSTEM …"
            if self._blob_matches_commodity(u, commodity) and (
                'FROM SYSTEM' in u or 'UNAVAILABLE' in u
            ):
                return True
            return False

        def _blob_is_collect_panel(blob: str) -> bool:
            u = (blob or '').upper()
            if _blob_is_deliver_panel(u):
                return False
            if 'COLLECT' in u and 'ALLOCAT' in u:
                return True
            if 'CURRENT' in u and 'QUOTA' in u:
                return True
            return False

        def _read_deliver_panel_blob() -> str:
            # Prefer full panel so section headers above actions_reg are included
            return ' '.join([
                self._region_blob(panel_reg, 'pp_deliver_panel'),
                self._region_blob(actions_reg, 'pp_deliver_actions'),
            ])

        # --- Sidebar from top: Select → OCR (retry); only Down when sure it's wrong ---
        self.keys.send('UI_Left', repeat=3)
        self.keys.send('UI_Up', repeat=10)
        sleep(0.25)

        opened_deliver = False
        for step in range(6):
            self._draw_region(
                'pp_panel', panel_reg,
                f'Sidebar step {step} — Select / OCR for Deliver',
                (255, 128, 0),
            )
            self.keys.send('UI_Select')
            sleep(0.7)

            # Retry OCR before giving up — panel text can lag after Select
            blob = ''
            is_deliver = False
            is_collect = False
            for retry in range(3):
                blob = _read_deliver_panel_blob()
                logger.info(
                    f'Deliver sidebar OCR (step {step}, retry {retry}): {blob[:180]!r}'
                )
                if _blob_is_deliver_panel(blob):
                    is_deliver = True
                    break
                if _blob_is_collect_panel(blob):
                    is_collect = True
                    break
                sleep(0.35)

            if is_deliver:
                opened_deliver = True
                self._draw_region(
                    'pp_panel', panel_reg,
                    'Opened: DELIVER ALLOCATED RESOURCES',
                    (0, 255, 0),
                )
                break

            if is_collect:
                self._draw_region(
                    'pp_panel', panel_reg,
                    'Collect panel — next sidebar icon',
                    (0, 165, 255),
                )
                logger.info('Sidebar opened Collect — stepping down toward Deliver')
            else:
                # Weak/empty OCR: do NOT Down yet on first icon — Deliver is often #1
                if step == 0:
                    self._draw_region(
                        'pp_panel', panel_reg,
                        'OCR weak on top icon — assuming Deliver, not Down',
                        (0, 165, 255),
                    )
                    logger.warning(
                        'Deliver panel OCR weak on first sidebar icon — '
                        'staying put (Deliver is often top item)'
                    )
                    opened_deliver = True
                    break
                self._draw_region(
                    'pp_panel', panel_reg,
                    'Not Deliver — next sidebar icon',
                    (0, 165, 255),
                )

            # Return to sidebar and move to next icon
            self.keys.send('UI_Left', repeat=2)
            sleep(0.15)
            self.keys.send('UI_Down')
            sleep(0.22)

        if not opened_deliver:
            logger.warning(
                'Deliver Allocated Resources panel not confirmed by OCR — continuing known path'
            )

        # --- Enter DELIVERABLES list (Right) ---
        # Row target is identified by white commodity text (reliable OCR), NOT the
        # orange-on-orange HAND IN button (low contrast — often unreadable).
        # Typical layout: row1 UNAVAILABLE, row2 commodity + HAND IN, row3 UNAVAILABLE.
        self.keys.send('UI_Right')
        sleep(0.3)
        self._draw_region(
            'pp_actions', actions_reg,
            f'Deliverables — find: {commodity} (ignore HAND IN OCR)',
            (255, 128, 0),
        )

        on_row = False
        for step in range(5):
            hl = self._highlight_blob_in_region(actions_reg, 'pp_deliver_row')
            logger.info(f'Deliverables row {step} highlight={hl!r}')
            # Subtle brown row highlight often fails contour detect — also try
            # matching commodity tokens if highlight crop is weak but non-empty.
            if self._blob_matches_commodity(hl, commodity):
                on_row = True
                self._draw_region(
                    'pp_actions', actions_reg,
                    f'On deliverables row: {commodity}',
                    (0, 255, 0),
                )
                break
            # Skip UNAVAILABLE rows when highlight OCR can read them
            if hl and 'UNAVAILABLE' in hl.upper() and not self._blob_matches_commodity(hl, commodity):
                self.keys.send('UI_Down')
                sleep(0.22)
                continue
            if step == 0 and not hl:
                # Highlight contour miss (common — row tint is weak) → 2nd-row path
                break
            self.keys.send('UI_Down')
            sleep(0.22)

        if not on_row:
            self._draw_region(
                'pp_actions', actions_reg,
                'Default: 2nd deliverables row (HAND IN commodity)',
                (0, 165, 255),
            )
            logger.info(
                f'Selecting 2nd DELIVERABLES row for {commodity!r} '
                f'(HAND IN button is not OCR-trusted)'
            )
            self.keys.send('UI_Left')
            sleep(0.15)
            self.keys.send('UI_Right')
            sleep(0.22)
            self.keys.send('UI_Down')  # Franchise Package → Industrial Equipment
            sleep(0.22)

        # Open qty popup (defaults to CANCEL — same as collect)
        self.keys.send('UI_Select')
        sleep(0.6)
        self._draw_region(
            'pp_actions', actions_reg,
            'Deliver popup — Up off CANCEL, max qty, confirm',
            (255, 128, 0),
        )

        self.keys.send('UI_Up', repeat=3)
        sleep(0.2)
        self.ap_ckb('log+vce', f'Maxing deliver quantity for {commodity}')
        self.keys.send('UI_Right', hold=4)
        sleep(0.15)
        self.keys.send('UI_Down')  # quantity → confirm (HAND IN)
        sleep(0.15)
        self.keys.send('UI_Select')
        sleep(0.55)

        cleared = False
        after = before
        for _ in range(25):
            sleep(0.4)
            self.cargo_parser.force_reread()
            after = self.cargo_parser.get_item_count(commodity)
            if after < before:
                cleared = True
                self.ap_ckb('log+vce', f'Delivered {before - after}t {commodity}')
                break

        self._leave_to_cockpit()
        if not cleared:
            self.ap_ckb(
                'log',
                f'Deliver failed — still holding {commodity} '
                f'(had {before}, still {after}).',
            )
            return False
        return True


class PassengerLounge:
    def __init__(self, station_services_in_ship: EDStationServicesInShip, ed_ap, ocr, keys, screen, cb):
        self.parent = station_services_in_ship
        self.ap = ed_ap
        self.ocr = ocr
        self.keys = keys
        self.screen = screen
        self.ap_ckb = cb

        # The rect is top left x, y, and bottom right x, y in fraction of screen resolution
        # Nav Panel region covers the entire navigation panel.
        self.reg = {'no_cmpl_missions': {'rect': [0.47, 0.77, 0.675, 0.85]},
                    'mission_dest_col': {'rect': [0.47, 0.41, 0.64, 0.85]},
                    'complete_mission_col': {'rect': [0.47, 0.22, 0.675, 0.85]}}

        self.no_cmpl_missions_row_width = 384  # Buy/sell item width in pixels at 1920x1080
        self.no_cmpl_missions_row_height = 70  # Buy/sell item height in pixels at 1920x1080
        self.mission_dest_row_width = 326  # Buy/sell item width in pixels at 1920x1080
        self.mission_dest_row_height = 70  # Buy/sell item height in pixels at 1920x1080
        self.complete_mission_row_width = 384  # Buy/sell item width in pixels at 1920x1080
        self.complete_mission_row_height = 70  # Buy/sell item height in pixels at 1920x1080


class CommoditiesMarket:
    def __init__(self, station_services_in_ship: EDStationServicesInShip, ed_ap, ocr, keys, screen, cb):
        self.parent = station_services_in_ship
        self.ap = ed_ap
        self.ocr = ocr
        self.keys = keys
        self.screen = screen
        self.ap_ckb = cb

        self.market_parser = MarketParser()
        self.cargo_parser = CargoParser()
        # The reg rect is top left x, y, and bottom right x, y in fraction of screen resolution at 1920x1080
        self.reg = {'cargo_col': {'rect': [0.13, 0.227, 0.19, 0.90]},
                    'commodity_name_col': {'rect': [0.19, 0.227, 0.41, 0.90]},
                    'supply_demand_col': {'rect': [0.42, 0.227, 0.49, 0.90]}}
        self.commodity_row_width = 422  # Buy/sell item width in pixels at 1920x1080
        self.commodity_row_height = 35  # Buy/sell item height in pixels at 1920x1080

    def _cargo(self, cargo_parser=None) -> CargoParser:
        """Prefer caller's cargo parser, else the shared waypoint one, else local."""
        if cargo_parser is not None:
            return cargo_parser
        try:
            return self.ap.waypoint.cargo_parser
        except Exception:
            return self.cargo_parser

    def select_buy(self, keys) -> bool:
        """ Select Buy. Assumes on Commodities Market screen. """

        # Select Buy
        keys.send("UI_Left", repeat=2)
        keys.send("UI_Up", repeat=4)

        keys.send("UI_Select")  # Select Buy

        sleep(0.5)  # give time to bring up list
        keys.send('UI_Right')  # Go to top of commodities list
        return True

    def select_sell(self, keys) -> bool:
        """ Select Buy. Assumes on Commodities Market screen. """

        # Select Buy
        keys.send("UI_Left", repeat=2)
        keys.send("UI_Up", repeat=4)

        keys.send("UI_Down")
        keys.send("UI_Select")  # Select Sell

        sleep(0.5)  # give time to bring up list
        keys.send('UI_Right')  # Go to top of commodities list
        return True

    def buy_commodity(self, keys, name: str, qty: int, free_cargo: int) -> tuple[bool, int]:
        """ Buy qty of commodity. If qty >= 9999 then buy as much as possible.
        Assumed to be in the commodities buy screen in the list.
        Confirms success via Cargo.json inventory delta (not UI alone).
        """

        # If we are updating requirement count, me might have all the qty we need
        if qty <= 0:
            return False, 0

        cargo = self._cargo()
        cargo.force_reread()
        before_count = cargo.get_item_count(name)

        # Determine if station sells the commodity!
        self.market_parser.get_market_data()
        if not self.market_parser.can_buy_item(name):
            self.ap_ckb('log+vce', f"'{name}' is not sold or has no stock at {self.market_parser.get_market_name()}.")
            logger.debug(f"Item '{name}' is not sold or has no stock at {self.market_parser.get_market_name()}.")
            return False, 0

        # Find commodity in market and return the index
        index = -1
        stock = 0
        buyable_items = self.market_parser.get_buyable_items()
        if buyable_items is not None:
            for i, value in enumerate(buyable_items):
                if value['Name_Localised'].upper() == name.upper():
                    index = i
                    stock = value['Stock']
                    logger.debug(f"Execute trade: Buy {name} (want {qty} of {stock} avail.) at position {index + 1}.")
                    break

        # Actual qty we can buy
        act_qty = min(qty, stock, free_cargo)
        if index < 0 or act_qty <= 0:
            return False, 0

        # See if we buy all and if so, remove the item to update the list, as the item will be removed
        # from the commodities screen, but the market.json will not be updated.
        buy_all = act_qty == stock
        if buy_all:
            for i, value in enumerate(self.market_parser.current_data['Items']):
                if value['Name_Localised'].upper() == name.upper():
                    # Set the stock bracket to 0, so it does not get included in available commodities list.
                    self.market_parser.current_data['Items'][i]['StockBracket'] = 0

        keys.send('UI_Up', hold=5.0)  # go up to top of list
        sleep(1.0)
        keys.send('UI_Down', hold=0.05, repeat=index)  # go down # of times user specified

        sleep(0.75)
        keys.send('UI_Select')  # Select that commodity

        if self.ap.debug_overlay:
            q = Quad.from_rect(self.parent.reg['buy_qty_box']['rect'])
            self.ap.overlay.overlay_quad_pct('buy_qty_box', q, (0, 255, 0), 2, 5)
            self.ap.overlay.overlay_paint()

        sleep(0.5)  # give time to popup
        keys.send('UI_Up', repeat=2)  # go up to quantity to buy (may not default to this)
        # Log the planned quantity
        self.ap_ckb('log+vce', f"Buying {act_qty} units of {name}.")
        logger.info(f"Attempting to buy {act_qty} units of {name}")
        # Increment count
        if qty >= 9999 or qty >= stock or qty >= free_cargo:
            keys.send("UI_Right", hold=4)
        else:
            keys.send("UI_Right", hold=0.04, repeat=act_qty)
        keys.send('UI_Down')
        keys.send('UI_Select')  # Select Buy
        sleep(0.5)

        # Confirm via Cargo.json — return actual delta, not the planned qty
        ok, after = cargo.wait_for_item_change(name, before_count, expect_increase=True, timeout=12.0)
        bought = max(0, after - before_count)
        if not ok or bought <= 0:
            self.ap_ckb('log', f"Buy not confirmed in Cargo.json for {name} (still {after}).")
            logger.error(f"Buy verify failed: {name} before={before_count} after={after}")
            return False, 0
        if bought != act_qty:
            logger.warning(f"Buy qty mismatch for {name}: planned {act_qty}, cargo delta {bought}")
            self.ap_ckb('log', f"Bought {bought} of {name} (planned {act_qty}) — confirmed via Cargo.json.")
        else:
            logger.info(f"Buy confirmed via Cargo.json: +{bought} {name} ({before_count} → {after})")
        return True, bought

    def sell_commodity(self, keys, name: str, qty: int, cargo_parser) -> tuple[bool, int]:
        """ Sell qty of commodity. If qty >= 9999 then sell as much as possible.
        Assumed to be in the commodities sell screen in the list.
        Confirms success via Cargo.json inventory delta (not UI alone).
        @param keys: Keys class for sending keystrokes.
        @param name: Name of the commodity.
        @param qty: Quantity to sell.
        @param cargo_parser: Current cargo to check if rare or demand=1 items exist in hold.
        @return: Sale successful (T/F) and Qty.
        """

        # If we are updating requirement count, me might have sold all we have
        if qty <= 0:
            return False, 0

        cargo = self._cargo(cargo_parser)
        cargo.force_reread()
        before_count = cargo.get_item_count(name)

        # Determine if station buys the commodity!
        self.market_parser.get_market_data()
        if not self.market_parser.can_sell_item(name):
            self.ap_ckb('log+vce', f"'{name}' is not bought at {self.market_parser.get_market_name()}.")
            logger.debug(f"Item '{name}' is not bought at {self.market_parser.get_market_name()}.")
            return False, 0

        # Find commodity in market and return the index
        index = -1
        demand = 0
        sellable_items = self.market_parser.get_sellable_items(cargo)
        if sellable_items is not None:
            for i, value in enumerate(sellable_items):
                if value['Name_Localised'].upper() == name.upper():
                    index = i
                    demand = value['Demand']
                    logger.debug(f"Execute trade: Sell {name} ({qty} of {demand} demanded) at position {index + 1}.")
                    break

        qty_in_cargo = before_count
        if qty_in_cargo <= 0:
            logger.info(f"Unable to sell {name}. None in cargo hold.")
            return False, 0

        # Qty we can sell. Unlike buying, we can sell more than the demand
        # But maybe not at all stations!
        act_qty = min(qty, qty_in_cargo)
        if index < 0 or act_qty <= 0:
            return False, 0

        keys.send('UI_Up', hold=5.0)  # go up to top of list
        sleep(1.0)
        keys.send('UI_Down', hold=0.05, repeat=index)  # go down # of times user specified

        sleep(0.75)
        keys.send('UI_Select')  # Select that commodity

        if self.ap.debug_overlay:
            q = Quad.from_rect(self.parent.reg['sell_qty_box']['rect'])
            self.ap.overlay.overlay_quad_pct('sell_qty_box', q, (0, 255, 0), 2, 5)
            self.ap.overlay.overlay_paint()

        sleep(0.5)  # give time for popup
        keys.send('UI_Up', repeat=2)  # make sure at top

        # Sell all if quantity is 9999 or if we are selling
        if act_qty >= 9999 or qty_in_cargo <= act_qty:
            self.ap_ckb('log+vce', f"Selling all our units of {name}.")
            logger.info(f"Attempting to sell all our units of {name}")
            keys.send("UI_Right", hold=4)
        else:
            self.ap_ckb('log+vce', f"Selling {act_qty} units of {name}.")
            logger.info(f"Attempting to sell {act_qty} units of {name}")
            keys.send('UI_Left', hold=4.0)  # Clear quantity to 0
            keys.send("UI_Right", hold=0.04, repeat=act_qty)

        keys.send('UI_Down')  # Down to the Sell button (already assume sell all)
        keys.send('UI_Select')  # Select to Sell all
        sleep(0.5)

        # Confirm via Cargo.json — return actual delta, not the planned qty
        ok, after = cargo.wait_for_item_change(name, before_count, expect_increase=False, timeout=12.0)
        sold = max(0, before_count - after)
        if not ok or sold <= 0:
            self.ap_ckb('log', f"Sell not confirmed in Cargo.json for {name} (still {after}).")
            logger.error(f"Sell verify failed: {name} before={before_count} after={after}")
            return False, 0
        if sold != act_qty and act_qty < 9999:
            logger.warning(f"Sell qty mismatch for {name}: planned {act_qty}, cargo delta {sold}")
            self.ap_ckb('log', f"Sold {sold} of {name} (planned {act_qty}) — confirmed via Cargo.json.")
        else:
            logger.info(f"Sell confirmed via Cargo.json: -{sold} {name} ({before_count} → {after})")
        return True, sold

    def capture_goods_panel(self):
        """ Get the location panel from within the nav panel.
        Returns an image, or None.
        """
        # Scale the regions based on the target resolution.
        region = self.parent.reg['commodity_column']
        img = self.ocr.capture_region_pct(region)
        if img is None:
            return False

        if self.ap.debug_overlay:
            # Offset to match the nav panel offset
            q = Quad.from_rect(self.parent.reg['commodity_column']['rect'])
            self.ap.overlay.overlay_quad_pix('capture_goods_panel', q, (0, 255, 0), 2, 5)
            self.ap.overlay.overlay_paint()

        return img


def dummy_cb(msg, body=None):
    pass


# Usage Example
if __name__ == "__main__":
    from ED_AP import EDAutopilot
    test_ed_ap = EDAutopilot(cb=dummy_cb)
    test_ed_ap.keys.activate_window = True
    svcs = EDStationServicesInShip(test_ed_ap, test_ed_ap.scr, test_ed_ap.keys, test_ed_ap.ap_ckb)
    # svcs.goto_station_services()
    # svcs.goto_commodities_market()

    while 1:
        load_calibrated_regions('EDStationServicesInShip', svcs.reg)

        for key, value in svcs.reg.items():
            commodities_market = Quad.from_rect(svcs.reg[key]['rect'])
            test_ed_ap.overlay.overlay_quad_pct(key, commodities_market, (0, 255, 0), 2, 7)

        # commodities_market = Quad.from_rect(svcs.reg['commodities_market']['rect'])
        # test_ed_ap.overlay.overlay_quad_pct('commodities_market', commodities_market, (0, 255, 0), 2, 7)
        #
        # commodity_column = Quad.from_rect(svcs.reg['commodity_column']['rect'])
        # test_ed_ap.overlay.overlay_quad_pct('commodity_column', commodity_column, (0, 255, 0), 2, 7)
        #
        # buy_qty_box = Quad.from_rect(svcs.reg['buy_qty_box']['rect'])
        # test_ed_ap.overlay.overlay_quad_pct('buy_qty_box', buy_qty_box, (0, 255, 0), 2, 7)

        test_ed_ap.overlay.overlay_paint()

        sleep(0.5)
