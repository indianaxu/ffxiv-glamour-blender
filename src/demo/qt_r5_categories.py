"""Browse Penumbra sources by game resource targets without modifying them."""
from pathlib import Path
from collections import Counter
from r5_widgets import W,C,button,label,note,vertical,horizontal,combo,warn
import r5_pen as pen
from r5_categories import TITLES,CHANNEL

def _topics(row):
    return ['broken'] if row.get('error') else row['facets']

def _description(r):
    if r.get('error'):return '文件异常，无法使用。'+r['error']
    if r.get('needs_style'):return '需选款式。打开「动作设置」，在包内选项中选一组人物动作并应用。'
    if 'material' in r['facets'] and r.get('hints'):return ' '.join(r['hints'])
    if 'material' in r['facets']:return '材质扩展。先应用兼容的主体模型，再到「体型扩展」选择款式并叠加。'
    if 'scale' in r['facets']:return '比例扩展。在「体型扩展」中叠加，按角色部族与性别自动匹配。'
    if 'base' in r['facets']:return '替换空装备栏的基础衣物。先选配套体型，再到「MOD 衣柜」整套或单件试穿。'
    if 'empty' in r['facets']:return '未找到有效替换映射。请检查原安装目录的 meta.json 或 default_mod.json。'
    if not r.get('id'):return '仅分类。当前版本没有这个功能的独立试用入口，源文件保持原样。'
    if 'motion' in r['facets']:return '已识别人物 PAP。打开「动作库 → 本地导入」后可选择片段。'
    if 'body' in r['facets']:return '含人物身体或皮肤资源。在「体型选择」中应用。'
    return '含人物装备映射。在「MOD 衣柜」中选择部位和款式。'

def _motion(client,uid):
    current=client.emote_playback.dialog
    view=client.emote_playback.open()
    view.filter.setCurrentIndex(4);view.source.setCurrentIndex(0);view.search.clear()
    def locate():
        item=view.visible_items.get(uid)
        if item is None:return False
        view.list.setCurrentItem(item);view.list.scrollToItem(item)
        return True
    if not locate():
        view.pen_focus=uid
        if current is not None:client.emote_playback.load_catalog(view)

