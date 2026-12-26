"""Read-only access to installed Penumbra mod directories.

Only this application's local SQLite index may be written. No game setting,
plugin configuration or file inside a linked directory is ever modified.
"""
from collections import defaultdict
from contextlib import contextmanager, closing
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import time

from app_paths import paths, no_links
import r5_categories as roles

generation=0
_versions={}

def _changed(ids):
    global generation
    if not ids:return
    generation+=1
    for uid in ids:_versions[uid]=generation

def version(state):
    """A rescan should only invalidate outfits using an affected linked asset."""
    from r5_layers import active
    ids=[s['id'] for s in active(state.get('body_mod'))]
    ids.extend(v['mod']['id'] for v in state.get('equipment',{}).values() if v.get('mod'))
    return max((_versions.get(uid,0) for uid in ids),default=0)

_BITS={'gear':1,'body':2,'motion':4}
_JSON_LIMIT=32*1024*1024
_GROUP=re.compile(r'group_[^/]+\.json',re.I)
_SCHEMA="""CREATE TABLE IF NOT EXISTS links(
 uid INTEGER PRIMARY KEY, pathkey TEXT UNIQUE NOT NULL, parent TEXT NOT NULL,
 root TEXT NOT NULL, identity TEXT NOT NULL, stamp TEXT NOT NULL,
 flags INTEGER NOT NULL, hidden INTEGER NOT NULL DEFAULT 0,
 error TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL, data TEXT NOT NULL)"""
class Cancelled(Exception):pass

def database():
    p=paths()
    return no_links(p.user/'Pen关联.sqlite',p.root)

@contextmanager
def _db(write=False):
    path=database()
    if not write and not path.is_file():
        yield None
        return
    try:
        if write:path.parent.mkdir(exist_ok=True,parents=True)
        with closing(sqlite3.connect(path.as_uri()+('?mode=rwc' if write else '?mode=ro'),uri=True,timeout=8)) as conn:
            conn.row_factory=sqlite3.Row
            with conn:
                if write:
                    conn.execute(_SCHEMA)
                    conn.execute("""CREATE TABLE IF NOT EXISTS pen_catalog(
                        pathkey TEXT PRIMARY KEY, parent TEXT NOT NULL, root TEXT NOT NULL, folder TEXT NOT NULL,
                        broken INTEGER NOT NULL DEFAULT 0, summary TEXT NOT NULL)""")
                    conn.execute('CREATE INDEX IF NOT EXISTS root_filter ON links(parent)')
                    conn.execute('BEGIN IMMEDIATE')
                yield conn
    except sqlite3.Error as e:
        raise ValueError('读取或写入 Pen 关联索引失败。请检查本地用户数据目录。'+str(e)) from e

def _dump(obj):
    return json.dumps(obj,ensure_ascii=False,separators=(',',':'),allow_nan=False)

def _decode(rec,key='data'):
    obj=json.loads(rec[key])
    if not obj.get('pen') or obj['id']!=rec['uid']:
        raise ValueError('Pen 关联索引与资源编号不一致。')
    obj['pen']['error']=rec['error']
    if key=='data':roles.adapt(obj)
    return obj

def occupied(uid):
    with _db() as db:
        return db is not None and db.execute('SELECT 1 FROM links WHERE uid=?',(uid,)).fetchone() is not None

def get(uid):
    with _db() as db:
        rec=db.execute('SELECT uid,data,error,flags FROM links WHERE uid=? AND hidden=0',(uid,)).fetchone() if db is not None else None
        if rec is None:raise ValueError('本地资源不存在或已移除，请重新选择。')
        row=_decode(rec)
        if not rec['flags']:
            # Resolve an old outfit's ID without reviving stale resources.
            row.update(kinds=[],parts=[])
            row['pen']['error']='此关联已重新分类，当前没有可试用的资源。'
        return row

