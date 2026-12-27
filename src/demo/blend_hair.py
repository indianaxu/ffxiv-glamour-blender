"""Detect two separately indexed sides of a hair card without changing the mesh."""
from collections import defaultdict
from itertools import product
from math import atan2, dist, floor, hypot

# Native positions are in metres. Allow float32 noise from posing a duplicated
# vertex, but do not treat nearby layers of hair as copies of each other.
_EPS = 1e-6


def _position_ids(points):
    """Assign spatial keys without welding vertices or rounding across a cell boundary."""
    cells = defaultdict(list)
    for i, p in enumerate(points):
        x, y, z = (floor(c / _EPS) for c in p)
        nearby = product((x-1, x, x+1), (y-1, y, y+1), (z-1, z, z+1))
        match = next((j for cell in nearby for j in cells.get(cell, ())
                      if dist(points[j], p) <= _EPS), None)
        if match is None:
            cells[x, y, z].append(i)
            match = i
        yield match


def _sub(a, b):
    return a[0]-b[0], a[1]-b[1], a[2]-b[2]


def _cross(u, v):
    return u[1]*v[2]-u[2]*v[1], u[2]*v[0]-u[0]*v[2], u[0]*v[1]-u[1]*v[0]


def _dot(u, v):
    return u[0]*v[0] + u[1]*v[1] + u[2]*v[2]


def _unit(v):
    length = hypot(*v)
    return tuple(c / length for c in v) if length > 1e-15 else (0., 0., 0.)


def paired_directions(points, triangles):
    """Return the number of unambiguous pairs and their per-vertex offset directions.

    Hair often has the *same* shading normals on both sides. Use geometric
    winding instead, averaging by corner angle to keep the displacement smooth
    along a strip. Neither the custom lighting normals nor the indices change.
    """
    ids = list(_position_ids(points))
    groups = defaultdict(list)
    for tri in triangles:
        key = tuple(sorted(ids[i] for i in tri))
        if key[0] != key[1] and key[1] != key[2]:
            groups[key].append(tri)

    def normal(tri):
        a, b, c = (points[i] for i in tri)
        return _unit(_cross(_sub(b, a), _sub(c, a)))

    total = 0
    directions = [[0., 0., 0.] for _ in points]
    for group in groups.values():
        if len(group) != 2:
            continue
        a, b = group
        if not set(a).isdisjoint(b):
            continue
        front, back = sorted(a, key=ids.__getitem__), sorted(b, key=ids.__getitem__)
        if any(dist(points[i], points[j]) > _EPS for i, j in zip(front, back)):
            continue
        na, nb = normal(a), normal(b)
        if _dot(na, nb) > -.9999:
            continue
        total += 1
        for tri, n in ((a, na), (b, nb)):
            for k, i in enumerate(tri):
                u = _sub(points[tri[k-2]], points[i])
                v = _sub(points[tri[k-1]], points[i])
                angle = atan2(hypot(*_cross(u, v)), _dot(u, v))
                for axis in range(3):
                    directions[i][axis] += angle * n[axis]
    return total, [_unit(v) for v in directions] if total else None
