"""Classify virtual game targets independently of a MOD name or its disk layout."""
from collections import Counter
import re

VERSION='roles-7'
BASE_SLOTS=('Body','Legs','Gloves','Feet')
TITLES={
    'gear':'服装','body':'体型与皮肤','base':'基础衣物','motion':'人物动作',
    'material':'材质扩展','scale':'比例扩展',
    'hair':'发型','face':'脸部与眼睛','ears':'耳朵与尾巴','accessory':'饰品',
    'weapon':'武器与道具','creature':'坐骑与其他模型','rig':'骨架与物理',
    'expression':'表情与口型','effects':'特效与声音','ui':'界面与字体',
    'extra':'其他资源','empty':'无有效映射','broken':'文件异常',
}
CHANNEL={'gear':'gear','body':'body','base':'gear','motion':'motion','material':'addon','scale':'addon'}
_HUMAN=re.compile(r'^chara/human/c[0-9]{4}/')
_MOTION=re.compile(r'^chara/human/c[0-9]{4}/animation/a[0-9]{4}/(?:[^/]+/)*[^/]+\.pap$')
_SKIN=re.compile(r'^chara/human/c[0-9]{4}/obj/body/b[0-9]{4}/(?:model|material|texture)/')
_EQUIP=re.compile(r'^chara/equipment/e([0-9]{4,5})/')
_SLOT=re.compile(r'_(met|top|glv|dwn|sho)(?:[_.]|$)')
_GRAPHICS=('.tex','.atex','.mtrl','.mdl')
_LABELS={'met':'Head','top':'Body','glv':'Gloves','dwn':'Legs','sho':'Feet'}
def riding_path(path):
    return bool(re.search(r'/(?:mt_m[0-9]{4,5}|mount_sp)/',path))

def motion_path(path):
    return bool(_MOTION.fullmatch(path) and '/face/' not in path)
def motion_target(row,path,ref):
    return motion_path(path) and not ref.startswith('>') and ref not in row.get('non_body_paps',())
def enabled(row,files):
    return any(motion_target(row,k,v) for k,v in files.items())
def mappings(row):
    yield row.get('base',{})
    for g in row.get('groups',()):
        yield from g.get('containers',g.get('options',()))
def equipment(path):
    m=_EQUIP.match(path)
    if not m or not path.endswith(_GRAPHICS+('.imc','.meta')):return None
    n=_SLOT.search(path.rsplit('/',1)[-1])
    return int(m[1]),_LABELS[n[1]] if n else None
def human_skin(path):
    return bool(_SKIN.match(path) and path.endswith(_GRAPHICS))
def bpf_texture(path):
    """A virtual texture mapped by the framework's body materials."""
    return path.startswith('chara/better_pubes/') and path.endswith(('.tex','.atex'))

def generic_topic(path):
    """Reserve separate informational categories for unsupported targets."""
    if path.startswith(('ui/','common/font/')):return 'ui'
    if path.startswith('chara/weapon/'):return 'weapon'
    if path.startswith(('chara/monster/','chara/demihuman/')):return 'creature'
    if path.startswith('chara/accessory/'):return 'accessory'
    if _HUMAN.match(path):
        if '/obj/hair/' in path:return 'hair'
        if '/obj/face/' in path:return 'face'
        if '/obj/tail/' in path or '/obj/zear/' in path:return 'ears'
        if path.endswith('.pap') and ('/face/' in path or '/animation/f' in path):return 'expression'
    if path.startswith('chara/common/') and ('eye' in path or 'iris' in path):return 'face'
    if path.endswith(('.sklb','.phyb','.pbd','.skp','.sklp')):return 'rig'
    if path.startswith(('sound/','vfx/')) or path.endswith(('.scd','.avfx','.tmb')):return 'effects'
    return 'extra'

