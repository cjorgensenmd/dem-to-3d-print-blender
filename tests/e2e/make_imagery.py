import numpy as np, tifffile
from pyproj import Transformer
t=Transformer.from_crs(3857,26913,always_xy=True)
xs=[-11660000-50, -11660000+1520+50]; ys=[4705000-50, 4705000+1520+50]
E,N=t.transform([xs[0],xs[1],xs[1],xs[0]],[ys[0],ys[0],ys[1],ys[1]])
e0,e1=min(E)-20,max(E)+20; n0,n1=min(N)-20,max(N)+20
res=0.6
emid=(e0+e1)/2
def pattern(EE,NN):
    r=(np.mod(EE,100)*2.55).astype(np.uint8); g=(np.mod(NN,100)*2.55).astype(np.uint8); b=np.full(EE.shape,128,np.uint8)
    return np.dstack([r,g,b])
for name,(a,b) in (("west",(e0,emid+30)),("east",(emid-30,e1))):
    w=int((b-a)/res); h=int((n1-n0)/res)
    ee=a+(np.arange(w)+0.5)*res; nn=n1-(np.arange(h)+0.5)*res
    EE,NN=np.meshgrid(ee,nn)
    img=pattern(EE,NN)
    img[:5,:]=0; img[-5:,:]=0   # black no-data rows
    keys=[1,1,0,3, 1024,0,1,1, 1025,0,1,1, 3072,0,1,26913]
    tifffile.imwrite(f"imagery/naip_{name}.tif", img, photometric='rgb',
        extratags=[(33550,'d',3,(res,res,0.0),False),(33922,'d',6,(0,0,0,a,n1,0),False),(34735,'H',len(keys),keys,False)])
    print(name, w, h, a, b)
