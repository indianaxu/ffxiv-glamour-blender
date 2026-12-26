"""Export immutable samples, never advance the player's timeline or selection."""
from pathlib import Path
import copy,json, math, re, shutil
import numpy as np
import r5_store as store

def take_name(engine,uid):
    if uid>=store.MOTION_MIN:return store.get(uid)['name']
    return engine.emote_player().by_id[uid]['name']

def batch(engine,path,options):
    from blend_export import export_current, _check_target
    todo=[]
    for i,uid in enumerate(options.get('takes') or [],1):
        stem=re.sub(r'[\x00-\x1f\\/:*?"<>|]','_',take_name(engine,uid))[:48]
        out=path.with_name(f'{path.stem}_{i:02}_{stem}.blend')
        _check_target(out,engine.game,False)
        todo.append((uid,out))
    if not todo:raise ValueError('请选择至少一个动作')
    done=[]
    for uid,out in todo:
        try:r=export_current(engine,out,dict(options,takes=[uid],batch=False,overwrite=False))
        except Exception as error:
            raise ValueError('分文件导出停止。已经成功保存 '+str(len(done))+' 个文件。\n'+str(error)) from error
        done.append(r)
    return {**done[0],'saved':[q['path'] for q in done],'bytes':sum(q['bytes'] for q in done),
            'warnings':[w for q in done for w in q['warnings']]}

def prepare(engine,options,info,tmp,progress,check):
    uidlist=options.get('takes') or []
    if type(uidlist) is not list or not all(type(x)is int and x>0 for x in uidlist):raise ValueError('动作选择不正确')
    if info['weapon_only']:return
    specs=dict(ik=bool(options.get('ik')),tweaks=bool(options.get('tweaks')),takes=[],fps=30)
    if not uidlist and not specs['ik'] and not specs['tweaks']:return
    specs['credit']='天河沙夜@伊修加德'
    state=engine.last['state']
    if uidlist:
        base=getattr(engine.last_scene,'emote_base_scene',None) or engine.last_scene
        from animation.emote_preview import EmotePreview
        p=EmotePreview(engine.character);p.configure_weapons(state.get('weapons'))
        specs['names']=p.reference['skeleton_names'].tolist()
        for i,uid in enumerate(uidlist):
            check()
            clip=p.clip(uid);ext=clip.get('external')
            name=clip['row']['name'];label=f'动作 {i+1:02} · {name}'
            opt=state.get('motion_options',{}) if state.get('emote',{}).get('id')==uid else {}
            opt={**opt,'camera':bool(options.get('camera',True) and opt.get('camera',True)),
                    'face':bool(options.get('expressions',True) and opt.get('face',True))}
            def sample(t):
                return p.apply(base,{'id':uid,'time':t},state.get('expression') if opt['face'] else None,sample_only=True,settings=opt)
            _,_,end=sample(0.)
            if not math.isfinite(end) or end<=0 or end>3600:raise ValueError('动作长度异常 '+name)
            a=0.;b=end
            if len(uidlist)==1:
                a=max(0.,float(options.get('from_sec',0)))
                b=min(end,float(options.get('to_sec',0)) or end)
                if a>=b:raise ValueError('截取开始时间应早于结束时间')
            count=1 if ext and (ext.pose or not ext.end and not ext.pap) else int(round((b-a)*specs['fps']))+1
            count=max(1,count)
            if count>108001:raise ValueError('每段动作最长一小时')
            camera=[];lens=[]
            array=np.lib.format.open_memmap(tmp/f'take{i}.npy',mode='w+',dtype='<f4',shape=(count,len(specs['names']),4,4))
            for j in range(count):
                if j%10==0:
                    check();progress(label+f'   {j+1}/{count}',.80+.1*(i+j/count)/len(uidlist))
                t=min(a+j/specs['fps'],b)
                if t>=end-1e-7 and clip['row']['persistent']:t=max(0.,end-1e-6)
                world,cam,_=sample(t)
                if not np.isfinite(world).all():raise ValueError('动作骨架无效 '+name)
                array[j]=world
                if cam:
                    m,fov,ortho,radius=cam
                    camera.append(m);lens.append((fov,ortho,radius))
            array.flush();del array
            rec=dict(name=name,uid=uid,frames=count,start=a,end=b,cam=bool(camera),author=ext.r.get('author','') if ext else '')
            if ext and ext.rejected:
                info['notes'].append(name+' 检测到膝盖反向，已在 '+str(len(ext.rejected))+' 处保留 FK 旋转。')
            if camera:np.savez(tmp/f'lens{i}.npz',m=np.array(camera),lens=np.array(lens))
            if ext and options.get('music',True) and ext.enable.get('audio',True) and 'audio' in ext.r['media']:
                key,shown=ext.r['media']['audio']
                f=store.blob(uid,key)
                filename=f'music{i}'+f.suffix
                shutil.copyfile(f,tmp/filename)
                rec.update(audio=filename,title=shown,offset=ext.r.get('offset',0.)-a)
            specs['takes'].append(rec)
    (tmp/'director.json').write_text(json.dumps(specs,ensure_ascii=False,allow_nan=False),encoding='utf8')
