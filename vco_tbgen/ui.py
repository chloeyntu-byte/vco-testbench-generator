"""RF-FIELDWORK editor for the work-library oscillator fixture."""
import copy
import json
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import fieldwork_tk as fw
from .completion import materialize
from .request import ROLES, SCHEMA, finite, to_spec
from .spec import plan
from .transaction import _target, cell_revision


class GeneratorWindow:
    def __init__(self, root, request_path=None):
        self.root = root
        self.request = None
        self.busy = False
        self.completed = Queue()
        root.title('VCO TB Generator')
        root.geometry('1000x770')
        root.minsize(800, 660)
        fw.apply(root, product='vco')
        fw.header(root, 'VCO TB Generator', 'Oscillator testbench').pack(fill='x')
        body = ttk.Frame(root, padding=(16, 12))
        body.pack(fill='both', expand=True)

        location = ttk.LabelFrame(body, text='Work library', padding=8)
        location.pack(fill='x', pady=(0, 8))
        location.columnconfigure(1, weight=1)
        self.identity = tk.StringVar(value='Open a testbench request to start.')
        ttk.Label(location, textvariable=self.identity, style='Panel.TLabel').grid(row=0, column=0, columnspan=2, sticky='w')
        self.open_button = ttk.Button(location, text='Open request…', command=self.open_request)
        self.open_button.grid(row=0, column=2, padx=(12, 0))
        self.target_cell = self._entry(location, 1, 'TB cell', '')
        self.mapping = tk.StringVar()
        ttk.Label(location, textvariable=self.mapping, style='PanelDim.TLabel', wraplength=780).grid(
            row=2, column=0, columnspan=3, sticky='w', pady=(4, 0))

        panes = ttk.Panedwindow(body, orient='horizontal')
        panes.pack(fill='both', expand=True)
        interface = ttk.LabelFrame(panes, text='DUT ports', padding=8)
        settings = ttk.Frame(panes, padding=(8, 0, 0, 0))
        panes.add(interface, weight=6)
        panes.add(settings, weight=5)
        table = ttk.Frame(interface)
        table.pack(fill='both', expand=True)
        self.ports = ttk.Treeview(table, columns=('port', 'net', 'role'), show='headings', selectmode='browse')
        for column, heading in [('port', 'Port'), ('net', 'Net'), ('role', 'Role')]:
            self.ports.heading(column, text=heading)
            self.ports.column(column, width=105, minwidth=70)
        scroll = ttk.Scrollbar(table, orient='vertical', command=self.ports.yview)
        self.ports.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.ports.pack(side='left', fill='both', expand=True)
        self.ports.bind('<<TreeviewSelect>>', self._select_port)

        edit = ttk.Frame(interface, style='Panel.TFrame')
        edit.pack(fill='x', pady=(8, 0))
        ttk.Label(edit, text='Selected port role', style='Panel.TLabel').pack(side='left')
        self.role = ttk.Combobox(edit, values=ROLES, state='disabled', width=13)
        self.role.pack(side='right')
        self.role.bind('<<ComboboxSelected>>', self._change_role)

        tabs = ttk.Notebook(settings)
        tabs.pack(fill='both', expand=True)
        self.operating = ttk.Frame(tabs, padding=8)
        analysis = ttk.Frame(tabs, padding=8)
        corners = ttk.Frame(tabs, padding=8)
        tabs.add(self.operating, text='Operating point')
        tabs.add(analysis, text='HB / Noise')
        tabs.add(corners, text='Corners')
        self.operating.columnconfigure(1, weight=1)
        analysis.columnconfigure(1, weight=1)
        self.frequency = self._entry(analysis, 0, 'Frequency guess (GHz)', '')
        self.harmonics = self._entry(analysis, 1, 'HB harmonics', '15')
        self.offsets = self._entry(analysis, 2, 'PN offsets (Hz, comma-separated)', '10000')
        ttk.Label(corners, text='Optional corner list (JSON)').pack(anchor='w', pady=(0, 5))
        self.corners = tk.Text(corners, height=7, width=26, font='TkFixedFont', padx=6, pady=5)
        self.corners.pack(fill='both', expand=True)

        result = ttk.LabelFrame(body, text='Generation log', padding=6)
        result.pack(fill='x', pady=(8, 8))
        self.log = tk.Text(result, height=5, wrap='word', padx=6, pady=4, state='disabled')
        self.log.pack(fill='x')
        actions = ttk.Frame(body)
        actions.pack(fill='x')
        self.status = fw.StatusChip(actions, bg=fw.BG)
        self.status.pack(side='left')
        self.generate_button = ttk.Button(actions, text='Generate TB', style='Primary.TButton',
                                          command=self.generate, state='disabled')
        self.generate_button.pack(side='right')
        root.protocol('WM_DELETE_WINDOW', self._close)

        if request_path is not None:
            self.load_request(request_path)

    @staticmethod
    def _entry(parent, row, label, value):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky='w', padx=(0, 8), pady=3)
        variable = tk.StringVar(parent, value=str(value))
        ttk.Entry(parent, textvariable=variable, width=21).grid(row=row, column=1, sticky='ew', pady=3)
        return variable

    def _append(self, message):
        self.log.configure(state='normal')
        self.log.insert('end', str(message) + '\n')
        self.log.see('end')
        self.log.configure(state='disabled')

    def open_request(self):
        path = filedialog.askopenfilename(parent=self.root, title='Open TB request',
                                          filetypes=[('JSON request', '*.json')])
        if path:
            try:
                self.load_request(Path(path))
            except (ValueError, OSError, KeyError, TypeError) as error:
                messagebox.showerror('Open TB request', str(error), parent=self.root)

    def load_request(self, path):
        request = json.loads(Path(path).read_text())
        if request.get('schema') != SCHEMA:
            raise ValueError('Expected ' + SCHEMA)
        dut, target, analysis = (request[key] for key in ('dut', 'maestro', 'analysis'))
        self.identity.set('DUT  %s / %s  ·  %s + %s' %
                          (dut['lib'], dut['cell'], dut['view'], dut.get('symbol_view', 'symbol')))
        self.target_cell.set(target['cell'])
        self.mapping.set('Target library  ' + target['lib'] + '   ·   ' + request['cds_lib'])
        self.frequency.set(str(float(analysis['frequency_hz']) / 1e9))
        self.harmonics.set(str(analysis.get('harmonics', 15)))
        self.offsets.set(', '.join(map(str, analysis.get('offsets_hz', [10000]))))
        self.corners.delete('1.0', 'end')
        self.corners.insert('1.0', json.dumps(request.get('corners', []), indent=2))

        self.ports.delete(*self.ports.get_children())
        for index, port in enumerate(request['ports']):
            self.ports.insert('', 'end', iid=str(index), values=(port['name'], port['net'], port['role']))
        self.role.set('')
        self.role.configure(state='disabled')
        for widget in self.operating.winfo_children():
            widget.destroy()
        self.temperature = self._entry(self.operating, 0, 'Temperature (°C)', request.get('temperature_c', 27))
        names = {}
        self.source_values = {}
        row = 1
        for category in ('supplies', 'controls'):
            for index, entry in enumerate(request.get(category, [])):
                unit = 'A' if entry.get('kind') == 'current' else 'V'
                label = '%s (%s)' % (entry['positive'], unit)
                value = entry['value']
                if value in request['variables']:
                    names[value] = label
                else:
                    self.source_values[category, index] = self._entry(self.operating, row, label, value)
                    row += 1
        codes = {reg['code_variable']: reg['name'] for reg in request.get('registers', [])}
        self.variables = {}
        for row, (name, value) in enumerate(request['variables'].items(), start=row):
            label = (names[name] if name in names else
                     codes[name].removeprefix('REG_') + ' default code' if name in codes else name)
            self.variables[name] = self._entry(self.operating, row, label, value)
        self.request = request
        self.status.set('idle')
        self._append('Opened ' + str(path))
        self.generate_button.configure(state='normal')

    def _select_port(self, _event=None):
        selected = self.ports.selection()
        if selected:
            self.role.configure(state='readonly')
            self.role.set(self.ports.item(selected[0], 'values')[2])

    def _change_role(self, _event=None):
        selected = self.ports.selection()
        if selected:
            self.ports.set(selected[0], 'role', self.role.get())

    def _snapshot(self):
        data = copy.deepcopy(self.request)
        data['maestro']['cell'] = self.target_cell.get().strip()
        for index, port in enumerate(data['ports']):
            port['role'] = self.ports.set(str(index), 'role')
        codes = {row['code_variable'] for row in data.get('registers', [])}
        data['variables'] = {name: (int(var.get()) if name in codes else float(var.get()))
                             for name, var in self.variables.items()}
        for (category, index), entry in self.source_values.items():
            driver = data[category][index]
            driver['value'] = str(finite(float(entry.get()), driver['name']))
        data['temperature_c'] = float(self.temperature.get())
        data['analysis'] = dict(frequency_hz=float(self.frequency.get()) * 1e9,
                                harmonics=int(self.harmonics.get()),
                                offsets_hz=[float(value.strip()) for value in self.offsets.get().split(',')])
        data['corners'] = json.loads(self.corners.get('1.0', 'end'))
        return data

    def generate(self):
        if self.busy or self.request is None:
            return
        try:
            spec = to_spec(self._snapshot())
            frozen = plan(spec)
            if frozen['status'] != 'ready':
                raise ValueError('\n'.join(item['field'] + ' · ' + item['reason']
                                           for item in frozen['operations'] if item['op'] == 'ask'))
            cell = _target(spec).parent
            revision = cell_revision(cell)
            if revision and not messagebox.askyesno('Replace existing TB cell',
                    'Replace %s/%s? The existing cell will be backed up before writing.' %
                    (spec['maestro']['lib'], cell.name), parent=self.root):
                self._append('Generation cancelled. Choose another TB cell name to keep both.')
                return
        except (ValueError, OSError, RuntimeError, KeyError, TypeError) as error:
            self._failure(str(error))
            return

        self.busy = True
        self.open_button.configure(state='disabled')
        self.generate_button.configure(state='disabled')
        self.status.set('running', 'Writing schematic, config and Maestro')
        self._append('Plan validated. Waiting for the work library and generating ' +
                     spec['maestro']['lib'] + '/' + cell.name + '…')
        Thread(target=self._generate, args=(spec, frozen, revision), daemon=True).start()
        self.root.after(100, self._poll)

    def _generate(self, spec, frozen, revision):
        try:
            result = materialize(spec, frozen, replace_revision=revision)
        except Exception as error:
            result = {'status': 'failed', 'error': str(error)}
        self.completed.put(result)

    def _poll(self):
        try:
            result = self.completed.get_nowait()
        except Empty:
            self.root.after(100, self._poll)
            return
        self.busy = False
        self.open_button.configure(state='normal')
        self.generate_button.configure(state='normal')
        if result['status'] == 'prepared':
            target = result['spec']['maestro']
            cell = target['lib'] + '/' + target['cell']
            self.status.set('done', cell)
            self._append(cell + ' · ' + ', '.join(result['views']))
            self._append('Receipt: ' + result['manifest_path'])
            if result.get('cell_backup'):
                self._append('Original cell: ' + result['cell_backup'])
        else:
            self._failure(result.get('error', 'Generation did not complete'))
            if result.get('evidence'):
                self._append('Native logs: ' + result['evidence'])

    def _failure(self, error):
        self.status.set('error', 'See generation log')
        self._append(error)

    def _close(self):
        if self.busy:
            self._append('Generation is active. This window can close when it finishes.')
        else:
            self.root.destroy()


def launch(request_path=None):
    root = tk.Tk()
    try:
        GeneratorWindow(root, request_path)
    except Exception:
        root.destroy()
        raise
    root.mainloop()
    return 0
