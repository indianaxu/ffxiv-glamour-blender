"""Read VMD 2.0 curves without MMD or Blender. Native axes: +Y up, +Z front."""
from __future__ import annotations
from collections import defaultdict
from bisect import bisect_right
from math import sin,cos,acos,radians,tan
import struct, json, math, unicodedata
import numpy as np

def normname(x):return unicodedata.normalize('NFKC',x).strip()
def decode(b):return normname(b.split(b'\0',1)[0].decode('cp932','replace'))
def unit(a):return a/max(np.linalg.norm(a),1e-10)
def rot(q):
    x,y,z,w=q;d=2./max(1.e-12,x*x+y*y+z*z+w*w)
    return np.array([[1-d*(y*y+z*z),d*(x*y-z*w),d*(x*z+y*w)],
        [d*(x*y+z*w),1-d*(x*x+z*z),d*(y*z-x*w)],
        [d*(x*z-y*w),d*(z*y+x*w),1-d*(x*x+y*y)]])
def swing(a,b):
    x=unit(a);y=unit(b);q=np.cross(x,y);w=1.+x@y
    if w<1e-8:q=np.cross(x,[1,0,0] if abs(x[0])<.9 else [0,1,0])
    return rot((*q,w))

def bez(t,b):
    a,c,d,e=b
    if a==c and d==e:return t
    a/=127.;c/=127.;d/=127.;e/=127.
    l,h=0.,1.
    for _ in range(13):
        k=(l+h)*.5;j=1.-k
        if k*(3*j*(j*a+k*d)+k*k)<t:l=k
        else:h=k
    return k*(3*j*(j*c+k*e)+k*k)

def slerp(a,b,t):
    d=float(a@b)
    if d<0:d=-d;b=-b
    if d>.9995:return unit(a+(b-a)*t)
    theta=acos(min(1,d))
    return (a*sin((1-t)*theta)+b*sin(t*theta))/sin(theta)

class Track:
    def __init__(self,items):
        table={x[0]:x[1:] for x in items}
        self.keys=sorted(table);self.data=[table[i] for i in self.keys]
    def at(self,f):
        k=bisect_right(self.keys,f)
        if not k:return self.data[0],None,0
        if k==len(self.keys) or f-self.keys[k-1]<1e-6:return self.data[k-1],None,0
        return self.data[k-1],self.data[k],(f-self.keys[k-1])/(self.keys[k]-self.keys[k-1])
    def bone(self,f):
        a,b,t=self.at(f)
        if b is None:return a[0],rot(a[1])
        curve=b[2]
        p=a[0] if np.array_equal(a[0],b[0]) else a[0]+(b[0]-a[0])*[bez(t,curve[i:16:4])for i in range(3)]
        return p,rot(slerp(a[1],b[1],bez(t,curve[3:16:4])))
    def scalar(self,f):
        a,b,t=self.at(f)
        return a[0] if not b else a[0]+(b[0]-a[0])*t

