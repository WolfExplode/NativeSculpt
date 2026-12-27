# SPDX-License-Identifier: GPL-3.0-or-later
"""Chunked viewport drawing through Blender's gpu module."""
import gpu
import numpy as np
from gpu_extras.batch import batch_for_shader
from mathutils import Matrix, Vector

from .engine import lib

_shaders = {}  # (kind, source of the vertices, with booleans). SCULPT; GROUPS: with polygroup colors; SHADE: all black; WIRE: lines
# Sources. ENGINE: the engine draws. VBO, UBO: this module does, from vertex buffers or from uniform buffers. Python can
# create vertex buffers but not change them, and on Vulkan the memory for new ones often takes 50 to 190 ms to get.
# Uniform buffers can be changed, but are slower to draw, so only chunks that were sculpted have those.
_format = None
SPARE = 256  # about 34 MB
SLICE = 4096  # vertices in one uniform buffer: 64 KB, which is the most that can be updated at once
SLICES = 3    # per chunk
RESERVE = 128  # chunks a stroke can reach for the first time without having to wait for memory
WHOLE = 7000  # chunks: a level with no more than that is loaded completely when it is first drawn, in up to half a second
FEW = 400     # chunks: when more than that change at once, they get new vertex buffers

VERT = '''
void main()
{
  uint b = floatBitsToUint(data.w);
  uint oct = ((b >> 31u) << 23u) | (b & 0x7fffffu);
  vec2 e = vec2(float(oct >> 12u), float(oct & 0xfffu)) / 4095.0 * 2.0 - 1.0;
  vec3 n = vec3(e, 1.0 - abs(e.x) - abs(e.y));
  if (n.z < 0.0) {
    n.xy = (1.0 - abs(n.yx)) * vec2(n.x >= 0.0 ? 1.0 : -1.0, n.y >= 0.0 ? 1.0 : -1.0);
  }
  nor = vec3(dot(row0.xyz, n), dot(row1.xyz, n), dot(row2.xyz, n));
  mask = (float((b >> 23u) & 0xffu) - 1.0) / 253.0;
  tone = TINT;
  gl_Position = mvp * vec4(data.xyz, 1.0);
}
'''
# The lights of Blender's Solid shading, as its Workbench engine uses them (see lights).
# light.v: 0 ambient, w: 1 for flat; 1 roughness, metallic, highlights; then per light: direction and wrap, diffuse, specular.
LIGHTS = 'struct NSLights { vec4 v[14]; };'
POINTS = f'struct NSPoints {{ vec4 v[{SLICE}]; }};'
TINTS = f'struct NSTints {{ uvec4 v[{SLICE}]; }};'
FETCH = f'''
vec4 fetch_point(int i)
{{
  return i < {SLICE} ? points0.v[i] : i < {2 * SLICE} ? points1.v[i - {SLICE}] : points2.v[i - {2 * SLICE}];
}}
'''
FRAG = '''
void main()
{
  vec3 n = normalize(nor);
  if (!gl_FrontFacing) {
    n = -n;
  }
  vec3 base = color.rgb;
  vec3 c = base;
  if (light.v[0].w < 0.5) {
    float rough = light.v[1].x, metal = light.v[1].y;
    vec3 dif = light.v[0].rgb, spec = light.v[0].rgb;
    vec3 f0 = light.v[1].z > 0.5 ? mix(vec3(0.05), base, metal) : vec3(0.0);
    for (int i = 0; i < 4; i++) {
      vec4 l = light.v[2 + i * 3];
      float nl = dot(l.xyz, n);
      dif += clamp((nl + l.w) / ((l.w + 1.0) * (l.w + 1.0)), 0.0, 1.0) * light.v[3 + i * 3].rgb;
      float shine = exp2(10.0 * (1.0 - rough) * (1.0 - l.w) + 1.0);
      float a = clamp(dot(normalize(l.xyz + vec3(0.0, 0.0, 1.0)), n), 0.0, 1.0);
      spec += pow(a, shine) * clamp(nl, 0.0, 1.0) * (shine * 0.125 + 1.0) * light.v[4 + i * 3].rgb;
    }
    float lost = dot(f0, vec3(0.33333));
    c = dif * (light.v[1].z > 0.5 ? mix(base, vec3(0.0), metal) : base) * (1.0 - lost) + spec * f0;
  }
  c *= mix(1.0, 0.22, clamp(mask, 0.0, 1.0));
  c *= pow(mix(vec3(1.0), tone.rgb, color.a), vec3(2.2));  // Blender multiplies what is on the screen by the color
  out_color = vec4(c, 1.0);
}
'''

# tone: pixels between the lines at a distance of 1, and that distance. Lines fade where they come too close, also on
# faces seen from the side. 4: WIRE_FAR in engine.cpp.
WIRE = '''
void main()
{
  float gap = tone.x / tone.y * abs(normalize(nor).z);
  out_color = vec4(color.rgb, color.a * smoothstep(4.0, 10.0, gap));
}
'''

