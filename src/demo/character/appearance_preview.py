"""Exact material-only preview updates; geometric changes use normal preparation."""
import copy,json,sqlite3
from pathlib import Path
from preset_character import import_preset
from preset_customization import parameters,sha
from probe_appearance_presets import BENCHMARK_FACE_FIELDS,BENCHMARK_PAINT_EXTRA

COLORS={'skin_color','hair_color','highlight_color','highlight_flags','right_eye_color',
        'left_eye_color','facial_feature_color','face_paint_color','face_paint',*BENCHMARK_FACE_FIELDS,*BENCHMARK_PAINT_EXTRA}

def resolve_changed_hair(character, scene, pose_path):
    # An incremental scene starts as a shallow copy. The new source can
    # legitimately have no gated physics groups of its own.
    vars(scene).pop('hair_group_pose_data', None)
    return character.hair_scenes.resolve(scene, pose_path)

def clone_outfit(character,scene,*,geometry_changed=False):
    outfit=copy.copy(character.outfit);outfit.base=scene;outfit.pack=scene.pack
    # A MOD outfit owns a particular scene, rig and database connection.
    # Detach the shallow copy without evicting the previous character's entries.
    vars(outfit).pop('r5cache', None)
    outfit.database=sqlite3.connect(outfit.catalog_path.as_uri()+'?mode=ro',uri=True)
    outfit.database.row_factory=sqlite3.Row
    if geometry_changed:
        from collections import OrderedDict
        from static_hair_scene import HairGroupPose
        data = getattr(scene, 'hair_group_pose_data', None)
        outfit.hair_pose = HairGroupPose(data) if data is not None else None
        outfit.prepared={};outfit.head_parts=None;outfit.attachments=OrderedDict()
    return outfit

def material_only(old,new):
    changed={k for k in old.keys()|new.keys() if new.get(k)!=old.get(k)}
    allowed=set(COLORS)
    if old['race']!=7:allowed.add('lip_color_or_fur_pattern')
    if old['race']in(1,5):allowed.add('ear_muscle_tail_size')
    if (old['mouth']&127)==(new['mouth']&127):allowed.add('mouth')
    return changed<=allowed

def rebind_material_scene(scene, base):
    result = copy.copy(scene)
    result.pose = {**scene.pose, 'preset': base.pose['preset'],
                   'customization': base.pose['customization']}
    result.appearance = {**scene.appearance, **base.appearance}
    result.identity = {**scene.identity, 'preset_sha256': base.identity['preset_sha256'],
                       'material_only_preview_sha256': base.identity['material_only_preview_sha256']}
    result.packages = dict(scene.packages)
    if getattr(scene, 'effect_samples', None):
        # A new residency transaction owns its effect renderer and histories.
        result.effect_frame = None
        result.simple_histories = {}
    return result

def material_preview(character,path):
    original=character.base;new=import_preset(path);p=new['parameters']
    if not material_only(original.pose['preset']['parameters'],p):return None
    profile=json.loads((Path(__file__).resolve().parents[2]/'docs/cn-customization-profile.json').read_bytes())
    cmp=original.pack.read(profile['cmp_path'])
    if sha(cmp)!=profile['cmp_sha256']:raise ValueError('Appearance palette source changed')
    result=copy.copy(original);result.pose={**original.pose,'customization':dict(original.pose['customization'])};result.pose['preset']=new
    custom=parameters(cmp,p,pack=original.pack)
    for name,value in custom.items():result.pose['customization'][name]=value
    result.appearance={name:bytes.fromhex(custom[field]['data_hex'])for name,field in
        (('g_CustomizeParameter','customize_buffer'),('g_DecalColor','decal_color_buffer'))}
    result.identity={**original.identity,'preset_sha256':new['source_sha256'],
        'material_only_preview_sha256':sha(json.dumps(p,sort_keys=True).encode())}
    # Neither existing scenes nor the saved preset are mutated. A fresh
    # outfit owner binds updated constants to all equipment and accessories.
    from preset_static_character import PresetStaticCharacter
    candidate=PresetStaticCharacter.__new__(PresetStaticCharacter)
    candidate.pose_path=character.pose_path;candidate.hair_scenes=character.hair_scenes
    candidate.base=result;candidate.closed=False
    candidate.outfit=clone_outfit(character,result)
    preparation=character.preparation_identity
    candidate.preparation_identity={'material_only':True,'source':preparation.get('source',preparation)}
    if hasattr(character,'resource_hashes'):candidate.resource_hashes=dict(character.resource_hashes)
    if hasattr(character,'live_context'):candidate.live_context=character.live_context
    return candidate
