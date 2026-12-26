"""Non-destructive configuration of a private action and its attached tracks."""
from pathlib import Path
from r5_widgets import W,C,G,label,button,vertical,horizontal,combo,note,check,scroll,warn,edit_fields,Options,store

class MotionSettings(W.QDialog):
    def __init__(self,parent,row):
        super().__init__(parent);self.r=r=row
        self.setWindowTitle('动作设置 · '+r['name']);self.resize(518,min(670,self.screen().availableGeometry().height()-56))
        q=vertical(self,16,9);q.addWidget(label('动作设置','Title'))
        meta=note(r['format']+'   ·   '+(r.get('author') or '作者未标注')+'   ·   本地编号 '+str(r['id']));q.addWidget(meta)
        q.addWidget(note('各轨可以单独开关。更改只保存在幻化柜中，关闭窗口前点「应用」。'))
        area=scroll();area.setMinimumHeight(270);form=W.QWidget();box=vertical(form,4,10);area.setWidget(form);q.addWidget(area,1)
        for message in r.get('notes',[])[:4]:box.addWidget(note(str(message)[:300]))
        for message in r.get('class_hints',()):box.addWidget(note(message))
        self.fields={};self.names={};self.unbind={}
        playback=getattr(parent,'p',None)
        active=(getattr(playback,'metadata',None) or {})
        lips=active.get('pap_lips') if active.get('id')==r['id'] else None
        self.lips=lips
        if active.get('id')==r['id'] and active.get('camera_notice'):
            box.addWidget(note(active['camera_notice']))
        if lips:
            box.addWidget(note(f"已匹配原包口型 · {lips['variant']} · {lips['frames']:,} 帧。关闭「表情」可单独对照身体动作。"))
        elif active.get('id')==r['id'] and (active.get('automatic_faces') or {}).get('notice'):
            box.addWidget(note(active['automatic_faces']['notice']))
        def toggle(k,t,tip,default=True):
            w=check(t,tip,r['enable'].get(k,default));self.fields[k]=w;return w
        h=horizontal();h.addWidget(toggle('body','身体动作','关闭可只查看表情或镜头。'))
        h.addWidget(toggle('stationary','原地播放','取消角色根节点的水平移动，保留上下起伏。',False));h.addStretch()
        box.addLayout(h)
        if r['format']=='VMD':
            box.addWidget(toggle('foot','脚部 IK 修正','跟随 VMD 的脚部目标，膝盖沿用原动作的弯曲方向。遇到反向时自动保留原旋转。关闭可对照原始 FK。'))
            box.addWidget(note('建议保持开启。检查舞步时可暂停在同一帧，关掉此项对照。若原文件只有脚部 IK，关闭后可能出现脚底滑动。'))
        if r['format']=='POSE':
            box.addWidget(toggle('pose_pos','应用文件中的骨骼位移','不同种族的骨长不同，打开后可能拉伸。',False))
            box.addWidget(toggle('pose_scale','应用文件中的骨骼缩放','原姿势与本角色比例不同时，建议关闭。',False))
        for role,t,hint in [('face','表情','播放原包中与脸型匹配的口型。另选 VMD 表情时使用 VMD 映射。'),('camera','镜头','使用 XCP 或 VMD 镜头轨道，关闭后可自由调整预览。'),('audio','音乐','优先使用 PCM WAV。预览与 Blender 导出使用相同起点。')]:
            bar=horizontal(spacing=6);bar.addWidget(toggle(role,t,hint));self.names[role]=name=note('')
            name.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Fixed);bar.addWidget(name,1)
            bar.addWidget(button('选择…',lambda k=role:self.attach(k)))
            self.unbind[role]=button('关闭' if role=='camera' and r['format']=='XCP' else '解绑',lambda k=role:self.detach(k),ghost=True)
            bar.addWidget(self.unbind[role])
            box.addLayout(bar);self.show_name(role)
        self.spins={}
        self.camera_fields=[]
        for k,t,suffix,hint,bound in [
                ('offset','音乐偏移',' 秒','正数延后播放，负数跳过开头的一段音乐。',3600),
                ('height','镜头高度补偿',' 米','正数上移镜头，负数下移。仅在有镜头轨道时生效。',10),
                ('xcp_offset','XCP 时间偏移',' 秒','正数延后镜头，负数提前。轨道末尾保持最后一个机位。',3600),
                ('xcp_scale','XCP 距离比例',' 倍','以角色站立点为中心缩放镜头路径。1 倍为原始距离。',10),
                ('xcp_back','XCP 镜头后移',' 米','近景出画时将镜头向后拉。0 米保留原机位。',10)]:
            bar=horizontal();title=label(t);bar.addWidget(title);v=W.QDoubleSpinBox();v.setDecimals(3)
            v.setRange(.05 if k=='xcp_scale' else 0. if k=='xcp_back' else -bound,bound);v.setSingleStep(.05)
            tip=note(hint)
            if k.startswith('xcp_'):self.camera_fields.extend([title,v,tip])
            v.setSuffix(suffix);v.setValue(r.get(k,1. if k=='xcp_scale' else 0.));v.setToolTip(hint);v.wheelEvent=lambda event:event.ignore()
            self.spins[k]=v;bar.addWidget(v);bar.addWidget(tip,1);box.addLayout(bar)
        self.show_name('camera')
        self.style_hint=note('');self.style_hint.setWordWrap(True);box.addWidget(self.style_hint)
        self.style_hint.hide()
        if r.get('groups'):
            box.addWidget(label('包内选项','Title'))
            self.options=Options(r,r['settings'],self.change);box.addWidget(self.options)
        if r['format'] in ('PMP','TTMP','TTMP2','PAP'):
            self.pap=combo();self.clip=combo();box.addWidget(label('PAP 片段'));box.addWidget(self.pap);box.addWidget(self.clip)
            self.pap.currentIndexChanged.connect(self.clips);self.paps()
        if r.get('description'):
            text=note(r['description'][:3000]);text.setWordWrap(True);box.addWidget(text)
        box.addStretch();tools=horizontal(spacing=6)
        tools.addWidget(button('取消关联' if r.get('pen') and r['kinds']==['motion'] else '删除动作',self.remove,ghost=True));tools.addWidget(button('编辑资料',self.edit));tools.addStretch()
        tools.addWidget(button('取消',self.reject))
        self.apply_button=button('应用',self.save,primary=True);tools.addWidget(self.apply_button);q.addLayout(tools)
        self.update_availability()
        if not self.apply_button.isEnabled():
            C.QTimer.singleShot(0,area,lambda:area.ensureWidgetVisible(self.style_hint))
    def change(self,cfg):
        self.r['settings']=cfg
        if hasattr(self,'pap'):self.paps()
    def paps(self):
        p=self.pap;p.blockSignals(True);p.clear();p.addItem('自动匹配种族与循环片段','')
        from r5_categories import motion_target
        files,_=store.resources(self.r)
        for name,key in sorted(files.items()):
            if motion_target(self.r,name,key):
                p.addItem(name.removeprefix('chara/human/'),name);p.setItemData(p.count()-1,name,C.Qt.ToolTipRole)
        p.setCurrentIndex(max(0,p.findData(self.r.get('pap',''))));p.setVisible(p.count()>1);p.blockSignals(False);self.clips()
        if hasattr(self,'apply_button'):self.update_availability()
    def update_availability(self):
        if not hasattr(self,'pap') or self.r['format']=='PAP':return
        available=self.pap.count()-1
        self.apply_button.setEnabled(bool(available))
        self.clip.setVisible(bool(available))
        self.style_hint.setVisible(bool(self.r.get('groups')) or not available)
        if available:self.style_hint.setText(f'当前款式含 {available} 个人物动作文件，可在下方选片段。')
        else:self.style_hint.setText('当前没有启用人物动作。请在「包内选项」中选一个含身体动作的款式，再点「应用」。')
    def clips(self,*_):
        from r5_pap import header_only
        self.clip.clear();self.clip.addItem('默认身体片段','')
        key=(self.r['media'].get('motion')or [''])[0]
        if self.pap.currentData():key=store.resources(self.r)[0].get(self.pap.currentData(),'')
        if key:
            try:
                header=header_only(store.blob(self.r['id'],key,row=self.r))
                for v in header['clips']:
                    if not v['is_face']:self.clip.addItem(v['name'],v['name'])
            except Exception as exc:self.clip.setToolTip(str(exc))
        self.clip.setCurrentIndex(max(0,self.clip.findData(self.r.get('clip',''))))
    def show_name(self,k):
        default='原包口型' if k=='face' and self.lips else '未另配' if k!='audio' else '未选择'
        s=self.r['media'].get(k,[None,default])[1]
        self.unbind[k].setEnabled(k in self.r['media'])
        self.names[k].setText(G.QFontMetrics(self.font()).elidedText(s,C.Qt.ElideMiddle,174));self.names[k].setToolTip(s)
        if k=='camera':
            is_xcp=self.r['media'].get('camera',[''])[0].endswith('.xcp')
            for widget in getattr(self,'camera_fields',[]):widget.setVisible(is_xcp)
    def attach(self,k):
        kind={'audio':'音频 (*.wav *.mp3 *.flac *.ogg *.m4a)','face':'VMD 表情 (*.vmd)',
              'camera':'XCP 镜头 (*.xcp)' if self.r['format']=='XCP' else '镜头轨道 (*.xcp *.vmd)'}[k]
        name,_=W.QFileDialog.getOpenFileName(self,'选择配套文件','',kind)
        if not name:return
        try:store.attach(self.r,k,name)
        except Exception as exc:return warn(self,exc)
        self.show_name(k);self.fields[k].setChecked(True)
    def detach(self,k):
        if k=='camera' and self.r['format']=='XCP':
            self.fields[k].setChecked(False)
            return
        self.r['media'].pop(k,None);self.show_name(k)
    def edit(self):
        if edit_fields(self,self.r,persist=False):self.setWindowTitle('动作设置 · '+self.r['name'])
    def remove(self):
        self.purge=confirm_remove(self,self.r)
        if self.purge is not None:self.done(2)
    def save(self):
        for k,v in self.fields.items():self.r['enable'][k]=v.isChecked()
        for k,v in self.spins.items():self.r[k]=v.value()
        if hasattr(self,'pap'):self.r.update(pap=self.pap.currentData(),clip=self.clip.currentData())
        store.update(self.r);self.accept()

