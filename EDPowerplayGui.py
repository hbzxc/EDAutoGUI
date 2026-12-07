from __future__ import annotations

import threading
import tkinter as tk
from tkinter import messagebox, ttk

from tktooltip import ToolTip

from EDlogger import logger
from PowerplayData import reinforcement_commodity_for, spansh_power_name
from PowerplayFinder import PowerplayFinder, PowerplayLoop
from ShipTradeStats import build_ship_trade_stats
from TreeviewSort import TreeColumnSorter


class PowerplayTab:
    """Notebook tab: discover Powerplay reinforcement loops; user picks one."""

    def __init__(self, parent, ed_ap, gui_app):
        self.ed_ap = ed_ap
        self.gui = gui_app
        self.finder = PowerplayFinder(ed_ap)
        self.loops: list[PowerplayLoop] = []
        self._busy = False

        self.frame = ttk.Frame(parent)
        self.frame.grid_columnconfigure(0, weight=1)
        self.frame.grid_rowconfigure(3, weight=1)

        ship_fr = ttk.LabelFrame(self.frame, text='Current ship / Power')
        ship_fr.grid(row=0, column=0, sticky='ew', padx=8, pady=6)
        ship_fr.columnconfigure(1, weight=1)
        self.ship_summary = ttk.Label(ship_fr, text='(refresh to load)', justify=tk.LEFT)
        self.ship_summary.grid(row=0, column=0, columnspan=4, sticky='w', padx=6, pady=4)

        ttk.Label(ship_fr, text='Pledged Power override').grid(row=1, column=0, sticky='w', padx=6, pady=2)
        self.power_var = tk.StringVar(value=str(ed_ap.config.get('PowerplayPower') or ''))
        ttk.Entry(ship_fr, textvariable=self.power_var, width=28).grid(row=1, column=1, sticky='w', padx=4)
        ttk.Label(ship_fr, text='(blank = use journal)').grid(row=1, column=2, sticky='w', padx=4)
        ttk.Button(ship_fr, text='Refresh', command=self.refresh_ship).grid(row=1, column=3, padx=6, pady=2)

        filt = ttk.LabelFrame(self.frame, text='Search filters')
        filt.grid(row=1, column=0, sticky='ew', padx=8, pady=6)

        ttk.Label(filt, text='Hop range LY (0=Loadout)').grid(row=0, column=0, sticky='w', padx=6)
        self.hop_var = tk.StringVar(value=str(ed_ap.config.get('TradeJumpRange', 0) or 0))
        ttk.Entry(filt, textvariable=self.hop_var, width=8).grid(row=0, column=1, sticky='w', padx=4)

        ttk.Label(filt, text='Max jumps').grid(row=0, column=2, sticky='w', padx=6)
        self.max_jumps_var = tk.StringVar(value=str(ed_ap.config.get('PowerplayMaxJumps', 3)))
        ent_j = ttk.Entry(filt, textvariable=self.max_jumps_var, width=6)
        ent_j.grid(row=0, column=3, sticky='w', padx=4)
        ToolTip(
            ent_j,
            msg='Search radius ≈ hop range × max jumps.\nPickup: Fortified/Stronghold.\n'
                'Deliver: any friendly Exploited/Fortified/Stronghold (not same system).',
            delay=1.0,
            bg='#808080',
            fg='#FFFFFF',
        )

        ttk.Label(filt, text='Max arrival LS (0=none)').grid(row=0, column=4, sticky='w', padx=6)
        self.max_arrival_var = tk.StringVar(value=str(ed_ap.config.get('PowerplayMaxArrivalLs', 0) or 0))
        ttk.Entry(filt, textvariable=self.max_arrival_var, width=8).grid(row=0, column=5, sticky='w', padx=4)

        ttk.Label(filt, text='Result limit').grid(row=1, column=0, sticky='w', padx=6)
        self.limit_var = tk.StringVar(value=str(ed_ap.config.get('PowerplayResultLimit', 20)))
        ttk.Entry(filt, textvariable=self.limit_var, width=6).grid(row=1, column=1, sticky='w', padx=4)

        self.planetary_var = tk.BooleanVar(value=bool(ed_ap.config.get('PowerplayAllowPlanetary', False)))
        ttk.Checkbutton(filt, text='Allow planetary', variable=self.planetary_var)\
            .grid(row=1, column=2, columnspan=2, sticky='w', padx=6, pady=2)

        self.start_assist_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            filt,
            text='Start Powerplay Reinforce Assist after apply',
            variable=self.start_assist_var,
        ).grid(row=1, column=4, columnspan=2, sticky='w', padx=6, pady=2)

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
        self.find_progress.pack_forget()
        self.status_var = tk.StringVar(
            value='Pledge a Power, then Find Loops. Select one reinforcement route and Use Selected.'
        )
        ttk.Label(actions, textvariable=self.status_var).pack(side='left', padx=6)

        tree_fr = ttk.LabelFrame(
            self.frame,
            text='Reinforcement loops (pickup Stronghold/Fortified → deliver friendly; pick one)',
        )
        tree_fr.grid(row=3, column=0, sticky='nsew', padx=8, pady=6)
        tree_fr.grid_columnconfigure(0, weight=1)
        tree_fr.grid_rowconfigure(0, weight=1)

        cols = ('commodity', 'pickup', 'pstate', 'deliver', 'dstate', 'ly', 'origin', 'jumps', 'pls', 'dls')
        self.tree = ttk.Treeview(tree_fr, columns=cols, show='headings', selectmode='browse')
        headings = {
            'commodity': ('Commodity', 160),
            'pickup': ('Pickup', 200),
            'pstate': ('P State', 80),
            'deliver': ('Deliver', 200),
            'dstate': ('D State', 80),
            'ly': ('Haul LY', 60),
            'origin': ('To pick LY', 70),
            'jumps': ('~Jumps', 55),
            'pls': ('Pick LS', 60),
            'dls': ('Del LS', 60),
        }
        for key, (title, width) in headings.items():
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, anchor=tk.W if key in ('commodity', 'pickup', 'deliver') else tk.E)
        self._tree_sorter = TreeColumnSorter(
            self.tree,
            titles={k: t for k, (t, _w) in headings.items()},
            numeric_columns=frozenset({'ly', 'origin', 'jumps', 'pls', 'dls'}),
        )
        scroll = ttk.Scrollbar(tree_fr, orient='vertical', command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.grid(row=0, column=0, sticky='nsew')
        scroll.grid(row=0, column=1, sticky='ns')
        self.tree.bind('<Double-1>', lambda _e: self.use_selected())

        self.refresh_ship()

    def refresh_ship(self):
        try:
            self._apply_filter_vars_to_config()
            stats = build_ship_trade_stats(self.ed_ap)
            power = self.finder.resolved_power()
            commodity = reinforcement_commodity_for(power) if power else ''
            lines = stats.summary_lines()
            lines.append(f'Pledged Power: {power or "(unknown)"} → Spansh {spansh_power_name(power) or "?"}')
            lines.append(f'Reinforcement cargo: {commodity or "(n/a)"}')
            self.ship_summary.config(text='\n'.join(lines))
            self.status_var.set('Ship / Power data refreshed.')
        except Exception as e:
            logger.exception('Powerplay refresh_ship')
            self.status_var.set(f'Refresh failed: {e}')

    def _apply_filter_vars_to_config(self):
        cfg = self.ed_ap.config
        cfg['PowerplayPower'] = (self.power_var.get() or '').strip()
        try:
            cfg['TradeJumpRange'] = float(self.hop_var.get() or 0)
        except ValueError:
            cfg['TradeJumpRange'] = 0
        try:
            jumps = int(float(self.max_jumps_var.get() or 3))
            cfg['PowerplayMaxJumps'] = max(1, min(jumps, 8))
            self.max_jumps_var.set(str(cfg['PowerplayMaxJumps']))
        except ValueError:
            cfg['PowerplayMaxJumps'] = 3
        try:
            cfg['PowerplayMaxArrivalLs'] = float(self.max_arrival_var.get() or 0)
        except ValueError:
            cfg['PowerplayMaxArrivalLs'] = 0
        try:
            cfg['PowerplayResultLimit'] = int(float(self.limit_var.get() or 20))
        except ValueError:
            pass
        cfg['PowerplayAllowPlanetary'] = bool(self.planetary_var.get())

    def _set_find_busy(self, busy: bool, status: str | None = None):
        self._busy = busy
        state = 'disabled' if busy else 'normal'
        self.btn_find.config(state=state)
        self.btn_auto.config(state=state)
        self.btn_use.config(state=state)
        if busy:
            self.find_progress.pack(side='left', padx=(8, 4))
            self.find_progress.start(12)
        else:
            self.find_progress.stop()
            self.find_progress.pack_forget()
        if status is not None:
            self.status_var.set(status)

    def find_loops(self):
        if self._busy:
            return
        self._apply_filter_vars_to_config()
        self._set_find_busy(True, 'Searching Spansh…')

        def work():
            def progress(msg: str):
                self.frame.after(0, lambda m=msg: self.status_var.set(m))

            try:
                result = self.finder.find_loops(progress=progress)
            except Exception as e:
                logger.exception('Powerplay find_loops')
                result = None
                err = str(e)
            else:
                err = result.error if result else 'Unknown error'

            def done():
                self._set_find_busy(False)
                self.loops = []
                for iid in self.tree.get_children():
                    self.tree.delete(iid)
                self._tree_sorter.reset_indicators()
                if result is None:
                    self.status_var.set(f'Find failed: {err}')
                    return
                if result.error and not result.loops:
                    self.status_var.set(result.error)
                    return
                self.loops = result.loops
                for i, loop in enumerate(self.loops):
                    self.tree.insert(
                        '',
                        'end',
                        iid=str(i),
                        values=(
                            loop.commodity,
                            f'{loop.pickup_system} / {loop.pickup_station}',
                            loop.pickup_state,
                            f'{loop.deliver_system} / {loop.deliver_station}',
                            loop.deliver_state,
                            f'{loop.distance_ly:.1f}',
                            f'{loop.origin_ly:.1f}',
                            loop.jumps_est,
                            f'{loop.pickup_arrival_ls:.0f}',
                            f'{loop.deliver_arrival_ls:.0f}',
                        ),
                    )
                self.status_var.set(f'{len(self.loops)} loops — select one and Use Selected.')

            self.frame.after(0, done)

        threading.Thread(target=work, daemon=True).start()

    def _selected_loop(self) -> PowerplayLoop | None:
        sel = self.tree.selection()
        if not sel:
            return None
        try:
            idx = int(sel[0])
        except ValueError:
            return None
        if 0 <= idx < len(self.loops):
            return self.loops[idx]
        return None

    def auto_select(self):
        if self._busy:
            messagebox.showinfo('Powerplay', 'Busy — wait for the current search/apply to finish.')
            return
        if not self.loops:
            messagebox.showinfo('Powerplay', 'Find loops first.')
            return
        loop = self.finder.auto_select(self.loops)
        if loop is None:
            return
        self.tree.selection_set('0')
        self.tree.focus('0')
        self.use_selected()

    def use_selected(self):
        if self._busy:
            messagebox.showinfo('Powerplay', 'Busy — wait for the current search/apply to finish.')
            return
        loop = self._selected_loop()
        if loop is None:
            messagebox.showinfo('Powerplay', 'Select a loop in the list first.')
            return
        self._apply_loop(loop)

    def _apply_loop(self, loop: PowerplayLoop):
        """Export on a worker thread (Spansh can take a while); finish on the UI thread."""
        if self._busy:
            messagebox.showinfo('Powerplay', 'Busy — wait for the current search/apply to finish.')
            return
        self._set_find_busy(True, 'Finding best filler trades between stations…')

        def work():
            path = ''
            err = ''

            def progress(msg: str):
                self.frame.after(0, lambda m=msg: self.status_var.set(m))

            try:
                path = self.finder.export_waypoints(loop, progress=progress)
            except Exception as e:
                logger.exception('Powerplay apply loop (export)')
                err = str(e)

            def done():
                self._set_find_busy(False)
                if err or not path:
                    self.status_var.set(f'Apply failed: {err or "unknown error"}')
                    messagebox.showerror('Powerplay', err or 'Failed to export waypoints.')
                    return
                try:
                    loaded = False
                    if hasattr(self.gui, 'waypoint_editor_tab') and self.gui.waypoint_editor_tab:
                        try:
                            self.gui.waypoint_editor_tab.editor_load_waypoint_file(path)
                            loaded = True
                        except Exception:
                            logger.exception('Powerplay load into waypoint editor')
                    if not self.ed_ap.waypoint.load_waypoint_file(path):
                        messagebox.showerror(
                            'Powerplay',
                            f'Wrote {path} but failed to load into Waypoint Assist.',
                        )
                        return
                    self.ed_ap.config['WaypointFilepath'] = path
                    msg = f'Applied reinforcement loop to {path}\n\n{loop.label}'
                    if self.start_assist_var.get():
                        if 'Powerplay Reinforce Assist' in self.gui.checkboxvar:
                            self.gui.checkboxvar['Powerplay Reinforce Assist'].set(1)
                            self.gui.check_cb('Powerplay Reinforce Assist')
                        messagebox.showinfo(
                            'Powerplay',
                            msg + '\n\nStarting Powerplay Reinforce Assist.',
                        )
                    else:
                        messagebox.showinfo(
                            'Powerplay',
                            msg
                            + '\n\nEnable Powerplay Reinforce Assist on the Main tab when ready.',
                        )
                    self.status_var.set(
                        f'Applied: {loop.pickup_system} → {loop.deliver_system}'
                        + (
                            f' | fill {loop.fill_outbound or "-"} / {loop.fill_return or "-"}'
                            if (loop.fill_outbound or loop.fill_return)
                            else ''
                        )
                    )
                except Exception as e:
                    logger.exception('Powerplay apply loop (UI finish)')
                    messagebox.showerror('Powerplay', str(e))

            self.frame.after(0, done)

        threading.Thread(target=work, daemon=True).start()
