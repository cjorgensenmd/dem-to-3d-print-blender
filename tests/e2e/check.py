import numpy as np, struct, sys
sys.path.insert(0,'/home/claude/test')
def load(p):
    d=open(p,'rb').read(); n=struct.unpack('<I',d[80:84])[0]
    a=np.frombuffer(d[84:84+n*50],dtype=np.dtype([('n','<f4',3),('v','<f4',(3,3)),('a','<u2')]))
    return a['v'].astype(float)
def edge_top(T, axis, side):
    v=T.reshape(-1,3); zb=v[:,2].min()
    lo=v[:,axis].min(); hi=v[:,axis].max(); val = hi if side=='max' else lo
    m=np.abs(v[:,axis]-val)<1e-3
    o=1-axis; pts=v[m]
    xs=np.linspace(pts[:,o].min()+1, pts[:,o].max()-1, 40)
    tops=[]
    for x in xs:
        sel=np.abs(pts[:,o]-x)<0.3
        tops.append(pts[sel,2].max()-zb if sel.any() else np.nan)
    rel=np.linspace(0,1,40)
    return np.array(tops), zb, (pts[:,o].min(), pts[:,o].max())
A=load('out/LD32251344_terrain.stl'); B=load('out/LD32251345_terrain.stl'); C=load('out/LD32261344_terrain.stl')
for nm,T in (("44",A),("45",B),("61",C)):
    v=T.reshape(-1,3); print(nm, "bed z", v[:,2].min().round(3), "x", v[:,0].min().round(1), v[:,0].max().round(1), "y", v[:,1].min().round(1), v[:,1].max().round(1))
tA,_,_=edge_top(A,1,'max'); tB,_,_=edge_top(B,1,'min')
print("shared edge 44 north vs 45 south: max |diff| mm", np.nanmax(np.abs(tA-tB)).round(3))
tA2,_,_=edge_top(A,0,'max'); tC,_,_=edge_top(C,0,'min')
print("shared edge 44 east vs 61 west: max |diff| mm", np.nanmax(np.abs(tA2-tC)).round(3))
