# SPDX-License-Identifier: GPL-3.0-or-later
# NativeSculpt: sculpting dense meshes in Blender with a native engine.
from . import boolean, brush, engine, gesture, gizmo, props, session, ops, tools, ui

MODULES = (brush, props, ops, gesture, boolean, ui, tools, session)


def register():
    engine.lib()
    for m in MODULES:
        m.register()
    ops.keys()  # needs the preferences


def unregister():
    for m in reversed(MODULES):
        m.unregister()
    engine.unload()