def confirm_remove(parent,row):
    """Return the requested local cleanup policy, or None when cancelled."""
    shared=set(row['kinds'])!={'motion'}
    title='取消关联' if row.get('pen') and not shared else '删除动作'
    box=W.QMessageBox(parent)
    box.setWindowTitle(title)
    box.setTextFormat(C.Qt.PlainText)
    box.setIcon(W.QMessageBox.Question)
    box.setText(f"{title}「{row['name'][:100]}」？\n本地编号 {row['id']}")
    cleanup=None
    if shared:
        text='仅从动作库移除。这个包里的衣物、体型和关联文件都会保留。'
    elif row.get('pen'):
        text='只移除幻化柜中的关联。不会改动 Pen 目录、游戏设置或原文件。'
    else:
        text='默认将库内副本移到幻化柜的本地回收站，仍占用磁盘空间。原文件和游戏动作都会保留。'
        cleanup=check('永久清理库内副本，释放空间（不可恢复）','仅清理此编号在本地资源库中的动作和配套文件。',False)
        box.setCheckBox(cleanup)
    box.setInformativeText(text)
    action=box.addButton(title,W.QMessageBox.DestructiveRole)
    cancel=box.addButton('取消',W.QMessageBox.RejectRole)
    box.setDefaultButton(cancel)
    box.setEscapeButton(cancel)
    if cleanup is not None:
        cleanup.toggled.connect(lambda value:action.setText('永久删除' if value else title))
    box.exec()
    if box.clickedButton()!=action:return None
    return bool(cleanup and cleanup.isChecked())

