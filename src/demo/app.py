"""Shared character engine for the Qt client and offline renderer checks."""
from __future__ import annotations

import base64
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, wait
from storage.transfer_progress import tracked
from contextlib import closing, contextmanager
import hashlib
from io import BytesIO
import json
import math
from pathlib import Path
import secrets
import sqlite3
import struct
import subprocess
import sys
import threading
import time
import weakref

from app_paths import paths,AppPaths,_atomic_json
from render.studio_lighting import sampling_scale,enhancement_mode,point_lights_enabled
from storage.outfit_categories import serialized_outfit_write
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
SLOTS={'Head':'头部','Body':'上装','Gloves':'手部','Legs':'下装','Feet':'脚部',
    'Ears':'耳饰','Neck':'项链','Wrists':'手镯','FingerR':'右戒指','FingerL':'左戒指'}
GROUPS={'防具':['Head','Body','Gloves','Legs','Feet'],'饰品':['Ears','Neck','Wrists','FingerR','FingerL']}
GAME=Path('G:/Games/FF14/Final Fantasy XIV/最终幻想XIV')
DEFAULT_PRESET=GAME/'game/My Games/FINAL FANTASY XIV - A Realm Reborn/test.dat'
EXAMPLE={'Head':52424,'Body':52620,'Gloves':52430,'Legs':52629,'Feet':42675}
MIN_ZOOM=.1
MAX_ZOOM=8


def database(catalog=None):
    path = Path(catalog) if catalog is not None else ROOT/'artifacts/cn-data/catalog.sqlite'
    conn=sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)
    conn.row_factory=sqlite3.Row
    return conn


def empty_outfit():return {slot:{'item_id':None,'first':0,'second':0}for slot in SLOTS}


def filter_source_outfit(state, catalog):
    """Filter a copy at application time; saved plates retain their original IDs."""
    from weapons.weapons import COMBAT_CATEGORIES
    from resources.benchmark_equipment import is_local_item
    if not any(choice['item_id'] for group in ('equipment', 'weapons') for choice in state.get(group, {}).values()):
        return ()
    notices = []
    with closing(database(catalog)) as db:
        stains = {row[0] for row in db.execute('SELECT stain_id FROM dyes')}
        for group in ('equipment', 'weapons'):
            for slot, choice in state.get(group, {}).items():
                identifier = choice['item_id']
                if identifier is None:
                    continue
                row = db.execute('SELECT name,slot,ui_category,dye_count FROM equipment WHERE item_id=?',
                                 (identifier,)).fetchone()
                expected = 'FingerL' if slot == 'FingerR' else slot
                if row is None or row['slot'] != expected or (group == 'weapons' and row['ui_category'] not in COMBAT_CATEGORIES and not is_local_item(identifier)):
                    state[group][slot] = {'item_id': None, 'first': 0, 'second': 0}
                    notices.append(f'当前资料缺少 {SLOTS.get(slot, slot)} #{identifier}，已跳过。')
                    continue
                for channel, key in enumerate(('first', 'second'), 1):
                    dye = choice[key]
                    if dye and (dye not in stains or channel > row['dye_count']):
                        choice[key] = 0
                        notices.append(f'「{row["name"]}」的第 {channel} 区染剂 #{dye} 不可用，已跳过。')
    return tuple(notices)


def parse_state(raw):
    if not isinstance(raw,dict):raise ValueError('模版数据格式不正确')
    equipment=raw.get('equipment',{})
    if not isinstance(equipment,dict)or set(equipment)-set(SLOTS):raise ValueError('存在未接入的装备部位')
    result=empty_outfit()
    for slot,choice in equipment.items():
        if not isinstance(choice,dict)or set(choice)-{'item_id','first','second','mod'}:raise ValueError('装备数据格式不正确')
        item=choice.get('item_id');first=choice.get('first',0);second=choice.get('second',0)
        if item is not None and(type(item)is not int or not 1<=item<=1000000):raise ValueError('装备编号不正确')
        if any(type(v)is not int or not 0<=v<=254 for v in(first,second)):raise ValueError('染剂编号不正确')
        if item is None and(first or second):raise ValueError('空部位不能染色')
        result[slot]={'item_id':item,'first':first,'second':second}
        if choice.get('mod'):
            from r5_store import check_selection,LABELS
            from r5_categories import BASE_SLOTS
            # Empty-slot references are checked against the chosen package
            # and style by Customized, after the library is available.
            if slot not in LABELS or (item is None and slot not in BASE_SLOTS):raise ValueError('装备替换部位无效')
            result[slot]['mod']=check_selection(choice['mod'])
    yaw=raw.get('yaw',0);zoom=raw.get('zoom',1);visible=raw.get('head_visible',True)
    pitch=raw.get('pitch',0);pan=raw.get('pan',0);pan_x=raw.get('pan_x',0)
    roll=raw.get('roll',0)
    effects_visible=raw.get('effects_visible',True)
    character_visible=raw.get('character_visible',True)
    visor=raw.get('visor',False)
    viera_ears_hidden=raw.get('viera_ears_hidden',False)
    if type(yaw)not in(int,float)or not math.isfinite(yaw)or not -3600<=yaw<=3600:raise ValueError('观察角度不正确')
    if type(zoom)not in(int,float)or not math.isfinite(zoom)or not MIN_ZOOM<=zoom<=MAX_ZOOM:raise ValueError('缩放范围不正确')
    if type(visible)is not bool:raise ValueError('头饰显示状态不正确')
    if type(visor)is not bool:raise ValueError('头部装备调整状态不正确')
    if type(viera_ears_hidden)is not bool:raise ValueError('维埃拉耳朵显示状态不正确')
    if type(effects_visible)is not bool:raise ValueError('特效显示状态不正确')
    if type(character_visible)is not bool:raise ValueError('角色模型显示状态不正确')
    if type(pitch)not in(int,float)or not math.isfinite(pitch)or not -65<=pitch<=65:raise ValueError('俯仰角度不正确')
    if type(roll)not in(int,float)or not math.isfinite(roll)or not -180<=roll<=180:raise ValueError('视角倾斜角度不正确')
    if type(pan)not in(int,float)or not math.isfinite(pan):raise ValueError('相机平移范围不正确')
    if type(pan_x)not in(int,float)or not math.isfinite(pan_x):raise ValueError('相机水平平移范围不正确')
    from animation.pose_preview import validate_pose
    pose=validate_pose(raw.get('pose','default'))
    from character.facewear import selection as facewear_selection
    facewear=facewear_selection(raw.get('facewear'))
    from weapons.weapons import selection as weapon_selection,WEAPON_SLOTS
    weapons=weapon_selection(raw.get('weapons'));view=raw.get('preview_mode','character');focus=raw.get('weapon_focus','MainHand')
    if view not in ('character', 'weapon', 'monster', 'pet') or focus not in WEAPON_SLOTS:
        raise ValueError('预览模式不正确')
    secondary=raw.get('weapon_secondary_visible',True)
    if type(secondary)is not bool:raise ValueError('武器关联部件显示参数不正确')
    weapon_drawn=raw.get('weapon_drawn',False)
    if type(weapon_drawn)is not bool:raise ValueError('武器拔出参数不正确')
    state={'equipment':result,'head_visible':visible,'effects_visible':effects_visible,'yaw':float(yaw),'zoom':float(zoom),'pitch':float(pitch),'pan':float(pan),'pan_x':float(pan_x)}
    if raw.get('body_mod'):
        from r5_layers import checked
        state['body_mod']=checked(raw['body_mod'])
    if roll:state['roll']=float(roll)
    if pose!='default':state['pose']=pose
    if visor:state['visor']=True
    if viera_ears_hidden:state['viera_ears_hidden']=True
    if any(facewear):state['facewear']=facewear
    if weapons:state['weapons']=weapons
    if view!='character':state['preview_mode']=view
    if view == 'monster':
        if type(raw.get('monster_effects', True)) is not bool:
            raise ValueError('魔物特效开关不正确')
        state['monster_effects'] = raw.get('monster_effects', True)
        monster = raw.get('monster')
        if monster is not None:
            import re
            if not isinstance(monster, str) or re.fullmatch(r'm[0-9]{1,6}|b[0-9]{1,6}:[0-9]{1,6}', monster) is None:
                raise ValueError('魔物条目编号不正确。')
            state['monster'] = monster
        seconds = raw.get('monster_time', 0.)
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or not 0 <= seconds <= 86400:
            raise ValueError('魔物预览时间不正确。')
        if seconds:
            state['monster_time'] = float(seconds)
    if view == 'pet':
        import re
        pet = raw.get('pet')
        if pet is not None:
            if not isinstance(pet, str) or re.fullmatch(r'[csj][1-9][0-9]{0,5}', pet) is None:
                raise ValueError('宠物条目编号不正确。')
            state['pet'] = pet
        for field, default in (('pet_perched', False), ('pet_effects', True)):
            value = raw.get(field, default)
            if type(value) is not bool:
                raise ValueError('宠物预览设置不正确。')
            if value != default and (pet or field == 'pet_effects'):
                state[field] = value
        seconds = raw.get('pet_time', 0.)
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or not 0 <= seconds <= 86400:
            raise ValueError('宠物预览时间不正确。')
        if seconds and pet and not state.get('pet_perched'):
            state['pet_time'] = float(seconds)
    if focus!='MainHand':state['weapon_focus']=focus
    if not secondary:state['weapon_secondary_visible']=False
    if weapon_drawn:state['weapon_drawn']=True
    if not character_visible:state['character_visible']=False
    from animation.emote_preview import selection as emote_selection
    if raw.get('mount') is not None:
        from character.mounts import selection as mount_selection
        state['mount'] = mount_selection(raw['mount'])
    if type(raw.get('mount_effects', True)) is not bool:
        raise ValueError('坐骑特效开关不正确')
    if not raw.get('mount_effects', True):
        state['mount_effects'] = False
    from character.fashion_accessories import selection as ornament_selection, pose_selection as ornament_pose_selection
    ornament=ornament_selection(raw.get('ornament'))
    if ornament is not None:state['ornament']=ornament
    ornament_pose=ornament_pose_selection(raw.get('ornament_pose',0))
    if ornament is not None and ornament_pose:state['ornament_pose']=ornament_pose
    emote=emote_selection(raw.get('emote'))
    if emote is not None and view=='character':
        state['emote']=emote
        opt=raw.get('motion_options',{})
        if isinstance(opt,dict) and opt:state['motion_options']={k:v for k,v in opt.items() if k in ('stationary','face','camera') and type(v)is bool}
    expression=raw.get('expression')
    if expression is not None:
        if type(expression)is not int or not 0<expression<65536:raise ValueError('面部表情编号不正确')
        if view=='character':state['expression']=expression
    if raw.get('portrait') is not None:
        from animation.portrait_pose import selection as portrait_selection
        portrait = portrait_selection(raw['portrait'])
        if portrait:
            state['portrait'] = portrait
    return state


def equipment_rows(slot,query='',offset=0,limit=60,*,grouped=False,model_set=None,library=None,favorites_only=False,tags=(),favorite_snapshot=None,min_level=None,max_level=None):
    if slot not in SLOTS:raise ValueError('部位尚未接入原型')
    if not 0<=offset<=50000 or not 1<=limit<=100:raise ValueError('分页范围不正确')
    if model_set is not None and(type(model_set)is not int or not 0<model_set<=65535):raise ValueError('装备模型目录不正确')
    from catalog.catalogue import equipment_rows as rows
    with closing(database(library.catalog if library is not None else None))as conn:
        if library is not None:return library.equipment_rows(conn,slot,query,offset,limit,grouped=grouped,model_set=model_set,
            preferred_item=EXAMPLE.get(slot,0),favorites_only=favorites_only,tags=tags,favorite_snapshot=favorite_snapshot,min_level=min_level,max_level=max_level)
        return rows(conn,slot,query,offset,limit,grouped=grouped,model_set=model_set,preferred_item=EXAMPLE.get(slot,0),min_level=min_level,max_level=max_level)


def parse_startup_state(raw):
    if not isinstance(raw,dict):return parse_state(raw)
    return parse_state({**raw,'yaw':0,'pitch':0,'roll':0,'pan':0,'pan_x':0,'zoom':1,'pose':'default','emote':None,'expression':None,'portrait':None,'ornament':None,'ornament_pose':0,'mount':None,'head_visible':True,'character_visible':True,'preview_mode':'character','weapon_focus':'MainHand','weapon_drawn':False})


