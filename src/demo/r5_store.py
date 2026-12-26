"""Personal library. Copied assets and read-only Pen references have separate stores."""
from __future__ import annotations
from pathlib import Path
from contextlib import closing, contextmanager
import io, re, struct, os, secrets, json, time, zipfile, tempfile, sqlite3
import hashlib, shutil, threading, stat, zlib
from app_paths import paths, no_links
import r5_pen as pen
import r5_categories as roles

MOTION_MIN=1000000
SLOTS={'met':'Head','top':'Body','glv':'Gloves','dwn':'Legs','sho':'Feet'}
LABELS={'Head':'头部','Body':'上装','Gloves':'手部','Legs':'下装','Feet':'脚部'}
FORMATS={'.vmd':'VMD','.pose':'POSE','.pap':'PAP','.xcp':'XCP'}
MODELS={'.mdl','.mtrl','.tex','.atex','.imc','.pap','.tmb','.scd','.sklb','.phyb','.meta','.rgsp'}
AUDIO={'.wav','.mp3','.flac','.ogg','.m4a'}
MEDIA=set(FORMATS)|{'.txt'}|AUDIO
LIMIT=512*1024*1024
TOTAL=6*1024**3
_lock=threading.RLock()

def home():
    p=paths()
    return no_links(p.user/'本地资源库',p.root)

def ident(x):
    if type(x) is not int or not MOTION_MIN<=x<2**31:raise ValueError('资源库编号无效')
    return x

def folder(uid):
    return no_links(home()/str(ident(uid)),home())

def _classify(row):
    return roles.adapt(row)

def get(uid):
    path=no_links(folder(uid)/'info.json',home())
    if not path.is_file():return pen.get(uid)
    v=json.loads(path.read_bytes())
    if v.get('id')!=uid:raise ValueError('资源信息与编号不一致')
    return _classify(v)

def entries(kind=None,*,brief=False):
    rows=[]
    if home().is_dir():
        for f in home().glob('*/info.json'):
            if not f.parent.name.isdecimal():continue
            try:r=get(int(f.parent.name))
            except (ValueError,KeyError, OSError):continue
            if kind is None or kind in r.get('kinds',[]):rows.append(r)
    rows.extend(pen.entries(kind,brief=brief))
    if kind=='motion':rows=[r for r in rows if not r.get('motion_hidden')]
    return sorted(rows,key=lambda v:(not v.get('star'),-v.get('created',0),v['name']))

def _save(path,row):
    tmp=path/('write-'+secrets.token_hex(6)+'.tmp')
    tmp.write_text(json.dumps(row,ensure_ascii=False,indent=1,allow_nan=False),encoding='utf8')
    tmp.replace(path/'info.json')

def update(row):
    with _lock:
        if row.get('pen'):return pen.update(row)
        uid=row['id'];f=folder(uid)
        if not f.is_dir():raise ValueError('已移除资源')
        row['revision']=get(uid).get('revision',0)+1
        _save(f,row)

def remove(uid):
    # Soft removal protects the user's own files and any saved looks.
    with _lock:
        if not (folder(uid)/'info.json').is_file():return pen.hide(uid)
        root=no_links(home()/'回收站',home());root.mkdir(exist_ok=True)
        target=no_links(root/(str(uid)+'-'+str(time.time_ns())),home())
        folder(uid).rename(target)
        return target

def remove_motion(uid,revision,*,purge=False):
    """Delete only a confirmed local motion. Linked and shared resources stay intact."""
    with _lock:
        row=get(uid)
        if ('motion' not in row.get('kinds',()) or row.get('motion_hidden')
                or row.get('revision')!=revision):
            raise ValueError('条目已变更，请重新选择要删除的动作。')
        multi=set(row['kinds'])!={'motion'}
        linked=bool(row.get('pen'))
        if linked==no_links(folder(uid)/'info.json',home()).is_file():
            raise ValueError('关联信息异常，已取消删除。')
        if purge and (linked or multi):
            raise ValueError('关联或共用的文件不能在动作库中清理。')
        if multi:
            row['motion_hidden']=True
            update(row)
            return '已移除动作，保留同包的衣物和体型。'
        if linked:
            pen.hide(uid)
            return '已取消动作关联，Pen 目录没有改动。'
        # Move first. Never enumerate the original import path. A permanent
        # request may unlink only flat, managed files in this one trash entry.
        def assets(directory):
            no_links(directory,home())
            files=[]
            for item in directory.iterdir():
                no_links(item,home())
                if not stat.S_ISREG(item.lstat().st_mode):
                    raise ValueError('库内有非普通文件，请取消勾选「永久清理」再删除。')
                if item.name=='info.json':continue
                if not re.fullmatch(r'[0-9a-f]{64}\.[a-z0-9]{1,7}',item.name) or item.suffix not in MODELS|MEDIA|{'.sqtex'}:
                    raise ValueError('库内有额外文件，请取消勾选「永久清理」再删除。')
                files.append(item.name)
            return set(files)
        if purge:expected=assets(folder(uid))
        target=remove(uid)
        if not purge:return '已删除动作，库内副本已移到本地回收站。'
        try:
            if (not target or target.parent!=home()/'回收站' or not target.name.startswith(str(uid)+'-')
                    or assets(target)!=expected):
                return '已移到本地回收站。检测到目录变化，已跳过永久清理。'
            for name in sorted(expected)+['info.json']:
                no_links(target/name,home()).unlink()
            target.rmdir()
        except (ValueError,OSError):
            return '动作已移除，部分文件未能清理，剩余文件保存在本地回收站。'
        return '已删除动作并清理库内副本，原文件没有改动。'

