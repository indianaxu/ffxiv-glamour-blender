"""Native skeleton sampling shared by the wardrobe preview and .blend writer."""
import numpy as np
import math, re, struct
from r5_vmd import Vmd,read_pose,rot,unit,swing,normname
import r5_store as store
from preset_customization import body_world

I=np.eye(3)
ZERO=np.zeros(3)
FLAT=(ZERO,I)
def world_body(player,world):
    pose=player.character.base.pose
    return body_world(world,player.reference['skeleton_parents'],player.reference['skeleton_names'].tolist(),
                      pose['customization']['body'],pose['preset']['parameters']['race'])[0]

def solve_leg(w,idx,side,goal,rotation,forward):
    # Analytic two-link IK using the FK knee for the bend plane.
    a,b,c,d,e=[idx['j_asi_'+k+'_'+side] for k in 'abcde']
    start,knee,foot=w[[a,b,d],:3,3].copy()
    v=goal-start;u=unit(v);l1=np.linalg.norm(knee-start);l2=np.linalg.norm(foot-knee)
    if np.linalg.norm(v)<1e-5 or min(l1,l2)<1e-5:return
    length=np.clip(np.linalg.norm(v),abs(l1-l2)+.0001,l1+l2-.00001)
    foot2=start+u*length
    # The native ankle's local Z is NOT anatomical forward. Project the
    # source FK bend plane before changing the ankle, then blend toward
    # calibrated forward as the FK leg straightens. No previous-frame state.
    axis=unit(foot-start)
    pref=knee-start
    pole=pref-axis*(pref@axis)
    pole=pole-u*(pole@u)
    fallback=unit(forward-u*(forward@u))
    if np.linalg.norm(fallback)<.001:fallback=unit(np.cross(u,[1.,0.,0.]))
    factor=np.clip((np.linalg.norm(pole)-.012)/.043,0.,1.)
    alignment=unit(pole)@fallback
    factor*=np.clip((alignment+.1)/.55,0.,1.)
    sidev=unit(pole)*factor+fallback*(1.-factor)
    h=(l1*l1-l2*l2+length**2)/(2*length)
    k2=start+u*h+unit(sidev)*math.sqrt(max(0,l1*l1-h*h))
    # Do not commit an IK result that reverses a clearly authored knee.
    # Compare transverse vectors, not pose-dependent component signs.
    before=pref-axis*(pref@axis)
    after=k2-start-u*((k2-start)@u)
    if (np.linalg.norm(before)>.04 and np.linalg.norm(after)>.02
            and before@after<0) or not np.isfinite(k2).all():
        return False
    r1=swing(knee-start,k2-start);r2=swing(foot-knee,foot2-k2)
    w[a,:3,:3]=r1@w[a,:3,:3]
    for j in {b,c,idx.get('n_hizasoubi_'+side,b)}:
        w[j,:3,:3]=r2@w[j,:3,:3];w[j,:3,3]=k2+r2@(w[j,:3,3]-knee)
    r3=rotation@np.linalg.inv(w[d,:3,:3])
    w[e,:3,3]=foot2+r3@(w[e,:3,3]-foot)
    w[e,:3,:3]=r3@w[e,:3,:3]
    w[d,:3,:3]=rotation;w[d,:3,3]=foot2
    return True

def facial_maps(p):
    if hasattr(p,'r5_targets'):return p.r5_targets
    from pmx_morphs import authored_targets
    b=p.character.outfit.bind
    p.r5_targets={}
    data=authored_targets(p.character.base,p.character.outfit,b)
    if data:
        parents=p.reference['skeleton_parents'];inv=np.linalg.inv(b)
        for row in data[0]:
            delta=row['delta'];changes={}
            for i,j in enumerate(parents):
                if j<0 or np.allclose(delta[i],delta[j],atol=1e-6):continue
                changes[i]=inv[j]@np.linalg.solve(delta[j],delta[i])@b[j]-np.eye(4)
            p.r5_targets[normname(row['name'])]=changes
    return p.r5_targets

