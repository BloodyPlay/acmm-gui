#! /usr/bin/env python3
"""acmm-gui: a graphical front-end for the acmm Assetto Corsa mod manager.

Requirements:
  pip install git+https://github.com/philippkosarev/acmm.git PySide6

Run:
  python acmm_gui.py
"""

# Imports
import os
import sys
import time
import shutil
import tempfile
import traceback

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

import acmm
from acmm import core
from libjam import Path as JamPath

APP_NAME = 'acmm'
APP_TITLE = 'acmm — Assetto Corsa Mod Manager'

Origin = acmm.AssetOrigin

# Item data roles
ROLE_KEY = Qt.UserRole + 1      # int: index into MainWindow._records
ROLE_SORT = Qt.UserRole + 2     # sort key
ROLE_ORIGIN = Qt.UserRole + 3   # Origin
ROLE_CATEGORY = Qt.UserRole + 4 # category id (str)

# Categories: (id, title, class)
CATEGORIES = [
  ('cars',     'Cars',        acmm.CarAsset),
  ('tracks',   'Tracks',      acmm.TrackAsset),
  ('weather',  'Weather',     acmm.WeatherAsset),
  ('python',   'Python apps', acmm.PythonAppAsset),
  ('lua',      'Lua apps',    acmm.LuaAppAsset),
  ('ppfilter', 'PP filters',  acmm.PPFilterAsset),
]
CLASS_TO_CATEGORY = {cls: cid for cid, _, cls in CATEGORIES}
CATEGORY_TITLE = {cid: title for cid, title, _ in CATEGORIES}

TYPE_TITLE = {
  acmm.CarAsset: 'Car',
  acmm.TrackAsset: 'Track',
  acmm.WeatherAsset: 'Weather',
  acmm.PythonAppAsset: 'Python app',
  acmm.LuaAppAsset: 'Lua app',
  acmm.PPFilterAsset: 'PP filter',
  acmm.CarSkin: 'Car skin',
  acmm.TrackLayout: 'Track layout',
  acmm.Extension.CSP: 'Extension (CSP)',
  acmm.Extension.Pure: 'Extension (Pure)',
  acmm.Extension.Sol: 'Extension (Sol)',
}

ORIGIN_TITLE = {Origin.MOD: 'Mod', Origin.KUNOS: 'Kunos', Origin.DLC: 'DLC'}

# Where each regular asset type is installed, relative to the AC folder
INSTALL_DIRS = {
  acmm.CarAsset: core.data.cars_dir,
  acmm.TrackAsset: core.data.tracks_dir,
  acmm.WeatherAsset: core.data.weather_dir,
  acmm.PythonAppAsset: core.data.python_apps_dir,
  acmm.LuaAppAsset: core.data.lua_apps_dir,
  acmm.PPFilterAsset: core.data.ppfilters_dir,
}


# ---------------------------------------------------------------------------
# Helpers around the acmm library
# ---------------------------------------------------------------------------

def _detect_origin_swap() -> bool:
  """The current acmm version passes the Kunos and DLC name sets to its
  origin helpers in the wrong order, so Kunos content is reported as DLC
  and vice versa. Detect that with a well-known Kunos car so the GUI
  shows the right thing, and keeps working once it is fixed upstream.
  """
  try:
    probe = acmm.CarAsset(os.path.join('probe', 'abarth500'))
    return probe.origin == Origin.DLC
  except Exception:
    return False


_ORIGIN_SWAPPED = _detect_origin_swap()


def origin_of(asset) -> Origin:
  try:
    origin = asset.origin
  except Exception:
    return Origin.MOD
  if _ORIGIN_SWAPPED:
    if origin == Origin.KUNOS:
      return Origin.DLC
    if origin == Origin.DLC:
      return Origin.KUNOS
  return origin


def fetch_category(cls, assetto_dir) -> list:
  """Fetches installed assets of one class, tolerating missing folders."""
  try:
    if cls is acmm.PPFilterAsset:
      # acmm's PPFilterAsset.fetch currently points at the Lua app fetcher
      return [cls(p) for p in core.fetch_ppfilters(assetto_dir)]
    return list(cls.fetch(assetto_dir))
  except (FileNotFoundError, NotADirectoryError):
    return []


def iter_children(asset) -> list:
  try:
    if isinstance(asset, acmm.CarAsset):
      return list(asset.iter_skins())
    if isinstance(asset, acmm.TrackAsset):
      return list(asset.iter_layouts())
  except (FileNotFoundError, NotADirectoryError):
    pass
  return []


def readable_size(n) -> str:
  if n is None:
    return ''
  value, units, _ = JamPath.to_readable_size(n)
  return f'{value} {units}'


def safe(fn, default=None):
  try:
    return fn()
  except Exception:
    return default


def first_existing(*paths):
  for p in paths:
    if p and os.path.isfile(p):
      return p
  return None


def install_destination(asset, assetto_dir) -> str | None:
  """Where an asset found in a download would be installed."""
  cls = type(asset)
  base = os.path.basename(asset.path)
  if cls in INSTALL_DIRS:
    return os.path.join(assetto_dir, INSTALL_DIRS[cls], base)
  if cls is acmm.CarSkin:
    car = os.path.basename(os.path.dirname(os.path.dirname(asset.path)))
    return os.path.join(assetto_dir, core.data.cars_dir, car, 'skins', base)
  if cls is acmm.TrackLayout:
    track = os.path.basename(os.path.dirname(asset.path))
    return os.path.join(assetto_dir, core.data.tracks_dir, track, base)
  return None


def asset_name(asset) -> str:
  return safe(lambda: asset.name, os.path.basename(asset.path))


def find_assetto_dir_safe():
  try:
    return acmm.find_assetto_dir()
  except Exception:
    return None


# ---------------------------------------------------------------------------
# 3D viewer integration
# ---------------------------------------------------------------------------

VIEWABLE = (acmm.CarAsset, acmm.CarSkin, acmm.TrackAsset, acmm.TrackLayout)


def _load_viewer(parent):
  try:
    import kn5_viewer
  except ImportError as exc:
    missing = getattr(exc, 'name', None) or str(exc)
    QtWidgets.QMessageBox.warning(
      parent, '3D viewer',
      'The 3D viewer needs a few extra packages '
      f'(missing: {missing}).\n\nInstall them with:\n'
      '  pip install numpy Pillow PyOpenGL\n\n'
      'and keep kn5_viewer.py next to acmm_gui.py.')
    return None
  return kn5_viewer


def open_3d_view(parent, asset=None, path=None):
  viewer = _load_viewer(parent)
  if viewer is None:
    return
  skin = layout = None
  if asset is not None:
    p = asset.path
    if isinstance(asset, acmm.CarSkin):
      skin = p
      p = os.path.dirname(os.path.dirname(p))
    elif isinstance(asset, acmm.TrackLayout):
      layout = os.path.basename(p)
      p = os.path.dirname(p)
    path = p
  try:
    viewer.open_path(path, skin=skin, layout=layout, parent=parent)
  except viewer.KN5Error as exc:
    QtWidgets.QMessageBox.warning(parent, '3D viewer', str(exc))