# Booleans that are not applied yet. cuts.v: 0 their number; 1 to 3: from the sculpt to its texture; then seven for each: three from the
# sculpt to the texture of the cutter, the operation (preview.OPS) with the depth of an inset, and three from the cutter to the
# sculpt. What is drawn is in row0.w, see Renderer.part. in_result: is a point there
# inside the result, taken a little inside or outside the surface it lies on? Only where both differ is that surface seen.
MOST_CUTS = 32
CUTS = f'struct NSCuts {{ vec4 v[{4 + 7 * MOST_CUTS}]; }};'
CUT = '''
float cutter_at(int k, vec3 p)
{
  int i = 4 + 7 * k;
  vec3 t = vec3(dot(cuts.v[i], vec4(p, 1.0)), dot(cuts.v[i + 1], vec4(p, 1.0)), dot(cuts.v[i + 2], vec4(p, 1.0)));
  if (any(lessThan(t, vec3(0.0))) || any(greaterThan(t, vec3(1.0)))) {
    return 1.0;
  }
  ivec3 n = textureSize(field_cuts, 0);
  float rim = 0.5 / float(n.x);
  t.z = (clamp(t.z, rim, 1.0 - rim) + float(k)) * float(n.x) / float(n.z);
  return textureLod(field_cuts, t, 0.0).r;
}
float sculpt_at(vec3 p)
{
  vec3 t = vec3(dot(cuts.v[1], vec4(p, 1.0)), dot(cuts.v[2], vec4(p, 1.0)), dot(cuts.v[3], vec4(p, 1.0)));
  if (any(lessThan(t, vec3(0.0))) || any(greaterThan(t, vec3(1.0)))) {
    return 1e9;
  }
  return textureLod(field_sculpt, t, 0.0).r;
}
/* Whether the surface at p belongs to the result: 1 when it faces the same way there, -1 when it is turned around, 0 when not.
   sliced: whether p lies in what a slice cuts off. */
int in_result(vec3 p, out bool sliced)
{
  int part = int(floor(row0.w + 0.5));
  bool sunk = part < 0;
  float sink = sunk ? cuts.v[7 - 7 * (part + 1)].y : 0.0;
  float s = part > 0 ? sculpt_at(p) : 0.0;
  /* Cutters reach a little past the surface of the sculpt, or pixels between the two stay empty. */
  float more = cuts.v[0].z;
  float edge = part > 0 && int(cuts.v[7 * part].x + 0.5) == 0 ? -more : more;
  bvec2 r = part == 0 ? bvec2(true, false) : sunk ? bvec2(true) : bvec2(s < edge);
  sliced = false;
  for (int k = 0; k < int(cuts.v[0].x); k++) {
    int op = int(cuts.v[7 + 7 * k].x + 0.5);
    float depth = cuts.v[7 + 7 * k].y;
    bvec2 c = k == part - 1 ? bvec2(true, false) : bvec2(cutter_at(k, p) < 0.0);
    if (op == 0) {
      r = bvec2(r.x || c.x, r.y || c.y);
    }
    else if (op == 1) {
      r = bvec2(r.x && !c.x, r.y && !c.y);
    }
    else if (op == 2) {
      r = bvec2(r.x && c.x, r.y && c.y);
    }
    else if (op == 3) {
      sliced = sliced || c.x;
    }
    else {
      /* Above the floor of the inset: at the floor that is what differs, elsewhere the depth tells. */
      bvec2 above = k == -part - 1 ? bvec2(false, true) : bvec2((sunk ? -sink : s) > -depth - (sunk ? 0.0 : more));
      r = bvec2(r.x && !(c.x && above.x), r.y && !(c.y && above.y));
    }
  }
  return int(r.x) - int(r.y);
}
'''
CUT_AWAY = '''  bool sliced;
  int way = in_result(place, sliced);
  if (way == 0) {
    discard;
  }
'''
# The coarse wireframe of a dense cutter: only outside the sculpt, inside it the cut is to be seen.
CAGE = '''
void main()
{
  if (sculpt_at(place) < 0.0) {
    discard;
  }
  out_color = vec4(color.rgb, color.a * mix(1.0, 0.2, mask));
}
'''
# Its lines as strips of two triangles, which are the same on every graphics card. row1: size of the region, width of the lines, in pixels.
# row2: the camera, or with w 0 the way to it, from the cutter.
CAGE_VERT = '''
void main()
{
  int i = 8 + 7 * (int(floor(row0.w + 0.5)) - 1);
  vec4 p = vec4(pos, 1.0);
  place = vec3(dot(cuts.v[i], p), dot(cuts.v[i + 1], p), dot(cuts.v[i + 2], p));
  nor = vec3(0.0);
  mask = dot(normal, row2.xyz - pos * row2.w) < 0.0 ? 1.0 : 0.0;  // on the far side
  tone = vec4(1.0);
  vec4 a = mvp * p, b = mvp * vec4(other, 1.0);
  vec2 d = (b.xy / max(b.w, 1e-6) - a.xy / max(a.w, 1e-6)) * row1.xy;
  d = length(d) > 1e-6 ? normalize(d) : vec2(1.0, 0.0);
  gl_Position = a + vec4(vec2(-d.y, d.x) / row1.xy * row1.z * side * a.w, 0.0, 0.0);
}
'''
# A cutter. row1.w: -1 when it is mirrored, row2.w: when its faces look inwards on the screen, for whichever reason. The rim that
# reaches past the sculpt is not to be seen from behind.
FACING = '''  if ((gl_FrontFacing == (row2.w > 0.0)) != (way > 0)) {
    discard;
  }
'''
CUTTER_VERT = '''
void main()
{
  nor = vec3(dot(row0.xyz, normal), dot(row1.xyz, normal), dot(row2.xyz, normal));
  mask = 0.0;
  tone = vec4(1.0);
  int i = 8 + 7 * (int(floor(row0.w + 0.5)) - 1);
  vec4 p = vec4(pos, 1.0);
  place = vec3(dot(cuts.v[i], p), dot(cuts.v[i + 1], p), dot(cuts.v[i + 2], p));
  gl_Position = mvp * vec4(pos, 1.0);
}
'''


