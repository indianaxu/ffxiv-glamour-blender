"""Composition of body meshes, material-only layers, and numeric scale overrides.

The ordinary body selection remains a valid state. Entries are references to
the shared library; changing a look never edits the source packages.
"""
import hashlib
import math
import struct
from copy import deepcopy

def is_layer(row):
    return any(t in ('material','scale') for t in row.get('facets',()))

def tabs(row):
    return ['addon' if t=='body' and is_layer(row) else t for t in row.get('kinds',())]

def active(body):
    if not body:return []
    return [{'id':body['id'],'settings':dict(body.get('settings',{}))},*body.get('layers',())]

def split(body):
    import r5_store as store
    entries=active(body)
    if not entries:return None,[]
    try:only_layers=is_layer(store.get(entries[0]['id']))
    except (ValueError,OSError):only_layers=bool(body.get('on_stock'))
    if only_layers:return None,entries
    return entries[0],entries[1:]

def current(state):
    base,_=split(state.get('body_mod'))
    return base

def set_body(state,choice,*,layer=False,remove=None,first=False):
    """Add, replace or disable a single layer. An explicit reapply wins conflicts."""
    base,layers=split(state.get('body_mod'))
    if not layer:base=choice
    else:
        uid=remove if remove is not None else choice['id']
        previous=next((i for i,x in enumerate(layers) if x['id']==uid),len(layers))
        layers=[x for x in layers if x['id']!=uid]
        if choice:layers.insert(len(layers) if first else previous,choice)
    values=([base] if base else [])+layers
    if not values:state.pop('body_mod',None);return
    if len(layers)>32:raise ValueError('同时启用的体型扩展过多，请先停用部分扩展。')
    new=deepcopy(values[0])
    if not base:new['on_stock']=True
    if len(values)>1:new['layers']=deepcopy(values[1:])
    state['body_mod']=new

def checked(raw):
    import r5_store as store
    base=store.check_selection(raw)
    layers=raw.get('layers',[])
    if not isinstance(layers,list) or len(layers)+int(raw.get('on_stock') is True)>32:raise ValueError('体型扩展列表格式无效。')
    selected=[store.check_selection(v) for v in layers]
    if len({base['id'],*(v['id'] for v in selected)})!=1+len(selected):raise ValueError('同一体型扩展不能重复叠加。')
    if selected:base['layers']=selected
    if raw.get('on_stock') is True:base['on_stock']=True
    return base

def record_key(uid):
    return 'extension/'+str(uid)

def key_is_layer(slot):
    return isinstance(slot,str) and slot.startswith('extension/')

def records(body,notices):
    import r5_store as store
    out={}
    for i,b in enumerate(active(body)):
        try:row=store.get(b['id'])
        except (ValueError,OSError):
            if not i and not body.get('on_stock'):raise
            notices.add('有体型扩展已移除。保留其余搭配，请重新选择扩展。')
            continue
        if 'body' not in row.get('kinds',()):
            if 'base' in row.get('facets',()):
                notices.add('「'+row['name']+'」现归入「MOD 衣柜」。请先选择配套体型，再试穿基础衣物。')
            else:
                notices.add('原条目已重新分类，已跳过无效体型。请在「体型选择」还原原版或重选体型。')
            continue
        layer=is_layer(row)
        if i and not layer:
            notices.add('已忽略不属于材质或比例扩展的叠加项。')
            continue
        if layer and row.get('pen',{}).get('error'):
            notices.add('扩展「'+row['name']+'」的源文件不可用，请刷新关联。')
            continue
        out[record_key(row['id']) if layer else 'skin']=(row,b['settings'])
    return out

def extension_resources(row,files):
    """A mixed package must never equip its clothing, hair, weapon or face via a layer."""
    from r5_categories import human_skin,bpf_texture
    if bpf_style(row):
        return {path:token for path,token in files.items() if bpf_texture(path)}
    material='material' in row.get('facets',())
    out={}
    for path,token in files.items():
        if path.endswith('.rgsp'):
            out[path]=token
            continue
        if not material or not path.endswith(('.mtrl','.tex','.atex')):continue
        if path.startswith('chara/human/') and not human_skin(path):continue
        if path.startswith(('chara/equipment/','chara/accessory/','chara/weapon/','chara/monster/',
                            'chara/demihuman/','ui/','vfx/','bg/')):continue
        out[path]=token
    return out

