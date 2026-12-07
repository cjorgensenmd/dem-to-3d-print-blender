import numpy as np, struct, sys, matplotlib
matplotlib.use("Agg"); import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection
def load(p):
    d=open(p,'rb').read(); n=struct.unpack('<I',d[80:84])[0]
    a=np.frombuffer(d[84:84+n*50],dtype=np.dtype([('n','<f4',3),('v','<f4',(3,3)),('a','<u2')]))
    return a['v'].astype(float)
def section(T, axis, val):
    other = 1-axis
    segs=[]
    s = T[:,:,axis]-val
    for tri, sv in zip(T, s):
        pts=[]
        for a,b in ((0,1),(1,2),(2,0)):
            if (sv[a]<0)!=(sv[b]<0):
                t=sv[a]/(sv[a]-sv[b]); p=tri[a]+t*(tri[b]-tri[a]); pts.append((p[other],p[2]))
        if len(pts)==2: segs.append(pts)
    return segs
tag=sys.argv[1]
T=load(f"tile_terrain_{tag}.stl"); zb=T[:,:,2].min()
cuts=[(1,110,"y = 110 mm (through a row of cells)"),(1,30,"y = 30 mm (near the south edge)"),(0,100,"x = 100 mm")]
fig,axs=plt.subplots(len(cuts),1,figsize=(13,3.3*len(cuts)))
for ax,(axis,val,title) in zip(axs,cuts):
    m=(T[:,:,axis].min(1)<=val)&(T[:,:,axis].max(1)>=val)
    segs=section(T[m],axis,val)
    segs=[[(x,z-zb) for x,z in s] for s in segs]
    ax.add_collection(LineCollection(segs,colors="#2e6b3a",linewidths=0.8))
    ax.set_xlim(-3,203); ax.set_ylim(-2, T[:,:,2].max()-zb+3); ax.set_aspect('equal')
    ax.set_title(f"Section at {title}",fontsize=10); ax.set_ylabel("mm above bed")
    ax.axhline(0,color="#999",lw=0.5)
plt.tight_layout(); plt.savefig(f"sections_{tag}.png",dpi=110)
