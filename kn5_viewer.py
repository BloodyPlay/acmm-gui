#! /usr/bin/env python3
"""A 3D viewer for Assetto Corsa .kn5 models.

Can be used on its own:
  python kn5_viewer.py path/to/model.kn5
  python kn5_viewer.py path/to/car_folder      (also lets you pick a skin)
  python kn5_viewer.py path/to/track_folder

Requirements: PySide6, numpy, Pillow, PyOpenGL
  pip install PySide6 numpy Pillow PyOpenGL

The KN5 layout follows the open-source kn5-converter (RaduMC) reader and the
blender-assetto-corsa-tools (moppius) writer.
"""

# Imports
import io
import os
import re
import sys
import time
import math
import struct
import ctypes
import traceback
import configparser

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt
from PySide6.QtOpenGLWidgets import QOpenGLWidget

# Mesh names hidden by default: blurred rims, low-res cockpit, damage etc.
DEFAULT_HIDDEN = re.compile(
  r'blur|cockpit_lr|steer_lr|damage', re.I,
)
MAX_TEXTURE_SIZE = 2048


class KN5Error(Exception):
  pass


# ---------------------------------------------------------------------------
# KN5 parsing
# ---------------------------------------------------------------------------

class _Reader:
  def __init__(self, data: bytes):
    self.b = memoryview(data)
    self.p = 0

  def take(self, n):
    if self.p + n > len(self.b):
      raise KN5Error('Unexpected end of file (damaged or encrypted model?)')
    out = self.b[self.p:self.p + n]
    self.p += n
    return out

  def i32(self):
    return struct.unpack_from('<i', self.take(4))[0]

  def u8(self):
    return self.take(1)[0]

  def f32(self):
    return struct.unpack_from('<f', self.take(4))[0]

  def string(self):
    n = self.i32()
    if n < 0 or n > 1 << 20:
      raise KN5Error('Invalid string length (damaged or encrypted model?)')
    raw = bytes(self.take(n))
    try:
      return raw.decode('utf-8')
    except UnicodeDecodeError:
      return raw.decode('latin-1')

  def array(self, dtype, count):
    dtype = np.dtype(dtype)
    return np.frombuffer(self.take(dtype.itemsize * count), dtype=dtype)


class Material:
  __slots__ = ('name', 'shader', 'blend', 'alpha_tested', 'props',
               'textures')

  def __init__(self):
    self.props = {}
    self.textures = {}


class Mesh:
  __slots__ = ('name', 'path', 'positions', 'normals', 'uvs', 'indices',
               'material', 'visible', 'transparent', 'skinned')


class KN5Model:
  def __init__(self):
    self.version = 0
    self.textures = {}   # name -> bytes
    self.materials = []  # Material
    self.meshes = []     # Mesh (world-space)


def parse_kn5(path) -> KN5Model:
  with open(path, 'rb') as fp:
    data = fp.read()
  r = _Reader(data)
  if bytes(r.take(6)) != b'sc6969':
    raise KN5Error(f'{os.path.basename(path)} is not a KN5 model.')
  model = KN5Model()
  model.version = r.i32()
  if model.version > 5:
    r.i32()
  # Textures
  for _ in range(r.i32()):
    r.i32()  # active
    name = r.string()
    size = r.i32()
    model.textures[name] = bytes(r.take(size))
  # Materials
  for _ in range(r.i32()):
    m = Material()
    m.name = r.string()
    m.shader = r.string()
    m.blend = r.u8()
    m.alpha_tested = bool(r.u8())
    if model.version > 4:
      r.i32()  # depth mode
    for _ in range(r.i32()):
      pname = r.string()
      m.props[pname] = r.f32()
      r.take(36)
    for _ in range(r.i32()):
      sampler = r.string()
      r.i32()  # slot
      m.textures[sampler] = r.string()
    model.materials.append(m)
  # Nodes (recursive, iterative to avoid deep recursion)
  stack = [(np.identity(4, dtype=np.float64), '', 1)]
  # Each stack entry: parent world matrix, parent path, children remaining
  while stack:
    parent_world, parent_path, remaining = stack.pop()
    if remaining <= 0:
      continue
    stack.append((parent_world, parent_path, remaining - 1))
    _read_node(r, model, parent_world, parent_path, stack)
  return model


def _read_node(r, model, parent_world, parent_path, stack):
  ntype = r.i32()
  name = r.string()
  children = r.i32()
  r.u8()  # active
  path = f'{parent_path}/{name}' if parent_path else name
  world = parent_world
  if ntype == 1:
    local = r.array('<f4', 16).reshape(4, 4).astype(np.float64)
    world = local @ parent_world
  elif ntype in (2, 3):
    r.u8()  # cast shadows
    visible = bool(r.u8())
    transparent = bool(r.u8())
    if ntype == 3:
      for _ in range(r.i32()):
        r.string()
        r.take(64)
      stride = 19  # pos3 norm3 uv2 tangent3 weights4 bones4
    else:
      stride = 11  # pos3 norm3 uv2 tangent3
    vcount = r.i32()
    verts = r.array('<f4', vcount * stride).reshape(vcount, stride)
    icount = r.i32()
    indices = r.array('<u2', icount)
    mat_id = r.i32()
    if ntype == 2:
      r.take(29)  # layer, lod in/out, bounding sphere, renderable
    else:
      r.take(12)
    m = Mesh()
    m.name = name
    m.path = path
    rot = parent_world[:3, :3]
    pos = verts[:, 0:3].astype(np.float64) @ rot + parent_world[3, :3]
    nrm = verts[:, 3:6].astype(np.float64) @ rot
    lens = np.linalg.norm(nrm, axis=1, keepdims=True)
    lens[lens == 0] = 1
    m.positions = pos.astype(np.float32)
    m.normals = (nrm / lens).astype(np.float32)
    m.uvs = np.ascontiguousarray(verts[:, 6:8])
    m.indices = indices
    m.material = mat_id
    m.visible = visible
    m.transparent = transparent
    m.skinned = ntype == 3
    model.meshes.append(m)
  else:
    raise KN5Error(f'Unknown node type {ntype} (damaged or encrypted model?)')
  if children:
    stack.append((world, path, children))