def labels(row):
    """Display labels only. Settings and game paths always retain the pack's own IDs."""
    races={"Hyur Midlander/Elezen/Miqo'te":'中原之民、精灵族、猫魅族',
           'Hyur Highlander/Roegadyn':'高地之民、鲁加族','Au Ra Raen':'敖龙族 · 晨曦之民',
           'Au Ra Xaela':'敖龙族 · 暮晖之民','Viera':'维埃拉族','Hrothgar':'硌狮族'}
    result={}
    for group in row.get('groups',()):
        name=group.get('name','')
        title=name
        race=name.removeprefix('Hairstyle (').removesuffix(')')
        if name=='Required':title='必需资源（Required）'
        elif name=='Hairstyle ('+race+')' and race in races:title=races[race]+' · 款式'
        elif name=='Hairstyle ('+race+')':title=race+' · 款式'
        choices={'Required':'必需资源（保持勾选）','None':'关闭（None）','Off':'关闭（Off）','On':'开启（On）'}
        result[name]=(title,choices,' '.join((title,name)))
    return result

def bpf_style(row):
    from r5_categories import bpf_texture
    return bpf_texture(row.get('class_samples',{}).get('material',''))

def hint(row):
    if bpf_style(row):
        return '这是 BPF 的款式贴图。先应用兼容体型，再叠加 BPF 主包，最后叠加这份款式。'
    if 'scale' in row.get('facets',()):
        return '按部族和性别匹配。当前支持女性胸部比例范围，保留捏脸滑块数值。未匹配时保持原比例。'
    return '先应用能使用此材质的体型，再选当前部族的款式并叠加。选项为 None 时通常不显示。后叠加的扩展在同一路径优先。'

def _known_bodies():
    import r5_store as store
    try:rows=store.entries('body')
    except (ValueError,OSError):return
    for row in rows:
        if row.get('pen',{}).get('error'):continue
        try:files,_=store.resources(row)
        except (KeyError,IndexError,ValueError,TypeError,OSError):continue
        yield row,files

def missing_material(pack,path,*,slot=None):
    """Diagnose the currently chosen options before recommending a new download."""
    suffix='/'+path
    for key in (slot,*pack.layers,'skin'):
        if key not in pack.records:continue
        row,_=pack.records[key]
        for group in row.get('groups',()):
            if 'containers' in group:continue
            choices=[opt['name'] for opt in group.get('options',())
                     if any(p.endswith(suffix) for p in opt.get('files',{}))]
            if choices:
                channel='MOD 衣柜' if key==slot else '体型扩展' if key_is_layer(key) else '体型选择'
                names='」或「'.join(choices[:2])
                return f"请在「{channel}」打开 {row['name']}，将「{group['name']}」设为「{names}」。当前选择缺少材质 {path}。"
    providers=[]
    for body,files in _known_bodies():
        if any(p.endswith(suffix) for p in files):
            providers.append(('体型扩展' if is_layer(body) else '体型选择')+' → '+body['name'])
    if providers:return '缺少身体材质 '+path+'。以下本地条目含有此文件，请应用或叠加匹配的选项。'+'、'.join(providers[:3])
    if 'pierc' in path:
        return '缺少配饰材质 '+path+'。请核对当前部族的穿孔饰品选项和前置包，或改用不含该配饰的款式。'
    return '缺少身体材质 '+path+'。请导入适配的身体包，检查「体型选择」和「体型扩展」中的材质选项。'