def classify(row,other=(),probe=None):
    """Return independently usable roles and one primary informational group for unhandled assets.

    Inspect the union of choices to index a MOD, then consult the active
    options separately for playback. Never use a folder name as a role hint.
    """
    files=set()
    for entry in mappings(row):
        files.update(entry.get('files',{}).items())
    paths=set(k for k,_ in files)
    paths.update(other)
    roles=[];facets=[];samples={};hints=[];blocked=set(row.get('non_body_paps',()))
    slots=set();base_slots=set();base_refs=set();extras={};seen_paps=set()
    has_skin=has_base=has_action=has_scale=has_model=False
    def sample(key,path):
        if key not in samples or path<samples[key]:samples[key]=path
    from r5_layers import rsp_edits
    for option in mappings(row):
        for edit in rsp_edits(option.get('edits',())):
            has_scale=True
            sample('scale','Rsp / '+edit['SubRace']+' / '+edit['Attribute'])
    for k,v in files:
        if motion_path(k) and not v.startswith('>'):
            if probe and v not in seen_paps:
                status=probe(v)
                if status!='body':blocked.add(v)
                if status=='invalid':sample('broken',k)
                if status=='face':sample('expression',k)
                seen_paps.add(v)
            if v not in blocked:
                has_action=True;sample('motion',k)
        if re.fullmatch(r'chara/xls/charamake/rgsp/[0-9]{1,2}-[01]\.rgsp',k) and not v.startswith('>'):
            has_scale=True;sample('scale',k)
        if human_skin(k):
            has_skin=True;sample('body',k)
            if k.endswith('.mdl'):has_model=True
        pair=equipment(k)
        if not pair:continue
        model,slot=pair
        if model in (0,279,9901,9903) and k.endswith('.mdl'):has_model=True
        if model==0:
            if slot in BASE_SLOTS and k.endswith(_GRAPHICS):
                has_base=True;base_slots.add(slot);sample('base',k)
            if k.endswith('.mdl'):base_refs.add(v)
        elif model not in (9901,9903):
            slots.add(pair)
            if k.endswith('.mdl'):extras.setdefault(pair,set()).add(v)
    if blocked:row['non_body_paps']=sorted(blocked)
    if has_action:roles.append('motion');facets.append('motion')
    if has_action:
        body_paths=(k for k,v in files if motion_target(row,k,v))
        row['riding']=all(riding_path(k) for k in body_paths)
        if row['riding']:hints.append('骑乘姿势。这里只预览人物，部分片段会保持静止，坐骑与联动道具不显示。')
    if has_skin or has_scale:
        roles.append('body')
        if has_skin:
            if has_model:facets.append('body')
            else:facets.append('material');sample('material',samples['body'])
        if has_scale and (not has_model or not has_skin):facets.append('scale')
    if has_skin or has_base or has_scale:
        # Model 279 mirrors the bare character on the Emperor's New Set.
        # A hand slot sharing that same mesh is a nail option on the base.
        slots={p for p in slots if p[0]!=279 and not (
            p[1]=='Gloves' and has_skin and (p[0] in (268,6064) or
            (extras.get(p) and extras[p].issubset(base_refs))))}
    if slots:
        facets.append('gear')
        for k in paths:
            if equipment(k) in slots:sample('gear',k)
    # e0000 is the *empty equipment slot*. A pack providing human skin
    # alongside these meshes remains a full body. Standalone smallclothes
    # must not replace the selected source of the skin material.
    if has_base and not has_skin:
        slots.update((0,slot) for slot in base_slots)
        facets.append('base')
    if slots:roles.append('gear')
    # A standalone BPF style can contain only custom TEX targets. The
    # framework owns the body MTRL and the compatible mesh lives elsewhere.
    # Never promote arbitrary texture folders or an animation's side files.
    styles=[k for k,v in files if bpf_texture(k)] if not roles else []
    if styles:
        roles.append('body');facets.append('material')
        sample('material',min(styles))
        hints.append('BPF 款式贴图。请先应用兼容体型、叠加 BPF 主包，再叠加这份款式。')
    if not roles:
        topics=Counter()
        for k in sorted(paths):
            field=generic_topic(k)
            topics[field]+=1
            sample(field,k)
        if 'broken' in samples:facets=['broken']
        elif 'expression' in samples:facets=['expression']
        elif not paths:facets=['empty']
        else:
            # A custom texture namespace is not a stronger signal than
            # a single game-defined model, rig or accessory target.
            proper=[k for k in topics if k!='extra']
            facets=[max(proper,key=topics.get) if proper else 'extra']
    if has_action and not row['riding'] and any(s.startswith(('chara/monster/','chara/weapon/','chara/demihuman/')) for s in paths):
        hints.append('含配套道具或其他模型，离线预览只读取人物动作。')
    if has_action and 'broken' in samples:hints.append('已排除损坏的人物 PAP，保留其余片段。')
    if any(s.endswith('.pap') for s in paths) and not has_action and not roles and facets==['extra']:
        hints.append('没有可直接读取的人物身体片段。')
    row['facets']=facets
    row['class_version']=VERSION
    row['class_samples']={k:samples[k] for k in facets if k in samples}
    row['class_hints']=hints
    row['kinds']=roles
    return slots

def base_part(slot):
    if slot not in BASE_SLOTS:raise ValueError('不支持此基础衣物部位')
    return dict(model=0,slot=slot,items=[dict(item_id=None,name='基础衣物（空装备栏）',dye_count=0)],chosen=None)

def adapt(row):
    """Re-evaluate existing links in memory before the next explicit refresh."""
    if row.get('class_version')==VERSION or row.get('format') not in ('PMP','TTMP','TTMP2'):return row
    if not any(o.get('files') or o.get('edits') for o in mappings(row)):return row
    slots=classify(row)
    if slots and None not in {slot for _,slot in slots}:
        row['parts']=[p for p in row.get('parts',[]) if (p['model'],p['slot']) in slots]
    elif not slots:row['parts']=[]
    if 'base' in row['facets']:
        row['parts']=[p for p in row.get('parts',()) if p['model']!=0]
        row['parts'].extend(base_part(slot) for slot in BASE_SLOTS if (0,slot) in slots)
    return row