def blob(uid,key,*,row=None):
    if not isinstance(key,str) or not re.fullmatch(r'[0-9a-f]{64}\.[a-z0-9]{1,7}',key):
        raise ValueError('资源文件名无效')
    uid=ident(uid)
    if row is not None and row.get('pen') and key in row['pen']['files']:
        if row['id']!=uid:raise ValueError('关联编号不匹配。')
        return pen.asset(row,key)
    p=no_links(folder(uid)/key,home())
    if not p.is_file() and row is None and not (folder(uid)/'info.json').is_file():
        linked=pen.get(uid)
        if key in linked['pen']['files']:return pen.asset(linked,key)
    if not p.is_file():raise ValueError('找不到已导入的资源文件，请重新导入。')
    return p

def safe(name):
    name=str(name).replace('\\','/').strip()
    if not name or len(name)>1024 or any(s in ('','.','..') or ':' in s or '\0' in s for s in name.split('/')):
        raise ValueError('压缩包内路径不安全，已取消导入。')
    return name.lower()

def read_json(raw):
    return json.loads(raw.decode('utf-8-sig'))

def _ttmp_model(decoder,buf,head,total):
    """Some old TexTools writers advance the first index even for unused LODs."""
    if head<208:raise ValueError('TTMP 模型头不完整')
    header=buf.read(208)
    counts=struct.unpack_from('<11H',header,178)
    first=struct.unpack_from('<11H',header,156)
    n=sum(counts)
    if not 0<n<=65536 or 208+2*n>head:raise ValueError('TTMP 模型的分块表不完整')
    excess=[i for i,start in enumerate(first) if start+counts[i]>n]
    if excess:
        def invalid():
            raise ValueError('模型数据块越界或不完整。请重新获取完整的 TTMP 包，或使用作者更新的版本。')
        lods=header[204]
        from r5_ttmp import stale_lod_count
        if stale_lod_count(header,first,counts,n):lods=1
        if header[20]!=5 or lods not in (1,2):invalid()
        sizes=struct.unpack(f'<{n}H',buf.read(2*n))
        offsets=[0]
        for size in sizes:
            if size<16:invalid()
            offsets.append(offsets[-1]+size)
        if head+offsets[-1]>buf.seek(0,2):invalid()
        # Every populated group must still be contiguous, non-overlapping
        # and bounded. An unused group must have zero packed and raw size.
        used=[]
        for i,(start,count) in enumerate(zip(first,counts)):
            length,packed,relative=(struct.unpack_from('<I',header,k+4*i)[0] for k in (24,68,112))
            if count:
                if (start+count>n or not length or relative!=offsets[start] or
                    packed!=offsets[start+count]-offsets[start]):invalid()
                used.extend(range(start,start+count))
            elif i in excess:
                if (i<2 or (i-2)%3<lods or length or packed or start!=n+1 or
                    relative not in (0,offsets[-1])):invalid()
        if sorted(used)!=list(range(n)):invalid()
        actual=68
        for start,size in zip(offsets,sizes):
            buf.seek(head+start)
            prefix,_,packed,raw=struct.unpack('<4I',buf.read(16))
            if prefix!=16 or not 0<raw<=1048576 or (raw if packed==32000 else packed)>size-16:invalid()
            actual+=raw
        if actual!=total:invalid()
        # Normalize only these unused indices in the private stream. Reuse
        # the native decoder, including its decompression and output checks.
        for i in excess:
            buf.seek(156+2*i);buf.write(b'\0\0')
    return decoder._model(buf,0,head,total)

def sqread(source,offset,size):
    from ff14_readonly import SqPack
    if offset<0 or not 24<=size<=LIMIT:raise ValueError('无效的 TTMP 数据块')
    source.seek(offset)
    data=source.read(size)
    if len(data)!=size:raise ValueError('TTMP 数据被截断')
    head,kind,total,_,_,count=struct.unpack_from('<6I',data)
    if not 24<=head<=size or not 0<total<=LIMIT:raise ValueError('TTMP 解包长度无效')
    buf=io.BytesIO(data);decoder=SqPack.__new__(SqPack)
    if kind==3:return _ttmp_model(decoder,buf,head,total)
    if kind==4:
        from r5_ttmp import packed_rgba
        repaired=packed_rgba(decoder,buf,data,head,total,count)
        if repaired is not None:return repaired
        try:return decoder._texture(buf,0,head,total,count)
        except (ValueError,NotImplementedError):
            # TTMP1 omits the TEX prefix in raw_size and sometimes counts
            # 16 bytes for an 8-byte last DXT1 block. Keep real block sizes.
            if not 1<=count<=32 or 24+20*count>head:raise
            lods=list(struct.iter_unpack('<5I',data[24:24+20*count]))
            if lods[0][0]!=80:raise
            q=bytearray(data[head:head+80])
            for off,packed,declared,first,num in lods:
                cur=head+off
                if not 0<num<=65536 or 24+20*count+2*(first+num)>head:raise
                actual=0
                for idx in range(first,first+num):
                    size=struct.unpack_from('<H',data,24+20*count+idx*2)[0]
                    if not size or cur+16>len(data):raise
                    b=decoder._block(buf,cur);q.extend(b);cur+=size;actual+=len(b)
                    if len(q)>LIMIT:raise
                if abs(declared-actual)>16 or cur>head+off+packed+128:raise
            if abs(len(q)-total)>256:raise
            return bytes(q)
    if kind!=2 or count>65536 or head<24+8*count:raise ValueError('暂不支持这种 TexTools 数据类型')
    result=bytearray()
    for at in range(24,24+count*8,8):
        result.extend(decoder._block(buf,head+struct.unpack_from('<I',data,at)[0]))
        if len(result)>total:raise ValueError('TTMP 资源长度异常')
    if len(result)!=total:raise ValueError('TTMP 资源不完整')
    return bytes(result)