def unmatched(row,pack):
    """Offer path-compatible candidates without promising a visual result."""
    key=record_key(row['id'])
    files=pack.resources.get(key,{})
    if not files:
        return row['name']+' 当前款式没有可用的替换文件，请先选择或勾选包内款式。'
    materials={path for path in files if path.endswith('.mtrl')}
    targets=materials or set(files)
    for slot in pack.layers:
        if slot==key:break
        if targets.issubset(pack.resources[slot]):
            return row['name']+' 的资源已被「'+pack.records[slot][0]['name']+'」覆盖。如需优先使用，请重新点「叠加扩展」。'
    if bpf_style(row):
        return row['name']+' 已启用，当前模型没有调用这组 BPF 贴图。请先应用兼容的体型或下装，在「体型扩展」先叠加 BPF 主包，再叠加这份款式。'
    if materials.intersection(pack.resources.get('skin',{})):
        return row['name']+' 已启用。体型含有匹配的材质，但当前模型没有用到。请检查部族、款式和覆盖该部位的衣物。'
    names=[]
    if materials:
        for other,mapping in _known_bodies():
            if not is_layer(other) and materials.intersection(mapping):
                names.append(other['name'])
                if len(names)>=2:break
    message=row['name']+' 已启用，当前模型没有匹配的材质。'
    if names:return message+'本地的 '+'、'.join(names)+' 含有相同材质路径。请检查款式和衣物遮挡。'
    return message+'请检查主体模型是否支持、部位是否被衣物遮挡，或有其他扩展占用相同路径。'

def layer_result(row,opts,pack,notices):
    import r5_store as store
    used=pack.hits.get(row['id'],set())
    if 'scale' in row.get('facets',()) and 'material' not in row.get('facets',()):return
    for i,group in enumerate(row.get('groups',())):
        if (group.get('name','').strip().casefold()=='required' and group.get('multi') and
                not opts.get(str(i),group.get('default',0))):
            notices.add(row['name']+' 的必需资源未启用，请先勾选「Required」。')
            return
    if not used:
        notices.add(unmatched(row,pack))
        return
    for g in store.variants(row,opts):
        if g.get('name','').strip().casefold() not in ('none','off','无','关闭'):continue
        hit=used.intersection(g.get('files',{}))
        if not hit:continue
        group=next((v.get('name') for v in row['groups'] if any(g is o for o in v.get('options',()))),'')
        title=labels(row).get(group,(group,))[0]
        notices.add(row['name']+' 已匹配「'+str(title)+'」，目前为关闭项。请在「体型扩展」切换款式。')

_TRIBES=('Midlander','Highlander','Wildwood','Duskwight','Plainsfolk','Dunesfolk',
         'SeekerOfTheSun','KeeperOfTheMoon','Seawolf','Hellsguard','Raen','Xaela',
         'Helion','Lost','Rava','Veena')
_BUST=('BustMinX','BustMinY','BustMinZ','BustMaxX','BustMaxY','BustMaxZ')

def rsp_edits(edits):
    for edit in edits:
        if not isinstance(edit,dict) or edit.get('Type')!='Rsp':continue
        meta=edit.get('Manipulation') or {}
        if isinstance(meta,dict) and meta.get('SubRace') in _TRIBES and meta.get('Attribute') in _BUST:
            yield meta

def read_scale(data,clan,gender):
    # RGSP v1 starts with the zero-based tribe. V2 has a 3-byte version prefix.
    if len(data)==45 and data[:3]==b'\xff\x02\x00':data=data[3:]
    if len(data)!=42 or data[0]!=clan or data[1]!=gender or not 0<=clan<len(_TRIBES) or gender!=1:
        raise ValueError('此比例文件不符合已支持的女性 RGSP v1 或 v2 格式，已保留原比例。')
    values=struct.unpack_from('<10f',data,2)
    if not (all(math.isfinite(v) and 0<v<=5 for v in values)
            and all(values[i]<=values[j] for i,j in ((0,1),(2,3),(4,7),(5,8),(6,9)))):
        raise ValueError('比例文件的数值或范围无效，已保留原比例。')
    return values

