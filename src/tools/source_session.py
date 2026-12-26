"""Bounded immutable source bytes shared within one read-only application session."""
from collections import OrderedDict
import hashlib
from pathlib import Path
import threading
from ff14_readonly import SqPack

_hashes=OrderedDict();_hash_bytes=0;_lock=threading.RLock()

def sha256(raw):
    global _hash_bytes
    if type(raw)is not bytes or len(raw)<65536:return hashlib.sha256(raw).hexdigest()
    with _lock:
        key=id(raw);record=_hashes.get(key)
        if record is not None and record[0]is raw:
            _hashes.move_to_end(key);return record[1]
        result=hashlib.sha256(raw).hexdigest()
        if len(raw)<=256*1024**2:
            _hashes[key]=(raw,result);_hash_bytes+=len(raw)
            while _hash_bytes>256*1024**2:
                _,(old,_)=_hashes.popitem(last=False);_hash_bytes-=len(old)
        return result

def stamp(path):
    value=Path(path).stat();return(value.st_size,value.st_mtime_ns,value.st_ctime_ns)

class SourceSession(SqPack):
    def __init__(self,game_root,*,parent=None,byte_limit=192*1024**2,preview_assets=None,benchmark_appearance=None,
                 benchmark_equipment=None):
        super().__init__(game_root)
        self.benchmark_appearance=parent.benchmark_appearance if parent is not None else benchmark_appearance
        self.benchmark_equipment=parent.benchmark_equipment if parent is not None else benchmark_equipment
        self.byte_limit=parent.byte_limit if parent is not None else byte_limit
        if parent is not None:
            if parent.game_root!=self.game_root:raise ValueError('Source session installation differs')
            self.indexes=parent.indexes;self.synonyms=parent.synonyms;self.packed_offsets=parent.packed_offsets;self.shared=parent.shared
            self.sheet_languages=parent.sheet_languages
        else:self.shared={'bytes':OrderedDict(),'size':0,'files':OrderedDict(),'packages':OrderedDict(),'tables':OrderedDict(),'lock':threading.RLock(),'limit':min(byte_limit,32*1024**2)if self.memory_only else byte_limit,'preview_assets':preview_assets}

    def fork(self):return SourceSession(self.game_root,parent=self)

    @property
    def preview_assets(self):
        return self.shared['preview_assets']

    @property
    def preview_asset_identity(self):
        assets = self.preview_assets
        return assets.identity if assets is not None else None

    @property
    def preview_resource_identity(self):
        return getattr(self.preview_assets, 'resource_identity', None) or self.preview_asset_identity

    def replace_preview_colors(self, assets):
        identity = getattr(assets, 'resource_identity', None)
        if identity is None or identity != getattr(self.preview_assets, 'resource_identity', None):
            raise ValueError('预览资源路由已改变，无法只更新角色颜色')
        self.shared['preview_assets'] = assets

    def replace_preview_textures(self, assets):
        identity = getattr(assets, 'geometry_identity', None)
        if identity is None or identity != getattr(self.preview_assets, 'geometry_identity', None):
            raise ValueError('预览几何资源已改变，无法只更新贴图')
        with self.shared['lock']:
            self.shared['preview_assets'] = assets
            self.shared.pop('texture_keys', None)

    def has_component_resource(self, path):
        return self.preview_assets is not None and self.preview_assets.contains(path.lower().replace('\\', '/'))

    def has_benchmark_equipment_resource(self,path):
        from resources.benchmark_equipment import equipment_source_path
        return equipment_source_path(self.benchmark_equipment,path) is not None

    def locate(self, path):
        normalized=path.lower().replace('\\','/')
        if self.has_component_resource(normalized):
            return Path(self.preview_assets.source_for(normalized)), 0
        if self.benchmark_appearance is not None and self.benchmark_appearance.contains(normalized):
            return self.benchmark_appearance.source, 0
        if self.has_benchmark_equipment_resource(normalized):
            return self.benchmark_equipment.path, 0
        return super().locate(path)

    def texture_key(self,path):
        normalized=path.lower().replace('\\','/')
        # Forks share resource origins. A texture refresh clears this memo.
        with self.shared['lock']:
            keys=self.shared.setdefault('texture_keys',OrderedDict())
            if normalized not in keys:
                keys[normalized]=_texture_origin_key(self,normalized)
                if len(keys)>2048:keys.popitem(last=False)
            keys.move_to_end(normalized)
            return keys[normalized]

    def read(self,path):
        from resources.network_cancellation import check
        check()
        if self.has_component_resource(path):
            normalized = path.lower().replace('\\', '/')
            raw, expected = self.preview_assets.resource(normalized)
            if not isinstance(raw, bytes) or sha256(raw) != expected:
                raise ValueError(f'预览资源校验失败：{path}')
            source = Path(self.preview_assets.source_for(normalized))
            self.read_log[path] = {'bytes': len(raw), 'sha256': expected, 'dat': source.name, 'offset': 0}
            return raw
        benchmark=self.benchmark_appearance
        if benchmark is not None:
            normalized=path.lower().replace('\\','/')
            raw=benchmark.resource(normalized)
            if raw is not None:
                self.read_log[path]={'bytes':len(raw),'sha256':benchmark.resource_hash(normalized),
                                     'dat':benchmark.source.name,'offset':0}
                return raw
        equipment=self.benchmark_equipment
        if equipment is not None:
            from resources.benchmark_equipment import equipment_source_path
            key=equipment_source_path(equipment,path.lower().replace('\\','/'))
            if key is not None:
                raw=equipment.read(key)
                self.read_log[path]={'bytes':len(raw),'sha256':equipment.files[key][0],
                                     'dat':equipment.path.name,'offset':0}
                return raw
        if not self.memory_only:
            from storage.cache_budget import cache_budget
            with self.shared['lock']:
                self.shared['limit']=min(self.byte_limit,cache_budget()['raw'])
                while self.shared['size']>self.shared['limit']:
                    _,entry=self.shared['bytes'].popitem(last=False);self.shared['size']-=len(entry[1])
        normalized=path.lower().replace('\\','/');dat,offset=self.locate(normalized);signature=(str(dat),offset,self.source_stamp(dat))
        cache=self.shared['bytes']
        with self.shared['lock']:
            old=cache.get(normalized)
            if old is not None and old[0]==signature:
                cache.move_to_end(normalized);self.read_log[path]=dict(old[2]);return old[1]
        raw=super().read(path);journal=dict(self.read_log[path])
        with self.shared['lock']:
            old=cache.pop(normalized,None)
            if old is not None:self.shared['size']-=len(old[1])
            if len(raw)<=self.shared['limit']:
                cache[normalized]=(signature,raw,journal);self.shared['size']+=len(raw)
                while self.shared['size']>self.shared['limit']:
                    _,entry=cache.popitem(last=False);self.shared['size']-=len(entry[1])
        return raw

    def source_file(self,path):
        path=Path(path).resolve(strict=not self.memory_only)
        if not path.is_relative_to(self.game_root):raise ValueError('Session source file outside installation')
        key=str(path);signature=self.source_stamp(path);cache=self.shared['files'];old=cache.get(key)
        if old is None or old[0]!=signature:
            old=(signature,self.read_source_file(path));cache[key]=old
        cache.move_to_end(key)
        while len(cache)>2:cache.popitem(last=False)
        return old[1]

    def release_cached_bytes(self):
        """Release owned byte caches while allowing other source readers to continue."""
        with self.shared['lock']:
            self.shared['bytes'].clear()
            self.shared['size'] = 0
        global _hash_bytes
        with _lock:
            _hashes.clear()
            _hash_bytes = 0

    def release_idle(self,*,force=False):
        if not self.memory_only and not force:return
        self.release_cached_bytes()
        self.shared['packages'].clear();self.shared['files'].clear()
        if force:
            self.shared.pop('texture_keys',None)
            self.shared['tables'].clear()
        if self.memory_only:self.network.release_idle()

    def shader_package(self,path,expected=None):
        from shader_feasibility import inspect_shpk
        dat,offset=self.locate(path);signature=(str(dat),offset,self.source_stamp(dat));cache=self.shared['packages'];old=cache.get(path)
        if old is None or old[0]!=signature:
            raw=self.read(path);digest=sha256(raw);package=inspect_shpk(raw,True)[1]['_package'];package['_source_session_sha256']=digest
            old=(signature,digest,package,dict(self.read_log[path]));cache[path]=old
        if expected is not None and old[1]!=expected:raise ValueError('Shader package source changed')
        self.read_log[path]=dict(old[3]);cache.move_to_end(path)
        while len(cache)>8:cache.popitem(last=False)
        return old[2]

