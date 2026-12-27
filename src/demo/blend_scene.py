"""Blender-side scene construction for the wardrobe exporter. Run only in a fresh background process."""
from pathlib import Path
import sys,json,math
import bpy
import numpy as np
from mathutils import Matrix,Quaternion,Vector
if not bpy.app.background or bpy.data.filepath:
    raise RuntimeError('Run the Blender export in a fresh background process.')
if bpy.app.version < (4,2,0):
    raise RuntimeError('需要 Blender 4.2 或更高版本')
W=Path(sys.argv[sys.argv.index('--')+1]).resolve(strict=True)
G=np.load(W/'mesh.npz',allow_pickle=False)
meta=json.loads((W/'model.json').read_bytes())
payload=meta['meshes']
maps=[p['maps'] for p in payload]
angles=meta['angles']
resolution=meta['resolution']
if any(d['size']!=resolution or d['views'] not in (0,angles) for d in maps):
    raise ValueError('高清贴图规格不一致')
target=W/'model.blend'
R=np.array([[1.,0.,0.],[0.,0.,-1.],[0.,1.,0.]])
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.context.preferences.filepaths.save_version=0
bpy.context.preferences.filepaths.file_preview_type='NONE'
s=bpy.context.scene
s.name='幻化柜 · 当前外观'
s.unit_settings.system='METRIC'
s.unit_settings.scale_length=1.
s.unit_settings.length_unit='METERS'
s.world=bpy.data.worlds.new('柔光棚')
s.world.color=(.32,.32,.32)
s.view_settings.view_transform='Standard'
s.view_settings.look='None'
s.view_settings.exposure=0.
s.render.film_transparent=False

def world(x):return Vector(R@np.array(x))
def zup(arr):return np.asarray(np.asarray(arr)@R.T,dtype=np.float32,order='C')
def normalize(arr):return arr/np.maximum(np.linalg.norm(arr,axis=-1,keepdims=True),1e-12)
def col(name,tag,parent=None):
    c=bpy.data.collections.new(name)
    (parent or s.collection).children.link(c)
    c.color_tag='COLOR_%02d'%tag
    return c

control=col('01  骨架控制',5)
char=col('02  角色',4) if any(not a['item'] for a in payload) else None
face=col('五官与头发',4,char) if any(a['slot'] in ('Face','Hair') for a in payload) else None
body=col('身体与尾巴',4,char) if char else None
weapon_slots={'MainHand','OffHand'}
slots={}
for a in payload:
    if a['item']:
        t=a['slot']
        if t not in slots:slots[t]=col(('04  ' if t in weapon_slots else '03  ')+a['slot_label']+' · '+a['item']['name'],2 if t in weapon_slots else 3)
adata=bpy.data.armatures.new('原生骨架')
arm=bpy.data.objects.new('武器 · 骨架与显示' if meta.get('weapon_only') else '角色 · 骨架与显示',adata)
control.objects.link(arm)
arm.show_in_front=True
adata.display_type='STICK'
B=meta['bones']
has_visor=any(abs(b['hinge'])>1e-7 for b in B)
def control_prop(title,value,hint):
    arm[title]=float(value)
    arm.id_properties_ui(title).update(default=float(value),min=0.,max=1.,soft_min=0.,soft_max=1.,description=hint,precision=3)
if angles:
    control_prop('幻化柜光照',1.,'1 使用幻化柜多角度光照，0 使用可重新打光的 PBR 材质。可连续调节。')
if has_visor:
    control_prop('面甲开度',1. if meta['visor_adjusted'] else 0.,'1 为调整后的角度，0 为未调整时的骨骼角度。')
