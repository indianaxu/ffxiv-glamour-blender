"""Blender-side action authoring. Loaded only inside the isolated writer process."""
import bpy, math, numpy as np, json
from mathutils import Matrix, Vector
from math import sin,cos,pi

def lines(name,points,edges):
    m=bpy.data.meshes.new('WGT '+name)
    m.from_pydata(points,edges,[]);m.update()
    ob=bpy.data.objects.new('WGT '+name,m);ob.use_fake_user=True
    return ob

def ring(name,r,flat=False):
    verts=[];edges=[]
    for dim in ((0,1),) if flat else ((0,1),(0,2),(1,2)):
        base=len(verts)
        for i in range(32):
            a=2*pi*i/32;v=[0.,0.,0.];v[dim[0]]=r*cos(a);v[dim[1]]=r*sin(a)
            verts.append(v);edges.append((base+i,base+(i+1)%32))
    return lines(name,verts,edges)
def control_shapes():
    cube=[(x,y,z) for z in (-.042,.042)for y in (-.055,.13) for x in (-.058,.058)]
    return dict(hand=ring('手',.067),waist=ring('腰',.195,True),
      foot=lines('脚',cube,[(i,i^d)for d in (1,2,4) for i in range(8) if not i&d]),
      guide=lines('弯曲方向',[(.047,0,0),(-.047,0,0),(0,.047,0),(0,-.047,0),(0,0,.047),(0,0,-.047)],
                  [(i,j)for i in range(6)for j in range(i+1,6)if i//2!=j//2]))

class Curves:
    def __init__(self,title,target):
        self.action=a=bpy.data.actions.new(title[:50]);a.use_fake_user=True
        self.slot=None
        if hasattr(a,'slots'):
            self.slot=a.slots.new(target.id_type,target.name)
            self.channels=a.layers.new('关键帧').strips.new(type='KEYFRAME').channelbags.new(self.slot).fcurves
        else:self.channels=a.fcurves
    def apply(self,ad):
        ad.action=self.action
        if self.slot:ad.action_slot=self.slot
    def add(self,path,data,group,scalar=False):
        data=np.asarray(data,dtype=np.float32)
        if data.ndim==1:data=data[:,None]
        for j,v in enumerate(data.T):
            ix=-1 if scalar else j
            if self.slot:curve=self.channels.new(path,index=0 if scalar else ix,group_name=group)
            else:curve=self.channels.new(path,index=0 if scalar else ix,action_group=group)
            if np.max(np.abs(v-v[0]))<1.e-6 and len(v)>1:
                points=[1,v[0],len(v),v[-1]]
            else:
                points=np.empty(len(v)*2,dtype='f');points[0::2]=np.arange(1,len(v)+1);points[1::2]=v
            c=curve.keyframe_points;n=len(points)//2;c.add(n)
            c.foreach_set('co',points);c.foreach_set('interpolation',np.full(n,1,dtype='i'))
            curve.update()
    def transform(self,bone,matrices):
        v=np.asarray(matrices)
        if len(v)>1 and np.max(np.abs(v-np.eye(4)))<2.e-6:return
        if not np.isfinite(v).all():raise ValueError('无效的骨骼解算 '+bone.name)
        q=[];scale=[]
        for m in v[:,:3,:3]:
            _,r,sc=Matrix(m.tolist()).to_4x4().decompose()
            if q and q[-1].dot(r)<0:r.negate()
            q.append(r);scale.append(sc)
        root=bone.path_from_id()
        for prop,values,default in [('location',v[:,:3,3],0),('rotation_quaternion',q,[1,0,0,0]),('scale',scale,1)]:
            if np.max(np.abs(np.asarray(values)-default))<1.5e-6:continue
            self.add(root+'.'+prop,values,bone.name)

def normalized(x):
    return x/np.maximum(1.e-8,np.linalg.norm(x,axis=-1,keepdims=True))

def roll_angle(A,B,C,x):
    axis=C-A;p=B-A
    u=(p-p.project(axis)).normalized();v=(x-x.project(axis)).normalized()
    return math.atan2(axis.normalized().dot(v.cross(u)),v.dot(u))

class Rig:
    def __init__(self,arm,B,R,spec,scene):
        self.arm=arm;self.B=B;self.s=scene;self.spec=spec;self.ik=spec['ik'];self.limbs=[]
        self.rest={b.name:np.array(b.matrix_local)for b in arm.data.bones}
        self.T=np.eye(4);self.T[:3,:3]=R;self.ad=arm.animation_data_create()
        self.control_names=[]
        if self.ik:self.controls()
    def controls(self):
        arm=self.arm;data=arm.data
        for c in data.collections_all:c.is_visible=False
        ctrl=data.collections.new('01  IK · 手脚')
        guide=data.collections.new('02  IK · 肘膝方向')
        center=data.collections.new('03  重心')
        hidden=data.collections.new('内部 · 跟随动画');hidden.is_visible=False
        for i,c in enumerate([ctrl,guide,center]):data.collections.move(list(data.collections).index(c),i)
        shapes=control_shapes();data.collections.active=ctrl
        bpy.context.view_layer.objects.active=arm;arm.select_set(True)
        bpy.ops.object.mode_set(mode='EDIT');E=data.edit_bones
        root=self.B[0]['name']
        def new(name,mat,length,parent,collection=hidden):
            e=E.new(name);e.head=mat.translation;e.tail=e.head+mat.to_3x3().col[1].normalized()*length
            e.align_roll(mat.to_3x3().col[2]);e.parent=E[parent];e.use_deform=False
            for c in list(e.collections):c.unassign(e)
            collection.assign(e)
            return e
        for j in ('l','r'):
            for hand in (True,False):
                d='.'+j.upper();part=('Arm' if hand else 'Leg')+d
                up,lo,end=[k+'_'+j for k in (['j_ude_a','j_ude_b','j_te'] if hand else ['j_asi_a','j_asi_b','j_asi_d'])]
                A,B,C=[E[k].head.copy()for k in (up,lo,end)];axis=C-A
                v=B-A-(B-A).project(axis)
                if v.length<1.e-5:v=Vector((0,1 if hand else -1,0))
                pole=B+v.normalized()*(.25 if hand else .33)
                ctl=('CTRL_Hand_IK' if hand else 'CTRL_Foot_IK')+d
                tip=('CTRL_Elbow_Pole' if hand else 'CTRL_Knee_Pole')+d
                p1='MCH-Upper-'+part;p2='MCH-Lower-'+part
                source='KEY-'+ctl;sourcepole='KEY-'+tip
                prop='IK · '+('左' if j=='l' else '右')+('手' if hand else '脚')
                mats=[(source,ctl,Matrix(self.rest[end]),ctrl),(sourcepole,tip,Matrix.Translation(pole),guide)]
                for src,dst,m,c in mats:
                    new(src,m,.067,root);new(dst,m,.067,src,c)
                one=new(p1,Matrix(self.rest[up]),(B-A).length,E[up].parent.name);one.tail=B
                two=new(p2,Matrix(self.rest[lo]),(C-B).length,p1);two.tail=C;two.use_connect=True
                for k,parent in [(up,p1),(lo,p2)]:
                    new('OUT-'+k,Matrix(self.rest[k]),E[k].length,parent)
                self.limbs.append(dict(hand=hand,j=j,up=up,lo=lo,end=end,target=ctl,pole=tip,
                    m1=p1,m2=p2,prop=prop,bend=pole,base=source,guide=sourcepole))
        waist=E['n_hara'];wc=Matrix.Translation(waist.head.copy())
        new('CTRL_Waist',wc,.09,waist.parent.name,center)
        waist.parent=E['CTRL_Waist']
        bpy.ops.object.mode_set(mode='OBJECT')
        self.rest={b.name:np.array(b.matrix_local)for b in data.bones}
        P=arm.pose.bones
        def style(name,kind,color):
            p=P[name];p.custom_shape=shapes[kind];p.use_custom_shape_bone_size=False
            p.bone.color.palette='CUSTOM';cc=p.bone.color.custom
            cc.normal=color;cc.select=tuple(min(1.,x+.3)for x in color);cc.active=(1,.93,.58)
            if hasattr(p,'custom_shape_wire_width'):p.custom_shape_wire_width=2.
            self.control_names.append(name)
        style('CTRL_Waist','waist',(1.,.72,.14))
        # Follow the moving pelvis visually while keeping its correction an
        # independent offset on top of the source channels.
        P['CTRL_Waist'].custom_shape_transform=P['n_hara']
        for l in self.limbs:
            color=(.09,.79,1.) if l['j']=='l' else (1.,.35,.10)
            style(l['target'],'hand' if l['hand'] else 'foot',color);style(l['pole'],'guide',color)
            for k in [l['target'],l['pole']]:P[k].lock_scale=(True,True,True)
            P[l['pole']].lock_rotation=(True,True,True)
            m1,m2=P[l['m1']],P[l['m2']]
            ik=m2.constraints.new('IK');ik.name='IK · 目标与方向'
            ik.target=arm;ik.subtarget=l['target'];ik.chain_count=2;ik.use_stretch=False;ik.iterations=100
            ik.pole_target=arm;ik.pole_subtarget=l['pole']
            A,B,C=[data.bones[l[k]].head_local.copy() for k in ('up','lo','end')]
            ref=data.bones[l['m1']].matrix_local.to_3x3().col[0]
            ik.pole_angle=-roll_angle(A,B,C,ref)
            arm[l['prop']]=1.
            arm.id_properties_ui(l['prop']).update(default=1.,min=0.,max=1.,description='1 拖动彩色目标，0 调原生 FK 骨骼。未做额外修正时两者已对齐。')
        bpy.context.view_layer.update()

    def frame_worlds(self,raw):
        result={}
        for i,n in enumerate(self.spec['names']):
            if n not in self.rest:continue
            # Apply native deformation to a Blender edit bone with arbitrary roll.
            A=self.T@raw[:,i]@self.offsets[n]
            result[n]=A
        return result

    def add_controls(self,world,c):
        P=self.arm.pose.bones
        for l in self.limbs:
            a,b,d=[world[l[k]][:,:3,3] for k in ('up','lo','end')]
            direction=normalized(d-a);plane=(b-a)-direction*((b-a)*direction).sum(axis=1,keepdims=True)
            tiny=np.linalg.norm(plane,axis=1)<1e-5
            for ix in np.where(tiny)[0]:
                plane[ix]=plane[ix-1] if ix else np.array([0.,1. if l['hand'] else -1.,0.])
            p=b+normalized(plane)*(.25 if l['hand']else .33)
            guide=np.repeat(np.eye(4)[None],len(p),0);guide[:,:3,3]=p
            for n,v in [(l['base'],world[l['end']]),(l['guide'],guide)]:
                c.transform(P[n],np.linalg.inv(self.rest[n])@v)

    def calibrate(self,w,c):
        # Evaluate the two-link solver on this skeleton. Keep per-frame twist
        # offsets on hidden children, leaving artist controls free of keys.
        P=self.arm.pose.bones;pos={l[k]:[] for l in self.limbs for k in ('up','lo')}
        rest={}
        for l in self.limbs:
            for key,h in (('up','m1'),('lo','m2')):
                k=l[key]
                rest[k]=Matrix(self.rest['OUT-'+k]).inverted()@Matrix(self.rest[l[h]])
        for i in range(len(next(iter(w.values())))):
            if c:self.s.frame_set(i+1)
            for l in self.limbs:
                for key,h in (('up','m1'),('lo','m2')):
                    k=l[key]
                    v=rest[k]@P[l[h]].matrix.inverted_safe()@Matrix(w[k][i])
                    pos[k].append(v)
        for k,rec in pos.items():
            if c:c.transform(P['OUT-'+k],np.asarray(rec))
            else:P['OUT-'+k].matrix_basis=rec[0]

    def connect(self):
        P=self.arm.pose.bones
        for l in self.limbs:
            for key in ('up','lo','end'):
                k=l[key]
                con=P[k].constraints.new('COPY_TRANSFORMS');con.name='IK · '+l['prop']
                con.target=self.arm;con.subtarget='OUT-'+k if key!='end' else l['target']
                con.target_space=con.owner_space='POSE'
                drv=con.driver_add('influence').driver;drv.type='AVERAGE'
                v=drv.variables.new();v.name='ik';v.type='SINGLE_PROP'
                v.targets[0].id=self.arm;v.targets[0].data_path='["'+l['prop']+'"]'
        bpy.context.view_layer.update()

    def action(self,raw,record):
        P=self.arm.pose.bones
        self.offsets={b['name']:np.linalg.inv(np.asarray(b['matrix']))@self.T.T@self.rest[b['name']] for b in self.B}
        w=self.frame_worlds(raw)
        c=Curves(record['name'],self.arm)
        c.action['来源编号']=record['uid'];c.action['作者']=record.get('author','')
        for b in self.B:
            n=b['name']
            if n not in w or abs(b['hinge'])>1.e-7:continue
            par=self.B[b['parent']]['name'] if b['parent']>=0 else ''
            v=np.linalg.inv(self.rest[n])
            if par in w:v=v@self.rest[par]@np.linalg.inv(w[par])
            c.transform(P[n],v@w[n])
        if self.ik:
            self.add_controls(w,c)
            c.apply(self.ad);self.s.frame_set(1)
            self.calibrate(w,c);self.ad.action=None
            for b in P:b.matrix_basis=Matrix.Identity(4)
        c.action.use_frame_range=True;c.action.frame_start=1;c.action.frame_end=max(2,record['frames'])
        return c

    def install(self,actions):
        if self.ik:
            if not actions:self.calibrate({n:m[None]for n,m in self.rest.items()},None)
            self.connect()
        if actions:
            for i,c in enumerate(actions):
                tr=self.ad.nla_tracks.new();tr.name=f'{i+1:02} · '+c.action.name
                strip=tr.strips.new(c.action.name,1,c.action)
                if c.slot:strip.action_slot=c.slot
                strip.extrapolation='HOLD';tr.mute=i!=0;tr.lock=True
            self.s.frame_start=1;self.s.frame_end=max(2,self.spec['takes'][0]['frames'])
            self.s.render.fps=30;self.s.render.fps_base=1.
        if self.spec['tweaks']:
            correction=Curves('✎ 动作修正 · 可随时解除关联',self.arm)
            correction.apply(self.ad)
            self.ad.action_blend_type='COMBINE';self.ad.action_influence=1.
            # Seed a zero offset on the controls, never overwrite base channels.
            if self.control_names:
                for n in self.control_names:
                    path=self.arm.pose.bones[n].path_from_id()
                    correction.add(path+'.location',np.zeros((1,3)),n)
                    if 'Pole' not in n:correction.add(path+'.rotation_quaternion',[[1.,0.,0.,0.]],n)
            else:correction.add(self.arm.pose.bones['n_hara'].path_from_id()+'.location',np.zeros((1,3)),'n_hara')
        self.s.frame_set(1)
        bpy.context.view_layer.update()

def camera(s,W,i,r,R):
    m=np.load(W/f'lens{i}.npz')
    data=bpy.data.cameras.new('镜头 '+r['name'])
    cam=bpy.data.objects.new('镜头 '+r['name'],data)
    s.collection.objects.link(cam);cam.rotation_mode='QUATERNION';data.clip_start=.002;data.clip_end=300.
    data.sensor_fit='VERTICAL';data.sensor_height=24
    T=np.eye(4);T[:3,:3]=R
    transforms=T@m['m'];lens=m['lens']
    q=[]
    for mat in transforms:
        v=Matrix(mat).to_quaternion()
        if q and v.dot(q[-1])<0:v.negate()
        q.append(v)
    motion=Curves('相机 · '+r['name'],cam)
    motion.add('location',transforms[:,:3,3],'移动')
    motion.add('rotation_quaternion',q,'旋转');motion.apply(cam.animation_data_create())
    zoom=Curves('焦距 · '+r['name'],data)
    zoom.add('lens',12/np.tan(np.radians(lens[:,0])/2),'焦距',True)
    zoom.add('ortho_scale',2*lens[:,2],'正交',True)
    zoom.apply(data.animation_data_create())
    data.type='ORTHO' if lens[0,1] else 'PERSP'
    if not i:s.camera=cam
    return cam

def install(arm,s,meta,R,W,objs):
    if not (W/'director.json').exists():return {}
    spec=json.loads((W/'director.json').read_bytes())
    takes=spec['takes'];hidden=[o.hide_viewport for o in objs]
    for o in objs:o.hide_viewport=True
    rig=Rig(arm,meta['bones'],R,spec,s)
    actions=[]
    for i,r in enumerate(takes):
        print('ACTION',i,r['name'],r['frames'],flush=True)
        raw=np.load(W/f'take{i}.npy',mmap_mode='r')
        actions.append(rig.action(raw,r))
    rig.install(actions)
    sounds=0;cams=0
    for i,r in enumerate(takes):
        if r.get('cam'):
            cam=camera(s,W,i,r,R);cams+=1
        if r.get('audio'):
            seq=s.sequence_editor_create()
            container=seq.strips if hasattr(seq,'strips') else seq.sequences
            offset=round(r['offset']*30)
            snd=container.new_sound(r['name'],str(W/r['audio']),min(127,i+1),1+offset)
            if offset<0 and snd.frame_final_end>1:snd.frame_offset_start=-offset
            if snd.frame_final_end>r['frames']+1 and snd.frame_final_start<=r['frames']:
                snd.frame_final_end=r['frames']+1
            snd.mute=i!=0;snd.sound.pack();snd.sound.filepath='//'+r['title']
            if not snd.sound.packed_file:raise ValueError('音乐没有打包成功')
            sounds+=1
    if sounds:s.sync_mode='AUDIO_SYNC'
    for o,v in zip(objs,hidden):o.hide_viewport=v
    note=bpy.data.texts.new('先读我 · 动画与修正')
    note.write('幻化柜 r5.11    天河沙夜@伊修加德\n\n空格播放。选择角色骨架，在非线性动画编辑器展开骨架，只有一条原动作轨道应处于启用状态。切换后按下方说明调整结束帧。\n')
    if spec['tweaks']:note.write('动作修正是可编辑的独立动作。在姿态模式移动控制器，按 I 插帧。原始轨道已锁定。把上层动作的影响调到 0，或解除其关联，即可查看原动作。切换原动作时请另建修正动作或解除旧修正。请给修正前后各插入还原帧。\n')
    if rig.ik:note.write('手环、脚框使用 G 和 R，菱形改变弯曲方向，腰环控制重心。物体自定义属性 IK 值 0 为原骨骼，1 为控制器。修正后切换可能改变姿势。\n')
    note.write('多段音乐在视频序列编辑器分别静音。配布相机在场景中按动作命名。\n\n')
    for i,r in enumerate(takes):note.write(f"{i+1:02}   {r['name']}    1–{r['frames']} 帧    {r['author']}\n")
    if rig.ik:
        bpy.context.view_layer.objects.active=arm;arm.select_set(True)
        bpy.ops.object.mode_set(mode='POSE')
        active=arm.data.bones['CTRL_Hand_IK.L'];arm.data.bones.active=active
        for p in arm.pose.bones:
            if hasattr(p,'select'):p.select=p.name==active.name
            elif hasattr(p.bone,'select'):p.bone.select=p.name==active.name
        for sc in bpy.data.screens:
            for area in sc.areas:
                if area.type=='VIEW_3D':
                    sp=area.spaces.active;sp.overlay.show_overlays=True
                    sp.overlay.show_floor=False;sp.overlay.show_extras=False;sp.overlay.show_relationship_lines=False
                    sp.overlay.show_axis_x=False;sp.overlay.show_axis_y=False
    if takes:
        # Verify the solved IK target at representative frames while still in the isolated export process.
        raw=np.load(W/'take0.npy',mmap_mode='r')
        err=0.;where=''
        for frame in sorted({1,min(67,len(raw)),(len(raw)+1)//2,len(raw)}):
            s.frame_set(frame)
            for name in ('j_te_l','j_te_r','j_asi_b_l','j_asi_b_r','j_asi_d_l','j_asi_d_r','j_kao'):
                if name not in arm.pose.bones:continue
                goal=R@raw[frame-1,spec['names'].index(name),:3,3]
                dist=float(np.linalg.norm(np.array(arm.pose.bones[name].head)-goal))
                if dist>err:err=dist;where=name+' '+str(frame)
        print('IK/FK 验证',err,where,flush=True)
        if not math.isfinite(err) or err>.008:raise ValueError('动画与预览位置偏差过大 '+where+' '+str(err))
        s.frame_set(1)
    return dict(actions=len(actions),frames=[x['frames'] for x in takes],ik=rig.ik,correction=spec['tweaks'],
                audio=sounds,cameras=cams,motion_error=err if takes else 0.)

