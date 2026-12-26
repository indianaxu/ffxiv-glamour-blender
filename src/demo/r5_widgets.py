"""Common Qt controls for the private offline library."""
from pathlib import Path
from ui.qt_theme import W,C,G,button,label,horizontal,vertical,ComboBox
import r5_store as store

from r5_layers import tabs
KINDS={'gear':'MOD 衣柜','body':'体型选择','addon':'体型扩展','motion':'动作库'}
def note(s):
    w=label(s,'Muted');w.setWordWrap(True);w.setTextFormat(C.Qt.PlainText)
    w.setTextInteractionFlags(C.Qt.TextSelectableByMouse)
    return w

def check(text,hint,on=True):
    b=W.QCheckBox(text);b.setChecked(on);b.setToolTip(hint);return b

def warn(parent,exc):
    w=W.QMessageBox(parent);w.setIcon(W.QMessageBox.Warning);w.setWindowTitle('幻化柜')
    w.setTextFormat(C.Qt.PlainText);w.setText(str(exc)[:1200]);w.exec()

def combo():
    c=ComboBox();c.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
    c.setMinimumContentsLength(8);c.setSizePolicy(W.QSizePolicy.Expanding,W.QSizePolicy.Fixed)
    return c

def scroll(parent=None):
    w=W.QScrollArea(parent);w.setWidgetResizable(True);w.setFrameShape(W.QFrame.NoFrame)
    w.setHorizontalScrollBarPolicy(C.Qt.ScrollBarAlwaysOff)
    return w

def edit_fields(parent,row,*,persist=True):
    d=W.QDialog(parent);d.setWindowTitle('编辑本地资料');d.resize(420,320);q=vertical(d,16)
    name=W.QLineEdit(row['name']);name.setMaxLength(160)
    author=W.QLineEdit(row['author']);author.setMaxLength(150)
    desc=W.QPlainTextEdit();desc.setPlainText(row['description'])
    for t,w in [('显示名称',name),('原作者',author),('说明与备注',desc)]:q.addWidget(label(t,'Muted'));q.addWidget(w)
    q.addWidget(button('保存资料',d.accept,primary=True))
    if d.exec() and name.text().strip():
        row.update(name=name.text().strip(),author=author.text().strip(),description=desc.toPlainText()[:12000])
        if persist:store.update(row)
        return True
    return False

def import_assets(parent,c,kind,folder,callback):
    c.emote_playback.pause()
    if c.job is not None or c.effect_deferred is not None:
        c.message.set('正在更新预览，请稍后再导入。');return
    directory=c.library.setting('r5_import_dir','') if c.library else ''
    if folder:
        files=[W.QFileDialog.getExistingDirectory(parent,'选择一个完整的配布或 MOD 文件夹',directory)]
    else:
        filt='*.pmp *.ttmp *.ttmp2 *.zip *.rar'
        if kind=='motion':filt='*.vmd *.xcp *.pose *.pap '+filt
        files=W.QFileDialog.getOpenFileNames(parent,'导入到本地资源库',directory,'支持的文件 ('+filt+');;所有文件 (*.*)')[0]
    if not files or not files[0]:return
    if c.library:c.library.set_setting('r5_import_dir',str(Path(files[0]).parent))
    def work():
        ok=[];errors=[];known={r['id'] for r in store.entries()};reused=0
        for f in files:
            try:
                rows=store.import_group(f) if kind=='motion' else store.wardrobe_imports(f)
                for r,error in rows:
                    if error:errors.append(error)
                    else:
                        if r['id'] in known:reused+=1
                        known.add(r['id'])
                        ok.append((r['id'],r['name'],tabs(r)))
            except Exception as exc:errors.append(Path(f).name+' · '+str(exc))
        return ok,errors,reused
    def done(res):
        ok,errors,reused=res
        report=[n+' → '+'、'.join(KINDS[k]for k in ks) for i,n,ks in ok if kind not in ks]
        counts=[]
        if len(ok)>reused:counts.append('已导入 '+str(len(ok)-reused)+' 份资源')
        if reused:counts.append('已复用 '+str(reused)+' 份相同资源')
        if errors:counts.append(str(len(errors))+' 份导入失败')
        msg='，'.join(counts) or '没有可导入的资源'
        c.message.set(msg)
        if parent in c.dialogs:
            if ok:
                target=next((i for i,n,ks in ok if kind in ks),None)
                if target is None and hasattr(parent,'select_category'):
                    destination=next(((k,i) for k in ('body','gear','addon') for i,n,ks in ok if k in ks),None)
                    if destination:
                        dest,target=destination
                        parent.select_category(dest)
                callback(target)
            if hasattr(parent,'say'):
                if errors:parent.say(msg+'。'+errors[0])
                elif report or reused:
                    first=report[:3]
                    if hasattr(parent,'kind') and parent.kind=='addon':first.append('选择款式后点「叠加扩展」。')
                    parent.say(msg+'。'+'。'.join(first))
        if errors:warn(c.window,msg+'\n'+'\n'.join(errors[:10]))
        elif report and not hasattr(parent,'say'):W.QMessageBox.information(c.window,'导入完成',msg+'\n'+'\n'.join(report[:10]))
    if c.submit(work,done):
        c.loading_kind='正在导入和校验资源，大型 TTMP2 可能需要一些时间…' if kind!='motion' else '正在复制与检查本地文件…'
        c.sync_loading()