def configure_opengl():
  fmt = QtGui.QSurfaceFormat()
  fmt.setVersion(3, 3)
  fmt.setProfile(QtGui.QSurfaceFormat.CoreProfile)
  fmt.setDepthBufferSize(24)
  fmt.setSamples(4)
  QtGui.QSurfaceFormat.setDefaultFormat(fmt)


# ---------------------------------------------------------------------------
# Background work
# ---------------------------------------------------------------------------

class WorkerSignals(QtCore.QObject):
  progress = QtCore.Signal(int, int, str)  # done, total, message
  partial = QtCore.Signal(object)
  result = QtCore.Signal(object)
  error = QtCore.Signal(str)
  finished = QtCore.Signal()


class Worker(QtCore.QRunnable):
  """Runs `fn(worker, *args)` in the thread pool.

  `fn` may call `worker.report(done, total, msg)`, `worker.emit_partial(x)`
  and check `worker.cancelled`.
  """

  def __init__(self, fn, *args):
    super().__init__()
    self.fn = fn
    self.args = args
    self.signals = WorkerSignals()
    self.cancelled = False

  def report(self, done, total, message=''):
    self.signals.progress.emit(int(done), int(total), message)

  def emit_partial(self, obj):
    self.signals.partial.emit(obj)

  def run(self):
    try:
      out = self.fn(self, *self.args)
    except Exception as exc:
      tb = traceback.format_exc()
      self.signals.error.emit(f'{exc}\n\n{tb}')
    else:
      self.signals.result.emit(out)
    finally:
      self.signals.finished.emit()


class ProgressDialog(QtWidgets.QProgressDialog):
  def __init__(self, parent, title, cancellable=False):
    super().__init__(parent)
    self.setWindowTitle(title)
    self.setLabelText(title)
    self.setMinimumWidth(460)
    self.setMinimumDuration(0)
    self.setWindowModality(Qt.WindowModal)
    self.setAutoClose(False)
    self.setAutoReset(False)
    self.setRange(0, 0)
    if not cancellable:
      self.setCancelButton(None)

  def on_progress(self, done, total, message):
    if total > 0:
      self.setRange(0, total)
      self.setValue(min(done, total))
    else:
      self.setRange(0, 0)
    if message:
      self.setLabelText(message)


def run_with_progress(parent, title, fn, *args, on_result=None,
                      cancellable=False):
  """Runs `fn` in the background behind a modal progress dialog."""
  dialog = ProgressDialog(parent, title, cancellable)
  worker = Worker(fn, *args)
  worker.signals.progress.connect(dialog.on_progress)
  dialog.canceled.connect(lambda: setattr(worker, 'cancelled', True))

  def done(res):
    dialog.close()
    if on_result:
      on_result(res)

  def failed(msg):
    dialog.close()
    show_error(parent, title, msg)

  worker.signals.result.connect(done)
  worker.signals.error.connect(failed)
  # Keep a reference until done
  parent._workers = getattr(parent, '_workers', set())
  parent._workers.add(worker)
  worker.signals.finished.connect(lambda: parent._workers.discard(worker))
  dialog.show()
  QtCore.QThreadPool.globalInstance().start(worker)
  return worker


def show_error(parent, title, text):
  summary, _, details = text.partition('\n\n')
  box = QtWidgets.QMessageBox(parent)
  box.setIcon(QtWidgets.QMessageBox.Critical)
  box.setWindowTitle(title)
  box.setText(summary or 'Something went wrong.')
  if details:
    box.setDetailedText(details)
  box.exec()


# ---------------------------------------------------------------------------
# Details panel
# ---------------------------------------------------------------------------

class ImageLabel(QtWidgets.QLabel):
  """A label that scales its pixmap to the available width."""

  def __init__(self):
    super().__init__()
    self._pix = None
    self.setAlignment(Qt.AlignCenter)
    self.setMinimumHeight(60)
    self.setSizePolicy(
      QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred,
    )

  def set_image(self, path):
    self._pix = QtGui.QPixmap(path) if path else None
    if self._pix is not None and self._pix.isNull():
      self._pix = None
    self.setVisible(self._pix is not None)
    self._rescale()

  def resizeEvent(self, e):
    super().resizeEvent(e)
    self._rescale()

  def _rescale(self):
    if self._pix is None:
      self.clear()
      return
    w = max(50, self.width())
    scaled = self._pix.scaledToWidth(w, Qt.SmoothTransformation)
    if scaled.height() > 320:
      scaled = self._pix.scaledToHeight(320, Qt.SmoothTransformation)
    self.setPixmap(scaled)
    self.setFixedHeight(scaled.height())


def _fmt_specs(specs: dict) -> list:
  labels = [
    ('bhp', 'Power'), ('torque', 'Torque'), ('weight', 'Weight'),
    ('topspeed', 'Top speed'), ('acceleration', '0–100'),
    ('pwratio', 'Power/weight'),
  ]
  out = []
  for key, label in labels:
    v = specs.get(key)
    if v not in (None, '', '--'):
      out.append((label, str(v)))
  return out


