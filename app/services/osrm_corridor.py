<<<<<<< HEAD
"""Spatially indexed corridor check against the OSRM reference geometry."""
=======
"""Spatially indexed corridor check against the Google candidate geometry."""
>>>>>>> e4f8f508c694af05d434edec0af347309ba5d666
import math
from collections import defaultdict

from app.services.osrm_routes import gap_m


class Corridor:
    def __init__(self, points, radius_m):
        if len(points) < 2:
            raise ValueError("candidate geometry is empty")
        self.radius = radius_m
        self.lat0, self.lng0 = points[0]
        self.mx = 111320 * math.cos(math.radians(self.lat0))
        self.my = 110540
        self.grid = defaultdict(list)
        self.segments = []
        for a, b in zip(points, points[1:]):
            a, b = self.project(a), self.project(b)
            index = len(self.segments)
            self.segments.append((a, b))
            # Store each segment only in grid cells intersecting its expanded bbox.
            for x in range(math.floor((min(a[0], b[0])-radius_m)/radius_m),
                           math.floor((max(a[0], b[0])+radius_m)/radius_m)+1):
                for y in range(math.floor((min(a[1], b[1])-radius_m)/radius_m),
                               math.floor((max(a[1], b[1])+radius_m)/radius_m)+1):
                    self.grid[(x, y)].append(index)

    def project(self, point):
        return ((point[1]-self.lng0)*self.mx, (point[0]-self.lat0)*self.my)

    def contains_point(self, point):
        px, py = self.project(point)
        for i in self.grid.get((math.floor(px/self.radius), math.floor(py/self.radius)), ()):
            (ax, ay), (bx, by) = self.segments[i]
            dx, dy = bx-ax, by-ay
            t = max(0, min(1, ((px-ax)*dx+(py-ay)*dy)/(dx*dx+dy*dy))) if dx or dy else 0
            if math.hypot(px-ax-t*dx, py-ay-t*dy) <= self.radius:
                return True
        return False

    def accepts(self, route):
        # Check vertices AND intermediate samples: a long edge must not jump a bend.
        for a, b in zip(route.geometry, route.geometry[1:]):
            count = max(1, math.ceil(gap_m(a, b) / 200))
            for j in range(count):
                t = j/count
                if not self.contains_point((a[0]+t*(b[0]-a[0]), a[1]+t*(b[1]-a[1]))):
                    return False
        return self.contains_point(route.geometry[-1])
