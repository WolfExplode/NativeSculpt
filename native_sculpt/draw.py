# SPDX-License-Identifier: GPL-3.0-or-later
"""Chunked viewport drawing through Blender's gpu module."""
import gpu
import numpy as np

_shader = None
_format = None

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


class Renderer:
    """GPU buffers of a session. Index buffers are kept per level, vertex buffers per chunk."""

    def __init__(self, eng):
        self.eng = eng
        self.index = {}   # level -> (token, index buffers, vertex counts)
        self.level = None
        self.batches = []
        self.stage = np.empty((0, 4), np.float32)
        self.uploaded = 0

    def drop_level(self, level):
        """Forget cached topology, after levels were deleted or created again."""
        for k in [k for k in self.index if k >= level]:
            del self.index[k]
        self.level = None

    def _set_level(self, level):
        if level not in self.index:
            nv, nt = self.eng.chunk_sizes()
            tris = self.eng.chunk_tris(int(nt.sum()))
            off = np.concatenate([[0], np.cumsum(nt)]).tolist()
            ibos = [gpu.types.GPUIndexBuf(type='TRIS', seq=tris[off[i]:off[i + 1]]) for i in range(len(nt))]
            self.index[level] = (ibos, nv)
        self.level = level
        self.batches = [None] * len(self.index[level][1])

    def update(self):
        """Bring normals and vertex buffers up to date. Returns number of uploaded chunks."""
        shader()
        info = self.eng.info
        level, n = info['level'], info['chunks']
        if self.level != level or len(self.batches) != n:
            self._set_level(level)
            self.eng.update_draw(n)
            chunks = np.arange(n, dtype=np.int32)
        else:
            chunks = self.eng.update_draw(n)
        self.uploaded = len(chunks)
        if not len(chunks):
            return 0
        ibos, counts = self.index[level]
        batches, stage_max = self.batches, 1 << 20
        cnt = counts[chunks]
        cum = np.concatenate([[0], np.cumsum(cnt)]).astype(np.int64)
        a = 0
        VBO, Batch, fmt = gpu.types.GPUVertBuf, gpu.types.GPUBatch, _format
        while a < len(chunks):
            b = max(a + 1, int(np.searchsorted(cum, cum[a] + stage_max, 'right')) - 1)
            total = int(cum[b] - cum[a])
            if len(self.stage) < total:
                self.stage = np.empty((total, 4), np.float32)
            off = (cum[a:b] - cum[a]).copy()
            part = chunks[a:b].copy()
            self.eng.fill_verts(part, off, self.stage)
            stage = self.stage
            for c, o, k in zip(part.tolist(), off.tolist(), cnt[a:b].tolist()):
                vbo = VBO(fmt, k)
                vbo.attr_fill('data', stage[o:o + k])
                batches[c] = Batch(type='TRIS', buf=vbo, elem=ibos[c])
            a = b
        return len(chunks)

    def draw(self, persp, view, world, color):
        """persp, view: Blender matrices of the region. world: object matrix."""
        self.update()
        sh = shader()
        mvp = persp @ world
        nm = (view.to_3x3() @ world.to_3x3().inverted_safe().transposed())
        vis = self.eng.visible(np.array(mvp, np.float32), len(self.batches))
        gpu.state.depth_test_set('LESS_EQUAL')
        gpu.state.depth_mask_set(True)
        gpu.state.face_culling_set('NONE')
        gpu.state.blend_set('NONE')
        sh.bind()
        sh.uniform_float('mvp', mvp)
        for i in range(3):
            sh.uniform_float(f'row{i}', (*nm[i], 0.0))
        sh.uniform_float('color', (*color, 1.0))
        b = self.batches
        for c in vis.tolist():
            b[c].draw(sh)
        gpu.state.depth_mask_set(False)
        gpu.state.depth_test_set('NONE')