def describe(asset) -> tuple[str | None, str, list, str]:
  """Returns (image_path, title, [(label, value)], description)."""
  cls = type(asset)
  rows = []
  desc = ''
  title = asset_name(asset)
  image = None

  if cls is acmm.CarAsset:
    info = safe(asset.parse_ui_file, {}) or {}
    title = info.get('name') or title
    for key, label in [('brand', 'Brand'), ('class', 'Class'),
                       ('country', 'Country'), ('year', 'Year'),
                       ('author', 'Author'), ('version', 'Version')]:
      if info.get(key) not in (None, ''):
        rows.append((label, str(info[key])))
    rows += _fmt_specs(info.get('specs') or {})
    tags = info.get('tags')
    if tags:
      rows.append(('Tags', ', '.join(map(str, tags))))
    desc = info.get('description') or ''
    skins = sorted(iter_children(asset), key=lambda s: s.path.lower())
    previews = [safe(lambda s=s: s.preview_file) for s in skins]
    image = first_existing(*previews)
    rows.append(('Skins', str(len(skins))))

  elif cls is acmm.CarSkin:
    info = safe(asset.parse_ui_file, {}) or {}
    title = info.get('skinname') or os.path.basename(asset.path)
    for key, label in [('drivername', 'Driver'), ('team', 'Team'),
                       ('number', 'Number'), ('country', 'Country')]:
      if info.get(key) not in (None, ''):
        rows.append((label, str(info[key])))
    image = first_existing(safe(lambda: asset.preview_file))

  elif cls is acmm.TrackAsset:
    info = safe(asset.parse_ui_file, {}) or {}
    layouts = iter_children(asset)
    if not info and layouts:
      info = safe(layouts[0].parse_ui_file, {}) or {}
    title = info.get('name') or title
    for key, label in [('city', 'City'), ('country', 'Country'),
                       ('length', 'Length'), ('width', 'Width'),
                       ('pitboxes', 'Pit boxes'), ('run', 'Direction'),
                       ('author', 'Author'), ('version', 'Version')]:
      if info.get(key) not in (None, ''):
        rows.append((label, str(info[key])))
    desc = info.get('description') or ''
    image = first_existing(
      safe(lambda: asset.preview_file),
      *[_layout_preview(l) for l in layouts],
    )
    if layouts:
      rows.append(('Layouts', str(len(layouts))))

  elif cls is acmm.TrackLayout:
    info = safe(asset.parse_ui_file, {}) or {}
    title = info.get('name') or os.path.basename(asset.path)
    for key, label in [('length', 'Length'), ('pitboxes', 'Pit boxes'),
                       ('run', 'Direction')]:
      if info.get(key) not in (None, ''):
        rows.append((label, str(info[key])))
    desc = info.get('description') or ''
    image = _layout_preview(asset)

  elif cls is acmm.WeatherAsset:
    ini = safe(asset.parse_ini_file, {}) or {}
    launcher = ini.get('LAUNCHER') or ini.get('launcher') or {}
    title = launcher.get('name') or title
    image = first_existing(safe(lambda: asset.preview_file))

  elif cls is acmm.LuaAppAsset:
    man = safe(asset.parse_manifest_file, {}) or {}
    about = man.get('ABOUT') or {}
    title = about.get('name') or title
    for key, label in [('author', 'Author'), ('version', 'Version')]:
      if about.get(key):
        rows.append((label, about[key]))
    desc = about.get('description') or ''
    image = first_existing(safe(lambda: asset.logo_file))

  elif cls is acmm.PythonAppAsset:
    info = safe(asset.parse_ui_file, {}) or {}
    title = info.get('name') or title
    for key, label in [('author', 'Author'), ('version', 'Version')]:
      if info.get(key):
        rows.append((label, str(info[key])))
    desc = info.get('description') or ''

  elif cls is acmm.PPFilterAsset:
    ini = safe(asset.parse, {}) or {}
    about = ini.get('ABOUT') or {}
    for key, label in [('author', 'Author'), ('version', 'Version')]:
      if about.get(key):
        rows.append((label, about[key]))
    desc = about.get('description') or ''

  return image, str(title), rows, str(desc)


def _layout_preview(layout):
  ui_dir = safe(lambda: layout.ui_dir)
  if not ui_dir:
    return None
  return first_existing(
    os.path.join(ui_dir, 'preview.png'),
    os.path.join(ui_dir, 'preview.jpg'),
  )


class DetailsPanel(QtWidgets.QScrollArea):
  view_3d = QtCore.Signal()

  def __init__(self):
    super().__init__()
    self.setWidgetResizable(True)
    self.setMinimumWidth(280)
    inner = QtWidgets.QWidget()
    lay = QtWidgets.QVBoxLayout(inner)
    lay.setContentsMargins(12, 12, 12, 12)
    lay.setSpacing(10)
    self.image = ImageLabel()
    self.title = QtWidgets.QLabel()
    f = self.title.font()
    f.setPointSizeF(f.pointSizeF() * 1.35)
    f.setBold(True)
    self.title.setFont(f)
    self.title.setWordWrap(True)
    self.title.setTextInteractionFlags(Qt.TextSelectableByMouse)
    self.subtitle = QtWidgets.QLabel()
    self.subtitle.setStyleSheet('color: palette(mid);')
    self.form = QtWidgets.QFormLayout()
    self.form.setLabelAlignment(Qt.AlignRight)
    self.desc = QtWidgets.QLabel()
    self.desc.setWordWrap(True)
    self.desc.setTextInteractionFlags(Qt.TextSelectableByMouse)
    self.path = QtWidgets.QLabel()
    self.path.setWordWrap(True)
    self.path.setTextInteractionFlags(Qt.TextSelectableByMouse)
    self.path.setStyleSheet('color: palette(mid); font-size: small;')
    self.btn_3d = QtWidgets.QPushButton('Open 3D model')
    self.btn_3d.clicked.connect(self.view_3d.emit)
    self.btn_3d.hide()
    lay.addWidget(self.image)
    lay.addWidget(self.btn_3d)
    lay.addWidget(self.title)
    lay.addWidget(self.subtitle)
    lay.addLayout(self.form)
    lay.addWidget(self.desc)
    lay.addWidget(self.path)
    lay.addStretch(1)
    self.setWidget(inner)
    self.show_empty()

  def show_empty(self, text='Select an item to see its details.'):
    self.image.set_image(None)
    self.btn_3d.hide()
    self.title.setText('')
    self.subtitle.setText(text)
    self._clear_form()
    self.desc.setText('')
    self.path.setText('')

  def _clear_form(self):
    while self.form.rowCount():
      self.form.removeRow(0)

  def show_asset(self, asset, origin, size):
    image, title, rows, desc = describe(asset)
    self.image.set_image(image)
    self.btn_3d.setVisible(isinstance(asset, VIEWABLE))
    self.title.setText(title)
    bits = [TYPE_TITLE.get(type(asset), type(asset).__name__),
            ORIGIN_TITLE.get(origin, '')]
    if size is not None:
      bits.append(readable_size(size))
    self.subtitle.setText(' · '.join(b for b in bits if b))
    self._clear_form()
    for label, value in rows:
      v = QtWidgets.QLabel(value)
      v.setWordWrap(True)
      v.setTextInteractionFlags(Qt.TextSelectableByMouse)
      self.form.addRow(f'<b>{label}</b>', v)
    self.desc.setText(desc.strip())
    self.desc.setVisible(bool(desc.strip()))
    self.path.setText(asset.path)


# ---------------------------------------------------------------------------
# Filtering
# ---------------------------------------------------------------------------

class AssetFilterProxy(QtCore.QSortFilterProxyModel):
  def __init__(self):
    super().__init__()
    self.origins = {Origin.MOD}
    self.category = None  # None = all
    self.text = ''
    self.setRecursiveFilteringEnabled(True)
    self.setSortRole(ROLE_SORT)
    self.setSortCaseSensitivity(Qt.CaseInsensitive)

  def set_filters(self, origins=None, category=..., text=None):
    if origins is not None:
      self.origins = set(origins)
    if category is not ...:
      self.category = category
    if text is not None:
      self.text = text.strip().lower()
    self.invalidateFilter()

  def filterAcceptsRow(self, row, parent):
    model = self.sourceModel()
    idx = model.index(row, 0, parent)
    if self.category and idx.data(ROLE_CATEGORY) != self.category:
      return False
    if idx.data(ROLE_ORIGIN) not in self.origins:
      return False
    if self.text:
      name = (idx.data(Qt.DisplayRole) or '').lower()
      parent_name = (parent.data(Qt.DisplayRole) or '').lower() \
        if parent.isValid() else ''
      if self.text not in name and self.text not in parent_name:
        return False
    return True


# ---------------------------------------------------------------------------
# Install dialog
# ---------------------------------------------------------------------------