bpy.context.view_layer.objects.active=arm
arm.select_set(True)
bpy.ops.object.mode_set(mode='EDIT')
E=[];B=meta['bones']
for i,b in enumerate(B):
    n=b['name']
    eb=adata.edit_bones.new(n)
    eb.head=world(b['head']); eb.tail=world(b['tail'])
    A=R@np.array(b['matrix'])[:3,:3]
    if abs(b["hinge"])>1e-7:
        eb.tail=eb.head+Vector(A[:,1]).normalized()*.055
    if n.startswith('weapon_'):
        weapons=[a['index'] for a in payload if a['slot'] in weapon_slots and np.any(G[str(a['index'])+'_joints']==i)]
        ep=np.vstack([zup(G[f'{k}_pos']) for k in weapons]) if weapons else np.eye(3)*.1
        principal=np.linalg.svd(ep-ep.mean(0),full_matrices=False)[-1][0]
        if principal[2]<0:principal=-principal
        eb.tail=eb.head+Vector(principal)*.205
    if eb.length<.001:
        eb.tail=eb.head+Vector(A[:,1]).normalized()*.009
    y=Vector(eb.tail-eb.head).normalized()
    az=Vector(A[:,2]).normalized()
    if abs(y.dot(az))>.98:az=Vector(A[:,0]).normalized()
    eb.align_roll(az)
    if b['parent']>=0:eb.parent=E[b['parent']]
    eb.use_connect=False
    E.append(eb)
bpy.ops.object.mode_set(mode='OBJECT')
assert len(adata.bones)==len(B)
groups={k:adata.collections.new(k) for k in ['身体','手指','脸部','头发与尾巴','装备挂点','面甲与战斧']}
for i,b in enumerate(B):
    n=b['name'];bn=adata.bones[n]
    cat='身体'
    if n.startswith('weapon_') or 'j_ex_met_v' in n:cat='面甲与战斧'
    elif n.startswith('j_f_'):cat='脸部'
    elif n.startswith(('j_hito_','j_kusu_','j_naka_','j_ko_','j_oya_')):cat='手指'
    elif n.startswith(('j_kami_','n_sippo_','j_ex_h')):cat='头发与尾巴'
    elif n.startswith(('j_sk_','j_buki','n_hkata','n_hte','n_buki','n_ear','n_hiji','n_hhiji','n_kata','n_hiza','n_throw')):cat='装备挂点'
    for c in list(bn.collections):c.unassign(bn)
    groups[cat].assign(bn)
    if cat=='面甲与战斧':bn.color.palette='THEME03'
for n in ['手指','脸部','装备挂点']:groups[n].is_visible=False
for c in list(adata.collections):
    if len(c.bones)==0:adata.collections.remove(c)

def drive(owner,prop,source,expression,index=-1):
    f=owner.driver_add(prop,index) if index>=0 else owner.driver_add(prop)
    drv=f.driver
    drv.type='SCRIPTED'
    v=drv.variables.new()
    v.name='factor'
    v.type='SINGLE_PROP'
    v.targets[0].id=arm
    v.targets[0].data_path='["'+source+'"]'
    drv.expression=expression
    assert drv.is_simple_expression
for b in B:
    if abs(b['hinge'])<1e-7:continue
    hinge=arm.pose.bones[b['name']]
    hinge.rotation_mode='XYZ'
    hinge.lock_rotation=hinge.lock_location=hinge.lock_scale=(True,True,True)
    drive(hinge,'rotation_euler','面甲开度','%.15g*(factor-%d.0)'%(b['hinge'],int(meta['visor_adjusted'])),2)
bpy.context.view_layer.update()


def new(tree,kind,name,x,y,width=182):
    nd=tree.nodes.new('ShaderNode'+kind)
    nd.label=nd.name=name
    nd.location=x,y
    nd.width=width
    return nd

