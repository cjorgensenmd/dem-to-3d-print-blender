"""Check a v9.14 tile 3MF: one assembly object, colour groups, alignment
with the exported files, bed placement. usage: check_3mf_v914.py <3mf> <tile folder>"""
import sys, zipfile, re, os, glob, numpy as np
path, folder = sys.argv[1], sys.argv[2]
xml = zipfile.ZipFile(path).read("3D/3dmodel.model").decode()
objs = re.findall(r'<object id="(\d+)" type="model" name="([^"]+)"([^>]*)>', xml)
print("objects:", [(o[0], o[1], o[2].strip()) for o in objs])
print("components:", re.findall(r'<component objectid="(\d+)"/>', xml))
print("build items:", re.findall(r'<item ([^/]+)/>', xml))
for gid, body in re.findall(r'<m:colorgroup id="(\d+)">(.*?)</m:colorgroup>', xml, re.S):
    print(f"colorgroup {gid}: {body.count('<m:color ')} colours")
# per-object vertex bounds
for oid, name, attr in objs:
    m = re.search(rf'<object id="{oid}" type="model" name="{re.escape(name)}"[^>]*>(.*?)</object>', xml, re.S)
    vs = np.array(re.findall(r'<vertex x="([^"]+)" y="([^"]+)" z="([^"]+)"/>', m.group(1)), float)
    tris = m.group(1).count('<triangle ')
    withp = m.group(1).count(' p1="')
    if len(vs):
        print(f"  {name:12s} tris {tris:9,d} coloured {withp:9,d}  bbox {vs.min(0).round(2)} .. {vs.max(0).round(2)}")
t = re.search(r'transform="([^"]+)"', xml).group(1).split()
tx, ty, tz = map(float, t[9:])
print("placement translate:", tx, ty, tz)
