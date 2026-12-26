"""Per-outfit resource overlays. No writes to the client, index, or original catalog."""
import copy, re, json
import numpy as np
from pathlib import Path
from collections import OrderedDict
from character.equipment import DemoOutfit
from audit_cn_resources import SUFFIXES
from cn_equipment import EquipmentParameters,SLOT_BYTES
from appearance_resolver import imc_entry
import r5_store as store
import r5_layers as layers
from r5_categories import human_skin,BASE_SLOTS

def has_mods(s):
    return s.get('body_mod') or any(c.get('mod')for c in s.get('equipment',{}).values())

def check_share(s):
    if has_mods(s):raise ValueError('搭配包含本地 MOD，可保存在本机。分享码只支持原版装备，以免他人套用成错误款式。')

def choose_fit(row,body):
    cfg=dict(row.get('settings',{}))
    def tags(r):
        s=' '.join(str(g['name']) for g in store.variants(r))
        return {x.lower().replace(' ','').replace('_','').replace('body','').rstrip('+') for x in store.fit_tags(r['name']+' '+s)}
    body,_=layers.split(body)
    if not body:return cfg,None
    selected=store.get(body['id']);selected['settings']=body['settings']
    want=tags(selected)
    if not want:return cfg,'身体未标注体型，建议查看模型接缝。'
    matched=False
    for i,g in enumerate(row.get('groups',[])):
        if g['multi']:continue
        candidates=[{x.lower().replace(' ','').replace('_','').replace('body','').rstrip('+')for x in store.fit_tags(o['name'])} for o in g['options']]
        scores=[bool(t&want) for t in candidates]
        if any(scores):
            now=cfg.get(str(i),g['default'])
            if now>=len(scores) or not scores[now]:cfg[str(i)]=scores.index(True)
            matched=True
    declared=tags(row)
    if not matched and declared and not declared&want:
        return cfg,'没有找到标明适配 '+selected['name']+' 的版本。仍可试穿，请检查腰部、手腕和鳞片。'
    return cfg,None

def single_dye_slots(scene):
    """Limit a two-zone base only if the selected MOD actually binds zone one alone."""
    channels={}
    for m in scene.meshes:
        if not m.get('r5_id'):continue
        rows=m['material'].get('dye_rows') or ()
        for row in rows:
            if row['template'] and row['flags']:
                channels.setdefault(m['slot'],set()).add(row['channel'])
    return sorted(slot for slot,values in channels.items() if values=={0})

