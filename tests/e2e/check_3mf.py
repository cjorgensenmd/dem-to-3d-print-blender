import zipfile, re, struct, glob, os, sys, time
import numpy as np
import xml.etree.ElementTree as ET
ns={'m':'http://schemas.microsoft.com/3dmanufacturing/core/2015/02'}
def stl_count(p):
    d=open(p,'rb').read(84); return struct.unpack('<I',d[80:84])[0]
def stl_bbox(p):
    d=open(p,'rb').read(); n=struct.unpack('<I',d[80:84])[0]
    v=np.frombuffer(d[84:84+n*50],dtype=np.dtype([('n','<f4',3),('v','<f4',(3,3)),('a','<u2')]))['v'].reshape(-1,3)
    return v.min(0), v.max(0)
for f in sorted(glob.glob(sys.argv[1]+"/*/*.3mf")):
    z=zipfile.ZipFile(f); root=ET.fromstring(z.read("3D/3dmodel.model"))
    folder=os.path.dirname(f); tile=os.path.basename(folder)
    for obj in root.findall(".//m:object",ns):
        name=obj.get("name"); tris=obj.findall(".//m:triangle",ns); vs=obj.findall(".//m:vertex",ns)
        V=np.array([[float(v.get(a)) for a in "xyz"] for v in vs])
        T=np.array([[int(t.get(a)) for a in ("v1","v2","v3")] for t in tris])
        stl=f"{folder}/{tile}_{name}.stl"; smin,smax=stl_bbox(stl)
        print(f"{os.path.basename(f):24s} {name:8s} tris {len(T):7d} (stl {stl_count(stl):7d})  idx ok {T.max()<len(V)}  bbox diff {np.abs(np.r_[V.min(0)-smin,V.max(0)-smax]).max():.4f} mm")
    print("   build items:", len(root.findall(".//m:item",ns)))
