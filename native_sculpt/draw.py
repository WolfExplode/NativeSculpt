# SPDX-License-Identifier: GPL-3.0-or-later
"""Chunked viewport drawing through Blender's gpu module."""
import gpu
import numpy as np
from mathutils import Matrix, Vector

from .engine import lib

_shaders = {}  # SCULPT; GROUPS: with polygroup colors; SHADE: all black; WIRE, WIRE_PY: lines, drawn by the engine or here
_format = None
SPARE = 256  # about 34 MB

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


def shader(kind='SCULPT'):
    global _format
    if kind not in _shaders:
        info = gpu.types.GPUShaderCreateInfo()
        info.push_constant('MAT4', 'mvp')
        for r in ('row0', 'row1', 'row2', 'color'):
            info.push_constant('VEC4', r)
        wire = kind.startswith('WIRE')
        if wire:
            info.push_constant('FLOAT', 'pull')
        if kind == 'WIRE_PY':
            info.push_constant('FLOAT', 'gap')
        if kind in {'SCULPT', 'GROUPS'}:
            info.typedef_source(LIGHTS)
            info.uniform_buf(0, 'NSLights', 'light')
        info.vertex_in(0, 'VEC4', 'data')
        if kind in {'GROUPS', 'WIRE'}:
            info.vertex_in(1, 'VEC4', 'tint')
        io = gpu.types.GPUStageInterfaceInfo('native_sculpt_iface')
        io.smooth('VEC3', 'nor')
        io.smooth('FLOAT', 'mask')
        io.smooth('VEC4', 'tone')
        info.vertex_out(io)
        info.fragment_out(0, 'VEC4', 'out_color')
        vert = VERT.replace('TINT', {'GROUPS': 'tint', 'WIRE': 'tint', 'WIRE_PY': 'vec4(gap)'}.get(kind, 'vec4(1.0)'))
        if wire:  # towards the camera, clear of the faces beside the line
            vert = vert.replace('vec4(data.xyz, 1.0);', 'vec4(data.xyz, 1.0);\n  gl_Position.z += pull;\n  tone.y = gl_Position.w;')
        info.vertex_source(vert)
        info.fragment_source('void main() { out_color = vec4(color.rgb, 1.0); }' if kind == 'SHADE' else WIRE if wire else FRAG)
        _shaders[kind] = gpu.shader.create_from_info(info)
        _format = gpu.types.GPUVertFormat()
        _format.attr_add(id='data', comp_type='F32', len=4, fetch_mode='FLOAT')
    return _shaders[kind]