def _imc_entry(g,setting):
    # An IMC group has an entry even when every switch is unchecked.
    imc=g['imc'];entry=dict(imc['entry'])
    mask=entry['AttributeMask']
    for j,option in enumerate(g['options']):
        if setting&(1<<j):
            if option.get('disable'):return None
            mask^=option['mask']
    entry['AttributeMask']=mask
    return dict(Type='Imc',Manipulation={**imc['target'],'Entry':entry})

def _imc_group(obj):
    target=dict(obj.get('Identifier') or {})
    if target.get('EquipSlot')=='Hands':target['EquipSlot']='Gloves'
    if target.get('ObjectType','Equipment')!='Equipment' or target.get('EquipSlot') not in LABELS:
        return None
    def num(v,limit):
        if isinstance(v,str) and v.isdecimal():v=int(v)
        if type(v) is not int or not 0<=v<=limit:raise ValueError('IMC 衣片选项的数值无效')
        return v
    target['PrimaryId']=num(target.get('PrimaryId'),65535)
    target['Variant']=None if obj.get('AllVariants') else num(target.get('Variant',0),255)
    data=obj.get('DefaultEntry') or {}
    entry={'AttributeMask':num(data.get('AttributeMask',0),1023)}
    if not obj.get('OnlyAttributes'):
        for k in ('MaterialId','DecalId','VfxId','MaterialAnimationId'):
            if k in data:entry[k]=num(data[k],255)
    opts=[dict(name=str(o.get('Name',''))[:160],desc=str(o.get('Description',''))[:1000],
               mask=num(o.get('AttributeMask',0),1023),disable=bool(o.get('IsDisableSubMod')))
          for o in obj.get('Options',[])]
    if obj.get('CanBeDisabled') and not any(o['disable'] for o in opts):
        opts.append(dict(name='停用本组衣片设置',mask=0,disable=True))
    return opts,dict(target=target,entry=entry)

def variants(r,config=None):
    config=config if config is not None else r.get('settings',{})
    groups=r.get('groups',[])
    ordered=enumerate(groups)
    if any('source_order' in g for g in groups):
        ordered=sorted(ordered,key=lambda v:(v[1].get('priority',0),v[1].get('source_order',v[0])))
    for i,g in ordered:
        opts=g['options'];n=config.get(str(i),g['default'])
        if type(n)is not int:raise ValueError('不正确的款式值')
        if 'containers' in g:
            # A bit mask selects exactly one resource set, including mask zero.
            table=g['containers']
            if not 0<=n<len(table):raise ValueError('此组合选项已经改变，请重新选择或重置为包内默认。')
            yield table[n]
        elif 'imc' in g:
            edit=_imc_entry(g,n)
            if edit:yield dict(name=g['name'],edits=[edit])
        elif g['multi']:
            for j in sorted(range(len(opts)),key=lambda j:opts[j].get('priority',j)):
                if n&(1<<j):yield opts[j]
        elif 0<=n<len(opts):yield opts[n]

def resources(r,config=None):
    lookup={};edits=[]
    for g in [r.get('base',{}),*variants(r,config)]:
        lookup.update(g.get('files',{}));edits+=g.get('edits',[])
    return lookup,edits

def selection(r,settings=None):
    return {'id':r['id'],'settings':dict(r.get('settings',{}) if settings is None else settings)}

def check_selection(v):
    if not isinstance(v,dict):raise ValueError('款式数据错误')
    uid=ident(v.get('id'));s=v.get('settings',{})
    if not isinstance(s,dict) or len(s)>1024 or not all(isinstance(k,str) and k.isdecimal() and len(k)<6 and type(n)is int and 0<=n<1<<512 for k,n in s.items()):
        raise ValueError('MOD 选项数据错误')
    return {'id':uid,'settings':dict(s)}

def needs_motion_style(r):
    if ('motion' not in r.get('kinds',()) or r.get('motion_hidden')
            or r.get('format') not in ('PMP','TTMP','TTMP2') or r.get('pen',{}).get('error')):
        return False
    try:return not roles.enabled(r,resources(r)[0])
    except (KeyError,IndexError,TypeError,ValueError):return True

def motion_row(r):
    needs=needs_motion_style(r)
    info=[r['format'],r.get('author')]
    if needs:info.append('需选款式。打开「动作设置」，在包内选项里启用一个人物动作。')
    info.extend(r.get('class_hints',[]))
    info.append(r.get('description','')[:400])
    return dict(id=r['id'],name=('Pen · ' if r.get('pen') else '')+r['name'],icon=0,key='user/'+str(r['id']),facial=False,
        start_key=None,end_key=None,end_id=None,persistent=False,origin=r['format'],needs_style=needs,riding=r.get('riding',False),
        linked_motion=bool(r.get('pen') and r['kinds']==['motion']),
        notice=' · '.join(x for x in info if x))

def asset_parts(files):
    return sorted({m for k in files if (m:=roles.equipment(k)) and m[1]})

def active_parts(row,cfg):
    """Keep choices for all styles. Only offer parts used by this style."""
    parts=row['parts']
    if not row.get('groups'):return parts[:]
    files,edits=resources(row,cfg)
    if not files and not edits:return []
    pairs={pair for key in files if (pair:=roles.equipment(key))}
    if not pairs:
        # Hand-assigned models can use a custom texture path or just edits.
        return [p for p in parts if p['model']] if edits or any(k.endswith(('.tex','.atex','.mtrl','.mdl')) and
            not roles.human_skin(k) and not k.startswith(('chara/weapon/','chara/monster/','chara/demihuman/'))
            for k in files) else []
    visible=[p for p in parts if (p['model'],p['slot']) in pairs or (p['model'] and (p['model'],None) in pairs)]
    if not visible and parts:
        indexed={roles.equipment(k) for opt in roles.mappings(row) for k in opt.get('files',{})}
        if not any((p['model'],p['slot']) in indexed for p in parts):return [p for p in parts if p['model']]
    counts={}
    for p in visible:counts[p['model']]=counts.get(p['model'],0)+1
    # For alternative shoes, start on the model shared with the rest of the set.
    return sorted(visible,key=lambda p:(-counts[p['model']],p['model'],list(LABELS).index(p['slot'])))

