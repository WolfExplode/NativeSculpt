# SPDX-License-Identifier: GPL-3.0-or-later
# NativeSculpt: sculpting dense meshes in Blender with a native engine.
from . import engine, gesture, props, session, ops, ui

MODULES = (props, ops, gesture, ui, session)


def register():
    engine.lib()
    for m in MODULES:
        m.register()


def unregister():
    for m in reversed(MODULES):
        m.unregister()
    engine.unload()
