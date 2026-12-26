"""Read local body PAPs. The game resource loader keeps its own format checks."""
import math
import mmap
import re
import numpy as np
import r5_store as store
from r5_categories import motion_path,motion_target
from default_stance_probe import pap_header as parse_header
from havok_probe import TagReader
from spline_animation import SplineAnimation

# Only an explicit player body target can drive the actor.
_COMMON = re.compile(r'chara/human/c[0-9]{4}/animation/a[0-9]{4}/bt_common/([a-z0-9_/]+)\.pap')

def body_path(path):
    return motion_path(path)

def pap_header(data):
    try:
        return parse_header(data)
    except ValueError as exc:
        raise ValueError('无法识别 PAP 片段，文件可能不完整或版本不兼容。') from exc

def header_only(path):
    # A pack may contain hundreds of files. Map only while checking the
    # header and its clip table, never read an entire dance on the GUI thread.
    if not 26<=path.stat().st_size<=store.LIMIT:
        raise ValueError('PAP 文件不完整或超出大小限制。')
    with path.open('rb') as f:
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
            return pap_header(data)

def body_header(header):
    return header['model_type']==0 and any(not v['is_face'] for v in header['clips'])

def probe(path):
    """Same header-only check for installed folders and copied MOD archives."""
    try:header=header_only(path)
    except (ValueError,IndexError,KeyError,TypeError,NotImplementedError):return 'invalid'
    if body_header(header):return 'body'
    return 'face' if not header['model_type'] else 'other'

def select_pap(player, row, race):
    if 'motion' in row['media']:
        key, name = row['media']['motion']
        return name, store.blob(row['id'], key, row=row)
    files = store.resources(row)[0]
    paths = [s for s,k in files.items() if motion_target(row,s,k)]
    if not paths:
        raise ValueError('当前款式没有身体动作。请检查包内选项，口型和表情不能单独作为身体动作播放。')
    manual = row.get('pap')
    # For a shared emote, use the game's own per-race resource route when
    # the package supplies it. Do not assume every race falls back to c0101.
    paths.sort(key=lambda s:(s!=manual, f'/c{race:04}/' not in s, 'loop' not in s,
                             '/c0101/' not in s, 'bt_common' not in s, s))
    seen = set()
    first_error = None
    for name in paths:
        order = [name]
        match = _COMMON.fullmatch(name)
        if name!=manual and match and f'/c{race:04}/' not in name and files[name] not in seen:
            from animation.emote_preview import pap_route
            try:
                _, route = pap_route(player.pack, race, match[1])
                if route in files and motion_target(row,route,files[route]):
                    order.insert(0,route)
            except (KeyError, OSError, ValueError, NotImplementedError):
                pass
        for choice in order:
            key = files[choice]
            if key in seen:
                continue
            if len(seen)>=512:
                raise ValueError('未找到可用的身体动作，请在「动作设置」中指定 PAP 片段。')
            seen.add(key)
            try:
                path = store.blob(row['id'],key,row=row)
                if body_header(header_only(path)):
                    return choice, path
            except (ValueError, OSError) as exc:
                if choice==manual:
                    raise
                if first_error is None:
                    first_error=exc
    if first_error is not None:
        raise ValueError('无法读取身体动作文件。'+str(first_error)) from first_error
    raise ValueError('PAP 中没有可用的人形身体片段，可能仅包含表情或口型。')

class MotionTagReader(TagReader):
    """Uncompressed hkQsTransform track arrays stay in their source buffer."""
    def value(self,member):
        if member==('transforms',22,0,None):
            count=self.integer()
            size=count*48
            if count<1 or size>min(128*1024**2,len(self.data)-self.position):
                raise ValueError('PAP 逐帧变换数据越界或不完整。')
            result=np.frombuffer(self.data,dtype='<f4',offset=self.position,count=count*12)
            self.position+=size
            return result.reshape(count,12)
        return super().value(member)

