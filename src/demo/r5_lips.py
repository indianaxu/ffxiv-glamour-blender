"""PAP lip tracks with explicit actor, face, timeline and predictive block checks."""
from pathlib import Path
from functools import lru_cache
import hashlib
import json
import math
import re
import struct
import numpy as np
from havok_probe import TagReader,read_skeleton
from r5_pap import pap_header
import r5_store as store

class FaceReader(TagReader):
    """Only opt into the extra fields used by this tagged animation layout."""
    def value(self,member):
        if member==('compressedData',17,0,None):
            count=self.integer()
            if count<=0 or count>10_000_000:
                raise ValueError('口型压缩流长度无效')
            return self.take(count)
        if member in (('intArrayOffsets',34,9,None),('floatArrayOffsets',34,3,None)):
            return self.array((member[0],2,0,None),member[2])
        return super().value(member)

def _require(ok,reason='口型文件结构与已验证的版本不符'):
    if not ok:raise ValueError(reason)

def _parts(anim,kind,count):
    buf=anim[kind+'Data'];cuts=anim[kind+'ArrayOffsets']
    _require(len(cuts)==count and cuts[0]==0 and cuts==sorted(cuts) and cuts[-1]<=len(buf))
    return [buf[a:b] for a,b in zip(cuts,cuts[1:]+[len(buf)])]

