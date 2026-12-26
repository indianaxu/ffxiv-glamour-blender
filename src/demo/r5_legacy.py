"""Bounded conversion for pre-7.0 legacy character colorsets.
Use the matching game material as template, never substitute another shader.
"""
import struct,hashlib
from pathlib import Path
import numpy as np
from PIL import Image
from audit_cn_resources import material_info
from cn_dye import dataset_location
from texture_probe import Texture,FORMATS

def mod_color_header(raw):
    """Recover a missing dimensions nibble pair on a complete, undyed DT table."""
    if (len(raw)<16 or raw[14:16]!=b'\x01\x04' or
            struct.unpack_from('<H',raw,6)[0]!=2176):
        return raw
    start,size=dataset_location(raw)
    if (start+size>len(raw) or raw[start-4:start]!=b'\x0c\x00\x00\x00' or
            any(raw[start+2048:start+size])):
        return raw
    info=material_info(raw)
    if info['shader']!='characterlegacy.shpk' or info['color_table_dimensions']!='00':
        return raw
    # A legacy table itself is 512 bytes. Require populated modern rows
    # beyond it and a full, empty 128-byte dye section, never pad short data.
    rows=np.frombuffer(raw,dtype='<f2',offset=start,count=1024).reshape(32,32)
    if not np.isfinite(rows).all() or not np.any(rows[16:]):return raw
    out=bytearray(raw)
    struct.pack_into('<I',out,start-4,0x53c)
    return bytes(out)

def mod_tex(data,*,legacy=False):
    """Validate first. Repair only recognizable, complete 2D mip layouts in memory."""
    try:
        Texture.read(memoryview(data))
        return data
    except ValueError:
        if legacy:
            return fix_tex(data)
        if len(data)<80:raise
        flags,fmt,w,h,depth,mip_flags,array=struct.unpack_from('<II3H2B',data)
        count=mip_flags&127
        if (fmt not in (0x1450,0x3420,0x6230,0x6432) or flags&0x13c00000!=0x800000 or
            depth!=1 or array or not 1<=w<=8192 or not 1<=h<=8192 or
            not 2<=count<=min(13,max(w,h).bit_length())):raise
        stored=struct.unpack_from(f'<{count}I',data,28)
        packed=[];bgra=[];blocks=[];end=uncompressed=cursor=80
        block=FORMATS[fmt][2]
        for i in range(count):
            x,y=max(1,w>>i),max(1,h>>i)
            packed.append(end);bgra.append(uncompressed);blocks.append(cursor)
            size=x*y*block if fmt==0x1450 else ((x+3)//4)*((y+3)//4)*block
            end+=size
            uncompressed+=x*y*4
            cursor+=(size+15999)//16000
        if fmt in (0x1450,0x6230) and count>=3 and stored==tuple(blocks):
            # Some unpacked 2D TEX files advance the offset by a count of
            # 16000-byte chunks. Require the exact signature at every mip,
            # complete pixel data and only bounded, zero-filled padding.
            if len(data)-end not in (0,80,160,240,320) or any(data[end:]):raise
        elif fmt==0x1450:raise
        elif fmt==0x3420:
            # BC1 stores the 2x2 mip in one 8-byte block, not 16 bytes.
            if not (len(data)==end and w==h and w>>(count-2)==2 and
                    stored[:-1]==tuple(packed[:-1]) and stored[-1]==packed[-1]+8):raise
        else:
            # Some encoders keep BGRA offsets after compression. The only
            # observed trailing alignment is up to four zero TEX headers.
            if (stored!=tuple(bgra) or len(data)-end not in (0,80,160,240,320)
                or any(data[end:])):raise
        header=bytearray(data[:80])
        struct.pack_into(f'<{count}I',header,28,*packed)
        # Some padded BC7 chains end with a single all-zero reserved-mode
        # sentinel. Stop at the preceding valid level, avoiding a black last LOD.
        if (fmt==0x6432 and len(data)>end and end-packed[-1]==16
            and not any(data[packed[-1]:end]) and data[packed[-2]]):
            header[14]=(mip_flags&128)|(count-1)
            struct.pack_into('<I',header,28+4*(count-1),0)
        repaired=b''.join((header,memoryview(data)[80:]))
        Texture.read(memoryview(repaired))
        return repaired

def fix_tex(data):
    try:Texture.read(data);return data
    except (ValueError,NotImplementedError):
        if len(data)<80 or data[14]<2:raise
        # TTMP1 sometimes omits the sub-4px BC tail mips.
        raw=bytearray(data)
        for n in range(min(13,(raw[14]&127)-1),max(0,(raw[14]&127)-4),-1):
            raw[14]=n
            try:Texture.read(raw);return bytes(raw)
            except ValueError:continue
        raise

def make_id(t):
    tex=Texture.read(fix_tex(t))
    if tex.format in (0x3431,0x3430):
        pix=Image.frombytes('RGBA',(tex.width,tex.height),tex.mip_data[0],'bcn',3 if tex.format==0x3431 else 2)
        alpha=np.asarray(pix.getchannel('A'))
    elif tex.format==0x1450:alpha=np.frombuffer(tex.mip_data[0],dtype='u1').reshape(tex.height,tex.width,4)[:,:,3]
    else:raise ValueError('旧版衣服缺少可用的颜色行索引')
    image=np.zeros((tex.height,tex.width,4),dtype='u1')
    image[:,:,2]=np.rint(alpha.astype('f')/17).astype('u1')*17
    image[:,:,3]=255
    header=bytearray(80);struct.pack_into('<II3H2B',header,0,0x800000,0x1450,tex.width,tex.height,1,1,0)
    struct.pack_into('<I',header,28,80)
    return bytes(header)+image.tobytes()

def upgrade(pack,path,data):
    start,n=dataset_location(data)
    if n not in (512,544):return data
    old=material_info(data)
    if old['shader']!='character.shpk':return data
    try:template=bytearray(pack.original.read(path))
    except FileNotFoundError:raise ValueError('此旧版材质缺少对应的 7.0 版模板。请先在 TexTools 中更新 MOD。') from None
    modern=material_info(bytes(template))
    if modern['shader']!='characterlegacy.shpk' or modern['dataset_bytes']!=2176:
        raise ValueError('当前原版使用其他着色器，请先将旧 MOD 转换为新版。')
    begin,_=dataset_location(template)
    A=np.frombuffer(data,dtype='<u2',count=256,offset=start).reshape(16,16)
    B=np.frombuffer(template,dtype='<u2',count=1024,offset=begin).reshape(32,32)
    D=np.frombuffer(template,dtype='<u4',count=32,offset=begin+2048);D[:]=0
    for i in range(16):
        rows=slice(2*i,2*i+2);B[rows,:11]=A[i,:11];B[rows,26]=A[i,11];B[rows,28:32]=A[i,12:]
        if n==544:
            dye=struct.unpack_from('<H',data,start+512+2*i)[0]
            D[rows]=((dye>>5)<<16)|(dye&31)
    ori={s['id']:old['textures'][s['texture_index']]for s in old['samplers']}
    if 207536625 not in ori:raise ValueError('旧衣服缺少法线贴图')
    for slot in modern['samplers']:
        key=slot['id'];target=modern['textures'][slot['texture_index']]
        if key==1449103320:
            payload=make_id(pack.read(ori[207536625]))
            uri='@r5-mem/'+hashlib.sha256(payload).hexdigest()
            pack.dynamic[uri]=payload;pack.remap[pack.active,target]=uri
        elif key in ori:pack.remap[pack.active,target]=ori[key]
    return bytes(template)
