"""Blender handoff. Build in isolation, then publish a single self-contained .blend atomically."""
from pathlib import Path
import json,os,subprocess,tempfile

HD_RESOLUTION=2048
DEFAULT_ANGLES=8

def texture_options(size=HD_RESOLUTION,angles=DEFAULT_ANGLES):
    """Accept legacy requests, but never reduce a Blender material below HD."""
    if type(size) is not int or size not in (512,1024,HD_RESOLUTION):
        raise ValueError('Blender 贴图尺寸无效')
    if type(angles) is not int or angles not in (0,4,8):
        raise ValueError('Blender 材质模式无效')
    return HD_RESOLUTION,angles

def find_blender():
    """Prefer a regular local Blender installation or the user's Steam library."""
    roots=[Path(os.environ.get('ProgramFiles',r'C:\Program Files'))]
    choices=[]
    for base in roots:
        choices.extend(sorted((base/'Blender Foundation').glob('Blender */blender.exe'),reverse=True))
    if os.name=='nt':
        import ctypes
        for letter in 'CDEFGHIJKLMNOPQRSTUVWXYZ':
            drive=letter+':\\'
            if ctypes.windll.kernel32.GetDriveTypeW(drive)!=3:continue
            for lib in ('SteamLibrary','Program Files (x86)/Steam','Steam'):
                choices.append(Path(drive)/lib/'steamapps/common/Blender/blender.exe')
    return next((str(p) for p in choices if p.is_file()),'')

def _executable(value):
    if not isinstance(value,str) or not value.strip():raise ValueError('请选择已安装的 Blender 主程序 blender.exe')
    p=Path(value)
    if not p.is_absolute() or p.name.lower()!='blender.exe' or not p.is_file():
        raise ValueError('请选择有效的 Blender 安装路径，文件名为 blender.exe')
    return p.resolve(strict=True)

def _options(raw):
    if not isinstance(raw,dict) or set(raw)-{'blender','resolution','angles','expressions','overwrite','ik','tweaks','takes','camera','music','batch','from_sec','to_sec'}:
        raise ValueError('Blender 导出选项不正确')
    for k in ('expressions','overwrite','ik','tweaks','music','camera','batch'):
        if k in raw and type(raw[k]) is not bool:raise ValueError('开关选项无效')
    size,n=texture_options(raw.get('resolution',HD_RESOLUTION),raw.get('angles',DEFAULT_ANGLES))
    return _executable(raw.get('blender','')),size,n

def _check_target(path,game,overwrite):
    if path.suffix.lower()!='.blend' or path.is_symlink() or path.is_dir() or not path.parent.is_dir():
        raise ValueError('请选择可写文件夹并使用 .blend 扩展名')
    resolved=path.resolve()
    for protected in (Path(game).resolve(),Path(__file__).resolve().parents[1]):
        if resolved.is_relative_to(protected):raise ValueError('请选择游戏和程序文件夹之外的保存位置')
    if path.exists() and not overwrite:raise FileExistsError('文件已存在，请重新选择保存位置')
    if path.exists() and not path.is_file():raise ValueError('保存位置不是普通文件')

def build_file(blender,work,check):
    import time
    tool=Path(__file__).resolve().with_name('blend_scene.py')
    argv=[str(blender),'--background','--factory-startup','--disable-autoexec','--python-exit-code','5',
          '--python',str(tool),'--',str(work)]
    env=os.environ.copy()
    for key in ('PYTHONHOME','PYTHONPATH','PYTHONSTARTUP','PYTHONEXECUTABLE','BLENDER_USER_SCRIPTS',
                'BLENDER_SYSTEM_SCRIPTS','BLENDER_SYSTEM_PYTHON','BLENDER_SYSTEM_EXTENSIONS','BLENDER_SYSTEM_RESOURCES'):
        env.pop(key,None)
    env.update(PYTHONNOUSERSITE='1',PYTHONDONTWRITEBYTECODE='1',PYTHONIOENCODING='utf-8')
    for key in ('BLENDER_USER_CONFIG','BLENDER_USER_EXTENSIONS','BLENDER_USER_RESOURCES'):
        env[key]=str(work/key)
    log=work/'build.log'
    check()
    with log.open('wb') as output:
        child=subprocess.Popen(argv,stdin=subprocess.DEVNULL,stdout=output,stderr=subprocess.STDOUT,
                               cwd=str(blender.parent),env=env,shell=False,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        try:
            while child.poll() is None:
                check()
                try:child.wait(.2)
                except subprocess.TimeoutExpired:pass
        finally:
            if child.poll() is None:
                child.terminate()
                try:child.wait(8)
                except subprocess.TimeoutExpired:child.kill();child.wait()
    temp=work/'model.blend';receipt=work/'verified.json'
    if child.returncode or not temp.is_file() or temp.stat().st_size<128 or not receipt.is_file():
        text=log.read_bytes()[-4500:].decode('utf8','replace')
        reason=next((line.split(': ',1)[1] for line in reversed(text.splitlines())
                     if line.startswith(('ValueError: ','RuntimeError: ','OSError: '))),None)
        if reason:
            raise RuntimeError('Blender 未能生成文件。'+reason[:480])
        raise RuntimeError('Blender 未能生成文件。请检查版本、保存路径和磁盘空间。\n'+text[-1400:])
    report=json.loads(receipt.read_bytes())
    return temp,report

def export_current(engine,destination,options):
    if engine.status!='ready' or engine.last_scene is None or engine.character is None:
        raise ValueError('请先加载角色或武器预览')
    blender,size,n=_options(options)
    overwrite=options.get('overwrite',False)
    path=Path(destination).absolute()
    if options.get('batch'):
        from r5_export import batch
        return batch(engine,path,dict(options,resolution=size,angles=n))
    _check_target(path,engine.game,overwrite)
    def stat():
        if not path.exists():return None
        f=path.stat();return f.st_ino,f.st_size,f.st_mtime_ns
    prior=stat()
    def update(text,percent):
        engine.blend_progress=(text,max(0.,min(1.,float(percent))))
    check=engine.load_cancel.check
    from blend_payload import snapshot
    try:
        check()
        with tempfile.TemporaryDirectory(dir=path.parent,prefix='.wardrobe-') as tmp:
            folder=Path(tmp)
            info=snapshot(engine.last_scene,engine.character.outfit,folder,size=size,angles=n,
                          expressions=options.get('expressions',True),studio=getattr(engine,'studio',None),
                          progress=update,check=check,animate=bool(options.get('takes')))
            from r5_export import prepare
            prepare(engine,options,info,folder,update,check)
            update('Blender 正在生成控制器、动作曲线并打包资源',.91)
            temp,report=build_file(blender,folder,check)
            if (report.get('meshes')!=len(info['meshes']) or report.get('native_bones',report.get('bones'))!=len(info['bones'])
                  or report.get('resolution')!=size or report.get('angles')!=n
                  or report.get('triangles')!=info['triangles'] or report.get('vertices')!=info['vertices'] or not report.get('images')):
                raise ValueError('导出验证失败，原文件未改动')
            update('检查并保存 Blender 文件',.98)
            check()
            _check_target(path,engine.game,overwrite)
            if stat()!=prior:raise FileExistsError('保存期间目标文件发生变化，已保留原文件。请另选位置。')
            if prior is not None:os.replace(temp,path)
            elif os.name=='nt':os.rename(temp,path)
            else:os.link(temp,path)
        return {**report,'path':str(path),'warnings':info['notes'],'bytes':path.stat().st_size}
    finally:
        engine.blend_progress=None