def light_group():
    """Angle in object space. Samples nearest two native lighting directions in a single sheet."""
    ng=bpy.data.node_groups.new('幻化柜 · 视角与光照','ShaderNodeTree')
    link=ng.links.new
    for name,kind in [('视角 A','Vector'),('视角 B','Vector'),('视角插值','Float'),('幻化柜光照','Float')]:
        ng.interface.new_socket(name=name,in_out='OUTPUT',socket_type='NodeSocket'+kind)
    geo=new(ng,'NewGeometry','视线方向',-2100,700)
    trans=new(ng,'VectorTransform','物体空间',-1880,700)
    trans.vector_type='VECTOR';trans.convert_from='WORLD';trans.convert_to='OBJECT'
    link(geo.outputs['Incoming'],trans.inputs[0])
    split=new(ng,'SeparateXYZ','水平方向',-1660,700)
    link(trans.outputs[0],split.inputs[0])
    def connect(val,sock):
        if isinstance(val,(int,float)):sock.default_value=float(val)
        else:link(val,sock)
    def mathop(label,op,x,y,a,b=0.):
        nd=new(ng,'Math',label,x,y,158)
        nd.operation=op
        connect(a,nd.inputs[0]);connect(b,nd.inputs[1])
        return nd.outputs[0]
    fwd=mathop('前方','MULTIPLY',-1450,475,split.outputs['Y'],-1.)
    theta=mathop('方位角','ARCTAN2',-1260,700,split.outputs['X'],fwd)
    scaled=mathop('方位采样','MULTIPLY',-1060,700,theta,angles/(2*math.pi))
    rad=mathop('正向环绕','ADD',-860,700,scaled,angles)
    low=mathop('起始方向','FLOOR',-670,700,rad)
    high=mathop('下个方向','ADD',-670,10,low,1.)
    frac=mathop('平滑过渡','FRACT',-660,-690,rad)
    uv=new(ng,'UVMap','独立光照 UV',20,-655)
    uv.uv_map='光照 UV'
    cols=4 if angles==8 else 2
    rows=angles//cols
    def tile(label,k,y):
        x=mathop(label+' · 列','MODULO',-460,y,k,cols)
        a=mathop(label+' · 环绕','MODULO',-460,y-240,k,angles)
        b=mathop(label+' · 换行','DIVIDE',-269,y-240,a,cols)
        z=mathop(label+' · 行','FLOOR',-78,y-240,b)
        t=new(ng,'CombineXYZ',label+' · 偏移',124,y)
        link(x,t.inputs['X']);link(z,t.inputs['Y'])
        add=new(ng,'VectorMath',label+' · 图块',334,y);add.operation='ADD'
        link(uv.outputs['UV'],add.inputs[0]);link(t.outputs[0],add.inputs[1])
        mul=new(ng,'VectorMath',label+' · 比例',556,y);mul.operation='MULTIPLY'
        link(add.outputs[0],mul.inputs[0])
        mul.inputs[1].default_value=(1/cols,1/rows,1.)
        return mul.outputs[0]
    a=tile('A',low,700);b=tile('B',high,10)
    ctrl=new(ng,'Value','幻化柜光照 · 骨架属性',323,-885,200)
    ctrl.outputs[0].default_value=1.
    drive(ctrl.outputs[0],'default_value','幻化柜光照','factor')
    path=new(ng,'LightPath','只影响相机视线',311,-1080,202)
    fac=mathop('照明切换','MULTIPLY',560,-875,ctrl.outputs[0],path.outputs['Is Camera Ray'])
    out=ng.nodes.new('NodeGroupOutput');out.location=808,420
    for i,v in enumerate((a,b,frac,fac)):link(v,out.inputs[i])
    for nd in ng.nodes:nd.select=False
    return ng
