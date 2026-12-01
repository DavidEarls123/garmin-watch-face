"""Build geo.js (land, coast, lakes and major roads) from Overture Maps data, which comes from OpenStreetMap.

Overture publishes OSM-derived layers as GeoParquet on a public S3 bucket. tools/fetch_overture.py downloads
only the part covering the map area:

    python3 tools/fetch_overture.py release/2026-11-18.0/theme=base/type=land/ land.parquet -12 50.3 -3 56.8 subtype,class,geometry '{"subtype":["land"]}'
    python3 tools/fetch_overture.py release/2026-11-18.0/theme=base/type=water/ water.parquet -12 50.3 -3 56.8 subtype,class,geometry,names '{"subtype":["lake","reservoir"]}'
    python3 tools/fetch_overture.py release/2026-11-18.0/theme=transportation/type=segment/ roads.parquet -10.8 51.3 -5.3 55.5 class,geometry,routes '{"class":["motorway","trunk","primary"]}'
    python3 tools/build_geo_overture.py land.parquet water.parquet roads.parquet geo.js

Needs: pip install pyarrow shapely
"""
import json, math, sys
import pyarrow.parquet as pq
import shapely
from shapely.geometry import box, LineString, MultiLineString, Polygon, MultiPolygon
from shapely.ops import unary_union, linemerge

land_path, water_path, roads_path, out_path = sys.argv[1:5]
W, S, E, N = -12.0, 50.3, -3.0, 56.8
# (use up to this range in nm, simplify tolerance in degrees, min lake km2, min island km2, decimals, area covered W S E N)
# The finest levels cover only the west of Ireland / the island of Ireland to keep geo.js small; elsewhere the
# display falls back to the next level.
WEST = (-10.9, 52.3, -7.3, 54.5)
IRELAND = (-10.9, 51.3, -5.3, 55.5)
LODS = [
    (12, 0.00008, 0.05, 0.002, 5, WEST),
    (30, 0.0003, 0.2, 0.01, 4, IRELAND),
    (60, 0.0008, 1.0, 0.05, 4, None),
    (1e9, 0.002, 6.0, 0.3, 3, None),
]
# roads: (use up to this range in nm, tolerance, classes)
ROAD_LODS = [
    (30, 0.0001, ('motorway', 'trunk', 'primary')),
    (1e9, 0.0005, ('motorway', 'trunk', 'primary')),
]
ROAD_KEYS = {'motorway': 'm', 'trunk': 't', 'primary': 'p'}
AREA = box(W, S, E, N)


def km2(g):
    lat = g.centroid.y
    return g.area * 111.32 ** 2 * math.cos(math.radians(lat))


def polys(g):
    if g.is_empty: return []
    if isinstance(g, Polygon): return [g]
    if isinstance(g, MultiPolygon): return list(g.geoms)
    return [p for x in getattr(g, 'geoms', []) for p in polys(x)]


def lines(g):
    if g.is_empty: return []
    if isinstance(g, LineString): return [g]
    if isinstance(g, MultiLineString): return list(g.geoms)
    return [l for x in getattr(g, 'geoms', []) for l in lines(x)]


def flat(coords, dec):
    """[lon0, lat0, dlon1, dlat1, ...] as whole numbers in units of 10^-dec degrees (deltas keep the file small)."""
    sc = 10 ** dec
    pts = []
    for x, y in coords:
        q = (round(x * sc), round(y * sc))
        if not pts or q != pts[-1]: pts.append(q)
    out = list(pts[0])
    for a, b in zip(pts, pts[1:]):
        out += [b[0] - a[0], b[1] - a[1]]
    return out


def read_geoms(path, extra=None):
    t = pq.read_table(path)
    gs = shapely.from_wkb(t.column('geometry').to_numpy(zero_copy_only=False))
    cols = {c: t.column(c).to_pylist() for c in (extra or [])}
    return gs, cols