class FrameAnimation:
    """Frame-major translation, XYZW quaternion and scale, each padded to 4 floats."""
    def __init__(self,anim):
        if (anim.get('__type__')!='hkaInterleavedUncompressedAnimation' or anim.get('type')!=1
                or anim.get('numberOfFloatTracks')!=0 or anim.get('floats') or anim.get('extractedMotion')):
            raise NotImplementedError('此逐帧 PAP 的轨道类型暂未支持。')
        self.duration=float(anim['duration'])
        self.tracks=anim['numberOfTransformTracks']
        values=anim.get('transforms')
        if (not math.isfinite(self.duration) or not 0<self.duration<=3600
                or type(self.tracks) is not int or not 1<=self.tracks<=512
                or not isinstance(values,np.ndarray) or values.ndim!=2 or values.shape[1]!=12
                or len(values)%self.tracks or not 2<=len(values)//self.tracks<=216000):
            raise ValueError('PAP 帧数、时长或骨骼轨道数不正确。')
        self.frames=len(values)//self.tracks
        # The stored duration is float32. Recover an exact 30 Hz interval
        # only when it round-trips to that same source value.
        exact=(self.frames-1)/30.
        if float(np.float32(exact))==self.duration:
            self.duration=exact
        for start in range(0,len(values),32768):
            part=values[start:start+32768]
            q=part[:,4:8]
            lengths=np.einsum('ij,ij->i',q,q)
            if (not np.isfinite(part).all() or np.any(lengths<.5) or np.any(lengths>1.5)
                    or np.any(np.abs(part[:,8:11])<1e-6) or np.any(np.abs(part[:,8:11])>100)
                    or np.any(np.abs(part[:,:3])>10000)):
                raise ValueError('PAP 含无效的位置、旋转或缩放。')
        self.data=values.reshape(self.frames,self.tracks,12)
        self.data.setflags(write=False)

    def playback_bytes(self):
        return self.data.nbytes

    def sample(self,time):
        if type(time) not in (int,float) or not math.isfinite(time) or not 0<=time<=self.duration:
            raise ValueError('动作采样时间越界')
        frame=float(time)/self.duration*(self.frames-1)
        nearest=round(frame)
        if abs(frame-nearest)<1e-8:
            data=self.data[nearest]
            q=data[:,4:8].astype(np.float64)
            q/=np.linalg.norm(q,axis=1)[:,None]
            return dict(translation=data[:,:3].copy(),rotation=q,scale=data[:,8:11].copy())
        i=min(int(frame),self.frames-2)
        t=frame-i
        a,b=self.data[i],self.data[i+1]
        # Interpolate on the short arc, including across q/-q sign flips.
        q0,q1=a[:,4:8],b[:,4:8]
        dot=np.einsum('ij,ij->i',q0,q1)
        q=q0*(1-t)+q1*np.where(dot<0,-t,t)[:,None]
        q/=np.linalg.norm(q,axis=1)[:,None]
        scale=a[:,8:11]*(1-t)+b[:,8:11]*t
        if np.any(np.abs(scale)<1e-6):
            raise ValueError('PAP 帧间缩放无效。')
        return dict(translation=a[:,:3]*(1-t)+b[:,:3]*t,rotation=q,scale=scale)

class PredictiveBody:
    """Quantized body curves with XYZ rotation lanes on the unit L1 ball."""
    def __init__(self,a,tracks):
        from r5_lips import _decode_blocks,_parts
        def require(ok):
            if not ok:raise ValueError('预测压缩 PAP 的骨骼、量化数据或轨道布局不符合已验证格式。')
        n=self.tracks=a['numberOfTransformTracks'];bones=a['numBones']
        self.frames=a['numFrames'];self.duration=float(a['duration'])
        require(a['type']==5 and 0<n==len(tracks)<=bones<=512 and not a['numberOfFloatTracks']
                and not a['numFloatSlots'] and not a['extractedMotion'] and 2<=self.frames<=108001
                and 0<self.duration<=3600 and math.isfinite(self.duration))
        exact=(self.frames-1)/30.
        if float(np.float32(exact))==self.duration:self.duration=exact
        ints=_parts(a,'int',9);floats=_parts(a,'float',3)
        require(all(0<=v<65536 for v in a['intData']) and not any(ints[i] for i in (1,5,6,7)))
        require(len(ints[2])==(bones+15)//16 and len(ints[3])==(9*n+15)//16)
        require(tracks==[j for j in range(bones) if ints[2][j//16]&(1<<(j%16))])
        require(ints[4]==[i*12+j for i in tracks for j in (0,1,2,4,5,6,8,9,10)])
        require(all(bool(ints[3][i//16]&(1<<(i%16)))==(3<=i%9<6) for i in range(9*n)))
        require(ints[8][:-8]==tracks and not floats[0] and len(floats[1])==6*n and len(floats[2])==6*n+4)
        self.step=np.asarray(floats[1],dtype='<f4').reshape(n,6)
        self.zero=np.asarray(floats[2][:-4],dtype='<f4').reshape(n,6)
        require(np.isfinite(self.step).all() and np.isfinite(self.zero).all() and np.all(self.step>=0))
        require(len(ints[0])%2==0)
        ends=[lo+(hi<<16) for lo,hi in zip(ints[0][::2],ints[0][1::2])]
        try:
            self.data=_decode_blocks(a['compressedData'],ends,9*n,self.frames,signed14=True).reshape(self.frames,n,9)
        except ValueError as exc:
            raise ValueError('PAP 身体压缩数据块未通过长度或连续性检查。') from exc
        for start in range(0,self.frames,256):
            q=self.data[start:start+256]
            require(np.max(np.abs(q[:,:,3:6]).sum(axis=2))<=8192)
            scalar=self.zero+self.step*np.concatenate([q[:,:,:3],q[:,:,6:]],axis=2)
            require(np.isfinite(scalar).all() and np.max(np.abs(scalar[:,:,:3]))<10000
                    and np.min(scalar[:,:,3:])>1.e-6 and np.max(scalar[:,:,3:])<100)
    def playback_bytes(self):
        return self.data.nbytes+self.step.nbytes+self.zero.nbytes
    def frame(self,i):
        q=self.data[i];v=np.empty((self.tracks,10),float)
        v[:,:3]=self.zero[:,:3]+self.step[:,:3]*q[:,:3]
        v[:,7:]=self.zero[:,3:]+self.step[:,3:]*q[:,6:]
        v[:,3:6]=q[:,3:6]
        v[:,6]=8191.-np.abs(v[:,3:6]).sum(axis=1)
        v[:,3:7]/=np.linalg.norm(v[:,3:7],axis=1)[:,None]
        return v
    def sample(self,time):
        if not math.isfinite(time) or not 0<=time<=self.duration:raise ValueError('PAP 采样时间越界。')
        f=time/self.duration*(self.frames-1);i=int(f)
        if abs(f-round(f))<1.e-7:v=self.frame(round(f))
        else:
            v=self.frame(i);b=self.frame(i+1)
            flip=(v[:,3:7]*b[:,3:7]).sum(axis=1)<0
            b[flip,3:7]*=-1.
            v+=(b-v)*(f-i)
            v[:,3:7]/=np.linalg.norm(v[:,3:7],axis=1)[:,None]
        return dict(translation=v[:,:3],rotation=v[:,3:7],scale=v[:,7:])

class NativeTracks:
    """Select only verified original body slots, never map extras onto unrelated joints."""
    def __init__(self,source,columns):
        self.source=source
        self.columns=np.asarray(columns,dtype=np.intp)
        self.tracks=len(columns);self.duration=source.duration
        self.skipped=source.tracks-self.tracks
        if hasattr(source,'frames'):self.frames=source.frames
    def playback_bytes(self):return self.source.playback_bytes()+self.columns.nbytes
    def sample(self,time):
        raw=self.source.sample(time)
        return {k:raw[k][self.columns] for k in ('translation','rotation','scale')}

def body_tracks(binding,decoder,header,source,skel,pack=None):
    indices=binding['transformTrackToBoneIndices']
    bones=skel['bones']
    if not indices and decoder.tracks<=len(bones):indices=list(range(decoder.tracks))
    if (len(indices)!=decoder.tracks or len(set(indices))!=len(indices) or
            not indices or min(indices)<0):
        raise ValueError('PAP 骨骼索引重复、缺失或顺序无效。')
    if max(indices)<len(bones):
        if (source==1201 and binding['originalSkeletonName']=='c1101_0:mdl:n_root'
                and header['model_id']==1201 and pack is not None):
            # Accept the shared binding only after the installed game has
            # supplied its complete skeleton mapper with identity transforms.
            from static_shared_idle import identity_shared_binding
            src=pack.read('chara/human/c1101/skeleton/base/b0001/skl_c1101b0001.sklb')
            dst=pack.read('chara/human/c1201/skeleton/base/b0001/skl_c1201b0001.sklb')
            mapped,_=identity_shared_binding(dst,src,binding,target_race=1201,source_race=1101)
            return decoder,mapped['transformTrackToBoneIndices']
        validate_binding(binding,decoder,header,source,skel)
        return decoder,indices
    # The checked 154/167-slot layouts insert joints before the game's
    # final no-animation node. Tail slots 100..104 are absent on some races.
    anchors={0:'n_root',1:'n_hara',3:'j_kosi',4:'j_sebo_a',5:'j_asi_a_l',6:'j_asi_a_r',
             46:'j_kao',47:'j_ude_a_l',48:'j_ude_a_r',99:'j_oya_b_r'}
    size=len(bones)-1
    if (size not in (100,105) or bones[-1]['name']!='n_hara_noanim_trans'
            or header['model_type'] or header['model_id']!=source or source not in range(101,1802,100)
            or max(indices) not in (153,166) or indices!=sorted(indices)
            or len(indices)<max(indices)-8 or not {1,3,4,5,6,46,47,48}.issubset(indices)
            or any(bones[k]['name']!=name for k,name in anchors.items())
            or (size==105 and [b['name'] for b in bones[100:105]]!=['n_sippo_'+c for c in 'abcde'])
            or binding['originalSkeletonName'] not in ('skeleton','n_root',f'c{source:04}')):
        raise ValueError('PAP 使用了未核对的附加骨架。请在「动作设置」中选择兼容的种族或普通骨架版本。')
    columns=[i for i,j in enumerate(indices) if j<size]
    return NativeTracks(decoder,columns),[indices[i] for i in columns]

def decoder_for(animation,tracks=()):
    if animation.get('__type__')=='hkaPredictiveCompressedAnimation':
        return PredictiveBody(animation,tracks)
    if animation.get('__type__')=='hkaInterleavedUncompressedAnimation':
        return FrameAnimation(animation)
    return SplineAnimation(animation)

def validate_binding(binding,decoder,header,source,skel):
    from animation.emote_preview import check_binding_name
    name=binding['originalSkeletonName']
    if name not in ('skeleton',f'c{source:04}') or not isinstance(decoder,(FrameAnimation,PredictiveBody)):
        return check_binding_name(name,source,skel)
    # Some exporters use the generic "skeleton" label. Only accept it for
    # explicitly indexed human bodies matching the source rig and core joints.
    bones=skel['bones']
    indices=binding['transformTrackToBoneIndices']
    needed={'n_hara','j_kosi','j_sebo_a','j_asi_a_l','j_asi_a_r','j_ude_a_l','j_ude_a_r'}
    if (header['model_type'] or source not in range(101,1802,100) or header['model_id']!=source
            or bones[0]['name']!='n_root' or len(indices)!=decoder.tracks
            or not needed.issubset({bones[i]['name'] for i in indices})):
        raise ValueError('PAP 没有提供与角色匹配的身体骨骼绑定。')
