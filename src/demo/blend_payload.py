"""Build a private, full-influence snapshot of the last successful preview. No PMX serialization."""
from pathlib import Path
from contextlib import closing
import sqlite3,json
import numpy as np

from pmx_export import _Skeleton,bone_display_connections,export_source,_normals,AXES,_rest_mesh
from blend_material import BlendBaker
from blend_hair import paired_directions

_SLOT={'Head':'头部','Body':'上装','Legs':'下装','Gloves':'手部','Feet':'脚部',
       'Face':'脸部','Hair':'头发','Tail':'龙尾','MainHand':'主手','OffHand':'副手',
       'Ears':'耳饰','Neck':'项链','Wrists':'手链','RingL':'左戒指','RingR':'右戒指','FingerL':'左戒指','FingerR':'右戒指',
       'Facewear':'面饰','FaceWear':'面饰'}
_BODY={'Body':'躯干与手臂','Legs':'腿部','Gloves':'双手','Feet':'足尖'}
_FACE={'_fac_a':'脸部与颈部','_fac_b':'口腔','_fac_c':'脸部附属','_iri_a':'虹膜',
       '_etc_a':'眉睫','_etc_b':'面纹','_etc_c':'眼部阴影'}
_MORPH={'まばたき':'眨眼','ウィンク':'左眼眨眼','ウィンク右':'右眼眨眼','笑い':'笑眼','にやり':'微笑',
        '困る':'困惑','怒り':'皱眉','上':'抬眉','あ':'口型 A','い':'口型 I','う':'口型 U','え':'口型 E','お':'口型 O'}

def _details(m,db,idx):
    slot=str(m.get('slot','Other'))
    shader=Path(m['shader_path']).stem.lower()
    mat=Path(m['material_path'])
    layer=_SLOT.get(slot,slot)
    number=int(m.get('item_id') or 0)
    gear=None
    if slot=='Face':
        label=next((v for k,v in _FACE.items() if mat.stem.endswith(k)),layer)
        if label=='脸部附属' and mat.stem.startswith(('mt_c1301','mt_c1401')):label='龙角'
    elif slot in _BODY and shader=='skin':
        label=_BODY[slot]
    elif slot in ('Hair','Tail'):
        label=layer
        if slot=='Tail' and not mat.stem.startswith(('mt_c1301','mt_c1401')):label='尾巴'
    elif number:
        row=db.execute('SELECT name,dye_count FROM equipment WHERE item_id=?',(number,)).fetchone()
        name=m.get('r5_name') or (row[0] if row else layer+' '+str(number))
        dyes=[]
        for j,v in enumerate(m.get('dyes') or (0,0)):
            v=int(v)
            stain=db.execute('SELECT name FROM dyes WHERE stain_id=?',(v,)).fetchone() if v else None
            dyes.append((v,str(stain[0]) if stain else (str(v) if v else ('不可染色' if row and row[1]<=j else '原色'))))
        gear=dict(id=number,name=name,dyes=dyes)
        label=name+(' · 纹饰' if shader=='charactertransparency' else '')
    elif slot in _BODY and m.get('r5_name'):
        label=m['r5_name']+' · '+layer
    else:label=layer
    return dict(index=idx,label=label,slot=slot,slot_label=layer,item=gear,shader=shader,
                material=mat.name,double_sided=not bool(m.get('material',{}).get('shader_flags',0)&1))

def _topology(used,arrays,label):
    """Make indexed game triangles valid in Blender, retaining each distinct winding.

    Compare indices per material, never positions. Some equipment uses the very
    same three indices for both sides. Blender otherwise deletes one side during
    validate(). Preserve the face order for the corner-domain lighting atlas.
    """
    tri=arrays['tri']
    ordered=np.sort(tri,axis=1)
    if np.any(ordered[:,1:]==ordered[:,:-1]):
        raise ValueError('三角形内有重复顶点，无法导出「'+label+'」。')
    key=np.ascontiguousarray(ordered).view(np.dtype((np.void,3*ordered.itemsize))).ravel()
    _,first,group=np.unique(key,return_index=True,return_inverse=True)
    if len(first)==len(tri):return used,None,0
    group=group.ravel()
    # A cyclic permutation has identical parity. Drop only identical copies
    # within a single indexed mesh, never across seams, materials or layers.
    a,b,c=tri.T
    winding=(a>b)^(b>c)^(c>a)
    keep=np.sort(np.unique(group*2+winding,return_index=True)[1])
    other=keep[first[group[keep]]!=keep]
    if len(other):
        front=first[group[other]]
        p=arrays['pos'][tri[front]]
        n=arrays['norm'][tri[front]].sum(1)
        inward=(np.cross(p[:,1]-p[:,0],p[:,2]-p[:,0])*n).sum(1)<0
        backs=np.where(inward,front,other)
        # Share a new vertex across adjacent back faces. All point attributes,
        # skinning, expression offsets and the PBR bake follow the identical map.
        extra,local=np.unique(tri[backs],return_inverse=True)
        tri=tri.copy()
        tri[backs]=len(used)+local.reshape(-1,3)
        for k,attr in arrays.items():
            if k=='tri':continue
            back=attr[extra]
            if k=='norm':back=-back
            arrays[k]=np.concatenate((attr,back))
        used=np.concatenate((used,used[extra]))
    arrays['tri']=tri[keep]
    return used,keep if len(keep)!=len(tri) else None,len(other)

