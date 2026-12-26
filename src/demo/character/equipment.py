"""Preset-owned attachment of original equipment EST skeletons for the Demo.

Keep source reference locals under the current fixed character anchors. This
does not animate cloth, visors or equipment physics. Every missing deformer
joint must inherit through an explicit original skeleton parent chain.
"""
from collections import OrderedDict
import json
from pathlib import Path
import re
import struct

import numpy as np

from app_paths import PROGRAM, is_release
from geometry_probe import decode_model, local_matrix
from havok_probe import read_skeleton
from prepare_preset_customization import bundle_arrays
from preset_customization import sha
from preset_outfit import PresetOutfit,outfit_visibility
from render.materials import DemoMaterials
from audit_cn_resources import model_info,PART_INDEX,SUFFIXES
from cn_equipment import EquipmentParameters
from character.benchmark_model_sources import NATIVE_SOURCES
from resources.benchmark_equipment import EXPLICIT_RESOURCE_PREFIX, benchmark_gmp


# Evercold 0x4650f1 and 0x465702 clear these attribute bits when the
# separate equipment adjustments are off. The visor is still independent.
_BENCHMARK_DEFAULT_HIDDEN={'Head':('atr_ms_a',),'Body':('atr_ts_a','atr_ts_b')}
_AU_RA_MICROPHONE_JOINTS=frozenset(('c_kami_f_r','c_mimi_l','c_mimi_r','e_kao'))


def race_ancestry(pbd,race):
    result=[]
    while race is not None:
        result.append(race)
        race=pbd.parent(race)
    return result


_BENCHMARK_BODY_NAMES = dict(zip(range(101, 1802, 100), (
    '中原之民男性', '中原之民女性', '高地之民男性', '高地之民女性',
    '精灵族男性', '精灵族女性', '猫魅族男性', '猫魅族女性',
    '鲁加族男性', '鲁加族女性', '拉拉菲尔男性', '拉拉菲尔女性',
    '敖龙族男性', '敖龙族女性', '硌狮族男性', '硌狮族女性',
    '维埃拉族男性', '维埃拉族女性',
)))


def benchmark_native_parts(entry):
    key = (f"a{entry['model_set']:04}.ear" if entry['slot'] == 'Ears'
           else f"e{entry['model_set']:04}.{SUFFIXES[entry['slot']]}")
    parts = entry['parts']
    return {target: (race, parts[str(race)]) for target, race in NATIVE_SOURCES.get(key, {}).items()
            if parts.get(str(race), {}).get('variants')}


def benchmark_body_names(races):
    return tuple(_BENCHMARK_BODY_NAMES[race] for race in sorted(races))


def benchmark_preview_parts(entry):
    parts = benchmark_native_parts(entry)
    if entry['slot'] in SUFFIXES and not is_release(PROGRAM):
        from character.benchmark_armor_fits import armor_fit_sources
        for target, donor in armor_fit_sources(entry['slot'], entry['model_set']).items():
            source = entry['parts'].get(str(donor))
            if source and source.get('variants'):
                parts.setdefault(target, (donor, source))
    return parts


def benchmark_part(entry,outfit):
    available = benchmark_preview_parts(entry)
    if outfit.race in available:
        return available[outfit.race]
    if available:
        names = '、'.join(benchmark_body_names(available))
        raise NotImplementedError(f'可试穿体型：{names}')
    raise NotImplementedError('这件跑分装备没有完整的原生模型和材质')


class BenchmarkEquipmentParameters(EquipmentParameters):
    def __init__(self,stock,entries):
        self.stock=stock
        self.entries={entry['model_set']:entry['eqp'] for entry in entries if 'eqp' in entry}

    def entry(self,model_set):
        if model_set in self.entries:return self.entries[model_set],'benchmark_eqp'
        return self.stock.entry(model_set)


