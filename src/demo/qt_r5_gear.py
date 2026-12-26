"""A separate wardrobe for local assets. Slot choices are immutable snapshots."""
from copy import deepcopy
from r5_widgets import W,C,G,label,button,vertical,horizontal,combo,check,note,scroll,import_assets,edit_fields,warn,store,KINDS,Options
from r5_gear import choose_fit
from r5_body_labels import labels_for,search_example
import qt_r5_pen as links
import r5_layers as layers

def entry(c,kind):
    if not c.ready or c.closing:return
    d=next((x for x in c.dialogs if isinstance(x,Wardrobe)),None)
    if d is None:
        d=Wardrobe(c,kind)
        return c.show_dialog(d,near_cursor=True)
    d.select_category(kind);d.show();d.raise_();return d

def accept_styles(client):
    # A failed trial must not become the new saved choice for the next attempt.
    pending=getattr(client,'pending_mod_styles',{})
    if not pending or client.dirty:return
    client.pending_mod_styles={}
    for (kind,uid),(row,choice) in pending.items():
        worn=(layers.active(client.good.get('body_mod')) if kind in ('body','addon') else
              [part.get('mod') for part in client.good['equipment'].values()])
        if choice not in worn:continue
        try:
            fresh=store.get(uid)
            if fresh['settings']!=choice['settings']:
                fresh['settings']=dict(choice['settings'])
                store.update(fresh)
            row['settings']=dict(choice['settings'])
            # An immediate "save preset" must see the revision just committed.
            if row.get('pen'):row['revision']=fresh['revision']
        except (OSError,ValueError) as exc:
            for dialog in client.dialogs:
                if isinstance(dialog,Wardrobe):dialog.say('试穿成功，但款式设置没有保存。'+str(exc))

def display_item(choice,item):
    if choice.get('mod'):
        try:r=store.get(choice['mod']['id'])
        except (OSError,ValueError):return dict(item,name='找不到本地 MOD')
        origin='基础衣物（空装备栏）' if choice['item_id'] is None else item.get('name','原版')+' #'+str(choice['item_id'])
        return dict(item,name='MOD · '+r['name'],tags=[origin,r.get('author','')])
    return item

class Categories(W.QTabBar):
    def __init__(self):
        super().__init__()
        self.setExpanding(True);self.setDrawBase(False);self.setUsesScrollButtons(False)
        self.setSizePolicy(W.QSizePolicy.Expanding,W.QSizePolicy.Fixed)
        self.setStyleSheet('QTabBar::tab{color:#ced8e7;background:#171e2a;border:1px solid #303b50;'
                           'border-radius:6px;margin-right:2px;padding:7px 2px;}'
                           'QTabBar::tab:hover{border-color:#60897f;}'
                           'QTabBar::tab:selected{background:#244542;border-color:#51958a;color:#a9eee2;}')
        for name in ('gear','body','addon'):
            pos=self.addTab(KINDS[name]);self.setTabData(pos,name)
            self.setTabToolTip(pos,{'gear':'试穿服装和基础衣物','body':'选择主体模型和皮肤','addon':'把材质或比例扩展叠加到当前体型'}[name])
    def findData(self,kind):
        return next((i for i in range(self.count()) if self.tabData(i)==kind),-1)
    def currentData(self):
        return self.tabData(self.currentIndex())

