"""Native shader passes for the Blender export. Uses an isolated D3D device on the preview worker."""
from pathlib import Path
import copy
import struct
import math
import numpy as np
from PIL import Image

from pmx_material import MaterialBaker
from static_material_inputs import alpha_test_enabled,studio_camera,studio_buffers
from cn_offscreen_lighting import source_lighting
from blend_atlas import surface_uv,directional_uv,edge_map,extend

def _byte(x):
    return (np.clip(x,0.,1.)*255+.5).astype('u1')

def _srgb(linear):
    return np.where(linear<=.0031308,linear*12.92,1.055*np.maximum(linear,0.)**(1/2.4)-.055)

_LUT=_byte(_srgb((np.arange(256,dtype=np.float32)/255.)**2))

def _reset(b):
    r=b.renderer
    r.context(110,[])
    for resource in reversed(r.transient):r.probe.release(resource)
    r.transient.clear()

def _solid(scene,mesh,threshold=0.):
    if not alpha_test_enabled(scene.packages[mesh['shader_path']],mesh['constants']):return mesh
    for identifier,offset,size in scene.packages[mesh['shader_path']]['parameters']:
        if identifier==0x29ac0223 and size==4:
            data=bytearray(mesh['constants'])
            struct.pack_into('<f',data,offset,threshold)
            return {**mesh,'constants':bytes(data)}
    return mesh

def _flat(mesh):
    # Preserve tint, UV2, row lookup, hair attributes and all per-vertex inputs.
    v=mesh['vertices'].copy()
    v['normal']=(0.,0.,1.)
    v['packed']=(.5,1.,.5,1.)
    v['position'][:]=np.array([0.,.85,0.])+v['position']*.008
    return {**mesh,'vertices':v,'joint_matrices':np.repeat(np.eye(4)[None],len(mesh['palette']),axis=0)}

def _save(file,arr,pad=None):
    if pad is not None:arr=extend(arr,pad)
    Image.fromarray(arr).save(file,format='PNG',compress_level=3)

