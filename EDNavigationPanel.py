from __future__ import annotations

import json
import logging
import os
import re
import time
from copy import copy
from time import sleep

import cv2
import numpy as np

from EDAP_data import GuiFocusExternalPanel, Flags2SupercruiseAssistActive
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
        # Destination we last armed via Nav SCA select (Status SCA flag may lag until align+throttle)
        self._sca_armed_dest = ''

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
        # Identify only — never CycleNextPanel here (that walks tabs off start)
        active, active_tab_name = self.is_panel_active(allow_cycle=False)
        if active:
            # Store image
            image = self.screen.get_screen_full()
            self._maybe_imwrite(f'test/nav-panel/nav_panel_full.png', image)
            return active, active_tab_name

        # Open and give Status.json / OCR time to catch up; retry a few times
        for attempt in range(1, 4):
            print(f"Open Nav Panel (attempt {attempt}/3)")
            self.ap.ship_control.goto_cockpit_view()
            self.keys.send("HeadLookReset")

            self.keys.send('UIFocus', state=1)
            self.keys.send('UI_Left')
            self.keys.send('UIFocus', state=0)
            sleep(1.0 if attempt == 1 else 1.4)

            active, active_tab_name = self.is_panel_active(allow_cycle=False, tries=16)
            if active:
                image = self.screen.get_screen_full()
                self._maybe_imwrite(f'test/nav-panel/nav_panel_full.png', image)
                return active, active_tab_name
            logger.warning(f'Nav Panel not focused after open attempt {attempt}/3')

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

    def is_panel_active(self, allow_cycle: bool = False, tries: int = 16) -> (bool, str):
        """ Determine if the Nav Panel is open and if so, which tab is active.
            Returns True if active, False if not and also the string of the tab name.
        @param allow_cycle: Unused (kept for callers). Never cycles tabs while identifying —
            CycleNextPanel walks NAVIGATION/TRANSACTIONS/CONTACTS/TARGET.
        @param tries: OCR attempts before giving up on the tab label (panel may still be open).
        """
        _ = allow_cycle
        # Check if nav panel is open (Status.json can lag after UIFocus)
        if not self.status_parser.wait_for_gui_focus(GuiFocusExternalPanel, 3):
            logger.debug("is_nav_panel_active: right panel not focused")
            return False, ""

        # Try this 'n' times before giving up on tab OCR
        tab_text = ""
        for i in range(tries):
            # Is open, so proceed
            tab_bar = self.capture_tab_bar()
            if tab_bar is None:
                sleep(0.45)
                continue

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
                # Low Interface Brightness → no contour; very high → bloom can also confuse OCR
                if i == 0 or (i + 1) % 4 == 0:
                    logger.warning(
                        'No highlighted tab found in tab bar '
                        '(Interface Brightness mid-range; check CV View / nav_tab_bar).'
                    )
                self._show_cv_image('nav_tab_bar', tab_bar, ['No highlighted tab contour found'])

            sleep(0.55)

        # Panel can be open even when tab-label OCR fails — do not treat that as closed
        # (returning False here makes show_panel() toggle the panel shut with another UI_Left).
        if self.status_parser.get_gui_focus() == GuiFocusExternalPanel:
            return True, tab_text
        return False, ""

    def show_navigation_tab(self) -> bool | None:
        """ Shows the NAVIGATION tab of the Nav Panel. Opens the Nav Panel if not already open.

        Tab order: NAVIGATION → TRANSACTIONS → CONTACTS → TARGET → (wrap).
        Uses OCR of the start tab when possible; on OCR miss, cycles at most one full loop.
        """
        active, active_tab_name = self.show_panel()
        if active is None:
            return None
        if not active:
            print("Nav Panel could not be opened")
            return False

        if active_tab_name == self.navigation_tab_text:
            return True

        tab_repeat_delay = 0.5
        # Known start tab → exact steps to Navigation
        if active_tab_name == self.transactions_tab_text:
            self.keys.send('CycleNextPanel', repeat=3, repeat_delay=tab_repeat_delay)
        elif active_tab_name == self.contacts_tab_text:
            self.keys.send('CycleNextPanel', repeat=2, repeat_delay=tab_repeat_delay)
        elif active_tab_name == self.target_tab_text:
            self.keys.send('CycleNextPanel')
            sleep(tab_repeat_delay)
        else:
            # OCR miss: walk tabs and re-read until Navigation (up to two full wraps)
            logger.info(
                f'Nav tab OCR empty/unrecognized ({active_tab_name!r}) — '
                'cycling until Navigation'
            )
            for i in range(8):
                self.keys.send('CycleNextPanel')
                sleep(tab_repeat_delay)
                _ok, name = self.is_panel_active(allow_cycle=False, tries=8)
                if name == self.navigation_tab_text:
                    return True
                logger.info(f'After CycleNextPanel #{i + 1}: tab OCR={name!r}')
            logger.warning('Could not confirm Navigation tab after two full cycles')
            return False

        sleep(0.45)
        _ok, name = self.is_panel_active(allow_cycle=False, tries=12)
        if name == self.navigation_tab_text:
            return True
        logger.warning(
            f'Expected Navigation after tab cycle from {active_tab_name!r}, '
            f'got OCR={name!r}'
        )
        # Exact step counts from a known tab — empty OCR often still means we landed correctly
        return name == ''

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

    def _stop_for_nav_list(self):
        """Zero throttle so the distance-sorted Nav list stops reshuffling during OCR search.

        Only used when picking an in-system station for supercruise — not for general nav locks.
        """
        try:
            self.ap.set_throttle_0()
            sleep(0.4)
        except Exception as e:
            logger.debug(f'_stop_for_nav_list: {e}')

    def clear_sca_armed(self):
        """Forget last Nav SCA arm (e.g. after interdiction so we re-select)."""
        self._sca_armed_dest = ''

    def _status_destination_matches(self, dst_name: str) -> bool:
        status = self.status_parser.get_cleaned_data()
        cur = (status.get('Destination_Name') or '').strip().upper()
        want = (dst_name or '').strip().upper()
        return bool(cur and want and cur == want)

    @staticmethod
    def _strip_nav_lock_markers(text: str) -> str:
        """Remove locked-destination '< NAME >' markers for name compares."""
        t = (text or '').strip()
        t = re.sub(r'^[<\[]\s*', '', t)
        t = re.sub(r'\s*[>\]]\s*$', '', t)
        return t.strip()

    def _text_is_locked_destination(self, ocr_text: str, dst_name: str) -> bool:
        """True when OCR shows '< destination >' (locked) for dst_name.

        Locked nav rows render as: < NAME > plus a location marker on the right.
        Selecting that row again opens Unlock Destination and can clear the lock.
        """
        raw = (ocr_text or '').strip()
        if not raw or '<' not in raw or '>' not in raw:
            return False
        m = re.search(r'<\s*(.+?)\s*>', raw)
        if not m:
            return False
        inner = m.group(1).strip()
        matched, _sim, _ = self._nav_row_matches(dst_name, [inner])
        return matched

    def _highlighted_destination_locked(self, dst_name: str) -> bool:
        """OCR the current highlight; True if it is the locked '< NAME >' form of dst."""
        loc_panel = self.capture_location_panel()
        if loc_panel is None:
            return False
        item = Quad.from_rect(self.sub_reg['nav_pnl_location']['rect'])
        _img, _q, ocr_textlist, _quad = self.ocr.get_highlighted_item_data(
            loc_panel, item, 'nav locked check'
        )
        blob = self._nav_text_blob(ocr_textlist)
        if self._text_is_locked_destination(blob, dst_name):
            logger.info(f"Nav lock marker: OCR={blob!r} matches locked '{dst_name}'")
            return True
        # Fallback: full-list row that matched dst and carries < >
        rows = self._ocr_nav_rows(loc_panel)
        for row in rows:
            if self._text_is_locked_destination(row.get('text') or '', dst_name):
                logger.info(
                    f"Nav lock marker (list): OCR={row.get('text')!r} matches locked '{dst_name}'"
                )
                return True
        return False

    def lock_destination(self, dst_name) -> bool:
        """ Checks if destination is already locked and if not, Opens Nav Panel, Navigation Tab,
        scrolls locations and if the requested location is found, lock onto destination. Close Nav Panel.
        Returns True if the destination is already locked, or if it is successfully locked.
        """
        # Checks if the desired destination is already locked
        if self._status_destination_matches(dst_name):
            return True

        res = self.show_navigation_tab()
        if not res:
            print("Nav Panel could not be opened")
            return False

        try:
            found = self.find_destination_in_list(dst_name)
            if not found:
                return False
            # Already locked rows show "< NAME >" — UI_Select×2 would Unlock
            if self._highlighted_destination_locked(dst_name):
                logger.info(f"Destination '{dst_name}' already locked (< >) — skip lock select")
                return True
            self.keys.send("UI_Select", repeat=2)  # Select it and lock target
            return True
        finally:
            self.hide_panel()

    def engage_supercruise_assist(self, dst_name, stop_for_list: bool = False) -> bool:
        """Open Nav Panel, find destination, select built-in Supercruise Assist (one right of Lock Destination).

        UI path: UI_Select (row / Lock Destination focused) → UI_Right → UI_Select (Supercruise Assist).
        Returns True if SCA is already active for this destination, or selection succeeded.

        @param stop_for_list: If True, zero throttle first (in-system station SC pick).
        """
        want = (dst_name or '').strip().upper()
        status = self.status_parser.get_cleaned_data()
        cur_dest = (status.get('Destination_Name') or '').strip().upper()

        # SCA "active" flag only latches after align+throttle — do not re-open Nav
        # just because the flag is still false after a successful first select.
        if want and self._sca_armed_dest == want:
            logger.info(f"SCA already armed for '{dst_name}' — skip Nav re-entry")
            return True
        if cur_dest == want and self.status_parser.get_flag2(Flags2SupercruiseAssistActive):
            self._sca_armed_dest = want
            return True

        if stop_for_list:
            self._stop_for_nav_list()

        res = self.show_navigation_tab()
        if not res:
            print("Nav Panel could not be opened")
            return False

        try:
            found = self.find_destination_in_list(dst_name)
            if not found:
                return False

            already_locked = (
                self._status_destination_matches(dst_name)
                or self._highlighted_destination_locked(dst_name)
            )
            if already_locked and self._sca_armed_dest == want:
                logger.info(
                    f"'{dst_name}' locked (< >) and SCA armed — leave Nav without re-select"
                )
                return True

            # Ensure focus is on the list row (not the tab strip) before opening the action bar.
            # UI_Right on the tab strip switches tabs; on the action bar it picks SCA.
            self.keys.send('UI_Down')
            sleep(0.08)
            self.keys.send('UI_Up')
            sleep(0.12)
            # Unlocked: Lock Destination is default; Locked: Unlock is default — SCA is one Right
            self.keys.send('UI_Select')
            sleep(0.35)
            self.keys.send('UI_Right')
            sleep(0.25)
            self.keys.send('UI_Select')
            sleep(0.2)
            self._sca_armed_dest = want
            logger.info(f"SCA selected for '{dst_name}' (was_locked={already_locked})")
            return True
        finally:
            self.hide_panel()

    def target_station(self, dst_name, use_supercruise_assist: bool = False) -> bool:
        """Target an in-system station via Nav Panel for supercruise (stop ship, then SCA or lock)."""
        # Distance-sorted list reshuffles while moving — stop only for this station-SC path
        self._stop_for_nav_list()
        if use_supercruise_assist:
            return self.engage_supercruise_assist(dst_name, stop_for_list=False)
        return self.lock_destination(dst_name)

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
        self.keys.send("UI_Down")  # leave absolute top so Up does not wrap
        self.keys.send('UI_Up', hold=0.4)  # top row (short hold — long holds wrap short lists)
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
            # Never OCR the whole panel — visible "REQUEST DOCKING" text is not proof of focus.
            candidates = self.ocr.get_highlighted_item_candidates(loc_panel, item, max_candidates=6)
            if not candidates and self.panel is not None:
                rd_quad = Quad.from_rect(self.sub_reg['request_docking']['rect'])
                rd_crop = crop_image_by_pct(self.panel, rd_quad)
                self._show_cv_image('nav_selected', rd_crop, ['ReqDock: action-button crop'])
                self._overlay_panel_region(
                    'dock_request_region',
                    self.sub_reg['request_docking']['rect'],
                    (255, 165, 0),
                    5,
                )
                # Only accept if this crop itself contains a highlight contour
                rd_item = Quad.from_rect([0.0, 0.0, 0.35, 0.35])
                rd_hl, rd_hl_quad = self.ocr.get_highlighted_item_in_image(
                    rd_crop, rd_item, prefer_top=False
                )
                if rd_hl is not None:
                    candidates = [(rd_hl, rd_hl_quad)]

            ok = False
            sim = 0.0
            img_selected = None
            sel_quad = None
            if not candidates:
                logger.info('Request docking: no highlighted candidates')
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

    def _nav_key_hold(self) -> float:
        hold = float(self.ap.config.get('NavPanelKeyHold', 0.04) or 0.04)
        return max(0.02, min(hold, 0.12))

    def _nav_delta_settle(self) -> float:
        settle = float(self.ap.config.get('NavPanelDeltaSettle', 0.1) or 0.1)
        return max(0.04, min(settle, 0.4))

    def scroll_to_top_of_list(self) -> bool:
        """Fast scroll to top: timed UI_Up hold (no per-frame OCR)."""
        hold = float(self.ap.config.get('NavPanelScrollTopHold', 1.2) or 1.2)
        hold = max(0.6, min(hold, 8.0))
        self.keys.send('UI_Down')  # leave absolute top so Up does not wrap to bottom
        sleep(0.06)
        self.keys.send('UI_Up', state=1)
        try:
            sleep(hold)
        finally:
            self.keys.send('UI_Up', state=0)
            sleep(0.1)
        logger.info(f'Nav list: scrolled to top (held Up {hold:.1f}s)')
        return True

    def _nav_text_blob(self, ocr_textlist) -> str:
        if not ocr_textlist:
            return ''
        if isinstance(ocr_textlist, (list, tuple)):
            joined = ' '.join(str(t) for t in ocr_textlist)
        else:
            joined = str(ocr_textlist)
        cleaned = re.sub(r'\b\d+(?:[.,]\d+)?\s*L[sS]\b', ' ', joined)
        return re.sub(r'\s+', ' ', cleaned).strip()

    def _nav_row_matches(self, dst_name: str, ocr_textlist) -> tuple[bool, float, str]:
        """Compare destination name to OCR text (row or full panel).

        Locked rows OCR as '< NAME >' — strip markers before similarity so the
        lock brackets do not reduce the match score.
        """
        ocr_clean = self._nav_text_blob(ocr_textlist)
        want = (dst_name or '').strip()
        if not want:
            return False, 0.0, ocr_clean
        if not ocr_clean:
            return False, 0.0, ''
        ocr_name = self._strip_nav_lock_markers(ocr_clean)
        sim = self.ocr.string_similarity(want.upper(), ocr_name.upper())
        want_u = want.upper()
        ocr_u = ocr_name.upper()
        ocr_compact = ocr_u.replace(' ', '')
        want_compact = want_u.replace(' ', '')
        if want_compact and want_compact in ocr_compact:
            sim = max(sim, 0.95)
        elif all(tok in ocr_u for tok in want_u.split() if len(tok) > 2):
            sim = max(sim, 0.9)
        return sim > 0.72, sim, ocr_clean

    @staticmethod
    def _box_center_y(box) -> float | None:
        """Center Y of a PaddleOCR box (poly or xyxy)."""
        if box is None:
            return None
        try:
            import numpy as np
            arr = np.asarray(box, dtype=float)
            if arr.ndim == 2 and arr.shape[1] >= 2:
                return float(arr[:, 1].mean())
            flat = arr.reshape(-1)
            if flat.size >= 4:
                # xyxy or x1,y1,x2,y2,...
                ys = flat[1::2]
                return float(ys.mean())
        except Exception:
            return None
        return None

    def _entries_from_ocr_data(self, ocr_data) -> list[dict]:
        """Flatten PaddleOCR result objects into {'text','cy'} entries."""
        entries: list[dict] = []
        if not ocr_data:
            return entries
        for res in ocr_data:
            if res is None:
                continue
            texts = list(res.get('rec_texts') or [])
            # Do not use `a or b` on numpy arrays — truth value is ambiguous
            boxes = None
            for key in ('rec_boxes', 'dt_polys', 'rec_polys', 'dt_boxes'):
                cand = None
                try:
                    cand = res[key]
                except Exception:
                    try:
                        cand = getattr(res, key, None)
                    except Exception:
                        cand = None
                if cand is None:
                    continue
                try:
                    n = len(cand)
                except Exception:
                    n = 0
                if n > 0:
                    boxes = cand
                    break
            if boxes is None:
                boxes = []
            for i, text in enumerate(texts):
                t = str(text).strip()
                if not t:
                    continue
                box = None
                try:
                    if i < len(boxes):
                        box = boxes[i]
                except Exception:
                    box = None
                cy = self._box_center_y(box)
                if cy is None:
                    cy = float(i * 20)
                entries.append({'text': t, 'cy': cy})
        return entries

    def _ocr_nav_rows(self, image) -> list[dict]:
        """OCR the visible nav list into rows sorted top→bottom.

        Each row: {'text': str, 'cy': float}. Nearby glyphs (name + Ls) are merged by Y.
        Tries raw + orange-text enhance and keeps the richer pass.
        """
        if image is None or getattr(image, 'size', 0) == 0:
            return []

        ocr_data_raw, _texts_raw = self.ocr.image_ocr(image, name='nav_list_rows')
        entries_raw = self._entries_from_ocr_data(ocr_data_raw)

        enhanced = self.ocr._enhance_orange_text_for_ocr(image)
        ocr_data_enh, _texts_enh = self.ocr.image_ocr(enhanced, name='nav_list_rows_enh')
        entries_enh = self._entries_from_ocr_data(ocr_data_enh)

        score_raw = self.ocr._ocr_textlist_score([e['text'] for e in entries_raw])
        score_enh = self.ocr._ocr_textlist_score([e['text'] for e in entries_enh])
        if score_enh > score_raw:
            entries = entries_enh
            logger.debug(
                f'Nav list OCR: using enhanced pass '
                f'(score {score_enh} > raw {score_raw}, tokens={len(entries_enh)})'
            )
        else:
            entries = entries_raw

        if not entries:
            # Fallback: reading-order textlist without geometry
            simple = self.ocr.image_simple_ocr(image, name='nav_list_rows_simple') or []
            for i, t in enumerate(simple):
                if str(t).strip():
                    entries.append({'text': str(t).strip(), 'cy': float(i * 20)})

        entries.sort(key=lambda e: e['cy'])
        img_h = int(image.shape[0]) if image is not None else 400
        y_tol = max(12.0, img_h * 0.028)
        rows: list[dict] = []
        for e in entries:
            if rows and abs(e['cy'] - rows[-1]['cy']) <= y_tol:
                rows[-1]['text'] = f"{rows[-1]['text']} {e['text']}".strip()
                rows[-1]['cy'] = (rows[-1]['cy'] + e['cy']) / 2.0
            else:
                rows.append({'text': e['text'], 'cy': e['cy']})
        return rows

    def _find_row_index(self, rows: list[dict], dst_name: str) -> tuple[int, float]:
        """Best matching row index for destination name, or (-1, sim)."""
        best_i, best_sim = -1, 0.0
        for i, row in enumerate(rows):
            _matched, sim, _ = self._nav_row_matches(dst_name, [row['text']])
            if sim > best_sim:
                best_sim = sim
                best_i = i
        if best_sim > 0.72:
            return best_i, best_sim
        return -1, best_sim

    def _resolve_highlight_index(
        self,
        rows: list[dict],
        highlight_cy: float | None,
        highlight_textlist,
    ) -> int | None:
        """Map the current highlight to a row index.

        Prefer matching the highlighted OCR text into the row list. Fall back to
        nearest Y. Returns None if unknown — never assume row 0 (that caused false
        Down deltas past the target).
        """
        if not rows:
            return None
        if highlight_textlist:
            blob = self._nav_text_blob(highlight_textlist)
            best_i, best_sim = -1, 0.0
            for i, row in enumerate(rows):
                _m, s, _ = self._nav_row_matches(blob, [row['text']])
                _m2, s2, _ = self._nav_row_matches(row['text'], [blob])
                s = max(s, s2)
                if s > best_sim:
                    best_sim = s
                    best_i = i
            if best_i >= 0 and best_sim >= 0.55:
                return best_i
        if highlight_cy is None:
            return None
        return min(range(len(rows)), key=lambda i: abs(rows[i]['cy'] - highlight_cy))

    def _apply_nav_delta(self, delta: int) -> None:
        hold = self._nav_key_hold()
        if delta > 0:
            self.keys.send('UI_Down', hold=hold, repeat=delta)
        elif delta < 0:
            self.keys.send('UI_Up', hold=hold, repeat=-delta)
        if delta != 0:
            sleep(self._nav_delta_settle())

    @staticmethod
    def _highlight_is_at_bottom(
        highlight_i: int | None,
        n_rows: int,
        highlight_cy: float | None,
        img_h: int,
    ) -> bool:
        """True when the orange selection is pinned to the last visible row.

        After overshooting while going Down, ED keeps the highlight on the last visible
        row while the target sits higher in the list. Only the *last* row counts —
        treating n-2 as bottom blocked Down onto the final visible station.
        """
        if n_rows <= 0:
            return False
        if highlight_i is not None and highlight_i >= n_rows - 1:
            return True
        if highlight_cy is not None and img_h > 0 and (highlight_cy / img_h) >= 0.90:
            return True
        return False

    def _detect_highlight(self, loc_panel, item: Quad):
        """Contour-only highlight detect (no OCR). Returns (crop, quad, cy)."""
        img_selected, quad = self.ocr.get_highlighted_item_in_image(
            loc_panel, item, prefer_top=False
        )
        highlight_cy = None
        if quad is not None and loc_panel is not None:
            highlight_cy = ((quad.top + quad.bottom) / 2.0) * loc_panel.shape[0]
        return img_selected, quad, highlight_cy

    def _row_tol(self, img_h: int) -> float:
        return max(14.0, img_h * 0.035)

    def _geo_match_target(
        self,
        rows: list[dict],
        target_i: int,
        highlight_i: int | None,
        highlight_cy: float | None,
        img_h: int,
    ) -> tuple[bool, int | None]:
        """True if highlight contour aligns with the known target row.

        Never accept cy-within-tol when the nearest row is a neighbor — that caused
        false locks on dense nav lists.
        """
        if target_i < 0 or not rows or target_i >= len(rows):
            return False, highlight_i
        if highlight_i is not None:
            if highlight_i == target_i:
                return True, highlight_i
            return False, highlight_i
        if highlight_cy is None:
            return False, highlight_i
        nearest = min(range(len(rows)), key=lambda i: abs(rows[i]['cy'] - highlight_cy))
        tol = self._row_tol(img_h)
        if nearest == target_i and abs(highlight_cy - rows[target_i]['cy']) <= tol:
            return True, target_i
        return False, highlight_i

    def _snapshot_nav_seek(
        self,
        dst_name: str,
        item: Quad,
        rows: list[dict] | None = None,
        loc_panel=None,
    ) -> dict | None:
        """One capture: rows + highlight geometry. Skips highlight-row OCR (slow/unreliable)."""
        if loc_panel is None:
            loc_panel = self.capture_location_panel()
        if loc_panel is None:
            return None
        img_h = loc_panel.shape[0]
        img_selected, quad, highlight_cy = self._detect_highlight(loc_panel, item)

        if rows is None:
            rows = self._ocr_nav_rows(loc_panel)
        target_i, target_sim = self._find_row_index(rows, dst_name) if rows else (-1, 0.0)
        highlight_i = self._resolve_highlight_index(rows, highlight_cy, None)

        matched, highlight_i = self._geo_match_target(
            rows, target_i, highlight_i, highlight_cy, img_h
        )
        match_sim = 0.9 if matched else 0.0
        ocr_clean = ''
        if matched and target_i >= 0:
            ocr_clean = rows[target_i]['text']
            if quad is not None:
                self._overlay_selected_in_location(
                    'nav_panel_item', quad, f'{ocr_clean} geo'
                )
            if img_selected is not None:
                self._show_cv_image(
                    'nav_selected', img_selected, [f'{ocr_clean} geo', f'want: {dst_name}']
                )
            logger.info(
                f"Nav match via geometry: highlight_i={highlight_i} "
                f"target_i={target_i} cy={highlight_cy}"
            )

        at_bottom = self._highlight_is_at_bottom(highlight_i, len(rows), highlight_cy, img_h)
        overshot = (
            (not matched)
            and at_bottom
            and target_i >= 0
            and highlight_i is not None
            and target_i < highlight_i
        )
        return {
            'loc_panel': loc_panel,
            'rows': rows,
            'matched': matched,
            'match_sim': match_sim,
            'ocr_clean': ocr_clean,
            'target_i': target_i,
            'target_sim': target_sim,
            'highlight_i': highlight_i,
            'highlight_cy': highlight_cy,
            'at_bottom': at_bottom,
            'overshot': overshot,
            'img_h': img_h,
        }

    def _verify_highlight_fast(
        self,
        dst_name: str,
        item: Quad,
        target_cy: float | None,
        list_may_have_scrolled: bool,
        rows: list[dict] | None = None,
        target_i: int | None = None,
    ) -> bool:
        """Cheap post-move check: contour vs cached target Y; full OCR only if needed."""
        loc_panel = self.capture_location_panel()
        if loc_panel is None:
            return False
        img_h = loc_panel.shape[0]
        _crop, _quad, highlight_cy = self._detect_highlight(loc_panel, item)
        tol = self._row_tol(img_h)

        if (
            not list_may_have_scrolled
            and target_cy is not None
            and highlight_cy is not None
            and abs(highlight_cy - target_cy) <= tol
            and rows
            and target_i is not None
            and 0 <= target_i < len(rows)
        ):
            nearest = min(
                range(len(rows)), key=lambda i: abs(rows[i]['cy'] - highlight_cy)
            )
            if nearest == target_i:
                logger.info(
                    f"Nav fast-verify OK (geo): want={dst_name!r} "
                    f"cy={highlight_cy:.0f}~{target_cy:.0f} i={target_i}"
                )
                return True

        # Re-OCR list when scrolled / ambiguous; reuse rows only if still valid
        reuse = rows if (not list_may_have_scrolled and rows) else None
        snap = self._snapshot_nav_seek(dst_name, item, rows=reuse, loc_panel=loc_panel)
        if snap is None:
            return False
        logger.info(
            f"Nav verify: want={dst_name!r} got={snap['ocr_clean']!r} "
            f"matched={snap['matched']} highlight_i={snap['highlight_i']} "
            f"target_i={snap['target_i']}"
        )
        return bool(snap['matched'])

    def _verify_highlighted_destination(self, dst_name: str) -> bool:
        """Confirm highlight is on destination via list OCR + geometry."""
        item = Quad.from_rect(self.sub_reg['nav_pnl_location']['rect'])
        snap = self._snapshot_nav_seek(dst_name, item)
        if snap is None:
            return False
        logger.info(
            f"Nav verify: want={dst_name!r} got={snap['ocr_clean']!r} "
            f"sim={snap['match_sim']:.3f} matched={snap['matched']} "
            f"highlight_i={snap['highlight_i']} target_i={snap['target_i']}"
        )
        return bool(snap['matched'])

    def _seek_visible_by_index(
        self,
        dst_name: str,
        item: Quad,
        rows: list[dict] | None = None,
        loc_panel=None,
    ) -> bool:
        """Target is on-screen: move by index delta; detect Down-overshoot and correct Up.

        Overshoot signature (from gameplay): after going Down too far, the highlight sits
        at the bottom of the visible list and is not a match, while the target row is
        higher in the list → direction was wrong → go Up by (highlight_i - target_i).
        """
        last_dir: str | None = None  # 'down' | 'up'
        cached_rows = rows
        cached_panel = loc_panel

        for attempt in range(6):
            snap = self._snapshot_nav_seek(
                dst_name, item, rows=cached_rows, loc_panel=cached_panel
            )
            cached_rows = None  # only reuse page OCR on the first pass
            cached_panel = None
            if snap is None:
                return False

            if snap['matched']:
                logger.info(
                    f"Nav seek: on '{dst_name}' (sim={snap['match_sim']:.3f})"
                )
                return True

            rows = snap['rows']
            if not rows:
                return False

            ti = snap['target_i']
            hi = snap['highlight_i']
            target_cy = rows[ti]['cy'] if ti >= 0 else None
            logger.info(
                f"Nav seek attempt {attempt + 1}: highlight_i={hi} target_i={ti} "
                f"at_bottom={snap['at_bottom']} overshot={snap['overshot']} "
                f"last_dir={last_dir} got={snap['ocr_clean']!r}"
            )

            def _after_move(delta: int, direction: str) -> bool:
                # Mid-list moves keep row Y stable; edge moves scroll the list
                may_scroll = (
                    (direction == 'down' and snap['at_bottom'])
                    or (direction == 'up' and hi is not None and hi <= 1)
                    or abs(delta) >= max(3, len(rows) - 1)
                )
                return self._verify_highlight_fast(
                    dst_name,
                    item,
                    target_cy,
                    may_scroll,
                    rows=rows,
                    target_i=ti if ti >= 0 else None,
                )

            # --- Overshoot correction: highlight at bottom + target above → Up ---
            if snap['overshot'] or (
                last_dir == 'down'
                and snap['at_bottom']
                and not snap['matched']
                and ti >= 0
                and hi is not None
                and ti < hi
            ):
                corr = ti - hi  # negative
                logger.info(
                    f"Nav overshoot: highlight at bottom (i={hi}), "
                    f"target higher (i={ti}) — reversing Up x{-corr}"
                )
                self._apply_nav_delta(corr)
                last_dir = 'up'
                if _after_move(corr, 'up'):
                    return True
                continue

            # Went Down, highlight pinned at bottom, target not matched — at least reverse
            if last_dir == 'down' and snap['at_bottom'] and not snap['matched']:
                ups = 1
                if ti >= 0 and hi is not None and ti < hi:
                    ups = hi - ti
                elif ti < 0:
                    ups = max(3, len(rows) // 2)
                logger.info(
                    f"Nav overshoot (bottom highlight after Down): Up x{ups}"
                )
                self._apply_nav_delta(-ups)
                last_dir = 'up'
                if _after_move(-ups, 'up'):
                    return True
                continue

            if ti < 0:
                logger.warning(
                    f"Nav seek: '{dst_name}' not in row list (sim={snap['target_sim']:.3f})"
                )
                return False

            if hi is None:
                prefer = ('up', 'down') if last_dir == 'down' else ('down', 'up')
                logger.info(f"Nav seek: highlight index unknown — fine step {prefer}")
                hold = self._nav_key_hold()
                settle = max(0.05, self._nav_delta_settle() * 0.7)
                for direction in prefer:
                    for _ in range(min(12, len(rows) + 2)):
                        if self._verify_highlight_fast(
                            dst_name, item, target_cy, True, rows=None
                        ):
                            return True
                        key = 'UI_Down' if direction == 'down' else 'UI_Up'
                        self.keys.send(key, hold=hold)
                        sleep(settle)
                        last_dir = direction
                return False

            delta = ti - hi
            if delta == 0:
                for nudge in (-1, 1, -2, 2):
                    self._apply_nav_delta(nudge)
                    last_dir = 'down' if nudge > 0 else 'up'
                    if _after_move(nudge, last_dir):
                        return True
                    self._apply_nav_delta(-nudge)
                return False

            # Refuse Down only on true overshoot (target higher). If target is below
            # while pinned at bottom, Down is correct — the list will scroll.
            if delta > 0 and snap['at_bottom'] and ti < hi:
                logger.info(
                    "Nav seek: refused Down while overshot at bottom — "
                    f"forcing Up toward target (i={ti})"
                )
                delta = -max(1, hi - ti)

            logger.info(
                f"Nav seek: delta={delta} ({'Down' if delta > 0 else 'Up'} x{abs(delta)})"
            )
            self._apply_nav_delta(delta)
            last_dir = 'down' if delta > 0 else 'up'
            if _after_move(delta, last_dir):
                return True
        return False

    def find_destination_in_list(self, dst_name) -> bool:
        """Find destination like commodities: OCR the list, compute index, tap Down/Up N times.

        1) OCR the whole visible list (with Y order)
        2) Locate target row vs currently highlighted row (by highlight Y)
        3) Apply delta with UI_Down/UI_Up; if overshoot, re-OCR and go the other way
        4) If target not on this page, advance by almost one page and repeat
        """
        res = self.scroll_to_top_of_list()
        if not res:
            logger.warning('Unable to scroll to top of nav list.')
            return False

        max_pages = int(self.ap.config.get('NavPanelMaxScrollPages', 12) or 12)
        max_pages = max(3, min(max_pages, 30))
        item = Quad.from_rect(self.sub_reg['nav_pnl_location']['rect'])
        first_sig = None
        wrap_hits = 0
        hold = self._nav_key_hold()
        settle = self._nav_delta_settle()

        # After scroll-to-top the highlight is on the first row. Full-page advances
        # pin it to the bottom, so later steps only need len(rows) Downs.
        highlight_at_bottom = False

        logger.info(f"Nav list: index-seek for '{dst_name}' (up to {max_pages} pages)")
        for page in range(max_pages):
            loc_panel = self.capture_location_panel()
            if loc_panel is None:
                self.keys.send('UI_Down', hold=hold, repeat=6)
                sleep(settle)
                continue

            rows = self._ocr_nav_rows(loc_panel)
            row_names = [r['text'] for r in rows]
            self._show_cv_image(
                'nav_location',
                loc_panel,
                [f'page {page + 1}: {len(rows)} rows', f'want: {dst_name}'] + row_names[:8],
            )
            logger.info(f"Nav page {page + 1}: rows={row_names}")

            if not rows:
                self.keys.send('UI_Down', hold=hold, repeat=6)
                sleep(settle)
                continue

            target_i, target_sim = self._find_row_index(rows, dst_name)
            logger.info(
                f"Nav page {page + 1}: target_i={target_i} sim={target_sim:.3f}"
            )

            if target_i >= 0:
                # Reuse this page's OCR + capture so seek does not OCR the list again
                if self._seek_visible_by_index(
                    dst_name, item, rows=rows, loc_panel=loc_panel
                ):
                    logger.info(f"Found '{dst_name}' via index seek (page {page + 1}).")
                    return True
                logger.warning(
                    f"Nav list: saw '{dst_name}' on page {page + 1} but could not select it"
                )
                return False

            # All visible rows already checked — scroll in a full page of new ones.
            # From top: (n-1) Downs to pin highlight at bottom, then n more to replace
            # every checked row. From bottom (after a prior advance): just n Downs.
            n = len(rows)
            if highlight_at_bottom:
                page_step = max(3, n)
            else:
                page_step = max(3, (n - 1) + n)  # 2n - 1
            sig = '|'.join(row_names[:6])
            if page == 0:
                first_sig = sig
            elif first_sig and sig == first_sig and page >= 2:
                wrap_hits += 1
                if wrap_hits >= 2:
                    logger.info(f"Nav list: wrapped without finding '{dst_name}'")
                    return False
            else:
                wrap_hits = 0

            logger.info(
                f"Nav page {page + 1}: '{dst_name}' not visible — "
                f"Down x{page_step} (full page, at_bottom={highlight_at_bottom})"
            )
            self.keys.send('UI_Down', hold=hold, repeat=page_step)
            sleep(max(settle, 0.12))
            highlight_at_bottom = True

        logger.info(f"Nav list: scanned {max_pages} pages; did not find '{dst_name}'")
        return False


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