def read_kn5_textures(path, wanted) -> dict:
  """Reads only the wanted textures (by lower-case name) from a KN5 file,
  skipping everything else. Used to find textures that a LOD model
  references but does not contain."""
  out = {}
  try:
    with open(path, 'rb') as fp:
      if fp.read(6) != b'sc6969':
        return out
      version = struct.unpack('<i', fp.read(4))[0]
      if version > 5:
        fp.read(4)
      count = struct.unpack('<i', fp.read(4))[0]
      for _ in range(max(0, min(count, 100000))):
        fp.read(4)
        n = struct.unpack('<i', fp.read(4))[0]
        if n < 0 or n > 1 << 16:
          break
        name = fp.read(n).decode('utf-8', 'replace')
        size = struct.unpack('<i', fp.read(4))[0]
        if size < 0:
          break
        if name.lower() in wanted:
          out[name.lower()] = fp.read(size)
          if len(out) == len(wanted):
            break
        else:
          fp.seek(size, 1)
  except (OSError, struct.error):
    pass
  return out


# ---------------------------------------------------------------------------
# Scene building (runs in a worker thread)
# ---------------------------------------------------------------------------

def decode_texture(data: bytes):
  """Returns (width, height, RGBA bytes) or None."""
  from PIL import Image
  try:
    im = Image.open(io.BytesIO(data))
    im.load()
  except Exception:
    return None
  im = im.convert('RGBA')
  if max(im.size) > MAX_TEXTURE_SIZE:
    im.thumbnail((MAX_TEXTURE_SIZE, MAX_TEXTURE_SIZE))
  return im.width, im.height, im.tobytes()


class Batch:
  """All meshes sharing one material, in one vertex/index buffer."""
  __slots__ = ('material', 'vertices', 'indices', 'ranges', 'texture',
               'blend', 'alpha_test', 'color')


class Scene:
  def __init__(self):
    self.batches = []
    self.mesh_names = []   # index -> name/path
    self.mesh_default_visible = []
    self.textures = {}     # name -> bytes (from kn5 + overrides)
    self.decoded = {}      # name -> (w, h, rgba) or None
    self.bounds = (np.zeros(3), np.ones(3))
    self.stats = {}
    self.files = []


def find_skin_textures(skin_dir):
  """Texture files in a skin folder, by lower-case name."""
  out = {}
  if not skin_dir or not os.path.isdir(skin_dir):
    return out
  for name in os.listdir(skin_dir):
    if name.lower().endswith(('.dds', '.png', '.jpg', '.jpeg', '.tga')):
      out[name.lower()] = os.path.join(skin_dir, name)
  return out


def build_scene(files, skin_dir=None, report=lambda *a: None) -> Scene:
  scene = Scene()
  scene.files = list(files)
  all_meshes = []
  materials = []
  textures = {}
  t0 = time.monotonic()
  for i, f in enumerate(files):
    report(i, len(files), f'Reading {os.path.basename(f)}…')
    model = parse_kn5(f)
    offset = len(materials)
    materials += model.materials
    for name, data in model.textures.items():
      textures.setdefault(name, data)
    for m in model.meshes:
      m.material = m.material + offset if m.material >= 0 else -1
      if len(files) > 1:
        m.path = f'{os.path.basename(f)}:{m.path}'
      all_meshes.append(m)
  overrides = find_skin_textures(skin_dir)
  # Textures the models reference but do not contain (common for LOD
  # files): look for them in the other .kn5 files of the same folder.
  referenced = {
    t.lower() for m in materials for t in m.textures.values() if t
  }
  have = {n.lower() for n in textures}
  missing = referenced - have
  if missing:
    loaded = {os.path.abspath(f).lower() for f in files}
    folders = sorted({os.path.dirname(os.path.abspath(f)) for f in files})
    siblings = [
      f for d in folders for f in _kn5_files(d)
      if os.path.abspath(f).lower() not in loaded
      and os.path.basename(f).lower() != 'collider.kn5'
    ]
    siblings.sort(key=lambda f: -os.path.getsize(f))
    for f in siblings:
      report(0, 0, f'Looking for textures in {os.path.basename(f)}…')
      found = read_kn5_textures(f, missing)
      for name, data in found.items():
        textures[name] = data
      missing -= set(found)
      if not missing:
        break
  scene.textures = textures

  # Group meshes by material
  groups = {}
  for idx, m in enumerate(all_meshes):
    groups.setdefault(m.material, []).append(idx)
    scene.mesh_names.append(m.path)
    scene.mesh_default_visible.append(
      bool(m.visible) and not DEFAULT_HIDDEN.search(m.name)
    )
  report(0, 0, 'Building geometry…')
  lo = np.full(3, np.inf)
  hi = np.full(3, -np.inf)
  n_verts = n_tris = 0
  for mat_id, mesh_ids in groups.items():
    mat = materials[mat_id] if 0 <= mat_id < len(materials) else None
    verts = []
    idx = []
    ranges = []
    base = 0
    ioff = 0
    for mi in mesh_ids:
      m = all_meshes[mi]
      v = np.empty((len(m.positions), 8), dtype=np.float32)
      v[:, 0:3] = m.positions
      v[:, 3:6] = m.normals
      v[:, 6:8] = m.uvs
      verts.append(v)
      idx.append(m.indices.astype(np.uint32) + base)
      ranges.append((mi, ioff, len(m.indices)))
      base += len(m.positions)
      ioff += len(m.indices)
      n_verts += len(m.positions)
      n_tris += len(m.indices) // 3
      if scene.mesh_default_visible[mi] and len(m.positions):
        lo = np.minimum(lo, m.positions.min(axis=0))
        hi = np.maximum(hi, m.positions.max(axis=0))
    b = Batch()
    b.material = mat
    b.vertices = np.concatenate(verts) if verts else np.zeros((0, 8), np.float32)
    b.indices = np.concatenate(idx) if idx else np.zeros(0, np.uint32)
    b.ranges = ranges
    b.texture = mat.textures.get('txDiffuse') if mat else None
    b.blend = bool(mat and mat.blend == 1)
    b.alpha_test = bool(mat and (mat.alpha_tested or mat.blend == 2))
    b.color = (0.62, 0.62, 0.64)
    scene.batches.append(b)
  if not np.all(np.isfinite(lo)):
    lo, hi = np.zeros(3), np.ones(3)
  scene.bounds = (lo, hi)

  # Decode diffuse textures
  needed = sorted({b.texture for b in scene.batches if b.texture})
  for i, name in enumerate(needed):
    report(i, len(needed), f'Decoding textures ({i + 1}/{len(needed)})…')
    scene.decoded[name] = _decode_named(name, textures, overrides)
  scene.stats = {
    'meshes': len(all_meshes), 'vertices': n_verts, 'triangles': n_tris,
    'materials': len(materials), 'textures': len(textures),
    'seconds': time.monotonic() - t0,
  }
  return scene


