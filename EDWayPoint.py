from __future__ import annotations

import os
from time import sleep
from CargoParser import CargoParser
from EDAP_data import *
from EDJournal import StationType
from EDKeys import EDKeys
from EDlogger import logger
import json
from MarketParser import MarketParser
from MousePt import MousePoint
from pathlib import Path

"""
File: EDWayPoint.py    

Description:
   Class will load file called waypoints.json which contains a list of System name to jump to.
   Provides methods to select a waypoint pass into it.  

Author: sumzer0@yahoo.com
"""


class EDWayPoint:
    def __init__(self, ed_ap, cb, is_odyssey=True):
        self.ap = ed_ap
        self.ap_ckb = cb
        # self.is_odyssey = is_odyssey
        self.filename = ''
        self.stats_log = {'Colonisation': 0, 'Construction': 0, 'Fleet Carrier': 0, 'Station': 0}
        self.waypoints = {}
        self.num_waypoints = 0
        self.step = 0
        #  { "Ninabin": {"DockWithTarget": false, "TradeSeq": None, "Completed": false} }
        # for i, key in enumerate(self.waypoints):
        # self.waypoints[target]['DockWithTarget'] == True ... then go into SC Assist
        # self.waypoints[target]['Completed'] == True
        # if docked and self.waypoints[target]['Completed'] == False
        #    execute_seq(self.waypoints[target]['TradeSeq'])

        # ss = self._read_waypoints()
        #
        # # if we read it then point to it, otherwise use the default table above
        # if ss is not None:
        #     self.waypoints = ss
        #     logger.debug("EDWayPoint: read json:" + str(ss))
        #
        # self.num_waypoints = len(self.waypoints)

        # print("waypoints: "+str(self.waypoints))

        # self.mouse = MousePoint()
        self.market_parser = MarketParser()
        self.cargo_parser = CargoParser()

    def load_waypoint_file(self, filename='./waypoints/waypoints.json') -> bool:
        if not os.path.exists(filename):
            return False

        ss = self._read_waypoints(filename)

        if ss is not None:
            self.waypoints = ss
            self.num_waypoints = len(self.waypoints)
            self.filename = filename
            self.ap.config['WaypointFilepath'] = filename
            self.ap_ckb('log', f"Loaded Waypoint file: {filename}")
            logger.debug("EDWayPoint: read json:" + str(ss))
            return True

        self.ap_ckb('log', f"Waypoint file is invalid. Check log file for details.")
        return False

    def _read_waypoints(self, filename='./waypoints/waypoints.json'):
        if not os.path.exists(filename):
            return None

        s = None
        self.ap.config['WaypointFilepath'] = filename
        try:
            with open(filename, "r") as fp:
                s = json.load(fp)

            # Perform any checks on the data returned
            # Check if the waypoint data contains the 'GlobalShoppingList' (new requirement)
            if 'GlobalShoppingList' not in s:
                # self.ap_ckb('log', f"Waypoint file is invalid. Check log file for details.")
                logger.warning(f"Waypoint file {filename} is invalid or old version. "
                               f"It does not contain a 'GlobalShoppingList' waypoint.")
                s = None

            # Check the
            err = False
            for key, value in s.items():
                if key == 'GlobalShoppingList':
                    # Special case
                    if 'BuyCommodities' not in value:
                        logger.warning(f"Waypoint file key '{key}' does not contain 'BuyCommodities'.")
                        err = True
                    if 'UpdateCommodityCount' not in value:
                        logger.warning(f"Waypoint file key '{key}' does not contain 'UpdateCommodityCount'.")
                        err = True
                    if 'Skip' not in value:
                        logger.warning(f"Waypoint file key '{key}' does not contain 'Skip'.")
                        err = True
                else:
                    # All other cases
                    if 'SystemName' not in value:
                        logger.warning(f"Waypoint file key '{key}' does not contain 'SystemName'.")
                        err = True
                    if 'StationName' not in value:
                        logger.warning(f"Waypoint file key '{key}' does not contain 'StationName'.")
                        err = True
                    if 'GalaxyBookmarkType' not in value:
                        logger.warning(f"Waypoint file key '{key}' does not contain 'GalaxyBookmarkType'.")
                        err = True
                    if 'GalaxyBookmarkNumber' not in value:
                        logger.warning(f"Waypoint file key '{key}' does not contain 'GalaxyBookmarkNumber'.")
                        err = True
                    if 'SystemBookmarkType' not in value:
                        logger.warning(f"Waypoint file key '{key}' does not contain 'SystemBookmarkType'.")
                        err = True
                    if 'SystemBookmarkNumber' not in value:
                        logger.warning(f"Waypoint file key '{key}' does not contain 'SystemBookmarkNumber'.")
                        err = True
                    if 'SellCommodities' not in value:
                        logger.warning(f"Waypoint file key '{key}' does not contain 'SellCommodities'.")
                        err = True
                    if 'BuyCommodities' not in value:
                        logger.warning(f"Waypoint file key '{key}' does not contain 'BuyCommodities'.")
                        err = True
                    if 'UpdateCommodityCount' not in value:
                        logger.warning(f"Waypoint file key '{key}' does not contain 'UpdateCommodityCount'.")
                        err = True
                    if 'FleetCarrierTransfer' not in value:
                        logger.warning(f"Waypoint file key '{key}' does not contain 'FleetCarrierTransfer'.")
                        err = True
                    if 'Skip' not in value:
                        logger.warning(f"Waypoint file key '{key}' does not contain 'Skip'.")
                        err = True
                    if 'Completed' not in value:
                        logger.warning(f"Waypoint file key '{key}' does not contain 'Completed'.")
                        err = True

            if err:
                s = None

        except Exception as e:
            logger.warning("EDWayPoint.py read_waypoints error :" + str(e))

        return s

    def write_waypoints(self, data, filename='./waypoints/waypoints.json'):
        if data is None:
            data = self.waypoints
        try:
            self.ap.config['WaypointFilepath'] = filename
            with open(filename, "w") as fp:
                json.dump(data, fp, indent=4)
        except Exception as e:
            logger.warning("EDWayPoint.py write_waypoints error:" + str(e))

    def mark_waypoint_complete(self, key):
        self.waypoints[key]['Completed'] = True
        self.write_waypoints(data=None, filename='./waypoints/' + Path(self.filename).name)

    def get_waypoint(self) -> tuple[str, dict] | tuple[None, None]:
        """ Returns the next waypoint list or None if we are at the end of the waypoints.
        """
        dest_key = "-1"

        # loop back to beginning if last record is "REPEAT"
        while dest_key == "-1":
            for i, key in enumerate(self.waypoints):
                # skip records we already processed
                if i < self.step:
                    continue

                # if this entry is REPEAT (and not skipped), mark them all as Completed = False
                if ((self.waypoints[key].get('SystemName', "").upper() == "REPEAT")
                        and not self.waypoints[key]['Skip']):
                    self.mark_all_waypoints_not_complete()
                    break

                # if this step is marked to skip... i.e. completed, go to next step
                if (key == "GlobalShoppingList" or self.waypoints[key]['Completed']
                        or self.waypoints[key]['Skip']):
                    continue

                # This is the next uncompleted step
                self.step = i
                dest_key = key
                break
            else:
                return None, None

        return dest_key, self.waypoints[dest_key]

    def mark_all_waypoints_not_complete(self):
        for j, tkey in enumerate(self.waypoints):
            # Ensure 'Completed' key exists before trying to set it
            if 'Completed' in self.waypoints[tkey]:
                self.waypoints[tkey]['Completed'] = False
            else:
                # Handle legacy format where 'Completed' might be missing
                # Or log a warning if the structure is unexpected
                logger.warning(f"Waypoint {tkey} missing 'Completed' key during reset.")
            self.step = 0
        self.write_waypoints(data=None, filename='./waypoints/' + Path(self.filename).name)
        self.log_stats()

    def sync_trade_loop_from_cargo(self, filepath: str | None = None) -> str | None:
        """Mark earlier trade-loop WPs complete so Assist resumes where cargo implies.

        Walks numbered station waypoints (skips GlobalShoppingList / REPEAT). Picks the
        WP whose SellCommodities match the most tons currently in Cargo.json. Marks all
        prior numbered WPs Completed=True so get_waypoint() starts there.

        @return: Resume waypoint key, or None when cargo is empty / no sell match (WP1).
        """
        if not self.waypoints:
            return None

        filename = filepath or self.filename
        if not filename:
            filename = './waypoints/trade_loop.json'

        self.cargo_parser.force_reread()

        station_keys: list[str] = []
        for key, wp in self.waypoints.items():
            if key == 'GlobalShoppingList' or not isinstance(wp, dict):
                continue
            if str(wp.get('SystemName', '')).upper() == 'REPEAT':
                continue
            if wp.get('Skip'):
                continue
            station_keys.append(key)

        if not station_keys:
            return None

        best_key: str | None = None
        best_tons = 0
        best_names: list[str] = []

        for key in station_keys:
            wp = self.waypoints[key]
            tons = 0
            names: list[str] = []
            pp = (wp.get('PowerplayCommodity') or '').strip()

            # Powerplay deliver: resume when reinforcement commodity is in hold
            if wp.get('DeliverPowerReinforcement') and pp:
                count = self.cargo_parser.get_item_count(pp)
                if count > 0:
                    tons = count
                    names = [pp]

            # Else match SellCommodities (trade loops / powerplay market fillers)
            sell = wp.get('SellCommodities') or {}
            if not tons and sell:
                for commodity in sell:
                    if pp and str(commodity).strip().upper() == pp.upper():
                        continue  # R cargo is Power Contact, not market sell
                    if str(commodity).upper() == 'ALL':
                        for item in self.cargo_parser.get_items():
                            count = int(item.get('Count') or 0)
                            if count > 0:
                                tons += count
                                names.append(
                                    str(item.get('Name_Localised') or item.get('Name') or commodity)
                                )
                        continue
                    count = self.cargo_parser.get_item_count(str(commodity))
                    if count > 0:
                        tons += count
                        names.append(str(commodity))

            # Highest matching sell tons; tie → earliest WP (first seen)
            if tons > best_tons:
                best_tons = tons
                best_key = key
                best_names = names

        if best_key is None or best_tons <= 0:
            logger.info('Trade loop cargo sync: hold empty or no SellCommodities match; starting at first WP.')
            return None

        reached = False
        for key in station_keys:
            if key == best_key:
                reached = True
            if 'Completed' in self.waypoints[key]:
                self.waypoints[key]['Completed'] = not reached

        self.step = 0
        self.write_waypoints(data=None, filename=filename)

        station = self.waypoints[best_key].get('StationName') or ''
        cargo_label = ', '.join(dict.fromkeys(best_names)) or 'cargo'
        msg = (
            f'Trade Loop Assist: cargo has {cargo_label} — '
            f'resuming at WP{best_key}'
            + (f' ({station})' if station else '')
        )
        self.ap_ckb('log', msg)
        logger.info(msg)
        return best_key

    def log_stats(self):
        calc1 = 1.5 ** self.stats_log['Colonisation']
        calc2 = 1.5 ** self.stats_log['Construction']
        sleep(max(calc1, calc2))

    def _execute_commodities_market(
        self,
        ap,
        dest_key: str,
        sell_commodities: dict,
        buy_commodities: dict,
    ) -> bool:
        """Open station Commodities Market and run the given sell/buy lists only."""
        if not sell_commodities and not buy_commodities:
            return True

        if ap.jn.ship_state()['StationServices'] is not None:
            if 'commodities' not in ap.jn.ship_state()['StationServices']:
                self.ap_ckb('log', 'No commodities market at docked location.')
                return False
        else:
            self.ap_ckb('log', 'No station services at docked location.')
            return False

        market_time_old = ''
        data = self.market_parser.force_reread()
        if data is not None:
            market_time_old = data.get('timestamp', '')

        opened = self.ap.stn_svcs_in_ship.goto_commodities_market()
        if not opened:
            logger.error('goto_commodities_market returned False (fill trade)')
            return False

        self.ap_ckb('log+vce', 'Downloading commodities data from market.')
        cur_station = (ap.jn.ship_state().get('cur_station') or '').upper()
        timeout = float(ap.config.get('MarketDownloadTimeout', 45.0))
        ok = self.market_parser.wait_for_update(
            old_timestamp=market_time_old,
            timeout=timeout,
            expected_station=cur_station,
        )
        if not ok:
            self.ap_ckb('log', 'Market.json did not update in time; aborting market filler.')
            return False

        cargo_capacity = ap.jn.ship_state()['cargo_capacity']

        if sell_commodities:
            self.cargo_parser.force_reread()
            has_sellable = False
            for key in sell_commodities:
                if str(key).upper() == 'ALL':
                    has_sellable = any(
                        int(item.get('Count') or 0) > 0 for item in self.cargo_parser.get_items()
                    )
                    break
                if self.cargo_parser.get_item_count(str(key)) > 0:
                    has_sellable = True
                    break
            if has_sellable:
                self.ap.stn_svcs_in_ship.commodities_market.select_sell(ap.keys)
                for key in sell_commodities:
                    self.cargo_parser.get_cargo_data()
                    cargo_parser_timestamp = self.cargo_parser.current_data['timestamp']
                    if key == 'ALL':
                        for cargo_item in self.cargo_parser.get_items():
                            name = cargo_item.get('Name')
                            name_loc = cargo_item.get('Name_Localised', name)
                            _result, qty = self.ap.stn_svcs_in_ship.commodities_market.sell_commodity(
                                ap.keys, name_loc, sell_commodities[key], self.cargo_parser
                            )
                            if qty > 0:
                                self.cargo_parser.wait_for_file_change(cargo_parser_timestamp, 5)
                                self.cargo_parser.get_cargo_data()
                                cargo_parser_timestamp = self.cargo_parser.current_data['timestamp']
                    else:
                        if self.cargo_parser.get_item(key) is None:
                            continue
                        _result, qty = self.ap.stn_svcs_in_ship.commodities_market.sell_commodity(
                            ap.keys, key, sell_commodities[key], self.cargo_parser
                        )
                        if qty > 0:
                            self.cargo_parser.wait_for_file_change(cargo_parser_timestamp, 5)
            else:
                logger.info('Market filler: nothing listed to sell is in cargo; skipping Sell.')

        sleep(0.5)

        if buy_commodities:
            self.ap.stn_svcs_in_ship.commodities_market.select_buy(ap.keys)
            for key in buy_commodities:
                curr_cargo_qty = int(ap.status.get_cleaned_data()['Cargo'])
                cargo_timestamp = ap.status.current_data['timestamp']
                free_cargo = cargo_capacity - curr_cargo_qty
                if free_cargo <= 0:
                    logger.info('Market filler: no free cargo for buy')
                    break
                qty_to_buy = buy_commodities[key]
                _result, qty = self.ap.stn_svcs_in_ship.commodities_market.buy_commodity(
                    ap.keys, key, qty_to_buy, free_cargo
                )
                logger.info(f'Market filler: bought {qty} of {key}')
                if qty > 0:
                    ap.status.wait_for_file_change(cargo_timestamp, 5)

        # Leave market back toward cockpit for Power Contact / undock
        try:
            ap.ship_control.goto_cockpit_view()
        except Exception:
            pass
        return True

    def execute_trade(self, ap, dest_key) -> bool:
        """Run sell/buy at the current station. Returns False if the trade could not start."""
        wp = self.waypoints[dest_key]
        pp_commodity = (wp.get('PowerplayCommodity') or '').strip()
        is_collect = bool(wp.get('CollectPowerReinforcement'))
        is_deliver = bool(wp.get('DeliverPowerReinforcement'))

        # Powerplay WP: market sell fillers → Power Contact → market buy fillers
        if is_collect or is_deliver:
            sell = dict(wp.get('SellCommodities') or {})
            buy = dict(wp.get('BuyCommodities') or {})
            # Never market-sell the reinforcement commodity
            if pp_commodity:
                for k in list(sell.keys()):
                    if str(k).strip().upper() == pp_commodity.upper():
                        sell.pop(k, None)

            if sell:
                self.ap_ckb('log+vce', 'Selling market filler before Power Contact…')
                if not self._execute_commodities_market(ap, dest_key, sell, {}):
                    logger.warning('Powerplay: market sell filler failed; continuing to Power Contact')

            if is_collect:
                self.ap_ckb('log+vce', f'Power Contact: collect {pp_commodity or "reinforcement"}')
                if not ap.stn_svcs_in_ship.power_contact.collect_reinforcement(pp_commodity):
                    return False
            if is_deliver:
                self.ap_ckb('log+vce', f'Power Contact: deliver {pp_commodity or "reinforcement"}')
                if not ap.stn_svcs_in_ship.power_contact.deliver_reinforcement(pp_commodity):
                    return False

            if buy:
                self.ap_ckb('log+vce', 'Buying market filler to fill remaining cargo…')
                if not self._execute_commodities_market(ap, dest_key, {}, buy):
                    logger.warning('Powerplay: market buy filler failed')
                    return False
            return True

        # Get trade commodities from waypoint
        sell_commodities = wp['SellCommodities']
        buy_commodities = wp['BuyCommodities']
        fleetcarrier_transfer = wp['FleetCarrierTransfer']
        global_buy_commodities = self.waypoints['GlobalShoppingList']['BuyCommodities']

        if len(sell_commodities) == 0 and len(buy_commodities) == 0 and len(global_buy_commodities) == 0:
            return True

        # Does this place have commodities service?
        # From the journal, this works for stations (incl. outpost), colonisation ship and megaships
        if ap.jn.ship_state()['StationServices'] is not None:
            if 'commodities' not in ap.jn.ship_state()['StationServices']:
                self.ap_ckb('log', f"No commodities market at docked location.")
                return False
        else:
            self.ap_ckb('log', f"No station services at docked location.")
            return False

        # Determine type of station we are at
        station_type = ap.jn.ship_state()['exp_station_type']

        if station_type == StationType.ColonisationShip or station_type == StationType.SpaceConstructionDepot:
            if station_type == StationType.ColonisationShip:
                # Colonisation Ship
                self.stats_log['Colonisation'] = self.stats_log['Colonisation'] + 1
                self.ap_ckb('log', f"Executing trade with Colonisation Ship.")
                logger.debug(f"Execute Trade: On Colonisation Ship")
            if station_type == StationType.SpaceConstructionDepot:
                # Construction Ship
                self.stats_log['Construction'] = self.stats_log['Construction'] + 1
                self.ap_ckb('log', f"Executing trade with Orbital Construction Ship.")
                logger.debug(f"Execute Trade: On Orbital Construction Site")

            # Go to station services
            self.ap.stn_svcs_in_ship.goto_construction_services()

            # --------- SELL ----------
            if len(sell_commodities) > 0:
                # Sell all to colonisation/construction ship
                self.sell_to_colonisation_ship(ap)

        elif (station_type == StationType.FleetCarrier and fleetcarrier_transfer or
              station_type == StationType.SquadronCarrier and fleetcarrier_transfer):
            # Fleet Carrier in Transfer mode
            self.stats_log['Fleet Carrier'] = self.stats_log['Fleet Carrier'] + 1
            # --------- SELL ----------
            if len(sell_commodities) > 0:
                # Transfer to Fleet Carrier
                self.ap.internal_panel.transfer_to_fleetcarrier(ap)

            # --------- BUY ----------
            if len(buy_commodities) > 0:
                self.ap.internal_panel.transfer_from_fleetcarrier(ap, buy_commodities)

        else:
            # Regular Station or Fleet Carrier or Squadron Carrier in Buy/Sell mode
            self.ap_ckb('log', "Executing trade.")
            logger.debug(f"Execute Trade: On Regular Station")
            self.stats_log['Station'] = self.stats_log['Station'] + 1

            market_time_old = ""
            data = self.market_parser.force_reread()
            if data is not None:
                market_time_old = data.get('timestamp', '')

            # Go to the Station Commodities Market
            opened = self.ap.stn_svcs_in_ship.goto_commodities_market()
            if not opened:
                # Detailed reason already logged/ckb'd inside goto_commodities_market
                logger.error('goto_commodities_market returned False')
                return False

            self.ap_ckb('log+vce', "Downloading commodities data from market.")

            # Wait for ED to rewrite Market.json — must not hang forever if timestamp unchanged
            cur_station = (ap.jn.ship_state().get('cur_station') or '').upper()
            timeout = float(ap.config.get('MarketDownloadTimeout', 45.0))
            ok = self.market_parser.wait_for_update(
                old_timestamp=market_time_old,
                timeout=timeout,
                expected_station=cur_station,
            )
            if not ok:
                self.ap_ckb('log', "Market.json did not update in time; aborting trade for this waypoint.")
                logger.error('Market download wait failed')
                return False

            cargo_capacity = ap.jn.ship_state()['cargo_capacity']
            logger.info(f"Execute trade: Ship's max cargo capacity: {cargo_capacity}")

            # --------- SELL ----------
            if len(sell_commodities) > 0:
                self.cargo_parser.force_reread()
                has_sellable = False
                for key in sell_commodities:
                    if str(key).upper() == 'ALL':
                        has_sellable = any(int(item.get('Count') or 0) > 0 for item in self.cargo_parser.get_items())
                        break
                    if self.cargo_parser.get_item_count(str(key)) > 0:
                        has_sellable = True
                        break

                if not has_sellable:
                    logger.info('Execute trade: nothing listed to sell is in cargo; skipping Sell tab.')
                else:
                    # Select the SELL option
                    self.ap.stn_svcs_in_ship.commodities_market.select_sell(ap.keys)

                    for i, key in enumerate(sell_commodities):
                        # Check if we have any of the item to sell
                        self.cargo_parser.get_cargo_data()
                        cargo_parser_timestamp = self.cargo_parser.current_data['timestamp']

                        # Check if we want to sell ALL commodities
                        if key == "ALL":
                            for cargo_item in self.cargo_parser.get_items():
                                name = cargo_item.get('Name')
                                name_loc = cargo_item.get('Name_Localised', name)

                                # Sell all we have of the commodity
                                result, qty = self.ap.stn_svcs_in_ship.commodities_market.sell_commodity(ap.keys, name_loc, sell_commodities[key], self.cargo_parser)

                                # If we sold any goods, wait for cargo parser file to update with cargo available to sell
                                if qty > 0:
                                    self.cargo_parser.wait_for_file_change(cargo_parser_timestamp, 5)

                                    # Check if we have any of the item to sell
                                    self.cargo_parser.get_cargo_data()
                                    cargo_parser_timestamp = self.cargo_parser.current_data['timestamp']
                        else:
                            cargo_item = self.cargo_parser.get_item(key)
                            if cargo_item is None:
                                logger.info(f"Unable to sell {key}. None in cargo hold.")
                                continue

                            # Sell the commodity
                            result, qty = self.ap.stn_svcs_in_ship.commodities_market.sell_commodity(ap.keys, key, sell_commodities[key], self.cargo_parser)

                            # Update counts if necessary
                            if qty > 0 and self.waypoints[dest_key]['UpdateCommodityCount']:
                                sell_commodities[key] = sell_commodities[key] - qty

                    # Save changes
                    self.write_waypoints(data=None, filename='./waypoints/' + Path(self.filename).name)

            sleep(1)

            # --------- BUY ----------
            if len(buy_commodities) > 0 or len(global_buy_commodities) > 0:
                curr_cargo_qty = int(ap.status.get_cleaned_data()['Cargo'])
                free_cargo = cargo_capacity - curr_cargo_qty
                self.cargo_parser.force_reread()

                # Skip buy UI when hold is full and we already carry the buy targets
                skip_buy = False
                if free_cargo == 0 and buy_commodities and not global_buy_commodities:
                    already_held = True
                    for key in buy_commodities:
                        if str(key).upper() == 'ALL':
                            already_held = False
                            break
                        if self.cargo_parser.get_item_count(str(key)) <= 0:
                            already_held = False
                            break
                    if already_held:
                        skip_buy = True
                        logger.info(
                            'Execute trade: no free cargo and buy targets already in hold; skipping Buy tab.'
                        )

                if not skip_buy:
                    # Select the BUY option
                    self.ap.stn_svcs_in_ship.commodities_market.select_buy(ap.keys)

                    # Go through buy commodities list
                    for i, key in enumerate(buy_commodities):
                        # Check if we want to buy ALL commodities. Makes sense for buying from FCs.
                        if key == "ALL":
                            # Go through all buyable items
                            buyable_items = self.market_parser.get_buyable_items()
                            if buyable_items is not None:
                                for ii, value in enumerate(buyable_items):
                                    name = value['Name_Localised']

                                    # Buy the commodity
                                    curr_cargo_qty = int(ap.status.get_cleaned_data()['Cargo'])
                                    cargo_timestamp = ap.status.current_data['timestamp']

                                    free_cargo = cargo_capacity - curr_cargo_qty
                                    logger.info(f"Execute trade: Free cargo space: {free_cargo}")

                                    if free_cargo == 0:
                                        logger.info(f"Execute trade: No space for additional cargo")
                                        break

                                    qty_to_buy = buy_commodities[key]
                                    logger.info(f"Execute trade: Shopping list requests {qty_to_buy} units of {key}")

                                    # Attempt to buy the commodity
                                    result, qty = self.ap.stn_svcs_in_ship.commodities_market.buy_commodity(ap.keys, name, qty_to_buy, free_cargo)
                                    logger.info(f"Execute trade: Bought {qty} units of {name}")

                                    # If we bought any goods, wait for status file to update with
                                    # new cargo count for next commodity
                                    if qty > 0:
                                        ap.status.wait_for_file_change(cargo_timestamp, 5)

                        else:
                            # Buy the commodity
                            curr_cargo_qty = int(ap.status.get_cleaned_data()['Cargo'])
                            cargo_timestamp = ap.status.current_data['timestamp']

                            free_cargo = cargo_capacity - curr_cargo_qty
                            logger.info(f"Execute trade: Free cargo space: {free_cargo}")

                            if free_cargo == 0:
                                logger.info(f"Execute trade: No space for additional cargo")
                                break

                            qty_to_buy = buy_commodities[key]
                            logger.info(f"Execute trade: Shopping list requests {qty_to_buy} units of {key}")

                            # Attempt to buy the commodity
                            result, qty = self.ap.stn_svcs_in_ship.commodities_market.buy_commodity(ap.keys, key, qty_to_buy, free_cargo)
                            logger.info(f"Execute trade: Bought {qty} units of {key}")

                            # If we bought any goods, wait for status file to update with
                            # new cargo count for next commodity
                            if qty > 0:
                                ap.status.wait_for_file_change(cargo_timestamp, 5)

                            # Update counts if necessary
                            if qty > 0 and self.waypoints[dest_key]['UpdateCommodityCount']:
                                buy_commodities[key] = qty_to_buy - qty

                    # Go through global buy commodities list
                    for i, key in enumerate(global_buy_commodities):
                        curr_cargo_qty = int(ap.status.get_cleaned_data()['Cargo'])
                        cargo_timestamp = ap.status.current_data['timestamp']

                        free_cargo = cargo_capacity - curr_cargo_qty
                        logger.info(f"Execute trade: Free cargo space: {free_cargo}")

                        if free_cargo == 0:
                            logger.info(f"Execute trade: No space for additional cargo")
                            break

                        qty_to_buy = global_buy_commodities[key]
                        logger.info(f"Execute trade: Global shopping list requests {qty_to_buy} units of {key}")

                        # Attempt to buy the commodity
                        result, qty = self.ap.stn_svcs_in_ship.commodities_market.buy_commodity(ap.keys, key, qty_to_buy, free_cargo)
                        logger.info(f"Execute trade: Bought {qty} units of {key}")

                        # If we bought any goods, wait for status file to update with
                        # new cargo count for next commodity
                        if qty > 0:
                            ap.status.wait_for_file_change(cargo_timestamp, 5)

                        # Update counts if necessary
                        if qty > 0 and self.waypoints['GlobalShoppingList']['UpdateCommodityCount']:
                            global_buy_commodities[key] = qty_to_buy - qty

                    # Save changes
                    self.write_waypoints(data=None, filename='./waypoints/' + Path(self.filename).name)

            sleep(1.5)  # give time to popdown
            # Go to ship view
            ap.ship_control.goto_cockpit_view()

        return True

    def waypoint_assist(self, keys, scr_reg):
        """ Processes the waypoints, performing jumps and sc assist if going to a station
        also can then perform trades if specific in the waypoints file.
        """
        if len(self.waypoints) == 0:
            self.ap_ckb('log+vce', "No Waypoint file loaded. Exiting Waypoint Assist.")
            return

        self.step = 0  # start at first waypoint
        self.ap_ckb('log', "Waypoint file: " + str(Path(self.filename).name))
        self.reset_stats()

        # Loop until complete, or error
        _abort = False
        while not _abort:
            # Current location
            cur_star_system = self.ap.jn.ship_state()['cur_star_system'].upper()
            cur_station = self.ap.jn.ship_state()['cur_station'].upper()
            cur_station_type = self.ap.jn.ship_state()['exp_station_type']

            # Current in game destination
            status = self.ap.status.get_cleaned_data()
            destination_system = status['Destination_System']  # The system ID
            destination_body = status['Destination_Body']  # The body number (0 for prim star)
            destination_name = status['Destination_Name']  # The system/body/station/settlement name

            # ====================================
            # Get next Waypoint
            # ====================================

            old_step = self.step
            # Loop through waypoints to find next waypoint
            while True:
                skip_waypoint = False
                # Get the waypoint details
                dest_key, next_waypoint = self.get_waypoint()

                # End loop if we are not skipping this waypoint, or we are at the end
                if (not skip_waypoint) or (dest_key is None):
                    break

            if dest_key is None:
                self.ap_ckb('log+vce', "Waypoint list has been completed.")
                break

            # Is this a new waypoint?
            if self.step != old_step:
                new_waypoint = True
            else:
                new_waypoint = False

            # Flag if we are using bookmarks
            gal_bookmark = next_waypoint.get('GalaxyBookmarkNumber', -1) > 0
            sys_bookmark = next_waypoint.get('SystemBookmarkNumber', -1) > 0
            gal_bookmark_type = next_waypoint.get('GalaxyBookmarkType', '')
            gal_bookmark_num = next_waypoint.get('GalaxyBookmarkNumber', 0)
            sys_bookmark_type = next_waypoint.get('SystemBookmarkType', '')
            sys_bookmark_num = next_waypoint.get('SystemBookmarkNumber', 0)

            next_wp_system = next_waypoint.get('SystemName', '').upper()
            next_wp_station = next_waypoint.get('StationName', '').upper()

            if new_waypoint:
                self.ap_ckb('log+vce', f"Next Waypoint: {next_wp_station} in {next_wp_system}")

            # ====================================
            # Target and travel to a System
            # ====================================

            # Check current system and go to next system if different and not blank
            if next_wp_system == "" or (cur_star_system == next_wp_system):
                if new_waypoint:
                    self.ap_ckb('log+vce', f"Already in target System.")
            else:
                # Undock first so ADC Auto Launch flies us out while we select the route
                deferred_autolaunch = False
                if self.ap.status.get_flag(FlagsDocked) or self.ap.status.get_flag(FlagsLanded):
                    self.ap.waypoint_undock_seq(engage_sc=False)
                    # FC/surface full depart already engaged SC; only defer ADC banner wait
                    deferred_autolaunch = not self.ap.status.get_flag(FlagsSupercruise)

                # Check if the current nav route is to the target system
                last_nav_route_sys = self.ap.nav_route.get_last_system().upper()
                # Check we have a route and that we have a destination to a star (body 0).
                # We can have one without the other.
                if ((last_nav_route_sys == next_wp_system) and
                        (destination_body == 0 and destination_name != "")):
                    # No need to target system
                    self.ap_ckb('log+vce', f"System already targeted.")
                else:
                    self.ap_ckb('log+vce', f"Targeting system {next_wp_system}.")
                    # Select destination in galaxy map based on name
                    res = self.ap.galaxy_map.set_gal_map_destination_text(self.ap, next_wp_system,
                                                                          self.ap.jn.ship_state)
                    if res:
                        self.ap_ckb('log', f"System has been targeted.")
                    else:
                        self.ap_ckb('log+vce', f"Unable to target {next_wp_system} in Galaxy Map.")
                        _abort = True
                        break

                # Select next target system
                # TODO should this be in before every jump?
                keys.send('TargetNextRouteSystem')

                # After destination is set, wait for Auto Launch banner to clear before boost
                if deferred_autolaunch:
                    self.ap._wait_autolaunch_clear()
                    self.ap.update_ap_status("Undock Complete, accelerating")
                    self.ap.sc_engage(True)

                # Jump to the destination system
                self.ap_ckb('log+vce', f"Jumping to {next_wp_system}.")
                res = self.ap.jump_to_system(scr_reg)
                if not res:
                    self.ap_ckb('log', f"Failed to jump to {next_wp_system}.")
                    _abort = True
                    break

                continue

            # ====================================
            # Target and travel to a local Station
            # ====================================

            # If we are in the right system, check if we are already docked.
            docked_at_stn = False
            is_docked = self.ap.status.get_flag(FlagsDocked)
            if is_docked:
                # Check if we are at the correct station. Note that for FCs, the station name
                # reported by the Journal is only the ship identifier (ABC-123) and not the carrier name.
                # So we need to check if the ID (ABC-123) is at the end of the target ('Fleety McFleet ABC-123').
                self.ap_ckb('log', f"Docked at {cur_station}.")
                self.ap_ckb('log', f"Checking station name against target station: {next_wp_station}.")
                if cur_station_type == StationType.FleetCarrier:
                    if next_wp_station.endswith(cur_station):
                        docked_at_stn = True
                    else:
                        self.ap_ckb('log', f"FleetCarrier name: {next_wp_station} does not end with: {cur_station}.")

                elif cur_station_type == StationType.SquadronCarrier:
                    if next_wp_station.endswith(cur_station):
                        docked_at_stn = True
                    else:
                        self.ap_ckb('log', f"SquadronCarrier name: {next_wp_station} does not end with: {cur_station}.")

                elif 'System Colonisation Ship'.upper() in next_wp_station:
                    if cur_station_type == StationType.ColonisationShip:
                        docked_at_stn = True
                    else:
                        self.ap_ckb('log', f"Current station is not a Colonisation Ship.")

                # elif next_wp_station.startswith('Orbital Construction Site'.upper()):
                #     if (cur_station_type == 'SurfaceStation'.upper() and
                #             'Orbital Construction Site'.upper() in cur_station.upper()):
                #         docked_at_stn = True
                elif cur_station == next_wp_station:
                    docked_at_stn = True

                if not docked_at_stn:
                    self.ap_ckb('log', f"We are not docked at the target station.")

            # Check current station and go to it if different
            if docked_at_stn:
                if new_waypoint:
                    self.ap_ckb('log+vce', f"Already at target Station: {next_wp_station}.")
            else:
                # Check if we need to travel to a station, else we are done.
                # This may be by 1) System bookmark, 2) Galaxy bookmark or 3) by Station Name text
                if sys_bookmark or gal_bookmark or next_wp_station != "":
                    # Undock first so ADC Auto Launch flies us out while we lock the station
                    deferred_autolaunch = False
                    if self.ap.status.get_flag(FlagsDocked) or self.ap.status.get_flag(FlagsLanded):
                        self.ap.waypoint_undock_seq(engage_sc=False)
                        # FC/surface full depart already engaged SC; only defer ADC banner wait
                        deferred_autolaunch = not self.ap.status.get_flag(FlagsSupercruise)

                    # If waypoint file has a Station Name associated then attempt targeting it
                    self.ap_ckb('log+vce', f"Targeting Station: {next_wp_station}")

                    if gal_bookmark:
                        # Set destination via gal bookmark, not system bookmark
                        res = self.ap.galaxy_map.set_gal_map_dest_bookmark(self.ap, gal_bookmark_type, gal_bookmark_num)
                        if not res:
                            self.ap_ckb('log+vce', f"Unable to set Galaxy Map bookmark.")
                            _abort = True
                            break

                    elif sys_bookmark and sys_bookmark_type != 'Nav Panel OCR':
                        # Set destination via system bookmark
                        res = self.ap.system_map.set_sys_map_dest_bookmark(self.ap, sys_bookmark_type, sys_bookmark_num)
                        if not res:
                            self.ap_ckb('log+vce', f"Unable to set System Map bookmark.")
                            _abort = True
                            break

                    elif next_wp_station != "":
                        # A system name is defined and 'Nav Panel OCR' is selected, or both gal bookmark and system
                        # bookmark are empty, so we will default to using OCR.
                        if sys_bookmark_type != 'Nav Panel OCR':
                            # Log fall back to OCR message.
                            self.ap.ap_ckb('log', f"No bookmark number configured for '{next_wp_station}'; defaulting "
                                                  f"to Nav Panel OCR to set station by name.")
                        # Locate station in Nav Panel: built-in SCA if fitted, else Lock Destination.
                        use_sca = bool(self.ap.jn.ship_state().get('has_supercruise_assist'))
                        if use_sca:
                            self.ap_ckb('log', f"Nav Panel: selecting Supercruise Assist for {next_wp_station}")
                        res = self.ap.nav_panel.target_station(next_wp_station, use_supercruise_assist=use_sca)
                        if not res:
                            self.ap_ckb('log+vce', f"Unable to set Nav Panel OCR bookmark.")
                            _abort = True
                            break

                    else:
                        # No bookmark and no station name -- nothing to target.
                        self.ap_ckb('log+vce', "No bookmark or station name defined for this waypoint.")
                        _abort = True
                        break

                    # After destination is set, wait for Auto Launch banner to clear before boost
                    if deferred_autolaunch:
                        self.ap._wait_autolaunch_clear()
                        self.ap.update_ap_status("Undock Complete, accelerating")
                        self.ap.sc_engage(True)

                    # Jump to the station by name
                    res = self.ap.supercruise_to_station(scr_reg, next_wp_station)
                    sleep(1)  # Allow status log to update
                    continue
                else:
                    self.ap_ckb('log+vce', f"Arrived at target System: {next_wp_system}")

            # ====================================
            # Dock and Trade at Station
            # ====================================

            # Are we at the correct station to trade?
            if docked_at_stn:  # and (next_wp_station != "" or sys_bookmark):
                # Docked - let do trade
                self.ap_ckb('log+vce', f"Execute trade at Station: {next_wp_station}")
                trade_ok = self.execute_trade(self.ap, dest_key)
                if not trade_ok:
                    self.ap_ckb('log+vce', "Trade failed; leaving waypoint incomplete and aborting route.")
                    _abort = True
                    break

            # Mark this waypoint as completed
            self.mark_waypoint_complete(dest_key)
            self.ap_ckb('log+vce', f"Current Waypoint complete.")

        # Done with waypoints
        if not _abort:
            self.ap_ckb('log+vce',
                           "Waypoint Route Complete, total distance jumped: " + str(self.ap.total_dist_jumped) + "LY")
            self.ap.update_ap_status("Idle")
        else:
            self.ap_ckb('log+vce', "Waypoint Route was aborted.")
            self.ap.update_ap_status("Idle")

    def reset_stats(self):
        # Clear stats
        self.stats_log['Colonisation'] = 0
        self.stats_log['Construction'] = 0
        self.stats_log['Fleet Carrier'] = 0
        self.stats_log['Station'] = 0

    def sell_to_colonisation_ship(self, ap):
        self.ap.stn_svcs_in_ship.sell_to_colonisation_ship(self.ap)


