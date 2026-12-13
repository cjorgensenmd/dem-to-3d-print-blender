"""How far down each tile edge is flat wall (where it would touch the next tile).
usage: check_edge_contact.py <out folder>"""
import sys, glob, os, numpy as np
sys.path.insert(0, os.path.dirname(__file__))
def read(path):
    d=open(path,'rb').read(); n=int.from_bytes(d[80:84],'little')
    return np.frombuffer(d,dtype=np.dtype([('n','<3f4'),('v','<9f4'),('a','<u2')]),count=n,offset=84)['v'].reshape(-1,3).astype(float)
for f in sorted(glob.glob(os.path.join(sys.argv[1],'*','*_terrain.stl'))):
    V=read(f); lo,hi=V.min(0),V.max(0); worst=[]
    for ax,val,other in ((0,lo[0],1),(0,hi[0],1),(1,lo[1],0),(1,hi[1],0)):
        e=V[np.abs(V[:,ax]-val)<0.05]
        b=np.floor(e[:,other]/1.0).astype(int)   # 1 mm bins along the edge
        depth=[e[b==u,2].max()-e[b==u,2].min() for u in np.unique(b)]
        worst.append(max(depth))
    print(f"{os.path.basename(f):28s} tile height {hi[2]-lo[2]:5.1f} mm; deepest flat edge contact W/E/S/N: "+" ".join(f"{w:5.1f}" for w in worst)+" mm")
