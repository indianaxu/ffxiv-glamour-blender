"""Pack source UV charts without stacking mirrored faces for directional shading."""
from collections import defaultdict
import math
import numpy as np

def _components(tri,uv,*,per_vertex=False):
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
        # A surface UV is a vertex attribute. Only the light chart can split a seam.
        orientation=bool(winding[i]<0)
        keys=(a,b,c) if per_vertex else ((min(j,k),max(j,k),orientation) for j,k in ((a,b),(b,c),(c,a)))
        for key in keys:
            if key in link:root[find(i)]=find(link[key])
            else:link[key]=i
    islands=defaultdict(list)
    for i in range(n):islands[find(i)].append(i)
    return [np.asarray(v,dtype=np.intp) for v in islands.values()]

def _arrange(dims,span,gap,*,integral=False,turns=True):
    """Deterministic shelf packing, with optional 90 degree turns and a free outer gutter."""
    blocks=[(h,w,i,True) if turns and w<h else (w,h,i,False) for i,(w,h) in enumerate(dims)]
    blocks.sort(reverse=True,key=None if turns else lambda b:(b[1],b[0]))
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
    if integral:
        # Never round a solved floating scale up: that can spill into an adjacent island.
        lo,hi=1,math.floor(hi)
        if hi<1 or fit(1) is None:return None
        while lo<hi:
            mid=(lo+hi+1)//2
            if fit(mid) is None:hi=mid-1
            else:lo=mid
        return fit(lo),lo
    for _ in range(14):
        mid=(lo+hi)*.5
        if fit(mid):lo=mid
        else:hi=mid
    if lo<=0:
        if gap>1:return _arrange(dims,span,gap-1)
        raise ValueError('光照 UV 岛过多，无法在高清图集中安全分隔')
    return fit(lo),lo

def _phase(scale):
    # Keep original texel centres (n + .5) at output centres after integer magnification.
    return .5 if scale%2==0 else 0.

def surface_uv(mesh,size,grid,decal=None):
    """Return a source-aligned surface chart, or None for the regular full-span bake."""
    if grid is None:return None
    uv=np.asarray(mesh['vertices']['uv'][:,:2],dtype=float)
    if not np.isfinite(uv).all():raise ValueError('UV 数据异常')
    tri=np.asarray(mesh['indices']).reshape(-1,3)
    used=uv[np.unique(tri)]
    if np.any(np.ptp(used,axis=0)<1.e-8):return None
    if decal is not None:
        islands=_components(tri,uv,per_vertex=True)
        corners=_aligned_islands(uv[tri],islands,size,grid,decal[tri],per_vertex=True)
        if corners is not None:
            # Per-vertex islands never rotate or reflect the normal map's tangent basis.
            coords=np.zeros_like(uv,dtype='<f4')
            coords[tri.ravel()]=corners.reshape(-1,2)
            return coords
    low=np.floor(used.min(0)*grid)
    dims=np.ceil(used.max(0)*grid)-low
    scale=math.floor((size-8)/max(dims))
    if scale<1:return None
    coords=((uv*grid-low)*scale+4+_phase(scale))/size
    return np.ascontiguousarray(coords,dtype='<f4')

def _aligned_islands(d,islands,size,grid,decal=None,*,per_vertex=False):
    # An integer origin per island preserves UV repeats and phase across mirrored seams.
    tex=d*grid
    low=np.floor([tex[g].min(axis=(0,1)) for g in islands])
    high=np.ceil([tex[g].max(axis=(0,1)) for g in islands])
    dims=np.maximum(high-low,1)
    solved=_arrange(dims,size,5,integral=True,turns=not per_vertex)
    if solved is None:return None
    blocks,scale=solved
    scales=np.full(len(islands),scale,dtype=int)
    if decal is not None:
        # A crest can occupy a tiny part of the base texture but span a whole
        # second texture. Spend spare area here without reducing any other chart.
        spans=np.array([np.ptp(decal[g],axis=(0,1)) for g in islands])
        want=np.ceil(2*np.max(spans/dims,axis=1))
        want=np.where(spans.min(axis=1)>0,want,0)
        want=np.clip(want,scale,size).astype(int)
        while np.any(want>scale):
            larger=_arrange(dims*want[:,None],size,5,integral=True,turns=not per_vertex)
            if larger is not None:
                blocks=larger[0]
                scales=want
                break
            want=(want+scale)//2
        if per_vertex and not np.any(scales>scale):return None
    coords=np.empty_like(d,dtype='<f4')
    for i,group in enumerate(islands):
        x,y,turn=blocks[i]
        scale=scales[i]
        mapped=(tex[group]-low[i])*scale+_phase(scale)
        if turn:mapped=mapped[:,:,[1,0]]
        coords[group]=(mapped+(x,y))/size
    return coords

def directional_uv(mesh,size,grid=None,decal=None):
    raw=mesh['vertices'];tri=np.asarray(mesh['indices']).reshape(-1,3)
    uv=np.asarray(raw['uv'][:,:2],dtype=float)
    if not np.isfinite(uv).all():raise ValueError('UV 数据异常')
    pos=np.asarray(mesh['posed_positions'],dtype=float)
    islands=_components(tri,uv)
    d=uv[tri]
    coords=_aligned_islands(d,islands,size,grid,None if decal is None else decal[tri]) if grid is not None else None
    if coords is None:coords=_weighted_islands(d,pos[tri],islands,size)
    if not (np.isfinite(coords).all() and coords.min()>=0 and coords.max()<=1):raise ValueError('UV 图集超出范围')
    # Expand only the transient raster inputs, never the delivered mesh or its weights.
    flat=np.asarray(tri.ravel())
    m={**mesh,'indices':np.arange(len(flat),dtype='<u4'),'vertices':raw[flat].copy(),
       'posed_positions':pos[flat].copy()}
    return m,np.ascontiguousarray(coords.reshape(-1,2),dtype='<f4')

def _weighted_islands(d,q,islands,size):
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
    placements,scale=_arrange(s,size,5)
    coords=np.zeros_like(d,dtype='<f4')
    for i,group in enumerate(islands):
        low,aspect=uv_boxes[i]
        mapped=(d[group]-low)*np.array((math.sqrt(aspect),1/math.sqrt(aspect)))
        mapped*=np.clip((area3[i]/norm)**.24,.38,2.8)*scale
        x,y,turn=placements[i]
        if turn:mapped=mapped[:,:,[1,0]]
        coords[group]=(mapped+(x,y))/size
    return coords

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