class Options(W.QWidget):
    """Single selection and bitmask groups. Preserve absent values as package defaults."""
    def __init__(self,row,settings,change,*,labels=None):
        super().__init__();self.cfg=dict(settings);self.change=change
        from r5_body_labels import body_hint
        self._body_texts=[]
        self._body_tips=[]
        def tip(widget,index,group,option=None):
            hint=body_hint(labels,group,option)
            if not hint:return
            source=widget.toolTip() if index is None else widget.itemData(index,C.Qt.ToolTipRole)
            self._body_tips.append((widget,index,source,hint+'\n'+source))
        q=vertical(self,2,8);self.groups=[]
        for i,g in enumerate(row['groups']):
            if not g['options']:continue
            k=str(i);n=self.cfg.get(k,g['default']);name=g['name'] or '选项组 '+str(i+1)
            title,choices,aliases=(labels or {}).get(name,(name,{},''))
            block=W.QWidget();box=vertical(block,1,5)
            t=note(name);t.setToolTip(g.get('desc',''));box.addWidget(t)
            if title!=name:
                t.setToolTip((name+'\n'+g.get('desc','')).rstrip())
                self._body_texts.append((t,None,name,title))
                tip(t,None,name)
            if g['multi']:
                for j,o in enumerate(g['options']):
                    b=check(o['name'],o.get('desc',''),bool(n&(1<<j)))
                    if o['name'] in choices:self._body_texts.append((b,None,o['name'],choices[o['name']]))
                    b.setMinimumWidth(0);b.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Fixed)
                    b.setToolTip(o['name']+'\n'+o.get('desc',''));box.addWidget(b)
                    tip(b,None,name,o['name'])
                    b.toggled.connect(lambda v,k=k,j=j,n=n:self.multi(k,j,n,v))
            else:
                c=combo()
                for j,o in enumerate(g['options']):
                    c.addItem(o['name']);c.setItemData(j,o['name']+'\n'+o.get('desc',''),C.Qt.ToolTipRole)
                    if o['name'] in choices:self._body_texts.append((c,j,o['name'],choices[o['name']]))
                    tip(c,j,name,o['name'])
                c.setCurrentIndex(n);c.setToolTip(c.itemData(n,C.Qt.ToolTipRole) or '')
                c.currentIndexChanged.connect(lambda v,k=k,c=c:self.set_value(k,v,c));box.addWidget(c)
            words=[name,*(o['name'] for o in g['options'])]
            if choices:
                words.extend([title,aliases,*(choices.get(o['name'],'') for o in g['options'])])
            self.groups.append((block,' '.join(words).casefold()))
            q.addWidget(block)
        if not self.groups:q.addWidget(note('这个包只有默认款式。'))
        q.addStretch()
        self._show_language()
    def _show_language(self):
        # Only replace visible strings. Never rebuild a model or change an index.
        if not self._body_texts:return
        from ui.qt_language import english
        original=english()
        for widget,index,source,localized in self._body_texts:
            text=source if original else localized
            if index is None:widget.setText(text)
            else:widget.setItemText(index,text)
        for widget,index,source,localized in self._body_tips:
            text=source if original else localized
            if index is None:
                widget.setToolTip(text)
            else:
                widget.setItemData(index,text,C.Qt.ToolTipRole)
                if widget.currentIndex()==index:widget.setToolTip(text)
    def changeEvent(self,event):
        super().changeEvent(event)
        if event.type()==C.QEvent.Type.LanguageChange and getattr(self,'_body_texts',None):
            self._show_language()
    def search(self,s):
        for w,text in self.groups:w.setVisible(s.strip().casefold() in text)
    def multi(self,k,j,n,v):
        old=self.cfg.get(k,n);self.cfg[k]=old|(1<<j) if v else old&~(1<<j)
        self.change(dict(self.cfg))
    def set_value(self,k,v,c):
        if v<0:return
        self.cfg[k]=v;c.setToolTip(c.itemData(v,C.Qt.ToolTipRole) or '');self.change(dict(self.cfg))

def about(c):
    import app_version,os
    from app_paths import paths
    d=W.QDialog(c.window);d.setWindowTitle('关于幻化柜');d.resize(456,340);q=vertical(d,22,13)
    q.addWidget(label('GLAMOUR DRESSER    /    '+app_version.current_version(),'Eyebrow'))
    q.addWidget(label('幻化柜 · 动作与衣柜','Title'))
    q.addWidget(note(app_version.distribution_label()))
    q.addWidget(label('作者　天河沙夜@伊修加德'))
    q.addWidget(note('原作者　泠雨@沃仙曦染\n原项目　'+app_version.REPOSITORY+'\n导入的服装、体型和动作归各自作者所有。'))
    q.addWidget(note('从左侧导入服装和体型。预览上方的动作库可导入舞蹈、静态姿势和配套音乐。需要调整手脚时，在导出 Blender 时开启 IK。'))
    q.addStretch()
    def read():
        doc=paths().root/'动作与衣柜使用指南.txt'
        if doc.is_file():os.startfile(str(doc))
        else:warn(d,'请将动作与衣柜使用指南.txt 放回幻化柜.exe 旁边。')
    bar=horizontal();bar.addWidget(button('打开使用指南',read,primary=True));bar.addWidget(button('关闭',d.accept));q.addLayout(bar)
    return c.show_dialog(d,near_cursor=True)