def main():
    from ED_AP import EDAutopilot

    ed_ap = EDAutopilot(cb=None)
    wp = EDWayPoint(ed_ap, None, True)  # False = Horizons
    wp.step = 0  # start at first waypoint
    keys = EDKeys(cb=None)
    keys.activate_window = True
    wp.ap.stn_svcs_in_ship.commodities_market.select_sell(keys)
    wp.ap.stn_svcs_in_ship.commodities_market.sell_commodity(keys, "Aluminium", 1, wp.cargo_parser)
    wp.ap.stn_svcs_in_ship.commodities_market.sell_commodity(keys, "Beryllium", 1, wp.cargo_parser)
    wp.ap.stn_svcs_in_ship.commodities_market.sell_commodity(keys, "Cobalt", 1, wp.cargo_parser)
    # wp.ap.stn_svcs_in_ship.buy_commodity(keys, "Titanium", 5, 200)

    # dest = 'Enayex'
    # print(dest)

    # print("In waypoint_assist, at:"+str(dest))

    # already in doc config, test the trade
    # wp.execute_trade(keys, dest)

    # Set the Route for the waypoint^#
    # dest = wp.waypoint_next(ap=None)

    # while dest != "":

    #  print("Doing: "+str(dest))
    #  print(wp.waypoints[dest])

    # wp.set_station_target(None, dest)

    # Mark this waypoint as complated
    # wp.mark_waypoint_complete(dest)

    # set target to next waypoint and loop
    # dest = wp.waypoint_next(ap=None)


if __name__ == "__main__":
    main()