lighting=light_group() if angles else None
def surface(i,info):
    d=info['maps']
    name=info['label']
    m=bpy.data.materials.new(name)
    if not m.use_nodes:m.use_nodes=True
    m.use_backface_culling=not info['double_sided']
    m.diffuse_color=(*[float(c)**2 for c in d['mean']],1.)
    m.roughness=.63
    if hasattr(m,'surface_render_method'):m.surface_render_method='DITHERED'
    m['材质来源']=info['material']
    nt=m.node_tree;nt.nodes.clear();link=nt.links.new
    def node(t,label,x,y,w=200):return new(nt,t,label,x,y,w)
    def img(tag,label,x,y,space,alpha=False):
        file=W/('%03d_%s.png'%(i,tag))
        im=bpy.data.images.load(str(file),check_existing=False)
        tiles=((4,2) if angles==8 else (2,2)) if tag=='light' else (1,1)
        if tuple(im.size)!=tuple(side*resolution for side in tiles):
            raise ValueError('高清贴图尺寸异常，未保存文件 '+name+' · '+label)
        im.colorspace_settings.name=space
        im.name='%02d · %s · %s'%(i,info['label'],label)
        im.alpha_mode='STRAIGHT' if alpha else 'NONE'
        im.pack()
        im.filepath='//textures/'+file.name
        im.packed_files[0].filepath=im.filepath
        tex=node('TexImage',label,x,y,248)
        tex.image=im
        tex.extension='EXTEND';tex.interpolation='Linear'
        return tex
    outmat=node('OutputMaterial','材质输出',1250,425,175)
    bsdf=node('BsdfPrincipled',name,0,335,255)
    b=bsdf.inputs
    b['Roughness'].default_value=.76;b['Specular IOR Level'].default_value=.08
    color=img('base','颜色与透明度' if d['alpha'] else '基础色',-724,490,'sRGB',d['alpha'])
    link(color.outputs[0],b['Base Color'])
    if d['pbr']:
        srm=img('srm','高光 · 粗糙度 · 金属度',-724,100,'Non-Color')
        sep=node('SeparateColor','高光 / 粗糙 / 金属',-364,110,192)
        sep.mode='RGB'
        link(srm.outputs[0],sep.inputs[0])
        for k,title in enumerate(['Specular IOR Level','Roughness','Metallic']):link(sep.outputs[k],b[title])
        norm=img('normal','表面细节',-724,-292,'Non-Color')
        nm=node('NormalMap','切线法线',-364,-253,192)
        nm.space='TANGENT';nm.uv_map='UVMap'
        nm.inputs[0].default_value=d['strength']
        link(norm.outputs[0],nm.inputs['Color'])
        link(nm.outputs[0],b['Normal'])
    if d['emission']:
        em=img('emit','材质自发光',-724,-675,'sRGB')
        link(em.outputs[0],b['Emission Color'])
        b['Emission Strength'].default_value=1.
    result=bsdf.outputs[0]
    if lighting:
        sh=node('Group','幻化柜 · 视角与光照',-1065,1190,212)
        sh.node_tree=lighting;sh.use_custom_color=True;sh.color=(.105,.247,.275)
        em=node('Emission','原生着色',5,1132,222)
        if d['views']:
            first=img('light','原生光照 · A',-724,1335,'sRGB')
            second=node('TexImage','原生光照 · B',-724,930,248)
            second.image=first.image;second.extension='EXTEND';second.interpolation='Linear'
            link(sh.outputs[0],first.inputs[0]);link(sh.outputs[1],second.inputs[0])
            cross=node('MixRGB','视角过渡',-335,1160,195)
            link(sh.outputs[2],cross.inputs[0]);link(first.outputs[0],cross.inputs[1]);link(second.outputs[0],cross.inputs[2])
            link(cross.outputs[0],em.inputs['Color'])
        else:link(color.outputs[0],em.inputs['Color'])
        mix=node('MixShader','PBR 与幻化柜光照',380,627,205)
        link(sh.outputs[3],mix.inputs[0]);link(result,mix.inputs[1]);link(em.outputs[0],mix.inputs[2])
        result=mix.outputs[0]
    alpha=color.outputs[1] if d['alpha'] else None
    if not info['double_sided']:
        geo=node('NewGeometry','表面朝向',329,51,171)
        one=node('Math','单面显示',543,57,168);one.operation='SUBTRACT';one.inputs[0].default_value=1.
        link(geo.outputs['Backfacing'],one.inputs[1])
        if alpha is not None:
            mul=node('Math','保留透明边缘',749,65,173);mul.operation='MULTIPLY'
            link(alpha,mul.inputs[0]);link(one.outputs[0],mul.inputs[1])
            alpha=mul.outputs[0]
        else:alpha=one.outputs[0]
    if alpha is not None:
        cut=node('BsdfTransparent','透明',732,364,173)
        mask=node('MixShader','透明通道',976,450,188)
        link(alpha,mask.inputs[0]);link(cut.outputs[0],mask.inputs[1]);link(result,mask.inputs[2])
        result=mask.outputs[0]
    link(result,outmat.inputs[0])
    for nd in nt.nodes:nd.select=False
    nt.nodes.active=color;color.select=True
    return m