class DemoEngine:
    """All native GPU and SQLite outfit work stays on one dedicated thread."""
    catalog_path = None
    def __init__(self,game,preset,*,preset_directory=None,native_hwnd=None,startup_session=None,defer_native_present=False,studio=None,load_cancel=None,preview_factory=None,comparison_library=None,benchmark_path='',benchmark_appearance=None):
        from render.studio_lighting import options
        self.studio=options(studio)
        self.game=game.resolve();self.default_preset=preset.resolve();self.character=None;self.renderer=None
        self.catalog_path=ROOT/'artifacts/cn-data/catalog.sqlite'
        self.preset_directory=Path(preset_directory)if preset_directory is not None else AppPaths(ROOT).presets
        self.rendered_parameters=None;self.appearance_is_preview=False;self.characters=None
        self.external_rig = None
        self.external_pose = None
        self.native_hwnd=native_hwnd;self.effect_frame=30.
        self.startup_session=startup_session;self.startup_session_prepared=False
        self.comparison_library=comparison_library
        self.benchmark_path=benchmark_path
        self.benchmark_appearance=benchmark_appearance
        self.preview_factory = preview_factory
        self.preview_asset_selector = None
        self.preview_startup_error = None
        self.defer_native_present=defer_native_present;self.initial_state={}
        self.export_hold=None
        self.item_icons=None  # Resource indexes are opened on the worker below.
        from storage.transfer_progress import TransferProgress,bind
        from resources.network_cancellation import LoadCancellation
        self.load_cancel=load_cancel if load_cancel is not None else LoadCancellation()
        self.transfer_progress=TransferProgress(cancel=self.load_cancel)
        self.pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='WardrobeGPU',initializer=bind,initargs=(self.transfer_progress,))
        self.palette_pool = None
        self.lock=threading.RLock();self.status='loading';self.message='正在读取游戏资源与外观预设…'
        self.images=OrderedDict();self.presets={};self.last=None;self.last_scene=None;self.error=None;self.scene_cache=OrderedDict()
        from storage.cache_budget import SystemMemoryPressure
        self.system_memory_pressure = SystemMemoryPressure()
        self.data=AppPaths(ROOT).user;self.data.mkdir(parents=True,exist_ok=True)
        self.token=secrets.token_urlsafe(24);self.ready=self.pool.submit(self.initialize)

    def image_record(self,image):
        if image is None:return None  # Native presentation has no CPU image.
        output=BytesIO();image.save(output,format='PNG');raw=output.getvalue();key=hashlib.sha256(raw).hexdigest()
        with self.lock:
            self.images[key]=raw;self.images.move_to_end(key)
            while len(self.images)>20:self.images.popitem(last=False)
        return '/api/image/'+key+'.png'

    def register_preset(self,path,identifier=None):
        from preset_character import import_preset
        path=self.library.path(Path(path).name)
        record=import_preset(path);p=record['parameters'];key=hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:24]
        if identifier is not None:key=identifier
        from cn_character import reviewed_identity,CLANS
        reviewed_identity(p)
        from storage.presets import display_name
        entry={'id':key,'name':display_name(path,record),'file_name':path.name,
            'clan':CLANS[p['tribe']],'face':p['face'],'hair':p['hair'],
            'parameters':p,'sha256':record['source_sha256'],'app_owned':True}
        with self.lock:self.presets[key]=(path,entry)
        return entry

    def refresh_presets(self):
        entries={key:(path,entry)for key,path,entry in self.library.scan()}
        with self.lock:self.presets=entries

    @tracked
    def initialize(self):
        try:
            self.load_cancel.check()
            from catalog.source_catalogue import catalogue_path,with_benchmark_equipment
            self.catalog_path = catalogue_path(self.game, ROOT)
            benchmark_error=None
            if self.benchmark_path and self.benchmark_appearance is None:
                from resources.benchmark_appearance import load_benchmark_appearance
                try:self.benchmark_appearance=load_benchmark_appearance(self.benchmark_path)
                except (OSError,ValueError,NotImplementedError) as error:benchmark_error=error
            benchmark_equipment=getattr(self.benchmark_appearance,'equipment',None)
            self.catalog_path=with_benchmark_equipment(self.catalog_path,ROOT,benchmark_equipment)
            self.load_cancel.check()
            from resources.icons import ItemIcons
            self.item_icons=ItemIcons(self.game,benchmark=self.benchmark_appearance)
            from ff14_readonly import SqPack
            from prepared_preset_store import PreparedPresetStore
            from static_hair_scene import StaticHairScenes
            from render_preset_materials import NATIVE_PROFILE,PresetMaterialRenderer
            from render.studio_shadow import StudioShadow,active as shadow_enabled
            from render.joint_palettes import FrameJointPalettes
            from render.temporal_history import mesh_key
            from static_material_inputs import camera_payload, joint_payload
            import numpy as np
            native_hwnd=self.native_hwnd
            defer_native_present=self.defer_native_present
            class PreviewRenderer(PresetMaterialRenderer):
                zoom=1.;pitch=0.;roll=0.;pan=0.;pan_x=0.
                reuse_joint_palette=True
                reuse_validated_palettes=True
                prepare_animated_joint_palettes=True
                overlap_animated_joint_palettes=True
                reuse_frame_constants=True
                reuse_preview_uploads=True
                reuse_animated_indices=True
                reuse_character_layer=True
                reuse_temporal_character_layers=True
                native_composition_graph=True
                native_scene_graph=True
                def create(self,*args,**kwargs):
                    pointer=super().create(*args,**kwargs)
                    owner=getattr(self,'_effect_scope',None)
                    if owner is not None and hasattr(self,'memory_residency'):
                        if not hasattr(owner,'_owned_gpu'):owner._owned_gpu={}
                        owner._owned_gpu[id(pointer)]=pointer
                    return pointer
                def __init__(self,*args,offscreen=False,**kwargs):
                    self.context_functions={};self.geometry_buffers=OrderedDict();self.geometry_pointers=set();self.geometry_bytes=0
                    self.geometry_identities=OrderedDict();self.reuse_geometry_identity=True
                    self.frame_constant_buffers=None;self.frame_constant_pointers=set()
                    self.frame_joint_palettes = None
                    self.frame_joint_payloads = {}
                    self.frame_joint_view = None
                    self.frame_sources = None
                    self.frame_samplers = None
                    self.validated_joint_palettes = None
                    self.native_surface=None;self.material_glow=None;self.material_glow_enabled=True;self.pending_effect_draw=None;self.edge_antialias=None;self.multisample_scene=None;self.studio_points=None;self.studio_shadow=None;self.studio_image=None
                    self.cloth_interior = None
                    self.point_lights_active = False
                    super().__init__(*args,**kwargs)
                    from render.character_layer import CharacterLayer, TemporalCharacterLayers
                    from render.material_bindings import MaterialBindings, MaterialRoutes
                    from render.native_submit import NativeSubmit
                    from render.preview_uploads import PreviewUploads
                    self.material_bindings = MaterialBindings()
                    self.material_routes = MaterialRoutes()
                    self.reuse_material_routes = True
                    self.native_submit = NativeSubmit.for_renderer(self)
                    self.preview_uploads = PreviewUploads(self)
                    self.character_layer=CharacterLayer(self);self.capture_character_layer=False
                    self.temporal_character_layers=TemporalCharacterLayers(self);self.frame_character_layer=None
                    if native_hwnd and not offscreen:
                        from render.native_surface import NativeSurface
                        self.native_surface=NativeSurface(self,native_hwnd,present_enabled=not defer_native_present)

                def texture(self,format_,bind,usage=0,cpu=0):
                    if format_==10 and bind==32:bind=40
                    return super().texture(format_,bind,usage,cpu)

                def _draw_scene(self,scene,yaw,**inputs):
                    native=self.native_submit
                    if (not self.native_scene_graph or not self.native_composition_graph
                            or getattr(native,'composition_present',None) is None):
                        return super()._draw_scene(scene,yaw,**inputs)
                    mode=enhancement_mode(getattr(self,'studio_options',{}))
                    with native.fullscreen_frame(defer_post=mode!='dlaa'), native.composition_graph(True):
                        return super()._draw_scene(scene,yaw,**inputs)

                def finish_rendered_scene(self,scene,camera,view):
                    native=self.native_submit
                    mode=enhancement_mode(getattr(self,'studio_options',{}))
                    try:
                        if getattr(native,'fullscreen',None) is None or native.fullscreen_passes is not None:
                            self.draw_scene_extras(scene,camera,view)
                            return self.finish_scene_composition()
                        with native.fullscreen_frame(defer_post=mode!='dlaa'), \
                                native.composition_graph(self.native_composition_graph):
                            self.draw_scene_extras(scene,camera,view)
                            return self.finish_scene_composition()
                    except Exception:
                        if self.material_glow is not None:self.material_glow.prepared_token=None
                        raise

                def finish_scene_composition(self):
                    output=self.color
                    if self.material_glow_enabled:
                        if self.material_glow is None:raise ValueError('Original postprocess inputs were not prepared')
                        layer=self.frame_character_layer
                        output=self.material_glow.apply(self.color,*self.post_camera,
                            draw_layer2=self.pending_effect_draw,
                            base_token=(id(self.character_layer),self.character_layer.captures)
                                if self.reuse_character_layer and self.character_layer.key is not None
                                and not getattr(self,'has_early_action_effects',False) else None,
                            prepared=layer.prepared_post() if layer is not None else None)
                        if layer is not None and layer.temporal and not layer.post_ready:
                            if self.native_submit is not None:self.native_submit.flush_fullscreen()
                            self.temporal_character_layers.capture(layer.capture_post,self.material_glow)
                    return self.finish_scene_quality(output)

                def finish_scene_quality(self,output):
                    mode=getattr(self,'studio_options',{}).get('antialiasing','off')
                    enhancement=enhancement_mode(getattr(self,'studio_options',{}))
                    if enhancement!='off':
                        if enhancement=='dlaa' and self.native_submit is not None:
                            self.native_submit.flush_fullscreen()
                        try:
                            output=self.dlaa.apply(output,offset=getattr(self,'dlaa_offset',(0.,0.)),
                                                   reset=getattr(self,'dlaa_sample',0)==0)
                        except OSError as error:
                            self.dlaa.close();self.dlaa=None
                            # A failed evaluation invalidates this session, not
                            # the adapter's detected capability. Allow the next
                            # frame to initialize a clean session and recover.
                            raise
                        if getattr(self,'frozen_dlaa',False) and getattr(self,'dlaa_sample',7)!=7:
                            return None,None
                    if mode=='smaa':
                        if self.edge_antialias is None:
                            from render.edge_antialias import EdgeAntialias
                            self.edge_antialias=EdgeAntialias(self)
                        output=self.edge_antialias.apply(output)
                    elif self.edge_antialias is not None:
                        self.edge_antialias.close();self.edge_antialias=None
                    output_size=(self.width,self.height)
                    if mode in ('fxaa','ssaa','ssaa8','maximum'):
                        from render.supersampling import SupersamplingResolve
                        if getattr(self,'supersampling_resolve',None)is None:self.supersampling_resolve=SupersamplingResolve(self)
                        if mode!='fxaa':output_size=self.preview_size
                        if mode in ('ssaa8','maximum') and getattr(self,'spatial_sample',None) is not None:
                            output=self.supersampling_resolve.accumulate(output,output_size,first=self.spatial_group==0,two_pass=mode=='ssaa8')
                        else:
                            output=self.supersampling_resolve.apply(output,output_size,fxaa=mode=='fxaa')
                    elif getattr(self,'supersampling_resolve',None)is not None:
                        self.supersampling_resolve.close();self.supersampling_resolve=None
                    if getattr(self,'spatial_sample',None) is not None:
                        self.spatial_output=output
                        if getattr(self,'spatial_finish_in_pass',False):
                            self.spatial_finished_in_pass=True
                            return self.output_frame(output,getattr(self,'preview_size',output_size))
                        return None,None
                    return self.output_frame(output,output_size)

                def output_frame(self,output,output_size):
                    if self.native_surface:
                        self.native_surface.present(output)
                        return None,None
                    original=self.color;original_size=(self.width,self.height)
                    try:
                        self.color=output;self.width,self.height=output_size
                        return super().finish_scene_frame()
                    finally:self.color=original;self.width,self.height=original_size

                def read_target(self,resource,desc):
                    native=getattr(self,'native_submit',None)
                    if native is not None:native.flush_fullscreen()
                    return super().read_target(resource,desc)

                def resize_native(self,width,height):
                    if self.native_surface:
                        self.resize_targets(width,height,surface=self.native_surface)

                def resize_targets(self,width,height,*,surface=None):
                    """Resize owned render targets for a window or image export."""
                    from d3d11_debug import P,TextureDesc
                    import ctypes as c
                    width=max(64,int(width));height=max(64,int(height))
                    display_size=(width,height)
                    scale=sampling_scale(getattr(self,'studio_options',{}))
                    width*=scale;height*=scale
                    if max(width,height)>16384:raise ValueError('预览尺寸超过D3D11支持的16384像素上限')
                    if(width,height)==(self.width,self.height):
                        if surface:
                            surface.resize(*display_size)
                        self.preview_size=display_size
                        return
                    self.invalidate_character_layers()
                    self.context(110,[])
                    allocated=[]
                    try:
                        for format_,bind,view_method in ((10,40,9),(40,64,10)):
                            texture=self.create(5,[P,P],c.byref(TextureDesc(width,height,1,1,format_,1,0,0,bind,0,0)),None)
                            allocated.append(texture)
                            allocated.append(self.create(view_method,[P,P],texture,None))
                    except Exception:
                        for pointer in allocated[::-1]:self.resources.remove(pointer);self.probe.release(pointer)
                        raise
                    try:
                        if surface:
                            # Drop the SRV before replacing the window target.
                            surface.release(surface.source_srv)
                            surface.source_srv=None;surface.source=None
                            surface.resize(*display_size)
                    except Exception:
                        for pointer in allocated[::-1]:self.resources.remove(pointer);self.probe.release(pointer)
                        raise
                    old=[self.color,self.rtv,self.depth,self.dsv]+[p for target in self.gbuffers for p in target]
                    for pointer in old:self.resources.remove(pointer);self.probe.release(pointer)
                    self.gbuffers=[];self.width=width;self.height=height
                    self.color,self.rtv,self.depth,self.dsv=allocated
                    self.preview_size=display_size

                def close(self):
                    if getattr(self,'dlaa',None) is not None:self.dlaa.close();self.dlaa=None
                    if self.cloth_interior is not None:
                        self.cloth_interior.close()
                        self.cloth_interior = None
                    if hasattr(self,'hidden_character_meshes'):self.hidden_character_meshes.partitions.clear()
                    if self.studio_image:self.studio_image.close();self.studio_image=None
                    if self.studio_points:self.studio_points.close();self.studio_points=None
                    if self.studio_shadow:self.studio_shadow.close();self.studio_shadow=None
                    if self.multisample_scene:self.multisample_scene.close();self.multisample_scene=None
                    if getattr(self,'supersampling_resolve',None)is not None:self.supersampling_resolve.close()
                    if self.native_surface:self.native_surface.close()
                    if self.edge_antialias:self.edge_antialias.close()
                    if self.material_glow:self.material_glow.close()
                    if hasattr(self,'character_layer'):self.character_layer.close()
                    if hasattr(self,'temporal_character_layers'):self.temporal_character_layers.close()
                    if hasattr(self,'preview_uploads'):self.preview_uploads.close()
                    self.material_bindings = None
                    routes = getattr(self, 'material_routes', None)
                    if routes is not None:
                        routes.clear()
                    self.validated_joint_palettes = None
                    if hasattr(self,'benchmark_native_plans'):self.benchmark_native_plans.clear()
                    if hasattr(self,'benchmark_native_customizations'):self.benchmark_native_customizations.clear()
                    return super().close()

                dlaa_support = None

                def check_dlaa_support(self):
                    if self.dlaa_support is None:
                        from render.dlaa import detect_support
                        self.dlaa_support = detect_support(self)
                    return self.dlaa_support

                def draw_scene(self,scene,yaw):
                    mode=getattr(self,'studio_options',{}).get('antialiasing')
                    enhancement=enhancement_mode(getattr(self,'studio_options',{}))
                    temporal_enabled=enhancement!='off'
                    if getattr(self,'active_enhancement',None)!=enhancement and getattr(self,'dlaa',None) is not None:
                        self.dlaa.close();self.dlaa=None
                    self.active_enhancement=enhancement
                    if enhancement=='dlaa':
                        support=self.check_dlaa_support()
                        if not support['supported']:raise ValueError(support['reason'])
                    if temporal_enabled:
                        if getattr(self,'dlaa',None) is None:
                            if enhancement=='taa':
                                from render.temporal_aa import TemporalAA
                                self.dlaa=TemporalAA(self)
                            else:
                                from render.dlaa import Dlaa
                                self.dlaa=Dlaa(self)
                        self.dlaa.prepare()
                    if (mode in ('ssaa8','maximum') or temporal_enabled) and getattr(self,'spatial_sample',None) is None:
                        return self.draw_spatial_samples(scene,yaw,mode,temporal_enabled)
                    studio=getattr(self,'studio_options',{})
                    use_shadow=shadow_enabled(studio) and self.lighting==NATIVE_PROFILE
                    self.effect_point_lights = getattr(scene, 'effect_point_lights', ())
                    self.point_lights_active=bool(self.effect_point_lights) or point_lights_enabled(studio.get('lights',()))
                    if self.native_submit is not None:
                        self.native_submit.material_features = int(self.point_lights_active)
                    if self.studio_shadow and not use_shadow:
                        self.studio_shadow.close();self.studio_shadow=None
                    if self.studio_points and not use_shadow and not self.point_lights_active:
                        self.studio_points.close();self.studio_points=None
                    if getattr(self,'studio_options',{}).get('antialiasing')!='msaa4'and self.multisample_scene:
                        self.multisample_scene.close();self.multisample_scene=None
                    self.animation_geometry=bool(getattr(scene,'emote',None)or getattr(scene,'expression',None)
                                                 or getattr(scene,'mount_source',None) is not None
                                                 or getattr(scene,'portrait_pose',False))
                    self.frame_joints={};self.frame_joint_payloads.clear();self.frame_constant_buffers={};self.frame_constant_pointers=set()
                    self.frame_sources = {}
                    self.frame_samplers = {}
                    if self.reuse_preview_uploads:
                        self.preview_uploads.begin()
                    try:
                        camera,view=self.camera_inputs(scene,yaw)
                        if temporal_enabled and not getattr(self,'frozen_dlaa',False):
                            camera=self.dlaa.history.begin(self.meshes_for_draw(scene),scene.skinning,
                                camera,view,self.sample_offset,getattr(self,'temporal_state',{}),
                                self.studio_options,getattr(scene,'effect_frame',None))
                        key=self.character_layer_key(camera,view)
                        layer=self.select_character_layer(scene,key,mode,temporal_enabled)
                        self.frame_character_layer=layer
                        if layer is not None and layer.matches(scene,key):
                            return self.draw_character_layer(layer,scene,camera,view)
                        if self.reuse_joint_palette and self.reuse_validated_palettes and not self.animation_geometry:
                            meshes=self.meshes_for_draw(scene)
                            prepared=self.validated_joint_palettes
                            if prepared is None or not prepared.matches(meshes,scene.skinning):
                                prepared=FrameJointPalettes(meshes,scene.skinning)
                                self.validated_joint_palettes=prepared
                            prepared.views.clear()
                            prepared.native_views.clear()
                            self.frame_joint_palettes=prepared
                        # Failed base draws must not leave a key that could
                        # reuse Gbuffers partially overwritten by that draw.
                        if layer is not None:layer.invalidate()
                        self.capture_character_layer=layer is not None
                        if self.reuse_material_routes and getattr(self, 'character_visible', True):
                            self.material_routes.begin(scene, (studio.get('material_environment'),
                                self.lighting, self.native_fringe_states, self.native_material_alpha_clip()))
                        elif self.material_routes.sources:
                            self.material_routes.clear()
                        if use_shadow:
                            if self.studio_shadow is None:
                                self.studio_shadow=StudioShadow(self)
                            self.studio_shadow.ensure(scene,self.meshes_for_draw(scene),studio['ambient_direction'])
                        return super().draw_scene(scene,yaw,camera_state=(camera,view))
                    except Exception:
                        self.invalidate_character_layers()
                        if temporal_enabled and getattr(self,'dlaa',None) is not None:self.dlaa.history.invalidate()
                        raise
                    finally:
                        self.capture_character_layer=False
                        self.frame_character_layer=None
                        self.pending_effect_draw=None
                        self.frame_joints={};self.frame_constant_buffers=None;self.frame_constant_pointers=set()
                        self.frame_joint_payloads.clear()
                        self.frame_joint_view = None
                        self.frame_sources = self.frame_samplers = None
                        self.material_routes.active = False
                        self.frame_joint_palettes = None
                        self.preview_uploads.end()
                        self.animation_geometry=False
                        if hasattr(self,'memory_residency'):
                            from resources.resource_residency import prune_effect_resources
                            prune_effect_resources(self)

                def draw_spatial_samples(self,scene,yaw,mode,temporal_enabled):
                    self.character_layer.invalidate()
                    device_present=(self.native_surface is not None and
                                    getattr(self.native_submit,'frame_present',None) is not None)
                    self.spatial_finished_in_pass=False
                    try:
                        if temporal_enabled and getattr(self,'frozen_dlaa',False):
                            from render.dlaa import OFFSETS
                            offsets=OFFSETS
                        else:
                            offsets=((0.,0.),)
                        groups=((- .25,-.25),(.25,-.25),(-.25,.25),(.25,.25)) if mode=='maximum' else ((0.,0.),)
                        if mode=='ssaa8':groups=((-.25,-.25),(.25,.25))
                        for group,base_offset in enumerate(groups):
                            self.spatial_group=group
                            for index,offset in enumerate(offsets):
                                if temporal_enabled and not getattr(self,'frozen_dlaa',False):
                                    from render.dlaa import OFFSETS
                                    offset=OFFSETS[self.dlaa.history.serial%len(OFFSETS)]
                                self.spatial_sample=group*len(offsets)+index
                                self.dlaa_sample=index
                                self.sample_offset=tuple(base+delta for base,delta in zip(base_offset,offset))
                                self.dlaa_offset=self.sample_offset
                                self.spatial_finish_in_pass=(device_present and group==len(groups)-1
                                                              and index==len(offsets)-1)
                                result=self.draw_scene(scene,yaw)
                        if self.spatial_finished_in_pass:return result
                        return self.output_frame(self.spatial_output,getattr(self,'preview_size',(self.width,self.height)))
                    finally:
                        self.spatial_sample=None;self.sample_offset=(0.,0.);self.spatial_output=None
                        self.spatial_group=None;self.dlaa_sample=None;self.dlaa_offset=(0.,0.)
                        self.spatial_finish_in_pass=False;self.spatial_finished_in_pass=False

                def draw_multisample_materials(self,scene,meshes,shared,view,*,room_plans=None):
                    if getattr(self,'studio_options',{}).get('antialiasing')!='msaa4':return False
                    if self.cloth_interior is not None:
                        self.cloth_interior.close()
                        self.cloth_interior = None
                    if self.multisample_scene is None:
                        from render.multisample_scene import MultisampleScene
                        self.multisample_scene=MultisampleScene(self)
                    self.multisample_scene.draw(scene,meshes,shared,view,room_plans=room_plans);return True

                def clear_scene_color(self,target):
                    capture_background=getattr(self,'capture_background',None)
                    if capture_background is not None:
                        from d3d11_debug import P,F
                        self.context(50,[P,P],target,(F*4)(*capture_background))
                        return
                    if getattr(self,'studio_options',{}).get('background') == 'starfield':
                        if self.studio_image is None:
                            from render.studio_background import StudioBackground
                            self.studio_image = StudioBackground(self)
                        self.studio_image.draw(target)
                    else:
                        if self.studio_image is not None:
                            self.studio_image.close()
                            self.studio_image = None
                        super().clear_scene_color(target)

                def draw_cloth_interiors(self, scene, meshes, shared, view):
                    # Writing backing depth can incorrectly occlude an item's
                    # forward-blended trim or glass. Keep those items native.
                    blended_items = {mesh.get('item_id') for mesh in meshes if mesh.get('forward_transparent')}
                    interior_meshes = [mesh for mesh in meshes
                        if mesh.get('fill_interior') and mesh['item_id'] not in blended_items]
                    if interior_meshes:
                        if self.cloth_interior is None:
                            from render.cloth_interior import ClothInterior
                            self.cloth_interior = ClothInterior(self)
                        self.cloth_interior.draw(scene, interior_meshes, shared, view)
                    elif self.cloth_interior is not None:
                        self.cloth_interior.close()
                        self.cloth_interior = None

                def draw_studio_points(self,camera,view,*,multisample=None,ambient=None):
                    shadow=self.studio_shadow if ambient is not None and self.studio_shadow and self.studio_shadow.key else None
                    if shadow is None and not self.point_lights_active:return
                    from d3d11_debug import P,U,Viewport
                    import ctypes as c
                    if self.studio_points is None:
                        from render.studio_point_lights import StudioPointLights
                        self.studio_points=StudioPointLights(self)
                    self.studio_points.draw(camera,view,multisample=multisample,shadow=shadow,ambient=ambient)
                    self.studio_points.bind_fringe_constants()
                    # Forward cloth and fringes must blend over the lit base.
                    target=multisample if multisample is not None else self
                    self.context(33,[U,P,P],1,c.byref(target.rtv),target.dsv)
                    self.context(44,[U,P],1,c.byref(Viewport(0,0,self.width,self.height,0,1)))

                def character_layer_key(self,camera,view):
                    return (camera.tobytes(),view.tobytes(),self.width,self.height,self.clear_depth,
                        self.lighting,self.native_fringe_states,self.material_glow_enabled,
                        tuple(sorted((k,v) for k,v in getattr(self,'studio_options',{}).items() if k!='preview_fps')),getattr(self,'studio_background',None),getattr(self,'character_visible',True),
                        tuple(getattr(self,'effect_point_lights',())))

                def invalidate_character_layers(self):
                    self.character_layer.invalidate()
                    self.temporal_character_layers.close()

                def select_character_layer(self,scene,key,mode,temporal):
                    bank=self.temporal_character_layers
                    if getattr(scene, 'mount_source', None) is not None:
                        self.character_layer.invalidate()
                        bank.close()
                        return None
                    if getattr(self,'spatial_sample',None) is None:
                        bank.close()
                        return self.character_layer if self.reuse_character_layer else None
                    if (not temporal or not self.reuse_character_layer or not self.reuse_temporal_character_layers
                            or getattr(self,'frozen_dlaa',False) or self.native_surface is None
                            or self.animation_geometry or self.point_lights_active or not self.material_glow_enabled
                            or mode not in ('off','ssaa','smaa','fxaa') or not getattr(scene,'effect_samples',())
                            or any(s.get('preview_draw_layer',s.get('draw_layer'))!=2 for s in scene.effect_samples)):
                        bank.close()
                        return None
                    from render.dlaa import OFFSETS
                    from numpy import array_equal
                    history=self.dlaa.history
                    index=history.serial%len(OFFSETS)
                    current,previous=history.current,history.previous_for_draw
                    if (history.reset or previous['state']!=current['state']
                            or previous['offset']!=OFFSETS[index-1]
                            or any(not array_equal(previous['palettes'][bone],palette)
                                   for bone,palette in current['palettes'].items())):
                        bank.close()
                        return None
                    # The exact current/previous projection is still checked
                    # by the phase snapshot independently of this scene key.
                    return bank.layer(scene,(key[1:],self.zoom,current['selection']),index,len(OFFSETS))

                def meshes_for_draw(self,scene):
                    if getattr(self,'character_visible',True):return scene.meshes
                    # Gear can supply replacement bare arms/hands/legs. They
                    # belong to an item but still draw the character's skin.
                    from render.hidden_character import HiddenCharacterMeshes
                    if not hasattr(self,'hidden_character_meshes'):self.hidden_character_meshes=HiddenCharacterMeshes()
                    return self.hidden_character_meshes.meshes(scene)

                def draw_character_layer(self,layer,scene,camera,view):
                    from d3d11_debug import P,U,Viewport
                    import ctypes as c
                    try:
                        layer.restore();self.last_pass_counts={'character_layer_reused':1}
                        self.last_gbuffer_reads={};self.frame_start_readbacks=self.readback_count
                        self.context(33,[U,P,P],1,c.byref(self.rtv),self.dsv)
                        self.context(44,[U,P],1,c.byref(Viewport(0,0,self.width,self.height,0,1)))
                        return self.finish_rendered_scene(scene,camera,view)
                    finally:
                        self.context(110,[])
                        for resource in reversed(self.transient):self.probe.release(resource)
                        self.transient.clear()

                def joint_resource(self,scene,mesh,view):
                    if not self.reuse_joint_palette:return super().joint_resource(scene,mesh,view)
                    # One immutable palette/view payload per submitted frame.
                    # Current/previous stance are identical in this static app.
                    binding=self.frame_joint_view
                    if binding is None or binding[0] is not view:
                        view_array=np.asarray(view)
                        view_key=FrameJointPalettes.view_key(view_array)
                        binding=self.frame_joint_view=(view,view_array,view_key)
                    _,view_array,view_key=binding
                    joints = mesh.get('joint_matrices')
                    key=(id(scene),('explicit',id(mesh['joint_matrices']))if 'joint_matrices'in mesh else
                        ('palette',tuple(mesh['palette'])),view_key)
                    if key not in self.frame_joints:
                        payload = None
                        if self.reuse_validated_palettes and self.frame_joint_palettes is not None:
                            payload=self.frame_joint_palettes.mesh_payload(mesh,view_array,view_key)
                        elif self.prepare_animated_joint_palettes and self.animation_geometry and joints is not None:
                            if self.frame_joint_palettes is None:
                                pending = getattr(self, 'pending_joint_palettes', None)
                                if pending is not None and pending[0] is scene:
                                    self.frame_joint_palettes = pending[1].result()
                                else:
                                    self.frame_joint_palettes = FrameJointPalettes(self.meshes_for_draw(scene))
                            payload = self.frame_joint_palettes.payload(joints, view_array, view_key)
                        if payload is None:
                            values = joints if joints is not None else scene.skinning[mesh['palette']]
                            payload = joint_payload(values, view).tobytes()
                        self.frame_joint_payloads[key] = payload
                        self.frame_joints[key] = self.structured(payload, 48, persistent=False)
                    effect = getattr(self, 'dlaa', None)
                    current = effect.history.current if effect is not None else None
                    if current is not None:
                        history_key = mesh_key(mesh)
                        cached = current['joint_payloads']
                        if history_key not in cached and np.array_equal(view_array, current['view']):
                            values = joints if joints is not None else scene.skinning[mesh['palette']]
                            if np.array_equal(values, current['palettes'].get(history_key)):
                                cached[history_key] = self.frame_joint_payloads[key]
                    return self.frame_joints[key]

                def previous_joint_resource(self,scene,mesh,view):
                    effect=getattr(self,'dlaa',None)
                    if (enhancement_mode(getattr(self,'studio_options',{}))=='off'
                            or getattr(self,'frozen_dlaa',False) or effect is None
                            or effect.history.current is None):
                        return self.joint_resource(scene,mesh,view)
                    previous=effect.history.previous_for_draw
                    key=('temporal_previous',mesh_key(mesh))
                    if key not in self.frame_joints:
                        payload=previous['joint_payloads'].get(key[1])
                        if payload is None and self.native_mesh_material_inputs and not previous.get('joint_batch_attempted'):
                            from render.joint_palettes import pack_previous_palettes
                            previous['joint_batch_attempted']=True
                            pack_previous_palettes(previous)
                            payload=previous['joint_payloads'].get(key[1])
                        if payload is None:
                            joints=previous['palettes'][key[1]]
                            payload=joint_payload(joints,previous['view']).tobytes()
                        self.frame_joints[key]=self.structured(payload,48,persistent=False)
                    return self.frame_joints[key]

                def context(self,index,types,*arguments,result=None):
                    native=getattr(self,'native_submit',None)
                    if native is not None and native.composition_active:
                        native.flush_material_frame()
                    key=(index,tuple(types),result)
                    if key not in self.context_functions:
                        self.context_functions[key]=self.probe.method(self.probe.context,index,result,*types)
                    return self.context_functions[key](self.probe.context,*arguments)

                def source_texture(self, pack, path, *, raw=None):
                    if self.frame_sources is None or raw is not None:
                        return super().source_texture(pack, path, raw=raw)
                    key = (id(pack), path)
                    cached = self.frame_sources.get(key)
                    if cached is None:
                        cached = (pack, super().source_texture(pack, path))
                        self.frame_sources[key] = cached
                    return cached[1]

                def source_texture_path(self, scene, mesh, name):
                    resolve = super().source_texture_path
                    # Decal resources and the indoor environment can invoke
                    # component providers or inspect source availability.
                    if (mesh is not None and self.material_routes.applies(scene)
                            and name not in ('g_SamplerDecal', 'g_SamplerDecal1', 'g_SamplerDecal2',
                                             'g_SamplerReflectionArray')):
                        return self.material_routes.texture(scene, mesh, name, resolve)
                    return resolve(scene, mesh, name)

                batch_first_material_pass = True

                def resolved_material_draw(self, scene, mesh):
                    residency=getattr(self,'memory_residency',None)
                    if residency is not None and not residency.collecting and self.material_routes.applies(scene):
                        return self.material_routes.resolved_draw(scene,mesh,self,residency.material_epoch)
                    return None

                def sampler(self, name, material):
                    if self.frame_samplers is None:
                        return super().sampler(name, material)
                    key = (name, id(material))
                    cached = self.frame_samplers.get(key)
                    if cached is None:
                        cached = (material, super().sampler(name, material))
                        self.frame_samplers[key] = cached
                    return cached[1]

                def frame_constant(self,payload):
                    if payload not in self.frame_constant_buffers:
                        pointer=self.preview_uploads.get(payload,4) if not getattr(self,'_effect_scope',None) else None
                        if pointer is None:
                            pointer=super().buffer(np.frombuffer(payload,dtype=np.uint8),4)
                            super().temporary(pointer)
                        self.frame_constant_buffers[payload]=pointer;self.frame_constant_pointers.add(pointer.value)
                    return self.frame_constant_buffers[payload]

                def constant_resource(self,payload):
                    if type(payload) is bytes and self.reuse_frame_constants and self.frame_constant_buffers is not None:
                        return self.frame_constant(payload)
                    return super().constant_resource(payload)

                def buffer(self,array,bind):
                    if bind==4 and self.reuse_frame_constants and self.frame_constant_buffers is not None:
                        return self.frame_constant(array.tobytes())
                    if bind not in(1,2):return super().buffer(array,bind)
                    immutable=not array.flags.writeable
                    owner=array
                    while immutable and isinstance(owner,np.ndarray):
                        immutable=not owner.flags.writeable;owner=owner.base
                    immutable=immutable and isinstance(owner,bytes)
                    # Animated transparent indices use the bounded frame
                    # upload pool and bypass the content-keyed geometry cache.
                    if bind==2 and not immutable and getattr(self,'animation_geometry',False):
                        uploads=self.preview_uploads
                        if self.reuse_animated_indices and uploads.active and uploads.material_updates is not None:
                            pointer=uploads.get(array.tobytes(),2)
                            if pointer is not None:return pointer
                        return super().buffer(array,bind)
                    identity=(bind,id(array));known=self.geometry_identities.get(identity)if immutable and self.reuse_geometry_identity else None
                    if known is not None and known[0]()is array and known[1]in self.geometry_buffers:
                        if hasattr(self,'memory_residency'):self.memory_residency.geometry(known[1])
                        self.geometry_buffers.move_to_end(known[1]);self.geometry_identities.move_to_end(identity)
                        return self.geometry_buffers[known[1]][0]
                    key=(bind,array.dtype.str,array.shape,hashlib.sha256(array.tobytes()).digest())
                    if hasattr(self,'memory_residency'):self.memory_residency.geometry(key)
                    if immutable and self.reuse_geometry_identity:
                        self.geometry_identities[identity]=(weakref.ref(array),key)
                        while len(self.geometry_identities)>1024:self.geometry_identities.popitem(last=False)
                    if key in self.geometry_buffers:
                        self.geometry_buffers.move_to_end(key);return self.geometry_buffers[key][0]
                    pointer=super().buffer(array,bind)
                    self.geometry_buffers[key]=(pointer,array.nbytes);self.geometry_pointers.add(pointer.value);self.geometry_bytes+=array.nbytes
                    while self.geometry_bytes>64*1024*1024 and len(self.geometry_buffers)>1:
                        self.flush_material_commands()
                        if self.native_submit is not None:self.native_submit.flush_material_frame()
                        _,(old,size)=self.geometry_buffers.popitem(last=False)
                        self.geometry_pointers.remove(old.value);self.resources.remove(old);self.probe.release(old);self.geometry_bytes-=size
                    return pointer

                def structured(self, data, stride, *, persistent=True):
                    if not persistent and stride in (16, 48) and not getattr(self,'_effect_scope',None):
                        pointer = self.preview_uploads.get(data, 8, stride)
                        if pointer is not None:
                            return pointer
                    return super().structured(data, stride, persistent=persistent)

                def temporary(self,resource):
                    if resource.value in self.frame_constant_pointers:return resource
                    if resource.value in self.geometry_pointers:return resource
                    uploads=getattr(self,'preview_uploads',None)
                    if uploads is not None and resource.value in uploads.owned:return resource
                    return super().temporary(resource)

                def dynamic_buffer(self,array,bind):
                    # Animated shape vertices must not fill the immutable
                    # character geometry cache with a new entry every frame.
                    return super().buffer(array,bind)

                def camera_inputs(self,scene,yaw,*,view_only=False):
                    if getattr(scene,'r5_camera',None) is not None:
                        from r5_vmd import camera_inputs
                        return camera_inputs(self,scene,view_only)
                    # Native try-on uses reverse orthographic depth, near .01/far 10.
                    import numpy as np
                    from render.studio_lighting import (BENCHMARK_CAMERA_LENS,BENCHMARK_CLOSEUP_START,
                        BENCHMARK_CLOSEUP_ZOOM,BENCHMARK_CLOSEUP_PITCH,BENCHMARK_CLOSEUP_DISTANCE)
                    low,high=scene.bounds.min(axis=0),scene.bounds.max(axis=0)
                    pan_height=high[1]-low[1]
                    center=(low+high)/2;focus=center.copy()
                    focus[1]+=(high[1]-low[1])*(.28*(1-1/self.zoom))
                    perspective=(getattr(self,'studio_options',{}).get('camera')=='benchmark'
                                 and getattr(self,'temporal_state',{}).get('preview_mode','character')=='character')
                    pitch=self.pitch
                    face_frame=getattr(scene,'benchmark_face_frame',None) if perspective else None
                    closeup=0.
                    if face_frame is not None and self.zoom>BENCHMARK_CLOSEUP_START:
                        face_center,face_height=face_frame
                        fraction=min(1.,(self.zoom-BENCHMARK_CLOSEUP_START)/(BENCHMARK_CLOSEUP_ZOOM-BENCHMARK_CLOSEUP_START))
                        closeup=fraction*fraction*(3-2*fraction)
                        focus=focus*(1-closeup)+face_center*closeup
                        pitch+=BENCHMARK_CLOSEUP_PITCH*closeup
                        pan_height=pan_height*(1-closeup)+scene.benchmark_pan_height*closeup
                    y,p=np.deg2rad((yaw,pitch));c,s=np.cos(y),np.sin(y);cp,sp=np.cos(p),np.sin(p)
                    ry=np.array(((c,0,s),(0,1,0),(-s,0,c)));rx=np.array(((1,0,0),(0,cp,-sp),(0,sp,cp)))
                    view=np.eye(4);view[:3,:3]=rx@ry;view[:3,3]=-view[:3,:3]@focus+(0,0,-3)
                    if self.roll:
                        angle=np.deg2rad(self.roll);cr,sr=np.cos(angle),np.sin(angle)
                        rz=np.array(((cr,-sr,0),(sr,cr,0),(0,0,1)))
                        view[:3,:3]=rz@view[:3,:3];view[:3,3]=rz@view[:3,3]
                    view[0,3]+=pan_height*self.pan_x;view[1,3]-=pan_height*self.pan
                    self.light_camera_position=tuple(float(n)for n in(-view[:3,:3].T@view[:3,3]))
                    self.light_camera_rotation=tuple(tuple(float(n)for n in row)for row in view[:3,:3])
                    if view_only and not perspective:
                        return view
                    radius=max((high[1]-low[1])/2,np.max(high-low)/2*self.height/self.width)*1.12
                    framing = getattr(scene, 'fashion_framing', None)
                    if framing is not None:
                        minimum, maximum = framing
                        # Fit the orbit once in world axes so pitch and yaw
                        # cannot change the character's projection scale.
                        extent = np.maximum(center - minimum, maximum - center)
                        horizontal = np.hypot(extent[0], extent[2])
                        vertical = np.hypot(horizontal, extent[1])
                        if self.roll:
                            horizontal = min(vertical, abs(cr) * horizontal + abs(sr) * vertical)
                        radius = max(radius, 1.06 * horizontal * self.height / self.width, 1.06 * vertical)
                    radius /= self.zoom
                    projection=np.eye(4);projection[0,0]=self.height/self.width/radius;projection[1,1]=1/radius
                    projection[2,2]=1/(10-.01);projection[2,3]=10/(10-.01)
                    offset=getattr(self,'sample_offset',(0.,0.))
                    projection[0,3]+=2*offset[0]/self.width
                    projection[1,3]-=2*offset[1]/self.height
                    if perspective:
                        lens=BENCHMARK_CAMERA_LENS
                        distance=radius*lens
                        if closeup:
                            portrait_distance=face_height*BENCHMARK_CLOSEUP_DISTANCE*BENCHMARK_CLOSEUP_ZOOM/self.zoom
                            distance=distance*(1-closeup)+portrait_distance*closeup
                        view[2,3]+=3-max(.101,distance)
                        projection=np.zeros((4,4))
                        projection[0,0]=lens*self.height/self.width
                        projection[1,1]=lens
                        projection[2,3]=.1
                        projection[3,2]=-1
                        projection[0,2]=-2*offset[0]/self.width
                        projection[1,2]=2*offset[1]/self.height
                        self.light_camera_position=tuple(float(n)for n in(-view[:3,:3].T@view[:3,3]))
                    return view if view_only else (camera_payload(view,projection),view)

                def draw_scene_extras(self,scene,camera,view):
                    self.pending_effect_draw=None
                    self.has_early_action_effects=False
                    if self.capture_character_layer:
                        layer=self.frame_character_layer
                        key=self.character_layer_key(camera,view)
                        if layer.temporal:
                            if not self.temporal_character_layers.capture(layer.capture,scene,key):self.frame_character_layer=None
                        else:layer.capture(scene,key)
                    self.post_camera=(camera,view)
                    if self.material_glow_enabled:self.prepare_material_glow(scene)
                    self.last_effect_draws=[]
                    if not getattr(scene,'effect_samples',()):return
                    from effects.effect_renderer import EffectRenderer
                    if not hasattr(self,'effect_renderer'):self.effect_renderer=EffectRenderer(self,scene.pack)
                    if self.material_glow_enabled:
                        from effects.effect_sample import UnsupportedEffect
                        early=[s for s in scene.effect_samples if s.get('draw_layer')==1 and s.get('effect_instance',('',))[0]=='action']
                        layer2=[s for s in scene.effect_samples if s.get('preview_draw_layer',s.get('draw_layer'))==2]
                        if len(early)+len(layer2)!=len(scene.effect_samples):
                            raise UnsupportedEffect('原生试穿合成尚未审阅此特效层')
                        if early:
                            from d3d11_debug import P,U,Viewport
                            import ctypes as c
                            native=self.native_submit
                            if native is None or not native.queue_particle_target(self.rtv,self.dsv,self.width,self.height):
                                self.context(110,[])
                                self.context(33,[U,P,P],1,c.byref(self.rtv),self.dsv)
                                self.context(44,[U,P],1,c.byref(Viewport(0,0,self.width,self.height,0,1)))
                            # The preview draws early action particles into the
                            # owned color target, preserving material emission alpha.
                            self.last_effect_draws=self.draw_effects(scene,early,camera,view)
                            self.has_early_action_effects=True
                        if layer2:
                            early_batches=self.last_pass_counts.get('equipment_effect_batches',0)
                            def draw_layer2(color):
                                self.last_effect_draws.extend(self.draw_effects(scene,layer2,camera,view,
                                    color_source=color,native_alpha=True))
                                self.last_pass_counts['equipment_effects']=len(self.last_effect_draws)
                                self.last_pass_counts['equipment_effect_batches']+=early_batches
                            self.pending_effect_draw=draw_layer2
                    else:self.last_effect_draws=self.draw_effects(scene,scene.effect_samples,camera,view)

                def draw_effects(self,*args,**kwargs):
                    self._effect_scope=self.effect_renderer
                    try:return self.effect_renderer.draw(*args,**kwargs)
                    finally:self._effect_scope=None

                def render_plan(self,scene,mesh,role):
                    if self.material_routes.applies(scene):
                        return self.material_routes.plan(scene, mesh, role, self.select_material_plan)
                    return self.select_material_plan(scene, mesh, role)

                def select_material_plan(self,scene,mesh,role):
                    if role!='material'or not mesh['shader_path'].endswith('/characterlegacy.shpk'):
                        return super().render_plan(scene,mesh,role)
                    from render.shader_programs import equipment_pass
                    clip=self.native_material_alpha_clip()if self.native_fringe_states else False
                    from prepared_programs import selected_plan
                    prepared=selected_plan(mesh,role,clip)
                    if prepared is not None:return prepared
                    keys=mesh['material']['shader_keys'];count=mesh['vertices']['weights'].shape[1]
                    key=('demo_gear_plan',mesh['shader_path'],tuple(sorted(keys.items())),count,role,clip)
                    if key not in self.cache:self.cache[key]=equipment_pass(scene.packages[mesh['shader_path']],keys,count,role,alpha_clip=clip)
                    return self.cache[key]

                def prepare_material_glow(self,scene):
                    if self.material_glow is None:
                        from render.material_glow import MaterialGlow
                        self.material_glow=MaterialGlow(self,scene.pack)
                    return self.material_glow

                def pixel_bytecode(self,mesh,package):
                    code=super().pixel_bytecode(mesh,package)
                    return self.point_lit_pixel_code(mesh, code) if self.point_lights_active else code

                @staticmethod
                def point_lit_pixel_code(mesh, code):
                    if mesh['shader_path'].endswith('/hair.shpk'):
                        role=mesh['plan'].get('role')
                        if role=='material':
                            from render.hair_point_lights import mark_hair_material
                            return mark_hair_material(code)
                        if role=='direct':
                            from render.hair_point_lights import lit_fringe_shader
                            return lit_fringe_shader(code)
                    return code

                def prepare_material_programs(self, scene, mesh):
                    submit = self.native_submit
                    if submit is None or submit.resolve_programs is None or not mesh['shader_path'].endswith('/hair.shpk'):
                        return self.prepare_mesh_programs(scene, mesh)
                    package = scene.packages[mesh['shader_path']]
                    code = super().pixel_bytecode(mesh, package)
                    lit = self.point_lit_pixel_code(mesh, code)
                    layout, (vs, ps) = self.prepare_mesh_programs(scene, mesh, pixel_code=code)
                    if lit == code:
                        return layout, (vs, ps)
                    from render.native_submit import MaterialPixelPrograms
                    _, (_, lit_ps) = self.prepare_mesh_programs(scene, mesh, pixel_code=lit)
                    return layout, (vs, MaterialPixelPrograms(ps, lit_ps))

                def draw_mesh(self,scene,mesh,shared,view, *, retain_prebound=False):
                    if self.material_glow_enabled and mesh['plan'].get('role')=='gbuffer_color':
                        frame=getattr(self,'material_pass_constants',None)
                        key=('emission',id(shared))
                        values=None if frame is None else frame.get(key)
                        if values is None:
                            instance=np.frombuffer(shared['g_InstanceParameter'],dtype='<f4').copy().reshape(11,4)
                            # CN43eb93 -> 43ebb2 -> 43f1e4 native UI emission input.
                            instance[1,3]=self.prepare_material_glow(scene).emission_gain
                            values=(shared,{**shared,'g_InstanceParameter':instance.tobytes()})
                            if frame is not None:frame[key]=values
                        shared=values[1]
                    if any(value['name']=='g_LightDirection'for stage in('vertex','pixel')for value in mesh['plan'][stage]['constants']):
                        from render.legacy_lighting import source_direction,camera_direction
                        key=('demo_null_scene_legacy_direction',str(scene.pack.game_root))
                        if key not in self.cache:self.cache[key]=source_direction(scene.pack)
                        frame=getattr(self,'material_pass_constants',None)
                        inputs=('legacy_direction',id(shared),id(view),key)
                        values=None if frame is None else frame.get(inputs)
                        if values is None:
                            values=(shared,view,{**shared,'g_LightDirection':camera_direction(self.cache[key],view)})
                            if frame is not None:frame[inputs]=values
                        shared=values[2]
                    return super().draw_mesh(scene,mesh,shared,view,retain_prebound=retain_prebound)

                def draw_forward_transparent(self, scene, mesh, shared, view, *, room=None):
                    if not self.material_glow_enabled or not mesh['shader_path'].endswith('/characterglass.shpk'):
                        return super().draw_forward_transparent(scene, mesh, shared, view, room=room)
                    from d3d11_debug import P,U
                    if not hasattr(self,'glass_glow_blends'):
                        # Preserve the opaque emission mask beneath glass.
                        self.glass_glow_blends=[self.create(20,[P],(U*66)(0,0,*([*values,7]+[0,1,0,1,1,0,1,15]*7)))
                            for values in([1,1,3,1,1,2,1],[1,5,6,1,2,6,1])]
                    for mode,blend in enumerate(self.glass_glow_blends):
                        selected={**mesh,'extra_constants':{**mesh.get('extra_constants',{}),
                            'g_GlassOffscreenParam':struct.pack('<4f',mode,0,0,0)}}
                        self.draw_material_blend(scene,selected,shared,view,blend)
            from source_session import SourceSession
            self.pack=SourceSession(self.game,benchmark_appearance=self.benchmark_appearance,
                                    benchmark_equipment=benchmark_equipment)
            self.store=PreparedPresetStore(self.pack);self.hair=StaticHairScenes()
            from storage.character_cache import CharacterCache
            self.characters=CharacterCache(self.pack,self.store,self.hair,catalog=self.catalog_path)
            from render.gpu_selection import preferred_adapter
            self.renderer=PreviewRenderer(640,840,preferred_adapter(),reverse_depth=True)
            if self.studio['dlaa'] and not self.renderer.check_dlaa_support()['supported']:
                self.studio={**self.studio,'dlaa':False}
            from resources.resource_residency import Residency
            self.renderer.memory_residency=Residency(self.renderer,strict=self.pack.memory_only)
            if self.pack.memory_only:
                from resources.memory_resources import release_pending
                release_pending(self.game)
            from storage.presets import PresetLibrary
            from character.appearance_options import AppearanceOptions
            if self.comparison_library is not None:
                self.library=self.comparison_library
            else:
                self.library=PresetLibrary(self.preset_directory,self.game)
                self.library.seed(self.default_preset,default=True)
                # A clean installation starts with test.dat only. Other identities
                # remain available through explicit create/import operations.
                if not self.library.metadata.get('legacy_migration_complete'):
                    paths=sorted(self.default_preset.parent.glob('FFXIV_CHARA_*.dat'))+sorted((self.data/'presets').glob('*.dat'))
                    for path in paths:
                        try:self.library.seed(path)
                        except ValueError:continue
                    self.library.metadata['legacy_migration_complete']=True;self.library.save_index()
            self.refresh_presets();self.appearance_options=AppearanceOptions(self.pack,self.store,ROOT)
            if not self.presets:raise ValueError('没有找到可用的角色预设，请导入原生DAT预设')
            self.restore_startup_session()
            if benchmark_error is not None:
                self.write_error(benchmark_error)
                self.last['notices'].append('8.0 捏脸资源未能加载，已使用正式服彩绘。')
            if self.preview_factory is not None:
                try:
                    self.switch_preview_assets(self.preview_factory)
                except Exception as error:
                    self.load_cancel.check()
                    self.preview_startup_error = str(error)
                    self.write_error(error)
                    self.last['notices'].append('组件预览资源未能加载，已使用原版资源。')
                finally:
                    self.preview_factory = None
            with self.lock:self.status='ready';self.message='可以开始试衣了'
        except Exception as error:
            from resources.network_cancellation import LoadCancelled
            if isinstance(error,LoadCancelled)or self.load_cancel.is_set():
                with self.lock:self.status='cancelled';self.message='已取消旧资源加载'
                self.transfer_progress.abort();return
            with self.lock:self.status='error';self.error=str(error);self.message='初始化未完成'
            self.write_error(error)

    def write_error(self,error):
        import traceback
        directory=AppPaths(ROOT).derived('logs');directory.mkdir(parents=True,exist_ok=True)
        with(directory/'demo.log').open('a',encoding='utf8')as log:
            log.write(time.strftime('%Y-%m-%d %H:%M:%S')+' '+repr(error)+'\n'+traceback.format_exc()+'\n')

    def restore_startup_session(self):
        # Select the saved character BEFORE the first character preparation.
        # Native Qt presentation remains held through unsaved appearance
        # restoration, so no default/intermediate character can flash up.
        record=self.startup_session if isinstance(self.startup_session,dict)else{}
        key=record.get('preset_id');valid=key in self.presets if isinstance(key,str)else False
        parse=parse_state if self.comparison_library is not None else parse_startup_state
        if self.comparison_library is not None:self.effect_frame=record.get('effect_frame',30.)
        try:self.initial_state=parse(record.get('state',{}))if valid else{}
        except ValueError:self.initial_state={}
        self.active_preset=key if valid else next(iter(self.presets))
        try:self.load(self.active_preset)
        except (ValueError,NotImplementedError):
            if not valid or not self.initial_state:raise
            self.initial_state={};self.load(self.active_preset)
            self.last['notices'].append('上次模版暂时无法恢复，已加载原角色。')
        if valid:
            current=self.describe_appearance(key);rendered=record.get('rendered_parameters')
            if isinstance(rendered,dict)and record.get('saved_preset_sha256')==current['sha256']and rendered!=current['parameters']:
                try:
                    self.preview_appearance({'id':key,'sha256':current['sha256'],
                        'changes':{k:v for k,v in rendered.items()if v!=current['parameters'].get(k)}})
                except (ValueError,NotImplementedError):
                    self.render(self.last['state'])
                    self.last['notices'].append('上次未保存的外观暂时无法恢复，已加载已保存预设。')
        self.startup_session_prepared=self.defer_native_present

    def load(self,key):
        if key not in self.presets:raise ValueError('预设不存在')
        return self.load_preset_path(key,self.presets[key][0])

    def load_preset_path(self,key,path,*,preserve_pose=False,reuse_material=False):
        if key not in self.presets:raise ValueError('预设不存在')
        selector = self.preview_asset_selector
        if selector is not None:
            from preset_character import import_preset
            from storage.preview_assets import select_preset_assets

            assets = select_preset_assets(selector, key, import_preset(path)['parameters'])
            identity = None if assets is None else assets.identity
            if identity != self.pack.preview_asset_identity:
                with self.stage_preset_source(assets):
                    return self._load_preset_path(key, path, preserve_pose=preserve_pose)
        return self._load_preset_path(key, path, preserve_pose=preserve_pose,reuse_material=reuse_material)

    def _load_preset_path(self,key,path,*,preserve_pose=False,reuse_material=False):
        from animation.external_pose import RigSnapshot

        started=time.perf_counter()
        if reuse_material and key==self.active_preset and self.character is not None:
            entry,cache=self.characters.acquire(path,material_source=(self.character,self.scene_cache))
        else:
            entry,cache=self.characters.acquire(path)
        candidate=entry['character']
        if reuse_material and key==self.active_preset and self.character is not None:
            from character.appearance_preview import material_only
            preserve_pose=preserve_pose or material_only(
                self.character.base.pose['preset']['parameters'],candidate.base.pose['preset']['parameters'])
        rig = RigSnapshot.capture(candidate)
        previous_external_pose = self.external_pose
        if preserve_pose:
            if previous_external_pose is not None:
                if any(name not in candidate.outfit.names for name, _ in previous_external_pose.rotations):
                    raise ValueError('刷新后的角色骨架无法保留当前姿势')
            previous_rig = self.external_rig
            if previous_rig is not None and (rig.bones, rig.race_sex_id) == (previous_rig.bones, previous_rig.race_sex_id):
                rig = previous_rig
        else:
            self.external_pose = None
        previous=self.character;old_accessories=getattr(self,'accessories',None);old_scenes=self.scene_cache;old_emotes=getattr(self,'emotes',None)
        self.character=candidate;self.accessories=entry['accessories'];self.scene_cache=entry['scenes']
        retained=self.last['state']if self.last else self.initial_state
        if cache.get('material_scene_reused') and getattr(self.renderer,'dlaa',None) is not None:
            self.renderer.dlaa.history.invalidate()
        try:result=self.render(retained, skip_incompatible_equipment=not cache.get('material_scene_reused'))
        except Exception:
            self.external_pose = previous_external_pose
            self.character=previous;self.accessories=old_accessories;self.scene_cache=old_scenes;self.emotes=old_emotes;self.characters.trim(previous);raise
        if getattr(self,'emotes',None)is not None and self.emotes.character is not candidate:self.emotes=None
        self.active_preset=key
        self.external_rig = rig
        self.active_preset_path=path
        self.rendered_parameters=dict(candidate.base.pose['preset']['parameters']);self.appearance_is_preview=False
        self.characters.trim(candidate)
        self.last_character_load={**cache,'seconds':time.perf_counter()-started}
        return {**result,'preset':self.presets[key][1],'appearance':self.appearance_state(),'character_cache':self.last_character_load}

    @tracked
    def switch_preview_assets(self, factory):
        with self.stage_preview_assets(factory) as result:
            return result

    @contextmanager
    def stage_preview_assets(self, factory, *, preserve_pose=False):
        from storage.preview_assets import create_assets, select_preset_assets

        provider = create_assets(factory, AppPaths(ROOT).root)
        selector = provider if callable(getattr(provider, 'for_preset', None)) else None
        assets = select_preset_assets(provider, self.active_preset, self.rendered_parameters)
        with self.stage_active_assets(assets, preserve_pose=preserve_pose) as result:
            yield result
        self.preview_asset_selector = selector

    @contextmanager
    def stage_active_assets(self, assets, *, preserve_pose):
        identity = None if assets is None else assets.identity
        if identity == self.pack.preview_asset_identity:
            yield None
            return
        resource_identity = getattr(assets, 'resource_identity', None)
        if (preserve_pose and resource_identity is not None
                and resource_identity == getattr(self.pack.preview_assets, 'resource_identity', None)):
            with self.stage_preview_colors(assets) as result:
                yield result
            return
        geometry = getattr(assets, 'geometry_identity', None)
        if preserve_pose and geometry is not None and geometry == getattr(self.pack.preview_assets, 'geometry_identity', None):
            with self.stage_preview_textures(assets) as result:
                yield result
            return
        appearance_is_preview = self.appearance_is_preview
        with self.stage_preset_source(assets):
            result = self._load_preset_path(self.active_preset, self.active_preset_path, preserve_pose=preserve_pose)
            self.appearance_is_preview = (appearance_is_preview if preserve_pose else
                                          self.rendered_parameters != self.presets[self.active_preset][1]['parameters'])
            yield {**result, 'appearance': self.appearance_state()}

    @contextmanager
    def stage_preset_source(self, assets):
        from character.appearance_options import AppearanceOptions
        from prepared_preset_store import PreparedPresetStore
        from source_session import SourceSession
        from storage.character_cache import CharacterCache

        pack = SourceSession(self.game, preview_assets=assets, benchmark_appearance=self.benchmark_appearance,
                             benchmark_equipment=getattr(self.benchmark_appearance,'equipment',None))
        store = PreparedPresetStore(pack)
        options = AppearanceOptions(pack, store, ROOT)
        characters = CharacterCache(pack, store, self.hair, catalog=self.catalog_path)
        previous = self.pack, self.store, self.appearance_options, self.characters
        names = ('character', 'accessories', 'scene_cache', 'emotes', 'external_pose', 'external_rig', 'active_preset',
                 '_portrait_pose', 'active_preset_path', 'rendered_parameters', 'appearance_is_preview',
                 'last_character_load', 'last', 'effect_frame')
        previous_character = {name: getattr(self, name, None) for name in names}
        self.pack, self.store, self.appearance_options, self.characters = pack, store, options, characters
        try:
            yield
        except BaseException:
            self.pack, self.store, self.appearance_options, self.characters = previous
            for name, value in previous_character.items():
                setattr(self, name, value)
            characters.close()
            # The candidate may have overwritten the source behind the swap chain.
            if self.last is not None:
                try:
                    self.render(self.last['state'])
                except Exception as error:
                    self.write_error(error)
            raise
        else:
            previous[3].close()

    @contextmanager
    def stage_preview_colors(self, assets):
        pack = self.pack
        previous = pack.preview_assets
        state = self.last['state']
        base = self.character.base
        renderer = self.renderer
        old_paint_route = renderer.preview_face_paint_layers(base) is not None, renderer.preview_face_paint(base)
        previous_key = renderer.preview_face_paint_key(base, override_only=True)
        candidate_key = None
        candidate_was_cached = False
        pack.replace_preview_colors(assets)
        try:
            self.invalidate_preview_color_frame()
            new_paint_route = renderer.preview_face_paint_layers(base) is not None, renderer.preview_face_paint(base)
            if new_paint_route != old_paint_route:
                self._network_input_scene = None
                candidate_key = renderer.preview_face_paint_key(base, override_only=True)
                if candidate_key is not None:
                    candidate_was_cached = dict.__contains__(renderer.cache, candidate_key)
            else:
                candidate_key, candidate_was_cached = previous_key, True
            yield self.render(state)
        except BaseException:
            pack.replace_preview_colors(previous)
            self.invalidate_preview_color_frame()
            if candidate_key is not None and not candidate_was_cached:
                renderer.memory_residency.retire_textures((candidate_key,))
            self._network_input_scene = None
            try:
                self.render(state)
            except Exception as error:
                self.write_error(error)
            raise
        else:
            if previous_key is not None and previous_key != candidate_key:
                renderer.memory_residency.retire_textures((previous_key,))

    def invalidate_preview_color_frame(self):
        renderer = self.renderer
        renderer.preview_color_binding = None
        renderer.preview_face_paint_binding = None
        renderer.preview_face_paint_color_binding = None
        renderer.preview_face_paint_layers_binding = None
        renderer.invalidate_character_layers()
        if getattr(renderer, 'dlaa', None) is not None:
            renderer.dlaa.history.invalidate()

    @contextmanager
    def stage_preview_textures(self, assets):
        from source_session import source_texture_key

        pack = self.pack
        previous = pack.preview_assets
        state = self.last['state']
        renderer = self.renderer
        residency = renderer.memory_residency
        cached = set(renderer.cache)
        base = self.character.base
        paint_key = renderer.preview_face_paint_key(base, override_only=True)
        action = getattr(self, 'action_assets', None)
        action_keys = action.cache_keys if action is not None else ()

        def source_key(key):
            return key[2] if key[0] == 'reviewed_reflection' and len(key) == 3 else key

        def is_texture(key):
            return isinstance(key, tuple) and key and source_key(key)[0] == 'source'

        def is_preview(key):
            return source_key(key)[2][0] in ('preview', 'preview-revision')

        pack.replace_preview_textures(assets)
        try:
            self.invalidate_preview_color_frame()
            self._network_input_scene = None
            next_paint_key = renderer.preview_face_paint_key(base, override_only=True)
            changed = {}
            for key in cached:
                if not is_texture(key):
                    continue
                _, path, _ = source_key(key)
                if not is_preview(key) and not pack.has_component_resource(path):
                    continue
                try:
                    new = source_texture_key(pack, path)
                except FileNotFoundError:
                    new = None  # An old, currently unbound virtual TEX was removed.
                if new != source_key(key):
                    changed[key] = (key[:2] + (new,) if key[0] == 'reviewed_reflection' and new is not None else new)
            if action_keys:
                replacements = set()
                for key in action_keys[0]:
                    new = changed.get(key, key)
                    if new is None:
                        continue
                    if new != key and new not in renderer.cache:
                        if key[0] == 'reviewed_reflection':
                            renderer.source_reflection_texture(pack)
                        else:
                            renderer.source_texture(pack, source_key(new)[1])
                    replacements.add(new)
                action.cache_keys = (replacements, *action_keys[1:])
            yield self.render(state)
        except BaseException:
            pack.replace_preview_textures(previous)
            if action_keys:
                action.cache_keys = action_keys
            residency.retire_textures(key for key in set(renderer.cache)-cached if is_texture(key))
            self.invalidate_preview_color_frame()
            self._network_input_scene = None
            try:
                self.render(state)
            except Exception as error:
                self.write_error(error)
            raise
        else:
            self.characters.identity['preview_assets'] = pack.preview_resource_identity
            obsolete = {key for key in changed if is_preview(key)}
            if paint_key is not None and paint_key != next_paint_key:
                obsolete.add(paint_key)
            residency.retire_textures(obsolete)

    @tracked
    def change_external_pose(self, owner, rig_id, rotations, cancelled, *, replace_stance=False):
        from animation.external_pose import ExternalPose, allowed

        previous = self.external_pose
        if rotations is None and (previous is None or previous.owner is not owner):
            return None
        state = self.last['state']
        target_state = state
        if rotations is None:
            candidate = None
        else:
            if owner.cancelled or cancelled.is_set():
                raise ValueError('姿势请求已取消')
            if self.external_rig is None or rig_id != self.external_rig.id:
                raise ValueError('角色骨架已改变，请重新选择姿势')
            if replace_stance:
                target_state = {name: value for name, value in state.items() if name != 'pose'}
            if not allowed(target_state):
                raise ValueError('请先恢复默认站姿并停止角色动作')
            candidate = ExternalPose(owner, rotations, cancelled)
        self.external_pose = candidate
        try:
            result = self.render(target_state)
            if candidate is not None and (owner.cancelled or cancelled.is_set()):
                raise ValueError('姿势请求已取消')
            return result
        except Exception:
            self.external_pose = previous
            try:
                self.render(state)
            except Exception as error:
                self.write_error(error)
            raise

    def refresh_memory_pressure(self, now):
        pressure = self.system_memory_pressure
        if pressure.check(now):
            from animation.skinning import release_cached_inputs
            release_cached_inputs()
            routes = getattr(self.renderer, 'material_routes', None)
            if routes is not None:
                routes.clear()
            release_bytes = getattr(self.pack, 'release_cached_bytes', None)
            if release_bytes is not None:
                release_bytes()
        self.renderer.temporal_character_layers.refresh(now, pressure.active)

    @tracked
    def begin_joint_preparation(self, scene, yaw):
        renderer = self.renderer
        if not (getattr(renderer, 'overlap_animated_joint_palettes', False)
                and renderer.reuse_joint_palette and renderer.prepare_animated_joint_palettes
                and renderer.character_visible and not self.system_memory_pressure.active
                and (getattr(scene, 'emote', None) or getattr(scene, 'expression', None)
                     or getattr(scene, 'mount_source', None) is not None or getattr(scene, 'portrait_pose', False))):
            return None
        meshes = tuple(renderer.meshes_for_draw(scene))
        if not any('joint_matrices' in mesh and not mesh['joint_matrices'].flags.writeable for mesh in meshes):
            return None
        from render.joint_palettes import FrameJointPalettes, native_palettes_compatible
        if not native_palettes_compatible():
            return None
        view = renderer.camera_inputs(scene, yaw, view_only=True)
        if self.palette_pool is None:
            self.palette_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='WardrobePalettes')
        return self.palette_pool.submit(FrameJointPalettes.prepare_frame, meshes, view)

    def _outfit_identity(self,state):
        # Ignore camera, playback, lighting and dye changes to the retained model.
        items=[(slot,v.get('item_id'),v.get('mod')) for slot,v in sorted(state.get('equipment',{}).items())]
        import r5_pen
        return json.dumps([getattr(self,'active_preset',None),state.get('body_mod'),items,r5_pen.version(state)],sort_keys=True)

    def render(self,raw,*,effect_frame=None,skip_incompatible_equipment=False):
        try:
            result=self._render_preview(raw,effect_frame=effect_frame,skip_incompatible_equipment=skip_incompatible_equipment)
        except Exception as error:
            with self.lock:
                if self.last and self.last_scene is not None:
                    self.export_hold=(self._outfit_identity(self.last['state']),str(error)[:1500])
            raise
        with self.lock:
            if (self.export_hold and self.last_scene is not None and not result.get('skipped_equipment')
                    and self._outfit_identity(result['state'])!=self.export_hold[0]):
                self.export_hold=None
        return result

    def confirm_retained_export(self,hold):
        # Confirmation applies only to the failure shown by this dialog.
        with self.lock:
            if not hold or self.export_hold is not hold:return False
            self.export_hold=None
            return True

    def _render_preview(self,raw,*,effect_frame=None,skip_incompatible_equipment=False):
        from preset_outfit import CHOICES
        state=parse_state(raw);started=time.perf_counter()
        mode = state.get('preview_mode', 'character')
        if mode == 'monster':
            return self.render_monster(state, started)
        pet = None
        if mode == 'pet':
            key = state.get('pet')
            if key is not None:
                pet = self.pet_catalogue().get(key)
                if pet is None:
                    raise ValueError('当前资源来源没有此宠物记录。')
            if not state.get('pet_perched'):
                return self.render_monster(state, started, pet=pet)
            if pet is None or not pet.perch:
                raise ValueError('当前宠物没有已核实的停靠位置。')
        mount_choice = state.get('mount') if state.get('preview_mode', 'character') == 'character' else None
        if mount_choice:
            state.pop('emote', None)
        frame=self.effect_frame if effect_frame is None else effect_frame
        if type(frame)not in(int,float)or not math.isfinite(frame)or not 0<=frame<=1e9:raise ValueError('特效预览帧不正确')
        self.refresh_memory_pressure(started)
        previous = getattr(self, 'last', None)
        unavailable = ()
        conflicts = {}
        if skip_incompatible_equipment:
            unavailable = filter_source_outfit(state, self.catalog_path)
            conflicts = self.character.outfit.incompatible_equipment(state['equipment'])
        if getattr(getattr(self,'benchmark_appearance',None),'equipment',None) is not None:
            conflicts.update(self.character.outfit.benchmark_conflicts(state['equipment']))
        previous_equipment=previous['state']['equipment'] if previous and not skip_incompatible_equipment else {}
        for slot in conflicts:
            fallback=previous_equipment.get(slot)
            if fallback==state['equipment'][slot]:fallback=None
            state['equipment'][slot]=dict(fallback)if fallback else {'item_id':None,'first':0,'second':0}
        if 'Head' in conflicts:
            state.pop('visor',None)
            if previous_equipment and previous['state'].get('visor'):state['visor']=previous['state']['visor']
        skipped = (*unavailable, *conflicts.values())
        # Keep the notice visible after the next startup or camera redraw.
        if not skipped and previous and previous.get('skipped_equipment') and previous['state']['equipment'] == state['equipment']:
            skipped = previous['skipped_equipment']
        from render.studio_lighting import BACKGROUNDS,options
        studio=options(getattr(self,'studio',None))
        self.renderer.studio_options=studio
        self.renderer.studio_background=BACKGROUNDS[studio['background']][1]
        if self.renderer.native_surface:
            self.renderer.resize_native(self.renderer.native_surface.width,self.renderer.native_surface.height)
        elif hasattr(self.renderer,'preview_size') or sampling_scale(studio)>1 or enhancement_mode(studio)!='off':
            size=getattr(self.renderer,'preview_size',(self.renderer.width,self.renderer.height))
            self.renderer.resize_targets(*size)
        selection=[state['equipment'],state['head_visible'],state['effects_visible'],state.get('body_mod')]
        if state.get('body_mod') or any(v.get('mod') for v in state['equipment'].values()):
            import r5_pen
            selection.append(r5_pen.version(state))
        weapon_view=state.get('preview_mode','character')=='weapon'
        ornament = self.fashion_player().get(state['ornament']) if state.get('ornament') and not (weapon_view or mount_choice) else None
        action_choice = state.get('emote')
        pose_id='default'if (action_choice or mount_choice) else state.get('pose','default')
        ornament_pose = state.get('ornament_pose', 0)
        if ornament and ornament_pose > len(ornament.poses):
            raise ValueError('当前配饰没有这个站姿')
        skill = next((a for a in ornament.actions if a.id == action_choice['id']), None) if ornament and action_choice else None
        ornament_row = None
        if skill:
            if action_choice.get('phase'):
                raise ValueError('时尚配饰技能没有独立的结束段')
            ornament_row = {'id': skill.id, 'name': skill.name, 'key': skill.timeline, 'facial': False,
                            'persistent': False, 'start_key': None, 'end_key': None, 'end_id': None}
        elif ornament and not action_choice and pose_id == 'default':
            if ornament_pose and ornament.kind == 0:
                pose_id = f'pose_{ornament_pose}'
            elif ornament.kind in (1, 2):
                if ornament_pose:
                    entry = ornament.poses[ornament_pose - 1]
                    timeline, identifier = entry.timeline, entry.id
                    route = {}
                else:
                    timeline, identifier = 'ornament/idle', 7367
                    route = {'pap_key': 'resident/ornament', 'motion': f'ot_m{ornament.model:04}'}
                action_choice = {'id': identifier, 'time': 0.}
                ornament_row = {'id': identifier, 'name': ornament.name, 'key': timeline, 'facial': False,
                                'persistent': False, 'start_key': None, 'end_key': None, 'end_id': None, **route}
        weapon_drawn=state.get('weapon_drawn',False)if weapon_view else pose_id.startswith('weapon_')
        weapon_transition = False
        if state.get('emote')and not weapon_view:
            player=self.emote_player();player.configure_weapons(state.get('weapons'))
            if player.requires_weapon(state['emote']['id']):
                if not player.weapon_motion:raise NotImplementedError('此动作需要武器，请先在主武器栏试穿对应职业的武器。')
                weapon_drawn=True
                from animation.emote_weapon_controls import TRANSITION_CLIPS
                weapon_transition = player.by_id[state['emote']['id']]['key'] in TRANSITION_CLIPS
        if weapon_view:
            pose_id='weapon_1'if weapon_drawn and state.get('weapons',{}).get('MainHand',{}).get('item_id')else'default'
        external = getattr(self, 'external_pose', None)
        if external is not None:
            from animation.external_pose import allowed
            if external.owner.cancelled or external.cancelled.is_set() or not allowed(state):
                external = None
            else:
                selection.append(['external_pose', external.identity])
                if not state.get('emote'):
                    action_choice = ornament_row = None
                    if ornament_pose:
                        pose_id = state.get('pose', 'default')
        if pose_id!='default':selection.append(pose_id)
        if state.get('visor',False):selection.append('visor')
        hide_viera_ears=(not weapon_view and state['head_visible'] and state['equipment']['Head']['item_id'] is not None
                        and state.get('viera_ears_hidden',False) and self.character.outfit.race in (1701,1801))
        if hide_viera_ears:selection.append('viera_ears_hidden')
        if state.get('facewear'):selection.append(['facewear',state['facewear']])
        if state.get('weapons')or weapon_view:selection.append(['weapons',state.get('weapons'),'weapon' if weapon_view else 'character',state.get('weapon_focus','MainHand'),state.get('weapon_secondary_visible',True),weapon_drawn])
        if weapon_transition:selection.append('weapon_transition')
        key=json.dumps(selection,sort_keys=True)
        if key in self.scene_cache:
            scene=self.scene_cache[key];self.scene_cache.move_to_end(key)
        else:
            chosen={s:CHOICES[s](**{k:v for k,v in state['equipment'][s].items() if k!='mod'}) for s in CHOICES}
            from r5_gear import has_mods,resolve as mod_resolve
            if has_mods(state):
                scene,info=mod_resolve(self,{**state,'viera_ears_hidden':hide_viera_ears},chosen)
            elif state.get('weapons'):
                from weapons.weapons import Weapons
                if not hasattr(self.character,'weapons'):self.character.weapons=Weapons(self.character)
                scene,info=self.character.weapons.resolve_character(chosen,{**state,'viera_ears_hidden':hide_viera_ears})
            else:
                scene,info=self.character.resolve(chosen['Gloves'],feet=chosen['Feet'],body=chosen['Body'],legs=chosen['Legs'],
                    head=chosen['Head'],head_visible=state['head_visible'],viera_ears_hidden=hide_viera_ears)
            scene=self.accessories.resolve(scene,state,info)
            from character.facewear import Facewear
            if not hasattr(self.character,'facewear'):self.character.facewear=Facewear(self.character)
            scene=self.character.facewear.resolve(scene,state.get('facewear'))
            if pose_id!='default':
                from animation.pose_preview import apply_pose
                scene=apply_pose(scene,self.character.outfit,pose_id,pose_path=self.character.pose_path,weapons=state.get('weapons'))
            if external is not None:
                scene = external.apply(scene, self.character.outfit)
            from character.visor_preview import apply_visor
            scene=apply_visor(scene,self.character.outfit,info,state.get('visor',False))
            if getattr(scene,'r5_scale_ratio',None):
                from r5_layers import scaled_scene
                scene=scaled_scene(scene,self.character.outfit)
            if state.get('weapons')or weapon_view:
                from weapons.weapons import Weapons
                if not hasattr(self.character,'weapons'):self.character.weapons=Weapons(self.character)
                scene=self.character.weapons.resolve(scene,state.get('weapons'),view='weapon' if weapon_view else 'character',focus=state.get('weapon_focus','MainHand'),secondary=state.get('weapon_secondary_visible',True),drawn=weapon_drawn,transition=weapon_transition)
            # Keep the preset framing as a minimum, expanding only for actual
            # referenced geometry such as wings. Dye changes reuse this scene.
            import numpy as np
            low=scene.bounds.min(axis=0).copy();high=scene.bounds.max(axis=0).copy()
            for mesh in scene.meshes:
                if not len(mesh['indices']):continue
                visible=mesh['posed_positions'][np.unique(mesh['indices'])]
                low=np.minimum(low,visible.min(axis=0));high=np.maximum(high,visible.max(axis=0))
            scene.bounds=np.asarray((low,high));self.scene_cache[key]=scene
            # Final scene geometry is immutable. Own byte-backed copies keep
            # source/outfit arrays independent, and cannot become writeable
            # again through a NumPy view. The renderer can safely reuse the
            # existing content-keyed GPU allocation without rehashing MBs.
            def freeze(array):
                value=np.frombuffer(array.tobytes(),dtype=array.dtype)
                return value if array.ndim==1 else value.reshape(array.shape)
            scene.meshes=[{**mesh,'vertices':freeze(mesh['vertices']),
                'indices':freeze(np.ascontiguousarray(mesh['indices'],dtype='<u4'))}for mesh in scene.meshes]
            while len(self.scene_cache)>6:self.scene_cache.popitem(last=False)
        from render.studio_lighting import BENCHMARK_CLOSEUP_START,benchmark_face_frame
        if (not weapon_view and studio['camera']=='benchmark' and state['zoom']>BENCHMARK_CLOSEUP_START
                and not hasattr(scene,'benchmark_face_frame')):
            # Anchor to the posed face before playback so camera motion is
            # independent of facial animation, hair, and equipment framing.
            scene.benchmark_face_frame=benchmark_face_frame(scene.meshes)
            character_bounds=self.character.base.bounds[:,1]
            scene.benchmark_pan_height=float(character_bounds.max()-character_bounds.min())
        portrait = None
        portrait_key = None
        if state.get('portrait') and not weapon_view:
            from animation.portrait_pose import PortraitPose, pose_key
            portrait = getattr(self, '_portrait_pose', None)
            if portrait is None or portrait.outfit is not self.character.outfit:
                self._portrait_pose = portrait = PortraitPose(self.character.outfit)
            portrait_key = pose_key(state)
        if action_choice or state.get('expression'):
            if portrait is not None:
                portrait.reset_static()
                scene, changed = self.emote_player().apply(
                    scene, action_choice, state.get('expression'), settings=state.get('motion_options'),portrait=portrait, portrait_key=portrait_key,
                    ornament_row=ornament_row)
            elif ornament_row is not None:
                scene, changed = self.emote_player().apply(
                    scene, action_choice, state.get('expression'), ornament_row=ornament_row)
            else:
                scene, changed = self.emote_player().apply(scene,action_choice,state.get('expression'),settings=state.get('motion_options'))
            if changed:
                self.renderer.invalidate_character_layers()
        elif portrait is not None:
            scene, changed = portrait.static_scene(scene, portrait_key)
            if changed:
                self.renderer.invalidate_character_layers()
        if portrait is None and getattr(self, '_portrait_pose', None) is not None:
            if self._portrait_pose.outfit is self.character.outfit:
                self._portrait_pose.reset_static()
            else:
                self._portrait_pose = None
        action_assets=None
        ornament_visible = bool(ornament and (ornament.kind == 0 or not state.get('emote') or skill))
        if ornament_visible:
            fashion = self.fashion_player()
            seconds = scene.action_effect_frame / 30 if skill else 0.
            previous_frame = fashion.frame
            scene = fashion.apply(scene, ornament, skill, seconds, standing=not state.get('emote'))
            if previous_frame != fashion.frame:
                self.renderer.invalidate_character_layers()
        elif getattr(self, '_fashion_player', None) is not None:
            self._fashion_player.clear()
        if mount_choice:
            mount = self.mount_catalog(getattr(self, '_mount_language', None)).get(mount_choice['id'])
            if mount is None:
                raise ValueError('当前资源没有此坐骑。')
            from render.mount_preview import MountPreview
            preview = getattr(self, '_mount_preview', None)
            if preview is None or preview.character is not self.character:
                self._mount_preview = preview = MountPreview(self.character, self.emote_player())
            from render.studio_lighting import BENCHMARK_INDOOR
            scene, _ = preview.apply(scene, mount, mount_choice,
                                     accurate_positions=studio.get('material_environment') == BENCHMARK_INDOOR)
        else:
            self._mount_preview = None
        if pet is not None:
            scene = self.pet_preview().perched(scene, pet)
        if state.get('emote',{}).get('id',0)>=1000000:
            self.action_assets=None;scene.action_assets=None
            scene.emote.update(assets_prepared=True,asset_preparation_notices=())
        elif state.get('emote'):
            from animation.emote_assets import ActionAssets
            player=self.emote_player()
            base=scene.emote_base_scene
            if skill:scene.emote['ornament_skill']=True
            action_assets=getattr(self,'action_assets',None)
            if action_assets is None or not action_assets.matches(player,base,state['emote']['id'],state['effects_visible']):
                self.action_assets=action_assets=ActionAssets(
                    player,base,state['emote']['id'],state['effects_visible'],ornament_row=ornament_row)
            scene.action_assets=action_assets
        else:
            self.action_assets=None
        if scene.pending_meshes or scene.omitted:raise NotImplementedError('当前装备含尚未接入的可见部件')
        residency=getattr(self.renderer,'memory_residency',None)
        transition=residency.begin(scene)if residency else False
        self.renderer.zoom=state['zoom'];self.renderer.pitch=state['pitch'];self.renderer.roll=state.get('roll',0);self.renderer.pan=state['pan'];self.renderer.pan_x=state['pan_x']
        self.renderer.character_visible=state.get('character_visible',True)or weapon_view or pet is not None
        self.renderer.temporal_state=state
        joint_preparation = None
        try:
            if action_assets is not None:
                action_assets.prepare(self,scene)
            if (getattr(scene,'effect_frame',None)!=frame
                    or getattr(scene,'effects_enabled',True)!=state['effects_visible']
                    or (mount_choice and getattr(scene,'mount_effects_enabled',True)!=state.get('mount_effects', True))
                    or getattr(scene,'effect_draw_only',True)!=getattr(self,'effect_draw_only',True)):
                joint_preparation = self.begin_joint_preparation(scene, state['yaw'])
                if joint_preparation is not None:
                    self.renderer.pending_joint_palettes = (scene, joint_preparation)
                if mount_choice:
                    self.prepare_effects(scene, enabled=state['effects_visible'], frame=frame,
                                         mount_enabled=state.get('mount_effects', True))
                else:
                    self.prepare_effects(scene, enabled=state['effects_visible'], frame=frame)
            if action_assets is not None:
                scene.emote['assets_prepared']=action_assets.ready
                scene.emote['asset_preparation_notices']=tuple(action_assets.notices)
            if getattr(getattr(scene,'pack',None),'network',None)is not None:
                from resources.network_loading import prepare_scene_inputs
                action_textures = frozenset(data['path'] for sample in scene.effect_samples
                    if sample.get('effect_instance',('',))[0]=='action'
                    for data in sample['textures'].values() if not data.get('screen_copy'))
                if getattr(self,'_network_input_scene',None)is not scene or getattr(self,'_network_action_textures',None)!=action_textures:
                    prepare_scene_inputs(self.renderer,scene)
                    self._network_action_textures=action_textures
            try:
                image,_=self.renderer.draw_scene(scene,state['yaw'])
            except (FileNotFoundError, NotImplementedError) as exc:
                from effects.effect_sample import UnsupportedEffect
                if not isinstance(exc, (FileNotFoundError, UnsupportedEffect)):
                    raise
                mount_source = getattr(scene, 'mount_source', None)
                mount_paths = {effect.path for effect in mount_source.monster_effects} if mount_source else set()
                def optional(sample):
                    return (sample.get('effect_instance', ('',))[0] == 'action'
                            or sample.get('effect_path') in mount_paths)
                retained = [sample for sample in scene.effect_samples if not optional(sample)]
                if len(retained) == len(scene.effect_samples):
                    raise
                scene.effect_samples = retained
                for summary in scene.effect_summaries:
                    if summary.get('owner') == 'action' or summary.get('path') in mount_paths:
                        summary.update(sampled_particles=0,particles_rendered=False,pending=[*summary['pending'],str(exc)])
                scene.effect_notices.append('部分坐骑特效暂未绘制。' if mount_paths else '动作特效暂未绘制，角色和道具继续预览。')
                self.renderer.invalidate_character_layers()
                image,_=self.renderer.draw_scene(scene,state['yaw'])
            self._network_input_scene=scene
        except Exception:
            for history in getattr(scene,'simple_histories',{}).values():history.discard()
            scene.effect_frame=None
            if transition:
                if action_assets is not None:action_assets.ready=False
                residency.finish(scene,False);self.scene_cache.pop(key,None)
                if residency.active_scene is not None:
                    from resources.resource_residency import release_inactive_cpu
                    release_inactive_cpu(self,residency.active_scene)
            raise
        finally:
            if joint_preparation is not None:
                self.renderer.pending_joint_palettes = None
                if not joint_preparation.cancel():
                    wait((joint_preparation,))
        if transition:
            if action_assets is not None:action_assets.retain(self.renderer)
            residency.finish(scene,True)
            from resources.resource_residency import release_inactive_cpu
            release_inactive_cpu(self,scene)
        self.renderer.prune_face_paint_layer_textures(scene)
        for history in getattr(scene,'simple_histories',{}).values():history.commit()
        if self.system_memory_pressure.active:
            # Wait until the new frame succeeds so both scenes remain
            # available to the normal transition and rollback paths.
            while len(self.scene_cache) > 1:
                self.scene_cache.popitem(last=False)
        self.effect_frame=frame
        url=self.image_record(image)
        portrait_notice = getattr(scene, 'portrait_notice', None)
        result={'image':url,'state':state,'seconds':round(time.perf_counter()-started,3),
            'visible_meshes':len(scene.meshes),'renderer':'native-d3d11-3d','scene_cache_entries':len(self.scene_cache),
            'shader_families':sorted({mesh['material']['shader']for mesh in scene.meshes}),
            'notices':sorted({mesh['preview_notice']for mesh in scene.meshes if mesh.get('preview_notice')}|set(scene.effect_notices)|set(getattr(scene,'weapon_notices',()))|set(getattr(scene,'r5_notices',()))|({portrait_notice} if portrait_notice else set())),
            'equipment_effects':scene.effect_summaries,'effect_draws':self.renderer.last_effect_draws,'effect_frame':frame,
            'visor':scene.visor,'weapons':getattr(scene,'weapon_models',[]),'weapon_effect_instances':len(getattr(scene,'weapon_effect_inputs',())),
            'viera_ear_toggle':not weapon_view and getattr(scene,'viera_ear_toggle',False),
            'emote':getattr(scene,'emote',None) if state.get('emote') else None,
            'expression':getattr(scene,'expression',None), 'ornament_visible':ornament_visible,
            'mount':getattr(scene,'mount_result',None)}
        if any(v.get('mod') for v in state['equipment'].values()):
            from r5_gear import single_dye_slots
            result['mod_single_dye']=single_dye_slots(scene)
        if skipped:
            result['skipped_equipment'] = skipped
            result['notices'][:0] = skipped
        if getattr(getattr(self, 'benchmark_appearance', None), 'equipment', None) is not None:
            result['benchmark_body'] = self.character.outfit.race
        if not mount_choice:
            self.external_pose = external
        result['external_pose'] = external is not None
        from copy import copy
        with self.lock:self.last=result;self.last_scene=copy(scene)
        if not(action_choice or state.get('expression'))and getattr(self,'emotes',None)is not None:self.emotes.current=None
        return result

    def monster_catalogue(self, language=None):
        from catalog.monsters import catalogue
        cache = getattr(self, '_monster_catalogue', None)
        if cache is None or cache[:2] != (self.pack, language):
            entries, duties = catalogue(self.pack, language)
            self._monster_catalogue = self.pack, language, {entry.key: entry for entry in entries}, duties
        return self._monster_catalogue[2:]

    def pet_catalogue(self, language=None):
        from catalog.pets import catalogue
        cache = getattr(self, '_pet_catalogue', None)
        if cache is None or cache[0] is not self.pack or language is not None and cache[1] != language:
            self._pet_catalogue = cache = self.pack, language, catalogue(self.pack, language)
        return cache[2]

    def pet_preview(self):
        from render.pet_preview import PetPreview
        preview = getattr(self, '_pet_preview', None)
        if preview is None or preview.character is not self.character:
            self._pet_preview = preview = PetPreview(self.character)
        return preview

    def render_monster(self, state, started, *, pet=None):
        from copy import copy
        from render.monster_preview import MonsterPreview, finish_effects, prepare_effects
        from render.studio_lighting import BACKGROUNDS, options
        self.refresh_memory_pressure(started)
        renderer = self.renderer
        studio = options(self.studio)
        renderer.studio_options = studio
        renderer.studio_background = BACKGROUNDS[studio['background']][1]
        if renderer.native_surface:
            renderer.resize_native(renderer.native_surface.width, renderer.native_surface.height)
        elif hasattr(renderer, 'preview_size') or sampling_scale(studio) > 1 or enhancement_mode(studio) != 'off':
            renderer.resize_targets(*getattr(renderer, 'preview_size', (renderer.width, renderer.height)))
        renderer.zoom, renderer.pitch, renderer.roll = state['zoom'], state['pitch'], state.get('roll', 0)
        renderer.pan, renderer.pan_x = state['pan'], state['pan_x']
        renderer.character_visible = True
        renderer.temporal_state = state
        notices = []
        seconds = state.get('monster_time', 0.)
        pet_mode = state['preview_mode'] == 'pet'
        show_effects = False
        if pet is not None:
            seconds = state.get('pet_time', 0.)
            scene = self.pet_preview().idle(pet, seconds)
            scene.effect_frame = seconds * 30
            scene.effect_point_lights = []
            animation = bool(scene.monster_motion)
            notices.extend(scene.monster_notices)
            show_effects = state.get('pet_effects', True)
        elif pet_mode or state.get('monster') is None:
            scene = copy(self.character.base)
            scene.meshes = []
            scene.effect_samples = []
            scene.effect_point_lights = []
            scene.effect_frame = 0.
            animation = False
        else:
            rows, _ = self.monster_catalogue(getattr(self, '_monster_language', None))
            entry = rows.get(state['monster'])
            if entry is None:
                raise ValueError('当前资源来源没有此魔物记录。')
            preview = getattr(self, '_monster_preview', None)
            if preview is None or preview.character is not self.character:
                self._monster_preview = preview = MonsterPreview(self.character)
            scene = preview.scene(entry, seconds)
            scene.effect_frame = seconds * 30
            scene.effect_point_lights = []
            animation = bool(scene.monster_motion or scene.monster_effects)
            notices.extend(scene.monster_notices)
            show_effects = state['monster_effects']
        residency = renderer.memory_residency
        source = getattr(scene, 'monster_source', scene)
        transition = residency.begin(source)
        try:
            if show_effects:
                notices.extend(prepare_effects(renderer, scene, scene.effect_frame))
            else:
                scene.effect_samples = []
            image, _ = renderer.draw_scene(scene, state['yaw'])
        except Exception:
            finish_effects(scene, False)
            if transition:
                residency.finish(source, False)
            raise
        finish_effects(scene, True)
        if transition:
            residency.finish(source, True)
        result = dict(image=self.image_record(image), state=state, notices=list(dict.fromkeys(notices)),
                      visible_meshes=len(scene.meshes), seconds=round(time.perf_counter() - started, 3),
                      effect_frame=scene.effect_frame, emote=None,
                      renderer='native-d3d11-3d', effect_draws=renderer.last_effect_draws,
                      weapons=[], visor={}, ornament_visible=False)
        result['pet_animation' if pet_mode else 'monster_animation'] = animation
        with self.lock:
            self.last = result
            self.last_scene = None
        return result

    def check_export_subject(self):
        if self.export_hold:
            raise ValueError('上次预览未完成，已暂停导出。请重新试穿，或在主窗口确认导出上次成功的模型。')
        state=(self.last or {}).get('state',{})
        if state.get('preview_mode','character') not in ('character','weapon') or state.get('mount'):
            raise ValueError('请先切回角色试穿或武器预览，并取消坐骑。')

    @tracked
    def export_blend(self,destination,options=None):
        self.check_export_subject()
        from blend_export import export_current
        return export_current(self,destination,options)

    @tracked
    def export_pmx(self,destination,options=None):
        self.check_export_subject()
        if self.status!='ready'or self.last_scene is None or self.character is None:
            raise ValueError('请先成功加载角色预览')
        from pmx_export import export_scene,export_source,DEFAULT_SCALE
        options={}if options is None else options
        if not isinstance(options,dict)or set(options)-{'scale','resolution','textures','overwrite','rig','ik','expressions','physics'}:
            raise ValueError('PMX 导出选项不正确')
        for key in('textures','overwrite','ik','expressions','physics'):
            if key in options and type(options[key])is not bool:raise ValueError('PMX 导出选项不正确')
        if options.get('rig')=='standard'and getattr(self,'last',{}).get('state',{}).get('preview_mode')=='weapon':
            raise ValueError('单独预览武器时请使用原生骨架，或切回角色预览导出标准 MMD 骨架')
        destination=Path(destination).absolute()
        if destination.resolve().is_relative_to(self.game):raise ValueError('PMX 不能保存到游戏安装目录')
        arguments={'scale':options.get('scale',DEFAULT_SCALE),'overwrite':options.get('overwrite',False),
            'check_cancel':self.load_cancel.check,'rig':options.get('rig','native'),
            'ik':options.get('ik',True),'expressions':options.get('expressions',True),'physics':options.get('physics',True)}
        scene=export_source(self.last_scene,arguments['rig'])
        if options.get('textures',True):
            from pmx_material import MaterialBaker
            with MaterialBaker(scene,options.get('resolution',1024))as baker:
                return export_scene(scene,self.character.outfit,destination,material_provider=baker,**arguments)
        return export_scene(scene,self.character.outfit,destination,**arguments)

    def emote_player(self):
        from animation.emote_preview import EmotePreview
        if getattr(self,'emotes',None)is None or self.emotes.character is not self.character:self.emotes=EmotePreview(self.character)
        return self.emotes

    def emote_catalog(self):
        import r5_store as store
        return [store.motion_row(r) for r in store.entries('motion')]+self.emote_player().rows

    def fashion_player(self):
        from render.fashion_preview import FashionPreview
        player = getattr(self, '_fashion_player', None)
        if player is None or player.character is not self.character:
            self._fashion_player = player = FashionPreview(self.character)
        return player

    def fashion_catalog(self):
        return tuple(self.fashion_player().rows.values())

    def mount_catalog(self, language=None):
        from character.mounts import catalogue
        cached = getattr(self, '_mount_catalogue', None)
        if cached is None or cached[:2] != (self.pack, language):
            self._mount_catalogue = self.pack, language, catalogue(self.pack, language)
        return self._mount_catalogue[2]

    def prepare_effects(self,scene,*,enabled=True,frame=30.,mount_enabled=True):
        scene.effect_samples=[];scene.effect_summaries=[];scene.effect_notices=[]
        scene.effect_point_lights=[]
        scene.effects_enabled=enabled
        scene.mount_effects_enabled=mount_enabled
        scene.effect_draw_only=getattr(self,'effect_draw_only',True)
        for history in getattr(scene,'simple_histories',{}).values():history.discard()
        enabled = enabled and self.character.outfit.equipment_effects_enabled
        mount_source = getattr(scene, 'mount_source', None)
        if not enabled and not (mount_source and mount_enabled):
            scene.effect_frame=frame;return
        from effects.effect_sample import prepare,UnsupportedEffect
        from effects.effect_simple_history import SimpleHistory
        outfit=self.character.outfit
        worlds=scene.skinning@outfit.bind
        bones={name:worlds[index]for name,index in outfit.names.items()}
        bones.update(getattr(scene,'visor_bones',{}))
        sources={(mesh['slot'],mesh['equipment_effect_source'].path):(mesh['equipment_effect_source'],bones,None)
            for mesh in scene.meshes if enabled and mesh.get('equipment_effect_source')is not None}
        if sources and not hasattr(outfit,'effect_bind_points'):
            from effects.effect_binding import EffectBindPoints
            outfit.effect_bind_points=EffectBindPoints(scene.pack,outfit.base.pose['identity']['race_sex_id'])
        if enabled and getattr(scene, 'fashion_effect_notice', None):
            scene.effect_notices.append(scene.fashion_effect_notice)
        if enabled and getattr(scene, 'fashion_effect', None):
            effect, points = scene.fashion_effect
            sources['Ornament', effect.path] = (effect, scene.fashion_bones, points)
        if mount_source is not None and mount_enabled:
            scene.effect_notices.extend(mount_source.monster_notices)
            for effect in mount_source.monster_effects:
                sources['Ornament', effect.path] = (effect, scene.mount_bones, mount_source.monster_effect_points)
        for (slot,path),(effect,source_bones,source_points) in sources.items():
            points=source_points if source_points is not None else outfit.effect_bind_points
            is_mount = mount_source is not None and source_bones is scene.mount_bones
            source_frame = scene.mount_effect_frame if is_mount else frame
            if not hasattr(scene,'simple_histories'):scene.simple_histories={}
            key=(slot,path)
            history=scene.simple_histories.get(key)
            if history is None:history=scene.simple_histories[key]=SimpleHistory(effect)
            history.begin()
            try:
                options = {}
                if source_points is not None:
                    from animation.emote_effects import timeline_events
                    root = mount_source.monster_root_bone if is_mount else 'n_root'
                    options = {'timeline_events': timeline_events(effect, source_frame), 'action_root': source_bones[root],
                               'point_lights': scene.effect_point_lights}
                samples,pending=prepare(effect,source_bones,source_frame,bind_points=points,simple_history=history.sample,
                                        emitter_history=history.emitters,draw_only=scene.effect_draw_only,**options)
            except (UnsupportedEffect,ValueError,FileNotFoundError) as error:
                if slot != 'Ornament':
                    raise
                samples,pending=(),(str(error),)
            source_discarded=0
            if samples:
                from effects.effect_renderer import EffectRenderer
                if not hasattr(self.renderer,'effect_renderer'):self.renderer.effect_renderer=EffectRenderer(self.renderer,scene.pack)
                accepted=[];pending=list(pending)
                for sample in samples:
                    try:
                        self.renderer._effect_scope=self.renderer.effect_renderer
                        plan=self.renderer.effect_renderer.plan(sample)
                    except UnsupportedEffect as error:pending.append(str(error))
                    else:
                        if plan.get('native_discard'):source_discarded+=1
                        else:accepted.append(sample)
                    finally:self.renderer._effect_scope=None
                samples=accepted;pending=tuple(sorted(set(pending)))
            scene.effect_samples.extend({**s,'effect_path':path,'effect_instance':(slot,path)}for s in samples)
            scene.effect_summaries.append({**effect.summary(),'slot':slot,'preview_frame':source_frame,
                  'sampled_particles':len(samples),'source_shader_discarded_particles':source_discarded,
                  **({'point_lights':len(scene.effect_point_lights)} if slot=='Ornament' else {}),
                  'pending':list(pending),'preview_policy':'sampled-normal-scheduler-stable-probability-source-packed-UV-random',
                'particles_rendered':bool(samples),'effect_complete':False})
            if getattr(points, 'sha256', None):
                scene.effect_summaries[-1]['attachment_source']={'path':points.path,'sha256':points.sha256}
            if effect.missing:scene.effect_notices.append('装备附加特效文件在本机缺失。')
            elif samples:
                scene.effect_notices.append('装备特效：'+('部分粒子尚未接入。'if pending else'尚未完成完整特效还原。'))
            else:scene.effect_notices.append('装备主体已显示，附加粒子特效尚未绘制。')
        inputs=getattr(scene,'weapon_effect_inputs',()) if enabled else ()
        if inputs:
            try:
                from weapons.weapon_effects import WeaponEffects,preview_composition_layer
                if not hasattr(self.character,'weapons'):
                    from weapons.weapons import Weapons
                    self.character.weapons=Weapons(self.character)
                weapons=self.character.weapons
                if not hasattr(weapons,'effect_provider'):weapons.effect_provider=WeaponEffects(scene.pack)
                provider=weapons.effect_provider
            except(UnsupportedEffect,ValueError,FileNotFoundError)as error:
                scene.effect_notices.append('武器特效暂未显示：'+str(error))
            else:
                for context in inputs:
                    key=('weapon',context.slot,context.part,context.path)
                    effect=None;policy={};samples=();pending=();source_discarded=0
                    try:
                        effect=provider.source(context)
                        if not hasattr(scene,'simple_histories'):scene.simple_histories={}
                        history=scene.simple_histories.get(key)
                        if history is None:history=scene.simple_histories[key]=SimpleHistory(effect)
                        history.begin()
                        samples,pending,policy=provider.sample(context,effect,frame,history.sample,
                            draw_only=scene.effect_draw_only)
                        if samples:
                            from effects.effect_renderer import EffectRenderer
                            if not hasattr(self.renderer,'effect_renderer'):self.renderer.effect_renderer=EffectRenderer(self.renderer,scene.pack)
                            accepted=[];pending=list(pending)
                            for sample in samples:
                                layer=sample.get('draw_layer')
                                if self.renderer.material_glow_enabled and layer!=2:
                                    preview_layer=preview_composition_layer(effect,layer)
                                    if preview_layer is None:
                                        pending.append(f'武器特效合成层 {layer} 尚未接入')
                                        continue
                                    sample={**sample,'preview_draw_layer':preview_layer}
                                try:
                                    self.renderer._effect_scope=self.renderer.effect_renderer
                                    plan=self.renderer.effect_renderer.plan(sample)
                                except UnsupportedEffect as error:pending.append(str(error))
                                else:
                                    if plan.get('native_discard'):source_discarded+=1
                                    else:accepted.append(sample)
                                finally:self.renderer._effect_scope=None
                            samples=accepted
                    except(UnsupportedEffect,ValueError,FileNotFoundError)as error:
                        samples=();pending=(str(error),)
                    pending=tuple(sorted(set(pending)))
                    scene.effect_samples.extend({**s,'effect_path':context.path,'effect_instance':key}for s in samples)
                    scene.effect_summaries.append({**(effect.summary()if effect else{'path':context.path}),
                        'slot':context.slot,'part':context.part,'owner':'weapon','preview_frame':frame,
                        'sampled_particles':len(samples),'source_shader_discarded_particles':source_discarded,
                        'pending':list(pending),'particles_rendered':bool(samples),
                        'effect_complete':False,'preview_policy':'source-weapon-cold-state-v1','state_policy':policy,
                        'attachment_source':{'kind':'MDL.ElementId','model_set':context.model_set,'body':context.body,
                                             'skeleton':context.skeleton_path}})
                    if pending:scene.effect_notices.append('武器特效初步预览：部分粒子或时间线规则尚未接入。')
        if getattr(scene,'action_effects',()):
            self.prepare_action_effects(scene,bones)
        scene.effect_frame=frame

    def prepare_action_effects(self, scene, bones):
        from animation.emote_effects import ActionEffectSources, studio_effect_exposure, timeline_events
        from effects.effect_binding import EffectBindPoints
        from effects.effect_sample import prepare, UnsupportedEffect
        from effects.effect_simple_history import SimpleHistory

        overrides = getattr(scene, 'action_attachment_overrides', None)
        if overrides:
            bones = {**bones, **overrides}

        outfit = self.character.outfit
        if not hasattr(outfit, 'effect_bind_points'):
            outfit.effect_bind_points = EffectBindPoints(scene.pack, outfit.race)
        sources = getattr(self, 'action_effect_sources', None)
        if sources is None or sources.pack is not scene.pack:
            self.action_effect_sources = sources = ActionEffectSources(scene.pack)
        expected = set()
        for cue in scene.action_effects:
            age = scene.action_effect_frame - cue.start
            if age < -1e-7:
                continue
            age = max(0.,age)
            key = ('action',scene.emote['source_path'],cue.scope,cue.event,cue.path)
            expected.add(key)
            pending = []
            samples = []
            effect = None
            try:
                effect = sources.get(cue.path)
                history = scene.simple_histories.get(key)
                if history is None:
                    history = scene.simple_histories[key] = SimpleHistory(effect)
                history.begin()
                values, notices = prepare(effect,bones,age,bind_points=outfit.effect_bind_points,
                                           simple_history=history.sample,emitter_history=history.emitters,
                                           timeline_events=timeline_events(effect,age,notices=pending),action_root=bones.get('n_root'),
                                           ornament_skill=scene.emote.get('ornament_skill',False),
                                           draw_only=scene.effect_draw_only)
                pending.extend(notices)
                if values:
                    from effects.effect_renderer import EffectRenderer
                    if not hasattr(self.renderer,'effect_renderer'):
                        self.renderer.effect_renderer=EffectRenderer(self.renderer,scene.pack)
                    for sample in values:
                        if self.renderer.material_glow_enabled and sample.get('draw_layer') not in (1,2):
                            pending.append(f'动作特效合成层 {sample.get("draw_layer")} 尚未接入')
                            continue
                        try:
                            self.renderer._effect_scope = self.renderer.effect_renderer
                            plan = self.renderer.effect_renderer.plan(sample)
                        except UnsupportedEffect as exc:
                            pending.append(str(exc))
                        else:
                            if not plan.get('native_discard'):
                                samples.append(sample)
                        finally:
                            self.renderer._effect_scope = None
            except (UnsupportedEffect,ValueError,FileNotFoundError,IndexError) as exc:
                pending.append(str(exc))
            scene.effect_samples.extend({**sample,**studio_effect_exposure(cue.path,sample),
                                         'effect_path':cue.path,'effect_instance':key} for sample in samples)
            scene.effect_summaries.append({**(effect.summary() if effect else {'path':cue.path}),
                'owner':'action','event':cue.event,'scope':cue.scope,'preview_frame':age,
                'sampled_particles':len(samples),'particles_rendered':bool(samples),'pending':sorted(set(pending))})
            if pending:
                scene.effect_notices.append('动作特效：部分原始粒子或附着规则尚未接入。')
        for key in list(scene.simple_histories):
            if key[0]=='action' and key not in expected:
                del scene.simple_histories[key]

    def import_dat(self,raw,name):
        path,key=self.library.add(raw,name);self.refresh_presets()
        try:return {**self.load(key),'imported':True,'model_loaded':True}
        except Exception as error:
            # The DAT copy was successfully committed before model loading.
            # Preserve that result and the previous model; do not report the
            # whole import as a failure or silently substitute an appearance.
            self.write_error(error)
            return {'imported':True,'model_loaded':False,'preset':self.presets[key][1],
                'preview_error':str(error),'appearance':self.appearance_state()}

    def create_preset(self,payload):
        from storage.builtin_presets import CREATION_PROFILES,benchmark_example_dat,example_dat
        from cn_character import CLANS
        if not isinstance(payload,dict)or set(payload)-{'profile','tribe','name','benchmark'}:raise ValueError('新建预设参数不正确')
        benchmark=payload.get('benchmark',False)
        if type(benchmark) is not bool or benchmark and self.benchmark_appearance is None:
            raise ValueError('请先配置 8.0 跑分捏脸资源')
        profile=next((p for p in CREATION_PROFILES if p['id']==payload.get('profile')),None)
        if profile is None or payload.get('tribe')not in profile['tribes']:raise ValueError('请选择有效的种族、性别与部族')
        tribe=payload['tribe'];fields=self.appearance_options.fields(tribe,profile['gender'])
        hair=next(f['choices'][0]['value']for f in fields if f['field']=='hair')
        seed=(profile['race'],tribe,hair,profile['label'],profile['gender'])
        raw=(benchmark_example_dat(*seed,self.appearance_options.cmp,
                                   benchmark_cmp=self.benchmark_appearance.customize_palette)
             if benchmark else example_dat(*seed))
        name=payload.get('name')or profile['label']+'-'+CLANS[tribe]+'.dat'
        if not isinstance(name,str):raise ValueError('预设名称不正确')
        return {**self.import_dat(raw,name),'created':True}

    def upgrade_benchmark_preset(self,payload):
        from storage.builtin_presets import benchmark_dat
        from storage.presets import decode
        from preset_customization import benchmark_lip_palette
        if self.benchmark_appearance is None:raise ValueError('请先配置 8.0 跑分捏脸资源')
        key,path,raw=self.appearance_changes(payload)
        cmp=self.appearance_options.cmp
        upgraded=benchmark_dat(raw,cmp,benchmark_cmp=self.benchmark_appearance.customize_palette,
                               paint_palette=self.benchmark_appearance.palette,
                               lip_palette=benchmark_lip_palette(cmp,self.pack))
        previous_id=getattr(self,'active_preset',None)
        previous_path=getattr(self,'active_preset_path',None)
        previous_preview=self.appearance_is_preview
        previous_result=self.last
        previous_pose,previous_rig=self.external_pose,self.external_rig
        preserve_pose=key==previous_id
        parameters=decode(upgraded)['parameters']
        self.appearance_options.fields(parameters['tribe'],parameters['gender'],benchmark=True)
        result=self.load_preset_path(key,self._appearance_preview_path(upgraded),preserve_pose=preserve_pose)
        try:self.library.upgrade_benchmark(path,upgraded,payload['sha256'])
        except (OSError,ValueError):
            if previous_id is not None:
                self.last=previous_result
                self.external_pose,self.external_rig=previous_pose,previous_rig
                self.load_preset_path(previous_id,previous_path,preserve_pose=True)
                self.appearance_is_preview=previous_preview
            raise
        self.refresh_presets();self.active_preset_path=path
        return {**result,'preset':self.presets[key][1],'appearance':self.appearance_state(),
                'editor':self.describe_appearance(key)}

    def delete_preset(self,payload):
        from storage.presets import digest
        key=payload['id']
        if key not in self.presets:raise ValueError('本地预设不存在')
        if len(self.presets)<2:raise ValueError('请至少保留一份角色预设')
        path,record=self.presets[key]
        if not record.get('app_owned')or path.resolve()!=self.library.path(record['file_name']):raise ValueError('只能删除软件预设库内的预设')
        if digest(path.read_bytes())!=payload['sha256']:raise ValueError('预设已被修改，请刷新后再删除')
        switched=key==self.active_preset
        result=self.load(next(k for k in self.presets if k!=key))if switched else{}
        try:self.library.remove(record['file_name'],payload['sha256'])
        except Exception as error:
            if not switched:raise
            # The fallback is already visible. Report it explicitly instead of
            # claiming the original character was retained after a file error.
            return {**result,'deleted':False,'switched':True,'delete_error':str(error)}
        self.refresh_presets()
        return {**result,'deleted':True,'deleted_id':key,'switched':switched}

    def describe_appearance(self,key,tribe=None):
        from storage.presets import decode
        if key not in self.presets:raise ValueError('本地预设不存在')
        path,_=self.presets[key];record=decode(path.read_bytes());p=record['parameters']
        tribe=p['tribe']if tribe is None else tribe
        from cn_character import race_for_tribe
        if race_for_tribe(tribe)!=p['race']:raise ValueError('部族必须属于当前预设种族')
        benchmark = record['format_version'] == 9
        fields = self.appearance_options.fields(tribe, p['gender'], benchmark=benchmark)
        if benchmark and p['race'] != 7:
            from preset_customization import benchmark_lip_palette
            lip_field = 'lip_color_or_fur_pattern'
            lip_option = next(option for option in fields if option['field'] == lip_field)
            value = p[lip_field]
            if not any(choice['value'] == value for choice in lip_option['choices']):
                # Imported and converted presets can use an indexed color
                # outside the selectable palette, including dark red at 255.
                palette = benchmark_lip_palette(self.appearance_options.cmp, self.pack)
                color = '#' + palette[value * 4:value * 4 + 3].hex()
                current = {'value': value, 'label': str(value), 'color': color}
                fields = [{**option, 'choices': [*option['choices'], current]}
                          if option is lip_option else option for option in fields]
        return {**record,'id':key,'file_name':path.name,'directory':str(self.library.root),
            'fields':fields,
            'appearance':self.appearance_state(key),
            'scope':'发型列表包含当前角色适用的国服创建和理发店款式，不检查游戏内解锁状态；其他捏脸选项来自当前客户端菜单'}

    def appearance_changes(self,payload):
        from storage.presets import decode,change_bytes,digest
        key=payload['id']
        if key not in self.presets:raise ValueError('本地预设不存在')
        path,_=self.presets[key];old=path.read_bytes();changes=payload['changes']
        if digest(old)!=payload['sha256']:raise ValueError('这份预设已被其他窗口或程序修改，请重新打开编辑')
        proposed=change_bytes(old,changes)
        self.appearance_options.validate(decode(old)['parameters'],decode(proposed)['parameters'])
        return key,path,proposed

    def _appearance_preview_path(self,proposed):
        from ff14_readonly import safe_output
        from storage.presets import digest
        # This is a content-addressed preparation input, outside the user's
        # selectable preset library. The selected DAT is never written.
        path=safe_output(AppPaths(ROOT).derived('appearance-previews')/(digest(proposed)+'.dat'),self.game)
        if path.exists():
            if path.read_bytes()!=proposed:raise ValueError('外观预览缓存文件已改变')
        else:
            temporary=path.with_name('.'+secrets.token_hex(16)+'.tmp')
            try:temporary.write_bytes(proposed);temporary.replace(path)
            finally:
                if temporary.exists():temporary.unlink()
        return path

    def preview_appearance(self,payload):
        key,_,proposed=self.appearance_changes(payload)
        path=self._appearance_preview_path(proposed)
        result=self.load_preset_path(key,path,reuse_material=True)
        self.appearance_is_preview=self.rendered_parameters!=self.presets[key][1]['parameters']
        return {**result,'appearance':self.appearance_state()}

    def save_appearance(self,payload):
        key,path,_=self.appearance_changes(payload)
        self.library.replace(path,payload['changes'],payload['sha256']);self.refresh_presets()
        cache_ready=True;cache_error=None
        if key==getattr(self,'active_preset',None):
            self.appearance_is_preview=False
            if self.rendered_parameters==self.presets[key][1]['parameters']:
                self.active_preset_path=path
            try:self.characters.persist_saved(path,self.character)
            except Exception as error:
                cache_ready=False;cache_error=str(error);self.write_error(error)
        return {'preset':self.presets[key][1],'appearance':self.appearance_state(key),'model_updated':False,
            'cache_ready':cache_ready,'cache_error':cache_error}

    def appearance_state(self,key=None):
        active=getattr(self,'active_preset',None);key=active if key is None else key
        entry=self.presets.get(key);rendered=self.rendered_parameters if key==active else None
        return {'rendered_parameters':rendered,'is_preview':self.appearance_is_preview if key==active else False,
            'model_matches_file':bool(entry and rendered==entry[1]['parameters'])}

    @tracked
    def run(self,operation,payload):
        if self.status!='ready'and(operation not in('preset','import','create','delete_preset','appearance_save','appearance_preview','benchmark_upgrade')or self.renderer is None):
            raise ValueError('角色还在准备，请稍后再试')
        try:
            if operation=='render':return self.render(payload)
            if operation=='preset':result=self.load(payload['id'])
            elif operation=='import':result=self.import_dat(base64.b64decode(payload['data'],validate=True),payload.get('name',''))
            elif operation=='create':result=self.create_preset(payload)
            elif operation=='benchmark_upgrade':result=self.upgrade_benchmark_preset(payload)
            elif operation=='delete_preset':result=self.delete_preset(payload)
            elif operation=='appearance_preview':result=self.preview_appearance(payload)
            elif operation=='appearance_save':result=self.save_appearance(payload)
            elif operation=='outfit':result=self.apply_saved_outfit(payload)
            else:raise ValueError('未知操作')
            if result.get('model_loaded')is False or self.character is None:return result
            with self.lock:self.status='ready';self.error=None;self.message='可以开始试衣了'
            return result
        except Exception as error:self.write_error(error);raise

    def bootstrap(self):
        with closing(database(self.catalog_path))as conn:
            dyes=[dict(r)for r in conn.execute('SELECT stain_id,name,color,shade,sort_order,metallic FROM dyes ORDER BY shade,sort_order,stain_id')]
            counts={r['slot']:r['n']for r in conn.execute('SELECT slot,count(*) n FROM equipment GROUP BY slot')if r['slot']in SLOTS}
        with self.lock:
            return {'application':'ff14-wardrobe-demo','status':self.status,'message':self.message,'error':self.error,'token':self.token,
                'presets':[r[1]for r in self.presets.values()],'preset_id':getattr(self,'active_preset',None),
                'last':self.last,'slots':SLOTS,'groups':GROUPS,'counts':counts,'dyes':dyes,'example':EXAMPLE,
                'scope':'猫魅族/敖龙族女性、维埃拉族男女 · 全量装备目录 · 原生双染色','game_directory':str(self.game),
                'version':'0.1 Demo','saved':self.saved(),'preset_directory':str(self.preset_directory.resolve()),
                'appearance':self.appearance_state(),'can_select_preset':self.renderer is not None and bool(self.presets)}

    def saved(self):
        from storage.outfit_categories import recover_import
        recover_import(self.data)
        path=self.data/'outfits.json'
        return json.loads(path.read_bytes())if path.exists()else[]

    def saved_categories(self):
        from storage.outfit_categories import read_categories
        return read_categories(self.data)

    @serialized_outfit_write
    def save_category(self, name, identifier=None):
        from storage.outfit_categories import category_name, matching_category, write_categories
        name = category_name(name)
        categories = self.saved_categories()
        if identifier is not None and identifier not in categories:
            raise ValueError('此分类已不存在，请刷新列表')
        matching = matching_category(categories, name)
        if matching is not None and matching != identifier:
            raise ValueError('已有同名分类')
        identifier = identifier or secrets.token_hex(8)
        categories[identifier] = name
        write_categories(self.data, categories)
        return identifier

    @serialized_outfit_write
    def delete_category(self, identifier):
        from storage.outfit_categories import write_categories
        categories = self.saved_categories()
        if identifier not in categories:
            raise ValueError('此分类已不存在，请刷新列表')
        # References to deleted categories resolve to “未分类”. Preserve the
        # outfit records, and never reuse a deleted category's identifier.
        del categories[identifier]
        write_categories(self.data, categories)

    @serialized_outfit_write
    def move_saved_outfits(self, identifiers, category_id):
        rows = self.saved()
        records = {row['id']: row for row in rows}
        if not identifiers or any(identifier not in records for identifier in identifiers):
            raise ValueError('部分模版已不存在，请刷新列表')
        if category_id is not None and category_id not in self.saved_categories():
            raise ValueError('此分类已不存在，请刷新列表')
        for identifier in identifiers:
            if category_id is None:
                records[identifier].pop('category_id', None)
            else:
                records[identifier]['category_id'] = category_id
        self.write_saved(rows)

    @serialized_outfit_write
    def save(self,payload):
        from character.facewear import template_state
        name=payload.get('name','').strip()[:32]
        if not name:raise ValueError('请为模版起个名字')
        state=parse_state(payload['state']);rows=self.saved()
        row={'id':secrets.token_hex(6),'name':name,'state':template_state(state),
            'time':time.strftime('%Y-%m-%d %H:%M')}
        category_id = payload.get('category_id')
        if category_id is not None:
            if category_id not in self.saved_categories():
                raise ValueError('此分类已不存在，请刷新列表')
            row['category_id'] = category_id
        rows=[row,*rows];self.write_saved(rows)
        return rows

    @serialized_outfit_write
    def write_saved(self,rows):
        _atomic_json(self.data/'outfits.json',rows,retry_replace=True)

    def saved_record(self,identifier):
        record=next((r for r in self.saved()if r['id']==identifier),None)
        if record is None:raise ValueError('这套模版已不存在，请刷新列表')
        return record

    def apply_saved_outfit(self,payload):
        record=self.saved_record(payload['id'])
        current=parse_state(payload.get('state',self.last['state']if self.last else self.initial_state))
        current['equipment']=parse_state(record['state'])['equipment']
        current.pop('body_mod',None)
        if record['state'].get('body_mod'):current['body_mod']=record['state']['body_mod']
        current.pop('facewear',None)
        if record['state'].get('facewear'):current['facewear']=record['state']['facewear']
        current.pop('weapons',None)
        if record['state'].get('weapons'):current['weapons']=record['state']['weapons']
        # Legacy preset_id/camera fields remain readable but have no effect
        # when a saved outfit is applied to the currently previewed character.
        return self.render(current)

    @serialized_outfit_write
    def replace_saved_outfit(self, identifier, name, state):
        from character.facewear import template_state
        rows = self.saved()
        record = next((row for row in rows if row['id'] == identifier), None)
        if record is None:
            raise ValueError('这套模版已不存在，请另存为新模版')
        record.update(name=name, state=template_state(parse_state(state)), time=time.strftime('%Y-%m-%d %H:%M'))
        self.write_saved(rows)

    @serialized_outfit_write
    def rename_saved_outfit(self,identifier,name):
        name=name.strip()[:32]
        if not name:raise ValueError('请为模版起个名字')
        rows=self.saved();record=next((r for r in rows if r['id']==identifier),None)
        if record is None:raise ValueError('这套模版已不存在，请刷新列表')
        record['name']=name;self.write_saved(rows)

    @serialized_outfit_write
    def delete_saved_outfit(self,identifier):
        rows=self.saved();remaining=[r for r in rows if r['id']!=identifier]
        if len(rows)==len(remaining):raise ValueError('这套模版已不存在，请刷新列表')
        self.write_saved(remaining)

    def export_template_code(self,identifier):
        from storage.template_code import encode
        record=self.saved_record(identifier)
        from r5_gear import check_share
        check_share(record['state'])
        return encode(record['name'],parse_state(record['state'])['equipment'],facewear=record['state'].get('facewear'),weapons=record['state'].get('weapons'))

    def inspect_template_code(self,code):
        from storage.template_code import decode
        record=decode(code);self.validate_template_records([record]);return record

    def validate_template_records(self,records):
        with closing(database(self.catalog_path))as conn:
            stains={r[0]for r in conn.execute('SELECT stain_id FROM dyes')};items={}
            for record in records:
                from character.facewear import selection as facewear_selection
                facewear_selection(record['state'].get('facewear'))
                from weapons.weapons import validate_rows
                validate_rows(conn,record['state'].get('weapons'),stains)
                for slot,choice in record['state']['equipment'].items():
                    identifier=choice['item_id']
                    if identifier is None:continue
                    if identifier not in items:items[identifier]=conn.execute('SELECT slot,dye_count FROM equipment WHERE item_id=?',(identifier,)).fetchone()
                    item=items[identifier]
                    if item is None:raise ValueError('当前国服目录没有装备 #'+str(identifier))
                    if item['slot']!=('FingerL'if slot=='FingerR'else slot):raise ValueError('装备 #'+str(identifier)+' 的部位与模版码不符')
                    for channel,key in enumerate(('first','second'),1):
                        if choice[key]not in stains:raise ValueError('当前国服目录没有染剂 #'+str(choice[key]))
                        if choice[key]and channel>item['dye_count']:raise ValueError('模版码对不可染色的区域设置了染剂')

    def export_template_batch(self,identifiers):
        from storage.template_code import encode_batch
        if not isinstance(identifiers,list)or not identifiers or any(not isinstance(i,str)for i in identifiers)or len(set(identifiers))!=len(identifiers):
            raise ValueError('请选择需要导出的模版')
        records={r['id']:r for r in self.saved()}
        if any(i not in records for i in identifiers):raise ValueError('部分模版已不存在，请刷新列表')
        categories = self.saved_categories()
        from r5_gear import check_share
        for i in identifiers:check_share(records[i]['state'])
        return encode_batch([dict(records[i], category=categories.get(records[i].get('category_id')))
                             for i in identifiers])

    def inspect_template_batch(self,raw):
        from storage.template_code import decode_batch
        records=decode_batch(raw);self.validate_template_records(records);return records

    def import_template_batch(self,raw,indices):
        return self.import_template_records(self.inspect_template_batch(raw), indices)

    @serialized_outfit_write
    def import_template_records(self, records, indices):
        """Commit the batch already checked by inspect_template_batch."""
        if not isinstance(indices,list)or not indices or any(type(i)is not int or not 0<=i<len(records)for i in indices)or len(set(indices))!=len(indices):
            raise ValueError('请选择需要导入的模版')
        old=self.saved();used={r['id']for r in old};added=[];stamp=time.strftime('%Y-%m-%d %H:%M')
        from storage.outfit_categories import category_key, commit_import
        categories = self.saved_categories()
        by_name = {category_key(name): identifier for identifier, name in categories.items()}
        new_categories = {}
        for i in indices:
            identifier=secrets.token_hex(6)
            while identifier in used:identifier=secrets.token_hex(6)
            used.add(identifier);record=records[i]
            row = {'id': identifier, 'name': record['name'], 'state': record['state'], 'time': stamp}
            if name := record.get('category'):
                key = category_key(name)
                if key not in by_name:
                    by_name[key] = secrets.token_hex(8)
                    new_categories[by_name[key]] = name
                row['category_id'] = by_name[key]
            added.append(row)
        if new_categories:
            commit_import(self.data, categories, new_categories, added, lambda: self.write_saved([*added,*old]))
        else:
            self.write_saved([*added,*old])
        return added

    def import_template_code(self,code,name=None):
        record=self.inspect_template_code(code)
        if name is not None:
            from storage.template_code import _name
            record['name']=_name(name)
        return self.save(record)[0]

    def release_memory(self):
        """Called only on the GPU owner, retaining a freshly drawn current scene."""
        if not self.last or self.renderer is None:raise RuntimeError('请等待角色加载完成')
        from resources.resource_residency import release_inactive_cpu
        from copy import deepcopy
        owner=self.renderer.memory_residency;before=len(self.renderer.resources)
        strict=owner.strict;previous=owner.active_scene;owner.active_scene=None;owner.strict=True
        self.renderer.invalidate_character_layers()
        self.renderer.validated_joint_palettes=None
        try:self.render(deepcopy(self.last['state']),effect_frame=self.effect_frame)
        except Exception:
            owner.active_scene=previous;raise
        finally:owner.strict=strict
        scene=owner.active_scene;release_inactive_cpu(self,scene,force=True)
        if getattr(self, '_fashion_player', None) is not None:
            worn = self.last['state'].get('ornament')
            for identifier in list(self._fashion_player.models):
                if identifier != worn:self._fashion_player.models.pop(identifier)
        if getattr(self,'emotes',None)is not None:self.emotes.trim(self.last['state'].get('emote',{}).get('id'))
        self.action_effect_sources=None
        for key,entry in list(self.characters.entries.items()):
            if entry['character']is not self.character:
                self.characters.entries.pop(key);entry['character'].close()
        import gc
        gc.collect()
        return {'released_resources':max(0,before-len(self.renderer.resources))}

    def close_gpu(self):
        if getattr(self, 'palette_pool', None) is not None:
            self.palette_pool.shutdown(wait=True, cancel_futures=True)
            self.palette_pool = None
        self._mount_preview = None
        self._mount_catalogue = None
        self._monster_preview = None
        self._monster_catalogue = None
        self._pet_preview = None
        self._pet_catalogue = None
        self.external_rig = None
        self.external_pose = None
        self.action_assets=None
        self._network_input_scene=None
        self.emotes=None
        self._portrait_pose=None
        self._fashion_player=None
        memory=bool(getattr(getattr(self,'pack',None),'memory_only',False))
        if self.characters:self.characters.close()
        elif self.character:self.character.close()
        if self.renderer:self.renderer.close()
        if memory:
            if getattr(self.renderer,'memory_residency',None):self.renderer.memory_residency.detach()
            self.pack.release_idle()
            from resources.memory_resources import release_pending
            release_pending(self.game)
            self.scene_cache.clear();self.character=None;self.characters=None;self.renderer=None
            self.pack=None;self.store=None;self.item_icons=None;self.appearance_options=None;self.accessories=None;self.hair=None

    def cancel_loading(self):
        """Called by UI; no GPU/resource destruction on this thread."""
        self.load_cancel.set();self.transfer_progress.abort()