def _decode_named(name, textures, overrides):
  path = overrides.get(name.lower())
  if path:
    try:
      with open(path, 'rb') as fp:
        res = decode_texture(fp.read())
      if res:
        return res
    except OSError:
      pass
  data = textures.get(name)
  if data is None:
    data = textures.get(name.lower())
  if data is None:
    low = name.lower()
    data = next((v for k, v in textures.items() if k.lower() == low), None)
  return decode_texture(data) if data else None


def redecode_for_skin(scene: Scene, skin_dir, report=lambda *a: None):
  overrides = find_skin_textures(skin_dir)
  needed = sorted({b.texture for b in scene.batches if b.texture})
  out = {}
  for i, name in enumerate(needed):
    report(i, len(needed), f'Applying skin ({i + 1}/{len(needed)})…')
    out[name] = _decode_named(name, scene.textures, overrides)
  return out


# ---------------------------------------------------------------------------
# Finding models of cars and tracks
# ---------------------------------------------------------------------------

def _kn5_files(folder):
  try:
    return sorted(
      os.path.join(folder, n) for n in os.listdir(folder)
      if n.lower().endswith('.kn5')
    )
  except OSError:
    return []


def car_models(car_dir):
  """Returns [(label, [files])], best guess first."""
  files = [f for f in _kn5_files(car_dir)
           if os.path.basename(f).lower() != 'collider.kn5']
  if not files:
    return []
  name = os.path.basename(car_dir).lower()

  def rank(f):
    b = os.path.basename(f).lower()
    if b == name + '.kn5':
      return (0, 0)
    if 'lod' in b:
      return (2, -os.path.getsize(f))
    return (1, -os.path.getsize(f))
  files.sort(key=rank)
  return [(os.path.basename(f), [f]) for f in files]


def car_skins(car_dir):
  skins_dir = os.path.join(car_dir, 'skins')
  try:
    names = sorted(
      n for n in os.listdir(skins_dir)
      if os.path.isdir(os.path.join(skins_dir, n))
    )
  except OSError:
    return []
  return [(n, os.path.join(skins_dir, n)) for n in names]


def _models_from_ini(track_dir, ini_path):
  cp = configparser.ConfigParser(strict=False)
  try:
    cp.read(ini_path, encoding='utf-8-sig')
  except Exception:
    return []
  files = []
  for section in cp.sections():
    if section.upper().startswith('MODEL'):
      f = cp[section].get('FILE')
      if f:
        p = os.path.join(track_dir, f.strip())
        if os.path.isfile(p):
          files.append(p)
  return files


def track_models(track_dir, layout=None):
  """Returns [(label, [files])] for a track, preferred layout first."""
  out = []
  try:
    names = os.listdir(track_dir)
  except OSError:
    return []
  inis = sorted(n for n in names if re.fullmatch(r'models(_.+)?\.ini', n, re.I))
  for ini in inis:
    files = _models_from_ini(track_dir, os.path.join(track_dir, ini))
    if files:
      label = ini[:-4]
      label = 'default' if label.lower() == 'models' else label[7:]
      out.append((label, files))
  if layout:
    out.sort(key=lambda x: x[0].lower() != layout.lower())
  if not out:
    files = _kn5_files(track_dir)
    if not files:
      return []
    main = os.path.join(track_dir, os.path.basename(track_dir) + '.kn5')
    files.sort(key=lambda f: (f.lower() != main.lower(), f))
    out.append(('all .kn5 files', files))
    for f in files:
      out.append((os.path.basename(f), [f]))
  return out


# ---------------------------------------------------------------------------
# OpenGL widget
# ---------------------------------------------------------------------------