def layer_offsets(points,norms,faces):
    # Back-to-back triangles coincide exactly in some native garments. Cycles may hit the back
    # surface first, then skip the forward surface when resuming a transparent ray.
    from mathutils.kdtree import KDTree
    tree=KDTree(len(points))
    for i,p in enumerate(points):tree.insert(Vector(p),i)
    tree.balance()
    keep=np.zeros(len(points),dtype=bool)
    for i,p in enumerate(points):
        for _,j,d in tree.find_range(Vector(p),.000022):
            if j>i and np.dot(norms[i],norms[j])<-.6:keep[i]=keep[j]=True
    # Ignore hard edges and seams where just one or two vertices face inwards.
    facets=faces[keep[faces].all(1)]
    keep[:]=False
    keep[facets.ravel()]=True
    return keep

def separate_coplanar(obj,v,n,hair_dirs=None):
    me=obj.data
    pair=layer_offsets(v,n,np.asarray([tuple(p.vertices) for p in me.polygons],dtype=np.int32))
    delta=np.zeros_like(v)
    delta[pair]=n[pair]
    if hair_dirs is not None:
        # Matching card geometry takes precedence over the shading-normal
        # heuristic. Do not add both offsets or change the material's alpha.
        matched=np.any(hair_dirs!=0.,axis=1)
        delta[matched]=hair_dirs[matched]
        pair|=matched
    if not pair.any():return 0
    a=me.attributes.new(name='FFXIV · 双层偏移',type='FLOAT_VECTOR',domain='POINT')
    delta*=.000018
    a.data.foreach_set('vector',delta.ravel())
    label='发片 · 防止正反面重叠' if hair_dirs is not None else '双层布料 · 防止闪面'
    group=bpy.data.node_groups.get(label)
    if group is None:
        group=bpy.data.node_groups.new(label,'GeometryNodeTree')
        group.interface.new_socket(name='几何',in_out='INPUT',socket_type='NodeSocketGeometry')
        group.interface.new_socket(name='几何',in_out='OUTPUT',socket_type='NodeSocketGeometry')
        src=group.nodes.new('NodeGroupInput');src.location=(-380,100)
        dst=group.nodes.new('NodeGroupOutput');dst.location=(276,100)
        attr=group.nodes.new('GeometryNodeInputNamedAttribute');attr.data_type='FLOAT_VECTOR'
        attr.inputs['Name'].default_value='FFXIV · 双层偏移'
        attr.location=(-402,-50);attr.width=220
        move=group.nodes.new('GeometryNodeSetPosition');move.location=(-66,100)
        group.links.new(src.outputs[0],move.inputs[0])
        group.links.new(attr.outputs['Attribute'],move.inputs['Offset'])
        group.links.new(move.outputs[0],dst.inputs[0])
    mod=obj.modifiers.new(name=label,type='NODES');mod.node_group=group
    return int(pair.sum())

