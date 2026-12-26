"""First offline emote player: source single-body timelines, bounded clips."""
from collections import OrderedDict
from dataclasses import replace
import copy,hashlib,json,math,re,struct
from pathlib import Path
import numpy as np
from ff14_readonly import Sheet
from cn_pap_load_table import PapLoadTable
from default_stance_probe import pap_header
from havok_probe import TagReader,read_skeleton
from spline_animation import SplineAnimation
from prepare_fixed_stance import normal_local_pose,world_pose
from prepare_preset_customization import bundle_arrays
from preset_customization import body_world
from static_shared_idle import local_shared_pose,identity_shared_binding
from animation.skinning import PosePalettes, palette_owners, posed_positions


def selection(value):
    if value is None:return None
    if not isinstance(value,dict)or set(value)-{'id','time','phase'}:raise ValueError('情感动作参数不正确')
    identifier=value.get('id');time=value.get('time',0.)
    if type(identifier)is not int or not (0<identifier<65536 or 1000000<=identifier<2147483648):raise ValueError('情感动作编号不正确')
    if type(time)not in(int,float)or not math.isfinite(time)or not 0<=time<=3600:raise ValueError('情感动作时间不正确')
    if 'phase'in value and value['phase']!='end':raise ValueError('情感动作阶段不正确')
    return {'id':identifier,'time':float(time),**({'phase':'end'}if 'phase'in value else{})}


def catalogue(pack):
    from resources.emote_resources import LAYOUTS
    sheets={name:Sheet(pack,name)for name in('Emote','ActionTimeline','EmoteMode')}
    for name,sheet in sheets.items():
        if(sheet.header.column_hash,sheet.header.fixed_size)!=LAYOUTS[name]:raise ValueError('情感动作数据表布局尚未核对')
    actions={r.id:r.value(6)for r in sheets['ActionTimeline'].rows()};result=[]
    modes={r.id:(r.value(0),r.value(1))for r in sheets['EmoteMode'].rows()}
    emotes={r.id:r for r in sheets['Emote'].rows()}
    for row in sheets['Emote'].rows():
        name=row.value(0);key=actions.get(row.value(1),'')
        if not name or not key:continue
        if not re.fullmatch('[a-z0-9_/]+',key)or '..'in key.split('/'):raise ValueError('情感动作路径不正确')
        facial=key.startswith('facial/')
        mode=modes.get(row.value(12));start_key=None;end_key=None;end_id=None
        if mode and mode[0]==row.id:
            start_key=actions.get(row.value(2))or None
            end_row=emotes.get(mode[1])
            if end_row is not None and mode[1]:end_key=actions.get(end_row.value(1))or None;end_id=mode[1]
        for path in(start_key,end_key):
            if path and(not re.fullmatch('[a-z0-9_/]+',path)or'..'in path.split('/')):raise ValueError('动作阶段路径不正确')
        result.append({'id':row.id,'name':name,'icon':row.value(20),'key':key,'facial':facial,
            'start_key':start_key,'end_key':end_key,'end_id':end_id,'persistent':bool(mode and mode[0]==row.id),
            'notice':'叠加到当前站姿或身体动作'if facial else'播放身体、已支持的配套表情及附属模型'})
    return sorted(result,key=lambda x:(x['facial'],x['id']))


def timeline(raw,*,facial=False):
    """One actor animation plus optional attachment/FX and excluded audio."""
    from animation.emote_timeline import TimelineGraph,OPTIONAL_VISUALS,AUDIO
    # Keep unsupported-event errors explicit even for streams lacking the
    # required actor hierarchy; malformed known streams still fail validation.
    if len(raw)>=20 and raw[:4]==b'TMLB'and raw[12:16].startswith(b'C'):
        raise NotImplementedError('此动作的时间线事件尚未接入')
    graph=TimelineGraph(raw);animations=[e for e in graph.events if e['tag']=='C010']
    if(len(graph.actors)!=1 or len(animations)!=1 or
        any(e['tag']not in OPTIONAL_VISUALS|AUDIO|{'C010'}for e in graph.events)):
        raise NotImplementedError('此动作的角色或动画轨道组合尚未接入')
    event=animations[0]
    if graph.root['start_frame']or event['start_frame']or event['actor_start']or event['track_start']or event['track_lua']:
        raise NotImplementedError('此动作的延迟或轨道组合尚未接入')
    start=event['sample_start'];end=event['sample_end'];flags=event['flags']
    if any(event['payload'][8:12])or flags!=(0x08000001 if facial else 0)or start!=0 or end<=0:
        raise NotImplementedError('此动作的分层或表情控制尚未接入')
    if facial and end!=1.:raise NotImplementedError('此表情不是单帧定格轨道')
    # C010 AnimationEnd is a clip-frame control, not an unconditional lifetime.
    # This path admits Flags==0 only: play the PAP's authored duration. Enabled
    # time control still fails the flags guard above until its mapping is added.
    return event['name'],math.inf


