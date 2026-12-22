"""3D-вид платформы на pyqtgraph.opengl.

Рисуем:
  * основание (неподвижно);
  * верхнюю раму с сиденьем в ФАКТИЧЕСКОЙ позе (по обратной связи устройства);
  * каркас рамы в ЦЕЛЕВОЙ позе («призрак»): если привод не успевает,
    призрак видно отдельно от рамы;
  * 4 привода: зелёные, красные — если цель вне хода.
Вершины рамы считаются той же функцией kinematics.transform_points,
что и кинематика, поэтому картинка и расчёт не могут разойтись.
"""
from __future__ import annotations

import numpy as np
import pyqtgraph.opengl as gl
from PySide6 import QtGui

from ..core import kinematics as kin
from ..core.config import Geometry
from ..core.cueing import Pose

_BOX_FACES = np.array([
    [0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7],
    [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5],
    [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7],
])
_BOX_EDGES = [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4),
              (0, 4), (1, 5), (2, 6), (3, 7)]


def box(x0, x1, y0, y1, z0, z1) -> np.ndarray:
    return np.array([[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
                     [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]], dtype=float)


class PlatformView(gl.GLViewWidget):
    BASE_T = 25.0     # толщина основания, мм
    PLATE_T = 30.0    # толщина рамы, мм

    def __init__(self, geometry: Geometry, parent=None):
        super().__init__(parent)
        self.setBackgroundColor((24, 26, 31))
        self.setCameraPosition(distance=3200, elevation=22, azimuth=-130)
        self.opts["center"] = QtGui.QVector3D(0, 0, 250)
        self.setMinimumSize(320, 240)

        grid = gl.GLGridItem()
        grid.setSize(3000, 3000)
        grid.setSpacing(100, 100)
        self.addItem(grid)

        self.base = gl.GLMeshItem(smooth=False, color=(0.35, 0.37, 0.42, 1), shader="shaded",
                                  drawEdges=True, edgeColor=(0.15, 0.15, 0.17, 1))
        self.plate = gl.GLMeshItem(smooth=False, color=(0.85, 0.55, 0.15, 1), shader="shaded",
                                   drawEdges=True, edgeColor=(0.3, 0.18, 0.05, 1))
        self.seat = gl.GLMeshItem(smooth=False, color=(0.2, 0.22, 0.26, 1), shader="shaded",
                                  drawEdges=True, edgeColor=(0.05, 0.05, 0.05, 1))
        self.back = gl.GLMeshItem(smooth=False, color=(0.2, 0.22, 0.26, 1), shader="shaded",
                                  drawEdges=True, edgeColor=(0.05, 0.05, 0.05, 1))
        self.ghost = gl.GLLinePlotItem(mode="lines", width=2, color=(0.3, 0.85, 1.0, 0.9),
                                       antialias=True)
        self.arrow = gl.GLLinePlotItem(mode="lines", width=4, color=(1, 1, 1, 1), antialias=True)
        self.acts = gl.GLLinePlotItem(mode="lines", width=8, antialias=True)
        for it in (self.base, self.acts, self.plate, self.seat, self.back, self.ghost, self.arrow):
            self.addItem(it)

        self._labels = []
        self.set_geometry(geometry)
        self.set_pose(Pose(), Pose(), [False] * len(geometry.points()))

    def set_geometry(self, g: Geometry):
        self.g = g
        L, W = g.plate_length, g.plate_width
        xs = [p[0] for p in g.points()] + [L / 2, -L / 2]
        ys = [p[1] for p in g.points()] + [W / 2, -W / 2]
        m = 80
        self.base.setMeshData(vertexes=box(min(xs) - m, max(xs) + m, min(ys) - m, max(ys) + m,
                                           0, self.BASE_T), faces=_BOX_FACES)
        T = self.PLATE_T
        # геометрия рамы и сиденья в системе рамы (z=0 — плоскость крепления приводов)
        self._plate_pts = box(-L / 2, L / 2, -W / 2, W / 2, 0, T)
        sx0 = -L / 2 + 120
        self._seat_pts = box(sx0, sx0 + 420, -210, 210, T, T + 110)
        self._back_pts = box(sx0, sx0 + 90, -210, 210, T + 110, T + 560)
        self._arrow_pts = np.array([[L / 2 - 250, 0, T + 2], [L / 2 - 20, 0, T + 2],
                                    [L / 2 - 20, 0, T + 2], [L / 2 - 90, 60, T + 2],
                                    [L / 2 - 20, 0, T + 2], [L / 2 - 90, -60, T + 2]])
        self._attach = np.array([[x, y, 0.0] for x, y in g.points()])
        self._bottoms = np.array([[x, y, self.BASE_T] for x, y in g.points()])

        for lbl in self._labels:
            self.removeItem(lbl)
        self._labels = []
        if hasattr(gl, "GLTextItem"):           # pyqtgraph >= 0.12.4
            for i, (x, y) in enumerate(g.points(), 1):
                t = gl.GLTextItem(pos=(x, y, self.BASE_T + 5), text=str(i), color=(255, 255, 255, 255))
                self.addItem(t)
                self._labels.append(t)
            t = gl.GLTextItem(pos=(L / 2 + 120, 0, 0), text="ПЕРЕД", color=(255, 255, 255, 200))
            self.addItem(t)
            self._labels.append(t)

    def set_pose(self, actual: Pose, target: Pose, saturated: list[bool]):
        h = self.g.neutral_height
        tf = lambda pts, pose: kin.transform_points(pts.copy(), pose, h)
        self.plate.setMeshData(vertexes=tf(self._plate_pts, actual), faces=_BOX_FACES)
        self.seat.setMeshData(vertexes=tf(self._seat_pts, actual), faces=_BOX_FACES)
        self.back.setMeshData(vertexes=tf(self._back_pts, actual), faces=_BOX_FACES)
        self.arrow.setData(pos=tf(self._arrow_pts, actual))

        gp = tf(self._plate_pts, target)
        self.ghost.setData(pos=np.array([gp[i] for e in _BOX_EDGES for i in e]))

        tops = tf(self._attach, actual)
        n = len(self._attach)
        sat = (list(saturated) + [False] * n)[:n]
        pos = np.empty((2 * n, 3))
        pos[0::2] = self._bottoms
        pos[1::2] = tops
        colors = np.array([(0.9, 0.2, 0.2, 1) if s else (0.3, 0.9, 0.4, 1)
                           for s in sat for _ in range(2)])
        self.acts.setData(pos=pos, color=colors)
