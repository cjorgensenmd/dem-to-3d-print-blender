import numpy as np, struct, sys
def load(p):
    d=open(p,'rb').read(); n=struct.unpack('<I',d[80:84])[0]
    a=np.frombuffer(d[84:84+n*50],dtype=np.dtype([('n','<f4',3),('v','<f4',(3,3)),('a','<u2')]))
    return a['v'].astype(float)
T=load(sys.argv[1]); v=T.reshape(-1,3); zb=v[:,2].min()
e1=T[:,1]-T[:,0]; e2=T[:,2]-T[:,0]; n=np.cross(e1,e2); area=np.linalg.norm(n,axis=1)/2
n=n/np.maximum(np.linalg.norm(n,axis=1),1e-12)[:,None]; c=T.mean(1)
down=(n[:,2]<-0.01)&(c[:,2]>zb+0.05)&(area>1e-8)
ang=np.degrees(np.arcsin(np.clip(-n[:,2],-1,1)))
for lo,hi in ((0,12),(12,40),(40,46),(46,56),(56,59.5),(59.5,60.5),(60.5,63),(63,70),(70,89.5),(89.5,90.1)):
    m=down&(ang>=lo)&(ang<hi); print(f"{lo:5}-{hi:5}: {area[m].sum():9.1f} mm2  n={m.sum()}")
bad=down&(ang>=60.5)
cb=c[bad]; ab=area[bad]
holes=np.array([[20,20],[180,20],[20,180],[180,180]])
dh=np.min(np.linalg.norm(cb[:,None,:2]-holes[None],axis=2),axis=1)
print("bad area near holes(<2mm):", ab[dh<2].sum().round(1), " elsewhere:", ab[dh>=2].sum().round(1))
o=cb[dh>=2]; oa=ab[dh>=2]
if len(o):
    print("elsewhere z above bed: ", np.percentile(o[:,2]-zb,[5,50,95]).round(2))
    idx=np.argsort(-oa)[:10]; print(np.c_[o[idx]-[0,0,zb], oa[idx], ang[bad][dh>=2][idx]].round(2))
flat=down&(ang>=89.5)
cf=c[flat]; af=area[flat]
dh=np.min(np.linalg.norm(cf[:,None,:2]-holes[None],axis=2),axis=1)
print("flat ceilings: near holes", af[dh<2].sum().round(1), "elsewhere", af[dh>=2].sum().round(1))
o=cf[dh>=2]; 
if len(o): print("elsewhere xy range", o[:,0].min().round(1),o[:,0].max().round(1),o[:,1].min().round(1),o[:,1].max().round(1), "z above bed", np.unique(np.round(o[:,2]-zb,1))[:10])
if len(o):
    oa=af[dh>=2]
    for lab,m in (("y<6 (trench test)",o[:,1]<6),("other",o[:,1]>=6)):
        print(lab, oa[m].sum().round(1), "n", m.sum())
    m=o[:,1]>=6
    print(np.c_[o[m][:12]-[0,0,zb], oa[m][:12]].round(2))