def remove_selected(d):
    item=d.list.currentItem()
    if not item:return
    entry=item.data(C.Qt.UserRole)
    if not entry.get('origin') or entry['id']<store.MOTION_MIN or getattr(d.p,'removing',None):return
    try:row=store.get(entry['id'])
    except (ValueError,KeyError,OSError) as exc:return warn(d,exc)
    purge=confirm_remove(d,row)
    if purge is not None:remove_confirmed(d,row,purge)

def remove_confirmed(d,row,purge):
    """Queue behind the preview worker, including failed or pending previews."""
    c=d.c;p=d.p;uid=row['id'];revision=row.get('revision')
    if c.closing or getattr(p,'removing',None):return
    p.removing=uid
    d.sync_favorite()
    def active(state):
        return (state.get('emote') or {}).get('id')==uid
    def finish(message,error=None):
        p.removing=None
        dialog=p.dialog
        if error is not None:
            if dialog is not None:dialog.sync_favorite()
            return warn(dialog or c.window,error)
        redraw=active(c.state) or active(c.good)
        for state in (c.state,c.good):
            if active(state):
                state.pop('emote',None);state.pop('motion_options',None)
        if p.current==uid or (p.metadata or {}).get('id')==uid:
            p.current=None;p.metadata=None;p.pending_play=False
            p.clock.pause();p.timer.stop();p.clock.time=p.clock.duration=0.;p.clock.loop_start=None
        if p.audio.uid==uid:p.audio.close()
        view=dialog or d
        view.favorites.discard(uid)
        view.recent=[i for i in view.recent if i!=uid]
        view.save('emote_favorites_v1',sorted(view.favorites))
        view.save('emote_recent_v1',view.recent)
        if dialog is not None:
            dialog.preferred=None
            dialog.load([r for r in dialog.rows if r['id']!=uid])
        p.sync()
        if redraw:
            c.update_outfit();c.queue_render()
        c.message.set(message)
    def work():
        try:
            result=store.remove_motion(uid,revision,purge=purge)
        except Exception as exc:
            return None,str(exc)
        player=getattr(c.engine,'emotes',None)
        if player is not None:
            getattr(player,'personal',{}).pop(uid,None)
            if player.current is not None and player.current[0][1]==uid:
                player.current=None
        return result,None
    def submit():
        if c.closing:return
        if p.current==uid or active(c.state):
            p.pause()
        if c.job is not None or c.effect_deferred is not None:
            c.message.set('正在等待当前预览结束，随后删除所选动作。')
            C.QTimer.singleShot(80,submit)
            return
        if p.audio.uid==uid:p.audio.close()
        if not c.submit(work,lambda result:finish(*result)):
            finish(None,'暂时无法删除，请稍后再试。')
    submit()