def source_texture_key(pack,path):
    if path.startswith(('@r5/','@r5-mem/')) and getattr(pack,'r5_local',False):
        # Both URI forms include their own SHA-256 digest.
        return ('source',path,('local',path))
    if isinstance(pack,SourceSession):return pack.texture_key(path)
    normalized=path.lower().replace('\\','/')
    return _texture_origin_key(pack,normalized)


def _texture_origin_key(pack,normalized):
    if isinstance(pack, SourceSession) and pack.has_component_resource(normalized):
        revision_for = getattr(pack.preview_assets, 'texture_revision', None)
        if revision_for is not None:
            if not callable(revision_for):
                raise ValueError('texture_revision 必须是可调用的方法')
            try:
                revision = revision_for(normalized)
            except (Exception, SystemExit) as error:
                raise ValueError(f'组件贴图版本读取失败：{normalized}：{error}') from error
            if revision is not None:
                if not isinstance(revision, str) or not revision or len(revision) > 1024:
                    raise ValueError(f'组件贴图版本须为非空字符串：{normalized}')
                geometry = getattr(pack.preview_assets, 'geometry_identity', None)
                return ('source', normalized, ('preview-revision', geometry or pack.preview_resource_identity, revision))
        return ('source', normalized, ('preview', pack.preview_resource_identity))
    benchmark=getattr(pack,'benchmark_appearance',None)
    if benchmark is not None and benchmark.resource(normalized) is not None:
        return ('source',normalized,('benchmark-appearance',benchmark.resource_hash(normalized)))
    equipment=getattr(pack,'benchmark_equipment',None)
    if equipment is not None:
        from resources.benchmark_equipment import equipment_source_path
        key=equipment_source_path(equipment,normalized)
        if key is not None:
            return ('source',normalized,('benchmark-equipment',equipment.files[key][0]))
    dat,offset=pack.locate(normalized)
    return ('source',normalized,(str(dat),offset,tuple(pack.source_stamp(dat))))


def source_file(pack,path):
    return pack.source_file(path)if isinstance(pack,SourceSession)else pack.read_source_file(Path(path))

def shader_package(pack,path,raw,*,expected=None):
    if isinstance(pack,SourceSession):return pack.shader_package(path,expected=expected if expected is not None else sha256(raw)if raw is not None else None)
    from shader_feasibility import inspect_shpk
    if raw is None:raw=pack.read(path)
    if expected is not None and sha256(raw)!=expected:raise ValueError('Shader package source changed')
    return inspect_shpk(raw,True)[1]['_package']
