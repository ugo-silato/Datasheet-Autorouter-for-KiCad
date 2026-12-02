"""
astar_fast.py
=============
Compiled version (Numba) of the router's A* search, same algorithm and same
costs as astar() in route_board.py:
  state = (layer, row, col, direction of arrival)
  costs = step (per layer and direction) + turn penalty + optional per-cell
          penalty + via cost (+ optional per-cell via extra)
  octilinear moves only, no acute turns, no corner cutting, iteration limit.

Big arrays (best cost, predecessor, "visited in this search" stamp) are
allocated ONCE and reused for every connection: a stamp number tells which
entries belong to the current search, so nothing has to be cleared.

If Numba is not installed, route_board.py falls back to the pure Python
astar() automatically (slower, same result).
"""

import math
import numpy as np

try:
    import heapq
    from numba import njit
    HAVE_NUMBA = True
except ImportError:                      # pragma: no cover
    HAVE_NUMBA = False

# Directions: same order as DIRS in route_board.py (row grows downwards)
DR = np.array([0, 1, 1, 1, 0, -1, -1, -1], dtype=np.int64)
DC = np.array([1, 1, 0, -1, -1, -1, 0, 1], dtype=np.int64)


if HAVE_NUMBA:
    @njit(cache=True)
    def _heur(r, c, gr, gc, scale):
        """Octile distance to the nearest goal sample, scaled."""
        best = 1e18
        for i in range(gr.shape[0]):
            dr = abs(gr[i] - r)
            dc = abs(gc[i] - c)
            v = max(dr, dc) + 0.41421356 * min(dr, dc)
            if v < best:
                best = v
        return best * scale

    @njit(cache=True)
    def _search(free, via_ok, pen, via_extra, goal, src, layer_ok, step, turn,
                via_cost, allow_via, gr, gc, hscale, max_exp,
                gbest, prev, stamp, cur):
        """Core loop. Returns the goal state index or -1.
        State index s = ((l * ny + r) * nx + c) * 9 + (d + 1)."""
        L, ny, nx = free.shape
        heap = [(0.0, 0, 0)]                  # (f, tie-breaker, state); typed list
        heap.pop()
        n = 0
        for i in range(src.shape[0]):
            l, r, c = src[i, 0], src[i, 1], src[i, 2]
            if layer_ok[l] and free[l, r, c]:
                s = ((l * ny + r) * nx + c) * 9
                stamp[s] = cur
                gbest[s] = 0.0
                prev[s] = -1
                heapq.heappush(heap, (_heur(r, c, gr, gc, hscale), n, s))
                n += 1
        expanded = 0
        while len(heap) > 0:
            f, _, s = heapq.heappop(heap)
            d = s % 9 - 1
            cell = s // 9
            c = cell % nx
            r = (cell // nx) % ny
            l = cell // (nx * ny)
            if goal[l, r, c]:
                return s
            expanded += 1
            if expanded > max_exp:
                return -1
            gd = gbest[s]
            if f - _heur(r, c, gr, gc, hscale) > gd + 1e-9:
                continue                       # stale heap entry
            # same-layer moves
            for nd in range(8):
                tc = 0.0
                if d >= 0:
                    t = abs(nd - d)
                    if 8 - t < t:
                        t = 8 - t
                    if t > 2:
                        continue               # no acute turns
                    tc = turn[t]
                rr = r + DR[nd]
                cc = c + DC[nd]
                if rr < 0 or rr >= ny or cc < 0 or cc >= nx or not free[l, rr, cc]:
                    continue
                if DR[nd] != 0 and DC[nd] != 0:
                    if not (free[l, r + DR[nd], c] and free[l, r, c + DC[nd]]):
                        continue               # no corner cutting
                cost = gd + step[l, nd] + tc + pen[l, rr, cc]
                ns = ((l * ny + rr) * nx + cc) * 9 + nd + 1
                if stamp[ns] != cur or cost < gbest[ns]:
                    stamp[ns] = cur
                    gbest[ns] = cost
                    prev[ns] = s
                    heapq.heappush(heap, (cost + _heur(rr, cc, gr, gc, hscale), n, ns))
                    n += 1
            # through via to any other allowed layer
            if allow_via and via_ok[r, c]:
                for l2 in range(L):
                    if l2 != l and layer_ok[l2] and free[l2, r, c]:
                        cost = gd + via_cost + via_extra[r, c]
                        ns = ((l2 * ny + r) * nx + c) * 9
                        if stamp[ns] != cur or cost < gbest[ns]:
                            stamp[ns] = cur
                            gbest[ns] = cost
                            prev[ns] = s
                            heapq.heappush(heap, (cost + _heur(r, c, gr, gc, hscale), n, ns))
                            n += 1
        return -1


class FastAStar:
    """Holds the reusable work arrays for one grid size."""

    def __init__(self, L, ny, nx):
        size = L * ny * nx * 9
        self.L, self.ny, self.nx = L, ny, nx
        self.gbest = np.zeros(size, dtype=np.float32)
        self.prev = np.full(size, -1, dtype=np.int64)
        self.stamp = np.zeros(size, dtype=np.int32)
        self.cur = 0

    def search(self, free, via_ok, sources, goals, layer_ok, layer_dir, layer_cost, costs,
               allow_via, penalty=None, max_expansions=400000, h_weight=1.15, via_extra=None,
               step_table=None):
        """Same interface and result as route_board.astar()."""
        if not goals or not sources:
            return None
        L, ny, nx = self.L, self.ny, self.nx
        free_a = np.ascontiguousarray(np.stack(free))
        pen = np.ascontiguousarray(np.stack(penalty).astype(np.float32)) if penalty is not None \
            else np.zeros((L, ny, nx), dtype=np.float32)
        vex = via_extra.astype(np.float32) if via_extra is not None else np.zeros((ny, nx), dtype=np.float32)
        goal = np.zeros((L, ny, nx), dtype=np.bool_)
        gl = np.array(list(goals), dtype=np.int64)
        goal[gl[:, 0], gl[:, 1], gl[:, 2]] = True
        sample = gl if len(gl) <= 30 else gl[:: max(1, len(gl) // 30)]
        src = np.array(sources, dtype=np.int64).reshape(-1, 3)
        lok = np.array(layer_ok, dtype=np.bool_)
        cmin = min(layer_cost[l] for l in range(L) if layer_ok[l]) if any(layer_ok) else 1.0
        turn = np.array([0.0, costs["turn_45"], costs["turn_90"]], dtype=np.float64)
        self.cur += 1
        if self.cur > 2_000_000_000:           # stamp overflow: reset once in a while
            self.stamp[:] = 0
            self.cur = 1
        s = _search(free_a, np.ascontiguousarray(via_ok), pen, vex, goal, src, lok, step_table, turn,
                    float(costs["via"]), bool(allow_via), sample[:, 1].copy(), sample[:, 2].copy(),
                    float(cmin * h_weight), int(max_expansions),
                    self.gbest, self.prev, self.stamp, self.cur)
        if s < 0:
            return None
        path = []
        while s >= 0:
            cell = s // 9
            c = cell % nx
            r = (cell // nx) % ny
            l = cell // (nx * ny)
            if not path or path[-1] != (l, r, c):
                path.append((l, r, c))
            s = self.prev[s]
        return path[::-1]