VERT_SHADER = '''
#version 330 core
layout(location = 0) in vec3 aPos;
layout(location = 1) in vec3 aNormal;
layout(location = 2) in vec2 aUv;
uniform mat4 uViewProj;
out vec3 vNormal;
out vec2 vUv;
out vec3 vPos;
void main() {
  vNormal = aNormal;
  vUv = aUv;
  vPos = aPos;
  gl_Position = uViewProj * vec4(aPos, 1.0);
}
'''

FRAG_SHADER = '''
#version 330 core
in vec3 vNormal;
in vec2 vUv;
in vec3 vPos;
uniform sampler2D uTex;
uniform bool uHasTex;
uniform bool uAlphaTest;
uniform bool uBlend;
uniform vec3 uColor;
uniform vec3 uEye;
uniform vec3 uLight;
out vec4 fragColor;
void main() {
  vec4 base = uHasTex ? texture(uTex, vUv) : vec4(uColor, 1.0);
  if (uAlphaTest && base.a < 0.5) discard;
  vec3 n = normalize(vNormal);
  vec3 v = normalize(uEye - vPos);
  if (dot(n, v) < 0.0) n = -n;          // two-sided lighting
  float diff = max(dot(n, uLight), 0.0);
  float head = max(dot(n, v), 0.0);
  vec3 h = normalize(uLight + v);
  float spec = pow(max(dot(n, h), 0.0), 48.0) * 0.25;
  float sky = 0.5 + 0.5 * n.y;
  vec3 lit = base.rgb * (0.28 + 0.22 * sky + 0.45 * diff + 0.2 * head) + spec;
  fragColor = vec4(lit, uBlend ? base.a : 1.0);
}
'''


def _perspective(fovy, aspect, near, far):
  f = 1.0 / math.tan(math.radians(fovy) / 2)
  m = np.zeros((4, 4), dtype=np.float32)
  m[0, 0] = f / aspect
  m[1, 1] = f
  m[2, 2] = (far + near) / (near - far)
  m[2, 3] = 2 * far * near / (near - far)
  m[3, 2] = -1
  return m


def _look_at(eye, target, up):
  f = target - eye
  f = f / np.linalg.norm(f)
  s = np.cross(f, up)
  if np.linalg.norm(s) < 1e-6:
    s = np.cross(f, np.array([0, 0, 1.0]))
  s = s / np.linalg.norm(s)
  u = np.cross(s, f)
  m = np.identity(4, dtype=np.float32)
  m[0, :3] = s
  m[1, :3] = u
  m[2, :3] = -f
  m[0, 3] = -np.dot(s, eye)
  m[1, 3] = -np.dot(u, eye)
  m[2, 3] = np.dot(f, eye)
  return m


class GLBatch:
  __slots__ = ('vao', 'vbo', 'ebo', 'src', 'draw_ranges')


