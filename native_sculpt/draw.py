# SPDX-License-Identifier: GPL-3.0-or-later
"""Chunked viewport drawing through Blender's gpu module."""
import gpu
import numpy as np

from .engine import lib

_shader = None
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
  gl_Position = mvp * vec4(data.xyz, 1.0);
}
'''
FRAG = '''
void main()
{
  vec3 n = normalize(nor);
  if (!gl_FrontFacing) {
    n = -n;
  }
  float key = max(dot(n, normalize(vec3(-0.45, 0.6, 0.65))), 0.0);
  float fill = max(dot(n, normalize(vec3(0.8, -0.1, 0.45))), 0.0);
  float h = max(dot(n, normalize(vec3(-0.25, 0.35, 1.0))), 0.0);
  // The overlay buffer is linear.
  vec3 base = pow(color.rgb, vec3(2.2));
  vec3 c = base * (0.10 + 1.05 * key + vec3(0.13, 0.17, 0.24) * fill) + 0.10 * pow(h, 20.0);
  c *= mix(0.45, 1.0, smoothstep(0.0, 0.6, n.z));
  c *= mix(1.0, 0.22, clamp(mask, 0.0, 1.0));
  out_color = vec4(c, 1.0);
}
'''


def shader():
    global _shader, _format
    if _shader is None:
        info = gpu.types.GPUShaderCreateInfo()
        info.push_constant('MAT4', 'mvp')
        for r in ('row0', 'row1', 'row2', 'color'):
            info.push_constant('VEC4', r)
        info.vertex_in(0, 'VEC4', 'data')
        io = gpu.types.GPUStageInterfaceInfo('native_sculpt_iface')
        io.smooth('VEC3', 'nor')
        io.smooth('FLOAT', 'mask')
        info.vertex_out(io)
        info.fragment_out(0, 'VEC4', 'out_color')
        info.vertex_source(VERT)
        info.fragment_source(FRAG)
        _shader = gpu.shader.create_from_info(info)
        _format = gpu.types.GPUVertFormat()
        _format.attr_add(id='data', comp_type='F32', len=4, fetch_mode='FLOAT')
    return _shader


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


class Renderer:
    def __init__(self, eng):
        self.eng = eng
        self.levels = {}
        self.stack = eng.info['stack']
        self.stage = np.empty((0, 4), np.float32)
        self.uploaded = 0
        self.spare = SPARE  # chunks out of view to upload per redraw; 0 while a stroke needs the time
        self.waiting = 0
        self.native = gpu.platform.backend_type_get() == 'OPENGL'  # the engine draws by itself
        self.probe = None
        self.warm = None
        if gpu.platform.backend_type_get() == 'VULKAN':
            self.warm = gpu.types.GPUOffScreen(4, 4)
            self.warm_data = np.zeros((300000, 4), np.float32)
            self.warm_index = gpu.types.GPUIndexBuf(type='TRIS', seq=np.zeros((1, 3), np.int32))
            self.warm_ring = []

    def free(self):
        self.levels = {}
        self.warm = self.probe = None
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
                for c in chunks.tolist():
                    b.batches[-1][c].draw(sh)

    def draw(self, persp, view, world, color, size):
        """persp, view: Blender matrices of the region. world: object matrix. size: region pixels."""
        sh = shader()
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
        sh.uniform_float('color', (*color, 1.0))
        if not (self.native and self.draw_native(sh, mvp, cam, size)):
            self.draw_batches(sh, mvp, cam, size)
        gpu.state.depth_mask_set(False)
        gpu.state.depth_test_set('NONE')

    def draw_native(self, sh, mvp, cam, size):
        if self.probe is None:
            vbo = gpu.types.GPUVertBuf(_format, 3)
            vbo.attr_fill('data', np.zeros((3, 4), np.float32))
            self.probe = gpu.types.GPUBatch(type='TRIS', buf=vbo)
        # Blender applies shader, framebuffer and state only when something is drawn with it, so draw
        # a triangle without area first.
        self.probe.draw(sh)
        n, self.waiting = self.eng.gl_draw(mvp, cam, *size, self.spare)
        if n < 0:
            print('NativeSculpt: drawing through Python instead:', lib().ns_error().decode() or 'OpenGL 4.5 is missing')
            self.native = False
            return False
        self.uploaded = n
        return True

    def draw_batches(self, sh, mvp, cam, size):
        b = self.update()
        if self.warm:
            self.keep_warm()
            sh.bind()
        vis, lod = self.eng.visible(mvp, cam, *size, len(b.counts))
        need = vis[b.pending[vis]]
        if len(need):
            self.upload(b, need)
            b.pending[need] = False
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