def lights(shading, material):
    """What the shader needs to light the sculpt as Solid shading does."""
    v = np.zeros((14, 4), np.float32)
    v[0, 3] = shading.light == 'FLAT'
    v[1, 0], v[1, 1] = (material.roughness ** 0.5, material.metallic) if material and shading.color_type == 'MATERIAL' else (0.4 ** 0.5, 0)
    v[1, 2] = shading.show_specular_highlight
    studio = shading.selected_studio_light if shading.light == 'STUDIO' else None
    if studio is None:  # a matcap: the lights from the preferences instead
        import bpy
        studio = bpy.context.preferences.system
    v[0, :3] = studio.light_ambient
    for i, l in enumerate(studio.solid_lights):
        if l.use and i < 4:
            v[2 + i * 3] = *l.direction, l.smooth
            v[3 + i * 3, :3], v[4 + i * 3, :3] = l.diffuse_color, l.specular_color
    return v


def points_format():
    global _format
    if _format is None:
        _format = gpu.types.GPUVertFormat()
        _format.attr_add(id='data', comp_type='F32', len=4, fetch_mode='FLOAT')
    return _format


def shader(kind='SCULPT', source='VBO', cut=False):
    """cut: with booleans that are not applied yet. CUTTER: only so, their objects."""
    if (kind, source, cut) not in _shaders:
        info = gpu.types.GPUShaderCreateInfo()
        info.push_constant('MAT4', 'mvp')
        for r in ('row0', 'row1', 'row2', 'color'):
            info.push_constant('VEC4', r)
        wire, ubo, native = kind == 'WIRE', source == 'UBO', source == 'ENGINE'
        types = CUTS if cut else ''
        cutter = kind in {'CUTTER', 'CAGE'}
        if wire:
            info.push_constant('FLOAT', 'pull')
        if wire and not native:
            info.push_constant('FLOAT', 'gap')
        if cut:
            info.uniform_buf(2 + SLICES, 'NSCuts', 'cuts')
            info.sampler(0, 'FLOAT_3D', 'field_sculpt')
            info.sampler(1, 'FLOAT_3D', 'field_cuts')
        if kind in {'SCULPT', 'GROUPS', 'CUTTER'}:
            types += LIGHTS
            info.uniform_buf(0, 'NSLights', 'light')
        if cutter:
            info.vertex_in(0, 'VEC3', 'pos')
            info.vertex_in(1, 'VEC3', 'normal' if kind == 'CUTTER' else 'other')
            if kind == 'CAGE':
                info.vertex_in(2, 'FLOAT', 'side')
                info.vertex_in(3, 'VEC3', 'normal')
        else:
            info.vertex_in(0, *(('FLOAT', 'unused') if ubo else ('VEC4', 'data')))
        if ubo:
            types += POINTS
            for i in range(SLICES):
                info.uniform_buf(1 + i, 'NSPoints', f'points{i}')
        tone = 'vec4(gap)' if wire else 'vec4(1.0)'
        if native and kind in {'GROUPS', 'WIRE'}:
            info.vertex_in(1, 'VEC4', 'tint')
            tone = 'tint'
        elif kind == 'GROUPS':
            types += TINTS
            info.uniform_buf(1 + SLICES, 'NSTints', 'tints')
            tone = 'unpackUnorm4x8(tints.v[gl_VertexID >> 2][gl_VertexID & 3])'
        if types:
            info.typedef_source(types)  # a second call would replace the first
        io = gpu.types.GPUStageInterfaceInfo('native_sculpt_iface')
        io.smooth('VEC3', 'nor')
        io.smooth('FLOAT', 'mask')
        io.smooth('VEC4', 'tone')
        if cut:
            io.smooth('VEC3', 'place')
        info.vertex_out(io)
        info.fragment_out(0, 'VEC4', 'out_color')
        vert = VERT.replace('TINT', tone)
        if ubo:
            vert = FETCH + vert.replace('{\n  uint b', '{\n  vec4 data = fetch_point(gl_VertexID);\n  uint b')
        if wire:  # towards the camera, clear of the faces beside the line
            vert = vert.replace('vec4(data.xyz, 1.0);', 'vec4(data.xyz, 1.0);\n  gl_Position.z += pull;\n  tone.y = gl_Position.w;')
        frag = 'void main()\n{\n  out_color = vec4(color.rgb, 1.0);\n}' if kind == 'SHADE' else WIRE if wire else FRAG
        if cut:
            vert = vert.replace('mvp * vec4(data.xyz, 1.0)', 'mvp * vec4(place, 1.0)').replace(
                '  gl_Position = ', '  int part = int(floor(row0.w + 0.5));\n  place = data.xyz - (part < 0 ? n * cuts.v[7 - 7 * (part + 1)].y : vec3(0.0));\n  gl_Position = ', 1)
            frag = CUT + frag.replace('{\n', '{\n' + CUT_AWAY, 1).replace(
                '  vec3 c = base;', '  if (sliced) {\n    base = mix(base, vec3(0.9, 0.35, 0.05), 0.45);\n  }\n  vec3 c = base;')
        if cutter:
            vert, frag = (CAGE_VERT, CUT + CAGE) if kind == 'CAGE' else (CUTTER_VERT, frag.replace(CUT_AWAY, CUT_AWAY + FACING).replace('!gl_FrontFacing', 'gl_FrontFacing != (row1.w > 0.0)'))
        info.vertex_source(vert)
        info.fragment_source(frag)
        _shaders[kind, source, cut] = gpu.shader.create_from_info(info)
    return _shaders[kind, source, cut]