class ModelView(QOpenGLWidget):
  """Orbit camera: left drag rotates, right/middle drag pans, wheel zooms,
  double-click centres on the point under the cursor, F frames the model."""

  def __init__(self, parent=None):
    super().__init__(parent)
    self.setFocusPolicy(Qt.StrongFocus)
    self.setMinimumSize(320, 240)
    self.scene = None
    self._pending_scene = None
    self._pending_textures = None
    self._gl_batches = []
    self._gl_textures = {}
    self._program = None
    self.visible = []
    self.use_textures = True
    self.wireframe = False
    self.yaw = math.radians(35)
    self.pitch = math.radians(18)
    self.distance = 5.0
    self.target = np.zeros(3)
    self.radius = 1.0
    self._last = None
    self.gl_error = None

  # Public API
  def set_scene(self, scene):
    self._pending_scene = scene
    self.scene = scene
    self.visible = list(scene.mesh_default_visible)
    self.frame()
    self.update()

  def set_textures(self, decoded):
    self._pending_textures = decoded
    self.update()

  def set_visible(self, idx, on):
    self.visible[idx] = on
    self._rebuild_ranges()
    self.update()

  def set_all_visible(self, values):
    self.visible = list(values)
    self._rebuild_ranges()
    self.update()

  def frame(self):
    if not self.scene:
      return
    lo, hi = self.scene.bounds
    self.target = (lo + hi) / 2
    self.radius = max(float(np.linalg.norm(hi - lo)) / 2, 0.01)
    self.distance = self.radius / math.tan(math.radians(22.5)) * 1.1
    self.update()

  # GL
  def initializeGL(self):
    from OpenGL import GL
    try:
      self._program = self._link(GL)
    except Exception as exc:
      self.gl_error = str(exc)
      return
    GL.glEnable(GL.GL_DEPTH_TEST)
    GL.glDisable(GL.GL_CULL_FACE)

  def _link(self, GL):
    def compile_(src, kind):
      sh = GL.glCreateShader(kind)
      GL.glShaderSource(sh, src)
      GL.glCompileShader(sh)
      if not GL.glGetShaderiv(sh, GL.GL_COMPILE_STATUS):
        raise RuntimeError(GL.glGetShaderInfoLog(sh).decode())
      return sh
    prog = GL.glCreateProgram()
    GL.glAttachShader(prog, compile_(VERT_SHADER, GL.GL_VERTEX_SHADER))
    GL.glAttachShader(prog, compile_(FRAG_SHADER, GL.GL_FRAGMENT_SHADER))
    GL.glLinkProgram(prog)
    if not GL.glGetProgramiv(prog, GL.GL_LINK_STATUS):
      raise RuntimeError(GL.glGetProgramInfoLog(prog).decode())
    self._uniforms = {
      n: GL.glGetUniformLocation(prog, n) for n in
      ['uViewProj', 'uTex', 'uHasTex', 'uAlphaTest', 'uBlend', 'uColor',
       'uEye', 'uLight']
    }
    return prog

  def _upload_scene(self, GL, scene):
    self._free_gl(GL)
    for b in scene.batches:
      if b.indices is None or not len(b.indices):
        continue
      g = GLBatch()
      g.src = b
      g.vao = GL.glGenVertexArrays(1)
      GL.glBindVertexArray(g.vao)
      g.vbo = GL.glGenBuffers(1)
      GL.glBindBuffer(GL.GL_ARRAY_BUFFER, g.vbo)
      GL.glBufferData(GL.GL_ARRAY_BUFFER, b.vertices.nbytes,
                      b.vertices, GL.GL_STATIC_DRAW)
      g.ebo = GL.glGenBuffers(1)
      GL.glBindBuffer(GL.GL_ELEMENT_ARRAY_BUFFER, g.ebo)
      GL.glBufferData(GL.GL_ELEMENT_ARRAY_BUFFER, b.indices.nbytes,
                      b.indices, GL.GL_STATIC_DRAW)
      stride = 32
      for loc, size, off in ((0, 3, 0), (1, 3, 12), (2, 2, 24)):
        GL.glEnableVertexAttribArray(loc)
        GL.glVertexAttribPointer(loc, size, GL.GL_FLOAT, False, stride,
                                 ctypes.c_void_p(off))
      GL.glBindVertexArray(0)
      self._gl_batches.append(g)
      # The CPU copies are no longer needed
      b.vertices = None
      b.indices = None
    self._rebuild_ranges()

  def _upload_textures(self, GL, decoded):
    if self._gl_textures:
      GL.glDeleteTextures(list(self._gl_textures.values()))
    self._gl_textures = {}
    for name, res in decoded.items():
      if not res:
        continue
      w, h, rgba = res
      tex = GL.glGenTextures(1)
      GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
      GL.glPixelStorei(GL.GL_UNPACK_ALIGNMENT, 1)
      GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA8, w, h, 0,
                      GL.GL_RGBA, GL.GL_UNSIGNED_BYTE, rgba)
      GL.glGenerateMipmap(GL.GL_TEXTURE_2D)
      GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER,
                         GL.GL_LINEAR_MIPMAP_LINEAR)
      GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MAG_FILTER,
                         GL.GL_LINEAR)
      GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_S, GL.GL_REPEAT)
      GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_T, GL.GL_REPEAT)
      self._gl_textures[name] = tex

  def _free_gl(self, GL):
    for g in self._gl_batches:
      GL.glDeleteVertexArrays(1, [g.vao])
      GL.glDeleteBuffers(2, [g.vbo, g.ebo])
    self._gl_batches = []

  def _rebuild_ranges(self):
    """Merge contiguous visible meshes into as few draw calls as possible."""
    for g in self._gl_batches:
      out = []
      for mi, off, cnt in g.src.ranges:
        if not self.visible[mi] or cnt == 0:
          continue
        if out and out[-1][0] + out[-1][1] == off:
          out[-1][1] += cnt
        else:
          out.append([off, cnt])
      g.draw_ranges = out

  def _matrices(self):
    w = max(self.width(), 1)
    h = max(self.height(), 1)
    cp = math.cos(self.pitch)
    direction = np.array([
      cp * math.sin(self.yaw), math.sin(self.pitch), cp * math.cos(self.yaw),
    ])
    eye = self.target + direction * self.distance
    near = max(self.distance * 0.005, self.radius * 0.0005, 0.001)
    far = self.distance + self.radius * 4 + 10
    proj = _perspective(45.0, w / h, near, far)
    view = _look_at(eye, self.target, np.array([0, 1.0, 0]))
    return proj @ view, eye

  def paintGL(self):
    from OpenGL import GL
    GL.glClearColor(0.16, 0.17, 0.19, 1.0)
    GL.glClear(GL.GL_COLOR_BUFFER_BIT | GL.GL_DEPTH_BUFFER_BIT)
    if self._program is None:
      return
    if self._pending_scene is not None:
      self._upload_scene(GL, self._pending_scene)
      self._pending_scene = None
      self._pending_textures = self._pending_textures or self.scene.decoded
    if self._pending_textures is not None:
      self._upload_textures(GL, self._pending_textures)
      self._pending_textures = None
    self._render(GL)

  def _render(self, GL):
    if not self._gl_batches:
      return
    vp, eye = self._matrices()
    light = np.array([0.4, 0.8, 0.35])
    light /= np.linalg.norm(light)
    GL.glUseProgram(self._program)
    u = self._uniforms
    GL.glUniformMatrix4fv(u['uViewProj'], 1, GL.GL_TRUE, vp.astype(np.float32))
    GL.glUniform3f(u['uEye'], *eye)
    GL.glUniform3f(u['uLight'], *light)
    GL.glUniform1i(u['uTex'], 0)
    GL.glActiveTexture(GL.GL_TEXTURE0)
    GL.glPolygonMode(GL.GL_FRONT_AND_BACK,
                     GL.GL_LINE if self.wireframe else GL.GL_FILL)
    opaque = [g for g in self._gl_batches if not g.src.blend]
    blended = [g for g in self._gl_batches if g.src.blend]
    GL.glDisable(GL.GL_BLEND)
    GL.glDepthMask(GL.GL_TRUE)
    for g in opaque:
      self._draw(GL, g)
    GL.glEnable(GL.GL_BLEND)
    GL.glBlendFunc(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA)
    GL.glDepthMask(GL.GL_FALSE)
    for g in blended:
      self._draw(GL, g)
    GL.glDepthMask(GL.GL_TRUE)
    GL.glDisable(GL.GL_BLEND)
    GL.glPolygonMode(GL.GL_FRONT_AND_BACK, GL.GL_FILL)
    GL.glBindVertexArray(0)

  def _draw(self, GL, g):
    if not g.draw_ranges:
      return
    u = self._uniforms
    b = g.src
    tex = self._gl_textures.get(b.texture) if self.use_textures else None
    GL.glUniform1i(u['uHasTex'], 1 if tex else 0)
    GL.glUniform1i(u['uAlphaTest'], 1 if (b.alpha_test and tex) else 0)
    GL.glUniform1i(u['uBlend'], 1 if b.blend else 0)
    color = b.color if (tex or not self.use_textures) or not b.texture \
      else (0.55, 0.55, 0.58)
    GL.glUniform3f(u['uColor'], *color)
    if tex:
      GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
    GL.glBindVertexArray(g.vao)
    for off, cnt in g.draw_ranges:
      GL.glDrawElements(GL.GL_TRIANGLES, cnt, GL.GL_UNSIGNED_INT,
                        ctypes.c_void_p(off * 4))

  # Input
  def mousePressEvent(self, e):
    self._last = e.position()
    self._button = e.button()

  def mouseReleaseEvent(self, e):
    self._last = None

  def mouseMoveEvent(self, e):
    if self._last is None:
      return
    d = e.position() - self._last
    self._last = e.position()
    if self._button == Qt.LeftButton and not (e.modifiers() & Qt.ShiftModifier):
      self.yaw -= d.x() * 0.008
      self.pitch = max(-1.55, min(1.55, self.pitch + d.y() * 0.008))
    else:
      cp = math.cos(self.pitch)
      fwd = -np.array([cp * math.sin(self.yaw), math.sin(self.pitch),
                       cp * math.cos(self.yaw)])
      right = np.cross(fwd, [0, 1.0, 0])
      right /= max(np.linalg.norm(right), 1e-6)
      up = np.cross(right, fwd)
      scale = self.distance * 0.0015
      self.target = self.target - right * d.x() * scale + up * d.y() * scale
    self.update()

  def wheelEvent(self, e):
    steps = e.angleDelta().y() / 120
    self.distance = max(self.radius * 0.002, self.distance * (0.87 ** steps))
    self.update()

  def mouseDoubleClickEvent(self, e):
    """Re-centre the orbit on the surface under the cursor."""
    if not self._gl_batches:
      return
    from OpenGL import GL
    from PySide6.QtOpenGL import QOpenGLFramebufferObject
    self.makeCurrent()
    ratio = self.devicePixelRatioF()
    size = QtCore.QSize(int(self.width() * ratio), int(self.height() * ratio))
    fbo = QOpenGLFramebufferObject(
      size, QOpenGLFramebufferObject.CombinedDepthStencil)
    fbo.bind()
    GL.glViewport(0, 0, size.width(), size.height())
    GL.glClear(GL.GL_COLOR_BUFFER_BIT | GL.GL_DEPTH_BUFFER_BIT)
    wire, self.wireframe = self.wireframe, False
    self._render(GL)
    self.wireframe = wire
    x = int(e.position().x() * ratio)
    y = int((self.height() - e.position().y()) * ratio)
    depth = GL.glReadPixels(x, y, 1, 1, GL.GL_DEPTH_COMPONENT, GL.GL_FLOAT)
    depth = float(np.asarray(depth).ravel()[0])
    fbo.release()
    del fbo
    self.doneCurrent()
    if depth >= 1.0:
      return
    vp, eye = self._matrices()
    ndc = np.array([
      2 * e.position().x() / self.width() - 1,
      1 - 2 * e.position().y() / self.height(),
      2 * depth - 1, 1.0,
    ])
    world = np.linalg.inv(vp) @ ndc
    world = world[:3] / world[3]
    old_eye = eye
    self.target = world
    self.distance = max(float(np.linalg.norm(old_eye - world)) * 0.6,
                        self.radius * 0.002)
    self.update()

  def keyPressEvent(self, e):
    if e.key() == Qt.Key_F:
      self.frame()
    else:
      super().keyPressEvent(e)