def configure(d,*,preview=False):
    item=d.list.currentItem()
    if not item:return
    uid=item.data(C.Qt.UserRole)['id']
    if uid<store.MOTION_MIN:return
    c=d.c;p=d.p
    if c.job is not None:return c.message.set('预览正在刷新，请稍后再设置。')
    p.pause()
    try:
        r=store.get(uid)
        edit=MotionSettings(d,r)
    except (ValueError,KeyError,OSError,IndexError,TypeError) as exc:
        return warn(d,'无法打开动作设置。可在列表里直接右键删除这条导入记录。\n'+str(exc))
    active=p.current==uid;at=c.state.get('emote',{}).get('time',0.)
    code=edit.exec()
    if code==2:return remove_confirmed(d,r,edit.purge)
    if not code:return
    p.audio.close()
    def invalidate():
        player=c.engine.emote_player();getattr(player,'personal',{}).pop(uid,None);player.current=None
        return c.engine.emote_catalog()
    def done(rows):
        if p.dialog is d:
            if preview and d.source.currentIndex()==5:d.source.setCurrentIndex(0)
            d.load(rows)
            if preview and not active and uid in d.visible_items:
                item=d.visible_items[uid]
                d.list.setCurrentItem(item);d.list.scrollToItem(item)
                if not d.by_id[uid].get('needs_style'):d.choose(item)
        if active and c.state.get('emote',{}).get('id')==uid:
            c.state.pop('motion_options',None);c.state['emote']['time']=at
            p.metadata=None;p.clock.seek(min(at,p.clock.duration));c.queue_render()
    c.submit(invalidate,done)
