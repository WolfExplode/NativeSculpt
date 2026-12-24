"""What living in Blender's Sculpt Mode costs: entering, undo steps, undoing, saving and leaving. -- levels=5 (10M) or 6 (41M)"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bl_common import *

LEVELS = int(next((a.split('=')[1] for a in ARGS if a.startswith('levels=')), 5))


def main():
    S = enable().session; ms = lambda f: (lambda a: (f(), (time.perf_counter() - a) * 1e3)[1])(time.perf_counter()); P = lambda n, *t: print(f'{n:44s}', ' '.join(f'{x:8.1f}' for x in t), 'ms', flush=True)
    clear(); o = cube_sphere(41); front_view(2.6); o.data.use_mirror_x = False; s = S.start(o); e = s.eng
    for _ in range(LEVELS): e.divide()
    s.touched('Divide'); redraw(2); print(f"{e.info['verts'] / 1e6:.1f}M vertices", flush=True); yield
    def stroke(y):
        w, h = sculpt_view(e, s.obj); e.stroke_begin('DRAW', size=60, strength=.4); [e.stroke_sample(w / 2 + 8 * i, h / 2 + y) for i in range(12)]; e.stroke_end()
    r = []
    for k in range(6): stroke(30 * k - 80); r.append(ms(lambda: s.touched('Draw'))); redraw(); yield
    P('undo step after a stroke', *r)
    undo = lambda f: ms(lambda: (f(), redraw()))
    P('undo, drawn', *[undo(bpy.ops.ed.undo) for _ in range(4)]); P('redo, drawn', *[undo(bpy.ops.ed.redo) for _ in range(4)]); yield
    P('first write', ms(s.flush)); s.push('Write'); stroke(90); s.touched(); P('undo step after a write', ms(lambda: s.push())); P('second write', ms(s.flush))
    P('leave', ms(S.leave)); redraw(); yield
    P('enter again', ms(lambda: S.start(bpy.data.objects['Sphere']))); P('first redraw', ms(redraw)); yield
    import ctypes
    class M(ctypes.Structure): _fields_ = [('cb', ctypes.c_uint32), ('f', ctypes.c_uint32)] + [(n, ctypes.c_size_t) for n in ('peak', 'ws', 'a', 'b', 'c', 'd', 'page', 'ppeak')]
    m = M(); m.cb = ctypes.sizeof(M); ctypes.windll.kernel32.GetCurrentProcess.restype = ctypes.c_void_p; ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(ctypes.windll.kernel32.GetCurrentProcess()), ctypes.byref(m), m.cb)
    print(f'peak memory {m.peak / 1e9:.1f} GB')


run(main())
