# SPDX-License-Identifier: GPL-3.0-or-later
"""What the Gizmo Plus add-on uses to work on the sculpt: Blender only has the stand-in during a session.
Places are in world space. Gizmo Plus finds this module by its name, so keep the functions as they are."""
from mathutils import Vector

from . import brush, held, session
from .ops import NeedsSession, done


def ready(context):
    """Is there a sculpt of ours to work on right now?"""
    return NeedsSession.poll(context)


def rest():
    """Before the tool is changed: the toolbar may show the tools for a held key."""
    held.rest()


def push(message):
    """An undo step, also when only the gizmo moved."""
    session.current.push(message)


def center():
    """The middle of what is visible and not masked, or None."""
    s = session.current
    c = s.eng.free_center()
    return None if c is None else s.obj.matrix_world @ Vector(c.tolist())


class Picker:
    """Finds places on the sculpt under a pixel of the region."""

    def __init__(self, context):
        s, r = session.current, context.region
        self.eng, self.world = s.eng, s.obj.matrix_world.copy()
        self.turn = self.world.to_3x3().inverted_safe().transposed()
        s.renderer.update()  # raycasts need current bounds
        self.eng.set_view(context.region_data.perspective_matrix @ self.world, r.width, r.height)

    def alive(self):
        s = session.current
        return s is not None and s.eng is self.eng

    def cast(self, xy):
        """(place, normal) or None."""
        a = self.eng.raycast(*xy) if self.alive() else None
        if a is None:
            return None
        a = a.tolist()
        return self.world @ Vector(a[:3]), (self.turn @ Vector(a[3:])).normalized()

    def edge(self, xy, pixels, longer):
        """The ends of the nearest edge worth snapping to, or None."""
        a = self.eng.edge_at(*xy, pixels, longer) if self.alive() else None
        return a is not None and tuple(self.world @ Vector(p) for p in a.tolist()) or None


class Transform:
    """Moves what is visible and not masked, on the level that is shown. One undo step."""

    def __init__(self, context, pivot):
        self.s = s = session.current
        s.settle()
        self.world = s.obj.matrix_world.copy()
        self.back = self.world.inverted_safe()
        self.any = s.eng.transform_begin(self.back @ pivot, brush.symmetry(s.obj.data))
        s.stroking = self.any

    def running(self):
        return self.any and session.current is self.s and self.s.stroking

    def apply(self, world):
        """world: a transform in world space, from where everything was at the beginning."""
        if self.running():
            self.s.eng.transform_to(self.back @ world @ self.world)
            session.redraw()

    def end(self, cancel=False):
        if not self.running():
            return
        self.s.eng.stroke_end(cancel)
        self.s.stroking = False
        if cancel:
            session.redraw()
        else:
            done(self.s, 'Gizmo')
