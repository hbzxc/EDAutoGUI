from __future__ import annotations

import threading
import tkinter as tk
from tkinter import messagebox, ttk

from tktooltip import ToolTip

import EDAP_data
from EDlogger import logger
from ShipTradeStats import build_ship_trade_stats
from ShoppingFinder import ShoppingFinder, ShoppingItemRequest, ShoppingRoute
from TreeviewSort import TreeColumnSorter


class ShoppingTab:
    """Notebook tab: build a shopping list and plot buy stations (Spansh or Ardent)."""

    def __init__(self, parent, ed_ap, gui_app):
        self.ed_ap = ed_ap
        self.gui = gui_app
        self.finder = ShoppingFinder(ed_ap)
        self.route: ShoppingRoute | None = None
        self._busy = False
        self._list_rows: list[dict] = []  # {name_var, qty_var, fill_var}

        self.frame = ttk.Frame(parent)
        self.frame.grid_columnconfigure(0, weight=1)
        self.frame.grid_rowconfigure(4, weight=1)

        commodities = EDAP_data.sorted_commodities()

        # --- Ship ---
        ship_fr = ttk.LabelFrame(self.frame, text='Current ship')
        ship_fr.grid(row=0, column=0, sticky='ew', padx=8, pady=6)
        ship_fr.columnconfigure(1, weight=1)
        self.ship_summary = ttk.Label(ship_fr, text='(refresh to load)', justify=tk.LEFT)
        self.ship_summary.grid(row=0, column=0, columnspan=3, sticky='w', padx=6, pady=4)
        ttk.Button(ship_fr, text='Refresh ship', command=self.refresh_ship).grid(
            row=0, column=3, padx=6, pady=4
        )

        # --- Shopping list ---
        list_fr = ttk.LabelFrame(self.frame, text='Shopping list')
        list_fr.grid(row=1, column=0, sticky='ew', padx=8, pady=6)
        list_fr.columnconfigure(0, weight=1)

        hdr = ttk.Frame(list_fr)
        hdr.grid(row=0, column=0, sticky='ew', padx=4, pady=2)
        ttk.Label(hdr, text='Commodity', width=28).pack(side='left', padx=4)
        ttk.Label(hdr, text='Qty', width=8).pack(side='left', padx=4)
        ttk.Label(hdr, text='Fill cargo').pack(side='left', padx=4)

        self.list_body = ttk.Frame(list_fr)
        self.list_body.grid(row=1, column=0, sticky='ew', padx=4, pady=2)
        self.list_body.columnconfigure(0, weight=1)

        btns = ttk.Frame(list_fr)
        btns.grid(row=2, column=0, sticky='w', padx=4, pady=4)
        ttk.Button(btns, text='Add item', command=lambda: self._add_row(commodities)).pack(
            side='left', padx=4
        )
        ttk.Button(btns, text='Remove selected', command=self._remove_last_row).pack(
            side='left', padx=4
        )
        ttk.Button(btns, text='Clear list', command=self._clear_rows).pack(side='left', padx=4)

        self._commodities = commodities
        self._add_row(commodities)
        self._add_row(commodities)

        # --- Filters ---
        filt = ttk.LabelFrame(self.frame, text='Search filters')
        filt.grid(row=2, column=0, sticky='ew', padx=8, pady=6)

        ttk.Label(filt, text='Load from').grid(row=0, column=0, sticky='w', padx=6)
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
        src_combo.grid(row=0, column=1, sticky='w', padx=4)
        ToolTip(
            src_combo,
            msg='Market data backend for Find Route.\n'
                'Spansh or Ardent (nearby exporters; often faster).',
            delay=1.0,
            bg='#808080',
            fg='#FFFFFF',
        )
        src_combo.bind('<<ComboboxSelected>>', lambda _e: self._on_market_source_change())

        ttk.Label(filt, text='Max jumps').grid(row=0, column=2, sticky='w', padx=6)
        self.max_jumps_var = tk.StringVar(value=str(ed_ap.config.get('ShoppingMaxJumps', 5)))
        ent_j = ttk.Entry(filt, textvariable=self.max_jumps_var, width=6)
        ent_j.grid(row=0, column=3, sticky='w', padx=4)
        ToolTip(
            ent_j,
            msg='Search radius ≈ ship hop range × max jumps.',
            delay=1.0,
            bg='#808080',
            fg='#FFFFFF',
        )

        ttk.Label(filt, text='Max arrival LS (0=none)').grid(row=0, column=4, sticky='w', padx=6)
        self.max_arrival_var = tk.StringVar(
            value=str(ed_ap.config.get('ShoppingMaxArrivalLs', 0) or 0)
        )
        ttk.Entry(filt, textvariable=self.max_arrival_var, width=8).grid(
            row=0, column=5, sticky='w', padx=4
        )

        self.large_pad_var = tk.BooleanVar(
            value=bool(ed_ap.config.get('ShoppingRequireLargePad', False))
        )
        ttk.Checkbutton(
            filt, text='Require large pad', variable=self.large_pad_var
        ).grid(row=1, column=0, columnspan=2, sticky='w', padx=6, pady=2)

        self.planetary_var = tk.BooleanVar(
            value=bool(ed_ap.config.get('ShoppingAllowPlanetary', False))
        )
        ttk.Checkbutton(
            filt, text='Allow planetary', variable=self.planetary_var
        ).grid(row=1, column=2, columnspan=2, sticky='w', padx=6, pady=2)

        self.start_assist_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            filt,
            text='Start Waypoint Assist after apply',
            variable=self.start_assist_var,
        ).grid(row=1, column=4, columnspan=2, sticky='w', padx=6, pady=2)

        # --- Actions ---
        actions = ttk.Frame(self.frame)
        actions.grid(row=3, column=0, sticky='ew', padx=8, pady=4)
        self.btn_find = ttk.Button(
            actions, text='Find Route', command=self.find_route, style='Accent.TButton'
        )
        self.btn_find.pack(side='left', padx=4)
        self.btn_apply = ttk.Button(actions, text='Apply Route', command=self.apply_route)
        self.btn_apply.pack(side='left', padx=4)
        self.find_progress = ttk.Progressbar(actions, mode='indeterminate', length=120)
        self.find_progress.pack(side='left', padx=(8, 4))
        self.find_progress.pack_forget()
        self.status_var = tk.StringVar(
            value='Add commodities, then Find Route. Apply writes waypoints/shopping_run.json.'
        )
        ttk.Label(actions, textvariable=self.status_var).pack(side='left', padx=6)

        # --- Results ---
        tree_fr = ttk.LabelFrame(self.frame, text='Planned stops')
        tree_fr.grid(row=4, column=0, sticky='nsew', padx=8, pady=6)
        tree_fr.columnconfigure(0, weight=1)
        tree_fr.rowconfigure(0, weight=1)

        cols = ('stop', 'system', 'station', 'items', 'dist', 'jumps', 'arrival')
        self.tree = ttk.Treeview(tree_fr, columns=cols, show='headings', height=10)
        headings = {
            'stop': '#',
            'system': 'System',
            'station': 'Station',
            'items': 'Buys',
            'dist': 'LY',
            'jumps': 'Jumps',
            'arrival': 'Arrival LS',
        }
        widths = {
            'stop': 40,
            'system': 140,
            'station': 160,
            'items': 280,
            'dist': 70,
            'jumps': 60,
            'arrival': 90,
        }
        for c in cols:
            self.tree.heading(c, text=headings[c])
            self.tree.column(c, width=widths[c], anchor='w')
        self._tree_sorter = TreeColumnSorter(
            self.tree,
            titles=headings,
            numeric_columns=frozenset({'stop', 'dist', 'jumps', 'arrival'}),
        )
        scroll = ttk.Scrollbar(tree_fr, orient='vertical', command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.grid(row=0, column=0, sticky='nsew')
        scroll.grid(row=0, column=1, sticky='ns')

        self.refresh_ship()

    def _add_row(self, commodities: list[str], name: str = '', qty: int = 1):
        row_fr = ttk.Frame(self.list_body)
        row_fr.pack(fill='x', pady=1)
        name_var = tk.StringVar(value=name)
        qty_var = tk.StringVar(value=str(qty))
        fill_var = tk.BooleanVar(value=False)
        combo = ttk.Combobox(row_fr, textvariable=name_var, values=commodities, width=36)
        combo.pack(side='left', padx=4)
        ttk.Entry(row_fr, textvariable=qty_var, width=8).pack(side='left', padx=4)
        ttk.Checkbutton(row_fr, variable=fill_var).pack(side='left', padx=4)
        self._list_rows.append(
            {'frame': row_fr, 'name': name_var, 'qty': qty_var, 'fill': fill_var}
        )

    def _remove_last_row(self):
        if not self._list_rows:
            return
        row = self._list_rows.pop()
        row['frame'].destroy()

    def _clear_rows(self):
        while self._list_rows:
            self._remove_last_row()
        self._add_row(self._commodities)

    def _collect_items(self) -> list[ShoppingItemRequest]:
        items: list[ShoppingItemRequest] = []
        for row in self._list_rows:
            name = (row['name'].get() or '').strip()
            if not name:
                continue
            try:
                qty = int(float(row['qty'].get() or 0))
            except ValueError:
                qty = 0
            items.append(
                ShoppingItemRequest(
                    name=name,
                    quantity=qty,
                    fill_cargo=bool(row['fill'].get()),
                )
            )
        return items

    def refresh_ship(self):
        try:
            stats = build_ship_trade_stats(self.ed_ap)
            self.ship_summary.config(text='\n'.join(stats.summary_lines()))
        except Exception:
            logger.exception('Shopping refresh ship')
            self.ship_summary.config(text='(failed to read ship state)')

    def _market_source_key(self) -> str:
        return 'spansh' if (self.market_source_var.get() or '').strip().lower() == 'spansh' else 'ardent'

    def _on_market_source_change(self):
        key = self._market_source_key()
        self.ed_ap.config['TradeMarketSource'] = key
        self.finder.set_market_source(key)
        self.status_var.set(f'Market source: {self.market_source_var.get()}.')

    def _apply_filters_to_config(self):
        cfg = self.ed_ap.config
        try:
            cfg['ShoppingMaxJumps'] = max(1, min(int(float(self.max_jumps_var.get() or 5)), 8))
        except ValueError:
            cfg['ShoppingMaxJumps'] = 5
        try:
            cfg['ShoppingMaxArrivalLs'] = float(self.max_arrival_var.get() or 0)
        except ValueError:
            cfg['ShoppingMaxArrivalLs'] = 0
        cfg['ShoppingRequireLargePad'] = bool(self.large_pad_var.get())
        cfg['ShoppingAllowPlanetary'] = bool(self.planetary_var.get())
        cfg['TradeMarketSource'] = self._market_source_key()
        self.finder.set_market_source(cfg['TradeMarketSource'])

    def find_route(self):
        if self._busy:
            return
        items = self._collect_items()
        if not items:
            messagebox.showinfo('Shopping', 'Add at least one commodity.')
            return
        self._apply_filters_to_config()
        self.refresh_ship()
        self._busy = True
        self.btn_find.config(state='disabled')
        self.btn_apply.config(state='disabled')
        self.find_progress.pack(side='left', padx=(8, 4))
        self.find_progress.start(12)
        self.status_var.set(f'Searching {self.market_source_var.get()}…')

        def work():
            def progress(msg: str):
                self.frame.after(0, lambda m=msg: self.status_var.set(m))

            try:
                route = self.finder.plan_route(items, progress=progress)
            except Exception as e:
                logger.exception('Shopping find_route')
                route = ShoppingRoute(error=str(e))

            def done():
                self._busy = False
                self.btn_find.config(state='normal')
                self.btn_apply.config(state='normal')
                self.find_progress.stop()
                self.find_progress.pack_forget()
                self.route = route
                for iid in self.tree.get_children():
                    self.tree.delete(iid)
                self._tree_sorter.reset_indicators()
                if route.error and not route.stops:
                    self.status_var.set(route.error)
                    return
                for i, stop in enumerate(route.stops, start=1):
                    items_s = ', '.join(
                        f'{n}×{q}@{stop.buy_prices.get(n, "?")}' for n, q in stop.buys.items()
                    )
                    self.tree.insert(
                        '',
                        'end',
                        iid=str(i),
                        values=(
                            i,
                            stop.system,
                            stop.station,
                            items_s,
                            f'{stop.distance_ly:.1f}',
                            stop.jumps_est,
                            f'{stop.arrival_ls:.0f}',
                        ),
                    )
                msg = f'{route.label}'
                if route.unfulfilled:
                    msg += f' — missing: {", ".join(route.unfulfilled)}'
                if route.error:
                    msg += f' ({route.error})'
                self.status_var.set(msg)

            self.frame.after(0, done)

        threading.Thread(target=work, daemon=True).start()

    def apply_route(self):
        if self._busy:
            messagebox.showinfo('Shopping', 'Busy — wait for Find Route to finish.')
            return
        if not self.route or not self.route.stops:
            messagebox.showinfo('Shopping', 'Find a route first.')
            return

        self._busy = True
        self.btn_find.config(state='disabled')
        self.btn_apply.config(state='disabled')
        self.status_var.set('Writing shopping waypoints…')
        route = self.route

        def work():
            path = ''
            err = ''
            try:
                path = self.finder.export_waypoints(route)
            except Exception as e:
                logger.exception('Shopping export')
                err = str(e)

            def done():
                self._busy = False
                self.btn_find.config(state='normal')
                self.btn_apply.config(state='normal')
                if err or not path:
                    messagebox.showerror('Shopping', err or 'Export failed.')
                    return
                try:
                    if hasattr(self.gui, 'waypoint_editor_tab') and self.gui.waypoint_editor_tab:
                        try:
                            self.gui.waypoint_editor_tab.editor_load_waypoint_file(path)
                        except Exception:
                            logger.exception('Shopping load into waypoint editor')
                    if not self.ed_ap.waypoint.load_waypoint_file(path):
                        messagebox.showerror(
                            'Shopping',
                            f'Wrote {path} but failed to load into Waypoint Assist.',
                        )
                        return
                    self.ed_ap.config['WaypointFilepath'] = path
                    msg = f'Applied shopping run to {path}\n\n{route.label}'
                    if route.unfulfilled:
                        msg += f'\n\nUnfulfilled: {", ".join(route.unfulfilled)}'
                    if self.start_assist_var.get():
                        if 'Waypoint Assist' in self.gui.checkboxvar:
                            self.gui.checkboxvar['Waypoint Assist'].set(1)
                            self.gui.check_cb('Waypoint Assist')
                        messagebox.showinfo('Shopping', msg + '\n\nStarting Waypoint Assist.')
                    else:
                        messagebox.showinfo(
                            'Shopping',
                            msg + '\n\nEnable Waypoint Assist on the Main tab when ready.',
                        )
                    self.status_var.set(f'Applied: {path}')
                except Exception as e:
                    logger.exception('Shopping apply UI')
                    messagebox.showerror('Shopping', str(e))

            self.frame.after(0, done)

        threading.Thread(target=work, daemon=True).start()
