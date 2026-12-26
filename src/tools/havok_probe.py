"""Bounded Python adaptation of the MIT Havok binary-tag-file reader.

Format/algorithm reference: dlunch/FFXIVTools and Physis src/havok/*.rs,
Copyright 2020 Inseok Lee, MIT. See docs/third-party/FFXIVTools-MIT.txt.
Version 5 is opt-in for independently validated mod skeletons and animations.
"""

from dataclasses import dataclass
import math
import struct


@dataclass
class Reference:
    index: int


class TagReader:
    def __init__(self, data):
        self.data, self.position = data, 0
        self.strings = ["string", ""]
        self.types = [{"name": "object", "members": []}]
        self.remembered = [{}]
        self.objects = []

    def take(self, count):
        if count < 0 or count > 10_000_000 or self.position + count > len(self.data):
            raise ValueError("Invalid or truncated Havok read")
        result = self.data[self.position:self.position + count]
        self.position += count
        return result

    def integer(self):
        byte = self.take(1)[0]
        result, negative, shift = (byte & 127) >> 1, byte & 1, 6
        while byte & 128:
            if shift > 34:
                raise ValueError("Oversized Havok integer")
            byte = self.take(1)[0]
            result |= (byte & 127) << shift
            shift += 7
        return -result if negative else result

    def count(self):
        result = self.integer()
        if not 0 <= result <= 100_000:
            raise ValueError("Invalid Havok count")
        return result

    def string(self):
        length = self.integer()
        if length < 0:
            return self.strings[-length]
        result = self.take(length).decode("utf-8")
        self.strings.append(result)
        return result

    def bits(self, count):
        data = self.take((count + 7) // 8)
        return [bool(data[index // 8] & (1 << (index % 8))) for index in range(count)]

    def object_type(self):
        name = self.string()
        self.integer()  # type version
        parent, count = self.integer(), self.count()
        members = list(self.types[parent]["members"])
        for _ in range(count):
            member_name, kind = self.string(), self.integer()
            tuple_size = self.integer() if kind & 32 else 0
            class_name = self.string() if kind & 15 in (8, 9) else None
            members.append((member_name, kind, tuple_size, class_name))
        return {"name": name, "members": members}

    @staticmethod
    def default(kind):
        if kind & 16:
            return []
        if kind == 10:
            return ""
        if kind == 8:
            return Reference(0)
        if kind in (4, 5, 6, 7):
            return [0.0] * (4 * (kind - 3))
        return 0

    def find_type(self, name):
        for entry in self.types:
            if entry["name"] == name:
                return entry
        raise ValueError(f"Missing Havok type {name}")

    def new_object(self, entry):
        result = {"__type__": entry["name"]}
        for name, kind, _, _ in entry["members"]:
            result[name] = self.default(kind)
        self.objects.append(result)
        return result

    def array(self, member, count):
        _, kind, tuple_size, class_name = member
        if kind & 32:
            raise NotImplementedError("Havok tuple arrays need further verification")
        base = kind & 15
        if base == 9:
            entry = self.find_type(class_name)
            present = self.bits(len(entry["members"]))
            objects = [self.new_object(entry) for _ in range(count)]
            for enabled, child in zip(present, entry["members"]):
                if enabled:
                    values = self.array(child, count)
                    for target, value in zip(objects, values):
                        target[child[0]] = value
            return objects
        if base == 2:
            self.integer()  # v3 integer array encoding descriptor
        scalar = (member[0], base, tuple_size, class_name)
        return [self.value(scalar) for _ in range(count)]

    def value(self, member):
        _, kind, tuple_size, class_name = member
        if member[0] == 'data' and kind == 17:
            # Compressed animation payloads are byte streams, with one source
            # byte per element. Keep them bounded by the actual input bytes.
            count = self.integer()
            if not 0 <= count <= min(10_000_000, len(self.data) - self.position):
                raise ValueError('Havok byte payload exceeds input bounds')
            return self.take(count)
        if kind & 16:
            return self.array(member, self.count())
        if kind & 32:
            raise NotImplementedError("Havok tuples need further verification")
        if kind == 1:
            return self.take(1)[0]
        if kind == 2:
            return self.integer()
        if kind == 3:
            return struct.unpack("<f", self.take(4))[0]
        if kind in (4, 5, 6, 7):
            count = (kind - 3) * 4
            return list(struct.unpack("<" + "f" * count, self.take(4 * count)))
        if kind == 8:
            return Reference(self.integer())
        if kind == 9:
            return self.object(self.find_type(class_name))
        if kind == 10:
            return self.string()
        raise NotImplementedError(f"Havok value kind {kind}")

    def object(self, entry=None):
        if entry is None:
            entry = self.types[self.integer()]
        present = self.bits(len(entry["members"]))
        result = self.new_object(entry)
        for enabled, member in zip(present, entry["members"]):
            if enabled:
                result[member[0]] = self.value(member)
        return result

    def read(self, *, skeleton=False, animation=False, mod_body=False):
        if mod_body and (not animation or skeleton):raise ValueError('Invalid PAP reader mode')
        if self.take(8) != bytes.fromhex("1e0db0cacefa11d0"):
            raise ValueError("Unsupported Havok signature")
        v5 = False
        for _ in range(100_000):
            tag = self.integer()
            if tag == 1:
                version = self.integer()
                if (skeleton or animation) and version == 5 and self.position == 10:
                    # The version string occupies a slot in the file's string pool.
                    expected = 'hk_2014.2.5-r1' if skeleton else 'hk_2014.1.0-r1'
                    versions = (expected, 'hk_2014.2.5-r1') if mod_body else (expected,)
                    if self.string() not in versions or self.take(6) != bytes.fromhex('150001001400'):
                        raise NotImplementedError('此 MOD 骨架的 Havok 版本暂未支持。' if skeleton
                                                  else '此 PAP 的 Havok 动画版本暂未支持。')
                    v5 = True
                elif version != 3 or v5:
                    if animation:
                        raise NotImplementedError('暂不支持此 PAP 的 Havok 动画版本。')
                    raise NotImplementedError("Only observed Havok tag-file version 3 is supported")
            elif tag == 2:
                self.types.append(self.object_type())
            elif tag == 4:
                self.remembered.append(self.object())
            elif tag == 7:
                if v5 and mod_body and 0 < len(self.data)-self.position <= 31:
                    if not any(self.data[self.position:]):self.position=len(self.data)
                if v5 and self.position != len(self.data):
                    raise ValueError('PAP 动画数据尾部异常。' if animation else 'MOD 骨架数据尾部异常。')
                break
            else:
                raise NotImplementedError(f"Havok tag {tag} at {self.position}")
        else:
            raise ValueError("Havok tag loop limit")

        def resolve(value):
            if isinstance(value, Reference):
                if not 0 <= value.index < len(self.remembered):
                    raise ValueError("Invalid Havok object reference")
                return self.remembered[value.index]
            if isinstance(value, list):
                return [resolve(item) for item in value]
            return value

        for obj in self.objects:
            for name, value in list(obj.items()):
                obj[name] = resolve(value)
        return self.objects


import copy as _parse_copy
from functools import lru_cache as _parse_lru

@_parse_lru(maxsize=64)
def _cached_read_skeleton(data):return _uncached_read_skeleton(data)

def read_skeleton(data):
    if type(data)is bytes and len(data)<=1048576:
        return _parse_copy.deepcopy(_cached_read_skeleton(data))
    return _uncached_read_skeleton(data)

def _uncached_read_skeleton(data):
    if len(data) < 16 or struct.unpack_from("<I", data)[0] != 0x736B6C62:
        raise ValueError("Invalid SKLB")
    version = struct.unpack_from("<I", data, 4)[0]
    if version in (0x31333030, 0x31333031):
        offset = struct.unpack_from("<I", data, 12)[0]
    elif version in (0x31313030, 0x31313130, 0x31323030):
        offset = struct.unpack_from("<H", data, 10)[0]
    else:
        raise NotImplementedError("Unsupported SKLB version")
    objects = TagReader(data[offset:]).read(skeleton=True)
    containers = [obj for obj in objects if obj["__type__"] == "hkaAnimationContainer"]
    if len(containers) != 1 or len(containers[0]["skeletons"]) != 1:
        raise ValueError("Expected one animation container with one primary skeleton")
    skeleton = containers[0]["skeletons"][0]
    if skeleton.get("__type__") != "hkaSkeleton":
        raise ValueError("Animation container does not reference a skeleton")
    parents, bones, poses = skeleton["parentIndices"], skeleton["bones"], skeleton["referencePose"]
    if not len(parents) == len(bones) == len(poses):
        raise ValueError("Mismatched skeleton arrays")
    result = []
    for index, (parent, bone, pose) in enumerate(zip(parents, bones, poses)):
        if parent < -1 or parent >= index or len(pose) != 12 or not all(math.isfinite(value) for value in pose):
            raise ValueError("Invalid skeleton parent/reference transform")
        result.append({"name": bone["name"], "parent": parent, "translation": pose[:3],
                       "rotation": pose[4:8], "scale": pose[8:11]})
    if len({bone["name"] for bone in result}) != len(result):
        raise ValueError("Duplicate bone names in base skeleton")
    return {"sklb_version": f"{version:08x}", "havok_payload_offset": offset,
            "bone_count": len(result), "bones": result}
