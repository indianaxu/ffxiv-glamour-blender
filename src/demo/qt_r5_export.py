"""Export controls shared by the full-animation and per-file workflows."""
from r5_widgets import W,C,G,button,label,horizontal,vertical,combo,note,check
import json

class Pick(W.QDialog):
    def __init__(self,owner,rows,selected):
        super().__init__(owner.dialog);self.resize(494,min(634,self.screen().availableGeometry().height()-50))
        self.setWindowTitle('选择动作');q=vertical(self,16)
        self.rows={r['id']:r for r in rows if not r.get('facial')}
        self.selected=[i for i in selected if i in self.rows]
        q.addWidget(label('选择动作','Title'))
        q.addWidget(note('按勾选顺序排列。合并时第一段默认播放，其他原动作保存在独立轨道中。'))
        f=horizontal();self.query=W.QLineEdit();self.query.setPlaceholderText('搜索名称、编号或配布作者');self.query.setClearButtonEnabled(True)
        f.addWidget(self.query,1);self.filter=combo()
        for name in ('全部','导入动作','游戏原版','收藏','已选择'):self.filter.addItem(name)
        f.addWidget(self.filter,1);q.addLayout(f)
        try:self.fav=set(json.loads(owner.c.library.setting('emote_favorites_v1','[]')))
        except Exception:self.fav=set()
        self.list=W.QListWidget();self.list.setStyleSheet('QListWidget::item{padding:6px;}');q.addWidget(self.list,1)
        self.feedback=note('');q.addWidget(self.feedback);bar=horizontal()
        bar.addWidget(button('全部取消',self.reset));bar.addStretch()
        bar.addWidget(button('取消',self.reject));bar.addWidget(button('按此顺序导出',self.accept,primary=True));q.addLayout(bar)
        self.query.textChanged.connect(self.populate);self.filter.currentIndexChanged.connect(self.populate);self.list.itemChanged.connect(self.sync)
        self.populate()
    def reset(self):
        self.selected=[];self.populate()
    def populate(self,*_):
        self.list.blockSignals(True);self.list.clear();k=self.query.text().strip().casefold();mode=self.filter.currentIndex()
        for i in (self.selected if mode==4 else self.rows):
            r=self.rows[i];origin=r.get('origin')
            if mode==1 and not origin or mode==2 and origin or mode==3 and i not in self.fav:continue
            if k not in (r['name']+' '+str(i)+' '+(r.get('notice') or '')).casefold():continue
            it=W.QListWidgetItem(r['name']+'   ·   '+(origin or '原版 '+str(i)))
            it.setData(C.Qt.UserRole,i);it.setToolTip(r.get('notice') or '')
            it.setFlags(it.flags()|C.Qt.ItemIsUserCheckable);it.setCheckState(C.Qt.Checked if i in self.selected else C.Qt.Unchecked)
            self.list.addItem(it)
        self.list.blockSignals(False);self.sync(None)
    def sync(self,item):
        if item is not None:
            uid=item.data(C.Qt.UserRole)
            if item.checkState()==C.Qt.Checked and uid not in self.selected:self.selected.append(uid)
            elif item.checkState()!=C.Qt.Checked and uid in self.selected:self.selected.remove(uid)
        self.feedback.setText(f'已选 {len(self.selected)} 段'+('  ·  首段 '+self.rows[self.selected[0]]['name'] if self.selected else ''))

