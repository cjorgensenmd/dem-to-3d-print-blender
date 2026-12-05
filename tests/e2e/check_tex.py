import numpy as np, struct, zlib, re
from pyproj import Transformer
def read_png(p):
    d=open(p,'rb').read(); i=8; idat=b''; 
    while i<len(d):
        n=struct.unpack('>I',d[i:i+4])[0]; t=d[i+4:i+8]; c=d[i+8:i+8+n]
        if t==b'IHDR': w,h=struct.unpack('>II',c[:8])
        if t==b'IDAT': idat+=c
        i+=12+n
    raw=np.frombuffer(zlib.decompress(idat),np.uint8).reshape(h,1+w*3)
    return raw[:,1:].reshape(h,w,3)
tr=Transformer.from_crs(3857,26913,always_xy=True)
tiles={"LD32251344":(0,0),"LD32251345":(0,1),"LD32261344":(1,0)}
for name,(ox,oy) in tiles.items():
    img=read_png(f"out/{name}_terrain.png"); H,W,_=img.shape; M=H-16
    x0=-11660000+ox*760+0.5; x1=x0+759; y0=4705000+oy*760+0.5; y1=y0+759
    j=np.arange(5,M-5,7); i=np.arange(5,W-5,7); I,J=np.meshgrid(i,j)
    x=x0+(I+0.5)*(x1-x0)/W; y=y1-(J+0.5)*(y1-y0)/M
    E,N=tr.transform(x,y)
    eR=np.mod(E,100)*2.55; eG=np.mod(N,100)*2.55
    R=img[J,I,0].astype(float); G=img[J,I,1].astype(float)
    def err(a,b):
        d=np.abs(a-b); d=np.minimum(d, 255-d); return d/2.55
    eE=err(R,eR); eN=err(G,eG)
    ok=(np.mod(E,100)>2)&(np.mod(E,100)<98)&(np.mod(N,100)>2)&(np.mod(N,100)<98)
    print(f"{name}: easting offset median {np.median(eE[ok]):.2f} m, p95 {np.percentile(eE[ok],95):.2f} m; northing median {np.median(eN[ok]):.2f} m, p95 {np.percentile(eN[ok],95):.2f} m; base strip color {img[-8,10]}")
# OBJ vs STL bbox
def stl_bbox(p):
    d=open(p,'rb').read(); n=struct.unpack('<I',d[80:84])[0]
    a=np.frombuffer(d[84:84+n*50],dtype=np.dtype([('n','<f4',3),('v','<f4',(3,3)),('a','<u2')]))['v'].reshape(-1,3)
    return a.min(0),a.max(0)
for name in tiles:
    v=np.array([list(map(float,l.split()[1:4])) for l in open(f"out/{name}_terrain.obj") if l.startswith('v ')])
    smin,smax=stl_bbox(f"out/{name}_terrain.stl")
    print(name, "OBJ vs STL bbox max diff (mm):", np.abs(np.r_[v.min(0)-smin, v.max(0)-smax]).max().round(4), " verts", len(v))
print(open("out/LD32251344_terrain.mtl").read())