def _scan_sources(worker, paths, temp_dir):
  """Unpacks archives and finds installable assets."""
  folders = []
  archives = [p for p in paths if os.path.isfile(p)]
  for p in paths:
    if os.path.isdir(p):
      folders.append(p)
  problems = []
  for i, src in enumerate(archives, 1):
    name = os.path.basename(src)
    jp = JamPath(src)
    if not jp.can_unpack():
      problems.append(f'{name}: unsupported file type')
      continue
    dst = JamPath(temp_dir) / f'{i}_{name}'
    msg = f'[{i}/{len(archives)}] Extracting {name}'

    def cb(done, total, msg=msg):
      worker.report(done, total, msg)
    try:
      jp.unpack_with_progress(dst, cb)
    except Exception as exc:
      problems.append(f'{name}: {exc}')
      continue
    folders.append(str(dst))
  worker.report(0, 0, 'Searching for mods…')
  found = []
  for folder in folders:
    found += acmm.find_assets(folder)
  return found, problems


def _install_assets(worker, assets, assetto_dir):
  done = []
  total = len(assets)
  for i, asset in enumerate(assets):
    if worker.cancelled:
      break
    worker.report(i, total, f'[{i + 1}/{total}] Installing {asset_name(asset)}')
    asset.install(assetto_dir)
    done.append(asset)
  worker.report(total, total, 'Done')
  return done


class InstallDialog(QtWidgets.QDialog):
  installed = QtCore.Signal(int)

  def __init__(self, parent, assetto_dir, paths=None):
    super().__init__(parent)
    self.setWindowTitle('Install mods')
    self.resize(760, 520)
    self.setAcceptDrops(True)
    self.assetto_dir = assetto_dir
    self._temp = tempfile.TemporaryDirectory(prefix='acmm-gui-')
    self._sources = []
    self._found = []

    lay = QtWidgets.QVBoxLayout(self)
    hint = QtWidgets.QLabel(
      'Add archives (.zip, .7z, .rar) or unpacked folders. You can also '
      'drag and drop them here. acmm finds cars, skins, tracks, layouts, '
      'weather, apps, PP filters and CSP/Pure/Sol inside.'
    )
    hint.setWordWrap(True)
    lay.addWidget(hint)

    btns = QtWidgets.QHBoxLayout()
    add_files = QtWidgets.QPushButton('Add archives…')
    add_dir = QtWidgets.QPushButton('Add folder…')
    add_files.clicked.connect(self._pick_files)
    add_dir.clicked.connect(self._pick_dir)
    btns.addWidget(add_files)
    btns.addWidget(add_dir)
    btns.addStretch(1)
    self.sources_label = QtWidgets.QLabel('No sources yet.')
    self.sources_label.setStyleSheet('color: palette(mid);')
    btns.addWidget(self.sources_label)
    lay.addLayout(btns)

    self.tree = QtWidgets.QTreeWidget()
    self.tree.setHeaderLabels(['Name', 'Type', 'Note'])
    self.tree.setRootIsDecorated(False)
    self.tree.setAlternatingRowColors(True)
    self.tree.header().setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
    self.tree.itemChanged.connect(self._update_buttons)
    lay.addWidget(self.tree, 1)

    self.problems = QtWidgets.QLabel()
    self.problems.setWordWrap(True)
    self.problems.setStyleSheet('color: #c0392b;')
    self.problems.hide()
    lay.addWidget(self.problems)

    bottom = QtWidgets.QHBoxLayout()
    sel_all = QtWidgets.QPushButton('Select all')
    sel_none = QtWidgets.QPushButton('Select none')
    sel_all.clicked.connect(lambda: self._check_all(True))
    sel_none.clicked.connect(lambda: self._check_all(False))
    bottom.addWidget(sel_all)
    bottom.addWidget(sel_none)
    bottom.addStretch(1)
    self.install_btn = QtWidgets.QPushButton('Install')
    self.install_btn.setDefault(True)
    self.install_btn.clicked.connect(self._install)
    close = QtWidgets.QPushButton('Close')
    close.clicked.connect(self.reject)
    bottom.addWidget(self.install_btn)
    bottom.addWidget(close)
    lay.addLayout(bottom)
    self._update_buttons()

    if paths:
      QtCore.QTimer.singleShot(0, lambda: self.add_sources(paths))

  # Drag and drop
  def dragEnterEvent(self, e):
    if e.mimeData().hasUrls():
      e.acceptProposedAction()

  def dropEvent(self, e):
    paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
    if paths:
      self.add_sources(paths)

  def _pick_files(self):
    files, _ = QtWidgets.QFileDialog.getOpenFileNames(
      self, 'Select mod archives', '',
      'Archives (*.zip *.7z *.rar);;All files (*)',
    )
    if files:
      self.add_sources(files)

  def _pick_dir(self):
    d = QtWidgets.QFileDialog.getExistingDirectory(self, 'Select mod folder')
    if d:
      self.add_sources([d])

  def add_sources(self, paths):
    paths = [p for p in paths if p not in self._sources]
    if not paths:
      return
    self._sources += paths
    n = len(self._sources)
    self.sources_label.setText(f'{n} source{"s" if n != 1 else ""} added')
    sub = tempfile.mkdtemp(dir=self._temp.name)
    run_with_progress(
      self, 'Looking for mods…', _scan_sources, paths, sub,
      on_result=self._on_scanned,
    )

  def _on_scanned(self, res):
    found, problems = res
    known = {a.path for a in self._found}
    self.tree.blockSignals(True)
    for asset in found:
      if asset.path in known:
        continue
      self._found.append(asset)
      dest = install_destination(asset, self.assetto_dir)
      note = ''
      if dest and os.path.exists(dest):
        note = 'Replaces installed version'
      elif type(asset) in acmm.Extension:
        note = 'Overwrites files in the game folder'
      item = QtWidgets.QTreeWidgetItem([
        asset_name(asset),
        TYPE_TITLE.get(type(asset), type(asset).__name__),
        note,
      ])
      item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
      item.setCheckState(0, Qt.Checked)
      item.setData(0, Qt.UserRole, len(self._found) - 1)
      item.setToolTip(0, asset.path)
      self.tree.addTopLevelItem(item)
    self.tree.blockSignals(False)
    for col in (1, 2):
      self.tree.resizeColumnToContents(col)
    msgs = list(problems)
    if not found and not self._found:
      msgs.append('No mods were found in the selected sources.')
    self.problems.setText('\n'.join(msgs))
    self.problems.setVisible(bool(msgs))
    self._update_buttons()

  def _checked_assets(self):
    out = []
    for i in range(self.tree.topLevelItemCount()):
      item = self.tree.topLevelItem(i)
      if item.checkState(0) == Qt.Checked:
        out.append(self._found[item.data(0, Qt.UserRole)])
    return out

  def _check_all(self, on):
    for i in range(self.tree.topLevelItemCount()):
      self.tree.topLevelItem(i).setCheckState(
        0, Qt.Checked if on else Qt.Unchecked,
      )

  def _update_buttons(self, *_):
    n = len(self._checked_assets())
    self.install_btn.setEnabled(n > 0)
    self.install_btn.setText(f'Install {n}' if n else 'Install')

  def _install(self):
    assets = self._checked_assets()
    if not assets:
      return
    run_with_progress(
      self, 'Installing…', _install_assets, assets, self.assetto_dir,
      on_result=self._on_installed, cancellable=True,
    )

  def _on_installed(self, done):
    self.installed.emit(len(done))
    QtWidgets.QMessageBox.information(
      self, 'Install mods',
      f'Installed {len(done)} item{"s" if len(done) != 1 else ""}.',
    )
    self.accept()

  def done(self, r):
    super().done(r)
    try:
      self._temp.cleanup()
    except Exception:
      pass


