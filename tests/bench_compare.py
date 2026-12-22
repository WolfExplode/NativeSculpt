"""NativeSculpt against Blender's own Draw brush: same mesh, same mouse path, same event route.

One simulated mouse move per pass of Blender's event loop; the time of a frame is the interval
between passes, so it covers input handling, brush, normals, redraw and swap for both.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bl_common import *


def main():
    NS = enable(); S = NS.session; pc = time.perf_counter
    clear(); o = cube_sphere(41); v = view3d(); yield
    S.start(o); e = S.current.eng
    for _ in range(5): e.divide()
    S.end(); d = o.data.native_sculpt; d.blob = None; d.base = None; d.level = 0  # plain 10M mesh
    front_view(2.6); w, h = v['region'].width, v['region'].height; cx, cy = w / 2, h / 2; yield
    print('mesh', len(o.data.vertices), 'region', w, h, flush=True)

    def strokes(ui):
        r = []
        for st in range(3):
            y = cy - 120 + 120 * st; ui.move(cx - 200, y); yield; ui.ev('LEFTMOUSE', 'PRESS'); yield
            for k in range(80):
                a = pc(); ui.move(cx - 200 + 5 * k, y); yield; r.append((pc() - a) * 1e3)
            a = pc(); ui.ev('LEFTMOUSE', 'RELEASE'); yield; yield; ends.append((pc() - a) * 1e3)
        res.append(r)

    def report(name, before, after):
        r = np.array(res[-1]); moved = (np.abs(after - before).max(1) > 1e-7).sum()
        print(f'{name:28s} median {np.median(r):7.1f}  p95 {np.percentile(r, 95):7.1f}  max {r.max():7.1f} ms   stroke end {max(ends):6.1f} ms   {moved} vertices moved', flush=True)

    for size in (75, 230):
        for tool in ('NativeSculpt', 'Blender'):
            res, ends = [], []; ui = UI(); before = coords(o)
            if tool == 'Blender':
                a = pc(); bpy.ops.object.mode_set(mode='SCULPT'); yield; print(f'  enter Sculpt Mode {pc() - a:.2f} s')
                with bpy.context.temp_override(**v):
                    bpy.ops.brush.asset_activate(asset_library_type='ESSENTIALS', relative_asset_identifier='brushes\\essentials_brushes-mesh_sculpt.blend\\Brush\\Draw')
                ts = bpy.context.tool_settings.sculpt; u = getattr(ts, 'unified_paint_settings', None) or bpy.context.tool_settings.unified_paint_settings
                b = ts.brush; u.use_unified_size = False; b.size = 2 * size if bpy.app.version >= (5, 0, 0) else size; b.strength = .3; b.spacing = 2
                o.data.use_mirror_x = False; yield
                print('  brush', b.name, 'size', b.size, b.bl_rna.properties['size'].description)
            else:
                a = pc(); S.start(o); redraw(); print(f'  start session {pc() - a:.2f} s')
                with bpy.context.temp_override(**v): bpy.ops.wm.tool_set_by_id(name='native_sculpt.tool')
                st = bpy.context.scene.native_sculpt; st.brush = 'DRAW'; st.size = size; st.strength = .3; st.symmetry_x = False; st.spacing = .02
            yield; yield
            yield from strokes(ui)
            if tool == 'Blender': bpy.ops.object.mode_set(mode='OBJECT')
            else: S.end()
            report(f'{tool} radius {size}px', before, coords(o)); shot(f'compare_{tool}_{size}'); yield
            o.data.vertices.foreach_set('co', before.ravel()); o.data.update(); yield


def fast(gen):
    """As bl_common.run, but without idle time between passes."""
    def step():
        try: next(gen); return 0.0
        except StopIteration: code = 0
        except BaseException: traceback.print_exc(); code = 1
        print('EXIT', code, flush=True); os._exit(code)
    bpy.context.preferences.view.show_splash = False
    bpy.app.timers.register(lambda: UI().key('ESC'), first_interval=.5)
    bpy.app.timers.register(step, first_interval=1.0)


fast(main())
