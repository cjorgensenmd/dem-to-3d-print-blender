"""Cross-section of the tallest test tile near its east edge, before vs after.
usage: plot_edge_section.py <old out folder> <new out folder> <png>"""
import sys, numpy as np, matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection
def read(path):
    d=open(path,'rb').read(); n=int.from_bytes(d[80:84],'little')
    return np.frombuffer(d,dtype=np.dtype([('n','<3f4'),('v','<9f4'),('a','<u2')]),count=n,offset=84)['v'].reshape(-1,3,3).astype(float)
def section(T, y0):
    segs=[]; d=T[:,:,1]-y0; m=(d.min(1)<0)&(d.max(1)>0)
    for tri,dd in zip(T[m],d[m]):
        pts=[]
        for a,b in ((0,1),(1,2),(2,0)):
            if (dd[a]<0)!=(dd[b]<0):
                t=dd[a]/(dd[a]-dd[b]); p=tri[a]+t*(tri[b]-tri[a]); pts.append((p[0],p[2]))
        if len(pts)==2: segs.append(pts)
    return segs
tile='LD32261344'
old=read(f'{sys.argv[1]}/{tile}/{tile}_terrain.stl'); new=read(f'{sys.argv[2]}/{tile}/{tile}_terrain.stl')
V=old.reshape(-1,3); xe=V[:,0].max(); e=V[np.abs(V[:,0]-xe)<0.05]; b=np.floor(e[:,1]).astype(int)
y0=max(np.unique(b), key=lambda u: e[b==u,2].max()-e[b==u,2].min())+0.5
fig,axs=plt.subplots(1,2,figsize=(11,6),sharey=True)
for ax,T,title in ((axs[0],old,'Before: trunk leans all the way to the edge'),(axs[1],new,'After: trunk goes vertical 3 mm from the edge')):
    ax.add_collection(LineCollection(section(T,y0),colors='k',linewidths=1))
    ax.axvline(xe,color='tab:red',ls='--',lw=1); ax.text(xe-0.6,V[:,2].min()+2,'tile edge',color='tab:red',ha='right',rotation=90)
    ax.set_xlim(xe-30,xe+6); ax.set_ylim(V[:,2].min()-2,V[:,2].max()+3); ax.set_aspect('equal'); ax.set_title(title,fontsize=11); ax.set_xlabel('mm')
axs[0].set_ylabel('mm')
fig.suptitle('Tallest test tile, cross-section at its east edge (20° taper to force the case)')
plt.tight_layout(); plt.savefig(sys.argv[3],dpi=110)