# ---------------------------------------------------------------------------
# Extensions page (CSP, Pure, Sol)
# ---------------------------------------------------------------------------

def _download(worker, url, dst, label):
  import requests
  with requests.get(url, stream=True, timeout=60) as r:
    r.raise_for_status()
    total = int(r.headers.get('content-length') or 0)
    got = 0
    with open(dst, 'wb') as fp:
      for chunk in r.iter_content(1 << 16):
        if worker.cancelled:
          raise RuntimeError('Cancelled.')
        fp.write(chunk)
        got += len(chunk)
        worker.report(got, total, f'{label} ({readable_size(got)})')


def _install_csp_version(worker, version, link, assetto_dir):
  name = f'csp_v{version}'
  with tempfile.TemporaryDirectory(prefix='acmm-gui-') as tmp:
    archive = JamPath(tmp) / f'{name}.zip'
    _download(worker, link, archive, f'Downloading {name}')
    dst = JamPath(tmp) / name
    archive.unpack_with_progress(
      dst, lambda d, t: worker.report(d, t, f'Extracting {name}'),
    )
    worker.report(0, 0, f'Installing {name}')
    acmm.Extension.CSP(dst).install(assetto_dir)
  return name


def _ext_info(ext_cls, ext) -> list:
  rows = []
  if ext_cls is acmm.Extension.CSP:
    m = safe(ext.parse_manifest_file, {}) or {}
    v = m.get('VERSION') or {}
    i = m.get('ℹ') or {}
    rows = [('Version', v.get('shaders_patch')),
            ('Build', v.get('shaders_patch_build')),
            ('Link', i.get('url'))]
  else:
    m = safe(ext.parse_manifest_file, {}) or {}
    about = m.get('ABOUT') or {}
    rows = [(k.title(), v) for k, v in about.items()]
  return [(k, str(v)) for k, v in rows if v]


class ExtensionCard(QtWidgets.QFrame):
  def __init__(self, window, ext_cls, title, blurb):
    super().__init__()
    self.mw = window
    self.ext_cls = ext_cls
    self.setFrameShape(QtWidgets.QFrame.StyledPanel)
    lay = QtWidgets.QVBoxLayout(self)
    head = QtWidgets.QHBoxLayout()
    t = QtWidgets.QLabel(f'<b style="font-size: large">{title}</b>')
    self.status = QtWidgets.QLabel()
    head.addWidget(t)
    head.addStretch(1)
    head.addWidget(self.status)
    lay.addLayout(head)
    b = QtWidgets.QLabel(blurb)
    b.setWordWrap(True)
    b.setStyleSheet('color: palette(mid);')
    lay.addWidget(b)
    self.form = QtWidgets.QFormLayout()
    lay.addLayout(self.form)
    row = QtWidgets.QHBoxLayout()
    row.addStretch(1)
    self.install_btn = QtWidgets.QPushButton()
    self.remove_btn = QtWidgets.QPushButton('Remove')
    row.addWidget(self.install_btn)
    row.addWidget(self.remove_btn)
    lay.addLayout(row)
    self.remove_btn.clicked.connect(self._remove)
    if ext_cls is acmm.Extension.CSP:
      self.install_btn.setText('Install / update…')
      self.install_btn.clicked.connect(self._install_csp)
    else:
      self.install_btn.setText('Install from archive…')
      self.install_btn.clicked.connect(self.mw.open_install_dialog)

  def refresh(self):
    while self.form.rowCount():
      self.form.removeRow(0)
    adir = self.mw.assetto_dir
    installed = bool(adir) and safe(lambda: self.ext_cls.is_valid(adir), False)
    self.remove_btn.setEnabled(installed)
    if not installed:
      self.status.setText('Not installed')
      return
    ext = self.ext_cls(adir)
    self.status.setText('✔ Installed')
    for k, v in _ext_info(self.ext_cls, ext):
      lbl = QtWidgets.QLabel(v)
      lbl.setTextInteractionFlags(Qt.TextBrowserInteraction)
      lbl.setOpenExternalLinks(True)
      if v.startswith('http'):
        lbl.setText(f'<a href="{v}">{v}</a>')
      self.form.addRow(f'<b>{k}</b>', lbl)
    size_lbl = QtWidgets.QLabel('calculating…')
    self.form.addRow('<b>Size</b>', size_lbl)
    w = Worker(lambda _w: ext.size())
    w.signals.result.connect(lambda n: size_lbl.setText(readable_size(n)))
    w.signals.error.connect(lambda _m: size_lbl.setText('?'))
    self._size_worker = w
    QtCore.QThreadPool.globalInstance().start(w)

  def _remove(self):
    adir = self.mw.assetto_dir
    ext = self.ext_cls(adir)
    name = asset_name(ext)
    ok = QtWidgets.QMessageBox.question(
      self, 'Remove extension',
      f'Remove {name} from\n{adir}?\n\nIts files will be deleted.',
    )
    if ok != QtWidgets.QMessageBox.Yes:
      return

    def job(worker):
      worker.report(0, 0, f'Removing {name}…')
      ext.remove()
    run_with_progress(
      self.mw, f'Removing {name}', job,
      on_result=lambda _r: self.mw.refresh(),
    )

  def _install_csp(self):
    def fetch(worker):
      worker.report(0, 0, 'Fetching available CSP versions from acstuff.club…'
                    '\nThis can take a minute.')
      return acmm.fetch_csp_versions()
    run_with_progress(
      self.mw, 'CSP versions', fetch, on_result=self._choose_csp,
    )

  def _choose_csp(self, versions):
    if not versions:
      QtWidgets.QMessageBox.warning(self, 'CSP', 'No CSP versions found.')
      return
    names = list(versions.keys())[::-1]
    choice, ok = QtWidgets.QInputDialog.getItem(
      self, 'Install CSP', 'Version to install:', names, 0, False,
    )
    if not ok:
      return
    link = versions[choice]['download-link']
    run_with_progress(
      self.mw, f'Installing CSP {choice}', _install_csp_version,
      choice, link, self.mw.assetto_dir,
      on_result=lambda n: (self.mw.refresh(),
                           self.mw.statusBar().showMessage(
                             f'Installed {n}', 8000)),
      cancellable=True,
    )