class LevelBuffers:
    """GPU data of one subdivision level: a vertex buffer per chunk, index buffers per detail."""

    def __init__(self, eng):
        self.counts = eng.chunk_sizes()
        n = len(self.counts)
        self.index = []
        for lod in range(eng.lods()):
            tris, k = eng.chunk_tris(lod)
            off = np.concatenate([[0], np.cumsum(k)]).tolist()
            self.index.append([gpu.types.GPUIndexBuf(type='TRIS', seq=tris[off[i]:off[i + 1]]) for i in range(n)])
        self.batches = [[None] * n for _ in self.index]
        self.created = np.zeros(n, bool)
        self.vbos = [None] * n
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
        self.warm = None
        if gpu.platform.backend_type_get() == 'VULKAN':
            self.warm = gpu.types.GPUOffScreen(4, 4)
            self.warm_data = np.zeros((300000, 4), np.float32)
            self.warm_index = gpu.types.GPUIndexBuf(type='TRIS', seq=np.zeros((1, 3), np.int32))
            self.warm_ring = []

    def free(self):
        self.levels = {}
        self.warm, self.probe = None, {}
        self.warm_ring = []
        lib().ns_gl_free()

    def keep_warm(self):
        """Vulkan only. Blender's backend gives upload memory back to the driver when it is idle, and
        getting it again costs 30-120 ms. Cycling a 5 MB buffer per redraw makes that rare."""
        sh = shader()
        vbo = gpu.types.GPUVertBuf(_format, len(self.warm_data))
        vbo.attr_fill('data', self.warm_data)
        batch = gpu.types.GPUBatch(type='TRIS', buf=vbo, elem=self.warm_index)
        with self.warm.bind():
            sh.bind()
            sh.uniform_block('light', self.light)
            batch.draw(sh)
        self.warm_ring = self.warm_ring[-11:] + [batch]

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
        self.create(b, chunks)

    def create(self, b, chunks):
        cnt = b.counts[chunks]
        cum = np.concatenate([[0], np.cumsum(cnt)]).astype(np.int64)
        VBO, Batch, a = gpu.types.GPUVertBuf, gpu.types.GPUBatch, 0
        while a < len(chunks):
            e = max(a + 1, int(np.searchsorted(cum, cum[a] + (1 << 20), 'right')) - 1)
            total = int(cum[e] - cum[a])
            if len(self.stage) < total:
                self.stage = np.empty((total, 4), np.float32)
            off, stage = cum[a:e] - cum[a], self.stage
            self.eng.fill_verts(chunks[a:e].copy(), off, stage)
            for c, o, k in zip(chunks[a:e].tolist(), off.tolist(), cnt[a:e].tolist()):
                vbo = VBO(_format, k)
                vbo.attr_fill('data', stage[o:o + k])
                b.vbos[c] = vbo
                b.partly.pop(c, None)
                for ix, ba in zip(b.index, b.batches):
                    ba[c] = Batch(type='TRIS', buf=vbo, elem=ix[c])
            a = e
        b.created[chunks] = True
        if self.warm:
            # Vulkan uploads on first use, which would interrupt the viewport's render pass once
            # per buffer. Use them in a tiny pass first.
            sh = shader()
            with self.warm.bind():
                sh.bind()
                sh.uniform_block('light', self.light)
                for c in chunks.tolist():
                    b.batches[-1][c].draw(sh)

    def use_lights(self, v):
        if self.lit is None or not np.array_equal(v, self.lit):
            self.lit, self.light = v, gpu.types.GPUUniformBuf(gpu.types.Buffer('FLOAT', v.size, v.ravel().tolist()))

    def draw(self, persp, view, world, color, size, groups=0.0, wire=None):
        """persp, view: Blender matrices of the region. world: object matrix. size: region pixels. groups: opacity of the face sets.
        wire: color and opacity of the wireframe."""
        opacity, groups = groups, groups > 0 and self.native and bool(self.eng.info['grouped'])
        sh = shader('GROUPS' if groups else 'SCULPT')
        mvp = persp @ world
        nm = (view.to_3x3() @ world.to_3x3().inverted_safe().transposed())
        inv = (view @ world).inverted_safe()
        cam = (*inv.translation, 1.0) if persp[3][:3] != (0.0, 0.0, 0.0) else (*inv.to_3x3().col[2].normalized(), 0.0)
        gpu.state.depth_test_set('LESS_EQUAL')
        gpu.state.depth_mask_set(True)
        gpu.state.face_culling_set('NONE')
        gpu.state.blend_set('NONE')
        sh.bind()
        sh.uniform_float('mvp', mvp)
        for i in range(3):
            sh.uniform_float(f'row{i}', (*nm[i], 0.0))
        sh.uniform_float('color', (*color, opacity if groups else 0.0))
        sh.uniform_block('light', self.light)
        if not (self.native and self.draw_native(sh, mvp, cam, size, groups)):
            sh = self.plain(sh, groups, mvp, nm, color)
            self.draw_batches(sh, mvp, cam, size)
        gpu.state.depth_mask_set(False)
        self.lines = self.draw_wire(mvp, nm, cam, size, wire) if wire and wire[3] > 0 else 0
        gpu.state.depth_test_set('NONE')

    def draw_wire(self, mvp, nm, cam, size, color):
        """Only the lines there is room for, see ns_gl_wire. Uses the vertices that were just drawn."""
        sh = shader('WIRE' if self.native else 'WIRE_PY')
        # Two pixels towards the camera. In clip space that is the same change of depth everywhere.
        pull = 4 / (size[1] * max(mvp[1].xyz.length, 1e-20)) * (mvp[3].xyz.length if cam[3] else 1) * (mvp @ Vector(cam)).z
        gpu.state.blend_set('ALPHA')
        gpu.state.line_width_set(1)
        sh.bind()
        sh.uniform_float('mvp', mvp)
        for i in range(3):
            sh.uniform_float(f'row{i}', (*nm[i], 0.0))
        sh.uniform_float('color', color)
        sh.uniform_float('pull', pull)
        try:
            if self.native:
                self.apply(sh, True)
                return self.eng.gl_wire(mvp, cam, *size)
            return self.wire_batches(sh, mvp, cam, size)
        finally:
            gpu.state.blend_set('NONE')

    def wire_batches(self, sh, mvp, cam, size):
        b = self.levels[self.eng.info['level']]
        serial, _ = self.eng.hide_state(len(b.counts))
        if serial != b.wire_serial or len(b.wires) > 4000:
            b.wires, b.wire_serial = {}, serial
        total = 0
        for c, k, gap in zip(*(a.tolist() for a in self.eng.wire(mvp, cam, *size, len(b.counts)))):
            if b.vbos[c] is None:
                continue
            w = b.wires.get(c)
            if w is None or w[0] != k or w[1] is not b.vbos[c]:
                parts = w[2] if w and w[0] == k else [
                    (gpu.types.GPUIndexBuf(type='LINES', seq=x), len(x)) if len(x) else None for x in self.eng.wire_lines(c, k)]
                w = b.wires[c] = k, b.vbos[c], parts, [
                    p and gpu.types.GPUBatch(type='LINES', buf=b.vbos[c], elem=p[0]) for p in parts]
            for i, (part, batch) in enumerate(zip(w[2], w[3])):
                if part:
                    sh.uniform_float('gap', gap * 2 ** (k + len(w[2]) - 1 - i))
                    batch.draw(sh)
                    total += part[1]
        return total

    def plain(self, sh, groups, mvp, nm, color):
        """The shader without polygroup colors, which only the engine can draw."""
        if not groups:
            return sh
        sh = shader()
        sh.bind()
        sh.uniform_float('mvp', mvp)
        for i in range(3):
            sh.uniform_float(f'row{i}', (*nm[i], 0.0))
        sh.uniform_float('color', (*color, 0.0))
        sh.uniform_block('light', self.light)
        return sh

    def silhouette(self, persp, world, view, box, color, back):
        """Draw the sculpt in one color into a part of the region: x, y, width, height."""
        mvp, inv = persp @ world, (view @ world).inverted_safe()
        cam = (*inv.translation, 1.0) if persp[3][:3] != (0.0, 0.0, 0.0) else (*inv.to_3x3().col[2].normalized(), 0.0)
        old = gpu.state.viewport_get()
        gpu.state.depth_test_set('NONE')
        gpu.state.depth_mask_set(False)
        gpu.state.face_culling_set('NONE')
        gpu.state.blend_set('NONE')
        sh = shader('SHADE')
        try:
            gpu.state.viewport_set(*box)
            sh.bind()
            quad = np.array([(-1, -1, 0, 0), (1, -1, 0, 0), (1, 1, 0, 0), (-1, -1, 0, 0), (1, 1, 0, 0), (-1, 1, 0, 0)], np.float32)
            vbo = gpu.types.GPUVertBuf(_format, 6)
            vbo.attr_fill('data', quad)
            sh.uniform_float('mvp', Matrix.Identity(4))
            sh.uniform_float('color', (*back, 1.0))
            gpu.types.GPUBatch(type='TRIS', buf=vbo).draw(sh)
            sh.uniform_float('mvp', mvp)
            sh.uniform_float('color', (*color, 1.0))
            kept = self.uploaded, self.waiting, self.spare
            self.spare = 0
            if not (self.native and self.draw_native(sh, mvp, cam, box[2:])):
                self.draw_batches(sh, mvp, cam, box[2:], box)
            self.uploaded, self.waiting, self.spare = kept
        finally:
            gpu.state.viewport_set(*old)

    def apply(self, sh, second):
        """Blender applies shader, framebuffer and state only when something is drawn with it, so draw a triangle
        without area. second: the shader has attribute 1."""
        if second not in self.probe:
            f = _format
            if second:
                f = gpu.types.GPUVertFormat()
                for name in ('data', 'tint'):
                    f.attr_add(id=name, comp_type='F32', len=4, fetch_mode='FLOAT')
            vbo = gpu.types.GPUVertBuf(f, 3)
            for name in ('data', 'tint')[:1 + second]:
                vbo.attr_fill(name, np.zeros((3, 4), np.float32))
            self.probe[second] = gpu.types.GPUBatch(type='TRIS', buf=vbo)
        self.probe[second].draw(sh)

    def draw_native(self, sh, mvp, cam, size, groups=False):
        self.apply(sh, groups)
        n, self.waiting = self.eng.gl_draw(mvp, cam, *size, self.spare, groups)
        if n < 0:
            print('NativeSculpt: drawing through Python instead:', lib().ns_error().decode() or 'OpenGL 4.5 is missing')
            self.native = False
            return False
        self.uploaded = n
        return True

    def draw_batches(self, sh, mvp, cam, size, box=None):
        """box: viewport to draw into, which drawing offscreen for an upload resets."""
        b = self.update()
        if self.warm and not box:
            self.keep_warm()
            sh.bind()
        vis, lod = self.eng.visible(mvp, cam, *size, len(b.counts))
        need = vis[b.pending[vis]]
        if len(need):
            self.upload(b, need)
            b.pending[need] = False
            if box:
                gpu.state.viewport_set(*box)
            sh.bind()
        else:
            self.uploaded = 0
        serial, state = self.eng.hide_state(len(b.counts))
        if serial != b.serial:
            b.serial, b.partly = serial, {}
        for c, l in zip(vis.tolist(), lod.tolist()):
            if state[c] == 1:
                if c not in b.partly:
                    ix = gpu.types.GPUIndexBuf(type='TRIS', seq=self.eng.visible_tris(c))
                    b.partly[c] = gpu.types.GPUBatch(type='TRIS', buf=b.vbos[c], elem=ix)
                b.partly[c].draw(sh)
            else:
                b.batches[l][c].draw(sh)