def pap_clip(p,r):
    from animation.emote_preview import read_skeleton
    from r5_pap import select_pap,MotionTagReader,decoder_for,pap_header
    from r5_categories import riding_path
    race=p.character.base.pose['identity']['race_sex_id']
    path,asset=select_pap(p,r,race)
    if asset.stat().st_size>store.LIMIT:raise ValueError('PAP 超出单个文件大小限制。')
    raw=asset.read_bytes();header=pap_header(raw)
    if header['model_type']!=0:raise ValueError('仅支持人形角色 PAP')
    source=header['model_id']
    if not source:source=race
    clips=[v for v in header['clips'] if not v['is_face']]
    if not clips:raise ValueError('PAP 没有人物身体片段')
    clip=next((v for v in clips if v['name']==r.get('clip')),clips[0])
    name=clip['name'];index=clip['binding_index']
    try:
        from r5_lips import FaceReader
        class BodyReader(MotionTagReader,FaceReader):
            """Recognize both direct transforms and packed byte arrays."""
        objects=BodyReader(raw[header['havok_offset']:header['footer_offset']]).read(animation=True,mod_body=True)
    except (ValueError,IndexError,KeyError,TypeError) as exc:
        raise ValueError('PAP 动画数据不完整或骨骼绑定无效。') from exc
    boxes=[v for v in objects if v['__type__']=='hkaAnimationContainer']
    if len(boxes)!=1 or not 0<=index<len(boxes[0]['bindings']):raise ValueError('PAP 动画绑定不正确')
    binding=boxes[0]['bindings'][index]
    if binding['blendHint']!=0:raise ValueError('不支持叠加式 PAP，需要单独的身体舞蹈片段')
    decoder=decoder_for(binding['animation'],binding['transformTrackToBoneIndices'])
    path_for=lambda i:f'chara/human/c{i:04}/skeleton/base/b0001/skl_c{i:04}b0001.sklb'
    src=p.pack.read(path_for(source));dst=p.pack.read(path_for(race))
    skel=read_skeleton(src);target=read_skeleton(dst)
    from r5_pap import body_tracks
    decoder,tracks=body_tracks(binding,decoder,header,source,skel,p.pack)
    binding={k:binding[k] for k in ('originalSkeletonName','blendHint')}|{'transformTrackToBoneIndices':tracks}
    mapping=None
    if race!=source and (race,source) not in ((301,101),(1201,1101)):
        from animation.animation_mapping import MotionLines,BodyMappingPlan
        lines=MotionLines(p.pack.read('chara/xls/animation/MotionLineTable.mlt'))
        try:flags=lines.flags(name)
        except (ValueError,KeyError,NotImplementedError):flags=lines.flags('cbem_dance04_2lp')
        mapping=BodyMappingPlan(src,dst,binding,flags)
    result=dict(binding=binding,decoder=decoder,source=source,target=race,source_raw=src,target_raw=dst,
                bones=[x['name']for x in target['bones']],duration=decoder.duration,mapping=mapping,source_path=path)
    notices=[]
    if riding_path(path):notices.append('骑乘片段只预览人物，部分姿势会保持静止。')
    if getattr(decoder,'skipped',0):
        notices.append(f'使用原版骨骼预览，已跳过 {decoder.skipped} 条附加骨骼轨道。')
    if notices:result['rig_notice']=' '.join(notices)
    if r['enable'].get('face',True) and 'face' not in r['media'] and raw.find(b'cfxl_',header['footer_offset'])>=0:
        from r5_lips import cue
        try:result['lip_cue']=cue(raw,header,name)
        except (ValueError,KeyError,IndexError,TypeError,NotImplementedError,struct.error,AttributeError,OverflowError) as exc:
            result['face_notice']='未启用原包口型。'+str(exc)[:120]
    return result

