"""Bind MOD joints through the selected SKLB's authored parents, per outfit."""
from havok_probe import read_skeleton
import math
import struct


def resolve_base(outfit,item):
    """Use only the actual MOD base path. Leave normal equipment to its EST."""
    slot=item['slot']
    if slot not in ('Body','Legs','Gloves','Feet','Head'):return None
    routes={**outfit.pack.resources.get('skin',{}),**outfit.pack.resources.get(slot,{})}
    if not routes:return None
    missing={n for mesh in outfit.model(item) for n in mesh.bone_names}-outfit.names.keys()
    if not missing:return None
    for race in dict.fromkeys((outfit.race,item['model_race'])):
        path=f'chara/human/c{race:04}/skeleton/base/b0001/skl_c{race:04}b0001.sklb'
        if path not in routes or routes[path].startswith('>'):continue
        raw=outfit.pack.read(path)
        if len(raw)>4*1024*1024:raise ValueError('体型包的骨架文件过大。')
        try:
            bones=read_skeleton(raw)['bones']
            if not 0<len(bones)<=4096:raise ValueError('骨骼数量超出支持范围')
            index={b['name']:i for i,b in enumerate(bones)}
            if not missing.issubset(index):continue
            selected=set()
            for name in sorted(missing):
                i=index[name]
                while i>=0 and i not in selected:
                    b=bones[i]
                    selected.add(i)
                    if b['name'] in outfit.names:break
                    if not isinstance(b['name'],str) or not 1<=len(b['name'])<=180 or '\0' in b['name']:
                        raise ValueError('骨骼名称无效')
                    if not 0.98<math.hypot(*b['rotation'])<1.02 or any(not 1e-6<abs(v)<100 for v in b['scale']):
                        raise ValueError('骨骼参考姿势无效')
                    i=b['parent']
                if i<0:raise ValueError('找不到原生父骨骼 '+name)
            # Anchor only at a known character joint. Preserve all original
            # bones, their transforms, and the complete missing parent chain.
            remap={k:i for i,k in enumerate(sorted(selected))}
            subset=[dict(bones[k],parent=-1 if bones[k]['name'] in outfit.names else remap[bones[k]['parent']]) for k in remap]
        except (ValueError,IndexError,KeyError,TypeError,AttributeError,OverflowError,RecursionError,struct.error,NotImplementedError) as exc:
            raise ValueError('所选体型的骨架读取失败。可尝试不带 Yiggle 的普通模型。'+str(exc)[:140]) from exc
        return path,{'bones':subset}
    if any(n.startswith(('iv_','ya_')) for n in missing):
        raise ValueError('模型需要附加骨骼。请在体型选项「Yet Another Skeleton」选择「Animation/General Usage」或「Posing」，也可以改用不带 Yiggle 的普通模型。')
    return None