class ExtensionsPage(QtWidgets.QScrollArea):
  def __init__(self, window):
    super().__init__()
    self.setWidgetResizable(True)
    inner = QtWidgets.QWidget()
    lay = QtWidgets.QVBoxLayout(inner)
    lay.setContentsMargins(16, 16, 16, 16)
    lay.setSpacing(12)
    self.cards = [
      ExtensionCard(window, acmm.Extension.CSP, 'Custom Shaders Patch',
                    'Graphics and physics extension for Assetto Corsa. '
                    'Versions are downloaded from acstuff.club.'),
      ExtensionCard(window, acmm.Extension.Pure, 'Pure',
                    'Weather and lighting mod (needs CSP).'),
      ExtensionCard(window, acmm.Extension.Sol, 'Sol',
                    'Weather and sky mod (needs CSP).'),
    ]
    for c in self.cards:
      lay.addWidget(c)
    lay.addStretch(1)
    self.setWidget(inner)

  def refresh(self):
    for c in self.cards:
      c.refresh()


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------

def _scan(worker, assetto_dir):
  records = []  # (asset, category, origin, parent_index or None)
  total = len(CATEGORIES)
  for i, (cid, title, cls) in enumerate(CATEGORIES):
    worker.report(i, total, f'Reading {title.lower()}…')
    for asset in fetch_category(cls, assetto_dir):
      parent_origin = origin_of(asset)
      records.append((asset, cid, parent_origin, None))
      pidx = len(records) - 1
      for child in iter_children(asset):
        records.append((child, cid, origin_of(child), pidx))
  return records


def _compute_sizes(worker, items):
  """items: list of (key, asset). Emits partial dicts {key: size}."""
  batch = {}
  last = time.monotonic()
  for key, asset in items:
    if worker.cancelled:
      return
    try:
      batch[key] = asset.size()
    except Exception:
      batch[key] = None
    now = time.monotonic()
    if now - last > 0.15:
      worker.emit_partial(batch)
      batch = {}
      last = now
  if batch:
    worker.emit_partial(batch)