class Motion:
    def __init__(self,p,row):
        self.r=row;self.p=p;self.uid=row['id'];self.enable=row['enable']
        self.rejected=set();self.camera_notice=None
        self.body=self.enable.get('body',True);self.face=self.enable.get('face',True)
        self.idx=p.character.outfit.names;self.bind=p.character.outfit.bind
        self.parents=p.reference['skeleton_parents'];self.local=p.reference['skeleton_local']
        self.names=p.reference['skeleton_names'].tolist()
        self.height=p.character.base.pose['customization']['body']['height_scale']
        self.scale=.08*self.bind[self.idx['n_hara'],1,3]
        self.bones={};self.morphs={};self.ik={};self.cam=None;self.xcp=None;self.pose=None;self.end=0
        self.rest=np.linalg.inv(self.bind[:,:3,:3]);self.row=store.motion_row(row)
        for role,asset in row['media'].items():
            if role=='camera' and asset[0].endswith('.xcp'):
                from r5_xcp import Xcp
                if self.enable.get('camera',True) or row['format']=='XCP':
                    try:
                        path=store.blob(self.uid,asset[0],row=row)
                        if path.stat().st_size>8+32*108002:raise ValueError('XCP 镜头超过一小时。')
                        cam=Xcp(path.read_bytes())
                    except (OSError,ValueError) as exc:
                        if row['format']=='XCP':raise
                        self.camera_notice='已跳过不可用的 XCP 镜头，请在「动作设置」中重新选择。'
                        continue
                    if row['format']=='XCP':self.end=cam.end
                    if self.enable.get('camera',True):self.xcp=cam
                continue
            if role=='audio' or role!='motion' and not self.enable.get(role,True):continue
            data=store.blob(self.uid,asset[0]).read_bytes()
            if asset[0].endswith('.pose'):
                self.pose=read_pose(data)
                if not set(self.pose).intersection(self.names):raise ValueError('姿态与 FF14 骨骼名称不匹配')
            if not asset[0].endswith('.vmd'):continue
            v=Vmd(data);self.end=max(self.end,v.end)
            if role=='motion':
                self.bones.update(v.bones);self.ik.update(v.ik)
            if role in ('face','motion') and self.face:
                self.morphs.update(v.morphs)
                if role=='face':self.bones.update({k:t for k,t in v.bones.items() if '目' in k})
            if v.cameras and self.enable.get('camera',True):self.cam=v
        self.bone_map={}
        def assign(ff,*jp):
            if ff in self.idx and any(n in self.bones for n in jp):self.bone_map[self.idx[ff]]=jp
        assign('n_root','全ての親');assign('n_hara','センター','グルーブ','腰')
        for ff,jp in [('j_sebo_a','上半身'),('j_sebo_b','上半身2'),('j_sebo_c','上半身3'),('j_kosi','下半身'),('j_kubi','首'),('j_kao','頭')]:assign(ff,jp)
        for side,j in [('l','左'),('r','右')]:
            for ff,jp in [('j_sako','肩'),('j_ude_a','腕'),('j_ude_b','ひじ'),('j_te','手首'),('j_asi_a','足'),('j_asi_b','ひざ'),('j_asi_d','足首'),('j_asi_e','つま先')]:
                suffix={'腕':['腕捩'],'ひじ':['手捩']}.get(jp,[])
                assign(ff+'_'+side,j+jp,*[j+x for x in suffix])
            for ff,jp in [('j_oya','親指'),('j_hito','人指'),('j_naka','中指'),('j_kusu','薬指'),('j_ko','小指')]:
                n=j+jp
                if ff=='j_oya':
                    assign(ff+'_a_'+side,n+'0',n+'1');assign(ff+'_b_'+side,n+'2')
                else:
                    assign(ff+'_a_'+side,n+'1');assign(ff+'_b_'+side,n+'2',n+'3')
            if self.face:assign('j_f_eye_'+side,'両目',j+'目')
        self.local_face=facial_maps(p) if self.morphs else {}
        self.factor={self.idx[n]:.62 for n in self.idx if '_b_' in n and n.split('_')[1] in ['hito','ko','kusu','naka']}
        self.duration=max(1/30,self.end/30)
        self.pap=None
        if row['format'] in ('PAP','TTMP','TTMP2','PMP'):
            self.pap=pap_clip(p,row);self.duration=self.pap['duration']
        self.data={'row':self.row,'duration':self.duration,'pending_rules':[],'omitted_visuals':[],
                   'source_path':'user/'+str(self.uid),'external':self,'automatic_faces':None}
        if self.pap:self.data.update(self.pap)
        if self.data.get('lip_cue'):
            from r5_lips import prepare_lips
            try:
                self.data['automatic_faces']=prepare_lips(p,row,self.data['lip_cue'],self.duration)
            except (ValueError,KeyError,IndexError,TypeError,OSError,NotImplementedError,struct.error,AttributeError,OverflowError) as exc:
                # The body is independent. Never substitute another face or
                # generate mouth shapes when this character has no exact match.
                self.data['face_notice']='未启用原包口型。'+str(exc)[:120]
        if self.bones and self.body and not self.bone_map:raise ValueError('没有识别到标准 MMD 人形骨骼')

    def sample(self,t,old):
        if self.pose:
            from animation.external_pose import model_world
            from geometry_probe import local_matrix
            selected={self.idx[n]:v for n,v in self.pose.items() if n in self.idx and
                      (self.body if self.idx[n]<self.p.body_count else self.face)}
            rotations={i:local_matrix(dict(translation=(0.,0.,0.),rotation=tuple(unit(q)),scale=(1.,1.,1.)))[:3,:3]
                       for i,(_,q,_) in selected.items() if q is not None}
            # The stock pose library uses model-space orientations and keeps
            # this character's bone lengths, proportions and local stretch.
            base=model_world(old,self.parents,rotations)
            if not (self.enable.get('pose_scale') or self.enable.get('pose_pos')):return base
            out=base.copy()
            for i,j in enumerate(self.parents):
                if j>=0:out[i]=out[j]@np.linalg.solve(base[j],base[i])
                if i not in selected:continue
                point,_,s=selected[i]
                if s is not None and self.enable.get('pose_scale') and np.all(s>.05) and np.all(s<5):
                    out[i,:3,:3]=out[i,:3,:3]@np.diag(s)
                if point is not None and self.enable.get('pose_pos'):out[i,:3,3]=point*self.height
            return out
        if not self.bones or not self.body and not self.face:return old.copy()
        out=np.empty_like(old);f=t*30
        anim={k:v.bone(f) for k,v in self.bones.items() if len(v.keys)>1 or v.keys[0]!=0 or np.any(v.data[0][0]) or np.any(v.data[0][1][:3])}
        for i,j in enumerate(self.parents):
            out[i]=out[j]@self.local[i] if j>=0 else self.local[i]
            if i not in self.bone_map:continue
            R=I;shift=ZERO
            for k in self.bone_map[i]:
                move,r=anim.get(k,FLAT)
                shift=shift+R@move
                if i in self.factor and len(self.bone_map[i])>1 and r is not I:
                    # Collapse the two distal MMD phalanges without overcurling.
                    u,_,v=np.linalg.svd(I*(1-self.factor[i])+r*self.factor[i]);r=u@v
                R=R@r
            axis=out[i,:3,:3]@self.rest[i]
            out[i,:3,3]+=axis@(shift*self.scale)
            out[i,:3,:3]=axis@R@self.bind[i,:3,:3]
        if not self.body:
            result=old.copy()
            for i in range(self.p.body_count,len(self.parents)):
                j=self.parents[i]
                if j>=0:result[i]=result[j]@np.linalg.solve(out[j],out[i])
            return result
        if self.enable.get('foot',True):
            for s,j in [('l','左'),('r','右')]:
                key=j+'足IK'
                if key not in anim or key in self.ik and not self.ik[key].at(f)[0][0]:continue
                point,r=anim[key];pa,rp=anim.get(key+'親',FLAT)
                ank=self.bind[self.idx['j_asi_d_'+s]]
                root=out[self.idx['n_root']]@np.linalg.inv(self.bind[self.idx['n_root']])
                target=ank[:3,3]+(pa+rp@point)*self.scale
                target=root[:3,:3]@target+root[:3,3]
                target[1]=max(.012,target[1])
                foot_rotation=root[:3,:3]@rp@r
                thigh=self.idx['j_asi_a_'+s]
                anatomical=(out[thigh,:3,:3]@self.rest[thigh])[:,2]
                forward=(anatomical*.7+foot_rotation[:,2]*.3) if j+'足' in anim else foot_rotation[:,2]
                if not solve_leg(out,self.idx,s,target,foot_rotation@ank[:3,:3],forward):
                    self.rejected.add((round(f),s))
                elif j+'つま先IK' in anim and (j+'つま先IK' not in self.ik or self.ik[j+'つま先IK'].at(f)[0][0]):
                    # Toe goal relative to the rotated foot control.
                    toe=self.idx['j_asi_e_'+s];ankle=self.idx['j_asi_d_'+s]
                    direction=out[toe,:3,3]-out[ankle,:3,3]
                    tip=self.bind[toe,:3,3]-ank[:3,3]+anim[j+'つま先IK'][0]*self.scale
                    twist=swing(direction,foot_rotation@tip)
                    out[ankle,:3,:3]=twist@out[ankle,:3,:3]
                    out[toe,:3,3]=out[ankle,:3,3]+twist@direction
                    out[toe,:3,:3]=twist@out[toe,:3,:3]
        return world_body(self.p,out)

    def face_deltas(self,t):
        result={}
        for src,curve in self.morphs.items():
            weight=min(1.,max(0.,curve.scalar(t*30)))
            if weight<.0001:continue
            aliases={'ワ':(('あ',.9),('にやり',.45)),'笑顔':(('笑い',1.),('にやり',.5)),
                     'ウィンク右2':(('ウィンク右',1.),),'ウィンク2':(('ウィンク',1.),)}
            for name,scale in aliases.get(src,((src,1.),)):
                for idx,d in self.local_face.get(name,{}).items():
                    result[idx]=result.get(idx,np.eye(4))+weight*scale*d
        return result
    def camera(self,t):
        if self.xcp:
            return self.xcp.camera(t-self.r.get('xcp_offset',0.),self.r.get('xcp_scale',1.),self.r.get('height',0.),self.r.get('xcp_back',0.))
        return self.cam.camera(t,self.scale*self.height,self.r.get('height',0.)) if self.cam else None

def custom(p,uid):
    if not hasattr(p,'personal'):p.personal={}
    if uid not in p.personal:
        item=Motion(p,store.get(uid))
        if len(p.personal)>=4:p.personal.pop(next(iter(p.personal)))
        p.personal[uid]=item
    return p.personal[uid].data

def adjust(world,old,idx):
    i=idx['n_hara']
    world[:,(0,2),3]-=world[i,(0,2),3]-old[i,(0,2),3]
    return world
