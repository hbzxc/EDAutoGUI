from __future__ import annotations

import json
import logging
import os
from copy import copy
from time import sleep

import cv2
import numpy as np

from EDAP_data import GuiFocusExternalPanel
from EDlogger import logger
from Screen_Regions import Quad, Point, load_calibrated_regions
from StatusParser import StatusParser
from Screen import crop_image_by_pct

"""
File:navPanel.py    

Description:
  TBD 

Author: Stumpii
"""


def image_perspective_transform(image, src_quad: Quad):
    """ Performs warping of the nav panel image and returns the resulting image.
    The warping removes the perspective slanting of all sides so the
    returning image has vertical columns and horizontal rows for matching
    or OCR.
    @param image: The image used to generate the transform.
    @param src_quad: A quad to transform, in percent of the image size.
    @return:
        dst - The transformed image.
        m - The transform used to deskew the image.
        rev - The reverse transform used skew an overlay to match the original.
    """
    # Existing size
    h, w, ch = image.shape

    # Source
    source_coord = src_quad.to_list()
    pts1 = np.float32(source_coord)

    # Destination
    output_coord = [[0, 0], [w, 0], [w, h], [0, h]]
    pts2 = np.float32(output_coord)

    # Calc and perform transform
    m = cv2.getPerspectiveTransform(pts1, pts2)
    dst = cv2.warpPerspective(image, m, (w, h))

    # Calc the reverse transform to allow us to skew any overlays
    rev = cv2.getPerspectiveTransform(pts2, pts1)

    # Return the image and the transforms
    return dst, m, rev


def image_reverse_perspective_transform(image, src_quad: Quad, rev_transform) -> Quad:
    """ Performs warping of points and returns the transformed (warped) points.
    Used to calculate overlay graphics for display over the navigation panek, which is warped.
    @param image: The straightened image from the perspective transform function.
    @param src_quad: A quad to transform, in percent of the image size.
    @param rev_transform: The reverse transform created by the perspective transform function.
    @return: A quad representing the input quad, reverse transformed. Return quad is in pixel relative to the origin
    of the image (0, 0).
    """
    # Existing size
    h, w, ch = image.shape

    # Scale from percent of nav panel to pixels
    q = copy(src_quad)
    q.scale_from_origin(w, h)

    # Source
    source_coord = q.to_list()
    # Convert 2D to 3D array for transform
    src_arr = np.float32(source_coord).reshape(-1, 1, 2)

    # Transform the array of coordinates to the skew of the nav panel
    dst_arr = cv2.perspectiveTransform(src_arr, rev_transform)

    # Convert 3D results to 2D array for results
    dst_arr_2d = dst_arr.reshape(-1, dst_arr.shape[-1])
    # Convert to list of points
    pts = dst_arr_2d.tolist()
    # Create a quad from the points
    q_out = Quad.from_list(pts)
    return q_out


def rects_to_quadrilateral(rect_tlbr: Quad, rect_bltr: Quad) -> Quad:
    """
    Convert two rectangles that cover the points of the nav panel to a quad.
    rect - [L, T, R, B]
    The panel is rotated slightly anti-clockwise
    """
    q = Quad(Point(rect_tlbr.left, rect_tlbr.top),
             Point(rect_bltr.right, rect_bltr.top),
             Point(rect_tlbr.right, rect_tlbr.bottom),
             Point(rect_bltr.left, rect_bltr.bottom))
    return q