class Overlay:
    """Resolve each slot separately so two styles for one game path never leak."""
    r5_local=True
    def __init__(self,original,records):
        self.original=original;self.records=records;self.active=None
        self.resources={};self.ops={};self.reads=set();self.dynamic={};self.remap={};self.converted={}
        self.by_id={row['id']:row for row,_ in records.values()}
        self.layers=[key for key in reversed(records) if layers.key_is_layer(key)]
        self.hits={}
        for name,(row,opts) in records.items():
            if row.get('pen',{}).get('error'):
                raise ValueError('「'+row['name']+'」关联暂时不可用。请刷新关联或重新定位源目录。')
            self.resources[name],self.ops[name]=store.resources(row,opts)
            if layers.key_is_layer(name):
                self.resources[name]=layers.extension_resources(row,self.resources[name])
                self.ops[name]=[op for op in self.ops[name] if isinstance(op,dict) and op.get('Type')=='Rsp']
    def __getattr__(self,name):return getattr(self.original,name)
    def target(self,path):
        path=str(path).lower().replace('\\','/')
        for key in (*self.layers,self.active if self.active!='skin' else None,'skin'):
            res=self.resources.get(key,{})
            if path not in res:continue
            src=res[path]
            if src.startswith('>'):return None,src[1:]
            return self.records[key][0]['id'],src
        return None,path
    def locate(self,path):
        uid,s=self.target(path)
        if uid:return store.blob(uid,s,row=self.by_id[uid]),0
        return self.original.locate(s)
    def read(self,path):
        if path in self.dynamic:return self.dynamic[path]
        if path.startswith('@r5/'):
            _,uid,s=path.split('/',2)
            uid=int(uid)
        else:
            uid,s=self.target(path)
            if not uid:return self.original.read(s)
        self.reads.add((uid,s))
        if not path.startswith('@r5/'):self.hits.setdefault(uid,set()).add(path.lower())
        row=self.by_id[uid]
        legacy=row['format'].startswith('TTMP')
        raw=store.blob(uid,s,row=row).read_bytes()
        if s.endswith('.sqtex') and legacy and row.get('packed_textures'):
            from r5_ttmp import unpack_texture
            raw=unpack_texture(raw)
        if s.endswith(('.tex','.sqtex')):
            from r5_legacy import mod_tex
            try:return mod_tex(raw,legacy=legacy)
            except (ValueError,NotImplementedError) as exc:
                src=next((p for key,files in self.resources.items() if self.records[key][0]['id']==uid
                          for p,v in files.items() if v==s),s)
                raise ValueError(f"「{row['name']}」的贴图无法读取，文件可能不完整或格式尚未支持。\n{src}\n{exc}") from exc
        if s.endswith('.mtrl'):
            from r5_legacy import mod_color_header,upgrade
            key=(uid,s,self.active)
            if key not in self.converted:
                self.converted[key]=mod_color_header(upgrade(self,path,raw) if legacy else raw)
            return self.converted[key]
        return raw
    def tex(self,path):
        path=self.remap.get((self.active,path),path)
        if path in self.dynamic:return path
        uid,s=self.target(path)
        if uid:
            self.hits.setdefault(uid,set()).add(path.lower())
            self.reads.add((uid,s));return f'@r5/{uid}/{s}'
        return s
    def mark(self,m):
        mat=m['material'];textures=mat['textures']
        table=[self.tex(p) if p else p for p in textures]
        extras={n:self.tex(v) if isinstance(v,str) else v for n,v in m.get('extra_textures',{}).items()}
        out={**m,'material':{**mat,'textures':table}}
        if extras:out['extra_textures']=extras
        if self.active in self.records:
            row,opts=self.records[self.active]
            out.update(r5_name=row['name'],r5_id=row['id'])
        return out

class OverlayEQP(EquipmentParameters):
    def __init__(self,original,mods):
        self.original=original;self.mods=mods
    def slot(self,model_set,slot):
        v,origin=self.original.slot(model_set,slot)
        for m in self.mods.get(slot,()):
            if m.get('Type','').lower()!='eqp':continue
            op=m.get('Manipulation') or m
            if op.get('SetId')!=model_set or op.get('Slot') not in (None,slot):continue
            a,c=SLOT_BYTES[slot];mask=(1<<(8*c))-1
            raw=op.get('Entry')
            if isinstance(raw,int):
                if 0<raw<=mask:raw<<=8*a
                v=raw&(mask<<(8*a));origin='MOD'
        return v,origin

def _mod_uv(mesh):
    """Expand a single authored XY set on a private MOD mesh for the four-lane input."""
    from dataclasses import replace
    uv=mesh.vertex_fields.get((4,0))
    if uv is None or uv.shape!=(len(mesh.positions),2):return mesh
    if not np.isfinite(uv).all():raise ValueError('服装的主贴图坐标无效。')
    # Use a separate authored pair when present. Single-UV meshes reuse
    # UV0 for the second lookup. Keep every other attribute unchanged.
    uv1=mesh.vertex_fields.get((4,1),uv)
    if uv1.shape!=uv.shape or not np.isfinite(uv1).all():
        raise ValueError('服装的第二组贴图坐标无效。')
    fields=dict(mesh.vertex_fields);fields[4,0]=np.concatenate([uv,uv1],axis=1)
    return replace(mesh,vertex_fields=fields)