class PenCategories(W.QDialog):
    def __init__(self,parent,rows):
        super().__init__(parent)
        self.records=rows;self.selected=None;self.result_target=None
        self.setWindowTitle('Pen 分类 · 只读关联')
        bounds=parent.screen().availableGeometry()
        self.resize(min(750,bounds.width()-48),min(596,bounds.height()-68))
        self.setMinimumSize(490,390)
        q=vertical(self,16,10)
        top=horizontal(spacing=10)
        top.addWidget(label('Pen 分类','Title'))
        self.total=note('');top.addWidget(self.total,1)
        self.roots=combo();self.roots.setMaximumWidth(235)
        self.roots.addItem('全部来源','')
        names=sorted({r['root']for r in rows})
        for root in names:
            self.roots.addItem(Path(root).name or root,root)
            self.roots.setItemData(self.roots.count()-1,root,C.Qt.ToolTipRole)
        self.roots.setVisible(len(names)>1);top.addWidget(self.roots)
        q.addLayout(top)
        self.search=W.QLineEdit();self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText('搜索名称、目录、编号或游戏资源路径')
        q.addWidget(self.search)
        center=horizontal(spacing=10)
        self.types=W.QListWidget();self.types.setFixedWidth(169)
        self.types.setAccessibleName('按资源功能筛选')
        self.items=W.QListWidget();self.items.setAccessibleName('对应的 MOD')
        for w in (self.types,self.items):
            w.setStyleSheet('QListWidget::item { padding:7px 8px; border-radius:4px; } QListWidget::item:selected{background:#304c4a;color:#b8eee2;}')
            w.setHorizontalScrollBarPolicy(C.Qt.ScrollBarAlwaysOff)
            w.setVerticalScrollMode(W.QAbstractItemView.ScrollPerPixel)
            w.setMinimumHeight(95)
        center.addWidget(self.types);center.addWidget(self.items,1)
        q.addLayout(center,1)
        self.description=W.QPlainTextEdit();self.description.setReadOnly(True)
        self.description.setAccessibleName('当前条目的分类依据与使用方法')
        self.description.setFixedHeight(110);q.addWidget(self.description)
        bar=horizontal(spacing=6)
        self.commands={}
        for role,text in [('gear','定位到衣柜'),('body','定位到体型'),('addon','定位到扩展'),('motion','定位到动作库')]:
            b=button(text,lambda k=role:self.goto(k),primary=True)
            self.commands[role]=b;bar.addWidget(b)
        bar.addStretch()
        self.copy=button('复制详情',self.copy_text,ghost=True)
        bar.addWidget(self.copy);bar.addWidget(button('关闭',self.reject))
        q.addLayout(bar)
        self.types.currentItemChanged.connect(self.populate)
        self.items.currentItemChanged.connect(self.show_row)
        self.items.itemDoubleClicked.connect(self.default_target)
        self.search.textChanged.connect(self.reset)
        self.roots.currentIndexChanged.connect(self.reset)
        self.reset()

    def matches(self):
        scope=self.roots.currentData()
        words=self.search.text().casefold().split()
        for r in self.records:
            if scope and scope!=r['root']:continue
            fields=[r['name'],r['folder'],str(r.get('id','')),r.get('error',''),*r.get('examples',{}).values()]
            fields.extend(TITLES[t]for t in _topics(r))
            if r.get('needs_style'):fields.append('需选款式')
            if r.get('riding'):fields.append('骑乘 坐骑 姿势')
            haystack=' '.join(fields).casefold()
            if all(w in haystack for w in words):yield r

    def reset(self,*_):
        prior=self.types.currentItem()
        code=prior.data(C.Qt.UserRole) if prior else 'all'
        self.filtered=list(self.matches())
        counts=Counter(t for r in self.filtered for t in _topics(r))
        counts['style']=sum(bool(r.get('needs_style')) for r in self.filtered)
        counts['riding']=sum(bool(r.get('riding')) for r in self.filtered)
        counts['all']=len(self.filtered)
        linked=sum(bool(r.get('id')and not r.get('error'))for r in self.filtered)
        self.total.setText(f"共 {len(self.filtered)} 个包　已关联 {linked}　异常 {counts['broken']}")
        choices={'all':'全部','style':'需选款式'}
        for k,title in TITLES.items():
            choices[k]=title
            if k=='motion':choices['riding']='　其中 · 骑乘'
        with C.QSignalBlocker(self.types):
            self.types.clear();pos=0
            for k,t in choices.items():
                if k!='all' and not counts[k]:continue
                if k==code:pos=self.types.count()
                item=W.QListWidgetItem(f'{t}   {counts[k]}')
                item.setData(C.Qt.UserRole,k)
                self.types.addItem(item)
            self.types.setCurrentRow(pos)
        self.populate()

    def populate(self,*_):
        kind=self.types.currentItem()
        key=kind.data(C.Qt.UserRole) if kind else 'all'
        self.visible=[]
        with C.QSignalBlocker(self.items):
            self.items.clear()
            for r in self.filtered:
                topics=_topics(r)
                if key=='riding' and not r.get('riding'):continue
                if key=='style' and not r.get('needs_style'):continue
                if key not in ('style','riding','all') and key not in topics:continue
                label=' / '.join(TITLES[t] for t in topics)
                if r.get('riding'):label+=' · 骑乘'
                if r.get('needs_style'):label+=' · 需选款式'
                item=W.QListWidgetItem(label+'　'+r['name'])
                item.setToolTip(r['name']+'\n'+r['folder'])
                self.items.addItem(item)
                self.visible.append(r)
            if self.visible:self.items.setCurrentRow(0)
        self.show_row()

    def show_row(self,*_):
        index=self.items.currentRow()
        r=self.visible[index] if 0<=index<len(self.visible) else None
        self.selected=r
        available=set()
        if r:
            enabled=r.get('id') and not r.get('error')
            if enabled:available={CHANNEL[t] for t in r['facets'] if t in CHANNEL}
            title=r['name']+('　#'+str(r['id']) if enabled else '')
            lines=[title,_description(r),*r.get('hints',())]
            for t,path in r.get('examples',{}).items():
                lines.append(TITLES.get(t,'游戏资源')+'　'+path)
            lines.append('源目录　'+r['folder'])
        elif self.records:lines=['没有匹配的条目。试试其他分类，或清空搜索词。']
        else:lines=['请先关联 Pen 文件夹。已有旧版关联时，请点击「刷新关联」补全分类。']
        self.description.setPlainText('\n'.join(lines))
        self.copy.setEnabled(bool(r))
        for role,b in self.commands.items():
            b.setVisible(role in available)
            b.setEnabled(role in available)

    def copy_text(self):
        if self.selected:W.QApplication.clipboard().setText(self.description.toPlainText())

    def default_target(self,*_):
        roles=[role for role,b in self.commands.items() if b.isEnabled()]
        if len(roles)==1:self.goto(roles[0])

    def goto(self,role):
        if self.selected and self.commands[role].isEnabled():
            self.result_target=(role,self.selected['id'])
            self.accept()

def browse(d):
    try:rows=pen.catalog()
    except (OSError,ValueError) as exc:return warn(d,exc)
    dialog=PenCategories(d,rows)
    dialog.exec()
    if not dialog.result_target:return
    kind,uid=dialog.result_target
    if kind=='motion':_motion(d.c,uid)
    else:
        d.select_category(kind)
        d.reload(uid)