def character_timeline(graph,clips):
    """Extract the actor clip for standalone preview, excluding scene logic.

    Graph ownership and source PAP bounds remain validated by their parsers.
    Interaction waits, actor placement and props do not gate this preview.
    """
    available={v['name']for v in clips if not v['is_face']}
    order={actor:i for i,actor in enumerate(graph.actors)}
    candidates=[e for e in graph.events if e['tag']=='C010'and e['name']in available]
    if not candidates:raise NotImplementedError('此动作没有可读取的角色动画片段')
    event=min(candidates,key=lambda e:(order[e['actor_id']],e['actor_start']+e['track_start']+e['start_frame'],e['id']))
    return event,tuple(e for e in graph.events if e['id']!=event['id'])


def pap_route(pack,race,key,*,motion='bt_common'):
    plt=PapLoadTable(pack.read('chara/xls/animation/paploadtable.plt'));exact=[];wild=[]
    for i in range(plt.common_count):
        _,prefix,offset=struct.unpack_from('<III',plt.raw,plt.common+i*12);start=plt.names+offset;end=plt.raw.find(b'\0',start)
        if not 0<=start<end<=start+192:raise ValueError('动作路由名称越界')
        # PLT names repeat for each weapon motion prefix. Ordinary sheathed
        # emotes select bt_common before applying the race's sparse override.
        if plt.string(plt.prefix+prefix,plt.names)!=motion:continue
        name=plt.raw[start:end].decode('ascii')
        if name==key:exact.append(i)
        elif name.endswith('/*')and key.startswith(name[:-1]):wild.append((len(name),i))
    if len(exact)>1:raise ValueError('动作路由不唯一')
    index=exact[0]if exact else max(wild)[1]if wild else None
    model,variant,prefix=struct.unpack('<IHH',plt.packet(race,1,index))if index is not None else(race,1,None)
    if model not in range(101,1802,100)or not 0<variant<10000:raise NotImplementedError('此动作的骨架路由尚未接入')
    group=plt.string(plt.prefix+prefix,plt.names)if prefix is not None else motion
    return model,f'chara/human/c{model:04}/animation/a{variant:04}/{group}/{key}.pap'


def check_binding_name(name,source,skeleton):
    root=skeleton['bones'][0]['name']
    if name!=root and not(name.startswith(f'c{source:04}_')and name.rsplit(':',1)[-1]==root):
        raise ValueError('动作原始骨架绑定不一致')


native_face_propagation=True


class FacePropagationPlan:
    """Keep the active reference hierarchy; update sparse facial tracks in C++."""
    def __init__(self,old,parents,start):
        self.old=old
        self.parents=np.ascontiguousarray(parents,dtype='<i4')
        self.start=start
        self.relatives=np.empty((len(old)-start,4,4),dtype='<f8')
        self.missing=set(range(start,len(old)))

    def evaluate(self,world,face_locals,retarget,old_relatives,inverse):
        from prepare_fixed_stance import world_pose_native_compatible
        from effects.native_kernel import propagate_face

        if not world_pose_native_compatible():return False,None
        for i in self.missing.difference(face_locals):
            parent=int(self.parents[i])
            if parent<0:relative=self.old[i]
            else:
                key=(parent,i)
                if key not in old_relatives:old_relatives[key]=np.linalg.solve(self.old[parent],self.old[i])
                relative=old_relatives[key]
            self.relatives[i-self.start]=relative
            self.missing.remove(i)
        return propagate_face(world,self.parents,self.start,self.relatives,face_locals,retarget,inverse)


def reference_face_propagation(world,parents,start,old,old_relatives,face_locals,retarget):
    for i in range(start,len(parents)):
        parent=int(parents[i])
        if i in face_locals:relative=face_locals[i]
        elif parent<0:relative=old[i]
        else:
            key=(parent,i)
            if key not in old_relatives:old_relatives[key]=np.linalg.solve(old[parent],old[i])
            relative=old_relatives[key]
        if i in retarget:relative=relative@retarget[i]
        world[i]=world[parent]@relative if parent>=0 else relative