class Customized(DemoOutfit):
    def __init__(self,src,state):
        self.__dict__.update(src.__dict__)
        # The source owns this cache. Its entries must not keep each other alive.
        self.__dict__.pop('r5cache', None)
        self.base=copy.copy(src.base)
        self.items={};self.models={};self.prepared={};self.attachments=OrderedDict()
        self.model_variant_sources=OrderedDict();self.skin_input_cache={}
        # src can be cold or already used. Each MOD preview starts independently.
        self._reset_material_program_cache()
        self.records={};self.notices=set()
        for slot,c in state['equipment'].items():
            if not c.get('mod'):continue
            clothing=store.get(c['mod']['id'])
            if 'gear' in clothing.get('kinds',()):
                self.records[slot]=(clothing,c['mod']['settings'])
            else:
                self.notices.add('原条目已重新分类，已保留该部位的原版装备。请重新选择服装。')
        self.records.update(layers.records(state.get('body_mod'),self.notices))
        self.pack=Overlay(src.pack,self.records);self.base.pack=self.pack
        self.eqp=OverlayEQP(src.eqp,self.pack.ops)
        self.base.meshes=list(self.base.meshes)
        self.r5_defaults={};self.custom_models={}
        for slot,(row,opts) in self.records.items():
            if slot=='skin' or layers.key_is_layer(slot):continue
            base=state['equipment'][slot]['item_id']
            if base is None:
                if ('base' not in row.get('facets',()) or
                        not any(p['slot']==slot and p['model']==0 for p in store.active_parts(row,opts))):
                    raise ValueError('当前款式不替换这个空装备栏。请在「MOD 衣柜」重新选择部位。')
                continue
            metadata=src.item_metadata(base,slot)
            self.items['metadata',slot,base]=metadata
            if row.get('parts') and not any(x['slot']==slot and x['model']==metadata['model_set'] for x in row['parts']):
                raise ValueError('衣服的原始部位已变更，请重新选择该单件')
        if self.records:
            body=dict(self.pack.resources.get('skin',{}))
            for key in reversed(self.pack.layers):body.update(self.pack.resources[key])
            changes_skin=any(human_skin(path) and path.endswith('.mtrl') for path in body)
            for slot in BASE_SLOTS:
                if state['equipment'][slot]['item_id']:continue
                garment=self.pack.resources.get(slot,{})
                default=next(m['path']for m in self.base.pose['models'] if m['slot']==slot)
                race=int(re.search(r'/c(\d{4})e',default)[1])
                # A race-specific body mesh must not hide a slot override
                # authored for its parent. Scope the lookup to this slot only.
                for files in (garment,body):
                    candidate=next(((rid,path) for rid in dict.fromkeys((self.race,race))
                        if (path:=f'chara/equipment/e0000/model/c{rid:04}e0000_{SUFFIXES[slot]}.mdl') in files),None)
                    if candidate:
                        race,default=candidate
                        break
                if not (garment or changes_skin or default in body):continue
                rec=dict(slot=slot,item_id=0,model_set=0,variant=1,name='基础身体',dye_count=0,model_race=race,model_path=default,
                         imc=dict(material_id=1,attribute_mask=1023,decal=0,vfx=0,material_animation=0))
                self._overlay_imc(rec,self.pack.ops.get('skin',()))
                self.r5_defaults[slot]=rec
                self.items[slot,0]=rec

    def model_source(self,model_set,slot,*,imc=None):
        self.pack.active=slot
        routes=self.pack.resources.get(slot,{}) | self.pack.resources.get('skin',{})
        race=self.race
        while race is not None:
            path=f'chara/equipment/e{model_set:04}/model/c{race:04}e{model_set:04}_{SUFFIXES[slot]}.mdl'
            if path in routes:return race,[{'race':race,'selection':'personal'}]
            race=self.pbd.parent(race)
        return super().model_source(model_set,slot,imc=imc)

    def _overlay_imc(self,item,edits):
        imc=item['imc']
        for obj in edits:
            if str(obj.get('Type','')).lower()!='imc':continue
            m=obj.get('Manipulation',obj)
            if (m.get('PrimaryId')!=item['model_set'] or m.get('Variant') not in (None,item['variant'])
                or m.get('EquipSlot') not in (None,item['slot'])):continue
            for k,target in [('MaterialId','material_id'),('AttributeMask','attribute_mask'),('DecalId','decal'),('VfxId','vfx'),('MaterialAnimationId','material_animation')]:
                value=m.get('Entry',{}).get(k)
                if type(value)is int:imc[target]=value

    def item(self,identifier,slot='Gloves'):
        self.pack.active=slot
        item=super().item(identifier,slot)
        if item['model_set'] in (0,279) and 'skin' in self.records:
            item={**item,'imc':item['imc'].copy()}
            self._overlay_imc(item,self.pack.ops.get('skin',()))
        if slot not in self.records:return item
        item={**item,'imc':item['imc'].copy(),'name':self.records[slot][0]['name']}
        for obj in self.pack.ops.get(slot,()):
            typ=obj.get('Type','').lower()
            if typ=='est':
                entry=obj.get('Manipulation') or obj
                if entry.get('Slot') not in (None,slot) or entry.get('SetId') not in (None,item['model_set']):continue
                # The default e0000 body has no extra_top skeleton. An explicit
                # zero keeps exactly that default. Other EST edits still warn.
                if slot=='Body' and item['model_set']==entry.get('SetId')==entry.get('Entry')==0:continue
            if typ not in ('imc','eqp','eqdp','shp'):
                self.notices.add('部分附加选项暂未接入，类型 '+typ)
        self._overlay_imc(item,self.pack.ops.get(slot,()))
        return item

    def visible_meshes(self,meshes,slot,flags,mask,*,item=None):
        visible,plan=super().visible_meshes(meshes,slot,flags,mask,item=item)
        shapes=list(plan['enabled_shapes'])
        for source in ('skin',slot):
            for op in self.pack.ops.get(source,()):
                if op.get('Type')!='Shp':continue
                edit=op.get('Manipulation') or {}
                if edit.get('Slot')!=('Hands' if slot=='Gloves' else slot):continue
                name=edit.get('Shape')
                if not isinstance(name,str) or not name.startswith('shpx_') or not any(name in m.shapes for m in meshes):continue
                if edit.get('Entry') is True and name not in shapes:shapes.append(name)
                if edit.get('Entry') is False and name in shapes:shapes.remove(name)
        if shapes!=plan['enabled_shapes']:
            from geometry_probe import resolve_mesh
            plan['enabled_shapes']=shapes
            plan['applied_shapes']=sorted({k for k in shapes for m in meshes if k in m.shapes})
            visible=[resolve_mesh(m,plan['hidden_attributes'],shapes,plan['disabled_variant_attributes']) for m in meshes]
            plan['visible_triangles']=sum(len(m.indices)//3 for m in visible)
        return visible,plan

    def model(self,item):
        self.pack.active=item['slot']
        path=item['model_path']
        if path not in self.models:
            from geometry_probe import decode_model
            meshes=decode_model(self.pack.read(path),allow_v5=True)
            if self.pack.target(path)[0]:
                meshes=[_mod_uv(mesh) for mesh in meshes]
            self.models[path]=meshes
        return self.models[path]
    def _authored_attachment(self,item,path,owner):
        """Only a mesh's explicit, unique, same-package equipment material.

        The engine normally rewrites /mt_c####b#### references to the current
        clan. Some authors also use that namespace for rigid accessories.
        Never borrow a skin, a similarly named file, another MOD or a disabled
        option. Exact matches for the current clan always win before this call.
        """
        from audit_cn_resources import material_info
        from r5_categories import mappings
        ref=item.get('_r5_material','').lower().lstrip('/')
        match=re.fullmatch(r'mt_c(\d{4})b(\d{4})(_[a-z0-9_]+\.mtrl)',ref)
        if not owner or not match or ref==path or path.split('_',2)[-1]!=match[3][1:]:return None
        prefix=f'chara/human/c{match[1]}/obj/body/b{match[2]}/material/'
        active=self.pack.resources[owner]
        candidates=[p for p in active if p in (prefix+ref,prefix+'v0001/'+ref)]
        if len(candidates)!=1:return None
        candidate=candidates[0]
        row=self.records[owner][0];uid=row['id']
        token=active[candidate]
        if (not token.endswith('.mtrl') or token.startswith('>') or
            self.pack.target(candidate)!=(uid,token)):return None
        variant=re.compile(r'mt_c\d{4}b\d{4}'+re.escape(match[3]))
        def related(p):return variant.fullmatch(p.rsplit('/',1)[-1])
        if (any(p!=candidate and related(p) for p in active) or
            any(p!=candidate and related(p) for opt in mappings(row) for p in opt.get('files',{}))):
            return None
        file=store.blob(uid,token,row=row)
        if file.stat().st_size>1024*1024:return None
        shader=material_info(file.read_bytes()).get('shader')
        if shader not in ('character.shpk','characterlegacy.shpk'):return None
        self.notices.add('「'+row['name']+'」的配饰使用了模型原本指定的服装材质 '+ref+'。')
        return candidate

    def equipment_material_path(self,ref,item):
        path=ref.lower().replace('\\','/').strip('/')
        if path.startswith('chara/') or path.startswith('bg/'):return path
        try:return super().equipment_material_path(ref,item)
        except (ValueError,NotImplementedError,FileNotFoundError):
            for key in (item['slot'],*self.pack.layers,'skin'):
                hits=[p for p in self.pack.resources.get(key,{}) if p.endswith('/'+path)]
                if len(hits)==1:return hits[0]
            if re.fullmatch(r'mt_c\d{4}b\d{4}_[a-z0-9_]+\.mtrl',path):
                slot=item['slot']
                uid,_=self.pack.target(item.get('model_path',''))
                owner=next((k for k in (slot,'skin') if k in self.records and self.records[k][0]['id']==uid),None)
                alternate=self._authored_attachment(item,path,owner)
                if alternate:return alternate
                detail=layers.missing_material(self.pack,path,slot=slot)
                if owner:
                    name=self.records[owner][0]['name']
                    detail='「'+name+'」的'+store.LABELS.get(slot,slot)+'需要这个材质。'+detail
                    original=item.get('_r5_material','').lower().strip('/')
                    if original and original!=path:detail+='\n模型原引用  '+original[:150]
                raise ValueError(detail) from None
            raise ValueError('找不到材质 '+path+'。请检查当前种族与身体款式，或先导入配套身体。') from None
    def extra_source(self,item):
        from r5_base_skeleton import resolve_base
        matched=resolve_base(self,item)
        if matched is not None:return matched
        return super().extra_source(item)

    def equipment_mesh(self,source,visible,item):
        self.pack.active=item['slot']
        # Preserve the author's reference before the game applies clan remapping.
        detail={**item,'_r5_material':source.material_name}
        m=super().equipment_mesh(source,visible,detail)
        if any(int(i)>=len(self.names) for i in m['palette']):
            binding=self.attachment(item)
            if '/skeleton/base/' in binding['source']:
                binding['r5_base_scope']='mod_base_'+binding['source_sha256'][:10]
                self.notices.add('已使用体型包的附加骨骼，跟随角色姿势。离线预览不模拟游戏物理碰撞。')
            m['attachment_item']={'slot':item['slot'],'model_set':item['model_set'],'_r5_resolved':binding}
        return self.pack.mark(m)

    def resolve(self,*args,**kwargs):
        scene,info=super().resolve(*args,**kwargs)
        self.pack.active=None
        scene.pack=self.pack
        # Bare body, hair or face can also have a texture-only replacement.
        scene.meshes=[m if m.get('r5_id') else self.pack.mark(m) for m in scene.meshes]
        if self.pack.layers or 'skin' in self.records:
            scene.r5_scale_ratio=layers.scale_plan(self.pack,self.base.pose,self.notices)
        for slot,(row,opts) in self.records.items():
            for warning in row.get('notes',[]):self.notices.add(warning)
            if layers.key_is_layer(slot):
                layers.layer_result(row,opts,self.pack,self.notices)
                continue
            if not any(k==row['id'] for k,v in self.pack.reads):
                self.notices.add(row['name']+' 当前角色没有匹配的替换资源，或部位已被其他衣物遮挡。')
        scene.r5_notices=sorted(self.notices)
        return scene,info

def resolve(engine,state,chosen):
    c=engine.character;src=c.outfit
    sig=json.dumps([store.pen.version(state),state.get('body_mod'),[(s,v.get('item_id'),v.get('mod'))for s,v in state['equipment'].items()]],sort_keys=True)
    if not hasattr(src,'r5cache'):src.r5cache=OrderedDict()
    if sig not in src.r5cache:
        if len(src.r5cache)>=3:src.r5cache.popitem(last=False)
        src.r5cache[sig]=Customized(src,state)
    obj=src.r5cache[sig];src.r5cache.move_to_end(sig)
    try:
        if state.get('weapons'):
            from weapons.weapons import Weapons
            if not hasattr(c,'weapons'):c.weapons=Weapons(c)
            w=copy.copy(c.weapons);w.core=obj;w.prepared=OrderedDict()
            return w.resolve_character(chosen,state)
        return obj.resolve(chosen['Gloves'],feet=chosen['Feet'],body=chosen['Body'],legs=chosen['Legs'],head=chosen['Head'],head_visible=state['head_visible'],viera_ears_hidden=state.get('viera_ears_hidden',False))
    except Exception:
        src.r5cache.pop(sig,None)
        raise