class Vmd:
    def __init__(self,raw):
        if not raw.startswith(b'Vocaloid Motion Data 0002') or len(raw)<54:raise ValueError('需要 VMD 2.0 格式的动作文件')
        self.at=50;self.end=0;self.model=decode(raw[30:50]);self.ik={};self.nkeys=0
        def take(fmt):
            vals=struct.unpack_from('<'+fmt,raw,self.at);self.at+=struct.calcsize('<'+fmt);return vals
        def rows(fmt,cap=800000):
            if self.at==len(raw):return
            count=take('I')[0];size=struct.calcsize('<'+fmt)
            if count>cap or self.at+size*count>len(raw):raise ValueError('VMD 轨道数据不完整或过大')
            for _ in range(count):yield take(fmt)
        def frame(f):
            if f>108000:raise ValueError('仅支持一小时以内的 VMD')
            self.end=max(self.end,f)
        bones=defaultdict(list);morphs=defaultdict(list);cam=[];ik=defaultdict(list)
        for n,f,x,y,z,a,b,c,d,ip in rows('15sI7f64s'):
            frame(f);self.nkeys+=1
            if not all(math.isfinite(x) and abs(x)<1e5 for x in (x,y,z,a,b,c,d)):raise ValueError('VMD 骨骼出现无效数值')
            bones[decode(n)].append((f,np.array([x,y,-z]),unit(np.array([-a,-b,c,d])),ip[:16]))
        for n,f,w in rows('15sIf',300000):
            frame(f)
            if not math.isfinite(w):raise ValueError('VMD 表情权重无效')
            morphs[decode(n)].append((f,w))
        for f,d,x,y,z,rx,ry,rz,b,angle,ortho in rows('I7f24sIB',110000):
            frame(f)
            if not all(math.isfinite(x) and abs(x)<1e6 for x in (x,y,z,d,rx,ry,rz)):raise ValueError('VMD 镜头出现无效数值')
            cam.append((f,np.array([x,y,-z,rx,ry,rz,-d,max(1,min(175,angle))]),b,ortho))
        for _ in rows('I6f'):pass
        for _ in rows('IBf'):pass
        for f,visible in rows('IB',110000):
            for k,enabled in rows('20sB',2048):ik[decode(k)].append((f,enabled))
        self.bones={k:Track(v) for k,v in bones.items()}
        self.morphs={k:Track(v) for k,v in morphs.items()}
        self.cameras=Track(cam) if cam else None
        self.ik={k:Track(v) for k,v in ik.items()}
        if not (bones or morphs or cam):raise ValueError('没有人物、表情或镜头轨道')
    def camera(self,t,scale=.08,height=0.):
        a,b,q=self.cameras.at(t*30)
        values=a[0]
        if b:
            u=[bez(q,(x[0],x[2],x[1],x[3])) for x in (b[1][j:j+4] for j in range(0,24,4))]
            values=values+(b[0]-values)*[u[0],u[1],u[2],u[3],u[3],u[3],u[4],u[5]]
        x,y,z,ax,ay,az,d,fov=values
        # MMD target, orientation, signed dolly, vertical FOV. Z reflection.
        rx=np.array([[1,0,0],[0,cos(ax),-sin(ax)],[0,sin(ax),cos(ax)]])
        ry=np.array([[cos(ay),0,sin(ay)],[0,1,0],[-sin(ay),0,cos(ay)]])
        rz=np.array([[cos(az),sin(az),0],[-sin(az),cos(az),0],[0,0,1]])
        m=np.eye(4);m[:3,:3]=ry@rx@rz
        m[:3,3]=np.array([x,y,z])*scale+[0.,height,0.]+m[:3,2]*d*scale
        return m,float(fov),int(a[2]),max(.01,abs(float(d)*scale)*tan(radians(fov)/2))

def camera_inputs(render,scene,view_only=False):
    from static_material_inputs import camera_payload
    m,fov,ortho,radius=scene.r5_camera;view=np.linalg.inv(m)
    render.light_camera_position=tuple(m[:3,3]);render.light_camera_rotation=tuple(map(tuple,view[:3,:3]))
    if view_only:return view
    near,far=.01,10.
    proj=np.zeros((4,4))
    if ortho:
        proj[1,1]=1/radius;proj[2,2]=1/(far-near);proj[2,3]=far/(far-near);proj[3,3]=1.
    else:
        proj[1,1]=1/tan(radians(fov)*.5);proj[2,3]=.1;proj[3,2]=-1.
    proj[0,0]=proj[1,1]*render.height/render.width
    dx,dy=getattr(render,'sample_offset',(0.,0.))
    proj[0,3 if ortho else 2]+=(2 if ortho else -2)*dx/render.width
    proj[1,3 if ortho else 2]-=(2 if ortho else -2)*dy/render.height
    return camera_payload(view,proj),view

def _vec(v,n):
    if v is None:return None
    if isinstance(v,str):v=v.strip('[](){}<> ').split(',')
    if isinstance(v,dict):v=[v.get(k,v.get(k.upper()))for k in 'xyzw'[:n]]
    a=np.asarray(v,dtype=float)
    if a.shape!=(n,) or not np.isfinite(a).all() or np.max(np.abs(a))>10000:raise ValueError('POSE 坐标或旋转不正确')
    return a

def read_pose(raw):
    if len(raw)>16*1024**2:raise ValueError('姿势文件超过 16 MB')
    r=json.loads(raw.decode('utf-8-sig'));poses={}
    if not isinstance(r,dict):raise ValueError('请提供一个 .pose 文件')
    if r.get('TypeName') in ('Anamnesis Pose','Brio Pose'):
        from animation.pose_file import _parse_pose
        _parse_pose(raw)
    for name,b in (r.get('Bones') or r.get('bones') or {}).items():
        if not b:continue
        q=_vec(b.get('Rotation',b.get('rotation')),4)
        if q is not None and np.linalg.norm(q)<1.e-8:raise ValueError('姿势含有无效的骨骼旋转 '+str(name))
        p=_vec(b.get('Position',b.get('position')),3)
        s=_vec(b.get('Scale',b.get('scale')),3)
        if q is not None or p is not None or s is not None:poses[name]=(p,q,s)
    if not poses:raise ValueError('未找到 Anamnesis 骨骼字典 Bones')
    return poses