def _geometry(s,rig,m,data,i,outfit,targets,label):
    src=m['vertices']
    indices=np.asarray(m['indices'])
    if indices.dtype.kind not in 'iu' or indices.size%3 or indices.min()<0 or indices.max()>=len(src):
        raise ValueError('可见网格索引无效')
    used,inv=np.unique(indices,return_inverse=True)
    tri=inv.reshape(-1,3)
    palette=rig.palette(m)
    v=src[used];pos=m['posed_positions'][used]
    wt=v['weights'].astype(np.float64)
    j=v['joints'].astype(int)
    if not (np.isfinite(wt).all() and wt.min()>=0 and (wt.sum(1)>0).all() and 1<=wt.shape[1]<=8):
        raise ValueError('骨骼权重无效')
    j[wt==0]=0
    if j.min()<0 or j.max()>=len(palette):raise ValueError('骨骼索引无效')
    wt/=wt.sum(1,keepdims=True)
    source=None
    if rig.reference is not None:
        pos,m,source=_rest_mesh(s,m,v,pos,wt,palette,rig)
    norm=_normals(s,m,v,wt,pos,tri)*AXES
    arrays=dict(pos=pos,norm=norm,tri=tri,weights=wt,joints=palette[j],uv=v['uv'],colors=v['color'],tangent=v['packed'])
    for field in ('uv_extra','flow'):
        if field in v.dtype.names:arrays[field]=v[field]
    names={}
    if targets and m['slot'] in ('Face','Hair','Head','Facewear','FaceWear'):
        from pmx_morphs import bake_offsets,palette_deltas
        points=source;posed=m
        for k,t in enumerate(targets):
            delta=palette_deltas(rig,palette,outfit,t['delta'])
            if np.allclose(delta,np.eye(4),atol=1e-12,rtol=0):continue
            if points is None:
                unused,posed,points=_rest_mesh(s,m,v,pos,wt,palette,rig)
            offsets=bake_offsets(points,v['joints'],wt,posed['joint_matrices'],delta)
            if np.linalg.norm(offsets,axis=1).max()>1e-7:
                key='expr%d'%k
                arrays[key]=offsets
                names[key]=_MORPH.get(t['name'],t['name'])
    used,keep,backs=_topology(used,arrays,label)
    for k,arr in arrays.items():
        if not np.isfinite(arr).all():raise ValueError('几何数据无效')
        data[f'{i}_{k}']=arr
    count=len(arrays['tri'])
    return used,keep,dict(vertices=len(used),triangles=count,opposite_faces=backs,
                          repeated_faces=len(tri)-count,max_influences=int(np.max((wt>0).sum(1))),expressions=names)

def _bones(rig,s,outfit):
    tails=bone_display_connections(rig.bones,1.)
    visor=getattr(s,'visor',{}) or {}
    adjusted=bool(visor.get('adjusted'))
    # Only mechanical bone movements can be represented by a continuous adjustment.
    angles=visor.get('angles',[]) if adjusted and not visor.get('attribute_switch') else []
    if (not adjusted and visor.get('displayed') and visor.get('enabled') and not visor.get('attribute_switch')
            and visor.get('item_id') and hasattr(outfit,'item')):
        from character.visor_preview import final_parameters
        record=outfit.item(visor['item_id'],'Head').get('gmp')
        if record:
            angles=final_parameters(record,True)['angles']
    controls=dict(zip(('j_ex_met_va','j_ex_met_vb','j_ex_met_vc'),angles))
    result=[]
    for i,(mat,b,tail) in enumerate(zip(rig.target,rig.bones,tails)):
        head=mat[:3,3]
        end=rig.target[tail][:3,3] if isinstance(tail,(int,np.integer)) else head+np.asarray(tail)*AXES
        result.append(dict(name=b.name,parent=int(b.parent),head=head.tolist(),tail=end.tolist(),
                           matrix=mat.tolist(),hinge=float(controls.get(b.name.rsplit('/',1)[-1],0.))))
    return result

def _size(rec,limit):
    if limit<=512:return 512
    if rec['shader']=='iris' or rec['label'] in ('眉睫','口腔','面纹','眼部阴影','足尖'):return 512
    if rec['label'] in ('双手','腿部','龙角','尾巴','龙尾','头发'):return min(1024,limit)
    return limit

