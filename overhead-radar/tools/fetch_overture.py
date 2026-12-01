"""Download the part of an Overture Maps GeoParquet layer that covers a bounding box (used by build_geo_overture.py).

Reads only the row groups whose bbox statistics overlap the area, over plain HTTPS range requests (no AWS tools).
Usage: python3 fetch_overture.py <release/.../type=X/> <out.parquet> W S E N <columns> [{"column": [values]}]
Needs: pip install pyarrow
"""
import io, urllib.parse, urllib.request
class HttpFile(io.RawIOBase):
    def __init__(self, url, size):
        self.url, self.size, self.pos = url, size, 0
    def readable(self): return True
    def seekable(self): return True
    def tell(self): return self.pos
    def seek(self, off, whence=0):
        self.pos = off if whence == 0 else self.pos + off if whence == 1 else self.size + off
        return self.pos
    def read(self, n=-1):
        if n is None or n < 0: n = self.size - self.pos
        if n == 0 or self.pos >= self.size: return b''
        end = min(self.size, self.pos + n) - 1
        req = urllib.request.Request(self.url, headers={'Range': f'bytes={self.pos}-{end}'})
        for attempt in range(4):
            try:
                data = urllib.request.urlopen(req, timeout=120).read(); break
            except Exception as e:
                if attempt == 3: raise
        self.pos += len(data)
        return data
    def readinto(self, b):
        d = self.read(len(b)); b[:len(d)] = d; return len(d)
import sys, re, json, pyarrow.parquet as pq, pyarrow as pa, pyarrow.compute as pc
from concurrent.futures import ThreadPoolExecutor
B = 'https://overturemaps-us-west-2.s3.amazonaws.com/'
prefix, out, W, S, E, N = sys.argv[1], sys.argv[2], *map(float, sys.argv[3:7])
cols = sys.argv[7].split(',')
filt = json.loads(sys.argv[8]) if len(sys.argv) > 8 else None   # {"column": [values]}
keys, token = [], ''
while True:
    xml = urllib.request.urlopen(B + '?list-type=2&prefix=' + prefix + token).read().decode()
    keys += re.findall(r'<Key>([^<]*)</Key>.*?<Size>(\d+)</Size>', xml)
    m = re.search(r'<NextContinuationToken>([^<]*)', xml)
    if not m: break
    token = '&continuation-token=' + urllib.parse.quote(m.group(1))
jobs = []
for k, sz in keys:
    f = pq.ParquetFile(HttpFile(B + k, int(sz)))
    md = f.metadata; names = [md.schema.column(i).path for i in range(md.num_columns)]
    ix = {n: names.index(n) for n in ['bbox.xmin', 'bbox.xmax', 'bbox.ymin', 'bbox.ymax']}
    for rg in range(md.num_row_groups):
        r = md.row_group(rg); st = {n: r.column(i).statistics for n, i in ix.items()}
        if st['bbox.xmin'].min <= E and st['bbox.xmax'].max >= W and st['bbox.ymin'].min <= N and st['bbox.ymax'].max >= S:
            jobs.append((k, int(sz), rg))
print(len(jobs), 'row groups', flush=True)
def get(job):
    k, sz, rg = job
    t = pq.ParquetFile(HttpFile(B + k, sz)).read_row_group(rg, columns=cols + ['bbox'])
    bb = t.column('bbox')
    m = pc.and_(pc.and_(pc.less_equal(pc.struct_field(bb, 'xmin'), E), pc.greater_equal(pc.struct_field(bb, 'xmax'), W)),
                pc.and_(pc.less_equal(pc.struct_field(bb, 'ymin'), N), pc.greater_equal(pc.struct_field(bb, 'ymax'), S)))
    if filt:
        for c, vals in filt.items(): m = pc.and_(m, pc.is_in(t.column(c), value_set=pa.array(vals)))
    return t.filter(m)
parts = []
with ThreadPoolExecutor(8) as ex:
    for i, t in enumerate(ex.map(get, jobs)):
        parts.append(t); print(i, t.num_rows, flush=True)
pq.write_table(pa.concat_tables(parts), out)
print('done', sum(p.num_rows for p in parts))