objs=[]
allpos=[]
for i,info in enumerate(payload):
    target_col=slots[info['slot']] if info['item'] else face if info['slot'] in ('Face','Hair') else body
    title=info['label']
    me=bpy.data.meshes.new(title+' · 网格')
    obj=bpy.data.objects.new(title,me)
    target_col.objects.link(obj)
    attrs=lambda typ:G[str(i)+'_'+typ]
    has=lambda typ:str(i)+'_'+typ in G
    v=zup(attrs('pos'));allpos.append(v)
    n=normalize(zup(attrs('norm')))
    tri=attrs('tri').astype('i')
    me.from_pydata(v.tolist(),[],tri.tolist())
    me.validate(verbose=True)
    if len(me.polygons)!=info['triangles'] or len(me.vertices)!=info['vertices'] or len(me.loops)!=3*len(tri):
        raise ValueError('Blender 校验后网格数量发生变化，请检查「'+title+'」的三角形。')
    me.update(calc_edges=True)
    me.polygons.foreach_set('use_smooth',np.ones(len(me.polygons),dtype=bool))
    loop=np.empty(len(me.loops),dtype='i')
    me.loops.foreach_get('vertex_index',loop)
    if not np.array_equal(loop,tri.ravel()):raise ValueError('三角形次序不符 '+title)
    def uv_layer(key,uv):
        lay=me.uv_layers.new(name=key)
        coords=np.array(uv,dtype=np.float32,order='C',copy=True)
        coords[:,1]=1.-coords[:,1]
        lay.data.foreach_set('uv',coords.ravel())
    uv_layer('UVMap',attrs('surface')[loop])
    source=attrs('uv')
    uv_layer('游戏 UV',source[loop,:2])
    if source.shape[1]>=4:uv_layer('游戏 UV2',source[loop,2:4])
    if has('uv_extra'):uv_layer('游戏 UV3',attrs('uv_extra')[loop,:2])
    if has('light'):
        uv_layer('光照 UV',attrs('light'))
    me.uv_layers.active_index=0
    me.uv_layers[0].active_render=True
    for field,label in [('colors','FFXIV · Color'),('tangent','FFXIV · Bitangent'),('flow','FFXIV · Flow')]:
        if has(field) and attrs(field).shape[1]==4:
            a=me.color_attributes.new(name=label,type='FLOAT_COLOR',domain='POINT')
            a.data.foreach_set('color',np.ascontiguousarray(attrs(field).ravel(),dtype=np.float32))
    me.normals_split_custom_set_from_vertices(n.tolist())
    me.update()
    wt,j=attrs('weights'),attrs('joints')
    for b in np.unique(j[wt>0]):
        index=np.where((j==b),wt,0.).sum(axis=1)
        group=obj.vertex_groups.new(name=B[int(b)]['name'])
        for val in np.unique(index[index>0.]):
            group.add(np.flatnonzero(index==val).tolist(),float(val),'REPLACE')
    if not info['double_sided']:
        hair_dirs=zup(attrs('hair_dirs')) if has('hair_dirs') else None
        count=separate_coplanar(obj,v,n,hair_dirs)
        if info.get('hair_pairs'):obj['重叠发片对数']=info['hair_pairs']
        if count:print('Paired vertices',title,count)
    obj.parent=arm
    mod=obj.modifiers.new(name='原生权重',type='ARMATURE')
    mod.object=arm
    mod.use_vertex_groups=True
    mod.use_deform_preserve_volume=False
    obj['网格序号']=i
    if info.get('opposite_faces'):obj['保留反向面数']=info['opposite_faces']
    if info.get('repeated_faces'):obj['合并同向重复面数']=info['repeated_faces']

    if info['item']:
        item=info['item']
        obj['物品编号']=item['id']
        for idx,(stain,text) in enumerate(item['dyes'],1):
            obj['染色 %d'%idx]=text+(' · %d'%stain if stain else '')
    if info['expressions']:
        obj.shape_key_add(name='基础',from_mix=False)
        for key,label in info['expressions'].items():
            kb=obj.shape_key_add(name=label,from_mix=False)
            kb.data.foreach_set('co',np.ascontiguousarray(v+zup(attrs(key)),dtype='f').ravel())
            kb.value=0.
    me.materials.append(surface(i,info))
    objs.append(obj)