class EDNavigationPanel:
    """ The Navigation (Left hand) Ship Status Panel. """

    def __init__(self, ed_ap, screen, keys, cb):
        self.ap = ed_ap
        self.ocr = ed_ap.ocr
        self.screen = screen
        self.keys = keys
        self.ap_ckb = cb
        self.locale = self.ap.locale
        self.status_parser = StatusParser()

        self.navigation_tab_text = self.locale["NAV_PNL_TAB_NAVIGATION"]
        self.transactions_tab_text = self.locale["NAV_PNL_TAB_TRANSACTIONS"]
        self.contacts_tab_text = self.locale["NAV_PNL_TAB_CONTACTS"]
        self.target_tab_text = self.locale["NAV_PNL_TAB_TARGET"]
        self.request_docking_text = self.locale["NAV_PNL_REQUEST_DOCKING"]

        # The rect is [L, T, R, B], top left x, y, and bottom right x, y in fraction of screen resolution
        # Nav Panel region covers the entire navigation panel.
        self.reg = {'panel_bounds1': {'rect': [0.0, 0.2, 0.7, 0.35]},
                    'panel_bounds2': {'rect': [0.0, 0.2, 0.7, 0.35]},
                    }
        # tab_bar needs enough height to include the full highlighted tab text (not clipped).
        # 0.11 was clipping tab highlights on some FOVs; 0.16 keeps the orange selected tab fully inside.
        # nav_pnl_tab is the MINIMUM highlight size filter (not a crop). CONTACTS/TARGET are
        # much shorter than NAVIGATION/TRANSACTIONS, so min width must stay low or those tabs
        # are rejected before OCR ever runs.
        # location_panel: contacts list + detail/action pane (must reach the right edge so
        # REQUEST DOCKING is not clipped). nav_pnl_location is a MINIMUM highlight size
        # filter — width 1.0 was requiring a full-panel-wide row and rejected the button.
        self.sub_reg = {'tab_bar': {'rect': [0.0, 0.0, 1.0, 0.16]},
                        'location_panel': {'rect': [0.20, 0.28, 1.0, 1.0]},
                        'nav_pnl_tab': {'rect': [0.0, 0.0, 0.05, 0.22]},
                        'nav_pnl_location': {'rect': [0.0, 0.0, 0.18, 0.045]},
                        'request_docking': {'rect': [0.40, 0.62, 1.0, 1.0]},
                        }
        self.panel_quad_pct = Quad()
        self.panel_quad_pix = Quad()
        self.panel = None
        self._transform = None  # Warp transform to deskew the Nav panel
        self._rev_transform = None  # Reverse warp transform to skew to match the Nav panel
        self.debug_dump_folder = './debug-output/docking'

        # Load custom regions from file
        load_calibrated_regions('EDNavigationPanel', self.reg)

        self.customize_regions()

    def _debug_images_enabled(self) -> bool:
        return bool(getattr(self.ap, 'debug_ocr', False) or getattr(self.ap, 'debug_images', False))

    def _vision_overlay_enabled(self) -> bool:
        """True when Debug Overlay or Enable CV View should show where nav/dock vision looks."""
        return bool(getattr(self.ap, 'debug_overlay', False) or getattr(self.ap, 'cv_view', False))

    def _maybe_imwrite(self, path: str, image):
        """Write image only when DebugOCR / DebugImages is enabled."""
        if image is None or not self._debug_images_enabled():
            return
        folder = os.path.dirname(path)
        if folder and not os.path.exists(folder):
            os.makedirs(folder)
        cv2.imwrite(path, image)

    def _show_cv_image(self, window_name: str, image, title_lines: list[str] | None = None):
        """Show a CV View OpenCV window for the crop currently being inspected."""
        if not getattr(self.ap, 'cv_view', False) or image is None:
            return
        try:
            display = image.copy()
            if len(display.shape) == 2:
                display = cv2.cvtColor(display, cv2.COLOR_GRAY2BGR)
            if title_lines:
                bar_h = 16 + 14 * len(title_lines)
                display = cv2.rectangle(display, (0, 0), (max(display.shape[1], 400), bar_h), (0, 0, 0), -1)
                for i, line in enumerate(title_lines):
                    cv2.putText(display, line, (4, 14 + i * 14),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1, cv2.LINE_AA)
            cv2.imshow(window_name, display)
            x = getattr(self.ap, 'cv_view_x', 10)
            y = getattr(self.ap, 'cv_view_y', 10)
            # Stagger docking vision windows so they don't stack on top of each other
            offsets = {
                'nav_panel': (0, 0),
                'nav_tab_bar': (0, 220),
                'nav_location': (420, 0),
                'nav_selected': (420, 220),
            }
            ox, oy = offsets.get(window_name, (0, 0))
            cv2.moveWindow(window_name, x + ox, y + oy)
            cv2.waitKey(1)
        except Exception as e:
            logger.debug(f'CV View window failed ({window_name}): {e}')

    def _overlay_panel_region(self, key: str, sub_reg_rect: list[float], color=(0, 255, 0), duration=5):
        """Draw a nav-panel sub-region (percent of straightened panel) onto the ED overlay."""
        if not self._vision_overlay_enabled() or self.panel is None or self._rev_transform is None:
            return
        try:
            sub_quad = Quad.from_rect(sub_reg_rect)
            q_out = image_reverse_perspective_transform(self.panel, sub_quad, self._rev_transform)
            q_out.offset(self.panel_quad_pix.left, self.panel_quad_pix.top)
            self.ap.overlay.overlay_quad_pix(key, q_out, color, 2, duration)
            self.ap.overlay.overlay_paint()
        except Exception as e:
            logger.debug(f'Nav overlay region failed ({key}): {e}')

    def _overlay_selected_in_location(self, key: str, selected_quad: Quad, label: str = '', color=(0, 255, 0)):
        """Overlay a highlighted row found inside the location panel crop."""
        if not self._vision_overlay_enabled() or selected_quad is None or self.panel is None:
            return
        try:
            loc_pnl_quad = Quad.from_rect(self.sub_reg['location_panel']['rect'])
            q = copy(selected_quad)
            q.scale_from_origin(loc_pnl_quad.width, loc_pnl_quad.height)
            q.offset(loc_pnl_quad.left, loc_pnl_quad.top)
            q_out = image_reverse_perspective_transform(self.panel, q, self._rev_transform)
            q_out.offset(self.panel_quad_pix.left, self.panel_quad_pix.top)
            self.ap.overlay.overlay_quad_pix(key, q_out, color, 2)
            if label:
                self.ap.overlay.overlay_floating_text(
                    f'{key}_text', label, q_out.left, max(0, q_out.top - 25), color)
            self.ap.overlay.overlay_paint()
        except Exception as e:
            logger.debug(f'Nav selected overlay failed ({key}): {e}')

    def dump_docking_failure(self, reason: str, panel_img=None, ocr_text: str = ''):
        """Timestamped dump of panel crop + OCR text for docking failures."""
        try:
            if not os.path.exists(self.debug_dump_folder):
                os.makedirs(self.debug_dump_folder)
            from datetime import datetime
            stamp = datetime.now().strftime("%Y-%m-%d %H-%M-%S.%f")[:-3]
            safe_reason = "".join(c if c.isalnum() or c in (' ', '-', '_') else '_' for c in reason)[:80]
            base = f'{self.debug_dump_folder}/{stamp} {safe_reason}'
            img = panel_img if panel_img is not None else self.panel
            if img is not None:
                cv2.imwrite(f'{base}.png', img)
            with open(f'{base}.txt', 'w', encoding='utf-8') as f:
                f.write(f'reason: {reason}\n')
                f.write(f'ocr: {ocr_text}\n')
                f.write(f'journal_status: {self.ap.jn.ship_state().get("status")}\n')
                f.write(f'no_dock_reason: {self.ap.jn.ship_state().get("no_dock_reason")}\n')
            logger.info(f'Docking failure dump written: {base}')
        except Exception as e:
            logger.warning(f'Failed to write docking dump: {e}')

    def customize_regions(self):
        # Produce quadrilateral from the two bounds rectangles
        reg1 = Quad.from_rect(self.reg['panel_bounds1']['rect'])
        reg2 = Quad.from_rect(self.reg['panel_bounds2']['rect'])
        self.panel_quad_pct = rects_to_quadrilateral(reg1, reg2)
        self.panel_quad_pix = copy(self.panel_quad_pct)
        self.panel_quad_pix.scale_from_origin(self.ap.scr.screen_width, self.ap.scr.screen_height)

    def capture_panel_straightened(self):
        """ Grab the image based on the panel coordinates.
        Returns an unfiltered image, either from screenshot or provided image, or None if an image cannot
        be grabbed.
        """
        if self.panel_quad_pct is None:
            logger.warning(f"Nav Panel Calibration has not been performed. Cannot continue.")
            self.ap_ckb('log', 'Nav Panel Calibration has not been performed. Cannot continue.')
            return None

        # Get the nav panel image based on the region
        image = self.screen.get_screen(self.panel_quad_pix.left, self.panel_quad_pix.top,
                                       self.panel_quad_pix.right, self.panel_quad_pix.bottom, rgb=False)
        self._maybe_imwrite(f'test/nav-panel/out/nav_panel_original.png', image)

        # Offset the panel co-ords to match the cropped image (i.e. starting at 0,0)
        panel_quad_pix_off = copy(self.panel_quad_pix)
        panel_quad_pix_off.offset(-panel_quad_pix_off.left, -panel_quad_pix_off.top)

        # Straighten the image
        straightened, trans, rev_trans = image_perspective_transform(image, panel_quad_pix_off)
        # Store the transforms
        self._transform = trans
        self._rev_transform = rev_trans
        # Write the file
        self._maybe_imwrite(f'test/nav-panel/out/nav_panel_straight.png', straightened)

        if self._vision_overlay_enabled():
            self.ap.overlay.overlay_quad_pct('nav_panel_active', self.panel_quad_pct, (0, 255, 0), 2, 5)
            self.ap.overlay.overlay_paint()
        self._show_cv_image('nav_panel', straightened, ['Nav panel (deskewed)'])

        return straightened

    def capture_tab_bar(self):
        """ Get the tab bar (NAVIGATION/TRANSACTIONS/CONTACTS/TARGET).
        Returns an image, or None.
        """
        # Scale the regions based on the target resolution.
        self.panel = self.capture_panel_straightened()
        if self.panel is None:
            return None

        # Convert region rect to quad
        tab_bar_quad = Quad.from_rect(self.sub_reg['tab_bar']['rect'])
        # Crop the image to the extents of the quad
        tab_bar = crop_image_by_pct(self.panel, tab_bar_quad)
        self._maybe_imwrite(f'test/nav-panel/out/tab_bar.png', tab_bar)

        self._overlay_panel_region('nav_panel_tab_bar', self.sub_reg['tab_bar']['rect'])
        self._show_cv_image('nav_tab_bar', tab_bar, ['Tab bar OCR region'])

        return tab_bar

    def capture_location_panel(self):
        """ Get the location panel from within the nav panel.
        Returns an image, or None.
        """
        # Scale the regions based on the target resolution.
        nav_panel = self.capture_panel_straightened()
        if nav_panel is None:
            return None

        # Convert region rect to quad
        location_panel_quad = Quad.from_rect(self.sub_reg['location_panel']['rect'])
        # Crop the image to the extents of the quad
        location_panel = crop_image_by_pct(nav_panel, location_panel_quad)
        self._maybe_imwrite(f'test/nav-panel/out/location_panel.png', location_panel)

        self._overlay_panel_region('nav_panel_location_panel', self.sub_reg['location_panel']['rect'])
        self._show_cv_image('nav_location', location_panel, ['Location / contacts list region'])

        return location_panel

    def show_panel(self):
        """ Shows the Nav Panel. Opens the Nav Panel if not already open.
        Returns True if successful, else False.
        """
        # Is nav panel active?
        active, active_tab_name = self.is_panel_active()
        if active:
            # Store image
            image = self.screen.get_screen_full()
            self._maybe_imwrite(f'test/nav-panel/nav_panel_full.png', image)
            return active, active_tab_name
        else:
            print("Open Nav Panel")
            self.ap.ship_control.goto_cockpit_view()
            self.keys.send("HeadLookReset")

            self.keys.send('UIFocus', state=1)
            self.keys.send('UI_Left')
            self.keys.send('UIFocus', state=0)
            sleep(0.5)

            # Check if it opened
            active, active_tab_name = self.is_panel_active()
            if active:
                # Store image
                image = self.screen.get_screen_full()
                self._maybe_imwrite(f'test/nav-panel/nav_panel_full.png', image)
                return active, active_tab_name
            else:
                return False, ""

    def hide_panel(self):
        """ Hides the Nav Panel if open.
        """
        # Is nav panel active?
        if self.status_parser.get_gui_focus() == GuiFocusExternalPanel:
            self.ap.ship_control.goto_cockpit_view()

    def _match_active_tab_name(self, ocr_textlist) -> tuple[str, float]:
        """Match OCR of the highlighted tab to a known tab name.
        Uses substring first, then fuzzy similarity (OCR often drops/mangles letters on ED HUD fonts).
        @return: (matched_tab_name_or_empty, best_similarity)
        """
        if ocr_textlist is None:
            return '', 0.0
        if isinstance(ocr_textlist, (list, tuple)):
            tokens = [str(t).strip() for t in ocr_textlist if str(t).strip()]
            joined = ' '.join(tokens)
        else:
            tokens = [str(ocr_textlist).strip()]
            joined = tokens[0]
        joined_u = joined.upper()
        candidates = [
            self.navigation_tab_text,
            self.transactions_tab_text,
            self.contacts_tab_text,
            self.target_tab_text,
        ]
        for name in candidates:
            if not name:
                continue
            name_u = name.upper()
            if name_u in joined_u:
                return name, 1.0
            for tok in tokens:
                tok_u = tok.upper()
                # Require meaningful token length so single-letter OCR noise cannot match
                if len(tok_u) < 3:
                    continue
                if name_u in tok_u or tok_u in name_u:
                    return name, 1.0

        best_name = ''
        best_sim = 0.0
        compare_texts = tokens + ([joined] if joined not in tokens else [])
        for name in candidates:
            if not name:
                continue
            for sample in compare_texts:
                sim = self.ocr.string_similarity(name, sample)
                if sim > best_sim:
                    best_sim = sim
                    best_name = name
        # CONTACTS/TARGET are short; keep threshold moderate for HUD OCR noise
        if best_sim >= 0.55:
            return best_name, best_sim
        return '', best_sim

    def is_panel_active(self, allow_cycle: bool = True, tries: int = 10) -> (bool, str):
        """ Determine if the Nav Panel is open and if so, which tab is active.
            Returns True if active, False if not and also the string of the tab name.
        @param allow_cycle: If True, CycleNextPanel on unrecognized tabs (initial open).
            Set False when verifying after an intentional tab switch so we don't leave CONTACTS.
        @param tries: Attempts before giving up.
        """
        # Check if nav panel is open
        if not self.status_parser.wait_for_gui_focus(GuiFocusExternalPanel, 3):
            logger.debug("is_nav_panel_active: right panel not focused")
            return False, ""

        # Try this 'n' times before giving up
        tab_text = ""
        for i in range(tries):
            # Is open, so proceed
            tab_bar = self.capture_tab_bar()
            if tab_bar is None:
                return False, ""

            item = Quad.from_rect(self.sub_reg['nav_pnl_tab']['rect'])
            img_selected, _, ocr_textlist, quad = self.ocr.get_highlighted_item_data(tab_bar, item, 'nav panel')
            if img_selected is not None:
                matched, sim = self._match_active_tab_name(ocr_textlist)
                label = f'Tab OCR: {str(ocr_textlist)} -> {matched or "?"} ({sim:.2f})'
                if self._vision_overlay_enabled() and quad is not None:
                    tab_bar_quad = Quad.from_rect(self.sub_reg['tab_bar']['rect'])
                    # Convert to a percentage of the nav panel
                    q = copy(quad)
                    q.scale_from_origin(tab_bar_quad.width, tab_bar_quad.height)

                    # Transform the array of coordinates to the skew of the nav panel
                    q_out = image_reverse_perspective_transform(self.panel, q, self._rev_transform)
                    # Offset to match the nav panel offset
                    q_out.offset(self.panel_quad_pix.left, self.panel_quad_pix.top)

                    # Overlay OCR result
                    self.ap.overlay.overlay_floating_text('nav_panel_item_text', label, q_out.left, q_out.top - 25,                                                         (0, 255, 0))
                    self.ap.overlay.overlay_quad_pix('nav_panel_item', q_out, (0, 255, 0), 2)
                    self.ap.overlay.overlay_paint()
                self._show_cv_image('nav_selected', img_selected, [label])
                logger.info(label)

                if matched:
                    tab_text = matched
                    break
                else:
                    logger.warning(f'Unrecognized highlighted tab OCR: {ocr_textlist} (best sim={sim:.2f})')
            else:
                # Common with low Interface Brightness or clipped tab_bar crop
                logger.warning(
                    'No highlighted tab found in tab bar '
                    '(raise Interface Brightness; check CV View / nav_tab_bar).'
                )
                self._show_cv_image('nav_tab_bar', tab_bar, ['No highlighted tab contour found'])

            if not allow_cycle:
                sleep(0.35)
                continue

            # Wait and retry
            sleep(1)

            # In case we are on a picture tab, cycle to the next tab
            self.keys.send('CycleNextPanel')

        # Return Tab text or nothing
        if tab_text != "":
            return True, tab_text
        else:
            return False, ""

    def show_navigation_tab(self) -> bool | None:
        """ Shows the NAVIGATION tab of the Nav Panel. Opens the Nav Panel if not already open.
        Returns True if successful, else False.
        """
        # Show nav panel
        active, active_tab_name = self.show_panel()
        if active is None:
            return None
        if not active:
            print("Nav Panel could not be opened")
            return False
        elif active_tab_name == self.navigation_tab_text:
            # Do nothing
            return True
        elif active_tab_name == self.transactions_tab_text:
            self.keys.send('CycleNextPanel', repeat=3)
            return True
        elif active_tab_name == self.contacts_tab_text:
            self.keys.send('CycleNextPanel', repeat=2)
            return True
        elif active_tab_name == self.target_tab_text:
            self.keys.send('CycleNextPanel', repeat=1)
            return True
        return False

    def show_contacts_tab(self) -> bool | None:
        """ Shows the CONTACTS tab of the Nav Panel. Opens the Nav Panel if not already open.
        Returns True if successful, else False. Confirms Contacts is active via OCR after cycling.
        If OCR cannot read the short CONTACTS highlight but we cycled from a known tab,
        trust the cycle count (REQUEST DOCKING OCR remains the fail-closed gate).
        """
        # Show nav panel
        active, active_tab_name = self.show_panel()
        if active is None:
            return None
        if not active:
            print("Nav Panel could not be opened")
            return False
        start_tab = active_tab_name
        # ED needs a beat between panel cycles or repeats get coalesced
        tab_repeat_delay = 0.35
        if active_tab_name == self.navigation_tab_text:
            self.keys.send('CycleNextPanel', repeat=2, repeat_delay=tab_repeat_delay)
        elif active_tab_name == self.transactions_tab_text:
            self.keys.send('CycleNextPanel')
        elif active_tab_name == self.contacts_tab_text:
            # Already on Contacts
            return True
        elif active_tab_name == self.target_tab_text:
            self.keys.send('CycleNextPanel', repeat=3, repeat_delay=tab_repeat_delay)
        else:
            return False

        # Confirm Contacts tab is active after cycling (do NOT cycle away on OCR miss)
        sleep(0.6)
        active, active_tab_name = self.is_panel_active(allow_cycle=False, tries=5)
        if active and active_tab_name == self.contacts_tab_text:
            return True

        # Cycle-trust fallback: NAVIGATION OCR works; CONTACTS highlight is often too short
        # for contour+OCR. We already moved a fixed number of tabs from a known start.
        logger.warning(
            f'Contacts tab OCR unverified (got {active_tab_name!r}); '
            f'proceeding with CycleNextPanel trust from {start_tab}'
        )
        return True

    def lock_destination(self, dst_name) -> bool:
        """ Checks if destination is already locked and if not, Opens Nav Panel, Navigation Tab,
        scrolls locations and if the requested location is found, lock onto destination. Close Nav Panel.
        Returns True if the destination is already locked, or if it is successfully locked.
        """
        # Checks if the desired destination is already locked
        status = self.status_parser.get_cleaned_data()
        if status['Destination_Name']:
            cur_dest = status['Destination_Name']
            # print(f"wanted dest: {dst_name}. Current dest: {cur_dest}")
            if cur_dest.upper() == dst_name.upper():
                return True

        res = self.show_navigation_tab()
        if not res:
            print("Nav Panel could not be opened")
            return False

        found = self.find_destination_in_list(dst_name)
        if found:
            self.keys.send("UI_Select", repeat=2)  # Select it and lock target
        else:
            return False

        self.hide_panel()
        return found

    def request_docking(self) -> bool:
        """ Request docking via Contacts tab with OCR verification of REQUEST DOCKING.
        Fail closed if Contacts or the request option cannot be confirmed.
        """
        res = self.show_contacts_tab()
        if res is None:
            return False
        if not res:
            print("Contacts Panel could not be opened")
            self.ap.bump_telemetry('dock_ocr_fail')
            self.dump_docking_failure('contacts_tab_failed')
            return False

        # On the CONTACT TAB, go to top selection, then right to "REQUEST DOCKING"
        self.keys.send("UI_Down")  # go down
        self.keys.send('UI_Up', hold=2)  # go to top row
        self.keys.send('UI_Right')
        sleep(0.35)

        # OCR-confirm REQUEST DOCKING (or locale equivalent) before selecting.
        # Paddle often returns split/reversed tokens on dark-on-orange HUD text
        # (e.g. ['DOCKING', 'REQUEST']); join + word-set match handles that.
        sim_match = 0.45
        ocr_text = ''
        verified = False
        want = self.request_docking_text
        want_u = want.upper()
        want_words = [w for w in want_u.split() if w]

        def _normalize_ocr_text(ocr_textlist) -> str:
            if not ocr_textlist:
                return ''
            if isinstance(ocr_textlist, (list, tuple)):
                return ' '.join(str(t).strip() for t in ocr_textlist if str(t).strip())
            return str(ocr_textlist).strip()

        def _is_request_docking(text: str) -> tuple[bool, float]:
            text_u = (text or '').upper()
            sim = self.ocr.string_similarity(want, text_u)
            if want_u in text_u:
                return True, max(sim, 1.0)
            # Token-order independent: both words present (REQUEST + DOCKING)
            if want_words and all(w in text_u for w in want_words):
                return True, max(sim, 0.9)
            # Fuzzy only if the OCR string is long enough to be the full phrase
            if sim >= sim_match and len(text_u) >= max(8, int(len(want_u) * 0.6)):
                return True, sim
            return False, sim

        for attempt in range(3):
            loc_panel = self.capture_location_panel()
            if loc_panel is None:
                sleep(0.3)
                continue

            item = Quad.from_rect(self.sub_reg['nav_pnl_location']['rect'])
            # Several orange rows can exist (station row + REQUEST DOCKING). Try each.
            candidates = self.ocr.get_highlighted_item_candidates(loc_panel, item, max_candidates=6)
            if not candidates:
                # Dedicated bottom-right action-button crop
                if self.panel is not None:
                    rd_quad = Quad.from_rect(self.sub_reg['request_docking']['rect'])
                    rd_crop = crop_image_by_pct(self.panel, rd_quad)
                    self._show_cv_image('nav_selected', rd_crop, ['ReqDock: action-button crop'])
                    self._overlay_panel_region('dock_request_region', self.sub_reg['request_docking']['rect'],
                                               (255, 165, 0), 5)
                    candidates = [(rd_crop, None)]
                    # Also consider whole location panel OCR as last resort
                    candidates.append((loc_panel, None))
                else:
                    candidates = [(loc_panel, None)]

            ok = False
            sim = 0.0
            img_selected = None
            sel_quad = None
            for crop, quad in candidates:
                if crop is None:
                    continue
                ocr_textlist = self.ocr.image_simple_ocr(crop)
                ocr_text = _normalize_ocr_text(ocr_textlist)
                ok, sim = _is_request_docking(ocr_text)
                if not ok:
                    boosted = self.ocr._boost_highlight_for_ocr(crop)
                    ocr_textlist = self.ocr.image_simple_ocr(boosted)
                    ocr_text = _normalize_ocr_text(ocr_textlist)
                    ok, sim = _is_request_docking(ocr_text)
                img_selected = crop
                sel_quad = quad
                if ok:
                    break

            logger.info(f'Request docking OCR sim={sim:.3f} text={ocr_text!r}')
            label = f'ReqDock: {ocr_text} ({sim:.2f} > {sim_match:.2f})'
            if sel_quad is not None:
                self._overlay_selected_in_location('dock_selected', sel_quad, label)
            if img_selected is not None:
                self._show_cv_image('nav_selected', img_selected, [label, f'want: {want}'])
            if ok:
                verified = True
                break

            if self._vision_overlay_enabled() and not candidates:
                self.ap.overlay.overlay_floating_text(
                    'dock_ocr', 'ReqDock: no highlighted item', 50, 80, (0, 0, 255))
                self.ap.overlay.overlay_paint()
            sleep(0.3)

        if not verified:
            self.ap.bump_telemetry('dock_ocr_fail')
            self.dump_docking_failure('request_docking_ocr_failed', self.panel, ocr_text)
            self.ap_ckb('log', f'Request Docking OCR failed: {ocr_text}')
            self.hide_panel()
            return False

        self.keys.send('UI_Select')
        sleep(0.3)
        self.hide_panel()
        return True

    def scroll_to_top_of_list(self) -> bool | None:
        """ Attempts to scroll to the top of the list by holding 'up' and waiting until the resulting OCR
        stops changing. This should be at the top of the list.
        """
        self.keys.send("UI_Down")  # go down in case we are at the top and don't want to go to the bottom
        self.keys.send("UI_Up", state=1)  # got to top row

        ocr_textlist_last = ""
        tries = 0
        in_list = False  # Have we seen one item yet? Prevents quiting if we have not selected the first item.
        while 1:
            # Get the location panel image
            loc_panel = self.capture_location_panel()
            if loc_panel is None:
                return None

            # Find the selected item/menu (solid orange)
            item = Quad.from_rect(self.sub_reg['nav_pnl_location']['rect'])
            img_selected, q = self.ocr.get_highlighted_item_in_image(loc_panel, item)

            # Check if end of list.
            if img_selected is None and in_list:
                #logger.debug(f"Off end of list. Did not find '{dst_name}' in list.")
                self.keys.send("UI_Up", state=0)  # got to top row
                return False

            # OCR the selected item
            ocr_textlist = self.ocr.image_simple_ocr(img_selected)
            if ocr_textlist is not None:
                # Check if list has not changed (we are at the top)
                if ocr_textlist == ocr_textlist_last:
                    tries = tries + 1
                else:
                    tries = 0
                    ocr_textlist_last = ocr_textlist

                # Require some counts in case we hit multiple 'UNIDENTIFIED SIGNAL SOURCE',
                # 'CONFLICT ZONE' or other repetitive text
                if tries >= 3:
                    self.keys.send("UI_Up", state=0)  # got to top row
                    return True

    def find_destination_in_list(self, dst_name) -> bool:
        # tries is the number of rows to go through to find the item looking for
        # the Nav Panel should be filtered to reduce the number of rows in the list
        q_out = None

        # Scroll to top of list
        res = self.scroll_to_top_of_list()
        if not res:
            logger.debug(f"Unable to scroll to top of list.")
            return False

        y_last = -1
        in_list = False  # Have we seen one item yet? Prevents quiting if we have not selected the first item.
        while 1:
            # Get the location panel image
            loc_panel = self.capture_location_panel()
            if loc_panel is None:
                return False

            # Find the selected item/menu (solid orange)
            item = Quad.from_rect(self.sub_reg['nav_pnl_location']['rect'])
            img_selected, quad = self.ocr.get_highlighted_item_in_image(loc_panel, item)

            # Check if end of list.
            if img_selected is None and in_list:
                logger.debug(f"Off end of list. Did not find '{dst_name}' in list.")
                return False

            # Check if this item is above the last item (we cycled to top). The quad is a percent decimal (0.0 - 1.0).
            if quad.top < y_last - 0.1:
                logger.debug(f"Cycled back to top. Did not find '{dst_name}' in list.")
                return False
            else:
                y_last = quad.top

            # OCR the selected item
            sim_match = 0.8  # Similarity match 0.0 - 1.0 for 0% - 100%)
            ocr_textlist = self.ocr.image_simple_ocr(img_selected)
            if ocr_textlist is not None:
                sim = self.ocr.string_similarity(f"['{dst_name.upper()}']", str(ocr_textlist))
                label = f'{str(ocr_textlist)} {round(sim, 4)} > {sim_match}'
                self._overlay_selected_in_location('nav_panel_item', quad, label)
                self._show_cv_image('nav_selected', img_selected, [label, f'want: {dst_name}'])

                #print(f"Similarity of ['{dst_name.upper()}'] and {str(ocr_textlist)} is {sim}")
                if sim > sim_match:
                    logger.debug(f"Found '{dst_name}' in list.")
                    return True
                else:
                    in_list = True
                    self.keys.send("UI_Down")  # up to next item


def dummy_cb(msg, body=None):
    pass


# Usage Example
if __name__ == "__main__":
    logger.setLevel(logging.DEBUG)  # Default to log all debug when running this file.
    from ED_AP import EDAutopilot

    ap = EDAutopilot(cb=dummy_cb)
    ap.keys.activate_window = True  # Helps with single steps testing

    from Screen import set_focus_elite_window, crop_image_by_pct

    set_focus_elite_window()
    nav_pnl = EDNavigationPanel(ap, ap.scr, ap.keys, dummy_cb)
    nav_pnl.request_docking()