print('land…', flush=True)
lg, lc = read_geoms(land_path, ['class'])
# 'archipelago' outlines (the British Isles, the Aran Islands...) cover the sea between islands, so they are left out
lg = [g for g, c in zip(lg, lc['class']) if g is not None and c != 'archipelago']
land = unary_union([g.buffer(0) if not g.is_valid else g for g in lg]).intersection(AREA.buffer(0.05))
print('land polygons', len(polys(land)), flush=True)

print('lakes…', flush=True)
wg, wc = read_geoms(water_path, ['subtype'])
lakes = unary_union([g.buffer(0) if not g.is_valid else g for g in wg if g is not None and g.geom_type in ('Polygon', 'MultiPolygon')])
lakes = lakes.intersection(land)   # inland water only
print('lake polygons', len(polys(lakes)), flush=True)

out = {'attribution': '© OpenStreetMap contributors (ODbL), via Overture Maps', 'bbox': [W, S, E, N], 'lods': []}
for max_range, tol, min_lake, min_island, dec, region in LODS:
    area = box(*region) if region else AREA
    lp = [p for p in polys(land.intersection(area.buffer(0.02))) if km2(p) >= min_island]
    lp = polys(unary_union([p.simplify(tol, preserve_topology=True) for p in lp]).intersection(area))
    land_rings, coast = [], []
    for p in lp:
        rings = [p.exterior] + [i for i in p.interiors if km2(Polygon(i)) >= min_lake]
        for r in rings:
            land_rings.append(flat(r.coords, dec))
    # coastline = land boundary minus the edges of the map area
    edge = area.exterior.buffer(1e-6)
    for p in lp:
        for l in lines(p.boundary.difference(edge)):
            if len(l.coords) > 1: coast.append(flat(l.coords, dec))
    lk = [p.simplify(tol, preserve_topology=True) for p in polys(lakes.intersection(area)) if km2(p) >= min_lake]
    lake_rings = [flat(p.exterior.coords, dec) for p in lk if not p.is_empty]
    pts = sum(len(r) for r in land_rings + coast + lake_rings) // 2
    print(f'lod <= {max_range} nm: {len(land_rings)} land rings, {len(lake_rings)} lakes, {pts} points', flush=True)
    out['lods'].append({'maxRange': None if max_range >= 1e9 else max_range, 'region': list(region) if region else None, 'scale': 10 ** dec,
                        'land': land_rings, 'coast': coast, 'lakes': lake_rings})

print('roads…', flush=True)
rg, rc = read_geoms(roads_path, ['class'])
by_class = {}
for g, c in zip(rg, rc['class']):
    if g is None or c not in ROAD_KEYS: continue
    by_class.setdefault(c, []).append(g)
merged = {c: lines(linemerge(MultiLineString([l for g in gs for l in lines(g)]))) for c, gs in by_class.items()}
out['roads'] = []
for max_range, tol, classes in ROAD_LODS:
    lod = {'maxRange': None if max_range >= 1e9 else max_range, 'scale': 10 ** 5 if tol < 0.0002 else 10 ** 4}
    for c in classes:
        ls = [l.simplify(tol) for l in merged.get(c, [])]
        lod[ROAD_KEYS[c]] = [flat(l.coords, 5 if tol < 0.0002 else 4) for l in ls if l.length > tol * 2]
    print(f'roads <= {max_range} nm:', {k: sum(len(x) for x in v) // 2 for k, v in lod.items() if isinstance(v, list)}, flush=True)
    out['roads'].append(lod)

with open(out_path, 'w') as f:
    f.write('// Generated by tools/build_geo_overture.py from Overture Maps (OpenStreetMap-derived) land, water and roads.\n')
    f.write('// Map data © OpenStreetMap contributors, available under the Open Database License (ODbL).\n')
    f.write('window.RADAR_GEO = ' + json.dumps(out, separators=(',', ':')) + ';\n')
print('wrote', out_path)