def camera(persp, view):
    """Where the camera is, or with 0 at the end the way to it, for something that `view` brings into its space."""
    inv = view.inverted_safe()
    return (*inv.translation, 1.0) if persp[3][:3] != (0.0, 0.0, 0.0) else (*inv.to_3x3().col[2].normalized(), 0.0)


def block(path, size, depth):
    """Only sets the depth, 0 nearest to 1 farthest, where a round brush went over the screen. path: see Engine.swath."""
    t = np.linspace(0, 2 * np.pi, 49, dtype=np.float32)
    ring = np.stack([np.cos(t), np.sin(t)], -1)
    tris = []
    for p, r in ((path[:, :2], path[:, 2]), (path[:, 3:5], path[:, 5])):
        c = np.repeat(p[:, None], 48, 1)
        o = p[:, None] + ring * r[:, None, None]
        tris.append(np.stack([c, o[:, :-1], o[:, 1:]], 2).reshape(-1, 2))
    a, b, ra, rb = path[:, :2], path[:, 3:5], path[:, 2:3], path[:, 5:6]
    d = b - a
    n = np.stack([-d[:, 1], d[:, 0]], -1) / np.maximum(1e-6, np.linalg.norm(d, axis=1))[:, None]
    q = [a + n * ra, a - n * ra, b - n * rb, b + n * rb]
    tris.append(np.stack([q[0], q[1], q[2], q[0], q[2], q[3]], 1).reshape(-1, 2))
    p = np.concatenate(tris)
    p = np.concatenate([p / np.array(size, np.float32) * 2 - 1, np.full((len(p), 1), depth * 2 - 1, np.float32)], 1).astype(np.float32)
    sh = gpu.shader.from_builtin('UNIFORM_COLOR')
    sh.bind()
    sh.uniform_float('color', (0, 0, 0, 1))
    batch = batch_for_shader(sh, 'TRIS', {'pos': p})
    gpu.state.depth_test_set('ALWAYS')
    gpu.state.depth_mask_set(True)
    gpu.state.face_culling_set('NONE')
    gpu.state.color_mask_set(False, False, False, False)
    with gpu.matrix.push_pop(), gpu.matrix.push_pop_projection():
        gpu.matrix.load_identity()
        gpu.matrix.load_projection_matrix(Matrix.Identity(4))
        batch.draw(sh)
    gpu.state.color_mask_set(True, True, True, True)
    gpu.state.depth_mask_set(False)
    gpu.state.depth_test_set('NONE')


class LevelBuffers:
    """GPU data of one subdivision level: vertices per chunk, index buffers per detail."""

    def __init__(self, eng):
        self.counts = eng.chunk_sizes()
        n = len(self.counts)
        self.index = []
        for lod in range(eng.lods()):
            tris, k = eng.chunk_tris(lod)
            off = np.concatenate([[0], np.cumsum(k)]).tolist()
            self.index.append([gpu.types.GPUIndexBuf(type='TRIS', seq=tris[off[i]:off[i + 1]]) for i in range(n)])
        self.batches = [[None] * n for _ in self.index]
        self.created = np.zeros(n, bool)     # it had a vertex buffer
        self.vbos = [None] * n               # vertex buffer that the batches of a chunk use
        self.ubos = [None] * n               # uniform buffers with its vertices. Kept while it has a vertex buffer again
        self.hot = np.zeros(n, bool)         # it is drawn from those
        self.tints = [None] * n              # uniform buffer with its polygroup colors, which are kept in
        self.own_tints = [None] * n          #   its own one, or in one of Renderer.solid
        self.colored, self.tint_serial = np.zeros(n, bool), 0  # which are up to date
        self.serial, self.partly = 0, {}     # batches of partly hidden chunks
        self.pending = np.ones(n, bool)      # vertices changed since the last upload
        self.wires, self.wire_serial = {}, 0  # per chunk: level and batches of its lines