assert len(objs)==len(payload)
if meta['expressions']:
    # One property moves every matching facial layer, with no copy-pasted Python in the .blend.
    keyed={}
    for ob in objs:
        sk=ob.data.shape_keys
        if sk:
            for kb in list(sk.key_blocks)[1:]:keyed.setdefault(kb.name,[]).append(kb)
    for label,blocks in keyed.items():
        prop='表情 · '+label
        control_prop(prop,0.,'驱动脸部及眼周图层的对应形态键')
        for kb in blocks:drive(kb,'value',prop,'factor')
s.frame_set(1)
bpy.context.view_layer.update()
def verify():
    graph=bpy.context.evaluated_depsgraph_get()
    err=0.
    for obj,points in zip(objs,allpos):
        m=obj.evaluated_get(graph).data
        coords=np.empty_like(points);m.vertices.foreach_get('co',coords.ravel())
        err=max(err,float(np.max(np.linalg.norm(coords-points,axis=1))))
        for v in obj.data.vertices:
            if abs(sum(g.weight for g in v.groups)-1)>1.e-5:
                raise ValueError('模型含缺失权重 '+obj.name)
    if not math.isfinite(err) or err>5.e-5:raise ValueError('初始姿势与预览不一致')
    return err
error=verify()
points=np.vstack(allpos);low=points.min(0);high=points.max(0)
center=Vector((low+high)*.5)
dims=high-low
if not np.isfinite(dims).all() or max(dims)<.0001:raise ValueError('网格尺寸异常')


# Store a front orthographic camera and neutral, editable lights in their own collection.
studio=col('05  相机与柔光棚',8)
h=float(max(dims))
span=max(float(dims[2]),float(dims[0])*.02)
ratio=float(np.clip(dims[0]/span*1.32,.58,1.85))
dist=max(.1,float(max(dims))*3.)
cd=bpy.data.cameras.new('正交 · 正面')
ca=bpy.data.objects.new('正面',cd)
studio.objects.link(ca);s.camera=ca
ca.rotation_euler=(math.pi*.5,0.,0.)
ca.location=center+Vector((0.,-dist,0.))
cd.type='ORTHO';cd.clip_start=.001;cd.clip_end=max(100.,dist*6.)
cd.ortho_scale=max(float(dims[0]),span*max(1.,ratio),float(dims[0])/min(1.,ratio))*1.105
s.render.resolution_x=round(1800*min(1.,ratio));s.render.resolution_y=round(1800/max(1.,ratio))
s.render.resolution_percentage=100
s.render.image_settings.file_format='PNG'
s.render.image_settings.color_mode='RGBA'
s.render.film_transparent=False
s.render.filepath='//render/'
s.render.engine='CYCLES'
s.cycles.max_bounces=4;s.cycles.transparent_max_bounces=24
s.cycles.samples=64;s.cycles.use_denoising=not bool(angles)
s.cycles.adaptive_threshold=.01
s.cycles.preview_samples=32;s.cycles.use_preview_denoising=not bool(angles)
if angles:
    # Baked strands and lashes are already filtered in texture space.
    if hasattr(s.cycles,'filter_width'):s.cycles.filter_width=.8
    if hasattr(s.render,'filter_size'):s.render.filter_size=.8
def lamp(title,watts,size,xyz,rgb):
    light=bpy.data.lights.new(title,'AREA')
    o=bpy.data.objects.new(title,light);studio.objects.link(o)
    light.shape='DISK';light.energy=watts*h*h;light.color=rgb;light.size=size*h
    o.location=center+Vector(xyz)*h
    o.rotation_euler=(center-o.location).to_track_quat('-Z','Y').to_euler()