def entries(kind=None,*,brief=False):
    # A damaged optional index must not prevent access to the copied library.
    try:
        with _db() as db:
            if db is None:return []
            key='summary' if brief else 'data'
            mask=7 if kind is None else _BITS.get(kind,0)
            # An older index may still mark standalone e0000 garments as
            # bodies. Reclassify in memory until the next explicit refresh.
            if kind=='gear':mask|=_BITS['body']
            rows=[]
            for item in db.execute('SELECT uid,error,'+key+' FROM links WHERE hidden=0 AND (flags & ?) != 0',(mask,)):
                try:
                    obj=_decode(item,key)
                    if brief and obj.get('class_version')!=roles.VERSION:
                        full=db.execute('SELECT uid,error,data FROM links WHERE uid=?',(item['uid'],)).fetchone()
                        obj=_summary(_decode(full))
                    if obj['kinds'] and (kind is None or kind in obj['kinds']):rows.append(obj)
                except (ValueError,KeyError,TypeError,IndexError):continue
            return rows
    except (OSError,ValueError):return []

def _has_catalog(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pen_catalog'").fetchone())

def roots():
    with _db() as db:
        if db is None:return []
        extras=" UNION ALL SELECT parent,root,broken,0 FROM pen_catalog" if _has_catalog(db) else ''
        query="""SELECT max(root) AS root,sum(active) AS n,sum(issue) AS issues,count(*) AS total FROM (
                 SELECT parent,root,CASE WHEN error<>'' THEN 1 ELSE 0 END AS issue,1 AS active
                 FROM links WHERE hidden=0 AND flags<>0"""+extras+") GROUP BY parent ORDER BY root COLLATE NOCASE"
        return [dict(r) for r in db.execute(query)]

def _needs_style(row):
    from r5_store import needs_motion_style
    return needs_motion_style(row)

def _summary(row):
    fields=('id','name','author','description','version','format','star','parts','kinds','created','revision','bytes',
            'motion_hidden','facets','riding','class_version','class_hints','class_samples')
    brief={key:row[key] for key in fields if key in row}
    brief['description']=row.get('description','')[:500]
    brief['pen']={k:row['pen'][k] for k in ('folder','root','error') if k in row['pen']}
    brief['pen_brief']=len(row['groups'])
    brief['needs_style']=_needs_style(row)
    return brief

def _serial(row):
    return _dump(_summary(row)),_dump(row)

def _catalog_record(db,path,root,summary,broken=False):
    # Skipped targets remain inspectable, without a playable or wearable ID.
    key=_key(path)
    db.execute("""INSERT OR REPLACE INTO pen_catalog(pathkey,parent,root,folder,broken,summary)
                  VALUES(?,?,?,?,?,?)""",(key,_key(root),str(root),str(path),int(broken),_dump(summary)))

def catalog():
    """Read the current categories, including items that have no preview."""
    records=[]
    for row in entries(brief=True):
        link=row['pen']
        faults=link.get('error','')
        topics=[k for k in row.get('facets',()) if not (k=='motion' and row.get('motion_hidden'))]
        if not topics:continue
        records.append(dict(id=row['id'],name=row['name'],folder=link['folder'],root=link['root'],
                facets=topics,examples=row.get('class_samples',{}),hints=row.get('class_hints',()),
                error=faults,riding=row.get('riding',False),needs_style=row.get('needs_style',False)))
    with _db() as db:
        if db is not None and _has_catalog(db):
            for item in db.execute('SELECT folder,root,summary FROM pen_catalog'):
                try:
                    info=json.loads(item['summary'])
                    records.append(dict(info,folder=item['folder'],root=item['root']))
                except (ValueError,TypeError):continue
    return sorted(records,key=lambda r:(r['name'].casefold(),r['folder'].casefold()))

def update(row):
    if 'pen_brief' in row:raise ValueError('请从完整的关联条目编辑资料。')
    with _db(True) as db:
        rec=db.execute('SELECT data FROM links WHERE uid=? AND hidden=0',(row['id'],)).fetchone()
        if not rec:raise ValueError('关联已移除，请重新打开资源列表。')
        stored=json.loads(rec[0])
        if stored['revision']!=row['revision']:raise ValueError('关联已更新，请重新选择当前条目。')
        copy=dict(row,pen=stored['pen'],revision=stored['revision']+1)
        db.execute('UPDATE links SET summary=?,data=?,flags=? WHERE uid=?',
                   (*_serial(copy),sum(_BITS[k] for k in copy['kinds']),copy['id']))
    row['revision']=copy['revision']

def hide(uid):
    with _db(True) as db:
        cur=db.execute('UPDATE links SET hidden=1 WHERE uid=? AND hidden=0',(uid,))
        if not cur.rowcount:raise ValueError('此关联已移除。')
    _changed([uid])

def _key(p):return os.path.normcase(os.path.normpath(str(p)))

def disconnect(root,used=()):
    with _db(True) as db:
        ids={r[0] for r in db.execute('SELECT uid FROM links WHERE parent=? AND hidden=0',(_key(root),))}
        if ids.intersection(used):raise ValueError('该目录有正在穿着或播放的条目，请先换下或停止播放，再取消关联。')
        db.execute('UPDATE links SET hidden=2 WHERE parent=? AND hidden=0',(_key(root),))
        db.execute('DELETE FROM pen_catalog WHERE parent=?',(_key(root),))
    _changed(ids)
    return len(ids)

def _links(s):
    return stat.S_ISLNK(s.st_mode) or bool(getattr(s,'st_file_attributes',0)&0x400)

def _folder(path):
    # No UNC/device paths, symlinked ancestors or filesystem indirection.
    path=Path(path)
    if not path.is_absolute() or '..' in path.parts or str(path).startswith(('\\\\','//')):
        raise ValueError('请选择本机的 Penumbra MOD 文件夹。')
    if path==Path(path.anchor):raise ValueError('请选择 MOD 文件夹，不要选择整个磁盘。')
    for parent in reversed((path,*path.parents)):
        s=parent.lstat()
        if _links(s):raise ValueError('请直接选择源文件夹，不支持快捷方式、符号链接或目录联接。')
    if not stat.S_ISDIR(s.st_mode):raise ValueError('需要已经解压的文件夹。')
    return path

def _file(root,rel,checked=None):
    from r5_store import safe
    rel=safe(rel)
    if any(os.path.isreserved(x) or x.endswith(('.', ' ')) for x in rel.split('/')):
        raise ValueError('文件路径无效。')
    f=root.joinpath(*rel.split('/'))
    if not f.is_relative_to(root):raise ValueError('只允许读取关联目录中的文件。')
    # Check every component before following it, including again at render time.
    current=root
    for part in rel.split('/')[:-1]:
        current=current/part
        if checked is None or current not in checked:
            s=current.lstat()
            if _links(s) or not stat.S_ISDIR(s.st_mode):raise ValueError('资源子目录不是普通文件夹。')
            if checked is not None:checked.add(current)
    s=f.lstat()
    if _links(s) or not stat.S_ISREG(s.st_mode):raise ValueError('资源不是普通文件。')
    return f,s

def asset(row,key):
    from r5_store import LIMIT
    pen=row['pen']
    if pen.get('error'):raise ValueError('「'+row['name']+'」关联不可用。'+pen['error']+' 请刷新或重新定位 Pen 目录。')
    try:
        rel,size,stamp=pen['files'][key]
        folder=_folder(pen['folder'])
        f,s=_file(folder,rel)
        if s.st_size>LIMIT or (s.st_size,s.st_mtime_ns)!=(size,stamp):
            raise ValueError('文件已经更新')
        return f
    except (ValueError,KeyError,TypeError,OSError) as e:
        raise ValueError('「'+row['name']+'」的关联文件已移动、更新或不可读取。请在衣柜中点「刷新关联」，移动过目录可用「管理」重新定位。') from e

def _discover(start,check,problem):
    # Stop at each mod; do not walk through asset trees or follow aliases.
    stack=[(start,0)]
    visited=0
    while stack:
        check()
        path,depth=stack.pop()
        visited+=1
        if visited>50000:raise ValueError('目录过大，请改选实际存放 MOD 的子目录。')
        try:
            meta=path/'meta.json'
            if meta.is_file():
                yield path
                continue
            if depth>=12:continue
            children=[]
            with os.scandir(path) as it:
                for item in it:
                    if item.name.lower() in {'.git','__macosx','.trash','$recycle.bin','system volume information','__pycache__'}:continue
                    if not item.is_dir(follow_symlinks=False):continue
                    if _links(item.stat(follow_symlinks=False)):continue
                    children.append(Path(item.path))
            stack.extend((child,depth+1) for child in sorted(children,key=lambda v:v.name.lower(),reverse=True))
        except OSError as exc:problem(path,exc)

def _lineup():
    # One read-only query per scan, independent of the number of MOD folders.
    catalog=paths().program/'artifacts/cn-data/catalog.sqlite'
    table=defaultdict(list)
    with closing(sqlite3.connect(catalog.as_uri()+'?immutable=1&mode=ro',uri=True)) as db:
        for model,slot,i,n,d in db.execute("""SELECT model_main & 65535,slot,item_id,name,dye_count
                FROM equipment WHERE slot IN ('Head','Body','Gloves','Legs','Feet')
                ORDER BY model_main >> 16,dye_count DESC,item_id"""):
            table[model,slot].append(dict(item_id=i,name=n,dye_count=d))
    return lambda model,slot:table.get((model,slot),[])

def _uid(db):
    from r5_store import MOTION_MIN,folder
    while True:
        uid=secrets.randbelow(2**31-MOTION_MIN)+MOTION_MIN
        if not folder(uid).exists() and not db.execute('SELECT 1 FROM links WHERE uid=?',(uid,)).fetchone():return uid

def _parse(path,root,catalog,check):
    import r5_store as store
    path=_folder(path)
    refs={'meta.json'}
    with os.scandir(path) as names:
        for ent in names:
            if ent.name.lower()=='default_mod.json' or _GROUP.fullmatch(ent.name):
                refs.add(ent.name.lower())
    if len(refs)>1026:raise ValueError('选项组过多。')
    source={}
    count=0
    fingerprint=hashlib.sha256()
    def read(name):
        nonlocal count
        check()
        f,s=_file(path,name)
        count+=s.st_size
        if count>_JSON_LIMIT:raise ValueError('MOD 的 JSON 文件过大。')
        raw=f.read_bytes()
        if name=='meta.json':
            meta=store.read_json(raw)
            if not isinstance(meta,dict):raise ValueError('meta.json 格式不正确。')
            source.update(meta)
        fingerprint.update(_dump([name,len(raw)]).encode('utf8'));fingerprint.update(raw)
        return raw
    files={};dirs=set()
    def link(relative,suffix):
        check()
        if len(files)>=50000:raise ValueError('单个 MOD 的文件数量过多。')
        try:f,info=_file(path,relative,dirs)
        except FileNotFoundError as exc:raise ValueError('缺少资源 '+relative[:140]) from exc
        if info.st_size>store.LIMIT:raise ValueError('单个资源超过 512 MB。')
        ref=[relative,info.st_size,info.st_mtime_ns]
        data=_dump(ref).encode('utf8')
        key=hashlib.sha256(data).hexdigest()+suffix
        files[key]=ref
        fingerprint.update(data)
        return key
    row=dict(created=time.time(),name=path.name[:160],author='',description='',format='',star=False,
        revision=1,kinds=[],base={},parts=[],groups=[],media={},settings={},offset=0.,height=0.,
        enable=dict(body=True,face=True,camera=True,audio=True,foot=True,stationary=False))
    def probe(key):
        # Read only the PAP header and clip table. Never decode a whole
        # animation, audio track, texture or model on a directory scan.
        from r5_pap import probe as probe_file
        f,_=_file(path,files[key][0],dirs)
        return probe_file(f)
    store._pack(row,None,refs,read,'.pmp',link=link,catalog=catalog,probe=probe)
    fingerprint.update(roles.VERSION.encode('ascii'))
    if any('source_order' in g for g in row['groups']):
        fingerprint.update(b'combined-options-v1')
    store._classify(row)
    # Pen is a storage mode. Keep PMP for the existing motion parser and filters.
    row['format']='PMP'
    row['bytes']=sum(size for _,size,_ in files.values())
    row['pen']=dict(root=str(root),folder=str(path),files=files,
        original={key:row[key]for key in ('name','author','description')})
    ident=str(source.get('Identifier') or '').strip().lower()
    if not ident or not ident.strip('0-{}'):ident=_dump([row['name'],row['author']]).casefold()
    return row,ident,fingerprint.hexdigest()

def _preserve(new,old):
    """Keep local edits and map choices by author names when option order changes."""
    new.update(id=old['id'],created=old['created'],revision=old['revision']+1)
    for k in ('star','height','offset','enable','media','pap','clip','xcp_offset','xcp_scale','xcp_back'):
        if k in old:new[k]=old[k]
    for k,v in old['pen']['original'].items():
        if old[k]!=v:new[k]=old[k]
    for part in new['parts']:
        for previous in old['parts']:
            if (part['model'],part['slot'])==(previous['model'],previous['slot']):
                if any(it['item_id']==previous['chosen']for it in part['items']):part['chosen']=previous['chosen']
    def numbered(items):
        counts=defaultdict(int)
        for i,item in enumerate(items):
            name=item['name']
            key=(name,counts[name])
            counts[name]+=1
            yield key,i,item
    groups={k:(i,g) for k,i,g in numbered(new['groups'])}
    def convert(cfg):
        out={}
        for k,i,g in numbered(old['groups']):
            if str(i) not in cfg or k not in groups:continue
            pos,current=groups[k]
            if current['multi']!=g['multi']:continue
            options={name:j for name,j,_ in numbered(current['options'])}
            n=cfg[str(i)]
            if g['multi']:
                out[str(pos)]=sum(1<<options[name] for name,j,_ in numbered(g['options'])if name in options and n&(1<<j))
            else:
                for name,j,_ in numbered(g['options']):
                    if j==n and name in options:out[str(pos)]=options[name];break
        return out
    new['settings']=convert(old['settings'])
    if 'presets' in old:new['presets']={k:convert(cfg) for k,cfg in old['presets'].items()}

def scan(folders,*,refresh=False,former=None,cancel=None,progress=None):
    """Attach one or more roots. A failed/cancelled scan cannot remove prior data."""
    import r5_store as store
    folders=list(dict.fromkeys(Path(x) for x in folders))
    if not folders:raise ValueError('请先选择 Penumbra 的 MOD 根目录或一个 MOD 文件夹。')
    if former and len(folders)!=1:raise ValueError('请为这个来源选择一个新目录。')
    def check():
        if cancel is not None and cancel.is_set():raise Cancelled()
    result=dict(added=0,updated=0,unchanged=0,skipped=0,broken=0,offline=0,hidden=0,
                size=0,issues=[],first={},counts={'gear':0,'body':0,'motion':0},touched=[],moved=0,needs_style=0,topics={},addons=0)
    def issue(path,e):
        if isinstance(e,json.JSONDecodeError):e=f'JSON 格式不完整，请检查第 {e.lineno} 行第 {e.colno} 列。'
        elif isinstance(e,UnicodeError):e='请检查 MOD 的 JSON 文本编码。'
        result['broken']+=1
        if len(result['issues'])<100:result['issues'].append(str(path)+'  ·  '+str(e)[:260])
    def note(s):
        check()
        if progress:progress(s)
    note('正在检查所选目录…')
    catalog=_lineup()
    seen=set()
    with store._lock, _db(True) as db:
        for selected in folders:
            prior=_key(former or selected)
            roots_before={r['pathkey']:r for r in db.execute('SELECT uid,pathkey,identity,hidden,error FROM links WHERE parent=?',(prior,))}
            def mark(record,message):
                if record['hidden']:return
                if record['error']!=message:
                    db.execute('UPDATE links SET error=? WHERE uid=?',(message,record['uid']))
                    result['touched'].append(record['uid'])
                result['offline']+=1
            try:
                root=_folder(selected)
                if root in (Path.home(),paths().root,paths().program,paths().user,store.home()):
                    raise ValueError('请选择存放 Penumbra MOD 的专用目录。')
                if store.home().is_relative_to(root) or root.is_relative_to(store.home()):
                    raise ValueError('请选择原始 Pen 目录，不能关联幻化柜的本地资源库。')
            except (ValueError,OSError) as exc:
                issue(selected,exc)
                if refresh:
                    for rec in roots_before.values():mark(rec,'找不到源目录。')
                continue
            note('正在查找 meta.json…  '+root.name)
            discovered=list(_discover(root,check,issue))
            if not discovered:
                try:packed=any(f.suffix.casefold() in ('.pmp','.ttmp','.ttmp2') and f.is_file() for f in root.iterdir())
                except OSError:packed=False
                if packed:issue(root,'这里是未解包的 MOD。请在衣柜点「导入文件夹」，关联 Pen 目录只读取已解包的文件。')
                else:issue(root,'没有找到 meta.json。请选择已解压的 MOD 根目录或单个 MOD 目录。')
            if discovered:
                db.execute('DELETE FROM pen_catalog WHERE parent=?',(prior,))
            candidates=defaultdict(list)
            for record in roots_before.values():
                if not record['hidden']:candidates[record['identity']].append(record)
            paths_now={_key(f) for f in discovered}
            relocated=set()
            for number,path in enumerate(discovered,1):
                note(f'正在关联 {number} / {len(discovered)}    {path.name[:60]}')
                key=_key(path)
                if key in seen:continue
                seen.add(key)
                rec=db.execute('SELECT uid,pathkey,parent,root,stamp,identity,hidden,error FROM links WHERE pathkey=?',(key,)).fetchone()
                db.execute('DELETE FROM pen_catalog WHERE pathkey=?',(key,))
                if rec and rec['hidden'] and (refresh or rec['hidden']==1 and root!=path):
                    result['hidden']+=1
                    continue
                try:
                    candidate=_parse(path,root,catalog,check)
                    if candidate:_dump(candidate[0]).encode('utf-8')
                except Cancelled:raise
                except (ValueError,KeyError,TypeError,IndexError,AttributeError,OverflowError,RecursionError,OSError) as exc:
                    issue(path,exc)
                    if rec and not rec['hidden']:mark(rec,'源 MOD 无法完整读取。'+str(exc)[:130])
                    else:_catalog_record(db,path,root,dict(name=path.name,facets=['broken'],error=str(exc)[:260]),True)
                    continue
                row,identity,stamp=candidate
                if not row['kinds']:
                    # Withdraw stale role flags without deleting old user
                    # choices, so a repaired or upgraded MOD keeps its UID.
                    bad=row['facets']==['broken']
                    if bad:issue(path,'人物 PAP 文件头无效，暂时无法读取。')
                    else:result['skipped']+=1
                    _catalog_record(db,path,root,dict(name=row['name'],facets=row['facets'],
                        examples=row['class_samples'],hints=row['class_hints'],
                        error='人物 PAP 文件头无效。' if bad else ''),bad)
                    if rec and not rec['hidden']:
                        old_flags=db.execute('SELECT flags FROM links WHERE uid=?',(rec['uid'],)).fetchone()[0]
                        if old_flags:
                            db.execute("UPDATE links SET flags=0,stamp='',error='' WHERE uid=?",(rec['uid'],))
                            result['touched'].append(rec['uid'])
                    continue
                if not rec:
                    previous=[r for r in candidates.get(identity,[]) if r['pathkey'] not in paths_now and r['uid'] not in relocated]
                    if len(previous)==1:
                        rec=db.execute('SELECT * FROM links WHERE uid=?',(previous[0]['uid'],)).fetchone()
                        relocated.add(rec['uid'])
                        result['moved']+=1
                if rec and rec['parent']!=prior and not former:
                    # Re-dropping a child must not steal it from the broader registered root.
                    old_parent=Path(rec['root'])
                    if root.is_relative_to(old_parent):row['pen']['root']=str(old_parent)
                parent=row['pen']['root']
                unchanged=rec and rec['stamp']==stamp and not rec['hidden'] and not rec['error'] and rec['pathkey']==key and rec['parent']==_key(parent)
                if unchanged:
                    result['unchanged']+=1
                    uid=rec['uid']
                    brief=json.loads(db.execute('SELECT summary FROM links WHERE uid=?',(uid,)).fetchone()[0])
                    row.update(needs_style=brief.get('needs_style',False),motion_hidden=brief.get('motion_hidden',False))
                else:
                    if rec:
                        old=json.loads(db.execute('SELECT data FROM links WHERE uid=?',(rec['uid'],)).fetchone()[0])
                        _preserve(row,old)
                        # Refreshing shared clothing must not restore a removed
                        # motion. Explicitly relinking the MOD itself can restore it.
                        if old.get('motion_hidden') and not rec['hidden'] and 'motion' in row['kinds'] and (refresh or root!=path):
                            if row['kinds']==['motion']:
                                # A previously deleted action may have shared
                                # its old (misclassified) row with a body.
                                db.execute('UPDATE links SET hidden=1 WHERE uid=?',(rec['uid'],))
                                result['hidden']+=1
                                result['touched'].append(rec['uid'])
                                continue
                            row['motion_hidden']=True
                        result['updated']+=1
                    else:
                        row['id']=_uid(db)
                        result['added']+=1
                    uid=row['id']
                    flags=sum(_BITS[k] for k in row['kinds'])
                    db.execute("""INSERT INTO links(uid,pathkey,parent,root,identity,stamp,flags,summary,data)
                                  VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(uid) DO UPDATE SET
                                  pathkey=excluded.pathkey,parent=excluded.parent,root=excluded.root,
                                  identity=excluded.identity,stamp=excluded.stamp,flags=excluded.flags,
                                  hidden=0,error='',summary=excluded.summary,data=excluded.data""",
                               (uid,key,_key(parent),parent,identity,stamp,flags,*_serial(row)))
                    result['touched'].append(uid)
                needs=row['needs_style'] if unchanged else _needs_style(row)
                if needs:result['needs_style']+=1
                for topic in row['facets']:
                    if topic=='motion' and row.get('motion_hidden'):continue
                    result['topics'][topic]=result['topics'].get(topic,0)+1
                for k in row['kinds']:
                    if k=='motion' and row.get('motion_hidden'):continue
                    from r5_layers import is_layer
                    channel='addon' if k=='body' and is_layer(row) else k
                    result['first'].setdefault(channel,uid)
                    if channel=='addon':result['addons']+=1
                    result['counts'][k]+=1
                result['size']+=row['bytes']
            for k,record in roots_before.items():
                if k not in paths_now and record['uid'] not in relocated and not former:
                    mark(record,'源目录中未找到此 MOD。')
        if former and not result['moved'] and _key(former)!=_key(folders[0]):
            raise ValueError('新目录没有与原关联匹配的 MOD。原有关联已保留，请核对选择的目录。')
        check()
    _changed(result['touched'])
    return result
