import numpy as np, struct, math
def load(p):
    d=open(p,'rb').read(); n=struct.unpack('<I',d[80:84])[0]
    a=np.frombuffer(d[84:84+n*50],dtype=np.dtype([('n','<f4',3),('v','<f4',(3,3)),('a','<u2')]))
    return a['v'].astype(float)
T=load('tile_terrain.stl')
v=T.reshape(-1,3)
print("bbox", v.min(0).round(2), v.max(0).round(2))
zb=v[:,2].min()
base=v[np.abs(v[:,2]-zb)<1e-3]
print("base footprint x", base[:,0].min().round(2), base[:,0].max().round(2), "y", base[:,1].min().round(2), base[:,1].max().round(2))
# edge wall heights: faces lying in plane x=0, x=200, y=0, y=200
def wall(axis,val):
    m=np.all(np.abs(T[:,:,axis]-val)<1e-3,axis=1)
    f=T[m]
    if len(f)==0: return None
    other=1-axis
    pts=f.reshape(-1,3)
    bins=np.round(pts[:,other]).astype(int)
    hs=[]
    for b in np.unique(bins):
        z=pts[bins==b,2]; hs.append(z.max()-z.min())
    return np.array(hs)
for name,ax,val in (("W",0,0),("E",0,200),("S",1,0),("N",1,200)):
    h=wall(ax,val)
    print(f"edge {name}: vertical wall height mm min {h.min():.2f} median {np.median(h):.2f} max {h.max():.2f}")
# overhang angles on downward faces not on the bed
e1=T[:,1]-T[:,0]; e2=T[:,2]-T[:,0]; n=np.cross(e1,e2); area=np.linalg.norm(n,axis=1)/2
n=n/np.maximum(np.linalg.norm(n,axis=1),1e-12)[:,None]
cz=T[:,:,2].mean(1)
down=(n[:,2]< -0.01)&(cz>zb+0.05)&(area>1e-6)
ang=np.degrees(np.arcsin(-n[down,2]))
w=area[down]
for lo,hi in ((0,40),(40,46),(46,50),(50,56),(56,60),(60,90)):
    m=(ang>=lo)&(ang<hi); print(f"overhang {lo}-{hi} deg: {w[m].sum():8.1f} mm2")
big=down.copy(); big[down]=ang>60
c=T[big].mean(1)
if len(c): print("faces >60deg at (sample):", c[:8].round(1).tolist())
holes=np.array([[20,20],[180,20],[20,180],[180,180]])
dh=np.min(np.linalg.norm(c[:,None,:2]-holes[None],axis=2),axis=1)
cc=c[dh>3]
print("n >60 faces not at holes:", len(cc))
if len(cc):
    import collections
    print("x range",cc[:,0].min().round(1),cc[:,0].max().round(1),"y range",cc[:,1].min().round(1),cc[:,1].max().round(1))
    print(np.round(cc[np.random.default_rng(0).choice(len(cc),min(12,len(cc)),replace=False)],1).tolist())
# finer wall measurement
for name,ax,val in (("W",0,0),("E",0,200),("S",1,0),("N",1,200)):
    m=np.all(np.abs(T[:,:,ax]-val)<1e-3,axis=1); f=T[m]
    o=1-ax
    # for each wall triangle, vertical span at its centroid line approx: sample line positions
    hs=[]
    for s in np.linspace(1,199,397):
        zs=[]
        for tri in f:
            p=tri[:,o]; z=tri[:,2]
            if p.min()<=s<=p.max() and p.max()-p.min()>1e-9:
                # intersect vertical line with triangle edges
                for a,b in ((0,1),(1,2),(2,0)):
                    if (p[a]-s)*(p[b]-s)<=0 and p[a]!=p[b]:
                        t=(s-p[a])/(p[b]-p[a]); zs.append(z[a]+t*(z[b]-z[a]))
        if zs: hs.append(max(zs)-min(zs))
    hs=np.array(hs)
    print(f"edge {name} (exact): wall min {hs.min():.2f} p5 {np.percentile(hs,5):.2f} median {np.median(hs):.2f} p95 {np.percentile(hs,95):.2f} max {hs.max():.2f}")
