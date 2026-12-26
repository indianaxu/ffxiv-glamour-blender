"""Local audio driven by the exact emote clock. Independent of system volume."""
import os,ctypes,time,math
import r5_store as store
class Player:
    def __init__(self):
        self.alias='wardrobe'+str(id(self));self.uid=None;self.path=None;self.active=False
        self.wav=None;self.skip=0.;self.error='';self.speed=1.;self.checked=0.
    def command(self,text,quiet=False):
        result=ctypes.create_unicode_buffer(320)
        api=ctypes.windll.winmm
        code=api.mciSendStringW(text,result,320,None)
        if code and not quiet:
            api.mciGetErrorStringW(code,result,320)
            raise ValueError('音乐预览不可用，建议使用 PCM WAV。'+result.value)
        return result.value
    def close(self):
        if self.wav:self.wav.close();self.wav=None
        elif self.path:self.command('close '+self.alias,True)
        self.uid=None;self.path=None;self.active=False;self.error=''
    def select(self,uid):
        if uid==self.uid:return
        self.close();self.uid=uid
        if not uid or uid<store.MOTION_MIN:return
        r=store.get(uid)
        if not r['enable'].get('audio',True) or 'audio' not in r['media']:return
        path=store.blob(uid,r['media']['audio'][0])
        self.skip=r.get('offset',0.)
        self.speed=1.;self.checked=0.
        if path.suffix.lower()=='.wav':
            self.wav=Wave(path);self.path=path;self.length=self.wav.length;return
        a=self.alias
        try:self.command(f'open "{path}" type mpegvideo alias {a}')
        except ValueError:self.command(f'open "{path}" alias {a}')
        self.path=path;self.command(f'set {a} time format milliseconds')
        self.length=int(self.command(f'status {a} length'))
        self.speed=1.;self.checked=0.
    def sync(self,uid,clock,force=False):
        try:
            if uid!=self.uid:self.select(uid)
            if not self.path or self.error:return
            ms=round((clock.sample()-self.skip)*1000)
            play=clock.playing and not clock.suspended and 0<=ms<self.length-1
            now=time.monotonic()
            if not force and play==self.active and clock.speed==self.speed and now-self.checked<.24:return
            self.checked=now;a=self.alias
            if self.wav:
                if not play:
                    if self.active:self.wav.stop()
                elif not self.active or force or clock.speed!=self.speed or abs(ms-self.wav.position())>115:
                    self.speed=clock.speed;self.wav.play(ms,self.speed)
                self.active=play;return
            if not play:
                if self.active:self.command('pause '+a,True)
                self.active=False;return
            if self.speed!=clock.speed:
                self.command(f'set {a} speed {int(clock.speed*1000)}');self.speed=clock.speed
                force=True
            if not self.active or force or abs(int(self.command(f'status {a} position'))-ms)>110:
                self.command(f'play {a} from {ms}');self.active=True
        except Exception as exc:
            self.close();self.uid=uid;self.error=str(exc)
def resample(data,width,channels,speed):
    """Interpolate whole sample frames without depending on Python's removed audioop."""
    import numpy as np
    size=len(data)//(width*channels)
    if size<2:return data
    count=max(1,round(size/speed))
    if count*width*channels>256*1024**2:raise ValueError('音频过长，请用原速试听')
    out=bytearray()
    # Treat 24-bit little-endian PCM as signed 32-bit in a temporary block.
    dtype={1:'u1',2:'<i2',3:'<i4',4:'<i4'}[width]
    source=np.frombuffer(data,dtype='u1' if width==3 else dtype).reshape((size,-1))
    def values(idx):
        x=source[idx]
        if width==3:
            x=x.reshape(-1,channels,3).astype('i4')
            x=(x[:,:,0]+(x[:,:,1]<<8)+(x[:,:,2]<<16))
            x=(x^0x800000)-0x800000
        return x.astype('f8')
    for j in range(0,count,65536):
        t=np.minimum(np.arange(j,min(count,j+65536),dtype='f8')*speed,size-1)
        i=t.astype(np.int64);k=(t-i)[:,None]
        result=np.rint(values(i)*(1-k)+values(np.minimum(i+1,size-1))*k).astype(dtype)
        if width==3:out.extend(result.view('u1').reshape(-1,4)[:,:3].tobytes())
        else:out.extend(result.tobytes())
    return bytes(out)

# waveOut avoids MCI's short-path and Unicode limitations for PCM WAV files.
class WAVEHDR(ctypes.Structure):
    _fields_=[('lpData',ctypes.c_void_p),('dwBufferLength',ctypes.c_uint32),('dwBytesRecorded',ctypes.c_uint32),
              ('dwUser',ctypes.c_size_t),('dwFlags',ctypes.c_uint32),('dwLoops',ctypes.c_uint32),
              ('lpNext',ctypes.c_void_p),('reserved',ctypes.c_size_t)]

class Wave:
    def __init__(self,path):
        import wave,struct
        with wave.open(str(path),'rb') as f:
            self.rate=f.getframerate();self.ch=f.getnchannels();self.width=f.getsampwidth()
            if self.ch not in (1,2)or self.width not in (1,2,3,4) or not 8000<=self.rate<=192000:raise ValueError('音乐格式不适合实时预览')
            self.align=self.width*self.ch;self.bytes_per=self.rate*self.align
            if f.getnframes()*self.align>384*1024**2:raise ValueError('音频过长，请换用短一些的片段')
            self.data=f.readframes(f.getnframes());self.length=round(len(self.data)*1000/self.bytes_per)
        fmt=struct.pack('<HHIIHHH',1,self.ch,self.rate,self.bytes_per,self.align,8*self.width,0)
        self.dev=ctypes.c_void_p();self.api=ctypes.windll.winmm;self.header=None
        if self.api.waveOutOpen(ctypes.byref(self.dev),-1,fmt,0,0,0):raise ValueError('无法初始化音频设备，仍可预览舞蹈。')
    def stop(self):
        if self.header is not None:
            self.api.waveOutReset(self.dev)
            self.api.waveOutUnprepareHeader(self.dev,ctypes.byref(self.header),ctypes.sizeof(WAVEHDR))
            self.header=None;self.buf=None
    def close(self):
        self.stop()
        if self.dev:self.api.waveOutClose(self.dev);self.dev=None
    def position(self):
        t=(ctypes.c_uint32*3)(4,0,0)
        if not self.api.waveOutGetPosition(self.dev,t,12):
            return self.base+t[1]*1000*self.speed/{4:self.bytes_per,2:self.rate,1:1000}.get(t[0],self.bytes_per)
        return self.base+(time.monotonic()-self.mark)*1000*self.speed
    def play(self,ms,speed):
        self.stop();self.speed=speed;self.base=ms
        start=int(self.rate*ms/1000)*self.align
        data=self.data[start:]
        if not data:return
        if speed!=1.:
            if len(data)>130*1024**2:raise ValueError('长音频请以原速试听')
            data=resample(data,self.width,self.ch,speed)
        self.buf=ctypes.c_char_p(data)
        self.header=h=WAVEHDR(ctypes.cast(self.buf,ctypes.c_void_p),len(data))
        if self.api.waveOutPrepareHeader(self.dev,ctypes.byref(h),ctypes.sizeof(h)):raise ValueError('无法准备 WAV 音频')
        self.mark=time.monotonic()
        if self.api.waveOutWrite(self.dev,ctypes.byref(h),ctypes.sizeof(h)):raise ValueError('无法播放 WAV 音频')