def scale_plan(pack,pose,notices):
    """Overlay by attribute, highest priority last. Never change stored face data."""
    from preset_customization import interpolate
    candidates=[]
    for slot in ('skin',*reversed(pack.layers)):
        if slot not in pack.records:continue
        edits=list(rsp_edits(pack.ops.get(slot,())))
        if edits or any(t.endswith('.rgsp') for t in pack.resources[slot]) or 'scale' in pack.records[slot][0].get('facets',()):
            candidates.append((slot,edits))
    if not candidates:return
    body=pose.get('customization',{}).get('body',{})
    p=pose.get('preset',{}).get('parameters',{})
    if not all(k in p for k in ('gender','tribe','bust')) or not all(k in body for k in ('ranges','bust_scale')):
        notices.add('当前角色缺少比例参数，已保留原比例。')
        return
    gender=p['gender'];tribe=p['tribe']-1
    target=f'chara/xls/charamake/rgsp/{tribe}-{gender}.rgsp'
    bounds=body['ranges']
    existing=tuple(bounds['height'])+tuple(bounds['tail'])
    v=list(bounds.get('bust_min',()))+list(bounds.get('bust_max',()))
    if len(v)!=6:v=[None]*6
    used={};owners={}
    for slot,edits in candidates:
        files=pack.resources[slot]
        row=pack.records[slot][0]
        changes={}
        if target in files and not files[target].startswith('>'):
            try:
                data=pack.read(f"@r5/{row['id']}/{files[target]}")
                full=read_scale(data,tribe,gender)
            except (ValueError,OSError) as exc:
                notices.add(row['name']+' '+str(exc));continue
            if any(abs(a-b)>1e-5 for a,b in zip(existing,full[:4])):
                notices.add(row['name']+' 还调整了身高或尾部范围。当前仅应用胸部比例。')
            changes.update(enumerate(full[4:]))
        if gender==1 and 0<=tribe<len(_TRIBES):
            for edit in edits:
                if edit['SubRace']==_TRIBES[tribe]:
                    changes[_BUST.index(edit['Attribute'])]=edit.get('Entry')
        if not changes:
            if not edits and not any(t.endswith('.rgsp') for t in files):
                notices.add(row['name']+' 当前款式没有启用比例设置，请检查选项。')
            else:notices.add(row['name']+' 未包含当前部族和性别的比例设置，本次未应用。')
            continue
        trial=v.copy()
        for index,value in changes.items():trial[index]=value
        if (not all(type(x) in (float,int) and 0<x<=5 and math.isfinite(x) for x in trial)
                or any(trial[i]>trial[i+3] for i in range(3))):
            notices.add(row['name']+' 比例数值或上下限无效，本次未应用。')
            continue
        v=trial
        used[slot]=row['name']
        owners.update(dict.fromkeys(changes,slot))
    if not owners:return
    for slot,name in used.items():
        if slot not in owners.values():notices.add(name+' 的比例设置已被更高优先级扩展覆盖。')
    target_scale=[interpolate(v[i],v[3+i],p['bust']) for i in range(3)]
    if len(body['bust_scale'])!=3 or not all(math.isfinite(x) and x>0 for x in body['bust_scale']):
        notices.add('当前角色缺少有效的胸部比例，已保留原比例。')
        return
    return tuple(a/b for a,b in zip(target_scale,body['bust_scale']))

def apply_world(world,names,ratio):
    if ratio is None:return world
    result=world.copy()
    for name in ('j_mune_l','j_mune_r'):
        result[names[name],:3,:3]*=ratio
    return result

def scaled_scene(scene,outfit):
    """Use the same world-space bone and attachment updates as an authored pose."""
    ratio=getattr(scene,'r5_scale_ratio',None)
    if not ratio or getattr(scene,'r5_scaled',False):return scene
    from animation.pose_preview import PoseSample,apply_pose_sample
    world=apply_world(scene.skinning@outfit.bind,outfit.names,ratio)
    old=getattr(scene,'preview_pose',None)
    digest=hashlib.sha256(repr(ratio).encode()).hexdigest()
    result=apply_pose_sample(scene,outfit,'body-scale',PoseSample(world,0.,{'source_sha256':digest}))
    if old is not None:result.preview_pose=old
    else:del result.preview_pose
    result.r5_scaled=True
    return result
