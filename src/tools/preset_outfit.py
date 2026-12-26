"""Bounded preset-owned CN clothing/hand/foot and two-channel material state.

Only the reviewed direct PBD edge and opaque native families are supported.
No runtime actor, modified installation, pose editing or approximate fallback.
"""
from runtime_identity import implementation_digest
import copy
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from appearance_resolver import apply_visibility, imc_entry
from audit_cn_resources import PART_INDEX, SUFFIXES, material_info, material_path
from build_cn_catalog import VerifiedData
from cn_dye import Templates, apply_dyes, dataset_location
from cn_equipment import EquipmentParameters
from ff14_readonly import Sheet
from geometry_probe import decode_model
from material_shader_probe import material_buffer
from prepare_preset_customization import bundle_arrays
from preset_customization import sha
from cn_character import material_reference,character_material_path
from preset_head import PresetHead, gimmick_entry,head_allowed
from racial_deformation import Eqdp, Pbd, deform_mesh
from shader_feasibility import inspect_shpk
from static_material_inputs import SHADERS, static_pass, vertex_stream


@dataclass(frozen=True)
class GearChoice:
    item_id: int | None = None
    first: int = 0
    second: int = 0

    def __post_init__(self):
        if self.item_id is not None and (type(self.item_id) is not int or self.item_id<=0):
            raise ValueError('Equipment ID must be a positive local item ID')
        if any(type(v) is not int or not 0<=v<=254 for v in (self.first,self.second)):
            raise ValueError('Invalid dye ID')
        if self.item_id is None and (self.first or self.second):
            raise ValueError('Empty equipment slot cannot retain item dyes')


class GloveChoice(GearChoice):pass


class FeetChoice(GearChoice):pass


class BodyChoice(GearChoice):pass


class LegsChoice(GearChoice):pass


class HeadChoice(GearChoice):pass


BODY_SLOTS=('Body','Legs','Gloves','Feet')
CHOICES={'Body':BodyChoice,'Legs':LegsChoice,'Gloves':GloveChoice,'Feet':FeetChoice,'Head':HeadChoice}


def outfit_visibility(meshes,slot,flags,mask=1023,*,race=None,additional_hidden=()):
    arguments={}if race is None else{'race':race}
    resolved,plan=apply_visibility(meshes,slot,flags,mask,additional_hidden=additional_hidden,**arguments)
    if plan['pending']:raise NotImplementedError('Unreviewed outfit visibility interaction: '+slot)
    plan['shape_priority']='original_mdl_order_last_write_wins'
    return resolved,plan


def validate_dyes(choice, count, stains):
    if count not in (0,1,2):raise ValueError('Unreviewed item dye-channel count')
    if (not count and choice.first) or (count<2 and choice.second):
        raise ValueError('Selected item does not support this dye channel')
    if any(v not in stains for v in (choice.first,choice.second)):
        raise ValueError('Dye ID absent from local CN Stain sheet')


class EquipmentGenderError(ValueError):
    pass


def equipment_source(target, model_set, slot, pbd, eqdp, *, allow_multi_edge=False):
    """Select by local model bits, then require a reviewed deformation path."""
    current=target;trace=[]
    while current is not None:
        flags=eqdp(current).entry(model_set)
        trace.append({'race':current,'eqdp_entry':flags})
        if flags & (1<<(PART_INDEX[slot]*2+1)):
            if current!=target and pbd.parent(target)!=current and not allow_multi_edge:
                raise NotImplementedError('Selected model requires unreviewed multi-edge PBD: '+str(trace))
            return current,trace
        current=pbd.parent(current)
    raise NotImplementedError('No model in the local EQDP/PBD ancestry')


