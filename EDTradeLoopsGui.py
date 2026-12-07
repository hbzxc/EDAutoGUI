from __future__ import annotations

import threading
import tkinter as tk
from tkinter import messagebox, ttk

from tktooltip import ToolTip

from EDlogger import logger
from ShipTradeStats import build_ship_trade_stats
from TradeLoopFinder import TradeLoop, TradeLoopFinder, TradeMultiRoute
from TreeviewSort import TreeColumnSorter


class TradeLoopsTab:
    """Notebook tab: round-trip loops or multi-hop chains (Spansh or Ardent)."""

    def __init__(self, parent, ed_ap, gui_app):
        self.ed_ap = ed_ap
        self.gui = gui_app
        self.finder = TradeLoopFinder(ed_ap)
        self.loops: list[TradeLoop] = []
        self.routes: list[TradeMultiRoute] = []
        self._busy = False
        self._tree_fr: ttk.LabelFrame | None = None
        self._tree_sorter: TreeColumnSorter | None = None

        self.frame = ttk.Frame(parent)
        self.frame.grid_columnconfigure(0, weight=1)
        self.frame.grid_rowconfigure(3, weight=1)

        # --- Ship summary ---
        ship_fr = ttk.LabelFrame(self.frame, text='Current ship')
        ship_fr.grid(row=0, column=0, sticky='ew', padx=8, pady=6)
        ship_fr.columnconfigure(1, weight=1)
        self.ship_summary = ttk.Label(ship_fr, text='(refresh to load)', justify=tk.LEFT)
        self.ship_summary.grid(row=0, column=0, columnspan=4, sticky='w', padx=6, pady=4)

        ttk.Label(ship_fr, text='Trade hop range (LY)').grid(row=1, column=0, sticky='w', padx=6, pady=2)
        self.trade_range_var = tk.StringVar(value=str(ed_ap.config.get('TradeJumpRange', 0) or 0))
        ttk.Entry(ship_fr, textvariable=self.trade_range_var, width=10).grid(row=1, column=1, sticky='w', padx=4)
        ttk.Label(ship_fr, text='0 = use Loadout MaxJumpRange').grid(row=1, column=2, sticky='w', padx=4)

        ttk.Button(ship_fr, text='Refresh ship', command=self.refresh_ship).grid(row=1, column=3, padx=6, pady=2)

        # --- Filters ---
        filt = ttk.LabelFrame(self.frame, text='Search filters')
        filt.grid(row=1, column=0, sticky='ew', padx=8, pady=6)
        for c in range(6):
            filt.columnconfigure(c, weight=0)

        ttk.Label(filt, text='Min profit/t').grid(row=0, column=0, sticky='w', padx=6)
        self.min_profit_var = tk.StringVar(value=str(ed_ap.config.get('TradeLoopMinProfitPerTon', 1000)))
        ttk.Entry(filt, textvariable=self.min_profit_var, width=10).grid(row=0, column=1, sticky='w', padx=4)

        ttk.Label(filt, text='Max jumps').grid(row=0, column=2, sticky='w', padx=6)
        self.max_jumps_var = tk.StringVar(value=str(ed_ap.config.get('TradeLoopMaxJumps', 1)))
        ent_max_jumps = ttk.Entry(filt, textvariable=self.max_jumps_var, width=6)
        ent_max_jumps.grid(row=0, column=3, sticky='w', padx=4)
        ToolTip(
            ent_max_jumps,
            msg='Max FSD jumps to the sell station (1–5).\n'
                'Still one buy→sell trade; Galaxy Map handles multi-jump routes.\n'
                'Search radius ≈ ship hop range × this value.',
            delay=1.0,
            bg='#808080',
            fg='#FFFFFF',
        )

        ttk.Label(filt, text='Max arrival LS (0=no limit)').grid(row=0, column=4, sticky='w', padx=6)
        _arrival_default = ed_ap.config.get('TradeLoopMaxArrivalLs')
        if _arrival_default is None:
            _arrival_default = ed_ap.config.get('TradeLoopMaxDistanceLy', 0)
        self.max_arrival_ls_var = tk.StringVar(value=str(_arrival_default if _arrival_default is not None else 0))
        ent_max_arrival = ttk.Entry(filt, textvariable=self.max_arrival_ls_var, width=10)
        ent_max_arrival.grid(row=0, column=5, sticky='w', padx=4)
        ToolTip(
            ent_max_arrival,
            msg='Max distance-to-arrival of the sell station (light seconds from the star).\n'
                '0 = no limit. Filters out deep-system stations.',
            delay=1.0,
            bg='#808080',
            fg='#FFFFFF',
        )

        ttk.Label(filt, text='Load from').grid(row=1, column=0, sticky='w', padx=6)
        _src = str(ed_ap.config.get('TradeMarketSource', 'ardent') or 'ardent').strip().lower()
        if _src not in ('spansh', 'ardent'):
            _src = 'ardent'
        self.market_source_var = tk.StringVar(value='Ardent' if _src == 'ardent' else 'Spansh')
        src_combo = ttk.Combobox(
            filt,
            textvariable=self.market_source_var,
            values=('Ardent', 'Spansh'),
            state='readonly',
            width=10,
        )
        src_combo.grid(row=1, column=1, sticky='w', padx=4)
        ToolTip(
            src_combo,
            msg='Market data backend for Find Loops (and Shopping / Powerplay fillers).\n'
                'Spansh: trade/route + commodity sell/buy.\n'
                'Ardent: nearby imports/exports (often faster).',
            delay=1.0,
            bg='#808080',
            fg='#FFFFFF',
        )
        src_combo.bind('<<ComboboxSelected>>', lambda _e: self._on_market_source_change())

        ttk.Label(filt, text='Route mode').grid(row=1, column=2, sticky='w', padx=6)
        _mode = str(ed_ap.config.get('TradeLoopRouteMode', 'roundtrip') or 'roundtrip').strip().lower()
        self.route_mode_var = tk.StringVar(
            value='Multi-hop' if _mode == 'multihop' else 'Round-trip'
        )
        mode_combo = ttk.Combobox(
            filt,
            textvariable=self.route_mode_var,
            values=('Round-trip', 'Multi-hop'),
            state='readonly',
            width=12,
        )
        mode_combo.grid(row=1, column=3, sticky='w', padx=4)
        ToolTip(
            mode_combo,
            msg='Round-trip: A↔B with optional return load.\n'
                'Multi-hop: greedy buy→sell→buy→sell chain (open route).',
            delay=1.0,
            bg='#808080',
            fg='#FFFFFF',
        )
        mode_combo.bind('<<ComboboxSelected>>', lambda _e: self._on_route_mode_change())

        # Max hops beside route mode — shown only in Multi-hop
        self.hops_fr = ttk.Frame(filt)
        self.hops_fr.grid(row=1, column=4, columnspan=2, sticky='w', padx=6)
        ttk.Label(self.hops_fr, text='Max hops').pack(side='left')
        self.max_hops_var = tk.StringVar(value=str(ed_ap.config.get('TradeLoopMaxHops', 3) or 3))
        try:
            self.ent_max_hops = ttk.Spinbox(
                self.hops_fr,
                textvariable=self.max_hops_var,
                from_=2,
                to=5,
                width=4,
                wrap=False,
            )
        except tk.TclError:
            # Older Tk without ttk.Spinbox
            self.ent_max_hops = ttk.Entry(self.hops_fr, textvariable=self.max_hops_var, width=4)
        self.ent_max_hops.pack(side='left', padx=(4, 0))
        ToolTip(
            self.ent_max_hops,
            msg='Max buy→sell legs in the multi-hop chain (2–5).',
            delay=1.0,
            bg='#808080',
            fg='#FFFFFF',
        )
        self._sync_max_hops_visibility()

        ttk.Label(filt, text='Result limit').grid(row=2, column=0, sticky='w', padx=6)
        self.limit_var = tk.StringVar(value=str(ed_ap.config.get('TradeLoopResultLimit', 15)))
        ttk.Entry(filt, textvariable=self.limit_var, width=6).grid(row=2, column=1, sticky='w', padx=4)

        self.large_pad_var = tk.BooleanVar(value=False)
        self.planetary_var = tk.BooleanVar(value=bool(ed_ap.config.get('TradeLoopAllowPlanetary', False)))
        ttk.Checkbutton(filt, text='Require large pad (auto from ship if L)', variable=self.large_pad_var)\
            .grid(row=2, column=2, columnspan=2, sticky='w', padx=6, pady=2)
        ttk.Checkbutton(filt, text='Allow planetary', variable=self.planetary_var)\
            .grid(row=2, column=4, columnspan=2, sticky='w', padx=6, pady=2)

        self.start_assist_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(filt, text='Start Trade Loop Assist after apply', variable=self.start_assist_var)\
            .grid(row=3, column=0, columnspan=3, sticky='w', padx=6, pady=2)

        # --- Actions ---
        actions = ttk.Frame(self.frame)
        actions.grid(row=2, column=0, sticky='ew', padx=8, pady=4)
        self.btn_find = ttk.Button(actions, text='Find Loops', command=self.find_loops, style='Accent.TButton')
        self.btn_find.pack(side='left', padx=4)
        self.btn_auto = ttk.Button(actions, text='Auto-Select Best', command=self.auto_select)
        self.btn_auto.pack(side='left', padx=4)
        self.btn_use = ttk.Button(actions, text='Use Selected', command=self.use_selected)
        self.btn_use.pack(side='left', padx=4)
        self.find_progress = ttk.Progressbar(actions, mode='indeterminate', length=120)
        self.find_progress.pack(side='left', padx=(8, 4))
        self.find_progress.pack_forget()  # shown only while searching
        self.status_var = tk.StringVar(
            value='Dock, open Commodities Market once (refresh Market.json), then Find Loops.'
        )
        self.status_var_label = ttk.Label(actions, textvariable=self.status_var)
        self.status_var_label.pack(side='left', padx=6)

        # --- Results ---
        self._tree_fr = ttk.LabelFrame(self.frame, text='')
        self._tree_fr.grid(row=3, column=0, sticky='nsew', padx=8, pady=6)
        self._tree_fr.grid_columnconfigure(0, weight=1)
        self._tree_fr.grid_rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(self._tree_fr, show='headings', selectmode='browse')
        self._tree_scroll = ttk.Scrollbar(self._tree_fr, orient='vertical', command=self.tree.yview)
        self.tree.configure(yscrollcommand=self._tree_scroll.set)
        self.tree.grid(row=0, column=0, sticky='nsew')
        self._tree_scroll.grid(row=0, column=1, sticky='ns')
        self.tree.bind('<Double-1>', lambda _e: self.use_selected())
        self._rebuild_results_tree()

        self.refresh_ship()

    def refresh_ship(self):
        try:
            self._apply_filter_vars_to_config()
            stats = build_ship_trade_stats(self.ed_ap)
            # Sync large-pad checkbox from ship if L
            if stats.requires_large_pad:
                self.large_pad_var.set(True)
            if stats.trade_jump_range and (self.trade_range_var.get() in ('', '0')):
                # show effective range in entry only when override is 0 — leave 0 meaning auto
                pass
            self.ship_summary.config(text='\n'.join(stats.summary_lines()))
            self.status_var.set('Ship data refreshed.')
        except Exception as e:
            logger.exception('TradeLoops refresh_ship')
            self.status_var.set(f'Refresh failed: {e}')

    def _market_source_key(self) -> str:
        return 'spansh' if (self.market_source_var.get() or '').strip().lower() == 'spansh' else 'ardent'

    def _route_mode_key(self) -> str:
        return 'multihop' if (self.route_mode_var.get() or '').strip().lower().startswith('multi') else 'roundtrip'

    def _is_multihop(self) -> bool:
        return self._route_mode_key() == 'multihop'

    def _on_market_source_change(self):
        key = self._market_source_key()
        self.ed_ap.config['TradeMarketSource'] = key
        self.finder.set_market_source(key)
        self.status_var.set(f'Market source: {self.market_source_var.get()}.')

    def _on_route_mode_change(self):
        self.ed_ap.config['TradeLoopRouteMode'] = self._route_mode_key()
        self._sync_max_hops_visibility()
        self._rebuild_results_tree()
        self.loops = []
        self.routes = []
        self.status_var.set(
            'Multi-hop mode: Find builds greedy buy→sell chains.'
            if self._is_multihop()
            else 'Round-trip mode: Find builds A↔B loops.'
        )

    def _sync_max_hops_visibility(self):
        if self._is_multihop():
            self.hops_fr.grid()
        else:
            self.hops_fr.grid_remove()

    def _rebuild_results_tree(self):
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        # Clear old columns
        self.tree['columns'] = ()
        if self._is_multihop():
            if self._tree_fr is not None:
                self._tree_fr.configure(
                    text='Multi-hop candidates (expand a row to see each hop; ranked by profit/jump)'
                )
            headings = {
                'hops': ('Hop', 48),
                'commodities': ('Commodity', 160),
                'route': ('Leg / Route', 340),
                'profit': ('Profit', 90),
                'ly': ('LY', 55),
                'jumps': ('Jumps', 55),
                'score': ('Cr/t', 65),
            }
            numeric = frozenset({'hops', 'profit', 'ly', 'jumps', 'score'})
            text_cols = {'commodities', 'route'}
        else:
            if self._tree_fr is not None:
                self._tree_fr.configure(
                    text='Round-trip candidates (A→B outbound + optional B→A return; ranked by combined profit)'
                )
            headings = {
                'commodity': ('Out', 110),
                'return': ('Return', 110),
                'route': ('A → B', 260),
                'amount': ('Tons', 48),
                'profit_t': ('Out Cr/t', 70),
                'out': ('Out Profit', 85),
                'ret': ('Ret Profit', 85),
                'combined': ('Combined', 90),
                'ly': ('LY', 50),
                'ls': ('Arr LS', 60),
                'jumps': ('Jumps', 48),
                'score': ('Score', 65),
            }
            numeric = frozenset(
                {'amount', 'profit_t', 'out', 'ret', 'combined', 'ly', 'ls', 'jumps', 'score'}
            )
            text_cols = {'commodity', 'return', 'route'}

        cols = tuple(headings.keys())
        self.tree['columns'] = cols
        for key, (title, width) in headings.items():
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, anchor=tk.W if key in text_cols else tk.E)
        self._tree_sorter = TreeColumnSorter(
            self.tree,
            titles={k: t for k, (t, _w) in headings.items()},
            numeric_columns=numeric,
        )

    def _apply_filter_vars_to_config(self):
        cfg = self.ed_ap.config
        try:
            cfg['TradeJumpRange'] = float(self.trade_range_var.get() or 0)
        except ValueError:
            cfg['TradeJumpRange'] = 0
        try:
            cfg['TradeLoopMinProfitPerTon'] = int(float(self.min_profit_var.get() or 0))
        except ValueError:
            pass
        try:
            jumps = int(float(self.max_jumps_var.get() or 1))
            cfg['TradeLoopMaxJumps'] = max(1, min(jumps, 5))
            self.max_jumps_var.set(str(cfg['TradeLoopMaxJumps']))
        except ValueError:
            cfg['TradeLoopMaxJumps'] = 1
        try:
            cfg['TradeLoopMaxArrivalLs'] = float(self.max_arrival_ls_var.get() or 0)
        except ValueError:
            pass
        try:
            cfg['TradeLoopResultLimit'] = int(float(self.limit_var.get() or 15))
        except ValueError:
            pass
        try:
            hops = int(float(self.max_hops_var.get() or 3))
            cfg['TradeLoopMaxHops'] = max(2, min(hops, 5))
            self.max_hops_var.set(str(cfg['TradeLoopMaxHops']))
        except ValueError:
            cfg['TradeLoopMaxHops'] = 3
        cfg['TradeLoopAllowPlanetary'] = bool(self.planetary_var.get())
        cfg['TradeMarketSource'] = self._market_source_key()
        cfg['TradeLoopRouteMode'] = self._route_mode_key()
        self.finder.set_market_source(cfg['TradeMarketSource'])

    def _set_find_busy(self, busy: bool, status: str | None = None):
        self._busy = busy
        self.btn_find.config(state='disabled' if busy else 'normal')
        self.btn_auto.config(state='disabled' if busy else 'normal')
        self.btn_use.config(state='disabled' if busy else 'normal')
        if busy:
            self.find_progress.pack(side='left', padx=(8, 4), before=self.status_var_label)
            self.find_progress.start(12)
        else:
            self.find_progress.stop()
            self.find_progress.pack_forget()
        if status is not None:
            self.status_var.set(status)

    def _on_find_progress(self, message: str):
        """UI-thread-safe status update from the finder worker."""
        self.gui.root.after(0, lambda m=message: self.status_var.set(m))

    def find_loops(self):
        if self._busy:
            return
        self._apply_filter_vars_to_config()
        self._rebuild_results_tree()
        self._set_find_busy(True, 'Reading Market.json…')
        self.loops = []
        self.routes = []

        multihop = self._is_multihop()

        def worker():
            try:
                stats = build_ship_trade_stats(self.ed_ap)
                if self.large_pad_var.get():
                    stats.requires_large_pad = True
                if multihop:
                    result = self.finder.find_multi_hop_routes(
                        stats, progress=self._on_find_progress
                    )
                    self.gui.root.after(0, lambda: self._on_find_multi_done(result))
                else:
                    result = self.finder.find_loops(stats, progress=self._on_find_progress)
                    self.gui.root.after(0, lambda: self._on_find_done(result))
            except Exception as e:
                logger.exception('find_loops')
                self.gui.root.after(0, lambda: self._on_find_done_err(str(e)))

        threading.Thread(target=worker, daemon=True).start()

    def _on_find_done_err(self, err: str):
        self._set_find_busy(False, err)
        messagebox.showerror('Trade Loops', err)

    def _on_find_done(self, result):
        self._set_find_busy(False)
        if result.stats:
            self.ship_summary.config(text='\n'.join(result.stats.summary_lines()))
        self.loops = result.loops or []
        self.routes = []
        self.tree.delete(*self.tree.get_children())
        if self._tree_sorter:
            self._tree_sorter.reset_indicators()
        for i, loop in enumerate(self.loops):
            self.tree.insert('', 'end', iid=str(i), values=(
                loop.commodity,
                loop.return_commodity or '—',
                f'{loop.buy_system} / {loop.buy_station} → {loop.sell_system} / {loop.sell_station}',
                loop.amount,
                f'{loop.profit_per_ton:,}',
                f'{loop.total_profit:,}',
                f'{loop.return_total_profit:,}' if loop.return_commodity else '—',
                f'{loop.combined_profit:,}',
                f'{loop.distance_ly:.1f}',
                f'{loop.arrival_ls:.0f}',
                loop.jumps_out,
                f'{loop.score:,.0f}',
            ))
        if result.error and not self.loops:
            self.status_var.set(result.error)
        else:
            with_ret = sum(1 for x in self.loops if x.return_commodity)
            self.status_var.set(
                f'Found {len(self.loops)} loop(s) ({with_ret} with return load).'
                + (f' ({result.error})' if result.error else '')
            )
        if self.loops:
            self.tree.selection_set('0')
            self.tree.focus('0')

    def _on_find_multi_done(self, result):
        self._set_find_busy(False)
        if result.stats:
            self.ship_summary.config(text='\n'.join(result.stats.summary_lines()))
        self.routes = result.routes or []
        self.loops = []
        self.tree.delete(*self.tree.get_children())
        if self._tree_sorter:
            self._tree_sorter.reset_indicators()
        for i, route in enumerate(self.routes):
            parent = str(i)
            self.tree.insert('', 'end', iid=parent, open=True, values=(
                route.hop_count,
                route.commodities,
                route.route_path,
                f'{route.total_profit:,}',
                f'{route.total_ly:.1f}',
                route.total_jumps,
                f'{route.score:,.0f}',
            ))
            # Child rows: one per buy→sell leg
            for j, leg in enumerate(route.legs, start=1):
                self.tree.insert(
                    parent,
                    'end',
                    iid=f'{i}-{j}',
                    values=(
                        f'{j}/{route.hop_count}',
                        leg.commodity,
                        (
                            f'{leg.buy_system}/{leg.buy_station} → '
                            f'{leg.sell_system}/{leg.sell_station}'
                        ),
                        f'{leg.total_profit:,}',
                        f'{leg.distance_ly:.1f}',
                        leg.jumps_out,
                        f'{leg.profit_per_ton:,}',
                    ),
                )
        if result.error and not self.routes:
            self.status_var.set(result.error)
        else:
            multi_n = sum(1 for r in self.routes if r.hop_count >= 2)
            avg_hops = (
                sum(r.hop_count for r in self.routes) / len(self.routes) if self.routes else 0
            )
            tip = ' Expand a row to see each hop.' if self.routes else ''
            self.status_var.set(
                f'Found {len(self.routes)} route(s) ({multi_n} with ≥2 hops, avg {avg_hops:.1f}).'
                + tip
                + (f' — {result.error}' if result.error else '')
            )
        if self.routes:
            self.tree.selection_set('0')
            self.tree.focus('0')

    def _selected_index(self) -> int | None:
        sel = self.tree.selection()
        if not sel:
            return None
        # Parent "0" or child "0-2" → route/loop index 0
        raw = str(sel[0]).split('-', 1)[0]
        try:
            return int(raw)
        except ValueError:
            return None

    def _selected_loop(self) -> TradeLoop | None:
        idx = self._selected_index()
        if idx is None or not (0 <= idx < len(self.loops)):
            return None
        return self.loops[idx]

    def _selected_route(self) -> TradeMultiRoute | None:
        idx = self._selected_index()
        if idx is None or not (0 <= idx < len(self.routes)):
            return None
        return self.routes[idx]

    def auto_select(self):
        if self._busy:
            messagebox.showinfo('Trade Loops', 'Busy — wait for Find Loops to finish.')
            return
        if self._is_multihop():
            if not self.routes:
                self.find_loops()
                self.status_var.set(
                    'Finding routes for auto-select… click Auto-Select again when results appear.'
                )
                return
            best = self.routes[0]
            self.tree.selection_set('0')
            self.tree.focus('0')
            self._apply_route(best)
            return
        if not self.loops:
            self.find_loops()
            self.status_var.set(
                'Finding loops for auto-select… click Auto-Select again when results appear, '
                'or double-click a row.'
            )
            return
        best = self.finder.auto_select(self.loops)
        if not best:
            messagebox.showinfo('Trade Loops', 'No loops to select.')
            return
        self.tree.selection_set('0')
        self.tree.focus('0')
        self._apply_loop(best)

    def use_selected(self):
        if self._busy:
            messagebox.showinfo('Trade Loops', 'Busy — wait for Find Loops to finish.')
            return
        if self._is_multihop() or self.routes:
            route = self._selected_route()
            if not route:
                messagebox.showinfo('Trade Loops', 'Select a route first (or use Auto-Select Best).')
                return
            self._apply_route(route)
            return
        loop = self._selected_loop()
        if not loop:
            messagebox.showinfo('Trade Loops', 'Select a loop first (or use Auto-Select Best).')
            return
        self._apply_loop(loop)

    def _after_apply(self, path: str, label: str):
        ok = self.ed_ap.waypoint.load_waypoint_file(path)
        if not ok:
            messagebox.showerror('Trade Loops', f'Wrote {path} but failed to load into Waypoint Assist.')
            return
        if hasattr(self.gui, 'waypoint_editor_tab'):
            self.gui.waypoint_editor_tab.editor_load_waypoint_file(path)
        self.ed_ap.config['WaypointFilepath'] = path
        self.status_var.set(f'Applied: {label}')
        self.gui.callback('log', f'Trade route applied: {label}')
        if self.start_assist_var.get():
            try:
                self.gui.checkboxvar['Trade Loop Assist'].set(1)
                self.gui.check_cb('Trade Loop Assist')
            except Exception:
                self.ed_ap.set_trade_loop_assist(True)
        else:
            messagebox.showinfo(
                'Trade Loops',
                f'Route saved to {path} and loaded.\n'
                f'Enable Trade Loop Assist on the Main tab when ready.\n\n{label}'
            )

    def _apply_loop(self, loop: TradeLoop):
        try:
            path = self.finder.export_waypoints(loop, './waypoints/trade_loop.json')
            self._after_apply(path, loop.label)
        except Exception as e:
            logger.exception('apply trade loop')
            messagebox.showerror('Trade Loops', str(e))

    def _apply_route(self, route: TradeMultiRoute):
        try:
            path = self.finder.export_waypoints_multi(route, './waypoints/trade_loop.json')
            self._after_apply(path, route.label)
        except Exception as e:
            logger.exception('apply multi-hop route')
            messagebox.showerror('Trade Loops', str(e))