class Wardrobe(W.QDialog):
    live_preview=True
    def __init__(self,c,kind):
        super().__init__(c.window);self.c=c;self.row=None;self.busy=False;self.rows={}
        self.setWindowTitle('本地资源 · 幻化柜');self.setMinimumSize(412,530)
        self.resize(500,min(786,c.window.screen().availableGeometry().height()-55))
        self.before=(deepcopy(c.state['equipment']),deepcopy(c.state.get('body_mod')),deepcopy(c.hidden_equipment),c.state.get('head_visible',True))
        q=vertical(self,16,9);bar=horizontal(spacing=6)
        self.mode=Categories()
        self.mode.setCurrentIndex(self.mode.findData(kind));bar.addWidget(self.mode,1)
        for t,flag in [('导入文件',False),('导入文件夹',True)]:
            b=button(t,lambda f=flag:import_assets(self,c,self.kind,f,self.reload),primary=not flag)
            b.setToolTip('导入 PMP、TTMP、TTMP2、ZIP 或解压文件夹。复制到本机，不会修改游戏。');bar.addWidget(b)
        q.addLayout(bar)
        links.controls(self,q)
        self.quick=W.QWidget();bar=horizontal(self.quick,0,9)
        bar.addWidget(label('当前体型','Muted'));self.body_choice=combo();bar.addWidget(self.body_choice,1)
        self.body_choice.setAccessibleName('切换当前体型')
        self.body_choice.activated.connect(self.quick_body)
        q.addWidget(self.quick);bar=horizontal()
        self.query=W.QLineEdit();self.query.setClearButtonEnabled(True);self.query.setPlaceholderText('搜索名称、作者、原版装备或编号')
        bar.addWidget(self.query,1);self.star=check('只看收藏','显示带星标的本地资源',False);bar.addWidget(self.star)
        q.addLayout(bar);self.split=W.QSplitter(C.Qt.Vertical);q.addWidget(self.split,1)
        self.list=W.QListWidget();self.list.setStyleSheet('QListWidget::item{padding:7px;} QListWidget::item:selected{background:#2e4c48;color:#b8eee2;}')
        self.list.setMinimumHeight(60);self.split.addWidget(self.list)
        box=W.QWidget();self.details=vertical(box,0,7);self.split.addWidget(box);self.split.setChildrenCollapsible(False)
        self.title=label('','Title');self.title.setMinimumWidth(0);self.title.setTextFormat(C.Qt.PlainText)
        self.title.setWordWrap(True);self.title.setMaximumHeight(52)
        self.title.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Preferred)
        tools=horizontal(spacing=5);tools.addWidget(self.title,1)
        self.fav=button('☆',self.toggle_star);self.fav.setToolTip('收藏此资源');tools.addWidget(self.fav)
        self.remove_button=button('移除',self.remove,ghost=True)
        tools.addWidget(button('资料',self.edit));tools.addWidget(self.remove_button);self.details.addLayout(tools)
        self.by=note('');self.by.setMaximumHeight(42);self.details.addWidget(self.by)
        self.part_bar=W.QWidget();bar=horizontal(self.part_bar,0,5);self.piece=combo();self.base=combo()
        self.piece.setToolTip('选择需要试穿的部位。有多个同部位款式时，整套使用当前选中款和其余部位的第一件。')
        self.base.setToolTip('此包替换的原版装备。选择同模型的不同颜色或编号。')
        bar.addWidget(self.piece,2);bar.addWidget(self.base,3);self.details.addWidget(self.part_bar)
        self.part_hint=note('');self.part_hint.hide();self.details.addWidget(self.part_hint)
        self.styles=W.QWidget();sty=vertical(self.styles,0,6);bar=horizontal(spacing=5)
        self.saved=combo();bar.addWidget(self.saved,1)
        bar.addWidget(button('存为预设',self.save_style));bar.addWidget(button('删除预设',self.drop_style,ghost=True))
        sty.addLayout(bar);self.filter=W.QLineEdit();self.filter.setPlaceholderText('搜索款式选项，例如 SFW、鳞片、Bibo');self.filter.setClearButtonEnabled(True)
        sty.addWidget(self.filter);self.scroll=scroll();self.scroll.setMinimumHeight(55);sty.addWidget(self.scroll,1)
        self.details.addWidget(self.styles,1)
        self.auto=check('优先匹配当前体型','按作者给款式起的名字匹配。不会自动改变网格。手动修改后自动让位给手选款式。')
        self.details.addWidget(self.auto)
        self.space=W.QWidget();no_options=vertical(self.space,2,6)
        no_options.addWidget(label('包内说明','Muted'))
        self.description=note('');self.description.setMaximumHeight(97)
        no_options.addWidget(self.description);no_options.addStretch()
        self.details.addWidget(self.space,1)
        self.after_preview=None
        self.feedback=note('');self.feedback.setTextFormat(C.Qt.PlainText);self.feedback.setMaximumHeight(94);q.addWidget(self.feedback)
        self.apply_button=button('整套试穿',lambda:self.apply(True),primary=True)
        self.one=button('单件试穿',lambda:self.apply(False));self.default=button('还原原版',self.restore)
        self.default.setToolTip('将该包的已穿部位换回对应的原版，保留染色。在体型选择中切回原版体型。')
        self.undo=button('撤销试穿',self.revert,ghost=True);self.undo.setToolTip('恢复打开窗口时的衣服、染色和身体。')
        bar=horizontal(spacing=5)
        for b in (self.apply_button,self.one,self.default,self.undo):bar.addWidget(b)
        q.addLayout(bar);self.split.setSizes([185,355])
        self.mode.currentChanged.connect(self.switch)
        self.query.textChanged.connect(self.populate);self.star.toggled.connect(self.populate)
        self.list.currentItemChanged.connect(self.select);self.piece.currentIndexChanged.connect(self.part_changed)
        self.base.activated.connect(self.base_changed);self.saved.activated.connect(self.load_style)
        self.filter.textChanged.connect(lambda s:self.options.search(s) if hasattr(self,'options') else None)
        self.auto.toggled.connect(self.match);self.reload()
    @property
    def kind(self):return self.mode.currentData()
    def select_category(self,kind):
        self.mode.setCurrentIndex(self.mode.findData(kind))
    def switch(self,*_):
        with C.QSignalBlocker(self.query),C.QSignalBlocker(self.star):
            self.query.clear();self.star.setChecked(False)
        self.reload()
    def sync_body(self):
        body=layers.current(self.c.state) or {}
        index=self.body_choice.findData(body.get('id')) if body else 0
        if index<0:
            self.body_choice.addItem('原体型条目不可用，请重选',body.get('id'))
            index=self.body_choice.count()-1
        self.body_choice.setCurrentIndex(index)
        self.body_choice.setToolTip(self.body_choice.currentText()+' · 可到「体型选择」调整皮肤和款式')
        if self.kind in ('body','addon') and self.row:self.show_info()
    def quick_body(self,index):
        if index<0 or not self.c.ready or self.c.closing:return
        uid=self.body_choice.itemData(index)
        prior=layers.current(self.c.state) or {}
        if uid==prior.get('id'):return
        before=self.c.outfit_snapshot()
        if uid is None:layers.set_body(self.c.state,None)
        else:
            try:row=store.get(uid)
            except (ValueError,OSError) as exc:
                self.sync_body();self.say(str(exc));return
            layers.set_body(self.c.state,store.selection(row))
        if self.row and self.auto.isChecked() and not any(self.used()):self.match()
        self.refresh(before,'体型已切换，已保留穿着的服装。')
    def show_info(self):
        r=self.row
        if not r:return
        details=[r.get('author') or '作者未标注','Pen · 只读关联' if r.get('pen') else r['format']]
        if r.get('version'):details.append('v'+r['version'].lstrip('vV'))
        if self.kind=='body' and (self.c.good.get('body_mod') or {}).get('id')==r['id']:details.append('当前体型')
        if self.kind=='addon':
            if any(self.used()):details.append('已启用')
            self.default.setEnabled(any(self.used()))
        details.append('本地编号 '+str(r['id']))
        self.by.setText('  ·  '.join(details))
    def reload(self,preferred=None):
        rows=store.entries(brief=True)
        links.counts(self,rows)
        self.rows={r['id']:r for r in rows if self.kind in layers.tabs(r)}
        self.quick.setVisible(self.kind in ('gear','addon'))
        self.body_choice.clear();self.body_choice.addItem('原版体型',None)
        for r in rows:
            if 'body' in layers.tabs(r):self.body_choice.addItem(('Pen · ' if r.get('pen') else '')+r['name'],r['id'])
        self.sync_body()
        self.query.setPlaceholderText({'gear':'搜索名称、作者、原版装备或编号','body':'搜索体型名称或作者','addon':'搜索扩展、作者或本地编号'}[self.kind])
        if preferred is not None:
            with C.QSignalBlocker(self.query),C.QSignalBlocker(self.star):
                self.query.clear();self.star.setChecked(False)
        elif self.kind=='body':preferred=(layers.current(self.c.state) or {}).get('id')
        self.populate(preferred=preferred)
    def populate(self,*_,preferred=None):
        self.list.blockSignals(True);self.list.clear();key=self.query.text().strip().casefold()
        target=preferred or (self.row or {}).get('id');index=0
        for uid,r in self.rows.items():
            bases=[x['name']+(' '+str(x['item_id']) if x['item_id'] else '') for p in r['parts']for x in p['items']]
            link=r.get('pen') or {}
            if key not in ' '.join([r['name'],r['author'],str(uid),('Pen '+link['folder'] if link else ''),*bases]).casefold() or self.star.isChecked() and not r.get('star'):continue
            parts=' · '.join(dict.fromkeys(store.LABELS[p['slot']]for p in r['parts']))if self.kind=='gear' else str(r['pen_brief'] if 'pen_brief' in r else len(r['groups']))+' 组选项'
            if uid==target:index=self.list.count()
            marker=('Pen 异常 · ' if link.get('error') else 'Pen · ') if link else ''
            if self.kind=='gear' and 'base' in r.get('facets',()):marker+='基础衣物 · '
            if self.kind=='addon':
                marker+='与'.join(label for key,label in (('material','材质'),('scale','比例')) if key in r.get('facets',()))+' · '
                if any(x['id']==uid for x in layers.active(self.c.state.get('body_mod'))):marker='已启用 · '+marker
            it=W.QListWidgetItem(('★ 'if r.get('star')else '')+marker+r['name']+'    ·    '+parts)
            it.setData(C.Qt.UserRole,uid);it.setToolTip(r['name']+'\n'+r['author']+' · '+r['format']+'\n'+(link['folder']+'\n' if link else '')+r['description'][:500]);self.list.addItem(it)
        self.list.blockSignals(False)
        if self.list.count():self.list.setCurrentRow(index)
        else:self.select(None)
    def select(self,item,*_):
        self.busy=True;self.row=r=self.rows.get(item.data(C.Qt.UserRole)) if item else None;gear=self.kind=='gear'
        if r and 'pen_brief' in r:
            try:
                self.row=r=store.get(r['id'])
                self.rows[r['id']]=r
            except (OSError,ValueError):
                self.row=r=None
        self.split.widget(1).setVisible(bool(r))
        self.apply_button.setEnabled(bool(r));self.apply_button.setText('整套试穿' if gear else '应用体型')
        self.default.setEnabled(bool(r) or not gear);self.one.setVisible(gear and bool(r))
        self.default.setText('还原原版' if gear else '还原原版体型')
        if self.kind=='addon':
            self.apply_button.setText('叠加扩展')
            self.default.setText('停用扩展')
            self.default.setEnabled(bool(r) and any(self.used()))
            self.default.setToolTip('仅停用选中的扩展，保留主体和其他扩展。')
        else:self.default.setToolTip('还原对应的原版，其他已启用的扩展保留。')
        self.part_bar.setVisible(gear);self.part_hint.hide();self.auto.setVisible(gear)
        if not r:
            self.busy=False;self.say('暂无匹配项。可拖入 Pen 目录、导入 MOD 包或调整筛选。');return
        self.remove_button.setText('取消关联' if r.get('pen') else '移除')
        self.title.setText(r['name']);self.title.setToolTip((r['pen']['folder']+'\n' if r.get('pen') else '')+r['description'][:1200])
        self.fav.setText('★' if r.get('star') else '☆')
        self.show_info()
        self.piece.clear();self.shown_parts=[]
        active=next(iter(self.used()),None)
        self.cfg=dict((active or r).get('settings',{}))
        self.auto.setChecked(not active)
        self.space.setVisible(not r['groups']);self.styles.setVisible(bool(r['groups']));self.filter.setVisible(len(r['groups'])>4)
        description=' '.join(r.get('description','').split()) or '这个包使用固定款式，无需再选其他选项。'
        self.description.setToolTip(description)
        self.description.setText(description if len(description)<=140 else description[:138]+'…')
        self.filter.clear();self.preset_names();self.busy=False
        self.match()
    def used(self):
        if not self.row:return
        if self.kind=='gear':values=[v.get('mod')for v in self.c.state['equipment'].values()]
        else:values=layers.active(self.c.state.get('body_mod'))
        for v in values:
            if v and v['id']==self.row['id']:yield v
    def say(self,s):
        self.feedback.setText(s);self.feedback.setToolTip(s)
        # The dialog splitter can otherwise squeeze wrapped feedback to
        # just one line after a fast asynchronous preview.
        height=self.feedback.heightForWidth(max(220,self.feedback.width()))
        self.feedback.setMinimumHeight(max(0,min(self.feedback.maximumHeight(),height)))
    def refresh_parts(self):
        if self.kind!='gear':return True
        r=self.row
        previous=self.piece.currentData()
        self.shown_parts=[]
        warning=''
        try:self.shown_parts=store.active_parts(r,self.cfg)
        except (ValueError,IndexError,KeyError,TypeError):
            warning='无法读取当前款式。请切换到「包内默认」，再重新选择。'
        with C.QSignalBlocker(self.piece):
            self.piece.clear()
            for p in self.shown_parts:
                name=store.LABELS[p['slot']]+('  e%04d'%p['model'] if p['model'] else '')
                self.piece.addItem(name,str(p['model'])+'/'+p['slot'])
            if previous:self.piece.setCurrentIndex(max(0,self.piece.findData(previous)))
        self.part_changed()
        self.part_bar.setVisible(bool(self.shown_parts))
        allow_manual=not r['parts']
        if not allow_manual and not self.shown_parts and not warning:
            targets=store.asset_parts(store.resources(r,self.cfg)[0])
            if targets:
                names='、'.join(f'{store.LABELS[s]} e{m:04}' for m,s in targets[:3])
                warning=f'当前款式替换的「{names}」在装备表里找不到对应物品。请切换其他款式。'
            else:
                warning='当前款式未启用装备。请先勾选含服装的选项，同一装备建议一次只选一种替换。'
        self.one.setText('指定编号' if allow_manual else '单件试穿')
        for b in (self.apply_button,self.one):
            b.setEnabled(not warning)
            b.setToolTip(warning)
        self.part_hint.setVisible(bool(warning))
        self.part_hint.setText(warning)
        if warning:self.say(warning)
        return not warning

    def part_changed(self,*_):
        self.base.clear()
        if not self.row or self.piece.currentIndex()<0:return
        p=self.shown_parts[self.piece.currentIndex()]
        self.base.setEnabled(bool(p['model']))
        self.base.setToolTip('选择同模型的不同颜色或编号。' if p['model'] else '基础衣物不需要原版编号。试穿时换下该栏装备，保留当前体型。')
        for x in p['items']:
            name=x['name']+(' · '+str(x['item_id']) if x['item_id'] is not None else '')
            self.base.addItem(name,x['item_id'])
        self.base.setCurrentIndex(max(0,self.base.findData(p['chosen'])))
    def base_changed(self,*_):
        if self.piece.currentIndex()<0 or not self.base.isEnabled():return
        p=self.shown_parts[self.piece.currentIndex()];p['chosen']=self.base.currentData();store.update(self.row)
    def preset_names(self,chosen=''):
        self.saved.clear();self.saved.addItem('已选款式',None);self.saved.addItem('包内默认',False)
        for n in self.row.get('presets',{}):self.saved.addItem(n,n)
        if chosen:self.saved.setCurrentIndex(self.saved.findText(chosen))
    def save_style(self):
        name,ok=W.QInputDialog.getText(self,'保存款式','预设名（仅保存此包的选项）')
        name=name.strip()[:60]
        if not ok or not name:return
        ps=self.row.setdefault('presets',{})
        if name in ps and W.QMessageBox.question(self,'同名预设','覆盖已有的同名预设？')!=W.QMessageBox.Yes:return
        ps[name]=dict(self.cfg);self.row['settings']=dict(self.cfg);store.update(self.row);self.preset_names(name)
        self.say('已保存款式。整套搭配请在主窗口点「保存模版」。')
    def drop_style(self):
        name=self.saved.currentData()
        if not name:return self.say('先选中一个你保存的预设。')
        if W.QMessageBox.question(self,'删除预设','删除「'+name+'」？')!=W.QMessageBox.Yes:return
        del self.row['presets'][name];store.update(self.row);self.preset_names()
    def load_style(self,*_):
        name=self.saved.currentData()
        self.cfg=dict(self.row['settings'] if name is None else self.row['presets'][name] if name else {})
        self.redraw();self.changed(self.cfg,False)
    def redraw(self):
        labels=labels_for(self.row) if self.kind=='body' else layers.labels(self.row) if self.kind=='addon' else None
        if self.kind=='gear' and 'base' in self.row.get('facets',()):
            labels={'New Group':('衣物款式',{'New Option':'默认款式'},'基础衣物')}
        if self.kind=='gear' and any(g.get('name')=='Merges' and g['multi'] for g in self.row['groups']):
            labels={'Merges':('替换款式（按需勾选）',{},'替换款式')}
        self.filter.setPlaceholderText('搜索部族或款式，例如 晨曦、猫魅族、Raen' if self.kind=='addon' else search_example(labels))
        self.options=Options(self.row,self.cfg,self.changed,labels=labels)
        self.scroll.setWidget(self.options);self.options.search(self.filter.text())
    def match(self,*_):
        if not self.row or self.busy:return
        r=self.row;msg=''
        if self.kind=='gear':
            try:cfg,msg=choose_fit(r,self.c.state.get('body_mod'))
            except ValueError as e:msg=str(e);cfg=r['settings']
            if self.auto.isChecked():self.cfg=dict(cfg)
            text='整套试穿会保留其他部位。穿上后，可在右侧染色，在这里实时更换款式。'
            if 'base' in r.get('facets',()):
                text='请先选配套体型。试穿会换下对应部位的装备，保留体型和扩展。'
            elif 'addon' in layers.tabs(r):
                text='这里试穿包内的装备。材质或比例请切到「体型扩展」，点「叠加扩展」。'
            elif 'body' in r['kinds']:
                text='这里试穿包内的装备。要应用皮肤，请先切到「体型选择」，选择同一个包并点「应用体型」。'
        elif self.kind=='addon':
            text=layers.hint(r)
        else:text='衣服可能自带身体网格。换体型后请检查腰线、手腕和领口，优先选有同名适配的服装。'
        if r.get('pen',{}).get('error'):
            msg=r['pen']['error']+' 请刷新关联，或从「管理」重新定位。'
        if self.kind=='addon' and any(self.used()):
            messages=(getattr(getattr(self.c,'engine',None),'last',None) or {}).get('notices',())
            msg=msg or next((x for x in messages if r['name'] in x),None)
        self.say(msg or ' '.join(r.get('notes',[])) or text)
        self.redraw();self.refresh_parts()
        if _ and self.auto.isChecked():self.changed(self.cfg,False,True)
    def changed(self,cfg,reset=True,matched=False):
        self.cfg=dict(cfg)
        if reset:self.saved.setCurrentIndex(0)
        if not matched:
            self.auto.blockSignals(True);self.auto.setChecked(False);self.auto.blockSignals(False)
        if not self.refresh_parts():return
        if not any(self.used()):return self.say('已选款式，点「叠加扩展」应用到当前体型。' if self.kind=='addon' else '已选款式，点下方按钮试穿。')
        before=self.c.outfit_snapshot()
        v=store.selection(self.row,cfg)
        if self.kind in ('body','addon'):
            layers.set_body(self.c.state,v,layer=self.kind=='addon')
            if self.kind=='addon':
                if not hasattr(self.c,'pending_mod_styles'):self.c.pending_mod_styles={}
                self.c.pending_mod_styles[self.kind,v['id']]=(self.row,v)
        else:
            worn=[(slot,x) for slot,x in self.c.state['equipment'].items() if x.get('mod',{}).get('id')==v['id']]
            # A new style may target different equipment. Do not preview it on
            # the previous model or implicitly replace unrelated clothing.
            if any(not any(p['slot']==slot and any(t['item_id']==x['item_id'] for t in p['items'])
                           for p in self.shown_parts) for slot,x in worn):
                return self.say('此款式对应的装备已改变。点「整套试穿」切换，或选择部位后点「单件试穿」。')
            for _,x in worn:x['mod']=deepcopy(v)
        self.refresh(before,'已更新款式。可存为预设，或用「保存模版」记录全套搭配。')
    def refresh(self,before,s):
        if self.c.state.get('preview_mode','character')!='character':self.c.set_preview_mode('character')
        self.c.finish_outfit_change(before)
        self.after_preview=(self.kind,(self.row or {}).get('id'),s)
        self.say('正在更新预览…')
    def preview_finished(self):
        if self.after_preview:
            kind,uid,text=self.after_preview
            self.after_preview=None
            if kind==self.kind and uid==(self.row or {}).get('id'):
                if self.kind=='addon' and self.row:
                    self.sync_body()
                    messages=(getattr(getattr(self.c,'engine',None),'last',None) or {}).get('notices',())
                    detail=next((x for x in messages if self.row['name'] in x),None)
                    if detail:text=detail
                self.say(text)
        if self.kind=='addon':
            active={s['id'] for s in layers.active(self.c.state.get('body_mod'))}
            for index in range(self.list.count()):
                item=self.list.item(index)
                tag='已启用 · '
                start=tag if item.data(C.Qt.UserRole) in active else ''
                star='★ ' if item.text().startswith('★ ') else ''
                item.setText(star+start+item.text().removeprefix(star).removeprefix(tag))
            if self.row:self.show_info()
    def manual(self):
        from app import equipment_rows
        val,ok=W.QInputDialog.getInt(self,'指定原版装备','输入原版对应的物品编号',1,1,1000000)
        if not ok:return
        for slot in store.LABELS:
            items=equipment_rows(slot,str(val),library=self.c.library)['items']
            item=next((x for x in items if x['item_id']==val),None)
            if item:
                self.row['parts'].append(dict(slot=slot,model=item['model_set'],chosen=val,items=[{k:item[k]for k in ('name','item_id','dye_count')}]))
                store.update(self.row);self.select(self.list.currentItem());return
        self.say('找不到对应物品。请输入头部、上装、手部、下装或鞋子的原版编号。')
    def apply(self,whole):
        if not self.c.ready or not self.row:return
        if self.row.get('pen',{}).get('error'):
            return self.say('关联暂时不可用。请点「刷新关联」或在「管理」中重新定位源目录。')
        before=self.c.outfit_snapshot()
        r=self.row;v=store.selection(r,self.cfg);msg=''
        if self.kind=='addon':
            try:layers.set_body(self.c.state,v,layer=True,first=True)
            except ValueError as exc:return self.say(str(exc))
            msg='已叠加「'+r['name']+'」。遇到同一路径时此扩展优先。'
        elif self.kind=='body':
            layers.set_body(self.c.state,v)
            for x in self.c.state['equipment'].values():
                if not x.get('mod'):continue
                try:
                    old=store.get(x['mod']['id'])
                    cfg,warning=choose_fit(dict(old,settings=x['mod']['settings']),v)
                    if warning:msg=warning
                    elif cfg!=x['mod']['settings']:msg='当前衣服含适配款，请到 MOD 衣柜勾选「优先匹配当前体型」。'
                except ValueError:pass
        else:
            if not r['parts']:return self.manual()
            if not self.refresh_parts() or self.piece.currentIndex()<0:return
            selected=self.shown_parts[self.piece.currentIndex()]
            parts=[selected]+(self.shown_parts if whole else [])
            if whole:
                # Only remove overrides belonging to this same MOD when its
                # updated style drops a slot. Keep the underlying game item.
                for x in (*self.c.state['equipment'].values(),*self.c.hidden_equipment.values()):
                    if x.get('mod',{}).get('id')==r['id']:x.pop('mod',None)
            taken=set()
            for p in parts:
                slot=p['slot']
                if slot in taken:continue
                item=next((x for x in p['items']if x['item_id']==p['chosen']),p['items'][0])
                choice=self.c.equipment_choice(slot,item);choice['mod']=deepcopy(v)
                self.c.state['equipment'][slot]=choice;self.c.hidden_equipment.pop(slot,None)
                if slot=='Head':self.c.state['head_visible']=True
                taken.add(slot)
            _,msg=choose_fit(dict(r,settings=self.cfg),self.c.state.get('body_mod'))
            if not msg and 'base' in r.get('facets',()):
                msg=('已试穿整套' if whole else '已试穿'+store.LABELS[selected['slot']])+'。体型和扩展已保留。'
        if not hasattr(self.c,'pending_mod_styles'):self.c.pending_mod_styles={}
        self.c.pending_mod_styles[self.kind,r['id']]=(r,v)
        if not msg and self.kind=='body':msg='已应用 '+r['name']+'。可切到「MOD 衣柜」试穿衣物。'
        self.refresh(before,msg or ('已试穿 '+r['name']+'。可继续搭配原版装备。'))
    def restore(self):
        before=self.c.outfit_snapshot()
        if self.kind=='body':layers.set_body(self.c.state,None)
        elif self.kind=='addon' and self.row:
            layers.set_body(self.c.state,None,layer=True,remove=self.row['id'])
            return self.refresh(before,'已停用该扩展，保留主体和其他扩展。')
        elif self.row:
            for v in (*self.c.state['equipment'].values(),*self.c.hidden_equipment.values()):
                if v.get('mod',{}).get('id')==self.row['id']:v.pop('mod',None)
        if self.kind=='gear' and self.row and 'base' in self.row.get('facets',()):
            return self.refresh(before,'已移除所选衣物，保留当前体型和扩展。')
        self.refresh(before,'已切回对应的原版。')
    def revert(self):
        before=self.c.outfit_snapshot()
        eq,b,h,head=deepcopy(self.before);self.c.state['head_visible']=head;self.c.state['equipment']=eq;self.c.hidden_equipment=h
        if b:self.c.state['body_mod']=b
        else:self.c.state.pop('body_mod',None)
        self.refresh(before,'已恢复打开窗口时的搭配。')
    def edit(self):
        if self.row and edit_fields(self,self.row):self.reload(self.row['id']);self.c.update_outfit()
    def toggle_star(self):
        if not self.row:return
        self.row['star']=not self.row.get('star');store.update(self.row);self.reload()
    def remove(self):
        if not self.row:return
        uid=self.row['id'];c=self.c
        def refers(obj):
            return bool(obj and obj.get('id') and any(v['id']==uid for v in layers.active(obj)))
        if any(refers(v.get('mod'))for v in [*c.state['equipment'].values(),*c.hidden_equipment.values(),*self.before[0].values(),*self.before[2].values()]) or refers(c.state.get('body_mod')) or refers(self.before[1]) or refers(c.state.get('emote')):
            return self.say('此包正在使用。切回原版后重新打开本窗口，再移除。')
        title,text=('取消关联','从幻化柜隐藏该关联？源文件和游戏设置会保留。以后可重新拖入此 MOD 的单独文件夹恢复。') if self.row.get('pen') else ('移到本地回收站','原文件会保留。依赖这份资源的本地模版将无法还原。继续移除？')
        if W.QMessageBox.question(self,title,text,W.QMessageBox.Yes|W.QMessageBox.No,W.QMessageBox.No)!=W.QMessageBox.Yes:return
        store.remove(uid);self.reload()
