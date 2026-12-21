"""RF-FIELDWORK editor for the work-library oscillator fixture."""
import copy
import errno
import hashlib
import json
import os
from pathlib import Path
from queue import Empty, Queue
import socket
import sys
import tempfile
from threading import Thread
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import fieldwork_tk as fw
from .completion import materialize
from .request import ROLES, SCHEMA, driven_nets, finite, to_spec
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
        ttk.Label(analysis, text=FREQUENCY_HINT, style='Dim.TLabel', wraplength=330, justify='left').grid(
            row=3, column=0, columnspan=2, sticky='w', pady=(8, 0))
        self.loaded_analysis = None
        self.pending = Queue()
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

    def _analysis_fields(self):
        return dict(frequency=self.frequency, harmonics=self.harmonics, offsets=self.offsets)

    def load_request(self, path, *, keep_edits=False):
        request = json.loads(Path(path).read_text())
        if request.get('schema') != SCHEMA:
            raise ValueError('Expected ' + SCHEMA)
        edited = {}
        if keep_edits and self.loaded_analysis is not None:
            # A field the designer changed stays, unless the new request changes its default.
            edited = {name: variable.get() for name, variable in self._analysis_fields().items()
                      if variable.get() != self.loaded_analysis[name]}
        previous = self.loaded_analysis
        dut, target, analysis = (request[key] for key in ('dut', 'maestro', 'analysis'))
        self.identity.set('DUT  %s / %s  ·  %s + %s' %
                          (dut['lib'], dut['cell'], dut['view'], dut.get('symbol_view', 'symbol')))
        self.target_cell.set(target['cell'])
        self.mapping.set('Target library  ' + target['lib'] + '   ·   ' + request['cds_lib'])
        self.frequency.set(str(float(analysis['frequency_hz']) / 1e9))
        self.harmonics.set(str(analysis.get('harmonics', 15)))
        self.offsets.set(', '.join(map(str, analysis.get('offsets_hz', [10000]))))
        self.loaded_analysis = {name: variable.get() for name, variable in self._analysis_fields().items()}
        kept = []
        for name, value in edited.items():
            if previous[name] == self.loaded_analysis[name]:
                self._analysis_fields()[name].set(value)
                kept.append(name)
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
        nets = driven_nets(request)
        for category in ('supplies', 'controls'):
            for index, entry in enumerate(request.get(category, [])):
                if entry['positive'] not in nets:
                    # No DUT port for this source (e.g. no VDC pin): the TB has no source.
                    self._append('No DUT port %s: %s is not placed' % (entry['positive'], entry['name']))
                    continue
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
            if name not in names and name not in codes and any(
                    entry['value'] == name and entry['positive'] not in nets
                    for category in ('supplies', 'controls') for entry in request.get(category, [])):
                continue
            label = (names[name] if name in names else
                     codes[name].removeprefix('REG_') + ' code (Maestro global)' if name in codes else name)
            self.variables[name] = self._entry(self.operating, row, label, value)
        self.request = request
        self.status.set('idle')
        self._append('Opened ' + str(path))
        if kept:
            self._append('Kept edited HB / Noise settings: ' + ', '.join(kept))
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
        data['variables'].update({name: (int(var.get()) if name in codes else float(var.get()))
                                  for name, var in self.variables.items()})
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
            for move in result.get('history_backups', []):
                self._append('Earlier Maestro results kept in ' + move['to'])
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

    def receive(self, message):
        """Queue a request forwarded by a second launch (thread-safe)."""
        self.pending.put(message)

    def poll_inbox(self):
        if not self.busy:
            try:
                message = self.pending.get_nowait()
            except Empty:
                message = None
            if message is not None:
                self.root.deiconify()
                self.root.lift()
                self.root.focus_force()
                if message.get('request'):
                    try:
                        self.load_request(Path(message['request']), keep_edits=True)
                    except (ValueError, OSError, KeyError, TypeError) as error:
                        self._failure('Could not open ' + str(message['request']) + ': ' + str(error))
        self.root.after(200, self.poll_inbox)


FREQUENCY_HINT = ('The guess is for the default register codes (Maestro global variables). HB needs it near the '
                  'oscillation: after changing a code in Maestro, update the hb fundamental guess too.')


def inbox_path(display=None):
    """Per-user, per-display socket of the open editor window."""
    display = os.environ.get('DISPLAY', '') if display is None else display
    key = hashlib.sha256(display.encode()).hexdigest()[:12]
    return Path(tempfile.gettempdir()) / ('vco-tbgen-%d' % os.getuid()) / ('ui-' + key + '.sock')


def forward(path, message, timeout=5.0):
    """Hand a request to the running window. False when no window answers."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(timeout)
            client.connect(str(path))
            client.sendall(json.dumps(message).encode() + b'\n')
            return client.recv(16).startswith(b'ok')
    except OSError:
        return False


class Inbox:
    """Unix socket that lets a second launch reuse the open window."""

    def __init__(self, path, deliver):
        self.path = Path(path)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.parent.stat().st_uid != os.getuid():
            raise PermissionError('Socket folder is owned by another user: ' + str(self.path.parent))
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.server.bind(str(self.path))
        except OSError as error:
            if error.errno != errno.EADDRINUSE or forward(self.path, {}):
                self.server.close()
                raise
            self.path.unlink()  # stale socket of a closed window
            self.server.bind(str(self.path))
        self.server.listen(4)
        self.deliver = deliver
        Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            with connection:
                try:
                    connection.settimeout(5)
                    data = b''
                    while not data.endswith(b'\n') and len(data) < 65536:
                        chunk = connection.recv(4096)
                        if not chunk:
                            break
                        data += chunk
                    message = json.loads(data or b'{}')
                    if message:
                        self.deliver(message)
                    connection.sendall(b'ok\n')
                except (OSError, ValueError):
                    pass

    def close(self):
        try:
            self.server.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.server.close()
        try:
            self.path.unlink()
        except OSError:
            pass


def launch(request_path=None):
    single = os.environ.get('VCO_TBGEN_SINGLE_WINDOW', '1') != '0'
    path = inbox_path()
    message = {'request': str(Path(request_path).resolve())} if request_path else {'raise': True}
    if single and len(str(path)) < 100 and forward(path, message):
        print('Opened in the running VCO TB Generator window', file=sys.stderr)
        return 0
    root = tk.Tk()
    try:
        window = GeneratorWindow(root, request_path)
    except Exception:
        root.destroy()
        raise
    inbox = None
    if single and len(str(path)) < 100:
        try:
            inbox = Inbox(path, window.receive)
        except OSError as error:
            print('Single-window reuse is off: ' + str(error), file=sys.stderr)
    window.poll_inbox()
    try:
        root.mainloop()
    finally:
        if inbox is not None:
            inbox.close()
    return 0