def matching_items(model,slot):
    db=paths().program/'artifacts/cn-data/catalog.sqlite'
    with closing(sqlite3.connect(db.as_uri()+'?immutable=1&mode=ro',uri=True)) as c:
        return [dict(item_id=i,name=n,dye_count=d) for i,n,d in c.execute(
            'select item_id,name,dye_count from equipment where (model_main & 65535)=? and slot=? order by (model_main>>16),dye_count desc,item_id',(model,slot))]

def fit_tags(s):
    return list(dict.fromkeys(re.findall(r'(?<![a-z])(?:ab(?:[ _-]?body)?|bibo\+?|gen[ _-]?3|tf3|tre|rue|yab\+?|vanilla|eve|freyja(?:af)?)(?![a-z])',str(s),re.I)))

def _package_id(row):
    # Include every mapping, content hash and option. Exclude local names,
    # stars, presets and choices once the original fingerprint is recorded.
    content={k:row.get(k) for k in ('format','name','version','author','description','groups','base','media')}
    return hashlib.sha256(json.dumps(content,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()

def _expand_body_options(row,tmp,previous):
    """Explicit reimport of a body whose older copy skipped optional groups."""
    n=row.get('previous_group_count',0)
    if not n or row.get('kinds')!=['body'] or row.get('format')!='PMP':return None
    original=[{k:v for k,v in g.items() if k!='source_order'} for g in row['groups'][:n]]
    digest=_package_id(dict(row,groups=original))
    for old in previous:
        if (old.get('pen') or old.get('package_id')!=digest or old['groups']!=original or
            old['kinds']!=['body'] or not any('暂不支持选项组' in s for s in old.get('notes',()))):continue
        # Reuse existing content only after comparison. Publish info.json at
        # the end so a failed import cannot replace the previous selection.
        dst=folder(old['id'])
        add=[];size=0
        for src in tmp.iterdir():
            target=no_links(dst/src.name,home())
            size+=src.stat().st_size
            if target.exists():
                with target.open('rb') as f:
                    if hashlib.file_digest(f,'sha256').hexdigest()!=src.stem:
                        raise ValueError('已有体型资源与文件名不符，已保留原记录。请检查本地资源库。')
            else:add.append((src,target))
        expanded=dict(old,groups=row['groups'],package_id=row['package_id'],notes=row.get('notes',[]),
                      revision=old.get('revision',0)+1,bytes=size,previous_group_count=n)
        moved=[]
        try:
            for src,target in add:
                src.rename(target);moved.append((src,target))
            _save(dst,expanded)
        except BaseException:
            for src,target in reversed(moved):target.rename(src)
            raise
        pen._changed([old['id']])
        return expanded
    return None

def _existing_package(row,tmp):
    digest=row['package_id']=_package_id(row)
    previous=entries(brief=True)
    for old in previous:
        if old.get('pen') or old.get('format')!=row['format']:continue
        if (old.get('package_id') or _package_id(old))!=digest:continue
        # Do not reuse stale metadata if any of its content is damaged.
        try:
            for src in tmp.iterdir():
                dst=blob(old['id'],src.name)
                if dst.stat().st_size!=src.stat().st_size:break
                with dst.open('rb') as stream:
                    if hashlib.file_digest(stream,'sha256').hexdigest()!=src.stem:break
            else:
                if old.get('motion_hidden') and 'motion' in row['kinds']:
                    old.pop('motion_hidden')
                    update(old)
                return old
        except (OSError,ValueError):continue
    return _expand_body_options(row,tmp,previous)

@contextmanager
def transaction(name):
    with _lock:
        h=home();h.mkdir(parents=True,exist_ok=True)
        uid=secrets.randbelow(2**31-MOTION_MIN)+MOTION_MIN
        while folder(uid).exists() or pen.occupied(uid):uid=secrets.randbelow(2**31-MOTION_MIN)+MOTION_MIN
        tmp=Path(tempfile.mkdtemp(dir=h,prefix='.import-'))
        row=dict(id=uid,created=time.time(),name=name[:160],format='',author='',description='',kinds=[],revision=1,
            groups=[],base={},settings={},star=False,parts=[],media={},enable=dict(body=True,face=True,camera=True,audio=True,foot=True,stationary=False),offset=0.,height=0.)
        total=0
        def put(data,suffix):
            nonlocal total
            if len(data)>LIMIT:raise ValueError('单个资源超过 512 MB')
            key=hashlib.sha256(data).hexdigest()+suffix
            if not (tmp/key).exists():
                total+=len(data)
                if total>TOTAL:raise ValueError('导入内容超过 6 GB')
                (tmp/key).write_bytes(data)
            return key
        try:
            yield row,put
            archive=row['format'] in ('PMP','TTMP','TTMP2')
            if archive and 'motion' in row['kinds']:
                from r5_pap import probe
                def check_header(key):
                    if not re.fullmatch(r'[0-9a-f]{64}\.pap',key):return 'invalid'
                    return probe(tmp/key)
                roles.classify(row,probe=check_header)
            if not row['kinds']:
                facets=row.get('facets',[])
                if 'broken' in facets:raise ValueError('人物 PAP 文件头损坏或不兼容。请核对源文件。')
                if facets:
                    topic='、'.join(roles.TITLES[k] for k in facets)
                    example=next(iter(row.get('class_samples',{}).values()),'')
                    detail=('\n包内映射示例  '+example[:210]) if example else ''
                    raise ValueError('已识别为「'+topic+'」。此包不含可独立试用的人物动作、服装或身体资源。'+detail)
                raise ValueError('未发现可用的动作、装备或身体文件。请选择一个 MOD 包或含配布文件的目录。')
            _classify(row)
            if archive:
                existing=_existing_package(row,tmp)
                if existing is not None:
                    row.clear();row.update(existing)
                    return
            row['bytes']=total;_save(tmp,row);tmp.rename(folder(uid))
        finally:
            if tmp.exists():shutil.rmtree(tmp)

def _attachment(path):
    path=Path(path)
    if path.suffix.lower() not in MEDIA or not path.is_file() or path.stat().st_size>LIMIT:
        raise ValueError('请选本地 VMD、XCP、POSE、PAP 或音乐文件，单个文件不超过 512 MB')
    if path.suffix.lower()=='.xcp' and path.stat().st_size>8+32*108002:
        raise ValueError('XCP 镜头文件过大，最长支持一小时。')
    return path.read_bytes()

def _readme(r,data):
    if len(data)>2*1024*1024:return
    for enc in ('utf-8-sig','utf-16','gb18030','cp932'):
        try:txt=data.decode(enc);break
        except UnicodeError:continue
    else:return
    r['description']=txt[:12000]
    a=re.search(r'(?im)^\s*(?:动作|動作|作者|motion|author)\s*[：:]\s*(.{1,100})$',txt)
    if a:r['author']=a[1].strip()

def media_role(data,ext):
    if ext=='.xcp':
        from r5_xcp import Xcp
        Xcp(data);return 'camera'
    if ext=='.vmd':
        from r5_vmd import Vmd
        v=Vmd(data)
        return 'motion' if v.bones else 'camera' if v.cameras else 'face'
    if ext=='.pose':
        from r5_vmd import read_pose
        read_pose(data);return 'motion'
    if ext=='.pap':
        from r5_pap import pap_header
        pap_header(data);return 'motion'
    return 'audio'

def attach(row,role,path):
    b=_attachment(path);ext=Path(path).suffix.lower()
    allowed={'audio':AUDIO,'camera':{'.vmd','.xcp'},'face':{'.vmd'}}
    if ext not in allowed.get(role,()):
        raise ValueError('配套文件类型不符')
    if ext=='.xcp':media_role(b,ext)
    if ext=='.vmd':
        from r5_vmd import Vmd
        v=Vmd(b)
        if role=='camera' and not v.cameras or role=='face' and not (v.morphs or v.bones):raise ValueError('VMD 没有对应轨道')
    k=hashlib.sha256(b).hexdigest()+ext
    p=no_links(folder(row['id'])/k,home())
    if row.get('pen'):p.parent.mkdir(parents=True,exist_ok=True)
    if not p.exists():p.write_bytes(b)
    row['media'][role]=[k,Path(path).name];row['enable'][role]=True

def _media(r,put,files,first=''):
    # Prefer the selected motion and same-name sidecars. Multi-dancer folders
    # remain importable one motion at a time. Never concatenate two dances.
    files=sorted(files,key=lambda x:(x[0]!=first,Path(x[0]).stem.lower() not in ('motion','动作','動作'),x[0]))
    for name,read in files:
        ext=Path(name).suffix.lower()
        if ext=='.txt':
            if re.search('read.?me|说明|規約|必读',name,re.I):_readme(r,read())
            continue
        if ext not in MEDIA:continue
        if ext in AUDIO and 'audio'in r['media']:continue
        try:
            data=read();role=media_role(data,ext)
        except Exception:
            if name==first or not first:raise
            continue
        if role in r['media']:continue
        r['media'][role]=[put(data,ext),Path(name).name]
        if role=='motion' or not r['format']:r['format']=FORMATS.get(ext,'')
    if not any(x in r['media'] for x in ('motion','face','camera')):raise ValueError('没有人物动作或镜头文件')
    r['kinds']=['motion']
    if not r['format']:r['format']='VMD'

def _pack(r,put,refs,getbytes,ext,*,link=None,catalog=None,probe=None,archive=None):
    # refs are indexed by normalized *archive* path; never extract by path.
    def read(name):
        key=safe(name)
        if key not in refs:raise ValueError('包内找不到文件 '+key[:200])
        data=getbytes(key)
        if len(data)>LIMIT:raise ValueError('单个文件太大')
        return data
    def meta(obj):
        r['name']=str(obj.get('Name') or r['name'])[:160]
        r['author']=str(obj.get('Author') or '')[:160];r['version']=str(obj.get('Version') or '')[:80]
        r['description']=str(obj.get('Description') or '')[:12000]
    def group(obj,opts,multi,default,**extra):
        if len(opts)>512:raise ValueError('这个 MOD 的选项过多')
        if not opts and not extra:return
        r['groups'].append(dict(name=str(obj.get('Name',obj.get('GroupName','款式')))[:160],
            desc=str(obj.get('Description',''))[:1000],options=opts,multi=multi,default=default,priority=int(obj.get('Priority',0)),**extra))
    allpaths=set()
    def collect(files):
        allpaths.update(files);return files
    metas=sorted((k for k in refs if k.split('/')[-1]=='meta.json'),key=len)
    mpd=next((k for k in refs if k.endswith('.mpd')),None)
    if metas:
        r['format']='PMP';prefix=metas[0][:-9];package=read_json(read(metas[0]));meta(package)
        if len(metas)>1:raise ValueError('包含多个 MOD，请解压后分别导入各自的文件夹')
        saved={}
        def convert(o):
            files={}
            for virtual,actual in (o.get('Files') or {}).items():
                v=safe(virtual);suffix=Path(v).suffix.lower()
                allpaths.add(v)
                if suffix not in MODELS:continue
                key=prefix+safe(actual)
                if (key,suffix) not in saved:
                    saved[key,suffix]=link(key,suffix) if link else put(read(key),suffix)
                files[v]=saved[key,suffix]
            for v,to in (o.get('FileSwaps') or {}).items():
                if Path(v).suffix.lower() in MODELS:files[safe(v)]='>'+safe(to)
                elif link:allpaths.add(safe(v))
            return dict(name=str(o.get('Name',''))[:160],desc=str(o.get('Description',''))[:1000],
                priority=int(o.get('Priority',0)),files=collect(files),edits=o.get('Manipulations') or [])
        default=prefix+'default_mod.json'
        if link and 'DefaultData' in package:r['base']=convert(package.get('DefaultData') or {})
        elif default in refs:r['base']=convert(read_json(read(default)))
        elif package.get('DefaultData'):r['base']=convert(package['DefaultData'])
        groups=list(package.get('Groups') or [])
        for key in ([] if link and 'Groups' in package else sorted(refs)):
            if not key.startswith(prefix) or not re.fullmatch(r'group_[^/]+\.json',key[len(prefix):]):continue
            groups.append(read_json(read(key)))
        extra_groups=[]
        def remember(position,extra=False):
            created=r['groups'][-1]
            created['source_order']=position
            if extra:extra_groups.append(r['groups'].pop())
        for pos,g in enumerate(groups):
            if g.get('Type')=='Combining':
                containers=g.get('Containers') or []
                buttons=g.get('Options') or []
                default_mask=int(g.get('DefaultSettings',0))
                title=str(g.get('Name') or '未命名')[:160]
                if (not 1<=len(buttons)<=8 or len(containers)!=1<<len(buttons) or
                        not 0<=default_mask<len(containers) or g.get('Condition') or
                        any(o.get('Condition') for o in buttons)):
                    r.setdefault('notes',[]).append('暂未应用条件或结构不完整的组合选项 '+title)
                    continue
                suffixes={Path(k).suffix.lower() for c in containers for typ in ('Files','FileSwaps') for k in (c.get(typ) or {})}
                ops={m.get('Type') for c in containers for m in c.get('Manipulations') or []}
                if suffixes and suffixes<={'.phyb'} and not ops:
                    msg='离线预览不模拟游戏物理碰撞，已跳过纯物理选项。'
                    if msg not in r.setdefault('notes',[]):r['notes'].append(msg)
                    continue
                if not suffixes.intersection(MODELS) and not ops.intersection({'Shp','Imc','Eqp','Eqdp','Rsp'}):
                    r.setdefault('notes',[]).append('暂不支持选项组 '+title+' (Combining)')
                    continue
                choices=[dict(name=str(o.get('Name',''))[:160],desc=str(o.get('Description',''))[:1000]) for o in buttons]
                group(g,choices,True,default_mask,containers=[convert(c) for c in containers])
                remember(pos,True)
                continue
            if g.get('Type')=='Imc':
                parsed=_imc_group(g)
                if parsed is not None:
                    opts,imc=parsed
                    group(g,opts,True,int(g.get('DefaultSettings',0)),imc=imc)
                    remember(pos,(g.get('Identifier') or {}).get('EquipSlot')=='Hands')
                    continue
            multi=g.get('Type')=='Multi'
            if g.get('Type','Single') not in ('Single','Multi'):
                r.setdefault('notes',[]).append('暂不支持选项组 '+str(g.get('Name',''))+' ('+str(g['Type'])+')');continue
            group(g,[convert(o) for o in g.get('Options',[])],multi,int(g.get('DefaultSettings',0)))
            if g.get('Options'):remember(pos)
        r['groups'].sort(key=lambda x:x['priority'])
        # Keep r5.3 option numbers stable for saved outfits. Application order
        # remains the package's priority, then the original order in the mod.
        if extra_groups:
            r['previous_group_count']=len(r['groups'])
            r['groups'].extend(extra_groups)
        else:
            for g in r['groups']:g.pop('source_order',None)
        # Prefer the author's clothed base on first import when available.
        for i,g in enumerate(r['groups']):
            if g['name'].lower().startswith('sfw ') and 'toggle' in g['name'].lower() and len(g['options'])>1 and not g['multi']:
                r['settings'][str(i)]=next((j for j,o in enumerate(g['options']) if o['name'].lower() in ('sfw s','auto tail','autotail')),1)
        r['initial']=r['settings'].copy()
    elif mpd:
        r['format']='TTMP2' if ext not in ('.ttmp','.rar') else 'TTMP'
        name=next(k for k in refs if k.endswith('.mpl'))
        data=read(name).decode('utf-8-sig')
        try:m=json.loads(data)
        except json.JSONDecodeError:m={'SimpleModsList':[json.loads(l) for l in data.splitlines() if l.lstrip().startswith('{')]}
        if isinstance(m,list):m={'SimpleModsList':m}
        if 'FullPath' in m:m={'SimpleModsList':[m]}
        meta(m)
        from r5_ttmp import block_source
        with block_source(mpd,m,getbytes,archive) as (source,large):
            saved={};packed={}
            if large:r['packed_textures']=True
            def tconvert(rows):
                out={}
                for x in rows or []:
                    if not x.get('FullPath'):continue
                    v=safe(x['FullPath']);suffix=Path(v).suffix
                    if suffix not in MODELS:continue
                    off,size=int(x['ModOffset']),int(x['ModSize'])
                    ref=(off,size,suffix)
                    if ref not in saved:
                        try:
                            if large and suffix=='.tex':
                                from r5_ttmp import packed_key
                                saved[ref]=packed_key(source,off,size,put,packed)
                            else:saved[ref]=put(sqread(source,off,size),suffix)
                        except (EOFError,ValueError,NotImplementedError,struct.error,zlib.error) as error:
                            raise ValueError('无法解包 '+v+'。'+str(error)) from error
                    out[v]=saved[ref]
                return collect(out)
            r['base']={'files':tconvert(m.get('SimpleModsList'))}
            for page in m.get('ModPackPages') or []:
                for g in page.get('ModGroups') or []:
                    multi=g.get('SelectionType')=='Multi';default=0;opts=[]
                    for j,o in enumerate(g.get('OptionList') or []):
                        opts.append(dict(name=o.get('Name') or str(j+1),files=tconvert(o.get('ModsJsons'))))
                        if o.get('IsChecked'):default=(default|1<<j) if multi else j
                    group(g,opts,multi,default)
    else:
        media=[(k,lambda key=k:read(key)) for k in refs if Path(k).suffix in MEDIA]
        if media:return _media(r,put,media)
        raise ValueError('没有找到 meta.json、TTMPL.mpl 或动作文件，请检查压缩包。')
    slots=roles.classify(r,allpaths,probe=probe)
    if any(p.endswith('.meta') for p in allpaths):r.setdefault('notes',[]).append('旧版 .meta 变体未转换，优先使用已升级的 PMP。')
    for model,slot in sorted((a,b) for a,b in slots if b):
        if model==0:
            r['parts'].append(roles.base_part(slot))
            continue
        items=(catalog or matching_items)(model,slot)
        if items:r['parts'].append(dict(model=model,slot=slot,items=items,chosen=items[0]['item_id']))
    if not r['parts'] and 'gear' in r['kinds']:
        r.setdefault('notes',[]).append('请在款式窗口指定对应的原版装备编号。')
    r['fit']=fit_tags(r['name']+' '+r['description'][:300])

def wardrobe_imports(source):
    """One unpacked MOD or a folder of independently packaged MODs.

    A failed sibling is reported by name without rolling back a valid one.
    Only pick direct children. Never descend into another Penumbra library.
    """
    path=Path(source).resolve(strict=True)
    if path.is_dir():
        children=sorted(path.iterdir(),key=lambda p:p.name.casefold())
        loose=any(f.name.casefold() in ('meta.json','ttmpl.mpl') for f in children)
        packages=[f for f in children if f.suffix.casefold() in ('.pmp','.ttmp','.ttmp2') and f.is_file()]
        if packages and not loose:
            for f in packages:
                try:
                    no_links(f,path)
                    row=import_path(f)
                except Exception as exc:
                    yield None,f.name+' · '+str(exc)[:350]
                else:yield row,None
            return
    yield import_path(path),None

def import_group(source):
    """A pure pose set becomes one named entry per file, not an arbitrary first pose."""
    path=Path(source).resolve(strict=True)
    def poses(names,read):
        selected=[n for n in names if n.lower().endswith('.pose')]
        if not selected or any(n.lower().endswith(('.vmd','.pap','.pmp','.ttmp','.ttmp2','meta.json','ttmpl.mpl'))for n in names):return
        if len(selected)>1024:raise ValueError('姿势数量超过 1024 个，请分批导入。')
        for n in selected:
            try:
                key=safe(n)
                with transaction(Path(n).stem) as (r,put):
                    data=read(n)
                    _media(r,put,[(n,lambda:data)],n)
                    obj=read_json(data)
                    if isinstance(obj.get('Author'),str):r['author']=obj['Author'][:160]
                    r['description']=str(obj.get('Description') or '')[:12000]
                    r['origin_file']=Path(n).name
                yield r,None
            except Exception as exc:yield None,Path(n).name+' · '+str(exc)
    found=False
    if path.is_dir():
        refs={}
        for f in path.rglob('*'):
            if not f.is_file():continue
            no_links(f,path)
            if len(refs)>=50000:raise ValueError('文件过多，请选择配布文件所在的子目录。')
            refs[f.relative_to(path).as_posix()]=f
        # Distributed dances often arrive as a single packaged MOD with
        # external credits, music and a separate XCP camera file.
        packages=[v for v in refs.values() if v.suffix.lower() in ('.pmp','.ttmp','.ttmp2')]
        if packages and not any(v.name.lower() in ('meta.json','ttmpl.mpl') or v.suffix.lower() in ('.pap','.pose','.vmd') for v in refs.values()):
            if len(packages)>1:
                raise ValueError('文件夹内有多个 MOD，请用「导入文件」单独选择要导入的动作包。')
            package=packages[0]
            audio=[v for v in refs.values() if v.parent==package.parent and v.suffix.lower() in AUDIO]
            cameras=[v for v in refs.values() if v.parent==package.parent and v.suffix.lower()=='.xcp']
            yield import_path(package,companions={'audio':audio,'camera':cameras}),None
            return
        for r in poses(refs,lambda n:_attachment(refs[n])):
            found=True;yield r
    elif path.suffix.lower() in ('.zip','.rar') and zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            files=[v for v in archive.infolist() if not v.is_dir()]
            if len(files)>50000 or sum(v.file_size for v in files)>TOTAL:raise ValueError('压缩包过大。')
            def read(n):
                if archive.getinfo(n).file_size>16*1024**2:raise ValueError('姿势文件太大')
                return archive.read(n)
            for r in poses([v.filename for v in files],read):
                found=True;yield r
    if not found:yield import_path(source),None

def import_path(source,*,companions=None):
    p=Path(source).resolve(strict=True);ext=p.suffix.lower()
    loose=p.is_file() and ext in FORMATS
    label=p.parent.name if loose and p.stem.lower() in ('motion','动作','動作') else p.stem if p.is_file() else p.name
    with transaction(label) as (r,put):
        if loose:
            if ext=='.pose':
                obj=read_json(_attachment(p))
                if isinstance(obj.get('Author'),str):r['author']=obj['Author'][:160]
                r['description']=str(obj.get('Description') or '')[:12000]
            files=[(p.name,lambda:_attachment(p))]
            if ext=='.vmd':
                for f in p.parent.iterdir():
                    if not f.is_file() or f==p or f.is_symlink():continue
                    suf=f.suffix.lower()
                    if suf=='.txt' and re.search(r'read.?me|说明|必读',f.name,re.I) or suf=='.vmd' and re.search(r'cam|カメラ|镜头|鏡頭|face|facial|表情|モーフ',f.name,re.I):
                        files.append((f.name,lambda n=f:_attachment(n)))
                audio=[f for f in p.parent.iterdir() if f.is_file() and not f.is_symlink() and f.suffix.lower() in AUDIO]
                for f in audio:
                    if len(audio)==1 or f.stem==p.stem:files.append((f.name,lambda n=f:_attachment(n)))
            _media(r,put,files,p.name)
        elif p.is_dir():
            refs={}
            for f in p.rglob('*'):
                if not f.is_file():continue
                no_links(f,p)
                if f.stat().st_size>TOTAL or len(refs)>50000:raise ValueError('目录过大，请选择单个包')
                refs[safe(f.relative_to(p))]=f
            def read(key,out=None):
                if out is not None:
                    with refs[key].open('rb') as fp:shutil.copyfileobj(fp,out)
                else:
                    if refs[key].stat().st_size>LIMIT:raise ValueError('源文件太大')
                    return refs[key].read_bytes()
            _pack(r,put,refs,read,ext)
        elif not zipfile.is_zipfile(p) and ext in ('.ttmp','.ttmp2','.rar'):
            # First-generation TexTools is a RAR containing two fixed streams.
            import subprocess
            tar=Path(os.environ.get('SystemRoot','C:/Windows'))/'System32/tar.exe'
            if not tar.is_file():raise ValueError('请先解压到单独文件夹，再导入该文件夹。')
            def unpack(key,out=None):
                with subprocess.Popen([str(tar),'-xOf',str(p),{'ttmpl.mpl':'TTMPL.mpl','ttmpd.mpd':'TTMPD.mpd'}[key]],
                       stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW) as child:
                    stream=io.BytesIO() if out is None else out
                    try:
                        while True:
                            chunk=child.stdout.read(1024*1024)
                            if not chunk:break
                            stream.write(chunk)
                            if stream.tell()>(TOTAL if out is not None else 20*1024**2):raise ValueError('数据超出导入大小限制')
                    finally:
                        child.stdout.close()
                        if child.poll() is None and stream.tell()>TOTAL:child.kill()
                    if child.wait() or not stream.tell():raise ValueError('无法读取旧包，请用解压工具解压后再导入。')
                    if out is None:return stream.getvalue()
            _pack(r,put,{'ttmpd.mpd','ttmpl.mpl'},unpack,'.ttmp')
        else:
            with zipfile.ZipFile(p) as z:
                names=[f for f in z.infolist() if not f.is_dir()]
                if len(names)>50000 or sum(f.file_size for f in names)>TOTAL:raise ValueError('压缩包超过导入限制')
                refs={safe(f.filename):f for f in names}
                if len(refs)!=len(names):raise ValueError('压缩包有重名路径')
                def read(key,out=None):
                    if out is not None:
                        with z.open(refs[key]) as fp:shutil.copyfileobj(fp,out)
                    else:
                        if refs[key].file_size>LIMIT:raise ValueError('单个资源太大')
                        return z.read(refs[key])
                packs=[k for k in refs if k.endswith(('.pmp','.ttmp','.ttmp2'))]
                if packs:
                    if len(packs)>1:raise ValueError('压缩包内有多个 MOD，请分别选择要导入的包。')
                    with tempfile.TemporaryDirectory(dir=home()) as temp:
                        nested=Path(temp)/('pack'+Path(packs[0]).suffix)
                        with nested.open('wb') as out:read(packs[0],out)
                        with zipfile.ZipFile(nested) as zz:
                            nn=[f for f in zz.infolist() if not f.is_dir()]
                            if len(nn)>50000 or sum(f.file_size for f in nn)>TOTAL:raise ValueError('内层压缩包过大')
                            refs={safe(f.filename):f for f in nn};z=zz
                            _pack(r,put,refs,read,nested.suffix,archive=(z,refs))
                else:_pack(r,put,refs,read,ext,archive=(z,refs))
        if companions and 'motion' in r['kinds']:
            for role,title in (('camera','镜头'),('audio','音乐')):
                choices=companions.get(role,[])
                if not choices:continue
                if len(choices)>1:
                    r.setdefault('notes',[]).append('有多份'+title+'，请在「动作设置」中选择。')
                    continue
                f=choices[0];suffix=f.suffix.lower()
                if f.parent!=p.parent or suffix not in ({'.xcp'} if role=='camera' else AUDIO):continue
                try:
                    no_links(f,p.parent)
                    data=_attachment(f)
                    if media_role(data,suffix)!=role:raise ValueError('配套文件类型不符。')
                except (OSError,ValueError) as exc:
                    r.setdefault('notes',[]).append('已跳过配套'+title+'，可在「动作设置」中另选。'+str(exc)[:140])
                    continue
                r['media'][role]=[put(data,suffix),f.name]
    return r