class DemoOutfit(DemoMaterials,PresetOutfit):
    mesh_owned_joints=True
    preserve_equipment_uv_sentinels=True

    def visible_meshes(self,meshes,slot,flags,mask,*,item=None):
        hidden=()
        if item is not None and item['item_id'] in self.benchmark_items:
            hidden=_BENCHMARK_DEFAULT_HIDDEN.get(slot,())
        return outfit_visibility(meshes,slot,flags,mask,race=self.base.pose['preset']['parameters']['race'],
                                 additional_hidden=hidden)

    def model_variant_available(self,model_set,slot,race,material_id):
        cache=getattr(self,'model_variant_sources',None)
        if cache is None:self.model_variant_sources=OrderedDict();cache=self.model_variant_sources
        key=(model_set,slot,race,material_id)
        if key in cache:cache.move_to_end(key);return cache[key]
        path=f'chara/equipment/e{model_set:04}/model/c{race:04}e{model_set:04}_{SUFFIXES[slot]}.mdl'
        names=model_info(self.pack.read(path))['materials'];available=True
        for name in names:
            match=re.fullmatch(r'/?(mt_c\d{4}e(\d{4})_.+\.mtrl)',name)
            if not match:continue
            required=f'chara/equipment/e{match[2]}/material/v{material_id:04}/{match[1]}'
            try:self.pack.locate(required)
            except FileNotFoundError as error:
                if str(error)!=required:raise
                available=False;break
        cache[key]=available
        while len(cache)>256:cache.popitem(last=False)
        return available

    def model_source(self,model_set,slot,*,imc=None):
        try:
            race,trace=super().model_source(model_set,slot,imc=imc)
        except NotImplementedError as error:
            if str(error)!='No model in the local EQDP/PBD ancestry':raise
        else:
            if imc is None:return race,trace
            initial=race
            while race is not None:
                flags=self.eqdp(race).entry(model_set)
                if flags&(1<<(PART_INDEX[slot]*2+1))and self.model_variant_available(model_set,slot,race,imc['material_id']):
                    if race!=initial:trace=trace+[{'race':race,'eqdp_entry':flags,'selection':'matching_model_and_material_variant'}]
                    return race,trace
                race=self.pbd.parent(race)
            raise NotImplementedError('当前变体没有成套匹配的原始装备模型和材质')
        # A few race-exclusive items have no model in the selected race's
        # ancestor chain. An unambiguous original source may still be adapted
        # through the common PBD ancestor. Never pick an arbitrary sibling.
        candidates=[];bit=1<<(PART_INDEX[slot]*2+1)
        for race in sorted(self.pbd.by_race):
            path=f'chara/xls/charadb/equipmentdeformerparameter/c{race:04}.eqdp'
            try:flags=self.eqdp(race).entry(model_set)
            except FileNotFoundError as error:
                if str(error)!=path:raise
                continue
            if flags&bit and(imc is None or self.model_variant_available(model_set,slot,race,imc['material_id'])):candidates.append((race,flags))
        if len(candidates)!=1:raise NotImplementedError('专属装备需要唯一的原生模型来源：'+str(candidates))
        race,flags=candidates[0]
        return race,[{'race':race,'eqdp_entry':flags,'selection':'unique_cross_branch_demo_adaptation'}]

    def __init__(self,base,*,catalog=None):
        if catalog is None:super().__init__(base)
        else:super().__init__(base,catalog=catalog)
        self.preview_restricted_items=True
        self.benchmark_items=getattr(getattr(self.pack,'benchmark_equipment',None),'items',{})
        if self.benchmark_items:self.eqp=BenchmarkEquipmentParameters(self.eqp,self.benchmark_items.values())
        self.attachments=OrderedDict();self.est={};self.benchmark_fit={}
        path=Path(base.pose['source_assembly']['path'])
        arrays=bundle_arrays(json.loads(path.read_bytes()),path,'bind_geometry_bundle')
        self.bind=arrays['skeleton_bind']
        self.parents={name:(arrays['skeleton_names'][arrays['skeleton_parents'][index]]
            if arrays['skeleton_parents'][index]>=0 else None)for name,index in self.names.items()}

    def item_metadata(self,identifier,slot='Gloves'):
        entry=self.benchmark_items.get(identifier)
        if entry is None:return super().item_metadata(identifier,slot)
        if entry['slot']!=slot:raise ValueError('装备部位不匹配')
        return {'item_id':identifier,'name':entry['name'],'slot':slot,'dye_count':entry['dye_count'],
                'model_set':entry['model_set'],'schema_sha256':self.schema_sha256}

    def dye_templates(self, original):
        benchmark=getattr(self.pack,'benchmark_equipment',None)
        if benchmark is None or original.get('material_path') not in benchmark.files:
            return super().dye_templates(original)
        if not hasattr(self,'benchmark_templates'):
            from cn_dye import Templates
            self.benchmark_templates=tuple(Templates(benchmark.read('chara/base_material/'+name))
                for name in ('stainingtemplate.stm','stainingtemplate_gud.stm'))
        return self.benchmark_templates

    def benchmark_conflicts(self,equipment):
        """Validate benchmark model compatibility before altering the visible outfit."""
        conflicts={}
        for slot,choice in equipment.items():
            identifier=choice['item_id']
            entry=self.benchmark_items.get(identifier)
            if entry is None or entry['slot']!=slot or (slot not in SUFFIXES and slot!='Ears'):continue
            key=(slot,identifier)
            if key not in self.benchmark_fit:
                problem=None
                try:
                    if slot=='Ears':
                        benchmark_part(entry,self)
                    else:
                        item=self.item(identifier,slot)
                        if item['model_race']!=self.race:
                            for mesh in self.model(item):
                                self.mesh_deformation(mesh,item)
                                self.joint_binding(mesh,item)
                except NotImplementedError as error:
                    problem=str(error)
                self.benchmark_fit[key]=problem
            problem=self.benchmark_fit[key]
            if problem:conflicts[slot]=f"「{entry['name']}」暂不支持当前体型，已跳过。{problem}"
        return conflicts

    def item(self,identifier,slot='Gloves'):
        entry=self.benchmark_items.get(identifier)
        if entry is None:return super().item(identifier,slot)
        key=(slot,identifier)
        if key in self.items:return self.items[key]
        metadata=self.item_metadata(identifier,slot)
        race,source=benchmark_part(entry,self)
        variant=min(map(int,source['variants']))
        material,decal,attributes,_,_=source['variants'][str(variant)]
        model=entry['model_set']
        item={**metadata,'variant':variant,'model_race':race,'model_path':source['path'],
              'eqdp_selection':[],'imc_path':f'chara/equipment/e{model:04}/e{model:04}.imc',
              'imc':{'material_id':material,'decal':decal,'attribute_mask':attributes&1023,
                     'vfx':0,'material_animation':0}}
        if self.race not in benchmark_native_parts(entry):
            item['benchmark_fitted_armor']=True
        if slot=='Head':
            item['gmp']=benchmark_gmp(model)
            item['visor_state']='source_reference_closed'
        self.items[key]=item
        return item

    def model(self,item):
        if not item.get('benchmark_fitted_armor'):
            return super().model(item)
        if is_release(PROGRAM):
            raise NotImplementedError('跨体型派生版型仅用于源码开发版试穿')
        from character.benchmark_armor_fits import fitted_armor_meshes
        key=('benchmark-fitted',item['model_path'])
        if key not in self.models:
            raw=self.pack.read(item['model_path'])
            fitted=fitted_armor_meshes(decode_model(raw),item,self.race,raw,self.pbd.data)
            if len(self.models)>=8:self.models.pop(next(iter(self.models)))
            self.models[key]=fitted
        return self.models[key]

    def fitted_head_neck(self, item):
        if not item.get('benchmark_fitted_armor') or is_release(PROGRAM):
            return None
        from character.benchmark_armor_fits import fit_data
        _, data = fit_data(item['model_set'], self.race, 'Head')
        bounds = data.get('retained_neck')
        return tuple(bounds.tolist()) if bounds is not None else None

    def extra_source(self,item):
        benchmark=self.benchmark_items.get(item.get('item_id'))
        if benchmark is not None:
            candidates=dict.fromkeys((*race_ancestry(self.pbd,self.race),
                                      *race_ancestry(self.pbd,item['model_race'])))
            for race in candidates:
                path=benchmark.get('skeletons',{}).get(str(race))
                if path:
                    path=EXPLICIT_RESOURCE_PREFIX+path
                    return path,read_skeleton(self.pack.read(path))
            if item['slot']=='Body':
                base=self.benchmark_base_attachment(item)
                if base is not None:return base
            raise NotImplementedError('跑分资源缺少适用于当前角色的装备骨架')
        kind={'Head':('extra_met','met','m'),'Facewear0':('extra_met','met','m'),
            'Facewear1':('extra_met','met','m'),'Body':('extra_top','top','t')}.get(item['slot'])
        if kind is None:raise NotImplementedError('当前部位没有可连接的原生装备骨架')
        table,folder,prefix=kind
        if table not in self.est:
            raw=self.pack.read('chara/xls/charadb/'+table+'.est')
            if len(raw)<4:raise ValueError('装备EST表截断')
            count=struct.unpack_from('<I',raw)[0]
            if len(raw)!=4+count*6:raise ValueError('装备EST表长度不正确')
            rows={}
            for i in range(count):
                model,race=struct.unpack_from('<HH',raw,4+i*4)
                key=(race,model)
                if key in rows:raise ValueError('装备EST存在重复映射')
                rows[key]=struct.unpack_from('<H',raw,4+count*4+i*2)[0]
            self.est[table]=rows
        race=self.race
        while race is not None:
            skeleton=self.est[table].get((race,item['model_set']))
            if skeleton:
                path=f'chara/human/c{race:04}/skeleton/{folder}/{prefix}{skeleton:04}/skl_c{race:04}{prefix}{skeleton:04}.sklb'
                return path,read_skeleton(self.pack.read(path))
            race=self.pbd.parent(race)
        raise NotImplementedError('本机EST中没有这件装备的额外骨架')

    def benchmark_base_attachment(self,item):
        # A garment can use a donor body joint that is absent from the
        # target skeleton. Retain the donor's authored local chain under
        # its existing target anchor, without adding anything to the rig.
        missing={name for mesh in self.model(item) for name in mesh.bone_names}-self.names.keys()
        race=item['model_race']
        path=f'chara/human/c{race:04}/skeleton/base/b0001/skl_c{race:04}b0001.sklb'
        bones=read_skeleton(self.pack.read(path))['bones']
        indices={bone['name']:i for i,bone in enumerate(bones)}
        if not missing or missing-indices.keys():return None
        selected=set()
        for name in missing:
            index=indices[name]
            while index>=0:
                selected.add(index)
                if bones[index]['name'] in self.names:break
                index=bones[index]['parent']
            if index<0:return None
        remap={old:new for new,old in enumerate(sorted(selected))}
        return path,{'bones':[{**bones[index],'parent':-1 if bones[index]['name'] in self.names
                               else remap[bones[index]['parent']]} for index in remap]}

    def attachment(self,item):
        # Mod-only bindings live on the rendered mesh. The animation and
        # export passes may be called with the original character outfit.
        if '_r5_resolved' in item:
            return item['_r5_resolved']
        key=(item['slot'],item['model_set'])
        if key in self.attachments:
            self.attachments.move_to_end(key);return self.attachments[key]
        path,skeleton=self.extra_source(item)
        lookup=dict(self.names);parents=dict(self.parents)
        bind=list(self.bind);current=list(self.base.skinning@self.bind)
        bones=skeleton['bones'];seen=set()
        for index,bone in enumerate(bones):
            name=bone['name'];parent=bone['parent']
            if name in seen or not -1<=parent<index:raise ValueError('装备骨架名称或父级不正确')
            seen.add(name)
            if parent<0:
                if name not in self.names:
                    if name!='n_ex_top' or item['slot']!='Body':
                        raise NotImplementedError('装备骨架根节点未连接到角色：'+name)
                    # This extra skeleton root is authored in model space.
                    # Preserve that reference matrix under the character root.
                    anchor=lookup['n_root'];reference=local_matrix(bone)
                    lookup[name]=len(bind);parents[name]='n_root'
                    bind.append(reference)
                    current.append(self.base.skinning[anchor]@reference)
                continue
            parent_name=bones[parent]['name'];local=local_matrix(bone)
            if parent_name not in lookup:raise ValueError('装备父骨骼尚未绑定')
            p=lookup[parent_name]
            if name in lookup:
                if parents[name]!=parent_name or not np.allclose(np.linalg.solve(bind[p],bind[lookup[name]]),local,rtol=0,atol=2e-5):
                    raise NotImplementedError('装备骨架与角色已有的关节连接冲突：'+name)
                continue
            lookup[name]=len(bind);parents[name]=parent_name
            bind.append(bind[p]@local);current.append(current[p]@local)
        bind=np.asarray(bind);current=np.asarray(current)
        skinning=current@np.linalg.inv(bind)
        # Retain the preset's existing matrices exactly, including fixed hair
        # results; only the newly attached bones need reconstruction.
        skinning[:len(self.bind)]=self.base.skinning
        skinning.setflags(write=False)
        bind.setflags(write=False)
        value={'names':lookup,'parents':parents,'skinning':skinning,'bind':bind,
            'source':path,'source_sha256':sha(self.pack.read(path)),'added_bones':len(bind)-len(self.bind)}
        if not np.isfinite(value['skinning']).all():raise ValueError('装备骨架产生非有限变换')
        self.attachments[key]=value
        while len(self.attachments)>32:self.attachments.popitem(last=False)
        return value

    def missing_head_binding(self,item,missing,error):
        if str(error)!='本机EST中没有这件装备的额外骨架' or item['slot']!='Head':return None
        if missing=={'j_ex_met_a'}:return 0
        if (item['model_set']==880 and item.get('model_race')==1401 and self.race==1401
                and missing<=_AU_RA_MICROPHONE_JOINTS):
            # Keep the authored joints present on the preset. Only the four
            # missing helpers use the original missing-name head fallback.
            return self.names.get('j_kao')
        return None

    def joint_binding(self,source,item):
        missing=set(source.bone_names)-self.names.keys()
        if not missing:
            palette,joints=super().joint_binding(source,item)
            return palette,joints
        try:attached=self.attachment(item)
        except NotImplementedError as error:
            fallback=self.missing_head_binding(item,missing,error)
            if fallback is None:raise
            palette=np.asarray([self.names.get(name,fallback) for name in source.bone_names])
            return palette,self.base.skinning[palette]
        missing=set(source.bone_names)-attached['names'].keys()
        if missing:raise NotImplementedError('原生装备骨架仍缺少关节：'+', '.join(sorted(missing)))
        palette=np.asarray([attached['names'][name]for name in source.bone_names])
        return palette,attached['skinning'][palette]

    def mesh_deformation(self,source,item):
        race=item['model_race']
        if race==self.race or item.get('benchmark_fitted_armor'):return None
        missing=set(source.bone_names)-self.names.keys()
        parents=self.attachment(item)['parents']if missing else self.parents
        source_chain=race_ancestry(self.pbd,race)
        target_chain=race_ancestry(self.pbd,self.race)
        common=next((n for n in source_chain if n in target_chain),None)
        if common is None:raise NotImplementedError('装备与角色没有共用的PBD来源')
        # The original head selector keys EPBD by target, source and the
        # effective EQP hair mode. Benchmark headwear uses the same table.
        mode=item.get('head_deformation_mode',0)
        benchmark='item_id' in item and item['item_id'] in self.benchmark_items
        extended=(self.pbd.extended_deformer(self.race,race,mode)
                  if item.get('slot')=='Head' and mode and (benchmark or (self.race,race)==(1701,101)) else None)
        edges=[]
        for child in source_chain[:source_chain.index(common)]:
            edges.append((self.pbd.direct_matrices(self.pbd.parent(child),child),True))
        if extended is not None:
            edges.append((extended.direct_matrices(race,mode),False))
        else:
            for child in reversed(target_chain[:target_chain.index(common)]):
                edges.append((self.pbd.direct_matrices(self.pbd.parent(child),child),False))
        result={name:np.eye(4)for name in source.bone_names}
        for matrices,inverse in edges:
            for name in result:
                ancestor=name;seen=set()
                if inverse and name not in matrices:
                    raise NotImplementedError('跨体型逆变形缺少显式原生关节：'+name)
                while ancestor not in matrices:
                    if ancestor is None or ancestor in seen:raise NotImplementedError('装备关节没有可继承的变形：'+name)
                    seen.add(ancestor);ancestor=parents.get(ancestor)
                matrix=np.linalg.inv(matrices[ancestor])if inverse else matrices[ancestor]
                result[name]=matrix@result[name]
        return result