class Renderer:
    def __init__(self, eng):
        self.eng = eng
        self.levels = {}
        self.stack = eng.info['stack']
        self.stage = np.empty((0, 4), np.float32)
        self.uploaded = 0
        self.spare = SPARE  # chunks out of view to upload per redraw; 0 while a stroke needs the time
        self.waiting = 0
        self.lines = 0  # of the wireframe, in the last redraw
        self.native = gpu.platform.backend_type_get() == 'OPENGL'  # the engine draws by itself
        self.probe = {}
        self.lit = self.light = None  # values and buffer of the lights
        self.values = {}  # for the shaders, whichever are needed
        self.preview, self.part = None, 0  # booleans to show. Being drawn: 0 the sculpt, k the k-th cutter, -k the
        # floor of the k-th one's inset, which is the sculpt sunk that deep
        self.blank = self.nothing = None
        self.reserve = {}  # size: unused uniform buffers
        self.solid = {}  # color: uniform buffer with only that, for all chunks in a single polygroup
        self.warm = gpu.types.GPUOffScreen(4, 4) if gpu.platform.backend_type_get() == 'VULKAN' else None

    def free(self):
        self.levels = {}
        self.warm, self.probe, self.reserve, self.solid = None, {}, {}, {}
        self.blank = self.nothing = None
        lib().ns_gl_free()

    def use(self, kind, source):
        """Bind a shader and give it the values of this redraw."""
        cut = self.preview is not None and kind != 'SHADE'
        sh = shader(kind, source, cut)
        sh.bind()
        for k, v in self.values.items():
            sh.uniform_float(k, (*v[:3], self.part) if cut and k == 'row0' else v)
        if cut:
            self.preview.bind(sh)
        if kind in {'SCULPT', 'GROUPS', 'CUTTER'}:
            sh.uniform_block('light', self.light)
        return sh

    def drop_level(self, level):
        """Forget cached topology, after levels were deleted or created again."""
        for k in [k for k in self.levels if k >= level]:
            del self.levels[k]

    def update(self):
        """Bring normals and bounds up to date and note which chunks need an upload."""
        if self.native:
            self.eng.refresh()
            return None
        info = self.eng.info
        if info['stack'] != self.stack:
            self.levels, self.stack = {}, info['stack']
        b = self.levels.get(info['level'])
        if b is None or len(b.counts) != info['chunks']:
            b = self.levels[info['level']] = LevelBuffers(self.eng)
        b.pending[self.eng.update_draw(info['chunks'])] = True
        return b

    def upload(self, b, chunks):
        self.uploaded = len(chunks)
        few = b.counts[chunks] <= SLICE * SLICES if len(chunks) <= FEW else np.zeros(len(chunks), bool)
        if few.any():
            self.change(b, chunks[few])
        if not few.all():
            self.create(b, chunks[~few])

    def change(self, b, chunks):
        """Put the vertices into uniform buffers."""
        if self.blank is None:  # a batch needs a vertex buffer
            f = gpu.types.GPUVertFormat()
            f.attr_add(id='unused', comp_type='F32', len=1, fetch_mode='FLOAT')
            self.blank = gpu.types.GPUVertBuf(f, SLICE * SLICES)
            self.blank.attr_fill('unused', np.zeros(SLICE * SLICES, np.float32))
            self.nothing = gpu.types.GPUUniformBuf(gpu.types.Buffer('FLOAT', (1, 4)))
        cnt = b.counts[chunks]
        off = np.concatenate([[0], np.cumsum(cnt)]).astype(np.int64)
        stage = self.room(int(off[-1]))
        self.eng.fill_verts(chunks, off[:-1], stage)
        for c, o, k in zip(chunks.tolist(), off.tolist(), cnt.tolist()):
            b.ubos[c] = self.put(b.ubos[c], stage, o, k)
            if not b.hot[c]:
                b.hot[c] = True
                self.batches(b, c, self.blank)

    @staticmethod
    def sizes(rows):
        """Of the uniform buffers for that many rows of 16 bytes. Few different ones, so that any chunk can use those in reserve."""
        return [SLICE] * (rows // SLICE) + [-(-(rows % SLICE) // 1024) * 1024] * (rows % SLICE > 0)

    def put(self, old, stage, at, rows):
        """Update uniform buffers with these rows of the stage, or get new ones."""
        out = []
        for i, n in enumerate(self.sizes(rows)):
            data = gpu.types.Buffer('FLOAT', (n, 4), stage[at + i * SLICE:at + i * SLICE + n])
            if old:
                u = old[i]
            elif self.reserve.get(n):
                u = self.reserve[n].pop()
            else:
                out.append(gpu.types.GPUUniformBuf(data))
                continue
            u.update(data)
            out.append(u)
        return out

    def stock(self, b, chunks):
        """Put uniform buffers for up to that many chunks into reserve. Returns whether some are still missing."""
        cold = np.flatnonzero(~b.hot)
        want = {}
        for c in cold[np.linspace(0, len(cold) - 1, min(RESERVE, len(cold)), dtype=int)].tolist() if len(cold) else ():
            for n in self.sizes(int(b.counts[c])) if b.ubos[c] is None else ():
                want[n] = want.get(n, 0) + 1
        left = chunks * SLICES
        for n, k in want.items():
            have = self.reserve.setdefault(n, [])
            while len(have) < k:
                if not left:
                    return True
                u = gpu.types.GPUUniformBuf(gpu.types.Buffer('FLOAT', (n, 4)))
                u.update(gpu.types.Buffer('FLOAT', (n, 4)))  # only this gets the memory
                have.append(u)
                left -= 1
        return False

    def room(self, n):
        n += SLICE  # what fills up the last uniform buffer is read too
        if len(self.stage) < n:
            self.stage = np.zeros((n, 4), np.float32)
        return self.stage

    def batches(self, b, c, vbo):
        b.vbos[c] = vbo
        b.partly.pop(c, None)
        for ix, ba in zip(b.index, b.batches):
            ba[c] = gpu.types.GPUBatch(type='TRIS', buf=vbo, elem=ix[c])

    def color(self, b, vis):
        """Bring the polygroup colors of these chunks up to date."""
        serial, changed = self.eng.tint_state(len(b.counts))
        if serial != b.tint_serial:
            b.tint_serial, changed = serial, np.arange(len(b.counts))
        if len(changed):
            # Most chunks are in a single polygroup, which takes no upload. So this is quick for all of them.
            b.colored[changed] = False
            solid, colors = self.eng.solid_tints(changed)
            for c, k in zip(changed[solid].tolist(), colors[solid].tolist()):
                if k not in self.solid and len(self.solid) < 500:
                    rows = np.full((SLICE, 4), k, np.uint32).view(np.float32)
                    self.solid[k] = gpu.types.GPUUniformBuf(gpu.types.Buffer('FLOAT', (SLICE, 4), rows))
                if k in self.solid:
                    b.tints[c], b.colored[c] = self.solid[k], True
        more = ~b.colored & (b.counts <= SLICE * 4)
        need = vis[more[vis]]
        more[need] = False
        more = np.flatnonzero(more)  # out of view: some of them as well, when there is time
        self.waiting += max(0, len(more) - self.spare)
        need = np.concatenate([need, more[:self.spare]])
        b.colored[need] = True
        for a in range(0, len(need), 256):
            part = need[a:a + 256]
            rows = (b.counts[part] + 3) // 4
            off = np.concatenate([[0], np.cumsum(rows)]).astype(np.int64)
            stage = self.room(int(off[-1]))
            self.eng.fill_tints(part, off[:-1] * 4, stage)
            for c, o, k in zip(part.tolist(), off.tolist(), rows.tolist()):
                b.own_tints[c] = self.put(b.own_tints[c], stage, o, k)
                b.tints[c] = b.own_tints[c][0]

    def pull(self, sh, b, c):
        """Give the shader the vertices of a chunk."""
        u = b.ubos[c]
        for i in range(SLICES):
            sh.uniform_block(f'points{i}', u[i] if i < len(u) else self.nothing)

    def create(self, b, chunks):
        cnt = b.counts[chunks]
        cum = np.concatenate([[0], np.cumsum(cnt)]).astype(np.int64)
        a = 0
        while a < len(chunks):
            e = max(a + 1, int(np.searchsorted(cum, cum[a] + (1 << 20), 'right')) - 1)
            total = int(cum[e] - cum[a])
            off, stage = cum[a:e] - cum[a], self.room(total)
            self.eng.fill_verts(chunks[a:e], off, stage)
            for c, o, k in zip(chunks[a:e].tolist(), off.tolist(), cnt[a:e].tolist()):
                vbo = gpu.types.GPUVertBuf(points_format(), k)
                vbo.attr_fill('data', stage[o:o + k])
                self.batches(b, c, vbo)
            a = e
        b.created[chunks], b.hot[chunks] = True, False
        if self.warm:
            # Vulkan uploads on first use, which would interrupt the viewport's render pass once
            # per buffer. Use them in a tiny pass first.
            with self.warm.bind():
                sh = self.use('SCULPT', 'VBO')
                for c in chunks.tolist():
                    b.batches[-1][c].draw(sh)

    def use_lights(self, v):
        if self.lit is None or not np.array_equal(v, self.lit):
            self.lit, self.light = v, gpu.types.GPUUniformBuf(gpu.types.Buffer('FLOAT', v.size, v.ravel().tolist()))

    def draw(self, persp, view, world, color, size, groups=0.0, wire=None):
        """persp, view: Blender matrices of the region. world: object matrix. size: region pixels. groups: opacity of the face sets.
        wire: color and opacity of the wireframe."""
        opacity, groups = groups, groups > 0 and bool(self.eng.info['grouped'])
        kind = 'GROUPS' if groups else 'SCULPT'
        mvp = persp @ world
        nm = (view.to_3x3() @ world.to_3x3().inverted_safe().transposed())
        cam = camera(persp, view @ world)
        gpu.state.depth_test_set('LESS_EQUAL')
        gpu.state.depth_mask_set(True)
        gpu.state.face_culling_set('NONE')
        gpu.state.blend_set('NONE')
        rows = {f'row{i}': (*nm[i], 0.0) for i in range(3)}
        self.values = {'mvp': mvp, **rows, 'color': (*color, opacity if groups else 0.0)}
        if not (self.native and self.draw_native(kind, mvp, cam, size)):
            self.draw_batches(kind, mvp, cam, size)
        if self.preview:
            self.draw_preview(kind, persp, view, world, mvp, cam, size)
        gpu.state.depth_mask_set(False)
        self.lines = self.draw_wire(mvp, rows, cam, size, wire) if wire and wire[3] > 0 else 0
        gpu.state.depth_test_set('NONE')

    def draw_preview(self, kind, persp, view, world, mvp, cam, size):
        """The rest of what the booleans will leave: floors of insets, and surfaces of the cutters."""
        values, kept = self.values, (self.uploaded, self.waiting, self.spare)
        self.spare = 0
        try:
            for self.part in self.preview.floors():
                if not (self.native and self.draw_native(kind, mvp, cam, size)):
                    self.draw_batches(kind, mvp, cam, size)
            for k, m, cutter in self.preview.surfaces():
                nm = view.to_3x3() @ m.to_3x3().inverted_safe().transposed()
                self.part = k
                turn = -1.0 if m.determinant() < 0 else 1.0
                self.values = {'mvp': persp @ m, 'color': (*values['color'][:3], 0.0),
                               **{f'row{i}': (*nm[i], turn * (cutter.way if i == 2 else 1)) for i in range(3)}}
                cutter.draw(self.use('CUTTER', 'VBO'))
        finally:
            self.values, self.part = values, 0
            self.uploaded, self.waiting, self.spare = kept

    def draw_cages(self, persp, view, size, width, colors):
        """colors: gives the one for an object that is to be shown, or None."""
        gpu.state.depth_test_set('LESS_EQUAL')
        gpu.state.depth_mask_set(False)
        gpu.state.blend_set('ALPHA')
        gpu.state.face_culling_set('NONE')
        try:
            for self.part, o, cutter in self.preview.cages():
                color = colors(o)
                if color:
                    self.values = {'mvp': persp @ o.matrix_world, 'color': color, 'row0': (0.0,) * 4, 'row1': (*size, width, 0.0), 'row2': camera(persp, view @ o.matrix_world)}
                    cutter.draw_cage(self.use('CAGE', 'VBO'))
        finally:
            self.part = 0
            gpu.state.blend_set('NONE')
            gpu.state.depth_test_set('NONE')

    def draw_wire(self, mvp, rows, cam, size, color):
        """Only the lines there is room for, see ns_gl_wire. Uses the vertices that were just drawn."""
        # Two pixels towards the camera. In clip space that is the same change of depth everywhere.
        pull = 4 / (size[1] * max(mvp[1].xyz.length, 1e-20)) * (mvp[3].xyz.length if cam[3] else 1) * (mvp @ Vector(cam)).z
        gpu.state.blend_set('ALPHA')
        gpu.state.line_width_set(1)
        self.values = {'mvp': mvp, **rows, 'color': color, 'pull': pull}
        try:
            if self.native:
                self.apply(self.use('WIRE', 'ENGINE'), True)
                return self.eng.gl_wire(mvp, cam, *size)
            return self.wire_batches(mvp, cam, size)
        finally:
            gpu.state.blend_set('NONE')

    def wire_batches(self, mvp, cam, size):
        b = self.levels[self.eng.info['level']]
        serial, _ = self.eng.hide_state(len(b.counts))
        if serial != b.wire_serial or len(b.wires) > 4000:
            b.wires, b.wire_serial = {}, serial
        total = 0
        chunks, levels, gaps = self.eng.wire(mvp, cam, *size, len(b.counts))
        for hot in (False, True):
            on = b.hot[chunks] == hot
            if not on.any():
                continue
            sh = self.use('WIRE', 'UBO' if hot else 'VBO')
            for c, k, gap in zip(chunks[on].tolist(), levels[on].tolist(), gaps[on].tolist()):
                if b.vbos[c] is None:
                    continue
                w = b.wires.get(c)
                if w is None or w[0] != k or w[1] is not b.vbos[c]:
                    parts = w[2] if w and w[0] == k else [
                        (gpu.types.GPUIndexBuf(type='LINES', seq=x), len(x)) if len(x) else None for x in self.eng.wire_lines(c, k)]
                    w = b.wires[c] = k, b.vbos[c], parts, [
                        p and gpu.types.GPUBatch(type='LINES', buf=b.vbos[c], elem=p[0]) for p in parts]
                if hot:
                    self.pull(sh, b, c)
                for i, (part, batch) in enumerate(zip(w[2], w[3])):
                    if part:
                        sh.uniform_float('gap', gap * 2 ** (k + len(w[2]) - 1 - i))
                        batch.draw(sh)
                        total += part[1]
        return total

    def silhouette(self, persp, world, view, box, color, back):
        """Draw the sculpt in one color into a part of the region: x, y, width, height."""
        mvp, cam = persp @ world, camera(persp, view @ world)
        old = gpu.state.viewport_get()
        gpu.state.depth_test_set('NONE')
        gpu.state.depth_mask_set(False)
        gpu.state.face_culling_set('NONE')
        gpu.state.blend_set('NONE')
        try:
            gpu.state.viewport_set(*box)
            sh = shader('SHADE', 'ENGINE' if self.native else 'VBO')
            sh.bind()
            quad = np.array([(-1, -1, 0, 0), (1, -1, 0, 0), (1, 1, 0, 0), (-1, -1, 0, 0), (1, 1, 0, 0), (-1, 1, 0, 0)], np.float32)
            vbo = gpu.types.GPUVertBuf(points_format(), 6)
            vbo.attr_fill('data', quad)
            sh.uniform_float('mvp', Matrix.Identity(4))
            sh.uniform_float('color', (*back, 1.0))
            gpu.types.GPUBatch(type='TRIS', buf=vbo).draw(sh)
            self.values = {'mvp': mvp, 'color': (*color, 1.0)}
            kept = self.uploaded, self.waiting, self.spare
            self.spare = 0
            if not (self.native and self.draw_native('SHADE', mvp, cam, box[2:])):
                self.draw_batches('SHADE', mvp, cam, box[2:], box)
            self.uploaded, self.waiting, self.spare = kept
        finally:
            gpu.state.viewport_set(*old)

    def apply(self, sh, second):
        """Blender applies shader, framebuffer and state only when something is drawn with it, so draw a triangle
        without area. second: the shader has attribute 1."""
        if second not in self.probe:
            f = points_format()
            if second:
                f = gpu.types.GPUVertFormat()
                for name in ('data', 'tint'):
                    f.attr_add(id=name, comp_type='F32', len=4, fetch_mode='FLOAT')
            vbo = gpu.types.GPUVertBuf(f, 3)
            for name in ('data', 'tint')[:1 + second]:
                vbo.attr_fill(name, np.zeros((3, 4), np.float32))
            self.probe[second] = gpu.types.GPUBatch(type='TRIS', buf=vbo)
        self.probe[second].draw(sh)

    def draw_native(self, kind, mvp, cam, size):
        groups = kind == 'GROUPS'
        self.apply(self.use(kind, 'ENGINE'), groups)
        n, self.waiting = self.eng.gl_draw(mvp, cam, *size, self.spare, groups)
        if n < 0:
            print('NativeSculpt: drawing through Python instead:', lib().ns_error().decode() or 'OpenGL 4.5 is missing')
            self.native = False
            return False
        self.uploaded = n
        return True

    def draw_batches(self, kind, mvp, cam, size, box=None):
        """box: viewport to draw into, which drawing offscreen for an upload resets."""
        b = self.update()
        vis, lod = self.eng.visible(mvp, cam, *size, len(b.counts))
        need = vis[b.pending[vis]]
        self.waiting = 0
        if len(b.counts) <= WHOLE and not b.created.any() and not b.hot.any():
            self.uploaded = len(b.counts)
            self.create(b, np.arange(len(b.counts)))
            b.pending[:] = False
            if box:
                gpu.state.viewport_set(*box)
        elif len(need):
            self.upload(b, need)
            b.pending[need] = False
            if box:
                gpu.state.viewport_set(*box)
        else:
            self.uploaded = 0
        if not len(need):
            # Nothing to do for this view: bring the parts out of it up to date, so turning it is smooth.
            rest = np.flatnonzero(b.pending)
            self.waiting = max(0, len(rest) - self.spare // 2)
            rest = rest[:self.spare // 2]
            if len(rest):
                hot = b.hot[rest]
                if hot.any():
                    self.change(b, rest[hot])
                if not hot.all():
                    self.create(b, rest[~hot])
                b.pending[rest] = False
                if box:
                    gpu.state.viewport_set(*box)
            elif self.spare and self.stock(b, 16):
                self.waiting = 1
        if kind == 'GROUPS':
            self.color(b, vis)
        serial, state = self.eng.hide_state(len(b.counts))
        if serial != b.serial:
            b.serial, b.partly = serial, {}
        for hot in (False, True):
            on = b.hot[vis] == hot
            if not on.any():
                continue
            sh, tint = self.use(kind, 'UBO' if hot else 'VBO'), None
            for c, l in zip(vis[on].tolist(), lod[on].tolist()):
                if hot:
                    self.pull(sh, b, c)
                if kind == 'GROUPS' and b.tints[c] is not tint:
                    tint = b.tints[c]
                    sh.uniform_block('tints', tint)
                if state[c] == 1:
                    if c not in b.partly:
                        ix = gpu.types.GPUIndexBuf(type='TRIS', seq=self.eng.visible_tris(c))
                        b.partly[c] = gpu.types.GPUBatch(type='TRIS', buf=b.vbos[c], elem=ix)
                    b.partly[c].draw(sh)
                else:
                    b.batches[l][c].draw(sh)
