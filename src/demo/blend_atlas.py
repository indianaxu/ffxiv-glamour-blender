"""Pack source UV charts without stacking mirrored faces for directional shading."""
from collections import defaultdict
import math
import numpy as np

def _components(tri,uv):
    # Separate mirrored islands even where two halves share a centre seam.
    n=len(tri)
    root=list(range(n))
    def find(x):
        while root[x]!=x:
            root[x]=root[root[x]]
            x=root[x]
        return x
    link={}
    q=uv[tri]
    s=q[:,1]-q[:,0];t=q[:,2]-q[:,0]
    winding=s[:,0]*t[:,1]-s[:,1]*t[:,0]
    for i,(a,b,c) in enumerate(tri.tolist()):
        orientation=bool(winding[i]<0)
        for j,k in ((a,b),(b,c),(c,a)):
            key=(min(j,k),max(j,k),orientation)
            if key in link:root[find(i)]=find(link[key])
            else:link[key]=i
    islands=defaultdict(list)
    for i in range(n):islands[find(i)].append(i)
    return [np.asarray(v,dtype=np.intp) for v in islands.values()]

def _arrange(dims,span,gap):
    """Deterministic shelf packing, with optional 90 degree turns and a free outer gutter."""
    blocks=sorted(((max(w,h),min(w,h),i,w<h)for i,(w,h)in enumerate(dims)),reverse=True)
    def fit(scale):
        shelves=[]
        used=0;output={}
        for major,minor,i,turn in blocks:
            w,h=max(2,math.ceil(major*scale))+gap*2,max(2,math.ceil(minor*scale))+gap*2
            if max(w,h)>span:return
            best=None
            for j,(x,y,hh) in enumerate(shelves):
                if hh>=h and x+w<=span:
                    score=(hh-h,span-x-w,j)
                    if best is None or score<best:best=score
            if best is None:
                if used+h>span:return
                x,y=0,used;shelves.append([w,used,h]);used+=h
            else:
                j=best[-1];x,y,_=shelves[j];shelves[j][0]+=w
            output[i]=(x+gap,y+gap,turn)
        return output
    lo,hi=0.,span/max(max(d) for d in dims)
    for _ in range(14):
        mid=(lo+hi)*.5
        if fit(mid):lo=mid
        else:hi=mid
    if lo<=0:
        if gap>1:return _arrange(dims,span,gap-1)
        raise ValueError('可用图幅不足，请选择更高分辨率')
    return fit(lo),lo

def directional_uv(mesh,size):
    raw=mesh['vertices'];tri=np.asarray(mesh['indices']).reshape(-1,3)
    uv=np.asarray(raw['uv'][:,:2],dtype=float)
    if not np.isfinite(uv).all():raise ValueError('UV 数据异常')
    pos=np.asarray(mesh['posed_positions'],dtype=float)
    islands=_components(tri,uv)
    # Use the actual proportions of the highest-resolution material texture when available.
    d=uv[tri];q=pos[tri]
    v=np.diff(d,axis=1);p=np.diff(q,axis=1)
    # Weight long charts by physical surface area to avoid overallocating tiny repeated ornaments.
    uv_boxes=[];sizes=[];area3=[]
    for group in islands:
        coords=d[group].reshape(-1,2)
        low=coords.min(0);high=coords.max(0)
        dims=np.maximum(high-low,1.e-7)
        du,dv=v[group,0],v[group,1]
        ds,dt=p[group,0],p[group,1]
        det=du[:,0]*dv[:,1]-du[:,1]*dv[:,0]
        ax=np.linalg.norm(ds*dv[:,1:]-dt*du[:,1:],axis=1)
        ay=np.linalg.norm(dt*du[:,:1]-ds*dv[:,:1],axis=1)
        ratio=np.clip(float(np.sum(ax)/max(np.sum(ay),1e-8)),.16,6.)
        dims*=np.array([math.sqrt(ratio),1/math.sqrt(ratio)])
        ar3=np.linalg.norm(np.cross(ds,dt),axis=1).sum()
        area3.append(max(ar3,1.e-12)/max(np.abs(det).sum(),1.e-13))
        sizes.append(dims)
        uv_boxes.append((low,ratio))
    s=np.array(sizes)
    norm=max(float(np.median(area3)),1.e-10)
    s*=np.clip(np.power(np.array(area3)/norm,.24),.38,2.8)[:,None]
    placements,scale=_arrange(s,size,5 if size>1024 else 3)
    coords=np.zeros_like(d,dtype='<f4')
    for i,group in enumerate(islands):
        low,aspect=uv_boxes[i]
        mapped=(d[group]-low)*np.array((math.sqrt(aspect),1/math.sqrt(aspect)))
        mapped*=np.clip((area3[i]/norm)**.24,.38,2.8)*scale
        x,y,turn=placements[i]
        if turn:mapped=mapped[:,:,[1,0]]
        coords[group]=(mapped+(x,y))/size
    if not (np.isfinite(coords).all() and coords.min()>=0 and coords.max()<=1):raise ValueError('UV 图集超出范围')
    # Expand only the transient raster inputs, never the delivered mesh or its weights.
    flat=np.asarray(tri.ravel())
    m={**mesh,'indices':np.arange(len(flat),dtype='<u4'),'vertices':raw[flat].copy(),
       'posed_positions':pos[flat].copy()}
    return m,np.ascontiguousarray(coords.reshape(-1,2),dtype='<f4')

def edge_map(covered,steps=8):
    """Nearest-island extension. Compute once, reuse on all angles without filling transparent holes."""
    h,w=covered.shape
    src=np.arange(h*w,dtype=np.int32).reshape(h,w)
    src[~covered]=-1
    labels=np.pad(src,1,constant_values=-1)
    center=labels[1:-1,1:-1]
    for _ in range(steps):
        edge=(center==-1)&((labels[:-2,1:-1]!=-1)|(labels[2:,1:-1]!=-1)|
                           (labels[1:-1,:-2]!=-1)|(labels[1:-1,2:]!=-1))
        y,x=np.nonzero(edge);y+=1;x+=1
        selected=labels[y-1,x]
        for dy,dx in ((1,0),(0,-1),(0,1)):
            np.copyto(selected,labels[y+dy,x+dx],where=selected<0)
        labels[y,x]=selected
    dst=np.flatnonzero((center>=0)&~covered)
    return dst,center.ravel()[dst]

def extend(arr,pair):
    v=np.ascontiguousarray(arr)
    pixels=v.reshape(-1,v.shape[-1])
    pixels[pair[0]]=pixels[pair[1]]
    return v