lamp('主光',14.,1.35,(-.82,-1.3,1.12),(1.,.97,.93))
lamp('补光',6.,1.25,(.82,-1.,.15),(.88,.94,1.))
lamp('轮廓光',16.,.76,(.85,.8,.94),(.82,.91,1.))
bpy.context.view_layer.update()
for obj in studio.objects:obj.hide_set(True)
bg=meta.get('background',[.035,.045,.065])
def lin(v):return v/12.92 if v<.04045 else ((v+.055)/1.055)**2.4
if not s.world.use_nodes:s.world.use_nodes=True
nt=s.world.node_tree;nt.nodes.clear()
amb=new(nt,'Background','环境补光',-328,200)
amb.inputs[0].default_value=(.295,.295,.295,1.)
back=new(nt,'Background','幻化柜底色',-328,10)
back.inputs[0].default_value=(*[lin(v) for v in bg],1.)
path=new(nt,'LightPath','相机射线',-617,500)
mx=new(nt,'MixShader','相机背景',-52,270);dest=new(nt,'OutputWorld','世界输出',214,270)
link=nt.links.new
link(path.outputs['Is Camera Ray'],mx.inputs[0]);link(amb.outputs[0],mx.inputs[1])
link(back.outputs[0],mx.inputs[2]);link(mx.outputs[0],dest.inputs[0])
for scr in bpy.data.screens:
    for a in scr.areas:
        if a.type=='VIEW_3D':
            sp=a.spaces.active
            sp.clip_start=.002;sp.clip_end=300.
            sp.lens=50.
            sp.overlay.show_overlays=False
            sp.show_gizmo=True
            sp.shading.color_type='MATERIAL'
            r=sp.region_3d
            r.view_location=center
            r.view_rotation=Quaternion((1,0,0),math.pi*.5)
            asp=max(1.,a.width/max(1,a.height))
            r.view_distance=max(float(dims[0]),float(dims[2])*min(asp,2.6))*1.12/1.44
            r.view_perspective='ORTHO'
            if scr.name in ['Layout','Shading','Modeling']:
                sp.shading.type='MATERIAL'
                sp.shading.use_scene_lights=True
                sp.shading.use_scene_world=True
                sp.shading.studiolight_background_alpha=1.
        if a.type=='PROPERTIES' and scr.name=='Layout':a.spaces.active.context='OBJECT'
bpy.context.view_layer.objects.active=arm
bpy.context.view_layer.update()
extra={}
if (W/'director.json').exists():
    import importlib.util
    info=importlib.util.spec_from_file_location('r5_rig',Path(__file__).with_name('r5_rig.py'))
    writer=importlib.util.module_from_spec(info);info.loader.exec_module(writer)
    extra=writer.install(arm,s,meta,R,W,objs)
files=[im for im in bpy.data.images if im.source=='FILE']
for im in files:
    if not im.packed_file or not im.filepath.startswith('//'):raise ValueError('贴图未打包 '+im.name)
if bpy.ops.wm.save_as_mainfile(filepath=str(target),relative_remap=False,compress=True,check_existing=False)!={'FINISHED'}:
    raise RuntimeError('Blender 写入失败')
report={k:meta[k] for k in ['vertices','triangles','max_influences','expressions','visor_adjusted','angles','resolution']}
report.update(vertices=sum(len(ob.data.vertices) for ob in objs),triangles=sum(len(ob.data.polygons) for ob in objs),
              hair_pairs=sum(part.get('hair_pairs',0) for part in payload),
              opposite_faces=sum(part.get('opposite_faces',0) for part in payload),
              repeated_faces=sum(part.get('repeated_faces',0) for part in payload))
report.update(**extra,native_bones=len(B),images=len(files),bones=len(adata.bones),meshes=len(payload),max_error=error,
              mechanical_visor=has_visor,blender=bpy.app.version_string)
(W/'verified.json').write_text(json.dumps(report,ensure_ascii=False),encoding='utf-8')
print('BLEND_OK',report,flush=True)