class BlendBaker:
    def __init__(self,scene,size,studio=None,check=lambda:None):
        self.size=size
        self.check=check
        self.scene=copy.copy(scene)
        self.scene.appearance=dict(scene.appearance)
        self._grids={}
        self._lighting=source_lighting(scene.pack)[:2]
        self._legacy=None
        if any(any(r['name']=='g_LightDirection' for side in ('vertex','pixel') for r in plan[side]['constants'])
               for m in scene.meshes for plan in m.get('plans',{}).values()):
            from render.legacy_lighting import source_direction
            self._legacy=source_direction(scene.pack)
        self.studio=studio
        self.baker=MaterialBaker(self.scene,size)
        self.base_camera=self.baker.renderer.camera_inputs
        self.camera(0)

    def camera(self,angle):
        s=self.scene
        cam,view=studio_camera(s.bounds,self.size,self.size,-float(angle))
        self.baker.renderer.camera_inputs=lambda obj,yaw:(cam,view)
        if self._legacy is not None:
            from render.legacy_lighting import camera_direction
            s.appearance['g_LightDirection']=camera_direction(self._legacy,view)
        ambient,fill=self._lighting
        if self.studio is not None:
            from render.studio_lighting import options,light_inputs
            ambient,fill=light_inputs(options(self.studio),ambient,fill,view=view)
        inst=np.frombuffer(studio_buffers(cam,self.size,self.size)['g_InstanceParameter'],dtype='<f4').copy().reshape(11,4)
        inst[2]=fill;inst[3]=(0.,0.,0.,1.)
        s.appearance.update({'g_AmbientParam':ambient,'g_InstanceParameter':inst.tobytes()})

    def __enter__(self):return self
    def __exit__(self,*args):self.baker.close()

    def _texture_size(self,path):
        if path not in self._grids:
            self.check()
            try:
                w,h=struct.unpack_from('<2H',self.scene.pack.read(path),8)
            except (OSError,KeyError,ValueError,NotImplementedError,struct.error):
                # Optional or redirected textures can lack a readable source header.
                w=h=0
            self._grids[path]=(w,h) if 1<w<=16384 and 1<h<=16384 else None
        return self._grids[path]

    def source_grid(self,m):
        """Match the finest base/normal/mask TEX, excluding lookup and environment maps."""
        mat=m.get('material') or {}
        paths=mat.get('textures') or ()
        sizes=[]
        for sampler in mat.get('samplers') or ():
            if sampler.get('id') not in (0x115306be,0x0c5ec1f1,0x8a4e82b6):continue
            idx=sampler.get('texture_index')
            if not isinstance(idx,(int,np.integer)) or not 0<=idx<len(paths) or not paths[idx]:continue
            size=self._texture_size(paths[idx])
            if size:sizes.append(size)
        grid=max(sizes,key=lambda wh:wh[0]*wh[1],default=None)
        decal=None
        path=(m.get('extra_textures') or {}).get('g_SamplerDecal')
        if grid and isinstance(path,str) and path and m['vertices']['uv'].shape[1]>=4:
            size=self._texture_size(path)
            extra=m['vertices']['uv'][:,2:4]
            if size and np.isfinite(extra).all():decal=extra.astype(float)*size
        return grid,decal

    def draw(self,m,plan,targets,cov=False):
        self.check()
        b=self.baker
        try:
            b._draw(m,plan,self.uv)
            result=[b._pixels(i) for i in targets]
            if cov:result.append(b._coverage(m))
            return result
        finally:_reset(b)

    def views(self,m,n,file):
        if n not in (4,8):raise ValueError('光照方向数无效')
        size=self.size
        cols=4 if n==8 else 2
        rows=n//cols
        sheet=Image.new('RGB',(cols*size,rows*size))
        expanded,uv=directional_uv(m,size,*self.source_grid(m))
        self.uv=uv
        # The source UV and a directional chart serve different purposes.
        # The chart has no effect on per-vertex UV samples used by the original pixel programs.
        q=_solid(self.scene,expanded,1.01 if Path(m['shader_path']).stem=='hair' else 0.)
        plan=q['plans']['direct']
        pad=None
        for i in range(n):
            self.camera(i*(360./n))
            if i==0:
                val,cov=self.draw(q,plan,(0,),True)
                pad=edge_map(cov,7)
            else:
                val,=self.draw(q,plan,(0,))
            rgb=extend(_byte(val[:,:,:3]),pad)
            sheet.paste(Image.fromarray(rgb),((i%cols)*size,(rows-1-i//cols)*size))
            del rgb,val
        sheet.save(file,format='PNG',compress_level=2)
        sheet.close()
        self.camera(0)
        return uv

    def pbr(self,m,used,folder,i):
        size=self.size
        path=lambda key:folder/('%03d_%s.png'%(i,key))
        s=self.scene;b=self.baker
        self.camera(0)
        self.check()
        img,uv,notes=b(m,uv=surface_uv(m,size,*self.source_grid(m)))
        self.uv=uv
        rgba=np.asarray(img).copy()
        p=m['plans']
        shader=Path(m['shader_path']).stem.lower()
        skin=shader in ('skin','hair','iris')
        pbr='material' in p
        if pbr:
            q=_solid(s,_flat(m))
            n,sp,cov=self.draw(q,p['material'],(0,1),True)
        else:
            role=m.get('overlay') or 'direct'
            cov,=self.draw(m,p.get(role,m['plan']),(),True)
        if not cov.any():raise ValueError('未找到有效的纹理区域')
        pad=edge_map(cov,10)
        a=rgba[:,:,3]
        alpha=bool(np.any(a[cov]<254))
        valid=cov&(a>6)
        mean=rgba[valid,:3].mean(0)/255. if valid.any() else np.zeros(3)
        if pbr:rgba[:,:,:3]=_LUT[rgba[:,:,:3]]
        _save(path('base'),rgba if alpha else rgba[:,:,:3],pad)
        del rgba,img
        emission=False
        if pbr:
            valid_n=n[:,:,3]>0
            normal=_byte(n[:,:,:3])
            normal[~valid_n]=(128,128,255)
            normal[:,:,2]=np.maximum(normal[:,:,2],128)
            _save(path('normal'),normal,pad)
            del normal,n
            # Non-equipment surface families use B as a skin/hair lighting parameter.
            if skin:sp[:,:,2]=0.
            sp[:,:,0]*={'skin':.365,'hair':.30}.get(shader,.5)
            srm=_byte(sp[:,:,:3])
            srm[~valid_n]=(48,178,0)
            _save(path('srm'),srm,pad)
            del srm,sp
            if 'direct' in p and shader.startswith('character'):
                data=m.get('extra_constants',{}).get('g_MaterialParameterDynamic')
                active=struct.unpack('<4f',data) if data and len(data)==16 else (1.,1.,1.,1.)
                def dynamic(value):
                    sel={**q,'extra_constants':{**q.get('extra_constants',{}),
                         'g_MaterialParameterDynamic':struct.pack('<4f',*value)}}
                    v,=self.draw(sel,p['direct'],(0,))
                    return v[:,:,:3]**2
                e=dynamic(active)-dynamic((0.,0.,0.,active[3]))
                e[~valid_n]=0.
                if float(e.max())>.002:
                    emission=True
                    _save(path('emit'),_byte(_srgb(e)),pad)
        strength={'skin':.62,'hair':.82,'iris':.62}.get(shader,1.)
        mode='BLEND' if m.get('transparent') or m.get('overlay') or m.get('forward_transparent') else 'MASK'
        return dict(alpha=alpha,mode=mode if alpha else 'OPAQUE',mean=mean.tolist(),
                    strength=strength,size=size,pbr=pbr,emission=emission),uv[used],notes