class EmotePreview:
    def __init__(self,character):
        self.character=character;self.pack=character.base.pack;self.rows=catalogue(self.pack)
        self.by_id={r['id']:r for r in self.rows};self.clips=OrderedDict();self.expressions=OrderedDict();self.current=None
        self.missing_weapon_clips = OrderedDict()
        self.base_pose_cache = None
        self.pose_palettes = None
        self.face_propagation = None
        path=Path(character.base.pose['source_assembly']['path']);raw=path.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=character.base.pose['source_assembly']['sha256']:raise ValueError('动作基础骨架资料已改变')
        assembly = json.loads(raw)
        reference=bundle_arrays(assembly,path,'bind_geometry_bundle')
        self.reference={k:reference[k]for k in('skeleton_names','skeleton_parents','skeleton_local')}
        self.face_retarget = None
        self.face_retarget_notice = None
        assets = getattr(self.pack, 'preview_assets', None)
        if assets is not None:
            from animation.facial_retarget import component_retarget
            try:
                self.face_retarget = component_retarget(assets, assembly, reference)
            except (Exception, SystemExit) as error:
                self.face_retarget_notice = '组件面部动画映射无法使用：' + str(error)
        posed=bundle_arrays(character.base.pose,character.pose_path,'customized_stance_geometry_bundle')
        self.posed={'skeleton_face_local':posed['skeleton_face_local']}
        race=character.base.pose['identity']['race_sex_id']
        self.body_count=len(read_skeleton(self.pack.read(f'chara/human/c{race:04}/skeleton/base/b0001/skl_c{race:04}b0001.sklb'))['bones'])

    def trim(self,identifier=None):
        active=self.current[1].emote if self.current else None
        path=active['source_path']if active and active['id']==identifier else None
        for key in list(self.clips):
            keep=self.clips[key]['source_path']==path if path else key==identifier
            if not keep:self.clips.pop(key)
        if identifier is None:
            self.current = None
            self.base_pose_cache = None
            self.pose_palettes = None
            self.face_propagation = None

    def base_pose(self, base, bind):
        # Cache the one active reference pose. Content guards also cover callers
        # that replace or edit the source arrays on the same scene object.
        fingerprint = tuple((array.shape, array.dtype.str, array.tobytes())
                            for array in (base.skinning, bind))
        cached = self.base_pose_cache
        if cached is None or cached[0] != id(base) or cached[1] != fingerprint:
            world = base.skinning @ bind
            cached = (id(base), fingerprint, world, np.linalg.inv(world), {})
            self.base_pose_cache = cached
        return cached[2:]

    def configure_weapons(self,choices):
        signature=json.dumps(choices or{},sort_keys=True)
        if getattr(self,'weapon_choice_signature',None)==signature:return
        self.weapon_motion=None
        if choices and choices.get('MainHand',{}).get('item_id'):
            from weapons.weapons import validate_rows
            from weapons.weapon_stance import motion_prefix
            core=self.character.outfit
            rows=validate_rows(core.database,choices,core.stains)
            self.weapon_motion=motion_prefix(rows,self.pack.read('chara/xls/weapontype/motion.wtd'),
                                             benchmark=getattr(self.pack,'benchmark_equipment',None))
        self.weapon_choice_signature=signature

    def requires_weapon(self,identifier,*,key=None):
        row=self.by_id.get(identifier)
        if not row or row['facial']:return False
        path_key=key or row['key']
        if not hasattr(self,'weapon_requirements'):self.weapon_requirements={}
        if path_key not in self.weapon_requirements:
            _,path=pap_route(self.pack,self.character.base.pose['identity']['race_sex_id'],path_key)
            try:self.pack.read(path);self.weapon_requirements[path_key]=False
            except FileNotFoundError:self.weapon_requirements[path_key]=True
        return self.weapon_requirements[path_key]

    def clip(self,identifier,*,key=None,ornament_row=None):
        if identifier>=1000000 and ornament_row is None:
            from r5_motion import custom
            return custom(self,identifier)
        original_id=identifier
        needs_weapon=ornament_row is None and self.requires_weapon(identifier,key=key)
        motion=getattr(self,'weapon_motion',None)if needs_weapon else'bt_common'
        if needs_weapon and not motion:raise NotImplementedError('此动作需要武器，请先在主武器栏试穿对应职业的武器。')
        if key is not None:identifier=(identifier,key)
        if needs_weapon:identifier=(original_id,key,motion)
        if ornament_row is not None:
            motion=ornament_row.get('motion','bt_common')
            identifier=('ornament',original_id,ornament_row['key'],motion)
        if identifier in self.clips:self.clips.move_to_end(identifier);return self.clips[identifier]
        if needs_weapon and identifier in self.missing_weapon_clips:
            self.missing_weapon_clips.move_to_end(identifier)
            raise NotImplementedError('当前武器职业没有此动作资源，请换用对应职业的武器。')
        row=ornament_row or self.by_id.get(identifier[0]if isinstance(identifier,tuple)else identifier)
        if row is None:raise ValueError('情感动作不存在')
        if row['facial']:raise NotImplementedError('面部表情轨道正在适配，当前先支持身体动作')
        path_key=key or row['key']
        tmb=self.pack.read('chara/action/'+path_key+'.tmb')
        race=self.character.base.pose['identity']['race_sex_id']
        source,path=pap_route(self.pack,race,row.get('pap_key',path_key),motion=motion)
        try:raw=self.pack.read(path)
        except FileNotFoundError:
            if needs_weapon:
                # Confirm the virtual path itself is absent. A missing data
                # file or transient resource read must remain retryable.
                try:self.pack.locate(path)
                except FileNotFoundError as error:
                    if error.args == (path,):
                        self.missing_weapon_clips[identifier] = None
                        if len(self.missing_weapon_clips) > 64:
                            self.missing_weapon_clips.popitem(last=False)
                raise NotImplementedError('当前武器职业没有此动作资源，请换用对应职业的武器。')from None
            raise
        header=pap_header(raw)
        if header['model_id']!=source or header['model_type']!=0:raise ValueError('动作文件骨架身份不一致')
        from animation.emote_timeline import pap_timeline,TimelineGraph
        outer=TimelineGraph(tmb,character_only=True);event,outer_skipped=character_timeline(outer,header['clips']);name=event['name'];duration=math.inf
        clips=[v for v in header['clips']if v['name']==name and not v['is_face']]
        if len(clips)!=1:raise NotImplementedError('此动作的片段或面部组合尚未接入')
        embedded=pap_timeline(raw,header,name,character_only=True)
        containers=[o for o in TagReader(raw[header['havok_offset']:header['footer_offset']]).read()if o['__type__']=='hkaAnimationContainer']
        if len(containers)!=1:raise ValueError('动作容器不唯一')
        index=clips[0]['binding_index'];container=containers[0]
        if not 0<=index<len(container['bindings']):raise ValueError('动作片段绑定越界')
        binding=container['bindings'][index]
        if index>=len(container['animations'])or binding['animation']is not container['animations'][index]:
            raise ValueError('动作片段动画引用不一致')
        if binding['blendHint']!=0:raise NotImplementedError('此动作的加性混合尚未接入')
        animation=binding['animation']
        # Standalone actor preview consumes skeletal tracks. Extracted world
        # motion and annotation-triggered scene events are retained, not run.
        decoder=SplineAnimation(animation)
        skeleton=lambda r:f'chara/human/c{r:04}/skeleton/base/b0001/skl_c{r:04}b0001.sklb'
        source_raw=self.pack.read(skeleton(source));target_raw=self.pack.read(skeleton(race))
        source_skel=read_skeleton(source_raw);target_skel=read_skeleton(target_raw)
        check_binding_name(binding['originalSkeletonName'],source,source_skel)
        tracks=binding['transformTrackToBoneIndices']
        if len(tracks)!=decoder.tracks or len(set(tracks))!=len(tracks)or any(not 0<=i<len(source_skel['bones'])for i in tracks):
            raise ValueError('动作骨骼轨道越界或重复')
        # Validate all blocks once on selection, before accepting playback.
        decoder.prepare_playback()
        # Keep the compact stream, not the temporary Havok object graph and
        # its expanded integer arrays alongside a second copy of the stream.
        binding={k:binding[k]for k in('blendHint','transformTrackToBoneIndices','originalSkeletonName')}
        mapping=None
        if source!=race and (race,source)not in((301,101),(1201,1101)):
            from animation.animation_mapping import MotionLines,BodyMappingPlan
            if not hasattr(self,'motion_lines'):
                self.motion_lines=MotionLines(self.pack.read('chara/xls/animation/MotionLineTable.mlt'))
            mapping=BodyMappingPlan(source_raw,target_raw,binding,self.motion_lines.flags(name))
        automatic=None;face_notice=None
        if any(e['tag']=='C010'for e in embedded.events):
            from animation.emote_faces import character_faces,FaceRules
            try:
                if not hasattr(self,'face_rules'):self.face_rules=FaceRules(self.pack)
                automatic=character_faces(self.character,embedded,name,outer.face_library,self.face_rules,path)
                if automatic and automatic.notices:face_notice='；'.join(automatic.notices)
            except (NotImplementedError,FileNotFoundError)as exc:face_notice=str(exc)
        pending=embedded.pending(name,resolved=automatic.event_ids if automatic else (),omit_visuals=True)
        omitted=tuple({'scope':scope,**e}for scope,graph in(('outer',outer),('embedded',embedded))for e in graph.omitted_visuals())
        from animation.emote_props import PropPlan, prop_cues
        from animation.emote_effects import effect_cues
        cues, prop_notices = prop_cues(embedded, name)
        effects, effect_events = effect_cues(outer, event, embedded, name)
        props = None
        if cues:
            from weapons.weapon_attachment import WeaponAttachments
            from weapons.weapons import Weapons
            if not hasattr(self, 'prop_weapons'):
                self.prop_weapons = Weapons(self.character)
            try:
                if self.prop_weapons.attachments is None:
                    self.prop_weapons.attachments = WeaponAttachments(self.pack, race)
                props = PropPlan(self.character, self.prop_weapons, cues, prop_notices, embedded, name)
            except (FileNotFoundError, NotImplementedError, ValueError) as exc:
                prop_notices = (*prop_notices, f'动作附属模型的挂点暂不可用：{exc}')
        result={'row':row,'decoder':decoder,'binding':binding,'source':source,'target':race,'source_raw':source_raw,
            'embedded':embedded,'face_library':outer.face_library,'pending_rules':pending,
            'automatic_faces':automatic,'face_notice':face_notice,
            'omitted_visuals':omitted,
            'props':props,'prop_notices':prop_notices,
            'action_effects':effects,'action_effect_events':effect_events,
            'standalone_preview':True,'outer_skipped':outer_skipped,
            'requires_weapon':needs_weapon,'weapon_motion':motion,
            'mapping':mapping,
            'weapon_plan_cache':OrderedDict(),
            'target_raw':target_raw,'bones':[b['name']for b in target_skel['bones']],
            'duration':min(duration,decoder.duration),'source_path':path,'source_sha256':hashlib.sha256(raw).hexdigest()}
        self.clips[identifier]=result
        self.trim_clip_budget()
        return result

    def trim_clip_budget(self):
        def size(v):return v['decoder'].playback_bytes()+(v['automatic_faces'].nbytes if v['automatic_faces']else 0)+sum(p.nbytes for p in v.get('weapon_plan_cache',{}).values())+(v['props'].nbytes if v.get('props') else 0)
        while len(self.clips)>1 and (len(self.clips)>4 or sum(size(v)for v in self.clips.values())>32*1024*1024):self.clips.popitem(last=False)

    def weapon_controls(self,clip,base):
        models=getattr(base,'weapon_models',())
        if not clip or not models or 'external' in clip:return None
        from animation.emote_weapon_controls import WeaponControls,commands
        from resources.benchmark_equipment import is_local_item
        if not commands(clip['embedded']):return None
        key=tuple((v['slot'],v['part'],v['model_set'],v['body_id'],is_local_item(v.get('item_id')))for v in models)
        plans=clip['weapon_plan_cache']
        if key not in plans:plans[key]=WeaponControls(self.pack,clip,models)
        plans.move_to_end(key)
        while len(plans)>2 or sum(v.nbytes for v in plans.values())>8*1024*1024:plans.popitem(last=False)
        self.trim_clip_budget()
        return plans[key]

    def expression(self,identifier):
        if identifier is None:return None
        if identifier not in self.expressions:
            row=self.by_id.get(identifier)
            if not row or not row['facial']:raise ValueError('面部表情编号不正确')
            from animation.facial_animation import load
            self.expressions[identifier]={**load(self.character,row['key']),'id':identifier,'name':row['name']}
            while len(self.expressions)>16:self.expressions.popitem(last=False)
        self.expressions.move_to_end(identifier);return self.expressions[identifier]

    def ending(self,identifier):
        row=self.by_id.get(identifier)
        if not row or not row['persistent']or not row['end_key']or not row['end_id']:
            raise NotImplementedError('此动作没有独立的原始结束段，可直接恢复站姿')
        return self.clip(identifier,key=row['end_key'])

    def apply(self,base,choice,expression=None,*,portrait=None,portrait_key=None,ornament_row=None,sample_only=False,settings=None):
        ending=bool(choice and choice.get('phase')=='end')
        clip=(self.ending(choice['id'])if ending else self.clip(choice['id'],ornament_row=ornament_row))if choice else None
        time=min(choice['time'],clip['duration'])if choice else 0.
        duration=clip['duration']if clip else 0.;loop_start=None;stage='end'if ending else'single';present_time=time
        if clip and clip['row']['persistent']and not ending:
            row=clip['row'];start=None
            if row['start_key']:
                try:start=self.clip(choice['id'],key=row['start_key'])
                except (NotImplementedError,FileNotFoundError):pass
            loop_start=start['duration']if start else 0.
            duration=loop_start+clip['duration'];present_time=min(choice['time'],duration)
            if start and choice['time']<loop_start:
                clip=start;time=choice['time'];stage='start'
            else:
                time=(choice['time']-loop_start)%clip['duration'];stage='loop'
        face=self.expression(expression);signature=(id(base),choice['id']if choice else None,time,expression,stage,clip['source_path']if clip else None,portrait_key)
        ext=clip.get('external') if clip else None
        opt=settings or {}
        signature+=(id(ext),tuple(sorted(opt.items())))
        if not sample_only and self.current is not None and self.current[0]==signature:return self.current[1],False
        automatic=clip.get('automatic_faces')if clip and opt.get('face',True) else None
        from animation.facial_animation import combine_layers, preview_layers
        layers = preview_layers(automatic, time, face['plan'] if face else None)
        retarget = {}
        face_locals = combine_layers(layers, retarget=self.face_retarget, component_output=retarget)
        ref=self.reference;names=ref['skeleton_names'].tolist();parents=ref['skeleton_parents'];count=self.body_count
        outfit=self.character.outfit;params=self.character.base.pose['preset']['parameters']
        old, old_inverse, old_relatives = self.base_pose(base, outfit.bind)
        if ext and (not ext.pap or not ext.body):
            world=ext.sample(time,old)
        elif clip:
            sample=clip['decoder'].sample(time);local=self.posed['skeleton_face_local'].copy();local[:count]=ref['skeleton_local'][:count]
            binding=clip['binding']
            if (clip['target'],clip['source'])==(301,101):
                local,_=local_shared_pose(clip['target_raw'],clip['source_raw'],binding,sample,local,names,target_race=301,source_race=101)
            elif (clip['target'],clip['source'])==(1201,1101):
                mapped_binding,_=identity_shared_binding(clip['target_raw'],clip['source_raw'],binding,target_race=1201,source_race=1101)
                local=normal_local_pose(local,clip['bones'],names,mapped_binding,sample)
            elif clip['source']!=clip['target']:
                local=clip['mapping'].apply(sample,local,names)
            else:
                local=normal_local_pose(local,clip['bones'],names,binding,sample)
            world,_=body_world(world_pose(local,parents),parents,names,self.character.base.pose['customization']['body'],params['race'])
        else:world=old.copy()
        if getattr(base,'r5_scaled',False) and clip:
            # Native/PAP and full VMD samples start from the unscaled reference.
            # POSE and face-only clips preserve the already scaled base.
            if not ext or (ext.body and (ext.pap or (ext.bones and not ext.pose))):
                from r5_layers import apply_world
                world=apply_world(world,outfit.names,base.r5_scale_ratio)
        camera_shift=None
        if opt.get('stationary',ext.enable.get('stationary',False) if ext else False):
            from r5_motion import adjust
            if ext and ext.xcp:
                anchor=outfit.names['n_hara']
                camera_shift=old[anchor,(0,2),3]-world[anchor,(0,2),3]
            adjust(world,old,outfit.names)
        if ext and ext.face and face is None and opt.get('face',True):
            face_locals=dict(face_locals)
            for i in range(count,len(names)):
                if (ext.pose and names[i] in ext.pose) or names[i].startswith('j_f_eye_') and i in ext.bone_map:
                    j=int(parents[i])
                    if j>=0:face_locals[i]=np.linalg.solve(world[j],world[i])
            for i,change in ext.face_deltas(time).items():
                j=int(parents[i])
                if j>=0:face_locals[i]=change@np.linalg.solve(old[j],old[i])
        # The shared jaw can belong to the body skeleton. Face propagation
        # starts after it, so apply its authored additive local first.
        if ext and automatic and getattr(automatic,'jaw',None) in face_locals:
            jaw=automatic.jaw
            world[jaw]=world[int(parents[jaw])]@face_locals[jaw]
        propagated,delta=False,None
        if native_face_propagation:
            plan=getattr(self,'face_propagation',None)
            if plan is None or plan.old is not old:
                self.face_propagation=plan=FacePropagationPlan(old,parents,count)
            propagated,delta=plan.evaluate(world,face_locals,retarget,old_relatives,old_inverse if portrait is None else None)
        if not propagated:
            reference_face_propagation(world,parents,count,old,old_relatives,face_locals,retarget)
        if portrait is not None:
            world, _ = portrait.world(world, portrait_key)
        camera=ext.camera(time) if ext and opt.get('camera',True) else None
        if camera is not None and camera_shift is not None:
            camera[0][(0,2),3]+=camera_shift
        if sample_only:return world,camera,duration
        if delta is None:delta=world@old_inverse
        meshes=[]
        controls=self.weapon_controls(clip,base);weapon_states={};control_details=[];part_masks={}
        if controls:
            from animation.emote_weapon_controls import TRANSITION_CLIPS
            from weapons.weapon_attachment import attach_local
            visibility = getattr(base, 'weapon_transition_visibility', {})
            transition = TRANSITION_CLIPS.get(clip['row']['key'])
            frame = time * 30.
            for model in base.weapon_models:
                state,deltas,active,ids=controls.sample(model,frame)
                entry=self.character.weapons.attachment_entry(model['item_id'],model['model_set'],model['slot_index'],state=state)
                matrix=world[outfit.names[entry['bone']]]@attach_local(entry)
                baseline=old[outfit.names[model['attachment']['bone']]]@attach_local(model['attachment'])
                key = (model['slot'],model['part'])
                if transition and key in visibility:
                    part_masks[key] = controls.visibility_mask(model, frame, transition, visibility[key])
                weapon_states[key]={'entry':entry,'matrix':matrix,'baseline':baseline,
                    'deltas':deltas,'active':active,'model':model}
                control_details.append({'slot':model['slot'],'part':model['part'],'state':state,'bone':entry['bone'],
                    'C174':ids,'C031':active.source if active else None})
        palettes = None
        # Weapon control commands can replace the source joints or omit a
        # mesh. Their existing branch still owns those dynamic inputs.
        if not controls and not any('part_indices' in mesh for mesh in base.meshes):
            bank = self.pose_palettes
            if bank is None or bank[0] is not base or bank[1] is not base.meshes:
                owners = [palette_owners(outfit,mesh,len(names),'动作装备骨骼未连接角色')
                          for mesh in base.meshes]
                bank = self.pose_palettes = (base,base.meshes,PosePalettes(base.meshes,owners))
            palettes = bank[2].evaluate(base.meshes,base.skinning,delta)
        for ordinal,mesh in enumerate(base.meshes):
            key = (mesh['slot'],mesh.get('weapon_part'))
            indices = mesh['indices']
            if 'part_indices' in mesh:
                indices = mesh['part_indices'].get(part_masks.get(key), indices)
                if not len(indices):
                    continue
            if palettes is not None:
                joints=palettes[ordinal]
            else:
                joints=mesh.get('joint_matrices')
                if joints is None:joints=base.skinning[np.asarray(mesh['palette'])]
                anchor=mesh.get('weapon_attachment_bone')
                weapon=weapon_states.get(key)
                if anchor and weapon:
                    if weapon['active']:
                        locals_=np.asarray([weapon['deltas'][name]for name in mesh['weapon_bone_names']])
                    else:locals_=mesh.get('weapon_local_matrices',np.repeat(np.eye(4)[None],len(mesh['palette']),axis=0))
                    joints=weapon['matrix']@locals_
                elif anchor:
                    joints=delta[outfit.names[anchor]]@joints
                else:
                    owners=palette_owners(outfit,mesh,len(names),'动作装备骨骼未连接角色')
                    joints=delta[owners]@joints
            joints.setflags(write=False);value={**mesh,'joint_matrices':joints}
            if indices is not mesh['indices']:value['indices'] = indices
            # GPU skins all meshes. CPU positions only serve transparent
            # sorting; opaque bind geometry and buffers remain immutable.
            if mesh.get('transparent'):
                value['posed_positions']=posed_positions(mesh['vertices'], joints)
            meshes.append(value)
        props = clip.get('props') if clip else None
        prop_key, prop_meshes, prop_packages, prop_details = props.sample(time, world) if props else (None, (), {}, ())
        previous = self.current[1] if self.current is not None and self.current[2] is base else None
        # The resource loader and residency both track scene identity. A prop
        # appearing/disappearing changes the material and geometry inventory.
        result = previous if previous is not None and getattr(previous,'emote_prop_key',None) == prop_key else copy.copy(base)
        result.emote_prop_key = prop_key
        if prop_meshes:
            meshes.extend(prop_meshes)
            result.packages.update(prop_packages)
        result.meshes=meshes;result.skinning=delta@base.skinning;result.skinning.setflags(write=False);result.emote_base_scene=base
        if getattr(base,'visor_bones',None):
            parents=outfit.parents;result.visor_bones={}
            if any(name not in outfit.names for name in base.visor_bones):
                head=next(m for m in base.meshes if m['slot']=='Head')
                parents=outfit.attachment(outfit.item_metadata(head['item_id'],'Head'))['parents']
            for name,matrix in base.visor_bones.items():
                ancestor=name
                while ancestor not in outfit.names:
                    ancestor=parents.get(ancestor)
                    if ancestor is None:raise ValueError('动作头饰骨骼未连接角色')
                result.visor_bones[name]=delta[outfit.names[ancestor]]@matrix
        result.effect_frame=None
        result.action_effects = clip.get('action_effects', ()) if clip else ()
        result.action_effect_frame = time*30
        result.action_attachment_overrides = {}
        mapping = clip.get('mapping') if result.action_effects else None
        if mapping is not None and mapping.reference_attachment_bone is not None:
            name = mapping.reference_attachment_bone
            index = outfit.names[name]
            # The sparse blend writes the source tail track into this
            # unskinned slot. Use the target helper's authored local for EID.
            result.action_attachment_overrides[name] = world[parents[index]] @ ref['skeleton_local'][index]
        result.simple_histories=getattr(previous,'simple_histories',{})
        result.weapon_effect_inputs=[]
        for v in getattr(base,'weapon_effect_inputs',()):
            weapon=weapon_states.get((v.slot,int(v.part)))
            if weapon:
                if weapon['active']:
                    from weapons.weapon_effects import posed_bones
                    active=weapon['active'];bones=posed_bones(active.skeleton,active.extra,weapon['deltas'])
                    bones=tuple((n,weapon['matrix']@m)for n,m in bones)
                else:
                    move=weapon['matrix']@np.linalg.inv(weapon['baseline']);bones=tuple((n,move@m)for n,m in v.bones)
                result.weapon_effect_inputs.append(replace(v,bones=bones,attachment_bone=weapon['entry']['bone']))
            else:result.weapon_effect_inputs.append(replace(v,bones=tuple((n,delta[outfit.names[v.attachment_bone]]@m)for n,m in v.bones))if v.attachment_bone else v)
        if controls:
            result.weapon_models=[{**v,'attachment':weapon_states[v['slot'],v['part']]['entry'],
                'local_pose':weapon_states[v['slot'],v['part']]['active'].source if weapon_states[v['slot'],v['part']]['active']else v['local_pose']}for v in base.weapon_models]
        result.emote={'id':choice['id'],'name':clip['row']['name'],'time':present_time,'duration':duration,
            'loop_start':loop_start,'stage':stage,'phase':'end'if ending else'play',
            'end_available':bool(clip['row']['persistent']and clip['row']['end_key']and clip['row']['end_id']),
            'end_emote_id':clip['row']['end_id']if ending else None,
            'pending_rules':tuple(sorted(set(clip['pending_rules']))),
            'omitted_visuals':tuple(sorted({e['tag']for e in clip['omitted_visuals']
                if (e['scope'],e['id']) not in clip.get('action_effect_events',()) and
                (e['scope']!='embedded' or not ((controls and e['id']in controls.resolved_ids) or (props and e['id']in props.resolved_ids)))})),
            'props':prop_details,'prop_notices':tuple(props.notices) if props else clip.get('prop_notices',()),
            'action_effect_count':len(result.action_effects),
            'standalone_preview':clip.get('standalone_preview',False),
            'requires_weapon':clip.get('requires_weapon',False),
            'weapon_controls':control_details,'weapon_control_notices':controls.notices if controls else[],
            'automatic_faces':{'enabled':bool(automatic and (face is None or any(
                cue['plan'].metadata.get('face_channel') in ('lips', 'blink') for cue in automatic.cues))),
                'manual_override':bool(automatic and face),'events':len(automatic.cues)if automatic else 0,
                'notice':clip.get('face_notice'),'clock':'authored-seconds; deterministic seek'},
            'source_path':clip['source_path'],'scope':'single-body-animation; authored facial cues; optional manual facial overlay'}if clip else None
        result.r5_camera=camera
        if ext:
            result.emote['stationary']=ext.enable.get('stationary',False)
            result.emote['origin']=ext.r['format']
            if ext.camera_notice:result.emote['camera_notice']=ext.camera_notice
            if clip.get('rig_notice'):result.emote['rig_notice']=clip['rig_notice']
            if ext.rejected:
                result.emote['leg_notice']=f'已保留 {len(ext.rejected)} 处原始腿部旋转，防止膝盖反弯'
            result.emote['automatic_faces']['enabled']=bool(automatic or (ext.morphs and ext.face and not face))
            if automatic and getattr(automatic,'plan',None) is not None:
                meta=automatic.plan.metadata
                result.emote['pap_lips']={k:meta[k] for k in ('clip','variant','frames','tracks')}
        result.expression={k:v for k,v in face.items()if k not in ('locals','plan')}if face else None
        if self.face_retarget_notice:
            if result.emote and automatic and face is None:
                details = result.emote['automatic_faces']
                details['notice'] = '\n'.join(filter(None, (details['notice'], self.face_retarget_notice)))
            if result.expression:
                result.expression['retarget_notice'] = self.face_retarget_notice
        result.portrait_pose = portrait is not None
        result.portrait_notice = portrait.notice if portrait is not None else None
        self.current=(signature,result,base);return result,True