def snapshot(scene,outfit,folder,*,size=1024,angles=4,expressions=True,studio=None,animate=False,check=lambda:None,
             progress=lambda text,value:None):
    if size not in (512,1024,2048) or angles not in (0,4,8):raise ValueError('不支持的贴图选项')
    check()
    progress('读取当前试穿模型',.01)
    s=export_source(scene,'standard' if animate else 'native')
    if getattr(s,'pending_meshes',()) or getattr(s,'omitted',()):raise ValueError('请等待预览完整加载后再导出')
    from pmx_rig import reference_world
    reference=reference_world(s,outfit) if animate else None
    rig=_Skeleton(s,outfit,1.,reference)
    targets=[];notes=[]
    if expressions and any(m['slot']=='Face' for m in s.meshes):
        from pmx_morphs import authored_targets
        authored=authored_targets(s,outfit,reference if animate else rig.world,check)
        if authored:
            targets,notices=authored;notes.extend(notices)
    visible=[m for m in s.meshes if np.asarray(m['indices']).size]
    if not visible:raise ValueError('没有可导出的可见网格')
    parts=[];data={};queue={}
    file=Path(__file__).resolve().parents[1]/'artifacts/cn-data/catalog.sqlite'
    with closing(sqlite3.connect(file.as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
        for i,m in enumerate(visible):
            check()
            part=_details(m,db,i)
            used,keep,counts=_geometry(s,rig,m,data,i,outfit,targets,part['label'])
            part.update(counts)
            if part['slot']=='Hair' and not part['double_sided']:
                count,dirs=paired_directions(data[f'{i}_pos'].tolist(),data[f'{i}_tri'].tolist())
                if count:
                    part['hair_pairs']=count
                    data[f'{i}_hair_dirs']=np.asarray(dirs,dtype=np.float32)
            if keep is not None:
                notes.append('「%s」已合并 %d 个完全同向的重复面。'%(part['label'],part['repeated_faces']))
            queue.setdefault(_size(part,size),[]).append((i,m,used,keep))
            parts.append(part)
    bones=_bones(rig,s,outfit)
    weapon_only=all(p['slot'] in ('MainHand','OffHand') for p in parts)
    if weapon_only:
        # Keep one independent pivot per prop and skip the invisible character skeleton.
        keep=sorted({int(j) for i in range(len(parts)) for j in np.unique(data[f'{i}_joints'][data[f'{i}_weights']>0])})
        ids={old:new for new,old in enumerate(keep,1)}
        compact=[bones[0]]
        compact[0]['name']='武器根骨'
        compact[0]['hinge']=0.
        for old in keep:
            b={**bones[old],'parent':0,'hinge':0.}
            source=next((m for i,m in enumerate(visible) if np.any((data[f'{i}_joints']==old)&(data[f'{i}_weights']>0))),None)
            if source is not None and 'joint_matrices' in source:
                mat=source['joint_matrices'][0]
                b['head']=mat[:3,3].tolist();b['tail']=(mat[:3,3]+mat[:3,1]*.1).tolist()
                b['matrix']=mat.tolist()
            compact.append(b)
        bones=compact
        remap=np.zeros(len(rig.bones),dtype=np.int32)
        for old,new in ids.items():remap[old]=new
        for i in range(len(parts)):data[f'{i}_joints']=remap[data[f'{i}_joints']]
    done=0
    for res in sorted(queue):
        check()
        with BlendBaker(s,res,studio,check) as baker:
            for i,m,used,keep in queue[res]:
                check()
                p=parts[i]
                progress('材质 %d/%d · %s'%(done+1,len(visible),p['label']),.06+.75*done/len(visible))
                details,uv,notices=baker.pbr(m,used,folder,i)
                data[f'{i}_surface']=uv
                for note in notices:
                    if '使用固定预览条件烘焙颜色' in note:
                        notes.append(p['label']+'使用透明贴图，动态折射和背景透射为近似效果。')
                    else:notes.append(str(note).replace('PMX','Blender'))
                details['views']=0
                if angles and 'direct' in m['plans'] and not m.get('overlay') and not m['shader_path'].endswith('characterglass.shpk'):
                    atlas=baker.views(m,angles,folder/('%03d_light.png'%i))
                    if keep is not None:atlas=atlas.reshape(-1,3,2)[keep].reshape(-1,2)
                    data[f'{i}_light']=atlas
                    details['views']=angles
                p['maps']=details
                done+=1
    info=dict(meshes=parts,bones=bones,angles=angles,notes=list(dict.fromkeys(notes)),
              triangles=sum(p['triangles'] for p in parts),vertices=sum(p['vertices'] for p in parts),
              max_influences=max(p['max_influences'] for p in parts),
              expressions=len({e for p in parts for e in p['expressions'].values()}),
              weapon_only=weapon_only,visor_adjusted=not weapon_only and bool((getattr(s,'visor',{}) or {}).get('adjusted')))
    if studio is not None:
        from render.studio_lighting import options,BACKGROUNDS
        st=options(studio)
        info['background']=list(BACKGROUNDS[st['background']][1][:3])
        if any(x[0] for x in st['lights']):info['notes'].append('局部点光源不会直接转成 Blender 灯。')
    np.savez(folder/'mesh.npz',**data)
    (folder/'model.json').write_text(json.dumps(info,ensure_ascii=False,indent=1,allow_nan=False),encoding='utf-8')
    return info