# ---------------------------------------------------------------------------
# Viewer window
# ---------------------------------------------------------------------------

class _Signals(QtCore.QObject):
  progress = QtCore.Signal(int, int, str)
  result = QtCore.Signal(object)
  error = QtCore.Signal(str)


class _Job(QtCore.QRunnable):
  def __init__(self, fn, *args):
    super().__init__()
    self.fn, self.args = fn, args
    self.signals = _Signals()

  def run(self):
    try:
      res = self.fn(*self.args, report=self.signals.progress.emit)
    except KN5Error as exc:
      self.signals.error.emit(str(exc))
    except Exception as exc:
      self.signals.error.emit(f'{exc}\n\n{traceback.format_exc()}')
    else:
      self.signals.result.emit(res)


class ViewerWindow(QtWidgets.QMainWindow):
  """Shows a car (with skin choice), a track, or any .kn5 file."""

  _open_windows = set()

  def __init__(self, models, skins=None, skin=None, title='KN5 viewer',
               parent=None):
    super().__init__(parent)
    self.setAttribute(Qt.WA_DeleteOnClose)
    self.setWindowTitle(title)
    self.resize(1200, 780)
    self.models = models      # [(label, [files])]
    self.skins = skins or []  # [(label, dir)]
    self.scene = None
    self._jobs = set()
    ViewerWindow._open_windows.add(self)
    self.destroyed.connect(lambda *_: ViewerWindow._open_windows.discard(self))

    self.view = ModelView()
    self.setCentralWidget(self.view)

    tb = self.addToolBar('View')
    tb.setMovable(False)
    self.model_box = QtWidgets.QComboBox()
    for label, files in models:
      self.model_box.addItem(label, files)
    self.model_box.setMinimumContentsLength(18)
    self.model_box.currentIndexChanged.connect(self._load_current)
    tb.addWidget(QtWidgets.QLabel(' Model: '))
    tb.addWidget(self.model_box)
    self.skin_box = QtWidgets.QComboBox()
    self.skin_box.setMinimumContentsLength(18)
    self.skin_box.addItem('(textures from model)', None)
    for label, path in self.skins:
      self.skin_box.addItem(label, path)
    if skin:
      i = self.skin_box.findData(skin)
      if i >= 0:
        self.skin_box.setCurrentIndex(i)
    elif self.skins:
      self.skin_box.setCurrentIndex(1)
    self.skin_box.currentIndexChanged.connect(self._apply_skin)
    if self.skins:
      tb.addWidget(QtWidgets.QLabel('  Skin: '))
      tb.addWidget(self.skin_box)
    tb.addSeparator()
    self.cb_tex = QtWidgets.QCheckBox('Textures')
    self.cb_tex.setChecked(True)
    self.cb_tex.toggled.connect(self._toggle_tex)
    self.cb_wire = QtWidgets.QCheckBox('Wireframe')
    self.cb_wire.toggled.connect(self._toggle_wire)
    tb.addWidget(self.cb_tex)
    tb.addWidget(self.cb_wire)
    tb.addSeparator()
    act_frame = tb.addAction('Fit view')
    act_frame.setShortcut('F')
    act_frame.triggered.connect(self.view.frame)
    act_shot = tb.addAction('Screenshot…')
    act_shot.triggered.connect(self._screenshot)

    # Mesh list
    dock = QtWidgets.QDockWidget('Meshes', self)
    dock.setFeatures(QtWidgets.QDockWidget.DockWidgetMovable |
                     QtWidgets.QDockWidget.DockWidgetClosable)
    w = QtWidgets.QWidget()
    lay = QtWidgets.QVBoxLayout(w)
    lay.setContentsMargins(4, 4, 4, 4)
    self.mesh_filter = QtWidgets.QLineEdit()
    self.mesh_filter.setPlaceholderText('Filter meshes…')
    self.mesh_filter.setClearButtonEnabled(True)
    self.mesh_filter.textChanged.connect(self._filter_meshes)
    self.mesh_list = QtWidgets.QListWidget()
    self.mesh_list.setUniformItemSizes(True)
    self.mesh_list.itemChanged.connect(self._mesh_toggled)
    row = QtWidgets.QHBoxLayout()
    for text, fn in (('Show all', lambda: self._set_shown(True)),
                     ('Hide all', lambda: self._set_shown(False)),
                     ('Default', self._reset_visibility)):
      b = QtWidgets.QPushButton(text)
      b.clicked.connect(fn)
      row.addWidget(b)
    lay.addWidget(self.mesh_filter)
    lay.addWidget(self.mesh_list, 1)
    lay.addLayout(row)
    dock.setWidget(w)
    self.addDockWidget(Qt.LeftDockWidgetArea, dock)
    self.resizeDocks([dock], [260], Qt.Horizontal)
    dock.hide()
    self.mesh_dock = dock
    tb.addSeparator()
    tb.addAction(dock.toggleViewAction())

    self.status = QtWidgets.QLabel()
    self.statusBar().addWidget(self.status, 1)
    hint = QtWidgets.QLabel('Drag: rotate · Right/middle drag: pan · '
                            'Wheel: zoom · Double-click: focus · F: fit')
    hint.setStyleSheet('color: palette(mid);')
    self.statusBar().addPermanentWidget(hint)
    self.progress = QtWidgets.QProgressBar()
    self.progress.setMaximumWidth(220)
    self.progress.hide()
    self.statusBar().addPermanentWidget(self.progress)

    QtCore.QTimer.singleShot(0, self._load_current)

  # Loading
  def _start(self, fn, *args, on_result):
    job = _Job(fn, *args)
    job.signals.progress.connect(self._on_progress)
    job.signals.result.connect(on_result)
    job.signals.error.connect(self._on_error)
    job.signals.result.connect(lambda *_: self._jobs.discard(job))
    job.signals.error.connect(lambda *_: self._jobs.discard(job))
    self._jobs.add(job)
    self.progress.show()
    QtCore.QThreadPool.globalInstance().start(job)

  def _on_progress(self, done, total, msg):
    self.progress.setRange(0, max(total, 0))
    if total:
      self.progress.setValue(done)
    self.status.setText(msg)

  def _on_error(self, msg):
    self.progress.hide()
    summary, _, details = msg.partition('\n\n')
    self.status.setText('Could not open the model.')
    box = QtWidgets.QMessageBox(self)
    box.setIcon(QtWidgets.QMessageBox.Warning)
    box.setWindowTitle('KN5 viewer')
    box.setText(summary)
    if details:
      box.setDetailedText(details)
    box.exec()

  def _load_current(self, *_):
    files = self.model_box.currentData()
    if not files:
      return
    self._start(build_scene, files, self.skin_box.currentData(),
                on_result=self._on_scene)

  def _on_scene(self, scene):
    self.progress.hide()
    self.scene = scene
    self.view.set_scene(scene)
    if self.view.gl_error:
      self._on_error('OpenGL 3.3 is not available on this computer.\n\n'
                     + self.view.gl_error)
    s = scene.stats
    self.status.setText(
      f"{s['meshes']} meshes · {s['vertices']:,} vertices · "
      f"{s['triangles']:,} triangles · {s['materials']} materials · "
      f"{s['textures']} textures · loaded in {s['seconds']:.1f} s"
    )
    self.mesh_list.blockSignals(True)
    self.mesh_list.clear()
    for i, name in enumerate(scene.mesh_names):
      it = QtWidgets.QListWidgetItem(name)
      it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
      it.setCheckState(Qt.Checked if self.view.visible[i] else Qt.Unchecked)
      it.setData(Qt.UserRole, i)
      self.mesh_list.addItem(it)
    self.mesh_list.blockSignals(False)
    self._filter_meshes(self.mesh_filter.text())

  def _apply_skin(self, *_):
    if not self.scene:
      return
    self._start(redecode_for_skin, self.scene, self.skin_box.currentData(),
                on_result=self._on_skin)

  def _on_skin(self, decoded):
    self.progress.hide()
    self.scene.decoded = decoded
    self.view.set_textures(decoded)
    self.status.setText(f'Skin: {self.skin_box.currentText()}')

  # Options
  def _toggle_tex(self, on):
    self.view.use_textures = on
    self.view.update()

  def _toggle_wire(self, on):
    self.view.wireframe = on
    self.view.update()

  def _screenshot(self):
    img = self.view.grabFramebuffer()
    path, _ = QtWidgets.QFileDialog.getSaveFileName(
      self, 'Save screenshot', 'screenshot.png', 'PNG image (*.png)')
    if path:
      img.save(path)

  # Mesh list
  def _filter_meshes(self, text):
    text = text.strip().lower()
    for i in range(self.mesh_list.count()):
      it = self.mesh_list.item(i)
      it.setHidden(bool(text) and text not in it.text().lower())

  def _mesh_toggled(self, it):
    self.view.set_visible(it.data(Qt.UserRole), it.checkState() == Qt.Checked)

  def _set_shown(self, on):
    """Applies to the meshes currently listed (respects the filter)."""
    values = list(self.view.visible)
    self.mesh_list.blockSignals(True)
    for i in range(self.mesh_list.count()):
      it = self.mesh_list.item(i)
      if it.isHidden():
        continue
      it.setCheckState(Qt.Checked if on else Qt.Unchecked)
      values[it.data(Qt.UserRole)] = on
    self.mesh_list.blockSignals(False)
    self.view.set_all_visible(values)

  def _reset_visibility(self):
    if not self.scene:
      return
    values = list(self.scene.mesh_default_visible)
    self.mesh_list.blockSignals(True)
    for i in range(self.mesh_list.count()):
      it = self.mesh_list.item(i)
      it.setCheckState(Qt.Checked if values[it.data(Qt.UserRole)]
                       else Qt.Unchecked)
    self.mesh_list.blockSignals(False)
    self.view.set_all_visible(values)


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------