def _decode_blocks(raw,ends,size,frames,*,signed14=False):
    """Decode signed pairs per channel. Each span shares its last frame with the next."""
    @lru_cache(maxsize=2048)
    def unpack(word,pairs):
        data=int.from_bytes(word,'big')
        values=[]
        bits=0
        for _ in range(pairs):
            width=data&15
            data>>=4
            bits+=4+width*2
            if not width:
                values.extend((0,0))
                continue
            mask=(1<<width)-1
            sign=1<<(width-1)
            v=((data&mask)^sign)-sign
            data>>=width
            w=((data&mask)^sign)-sign
            data>>=width
            values.extend((v,w))
        _require(data==0 and max(1,(bits+7)//8)==len(word),'口型通道长度或填充异常')
        return values

    _require(2<=frames<=108001 and 1<=size<=2048 and frames*size<=8_000_000)
    # Certain body exporters add a terminal one-sample span. Decode it
    # and verify its shared boundary, without extending the timeline.
    standard=(frames-1+14)//15
    one_tail=signed14 and (frames-1)%15==0 and len(ends)==standard+1
    _require((len(ends)==standard or one_tail) and ends[-1]==len(raw))
    out=np.empty((frames,size),dtype='<i2')
    cursor=0
    try:
        for block,end in enumerate(ends):
            start=block*15
            samples=min(16,frames-start)
            pairs1=(min(8,samples)+1)//2
            pairs2=max(0,(samples-8+1)//2)
            _require(cursor<end<=len(raw),'口型数据块偏移无效')
            rows=[]
            for first in range(0,size,16):
                _require(cursor+16<=end)
                codes=raw[cursor:cursor+16]
                cursor+=16
                for j,code in enumerate(codes):
                    split=cursor+(code>>4)+1
                    stop=split+(code&15)+1
                    _require(stop<=end)
                    if first+j>=size:
                        _require(code==0 and raw[cursor:stop]==b'\0\0')
                    else:
                        rows.append(unpack(raw[cursor:split],pairs1)+unpack(raw[split:stop],pairs2))
                    cursor=stop
            _require(cursor==end,'口型数据块有未识别的尾部')
            # The residuals are third differences, with a fresh predictor
            # at the beginning of each span. Accumulate before narrowing.
            q=np.asarray(rows,dtype=np.int64)[:,:samples].T.copy()
            for _ in range(3):np.cumsum(q,axis=0,out=q)
            if signed14:
                # Body streams wrap the third-order predictor in 14 signed
                # bits. The original facial format does not use this mode.
                q=((q+8192)&16383)-8192
            _require(q.min()>=-32768 and q.max()<=32767,'口型位置超出量化范围')
            if block:
                _require(np.array_equal(out[start],q[0]),'相邻口型数据块的重叠帧不一致')
            out[start:start+samples]=q
    finally:
        unpack.cache_clear()
    out.setflags(write=False)
    return out

class LipDecoder:
    """Additive human facial tracks. Retain the original quantized channels."""
    def __init__(self,anim,tracks,bone_count):
        _require(anim.get('__type__')=='hkaPredictiveCompressedAnimation' and anim.get('type')==5
                 and not anim['numberOfFloatTracks'] and not anim['numFloatSlots'] and not anim['extractedMotion']
                 and 0<bone_count==anim['numBones']<=512,'不支持此口型的压缩类型或骨架')
        self.frames=anim['numFrames']
        _require(type(self.frames) is int and 2<=self.frames<=108001)
        self.duration=(self.frames-1)/30.
        _require(float(np.float32(self.duration))==anim['duration'],'口型帧率与原动作不符')
        self.tracks=len(tracks)
        _require(0<self.tracks==anim['numberOfTransformTracks']<=bone_count)
        ints=_parts(anim,'int',9)
        floats=_parts(anim,'float',3)
        _require(all(0<=v<65536 for v in anim['intData']))
        _require(not ints[1] and not ints[5] and not ints[7])
        available=[j for j in range(bone_count) if ints[2][j//16]&(1<<(j%16))]
        _require(available==tracks,'口型骨骼顺序与绑定表不一致')
        self.indices=np.array(tracks,dtype=np.intp)
        dynamic,fixed=ints[4],ints[6]
        total=len(dynamic)
        _require(total==len(floats[1]) and total+4==len(floats[2]) and len(fixed)==len(floats[0]))
        _require(len(ints[2])==(bone_count+15)//16 and len(ints[3])==(total+15)//16)
        _require(all((ints[3][j//16]&(1<<(j%16)))==0 for j in range(total)),'口型使用了未支持的通道编码')
        used=dynamic+fixed
        _require(len(set(used))==len(used) and set(v//12 for v in used).issubset(tracks)
                 and all(v%12 in (0,1,2,4,5,6,8,9,10) for v in used))
        rotations=sorted({j//12 for j in used if 4<=j%12<=6})
        # The last 8 integer and 4 float lanes are unused storage padding.
        _require(len(ints[8])==len(rotations)+8 and ints[8][:-8]==rotations,'口型旋转通道表不一致')
        self.dynamic=np.array(dynamic,dtype=np.intp)
        self.scale=np.asarray(floats[1],dtype='<f4')
        self.origin=np.asarray(floats[2][:total],dtype='<f4')
        _require(np.isfinite(self.scale).all() and np.all(self.scale>0) and np.isfinite(self.origin).all())
        self.template=np.zeros((bone_count,12),dtype='<f4')
        self.template[:,8:11]=1.
        self.template.reshape(-1)[fixed]=floats[0]
        _require(np.isfinite(self.template).all())
        _require(len(ints[0])%2==0)
        ends=[lo+(hi<<16) for lo,hi in zip(ints[0][0::2],ints[0][1::2])]
        self.values=_decode_blocks(anim['compressedData'],ends,total,self.frames)
        # Check the full interval before making a single sample visible.
        mins=self.template.copy();maxs=self.template.copy()
        mins.reshape(-1)[dynamic]=self.origin+self.scale*self.values.min(axis=0)
        maxs.reshape(-1)[dynamic]=self.origin+self.scale*self.values.max(axis=0)
        limit=np.maximum(np.abs(mins),np.abs(maxs))
        _require(np.isfinite(limit).all() and np.all(limit[:,:3]<1) and np.all(mins[:,8:11]>.001)
                 and np.all(maxs[:,8:11]<10) and np.all(np.sum(limit[:,4:7]**2,axis=1)<1),
                 '口型超出已验证的面部变换范围')
        self.nbytes=sum(x.nbytes for x in (self.values,self.template,self.dynamic,self.scale,self.origin,self.indices))

    def frame(self,index):
        data=self.template.copy()
        data.reshape(-1)[self.dynamic]=self.origin+self.scale*self.values[index]
        result=data[self.indices].astype(float)
        vector=result[:,4:7]
        result[:,7]=np.sqrt(1.-np.sum(vector*vector,axis=1))
        return result

    def sample(self,seconds):
        _require(math.isfinite(seconds) and 0<=seconds<=self.duration,'口型采样时间越界')
        f=seconds*30.;nearest=round(f)
        if abs(f-nearest)<1e-7:
            v=self.frame(nearest)
        else:
            i=int(f);part=f-i
            v=self.frame(i);next_frame=self.frame(i+1)
            flip=np.sum(v[:,4:8]*next_frame[:,4:8],axis=1)<0.
            next_frame[flip,4:8]*=-1.
            v+=(next_frame-v)*part
            v[:,4:8]/=np.linalg.norm(v[:,4:8],axis=1)[:,None]
        return dict(translation=v[:,:3],rotation=v[:,4:8],scale=v[:,8:11])

def cue(raw,header,clip):
    """Admit one explicit, full-duration lip cue on the selected body actor."""
    from animation.emote_timeline import pap_timeline
    if raw.find(b'cfxl_',header['footer_offset'])<0:return None
    graph=pap_timeline(raw,header,clip)
    selected=[e for e in graph.events if e['tag']=='C010' and e['name'].startswith('cfxl_')]
    if not selected:return None
    actor=[e for e in graph.events if e['tag']=='C009' and e['name']==clip]
    _require(len(actor)==len(selected)==1 and graph.face_library and
             re.fullmatch('[a-z0-9_]{1,96}',graph.face_library),'需要多段或外部口型时间线')
    ev=selected[0]
    _require(actor[0]['actor_id']==ev['actor_id'] and not graph.root['start_frame'] and
             all(not x[v] for x in (actor[0],ev) for v in ('actor_start','track_start','start_frame','track_lua')) and
             ev['flags']==0 and ev['sample_start']==0 and ev['duration_frames']==ev['sample_end']>0,
             '此口型需要其他时间控制')
    return dict(name=ev['name'],library=graph.face_library,frames=ev['duration_frames']+1,id=ev['id'])

def _face_timeline(raw,header,selected):
    from animation.emote_timeline import TimelineGraph
    offset=header['footer_offset']
    # Mod exporters align each TMLB relative to its section, not the file.
    seen=False
    for clip in header['clips']:
        _require(offset+12<=len(raw) and raw[offset:offset+4]==b'TMLB')
        size=struct.unpack_from('<I',raw,offset+4)[0]
        _require(12<=size<=4*1024*1024 and offset+size<=len(raw))
        if clip['name']==selected['name']:
            # Some face exports keep detached expression tracks. Only the
            # actor's linked C009 contributes to the lip curve. Reject any
            # competing lip/body cue even among the detached tracks.
            graph=TimelineGraph(raw[offset:offset+size],retain_unlinked_animations=True)
            for node_id in graph.unused_animation_nodes:
                node=graph.nodes[node_id]
                _require(node['tag']=='TMTR' or (node['tag']=='C010' and node['name'].startswith('cfxf_')))
            _require(not seen and len(graph.events)==1 and not graph.root['start_frame']
                     and graph.root['length_frames']==selected['frames']-1 and not graph.face_library)
            ev=graph.events[0]
            _require(ev['tag']=='C009' and ev['name']==clip['name'] and not ev['start_frame']
                     and not ev['actor_start'] and not ev['track_start'] and not ev['track_lua']
                     and not ev.get('track_conditions')
                     and ev['duration_frames']==selected['frames']-1)
            seen=True
        offset+=size
        padding=min((-size)%4,len(raw)-offset)
        _require(not any(raw[offset:offset+padding]))
        offset+=padding
    _require(seen and offset==len(raw),'口型时间线与动作片段不符')

def read_track(raw,rig,variant,selected,bone_count):
    header=pap_header(raw)
    _require(not header['model_type'] and header['model_id']==int(rig[1:]),'口型模型和角色不匹配')
    clips=[c for c in header['clips'] if c['name']==selected['name'] and c['is_face'] and c['type']==19]
    _require(len(clips)==1,'未找到身体时间线指定的口型')
    _face_timeline(raw,header,selected)
    tables=FaceReader(raw[header['havok_offset']:header['footer_offset']]).read(animation=True)
    boxes=[o for o in tables if o['__type__']=='hkaAnimationContainer']
    _require(len(boxes)==1)
    box=boxes[0]
    i=clips[0]['binding_index']
    _require(i<len(box['bindings']) and i<len(box['animations']))
    binding=box['bindings'][i]
    _require(binding['animation'] is box['animations'][i] and binding['blendHint']==1 and
             not binding['partitionIndices'] and not binding['floatTrackToFloatSlotIndices'])
    _require(binding['originalSkeletonName'] in ('skeleton',rig+variant+'_0:mdl:j_kao','j_kao'))
    decoder=LipDecoder(binding['animation'],binding['transformTrackToBoneIndices'],bone_count)
    _require(decoder.frames==selected['frames'],'口型帧数和身体时间线不匹配')
    return decoder

class AuthoredLips:
    """A single source cue with the same clock as its PAP. No sound-derived keys."""
    def __init__(self,plan,event_id,jaw):
        self.plan=plan;self.nbytes=plan.nbytes;self.jaw=jaw
        self.cues=({'plan':plan,'id':event_id},)
        self.event_ids=frozenset([event_id])
        self.notices=()
    def layers(self,seconds):
        if not 0<=seconds<=self.plan.duration+1.e-6:return ()
        return ((self.plan,1.,min(seconds,self.plan.duration)),)

def prepare_lips(player,row,selected,duration):
    from animation.facial_animation import FacialPlan,FacialCurvePlan,sample_payload
    from facial_parameters import name_hash
    pose=player.character.base.pose
    records=[r for r in pose['skeletons'] if r.get('est_table')=='faceskeletontemplate']
    _require(len(records)==1,'缺少唯一的面部骨架')
    face=records[0]
    match=re.fullmatch(r'chara/human/(c[0-9]{4})/skeleton/face/(f[0-9]{4})/skl_\1\2\.sklb',face['path'])
    _require(match,'无法识别角色所用脸型')
    rig,variant=match.groups()
    path=f"chara/human/{rig}/animation/{variant}/nonresident/{selected['library']}.pap"
    key=store.resources(row)[0].get(path)
    _require(key and not key.startswith('>'),f'包内没有当前脸型 {rig}/{variant} 的原始口型')
    f=store.blob(row['id'],key,row=row)
    _require(f.stat().st_size<=32*1024*1024,'口型文件过大')
    binary=player.pack.read(face['path'])
    _require(hashlib.sha256(binary).hexdigest()==face['sha256'],'角色面部骨架已改变')
    bones=read_skeleton(binary)['bones']
    decoder=read_track(f.read_bytes(),rig,variant,selected,len(bones))
    _require(abs(decoder.duration-duration)<.0001,'口型和身体时长不一致')
    assembly=json.loads(Path(pose['source_assembly']['path']).read_bytes())
    groups=[v['bones'] for v in assembly['source_skeleton_map']['partials'] if v['path']==face['path']]
    _require(len(groups)==1 and len(groups[0])==len(bones),'无法定位角色面部骨骼映射')
    affected={v['bone_hash'] for v in pose['customization']['skeletal_face']['selection']['jobs']}
    names=player.reference['skeleton_names']
    targets=[];jaw=None
    for index in decoder.indices.tolist():
        identity=groups[0][index]
        name=bones[index]['name'];target=identity['merged_bone_index']
        _require(identity['bone_name']==name and identity['source_bone_index']==index and
                 identity['source_sha256']==face['sha256'] and 0<=target<len(names) and names[target]==name,
                 '口型骨骼和当前角色的映射不一致')
        _require(name_hash(name) not in affected,'口型骨骼与当前捏脸参数冲突')
        if name=='j_ago' and target<player.body_count:
            _require(names[int(player.reference['skeleton_parents'][target])]=='j_kao')
            jaw=target
        else:
            _require(name.startswith('j_f_') and target>=player.body_count,'口型附带了未核对的身体骨骼')
        targets.append((index,target))
    _require(len(set(t for _,t in targets))==len(targets))
    base=np.asarray([[v['translation']+[0.],v['rotation'],v['scale']+[1.]] for v in bones],dtype=float)
    info=dict(clip=selected['name'],face_path=face['path'],path=path,face_channel='lips',
              frames=decoder.frames,duration_seconds=decoder.duration,tracks=decoder.tracks,
              channel=19,blend_hint=1,origin='PAP',variant=rig+'/'+variant)
    class DecodedCurve(FacialCurvePlan):
        __slots__=()
        def __init__(self):
            FacialPlan.__init__(self,info,base,sample_payload(decoder.sample(0.)),decoder.indices,targets,False)
            self.decoder=decoder;self.duration=decoder.duration;self.nbytes+=decoder.nbytes
    return AuthoredLips(DecodedCurve(),selected['id'],jaw)
