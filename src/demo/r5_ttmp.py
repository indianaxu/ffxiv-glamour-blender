"""Narrow compatibility rules for TexTools files. No changes to the installed game reader."""
from contextlib import contextmanager
import tempfile
import hashlib
import io
import struct
import zlib

def packed_rgba(decoder,buf,raw,head,total,count):
    """Old TexTools writes an 8-byte final size for one 4-byte BGRA pixel.

    Recognize the writer by the image, all mip offsets and the actual last
    deflate stream. Only repair the private copy, then run the normal decoder.
    """
    if not (2<=count<=13 and 24+20*count<=head and head+80<=len(raw)):return
    flags,fmt,w,h,depth,levels,array=struct.unpack_from('<IIHHHBB',raw,head)
    if (flags!=0x800000 or fmt!=0x1450 or depth!=1 or levels!=count or array or
        not w or not h or w&(w-1) or h&(h-1) or max(w,h).bit_length()!=count):return
    lods=list(struct.iter_unpack('<5I',raw[24:24+20*count]))
    pos,packed,decl,_,last=lods[-1]
    if last!=1 or decl!=16 or pos+head+16>len(raw):return
    prefix,unused,compressed,size=struct.unpack_from('<4I',raw,head+pos)
    if size!=8 or compressed==32000:return
    def check(valid):
        if not valid:raise ValueError('旧版 TTMP 贴图的尺寸、分块或末级像素不完整。')
    check(prefix==16 and not unused and 0<compressed<=packed-16 and head+pos+packed<=len(raw))
    stream=zlib.decompressobj(-15)
    pixel=stream.decompress(raw[head+pos+16:head+pos+16+compressed],9)
    check(stream.eof and not stream.unconsumed_tail and not stream.unused_data)
    if len(pixel)==size:return  # Genuine padded block: leave it to the original reader.
    check(len(pixel)==4)
    # A rectangular image can also have a single 8-byte penultimate level
    # labelled as a 16-byte minimum. Mip offsets must agree with actual sizes.
    end=cursor=80;index=0
    for level,(offset,span,declared,first,blocks) in enumerate(lods):
        length=max(1,w>>level)*max(1,h>>level)*4
        check(struct.unpack_from('<I',raw,head+28+4*level)[0]==end)
        check(offset==cursor and span>0 and head+offset+span<=len(raw) and declared in (length,max(16,length)))
        check(first==index and 0<blocks<=65536-index and 24+20*count+2*(index+blocks)<=head)
        actual=0
        for j in range(index,index+blocks):
            block=struct.unpack_from('<H',raw,24+20*count+2*j)[0]
            check(16<=block and cursor+block<=offset+span)
            header,_,stored,unpacked=struct.unpack_from('<4I',raw,head+cursor)
            check(header==16 and 0<unpacked<=1048576 and 0<(unpacked if stored==32000 else stored)<=block-16)
            actual+=unpacked;cursor+=block
        check(cursor==offset+span and actual==(8 if level==count-1 else length))
        if declared!=length:
            buf.seek(24+20*level+8);buf.write(struct.pack('<I',length))
        end+=length;index+=blocks
    check(total==end or (w!=h and total==end-76))
    buf.seek(head+pos+12);buf.write(struct.pack('<I',4))
    result=decoder._texture(buf,0,head,end,count)
    check(len(result)==end and result[-4:]==pixel)
    return result

def stale_lod_count(header,first,counts,n):
    """Some version 5 files declare 3 LODs but populate only LOD 0."""
    if header[204]!=3 or header[20:24]!=bytes((5,0,0,1)):return False
    if not all(counts[i] for i in (0,1,2,8)):return False
    for i in (3,4,6,7,9,10):
        if counts[i] or first[i]!=n+int(i in (4,7,10)):return False
        if any(struct.unpack_from('<I',header,base+i*4)[0] for base in (24,68)):return False
    return True

def unpack_texture(data):
    from r5_store import LIMIT,sqread
    if len(data)<24 or len(data)>LIMIT or struct.unpack_from('<I',data,4)[0]!=4:
        raise ValueError('库内 TTMP 贴图块无效，请重新导入。')
    return sqread(io.BytesIO(data),0,len(data))

def _forward_offsets(manifest):
    def rows():
        yield from manifest.get('SimpleModsList') or ()
        for page in manifest.get('ModPackPages') or ():
            for group in page.get('ModGroups') or ():
                for opt in group.get('OptionList') or ():
                    yield from opt.get('ModsJsons') or ()
    cursor=0
    for row in rows():
        if not row.get('FullPath'):continue
        off,size=int(row['ModOffset']),int(row['ModSize'])
        if off<cursor or size<0:return False
        cursor=off+size
    return True

class _StreamingBlocks:
    """Read gaps too. Calling ZipExtFile.seek could suppress the CRC check."""
    def __init__(self,stream,length):
        self.stream=stream;self.length=length;self.position=0
    def seek(self,offset):
        if not self.position<=offset<=self.length:raise ValueError('TTMP 数据块位置无效。')
        while self.position<offset:
            self.read(min(1024*1024,offset-self.position))
        return offset
    def read(self,count):
        if not 0<=count<=self.length-self.position:raise ValueError('TTMP 数据块超出文件末尾。')
        data=self.stream.read(count)
        if len(data)!=count:raise ValueError('TTMP 数据不完整。')
        self.position+=count
        return data

@contextmanager
def block_source(mpd,manifest,getbytes,archive):
    """Use one checked forward pass for large ordered archives, spool other formats."""
    from r5_store import LIMIT,home
    if archive is not None:
        z,refs=archive
        info=refs[mpd]
        if info.file_size>LIMIT and _forward_offsets(manifest):
            with z.open(info) as stream:
                source=_StreamingBlocks(stream,info.file_size)
                yield source,True
                source.seek(info.file_size)
                if stream.read(1):raise ValueError('TTMP 数据尺寸不一致。')
            return
    with tempfile.TemporaryFile(dir=home()) as source:
        getbytes(mpd,source)
        yield source,source.seek(0,2)>LIMIT

def packed_key(source,off,size,put,known):
    """Keep large TTMP textures as checked, content-addressed SqPack blocks."""
    from r5_store import LIMIT
    if off<0 or not 24<=size<=LIMIT:raise ValueError('TTMP 贴图数据块大小无效。')
    source.seek(off)
    data=source.read(size)
    if len(data)!=size:raise ValueError('TTMP 贴图数据不完整。')
    digest=('block',hashlib.sha256(data).digest())
    if digest not in known:
        plain=unpack_texture(data)
        decoded=('tex',hashlib.sha256(plain).digest())
        del plain
        if decoded not in known:known[decoded]=put(data,'.sqtex')
        known[digest]=known[decoded]
    return known[digest]