def missing_dependencies() -> list:
  missing = []
  for mod, pkg in (('numpy', 'numpy'), ('PIL', 'Pillow'),
                   ('OpenGL', 'PyOpenGL')):
    try:
      __import__(mod)
    except ImportError:
      missing.append(pkg)
  return missing


def configure_opengl():
  """Must be called before the QApplication is created."""
  fmt = QtGui.QSurfaceFormat()
  fmt.setVersion(3, 3)
  fmt.setProfile(QtGui.QSurfaceFormat.CoreProfile)
  fmt.setDepthBufferSize(24)
  fmt.setSamples(4)
  QtGui.QSurfaceFormat.setDefaultFormat(fmt)


def open_path(path, skin=None, layout=None, parent=None):
  """Opens a viewer for a .kn5 file, a car folder or a track folder."""
  path = os.path.abspath(path)
  name = os.path.basename(path.rstrip(os.sep))
  if os.path.isfile(path):
    win = ViewerWindow([(os.path.basename(path), [path])],
                       title=f'{name} — KN5 viewer', parent=parent)
  elif os.path.isdir(os.path.join(path, 'skins')):
    models = car_models(path)
    if not models:
      raise KN5Error(f'No .kn5 models found in {path}')
    win = ViewerWindow(models, car_skins(path), skin,
                       title=f'{name} — KN5 viewer', parent=parent)
  else:
    models = track_models(path, layout)
    if not models:
      raise KN5Error(f'No .kn5 models found in {path}')
    win = ViewerWindow(models, title=f'{name} — KN5 viewer', parent=parent)
  win.setWindowFlag(Qt.Window, True)
  win.show()
  return win


def main():
  missing = missing_dependencies()
  configure_opengl()
  app = QtWidgets.QApplication(sys.argv)
  if missing:
    QtWidgets.QMessageBox.critical(
      None, 'KN5 viewer',
      'Missing packages: ' + ', '.join(missing) +
      '\n\nInstall them with:\n  pip install ' + ' '.join(missing))
    return 1
  path = sys.argv[1] if len(sys.argv) > 1 else None
  if not path:
    path, _ = QtWidgets.QFileDialog.getOpenFileName(
      None, 'Open KN5 model', '', 'KN5 models (*.kn5)')
    if not path:
      return 0
  try:
    open_path(path)
  except KN5Error as exc:
    QtWidgets.QMessageBox.warning(None, 'KN5 viewer', str(exc))
    return 1
  return app.exec()


if __name__ == '__main__':
  sys.exit(main())