class MainWindow(QtWidgets.QMainWindow):
  def __init__(self):
    super().__init__()
    self.setWindowTitle(APP_TITLE)
    self.resize(1280, 780)
    self.setAcceptDrops(True)
    self.settings = QtCore.QSettings(APP_NAME, 'acmm-gui')
    self.assetto_dir = None
    self._records = []
    self._sizes = {}
    self._items = {}  # key -> (name_item, size_item)
    self._size_worker = None

    self._build_actions()
    self._build_ui()
    self._restore_geometry()
    QtCore.QTimer.singleShot(0, self._init_assetto_dir)

  # UI construction
  def _build_actions(self):
    style = self.style()
    SP = QtWidgets.QStyle.StandardPixmap
    self.act_install = QtGui.QAction(
      style.standardIcon(SP.SP_DialogOpenButton), 'Install mods…', self)
    self.act_install.setShortcut(QtGui.QKeySequence.Open)
    self.act_install.triggered.connect(self.open_install_dialog)
    self.act_remove = QtGui.QAction(
      style.standardIcon(SP.SP_TrashIcon), 'Remove', self)
    self.act_remove.setShortcut(QtGui.QKeySequence.Delete)
    self.act_remove.triggered.connect(self.remove_selected)
    self.act_open = QtGui.QAction(
      style.standardIcon(SP.SP_DirOpenIcon), 'Show in folder', self)
    self.act_open.triggered.connect(self.open_selected_folder)
    self.act_refresh = QtGui.QAction(
      style.standardIcon(SP.SP_BrowserReload), 'Refresh', self)
    self.act_refresh.setShortcut(QtGui.QKeySequence.Refresh)
    self.act_refresh.triggered.connect(self.refresh)
    self.act_game_dir = QtGui.QAction(
      style.standardIcon(SP.SP_DriveHDIcon), 'Game folder…', self)
    self.act_game_dir.triggered.connect(self.choose_assetto_dir)
    self.act_3d = QtGui.QAction(
      style.standardIcon(SP.SP_DesktopIcon), '3D view', self)
    self.act_3d.setShortcut('Ctrl+3')
    self.act_3d.triggered.connect(self.view_selected_3d)
    self.act_open_kn5 = QtGui.QAction(
      style.standardIcon(SP.SP_FileIcon), 'Open KN5…', self)
    self.act_open_kn5.triggered.connect(self.open_kn5_file)
    self.act_open_game = QtGui.QAction('Open game folder', self)
    self.act_open_game.triggered.connect(
      lambda: self._open_path(self.assetto_dir))

    tb = self.addToolBar('Main')
    tb.setMovable(False)
    tb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
    for a in (self.act_install, self.act_remove, self.act_open, None,
              self.act_3d, self.act_open_kn5, None,
              self.act_refresh, self.act_game_dir):
      if a is None:
        tb.addSeparator()
      else:
        tb.addAction(a)

  def _build_ui(self):
    # Sidebar
    self.sidebar = QtWidgets.QListWidget()
    self.sidebar.setFixedWidth(180)
    self.sidebar.setSpacing(1)
    entries = [('__all__', 'All content')]
    entries += [(cid, title) for cid, title, _ in CATEGORIES]
    entries += [('__ext__', 'Extensions')]
    for cid, title in entries:
      it = QtWidgets.QListWidgetItem(title)
      it.setData(Qt.UserRole, cid)
      self.sidebar.addItem(it)
    self.sidebar.currentItemChanged.connect(self._on_category)

    # Filter bar
    self.search = QtWidgets.QLineEdit()
    self.search.setPlaceholderText('Search by name…')
    self.search.setClearButtonEnabled(True)
    self.search.textChanged.connect(self._apply_filters)
    self.cb_mod = QtWidgets.QCheckBox('Mods')
    self.cb_kunos = QtWidgets.QCheckBox('Kunos')
    self.cb_dlc = QtWidgets.QCheckBox('DLC')
    self.cb_mod.setChecked(True)
    for cb in (self.cb_mod, self.cb_kunos, self.cb_dlc):
      cb.toggled.connect(self._apply_filters)
    fbar = QtWidgets.QHBoxLayout()
    fbar.addWidget(self.search, 1)
    fbar.addSpacing(12)
    fbar.addWidget(QtWidgets.QLabel('Show:'))
    fbar.addWidget(self.cb_mod)
    fbar.addWidget(self.cb_kunos)
    fbar.addWidget(self.cb_dlc)

    # Tree
    self.model = QtGui.QStandardItemModel(0, 4)
    self.model.setHorizontalHeaderLabels(['Name', 'Type', 'Origin', 'Size'])
    self.proxy = AssetFilterProxy()
    self.proxy.setSourceModel(self.model)
    self.view = QtWidgets.QTreeView()
    self.view.setModel(self.proxy)
    self.view.setSortingEnabled(True)
    self.view.sortByColumn(0, Qt.AscendingOrder)
    self.view.setAlternatingRowColors(True)
    self.view.setUniformRowHeights(True)
    self.view.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
    self.view.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
    self.view.setContextMenuPolicy(Qt.CustomContextMenu)
    self.view.customContextMenuRequested.connect(self._context_menu)
    self.view.doubleClicked.connect(lambda _i: self.open_selected_folder())
    hdr = self.view.header()
    hdr.setStretchLastSection(False)
    hdr.setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
    for c, w in ((1, 110), (2, 70), (3, 90)):
      hdr.setSectionResizeMode(c, QtWidgets.QHeaderView.Interactive)
      hdr.resizeSection(c, w)
    self.view.selectionModel().selectionChanged.connect(
      self._on_selection)

    self.empty_hint = QtWidgets.QLabel()
    self.empty_hint.setAlignment(Qt.AlignCenter)
    self.empty_hint.setWordWrap(True)
    self.empty_hint.setStyleSheet('color: palette(mid); padding: 40px;')

    list_page = QtWidgets.QWidget()
    lp = QtWidgets.QVBoxLayout(list_page)
    lp.setContentsMargins(0, 0, 0, 0)
    lp.addLayout(fbar)
    self.list_stack = QtWidgets.QStackedWidget()
    self.list_stack.addWidget(self.view)
    self.list_stack.addWidget(self.empty_hint)
    lp.addWidget(self.list_stack, 1)

    self.details = DetailsPanel()
    self.details.view_3d.connect(self.view_selected_3d)

    content_split = QtWidgets.QSplitter()
    content_split.addWidget(list_page)
    content_split.addWidget(self.details)
    content_split.setStretchFactor(0, 3)
    content_split.setStretchFactor(1, 2)
    content_split.setSizes([700, 380])
    self.content_split = content_split

    self.ext_page = ExtensionsPage(self)
    self.pages = QtWidgets.QStackedWidget()
    self.pages.addWidget(content_split)
    self.pages.addWidget(self.ext_page)

    central = QtWidgets.QWidget()
    h = QtWidgets.QHBoxLayout(central)
    h.setContentsMargins(8, 8, 8, 8)
    h.addWidget(self.sidebar)
    h.addWidget(self.pages, 1)
    self.setCentralWidget(central)

    self.summary = QtWidgets.QLabel()
    self.statusBar().addPermanentWidget(self.summary)
    self.dir_label = QtWidgets.QLabel()
    self.dir_label.setStyleSheet('color: palette(mid);')
    self.statusBar().addWidget(self.dir_label)

    self.sidebar.setCurrentRow(1)  # Cars
    self._update_actions()

  def _restore_geometry(self):
    g = self.settings.value('geometry')
    if g is not None:
      self.restoreGeometry(g)

  def closeEvent(self, e):
    self.settings.setValue('geometry', self.saveGeometry())
    if self._size_worker:
      self._size_worker.cancelled = True
    super().closeEvent(e)

  # Game folder
  def _init_assetto_dir(self):
    saved = self.settings.value('assetto_dir')
    if saved and safe(lambda: acmm.is_assetto_corsa(saved), False):
      self._set_assetto_dir(saved)
      return
    found = find_assetto_dir_safe()
    if found and safe(lambda: acmm.is_assetto_corsa(found), False):
      self._set_assetto_dir(found)
      return
    QtWidgets.QMessageBox.information(
      self, 'Assetto Corsa not found',
      'Assetto Corsa could not be found automatically.\n'
      'Please select the game folder (the one that contains '
      'AssettoCorsa.exe).',
    )
    self.choose_assetto_dir()

  def choose_assetto_dir(self):
    start = self.assetto_dir or os.path.expanduser('~')
    d = QtWidgets.QFileDialog.getExistingDirectory(
      self, 'Select the Assetto Corsa folder', start)
    if not d:
      if not self.assetto_dir:
        self._show_empty('No game folder selected.\n'
                         'Use “Game folder…” in the toolbar.')
      return
    if not safe(lambda: acmm.is_assetto_corsa(d), False):
      QtWidgets.QMessageBox.warning(
        self, 'Not an Assetto Corsa folder',
        f'{d}\n\ndoes not look like an Assetto Corsa installation '
        '(AssettoCorsa.exe, content/, apps/ and system/ are expected).',
      )
      return
    self.settings.setValue('assetto_dir', d)
    self._set_assetto_dir(d)

  def _set_assetto_dir(self, d):
    self.assetto_dir = d
    self.dir_label.setText(d)
    self.refresh()

  # Loading
  def refresh(self):
    if not self.assetto_dir:
      return
    if self._size_worker:
      self._size_worker.cancelled = True
    run_with_progress(self, 'Reading installed content…', _scan,
                      self.assetto_dir, on_result=self._on_scanned)
    self.ext_page.refresh()

  def _on_scanned(self, records):
    self._records = records
    self._sizes = {}
    self._items = {}
    self.model.removeRows(0, self.model.rowCount())
    self.view.setSortingEnabled(False)
    parents = {}
    root = self.model.invisibleRootItem()
    for key, (asset, cid, origin, pidx) in enumerate(records):
      if pidx is None:
        name = asset_name(asset)
      else:
        name = os.path.basename(asset.path)
      cells = [
        QtGui.QStandardItem(name),
        QtGui.QStandardItem(TYPE_TITLE.get(type(asset), '')),
        QtGui.QStandardItem(ORIGIN_TITLE.get(origin, '')),
        QtGui.QStandardItem(''),
      ]
      cells[0].setData(name.lower(), ROLE_SORT)
      cells[0].setToolTip(asset.path)
      cells[1].setData(cells[1].text(), ROLE_SORT)
      cells[2].setData(cells[2].text(), ROLE_SORT)
      cells[3].setData(-1, ROLE_SORT)
      cells[3].setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
      for c in cells:
        c.setData(key, ROLE_KEY)
        c.setData(origin, ROLE_ORIGIN)
        c.setData(cid, ROLE_CATEGORY)
      if origin == Origin.MOD:
        f = cells[2].font()
        f.setBold(True)
        cells[2].setFont(f)
      (parents[pidx] if pidx is not None else root).appendRow(cells)
      if pidx is None:
        parents[key] = cells[0]
      self._items[key] = cells
    self.view.setSortingEnabled(True)
    self._apply_filters()
    self.details.show_empty()
    self._start_sizes()

  def _start_sizes(self):
    # Top-level first in the order visible on screen, then children.
    items = [(k, r[0]) for k, r in enumerate(self._records) if r[3] is None]
    items += [(k, r[0]) for k, r in enumerate(self._records)
              if r[3] is not None]
    self._gen = getattr(self, '_gen', 0) + 1
    gen = self._gen
    w = Worker(_compute_sizes, items)
    w.signals.partial.connect(lambda b, g=gen: self._on_sizes(b, g))
    w.signals.finished.connect(self._update_summary)
    self._size_worker = w
    QtCore.QThreadPool.globalInstance().start(w)

  def _on_sizes(self, batch, gen):
    if gen != self._gen:
      return
    for key, size in batch.items():
      cells = self._items.get(key)
      if not cells:
        continue
      self._sizes[key] = size
      cells[3].setText(readable_size(size))
      cells[3].setData(size if size is not None else -1, ROLE_SORT)
    self._update_summary()
    self._on_selection()

  # Filtering
  def _on_category(self, cur, _prev):
    if cur is None:
      return
    cid = cur.data(Qt.UserRole)
    if cid == '__ext__':
      self.pages.setCurrentIndex(1)
      self.summary.setText('')
      self.ext_page.refresh()
    else:
      self.pages.setCurrentIndex(0)
      self.proxy.set_filters(category=None if cid == '__all__' else cid)
      self._after_filter()
    self._update_actions()

  def _apply_filters(self, *_):
    origins = set()
    if self.cb_mod.isChecked():
      origins.add(Origin.MOD)
    if self.cb_kunos.isChecked():
      origins.add(Origin.KUNOS)
    if self.cb_dlc.isChecked():
      origins.add(Origin.DLC)
    self.proxy.set_filters(origins=origins, text=self.search.text())
    self._after_filter()

  def _after_filter(self):
    if self.search.text().strip():
      self.view.expandAll()
    if self.proxy.rowCount() == 0:
      if not self.assetto_dir:
        msg = 'No game folder selected.'
      elif not self._records:
        msg = 'Nothing here yet.'
      else:
        msg = ('Nothing matches the current filters.\n'
               'Tip: tick “Kunos” or “DLC” to see built-in content, or '
               'drop mod archives on this window to install them.')
      self._show_empty(msg)
    else:
      self.list_stack.setCurrentIndex(0)
    self._update_summary()

  def _show_empty(self, msg):
    self.empty_hint.setText(msg)
    self.list_stack.setCurrentIndex(1)

  def _update_summary(self, *_):
    n = 0
    total = 0
    for row in range(self.proxy.rowCount()):
      idx = self.proxy.index(row, 0)
      key = idx.data(ROLE_KEY)
      n += 1
      s = self._sizes.get(key)
      if s:
        total += s
    text = f'{n} item{"s" if n != 1 else ""}'
    if total:
      text += f' · {readable_size(total)}'
    self.summary.setText(text)

  # Selection
  def _selected_keys(self) -> list:
    keys = []
    seen = set()
    for idx in self.view.selectionModel().selectedRows(0):
      key = idx.data(ROLE_KEY)
      if key not in seen:
        seen.add(key)
        keys.append(key)
    return keys

  def _on_selection(self, *_):
    keys = self._selected_keys()
    if len(keys) == 1:
      asset, _cid, origin, _p = self._records[keys[0]]
      self.details.show_asset(asset, origin, self._sizes.get(keys[0]))
    elif keys:
      size = sum(self._sizes.get(k) or 0 for k in keys)
      self.details.show_empty(
        f'{len(keys)} items selected' +
        (f' · {readable_size(size)}' if size else ''))
    else:
      self.details.show_empty()
    self._update_actions()

  def _update_actions(self):
    on_list = self.pages.currentIndex() == 0
    has_sel = on_list and bool(self._selected_keys())
    self.act_remove.setEnabled(has_sel)
    self.act_open.setEnabled(has_sel)
    keys = self._selected_keys() if on_list else []
    self.act_3d.setEnabled(
      len(keys) == 1 and isinstance(self._records[keys[0]][0], VIEWABLE))
    self.act_install.setEnabled(bool(self.assetto_dir))

  def _context_menu(self, pos):
    if not self._selected_keys():
      return
    m = QtWidgets.QMenu(self)
    if self.act_3d.isEnabled():
      m.addAction(self.act_3d)
    m.addAction(self.act_open)
    m.addSeparator()
    m.addAction(self.act_remove)
    m.exec(self.view.viewport().mapToGlobal(pos))

  # Actions
  def _open_path(self, path):
    if path:
      QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path))

  def open_selected_folder(self):
    keys = self._selected_keys()
    if not keys:
      return
    asset = self._records[keys[0]][0]
    p = asset.path
    self._open_path(p if os.path.isdir(p) else os.path.dirname(p))

  def view_selected_3d(self):
    keys = self._selected_keys()
    if len(keys) != 1:
      return
    asset = self._records[keys[0]][0]
    if isinstance(asset, VIEWABLE):
      open_3d_view(self, asset=asset)

  def open_kn5_file(self):
    start = self.assetto_dir or ''
    path, _ = QtWidgets.QFileDialog.getOpenFileName(
      self, 'Open KN5 model', start, 'KN5 models (*.kn5)')
    if path:
      open_3d_view(self, path=path)

  def open_install_dialog(self, paths=None):
    if not self.assetto_dir:
      self.choose_assetto_dir()
      if not self.assetto_dir:
        return
    dlg = InstallDialog(self, self.assetto_dir,
                        paths if isinstance(paths, list) else None)
    dlg.installed.connect(lambda n: n and self.refresh())
    dlg.exec()

  def remove_selected(self):
    keys = self._selected_keys()
    if not keys:
      return
    # Drop children whose parent is also selected
    sel = set(keys)
    keys = [k for k in keys if self._records[k][3] not in sel]
    assets = [self._records[k][0] for k in keys]
    builtin = [self._records[k] for k in keys
               if self._records[k][2] != Origin.MOD]
    names = [self._display_name(k) for k in keys]
    shown = '\n'.join('  • ' + n for n in names[:15])
    if len(names) > 15:
      shown += f'\n  … and {len(names) - 15} more'
    text = (f'Delete {len(names)} item{"s" if len(names) != 1 else ""} '
            f'from the game folder?\n\n{shown}')
    box = QtWidgets.QMessageBox(self)
    box.setWindowTitle('Remove')
    box.setIcon(QtWidgets.QMessageBox.Warning)
    box.setText(text)
    if builtin:
      box.setInformativeText(
        'Some of these are Kunos or DLC content. Removing them can break '
        'the game; Steam’s “Verify integrity of game files” will restore '
        'them.')
    box.setStandardButtons(
      QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.Cancel)
    box.button(QtWidgets.QMessageBox.Yes).setText('Delete')
    box.setDefaultButton(QtWidgets.QMessageBox.Cancel)
    if box.exec() != QtWidgets.QMessageBox.Yes:
      return

    def job(worker):
      for i, (a, n) in enumerate(zip(assets, names)):
        worker.report(i, len(assets), f'Removing {n}')
        a.remove()
      return len(assets)

    run_with_progress(
      self, 'Removing…', job,
      on_result=lambda n: (self.statusBar().showMessage(
        f'Removed {n} item{"s" if n != 1 else ""}', 6000), self.refresh()),
    )

  def _display_name(self, key):
    asset, _c, _o, pidx = self._records[key]
    return asset_name(asset)

  # Drag and drop onto the main window
  def dragEnterEvent(self, e):
    if e.mimeData().hasUrls():
      e.acceptProposedAction()

  def dropEvent(self, e):
    paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
    kn5 = [p for p in paths if p.lower().endswith('.kn5')]
    for p in kn5:
      open_3d_view(self, path=p)
    paths = [p for p in paths if p not in kn5]
    if paths:
      self.open_install_dialog(paths)


def main():
  QtCore.QCoreApplication.setOrganizationName(APP_NAME)
  QtCore.QCoreApplication.setApplicationName('acmm-gui')
  configure_opengl()
  app = QtWidgets.QApplication(sys.argv)
  app.setApplicationDisplayName('acmm')
  win = MainWindow()
  win.show()
  return app.exec()


if __name__ == '__main__':
  sys.exit(main())