class ExportOptions:
    def __init__(self,c,dialog,form):
        self.c=c;self.dialog=dialog
        self.current=c.state.get('emote',{}).get('id');self.selected=[self.current] if self.current else []
        row=horizontal();self.mode=combo()
        for name in ('当前帧 · 定格','当前动作 · 完整或截取','多动作 · 合并为一个工程','多动作 · 分别生成文件'):self.mode.addItem(name)
        self.mode.model().item(1).setEnabled(bool(self.current))
        self.mode.setToolTip('定格只保留画面中的姿势。多动作可从原版和导入库同时选。独立文件按编号和动作名称自动命名。')
        self.pick=button('选择动作',self.choose);row.addWidget(self.mode,1);row.addWidget(self.pick);form.addRow('导出内容',row)
        self.trim=W.QWidget();h=horizontal(self.trim)
        self.a=W.QDoubleSpinBox();self.b=W.QDoubleSpinBox()
        for txt,w in [('从',self.a),('到',self.b)]:
            w.setDecimals(3);w.setSingleStep(.1);w.setRange(0,3600);w.setSuffix(' 秒');w.wheelEvent=lambda e:e.ignore()
            h.addWidget(label(txt));h.addWidget(w)
        self.b.setSpecialValueText('结束');self.b.setToolTip('结束时间填 0 会保留到动作结尾。')
        h.addWidget(button('完整动作',lambda:(self.a.setValue(0),self.b.setValue(0))))
        form.addRow('',self.trim)
        h=horizontal()
        enabled=not c.library or c.library.setting('r5_ik','1')!='0'
        self.ik=check('IK 控制器','手环、脚框、肘膝菱形和腰环。四肢的 IK / FK 可分别切换。下次记住你的选择。',enabled)
        self.tweaks=check('独立修正层','将手工修改与锁定的原动作分开。修正层的影响设为 0 可查看原动作。')
        self.music=check('音乐','内嵌已启用的配套音频。');self.camera=check('镜头','导出已启用的 XCP 或 VMD 镜头，保留动作设置里的调整。')
        for b in (self.ik,self.tweaks,self.music,self.camera):h.addWidget(b)
        h.addStretch();form.addRow('可编辑项',h)
        self.desc=note('');self.desc.setMinimumWidth(360);form.addRow('',self.desc)
        self.mode.currentIndexChanged.connect(self.refresh);self.ik.toggled.connect(self.refresh);self.refresh()
    def refresh(self,*_):
        mode=self.mode.currentIndex()
        self.pick.setVisible(mode>=2);self.pick.setText(f'选择动作  ·  {len(self.selected)}')
        self.trim.setVisible(mode==1);self.music.setEnabled(mode!=0);self.camera.setEnabled(mode!=0)
        self.desc.setText(['只保存此刻的姿势。打开后可在姿态模式用 G 拖动手环和脚框。' if self.ik.isChecked() else '只保存此刻的姿势，使用原生骨骼。',
                           '按每秒 30 帧生成关键帧。起点和终点保持默认即可导出完整动作。',
                           '每段都是独立的原动作。请在 Blender 的非线性动画编辑器切换。',
                           '选择保存位置后自动添加序号和动作名。批量导出不会覆盖已有文件。'][mode])
    def choose(self):
        def loaded(rows):
            if self.dialog not in self.c.dialogs:return
            self.pick.setEnabled(True);self.refresh()
            d=Pick(self,rows,self.selected)
            if d.exec():self.selected=d.selected;self.refresh()
        self.pick.setEnabled(False);self.pick.setText('正在读取…')
        if not self.c.submit(self.c.engine.emote_catalog,loaded):
            self.pick.setEnabled(True);self.refresh()
    def values(self):
        mode=self.mode.currentIndex()
        ids=self.selected[:] if mode>=2 else [self.current] if mode==1 and self.current else []
        if mode and not ids:raise ValueError('请先选择要导出的动作。')
        if mode==1 and self.b.value() and self.a.value()>=self.b.value():raise ValueError('开始时间应早于结束时间。')
        return dict(ik=self.ik.isChecked(),tweaks=self.tweaks.isChecked(),batch=mode==3,takes=ids,
            camera=self.camera.isChecked(),music=self.music.isChecked(),
            from_sec=self.a.value()if mode==1 else 0.,to_sec=self.b.value()if mode==1 else 0.)
