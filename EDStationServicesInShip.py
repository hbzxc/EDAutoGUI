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
