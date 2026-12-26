"""XAT camera tracks for the offline preview and Blender sampler (actor-local, 30 Hz)."""
import math
import struct
import numpy as np
from r5_vmd import rot

class Xcp:
    """One XYZ position, XYZW orientation and vertical field of view per sample."""
    fps=30
    def __init__(self,data):
        if len(data)<8 or data[:4]!=b'XCP1':
            raise ValueError('无法识别 XCP1 镜头文件，请检查文件类型。')
        count=struct.unpack_from('<I',data,4)[0]
        if not 3<=count<=108002 or len(data)!=8+32*count:
            raise ValueError('XCP 镜头不完整或长度超过一小时。')
        # The XAT playback convention reserves the final record. Do not
        # interpolate towards that end marker or stretch a take to the music.
        values=np.frombuffer(data,dtype='<f4',offset=8).reshape(count,8)[:-1].astype(np.float64)
        length=np.linalg.norm(values[:,3:7],axis=1)
        if (not np.isfinite(values).all() or np.any(np.abs(values[:,:3])>10000)
                or np.any(length<.5) or np.any(length>1.5)
                or np.any(values[:,7]<.005) or np.any(values[:,7]>=math.pi-.005)):
            raise ValueError('XCP 镜头含有无效的位置、旋转或视角。')
        values[:,3:7]/=length[:,None]
        values.setflags(write=False)
        self.keys=values
        self.end=len(values)-1

    def camera(self,t,scale=1.,height=0.,back=0.):
        if (not math.isfinite(t) or not math.isfinite(scale) or not .05<=scale<=10.
                or not math.isfinite(height) or abs(height)>10.
                or not math.isfinite(back) or not 0.<=back<=10.):
            raise ValueError('XCP 镜头参数无效。')
        frame=min(self.end,max(0.,t*self.fps))
        i=min(int(frame),self.end-1)
        mix=frame-i
        a,b=self.keys[i:i+2]
        # The actor's base transform is identity in wardrobe space. Both
        # this preview and the Blender camera look down their local -Z axis.
        sign=1. if np.dot(a[3:7],b[3:7])>=0 else -1.
        orientation=a[3:7]*(1.-mix)+b[3:7]*(mix*sign)
        pose=np.eye(4)
        pose[:3,:3]=rot(orientation)
        pose[:3,3]=(a[:3]*(1.-mix)+b[:3]*mix)*scale
        pose[1,3]+=height
        if back:pose[:3,3]+=pose[:3,2]*back
        degrees=math.degrees(a[7]*(1.-mix)+b[7]*mix)
        return pose,degrees,0,1.