class PresetOutfit:
    def __init__(self, base, catalog=Path('artifacts/cn-data/catalog.sqlite'),
                 mapping_path=Path('artifacts/cn-data/schema-mapping.json')):
        if base.scope!='all' or base.pose['identity']['race_sex_id']not in(101,201,301,401,501,601,901,1001,1101,1201,701,801,1301,1401,1501,1601,1701,1801):
            raise NotImplementedError('Outfit requires a supported full player scene')
        self.base,self.pack=base,base.pack
        self.hair_pose=None
        if hasattr(base,'hair_group_pose_data'):
            from static_hair_scene import HairGroupPose
            self.hair_pose=HairGroupPose(base.hair_group_pose_data)
        self.race=base.pose['identity']['race_sex_id']
        self.preview_restricted_items=False
        self.mapping=json.loads(mapping_path.read_bytes());self.verified=VerifiedData(self.pack,self.mapping)
        for name in ('Item','EquipSlotCategory','Stain'):
            header=Sheet(self.pack,name).header;expected=self.mapping['tables'][name]
            if (header.column_hash!=expected['column_hash']
                    or not expected['layout_verified'] or expected['columns']!=[{'type':t,'offset':o} for t,o in header.columns]):
                raise ValueError('CN outfit schema changed: '+name)
        self.schema_sha256=sha(json.dumps(self.mapping,sort_keys=True,ensure_ascii=False).encode())
        self.implementation_sha256={name:implementation_digest(Path(__file__).with_name(name+'.py'))
            for name in ('preset_outfit','preset_head','preset_face_shapes','appearance_resolver','cn_dye','racial_deformation','static_material_inputs','cn_au_ra','cn_character')}
        self.catalog_path=Path(catalog).resolve()
        self.database=sqlite3.connect(self.catalog_path.as_uri()+'?mode=ro',uri=True)
        self.database.row_factory=sqlite3.Row
        try:
            meta=dict(self.database.execute('SELECT key,value FROM metadata'))
            source_catalogue = meta.get('source_key') and meta['client_version'] == self.pack.source_version()
            if json.loads(meta['schema_mapping'])!=self.mapping or (not source_catalogue and (meta['region'],meta['language'])!=('CN','chs')):
                raise ValueError('Outfit catalog differs from the verified resource schema/version')
            self.stains={key:row for key,row in self.verified.rows('Stain') if key==0 or row['Name']}
            self.slot_rows=dict(self.verified.rows('EquipSlotCategory'))
            self.pbd=Pbd(self.pack.read('chara/xls/boneDeformer/human.pbd'))
            self.eqp=EquipmentParameters(self.pack.read('chara/xls/equipmentparameter/equipmentparameter.eqp'))
            self.eqdp_tables={};self.items={};self.models={};self.prepared={};self.templates=None;self.head_parts=None;self.gmp=None
            assembly_path=Path(base.pose['source_assembly']['path']);assembly=json.loads(assembly_path.read_bytes())
            arrays=bundle_arrays(assembly,assembly_path,'bind_geometry_bundle')
            self.names={name:i for i,name in enumerate(arrays['skeleton_names'].tolist())}
            self.source_parts={}
            for slot in BODY_SLOTS:
                part=next(m for m in base.pose['models'] if m['slot']==slot)
                raw=self.pack.read(part['path'])
                if sha(raw)!=part['sha256']:raise ValueError('Source body part changed: '+slot)
                self.source_parts[slot]=decode_model(raw)
        except Exception:
            self.database.close();raise

    def close(self):self.database.close()

    def eqdp(self,race):
        if race not in self.eqdp_tables:
            self.eqdp_tables[race]=Eqdp(self.pack.read(f'chara/xls/charadb/equipmentdeformerparameter/c{race:04}.eqdp'))
        return self.eqdp_tables[race]

    def validate_equipment_gender(self,name,category):
        if category in (0,1):return
        restrictions=getattr(self,'equipment_genders',None)
        if restrictions is None:
            table=Sheet(self.pack,'EquipRaceCategory')
            if table.header.columns!=((1,0),(1,1),(1,2),(1,3),(1,4),(1,5),(1,6),(1,7),(25,8),(26,8)):
                raise ValueError('当前游戏的装备性别限制表格式尚未核实')
            # The last two packed booleans are the male and female flags.
            self.equipment_genders=restrictions={row.id:(row.value(8),row.value(9)) for row in table.rows()}
        allowed=restrictions.get(category)
        if allowed is None:raise ValueError(f'无法确定「{name}」的装备性别限制')
        if allowed[0]==allowed[1]:return
        gender=self.base.pose['preset']['parameters']['gender']
        if not allowed[gender]:
            required='男性' if allowed[0] else '女性'
            raise EquipmentGenderError(f'「{name}」仅限{required}角色装备')

    def incompatible_equipment(self, equipment):
        skipped = {}
        for slot, choice in equipment.items():
            identifier = choice['item_id']
            if identifier is None:
                continue
            expected_slot = 'FingerL' if slot == 'FingerR' else slot
            row = self.database.execute(
                'SELECT name, equip_restriction FROM equipment WHERE item_id=? AND slot=?',
                (identifier, expected_slot)).fetchone()
            if row is None:
                continue  # Let normal render validation report invalid choices.
            try:
                self.validate_equipment_gender(row['name'], row['equip_restriction'])
            except EquipmentGenderError as error:
                skipped[slot] = str(error) + '，已跳过。'
        return skipped

    def item_metadata(self, identifier, slot='Gloves'):
        if slot not in CHOICES:raise NotImplementedError('Equipment slot not connected yet')
        key=('metadata',slot,identifier)
        if key in self.items:return self.items[key]
        row=self.database.execute('SELECT * FROM equipment WHERE item_id=?',(identifier,)).fetchone()
        if row is None or row['slot']!=slot:raise ValueError('Expected a locally catalogued item in slot '+slot)
        # The complete local header was verified in __init__. Decode only the
        # selected row's relevant fields, not every column of every Item row.
        source=next((r for r in Sheet(self.pack,'Item').rows() if r.id==identifier),None)
        native={key:source.value(self.mapping['tables']['Item']['fields'][key]) for key in
            ('Name','ModelMain','DyeCount','EquipRestriction','EquipSlotCategory')} if source is not None else None
        if native is None or any(native[key]!=row[column] for key,column in
                (('Name','name'),('ModelMain','model_main'),('DyeCount','dye_count'),
                 ('EquipRestriction','equip_restriction'),('EquipSlotCategory','slot_category'))):
            raise ValueError('Cached item differs from authoritative local Item row')
        if native['EquipRestriction']!=1 and not self.preview_restricted_items:
            raise NotImplementedError('Race/sex restricted items require a reviewed restriction mapping')
        self.validate_equipment_gender(native['Name'],native['EquipRestriction'])
        slots=self.slot_rows[native['EquipSlotCategory']]
        if {k for k,v in slots.items() if v>0}!={slot}:
            raise NotImplementedError('Multi-slot item requires additional replacement rules')
        model_set=native['ModelMain']&65535;variant=(native['ModelMain']>>16)&65535
        if not model_set:raise ValueError('Nonempty item has zero model set')
        record={'item_id':identifier,'name':native['Name'],'slot':slot,'dye_count':native['DyeCount'],
            'model_set':model_set,'variant':variant,'schema_sha256':self.schema_sha256}
        self.items[key]=record
        return record

    def item(self, identifier, slot='Gloves'):
        key=(slot,identifier)
        if key in self.items:return self.items[key]
        metadata=self.item_metadata(identifier,slot)
        model_set=metadata['model_set'];variant=metadata['variant']
        imc_path=f'chara/equipment/e{model_set:04}/e{model_set:04}.imc'
        imc=imc_entry(self.pack.read(imc_path),slot,variant)
        if not self.variant_supported(imc,model_set=model_set,slot=slot):
            raise NotImplementedError('Variant needs an unimplemented material/decal/VFX path')
        race,trace=self.model_source(model_set,slot,imc=imc)
        path=f'chara/equipment/e{model_set:04}/model/c{race:04}e{model_set:04}_{SUFFIXES[slot]}.mdl'
        record={**metadata,'model_race':race,'model_path':path,
            'eqdp_selection':trace,'imc_path':imc_path,'imc':imc}
        if slot=='Head':
            if self.gmp is None:self.gmp=self.pack.read('chara/xls/equipmentparameter/gimmickparameter.gmp')
            record['gmp']=gimmick_entry(self.gmp,model_set)
            if record['gmp']['value_hex']!='0000000000'and not self.preview_restricted_items:
                raise NotImplementedError('Nonempty GMP/visor state requires additional static head review')
            if self.preview_restricted_items:record['visor_state']='source_reference_closed'
        self.items[key]=record
        return record

    def model(self, item):
        path=item['model_path']
        if path not in self.models:
            if len(self.models)>=8:self.models.pop(next(iter(self.models)))
            self.models[path]=decode_model(self.pack.read(path))
        return self.models[path]

    def model_source(self,model_set,slot,*,imc=None):
        return equipment_source(self.race,model_set,slot,self.pbd,self.eqdp,
            allow_multi_edge=self.preview_restricted_items)

    def variant_supported(self,imc,*,model_set=None,slot=None):
        return bool(imc['material_id'])and not any(imc[k]for k in('decal','vfx','material_animation'))

    def deformation(self,source,bones):
        if source==self.race:return None
        if self.pbd.parent(self.race)==source:return self.pbd.direct_matrices(source,self.race)
        if not self.preview_restricted_items:
            raise NotImplementedError('Multi-edge equipment deformation is enabled in the interactive Demo only')
        # PBD entries map a parent reference to its child reference. Compose
        # column-vector transforms in source-to-target order, before skinning.
        chain=[];target=self.race
        while target!=source:
            parent=self.pbd.parent(target)
            if parent is None:raise NotImplementedError('Equipment model is outside the target PBD ancestry')
            chain.append((parent,target));target=parent
        result={name:np.eye(4) for name in bones}
        for parent,target in reversed(chain):
            matrices=self.pbd.direct_matrices(parent,target)
            if set(bones)-matrices.keys():
                raise NotImplementedError('Equipment deformation needs unresolved bone inheritance')
            result={name:matrices[name]@result[name] for name in bones}
        return result

    def equipment_mesh(self, source, visible, item):
        deform=self.mesh_deformation(source,item)
        reference=deform_mesh(source,deform) if deform is not None else source
        palette,joints=self.joint_binding(source,item)
        vertices=vertex_stream(source,reference.positions,reference.normals,deform,
            allow_uv_zw_nan=getattr(self,'preserve_equipment_uv_sentinels',False))
        transforms=np.sum(joints[source.joints]*source.weights[...,None,None],axis=1)
        positions=np.einsum('nij,nj->ni',transforms,np.column_stack((reference.positions,np.ones(len(vertices)))))[:,:3]
        ref=material_reference(source.material_name,self.base.pose['preset']['parameters'])
        mpath=self.equipment_material_path(ref,item);mraw=self.pack.read(mpath);material=material_info(mraw)
        path='shader/sm5/shpk/'+material['shader'];shader=self.pack.read(path)
        if not self.material_supported(path,shader,material):
            raise NotImplementedError('Equipment requires another reviewed opaque/transparent native family')
        if path not in self.base.packages:
            from source_session import shader_package
            self.base.packages[path]=shader_package(self.pack,path,shader)
        package=self.base.packages[path];count=source.weights.shape[1]
        plans=self.material_programs(package,material,count)
        constants,_,_=material_buffer(package,material);table=None;original_hash=None
        if material['dataset_bytes']:
            start,size=dataset_location(mraw)
            if material['color_table_dimensions']!='53' or size<2048:raise NotImplementedError('Unreviewed equipment color table')
            table=mraw[start:start+2048];original_hash=sha(table)
        result={'slot':item['slot'],'source_mesh':source.source_mesh,'vertices':vertices,'indices':visible.indices,
            'palette':palette,'posed_positions':positions,'material_path':mpath,'material':material,
            'constants':constants,'table':table,'shader_path':path,'plan':plans.get('direct',plans.get('gbuffer_color',next(iter(plans.values())))),'plans':plans,
            'transparent':False,'overlay':None,'source_sha256':sha(self.pack.read(item['model_path'])),
            'pose_position_error':None,'item_id':item['item_id'],'dyes':[0,0],
            'original_color_table_sha256':original_hash,'color_table_sha256':sha(table) if table else None,
            '_source_material':mraw}
        if getattr(self,'mesh_owned_joints',False):result['joint_matrices']=joints
        return self.finalize_equipment_mesh(result,source,item,package)

    def material_supported(self,path,shader,material):
        return path in SHADERS and sha(shader)==SHADERS[path] and not material['translucent']

    def equipment_material_path(self,reference,item):
        return character_material_path(self.pack,reference,self.base.pose['preset']['parameters'],item['imc']['material_id'])

    def material_programs(self,package,material,count):
        return {role:static_pass(package,material['shader_keys'],count,role)for role in('material','direct')}

    def finalize_equipment_mesh(self,result,source,item,package):return result

    def visible_meshes(self,meshes,slot,flags,mask,*,item=None):
        return outfit_visibility(meshes,slot,flags,mask)

    def fitted_head_neck(self,item):
        return None

    def mesh_deformation(self,source,item):
        return self.deformation(item['model_race'],source.bone_names)

    def joint_binding(self,source,item):
        if set(source.bone_names)-self.names.keys():
            raise NotImplementedError('Equipment extra bones need a reviewed static skeleton attachment')
        palette=np.asarray([self.names[name] for name in source.bone_names])
        return palette,self.base.skinning[palette]

    def dye_templates(self, original):
        if self.templates is None:
            self.templates=tuple(Templates(self.pack.read('chara/base_material/'+name))
                for name in ('stainingtemplate.stm','stainingtemplate_gud.stm'))
        return self.templates

    def dye_mesh(self, original, choice):
        table=original['table']
        if (choice.first or choice.second) and original['material']['dye_rows']:
            # Always derive from original MTRL rows, never the last dyed table.
            table=apply_dyes(original['_source_material'],choice.first,choice.second,*self.dye_templates(original))
        return {**original,'table':table,'dyes':[choice.first,choice.second],
            'color_table_sha256':sha(table) if table else None}

    def cache_identity(self, scene, selection):
        sources=[{'slot':m['slot'],'model':m['source_sha256'],'material':m['material']['sha256'],
            'indices':sha(m['indices'].tobytes()),'table':sha(m['table']) if m['table'] else None}
            for m in scene.meshes]
        identity={'region':'CN','client_version':self.base.version,'language':'chs','base':self.base.identity,
            'preview_restricted_items':self.preview_restricted_items,
            'schema_sha256':self.schema_sha256,'selection':selection,'resolved_sources':sources,
            'implementation_sha256':self.implementation_sha256}
        scene.outfit_cache_identity=sha(json.dumps(identity,sort_keys=True,ensure_ascii=False).encode())
        return scene.outfit_cache_identity

    def resolve(self, choice=GloveChoice(), *, feet=FeetChoice(), body=BodyChoice(), legs=LegsChoice(), head=HeadChoice(),
                head_visible=True, viera_ears_hidden=False):
        if type(head_visible) is not bool:raise TypeError('Head display must be a boolean')
        choices={'Gloves':choice,'Feet':feet,'Body':body,'Legs':legs,'Head':head}
        for slot,selected in choices.items():
            if not isinstance(selected,CHOICES[slot]):raise TypeError('Expected an immutable '+slot+' selection')
        scene=copy.copy(self.base)
        selections={slot:{'item_id':c.item_id,'dyes':[c.first,c.second]} for slot,c in choices.items()}
        state={'equipment':selections,'head_visible':head_visible}
        # Component visibility depends on original item metadata/EQP, not on
        # whether its eventual MDL/material implementation is supported. Keep
        # validating selected IDs and dyes, but prepare ONLY visible sources.
        items={slot:self.item_metadata(c.item_id,slot) for slot,c in choices.items() if c.item_id is not None}
        items.update(getattr(self,'r5_defaults',{}))
        if not items:
            scene.meshes=list(self.base.meshes)
            return scene,{'selection':selections['Gloves'],'selections':selections,'restored_original_base':True,
                'head_displayed':head_visible,'cache_identity':self.cache_identity(scene,state)}
        for slot,item in items.items():validate_dyes(choices[slot],item['dye_count'],self.stains)
        flags=self.eqp.resolve({slot:items[slot]['model_set'] if slot in items and (slot!='Head' or head_visible) else 0
            for slot in ('Head','Body','Gloves','Legs','Feet')})
        value=int(flags['flags'],16)
        if not flags['body_shows_head']and not self.preview_restricted_items:
            raise NotImplementedError('Body-provided head replacement requires additional review')
        if value&(1<<15)and not self.preview_restricted_items:
            raise NotImplementedError('Body EVP metadata requires additional review')
        if value&(1<<7)and not self.preview_restricted_items:
            raise NotImplementedError('Gorget interaction requires additional review')
        # These local EQP fields gate complete components, independently of
        # per-mesh attributes. Keep selected hidden items in state for restore.
        visible={'Body':True,'Legs':flags['body_shows_legs'],'Gloves':flags['body_shows_hands'],
            'Feet':flags['legs_show_feet'],'Head':head_visible and flags['body_shows_head'],
            'Tail':bool(value&(1<<13) and value&(1<<22))}
        if self.race in(1701,1801):visible['Head']=visible['Head']and head_allowed(value,self.race)
        items={slot:self.item(item['item_id'],slot)if visible[slot]else
            {**item,'resource_preparation':'skipped_hidden_component'}for slot,item in items.items()}
        head_indices={};head_report=None;hair_overrides={}
        # A body-provided hood replaces the Head equipment component. The
        # merged EQP already carries its own face/hair policy from that Body.
        if not flags['body_shows_head'] or ('Head' in items and head_visible):
            if self.head_parts is None:self.head_parts=PresetHead(self.base)
            head_item_displayed=visible['Head'] and 'Head' in items
            retained_neck=self.fitted_head_neck(items['Head']) if head_item_displayed else None
            neck_options={}if retained_neck is None else {'retained_neck':retained_neck}
            head_indices,head_report=self.head_parts.resolve(value,fixed_unmounted=self.preview_restricted_items,
                viera_ears_hidden=viera_ears_hidden and head_item_displayed,**neck_options)
            scene.viera_ear_toggle=head_item_displayed and head_report['ear_toggle_supported']
            if scene.viera_ear_toggle and viera_ears_hidden:
                state['viera_ears_hidden']=True
            visible['Face']=head_report['face_visible'] or (retained_neck is not None and
                any(slot=='Face' and len(selected) for (slot,_),selected in head_indices.items()))
            visible['Hair']=head_report['hair_visible']
            hair_pose=getattr(self,'hair_pose',None)
            if visible['Hair'] and hair_pose is not None:
                hair_overrides=hair_pose.overrides(self.base,head_report['hair_disabled_physics_groups'])
            if self.race in(1701,1801):visible['Zear']=head_report['ear_visible']
        visibility={};indices={};resolved_items={}
        for slot in CHOICES:
            if slot=='Head' and slot not in items:continue
            if not visible[slot]:
                visibility[slot]={'slot_hidden':True};continue
            item=items.get(slot)
            original=self.model(item) if item is not None else self.source_parts[slot]
            resolved,plan=self.visible_meshes(original,slot,value,item['imc']['attribute_mask'] if item is not None else 1023,item=item)
            visibility[slot]=plan
            if slot in items:resolved_items[slot]=(original,resolved)
            else:indices[slot]={m.source_mesh:m.indices for m in resolved}
        meshes=[]
        for mesh in self.base.meshes:
            if not visible.get(mesh['slot'],True):continue
            if mesh['slot'] in items:continue
            if (mesh['slot'],mesh['source_mesh']) in head_indices:
                selected=head_indices[mesh['slot'],mesh['source_mesh']]
                if len(selected):
                    override=hair_overrides.get(mesh['source_mesh'],{}) if mesh['slot']=='Hair' else {}
                    meshes.append({**mesh,**override,'indices':selected})
                continue
            if mesh['slot'] in indices:
                selected=indices[mesh['slot']][mesh['source_mesh']]
                if len(selected):meshes.append({**mesh,'indices':selected})
            else:meshes.append(mesh)
        for slot,item in items.items():
            if not visible[slot]:continue
            original,resolved=resolved_items[slot];plan=visibility[slot]
            # Unrelated equipment flags must not force geometry/program work.
            key=(slot,item['item_id'],tuple(plan['hidden_attributes']),tuple(plan['enabled_shapes']),
                tuple(plan['disabled_variant_attributes']))
            if slot=='Head' and head_report is not None:
                mode=head_report['hair_mode']
                key+=(mode,)
                item={**item,'head_deformation_mode':mode}
            if key not in self.prepared:
                if len(self.prepared)>=8:self.prepared.pop(next(iter(self.prepared)))
                self.prepared[key]=tuple(self.equipment_mesh(source,visible,item)
                    for source,visible in zip(original,resolved) if len(visible.indices))
            meshes.extend(self.dye_mesh(mesh,choices[slot]) for mesh in self.prepared[key])
        scene.meshes=meshes
        # Preserve the exact base camera for outfit/dye comparisons. Large
        # future equipment will require an explicit camera-fit policy.
        scene.bounds=self.base.bounds
        return scene,{'selection':selections['Gloves'],'selections':selections,'head_displayed':head_visible,'cache_identity':self.cache_identity(scene,state),
            'items':items,'item':items.get('Gloves'),'effective_eqp':flags,'visibility':visibility,
            'component_visibility':visible,
            'head_visibility':head_report,
            'body_visibility':visibility.get('Body'),'glove_visibility':visibility.get('Gloves'),
            'leg_visibility':visibility.get('Legs'),'foot_visibility':visibility.get('Feet'),
            'base_gloves_replaced':'Gloves' in items,'base_feet_replaced':'Feet' in items,
            'base_body_replaced':'Body' in items,'base_legs_replaced':'Legs' in items,
            'standalone':True,'game_visual_comparison_passed':False}
