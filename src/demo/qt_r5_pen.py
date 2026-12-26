"""Qt controls for the local Penumbra reference library."""
import os
from pathlib import Path
from threading import Event
from r5_widgets import W,C,button,horizontal,vertical,label,note,store,warn
import r5_pen as pen

_DROP_EVENTS=(C.QEvent.DragEnter,C.QEvent.DragMove,C.QEvent.Drop,C.QEvent.DragLeave)

def _dirs(mime):
    if not mime.hasUrls():return []
    found=[]
    for url in mime.urls():
        if not url.isLocalFile() or url.host():return []
        path=Path(url.toLocalFile())
        if not path.is_absolute() or str(path).startswith(('\\\\','//')) or not path.is_dir():return []
        found.append(str(path))
    return list(dict.fromkeys(found))

class _FolderDrops(C.QObject):
    """Only consume folder drops in this window. Leave other kinds of drag alone."""
    def __init__(self,window,get_client):
        super().__init__(window)
        self.target=window
        self.get_client=get_client
        self.accepted=False
        window.setAcceptDrops(True)
        W.QApplication.instance().installEventFilter(self)

    def eventFilter(self,watched,event):
        kind=event.type()
        if kind not in _DROP_EVENTS:
            return False
        if not isinstance(watched,W.QWidget) or watched.window() is not self.target:return False
        if kind==C.QEvent.DragLeave:
            self.accepted=False
            return False
        if kind==C.QEvent.DragEnter:
            self.accepted=bool(_dirs(event.mimeData()))
        elif kind==C.QEvent.Drop:
            folders=_dirs(event.mimeData())
            self.accepted=bool(folders)
        if not self.accepted:return False
        possible=event.possibleActions()
        if possible&C.Qt.LinkAction:event.setDropAction(C.Qt.LinkAction)
        elif possible&C.Qt.CopyAction:event.setDropAction(C.Qt.CopyAction)
        else:
            event.ignore()
            return True
        event.accept()
        if kind==C.QEvent.Drop:
            self.accepted=False
            c=self.get_client()
            if c is not None and not c.closing:
                # Start after the OS drag operation has been released.
                C.QTimer.singleShot(0,lambda:attach(c,folders))
        return True

def listen(window,client):
    window.pen_drop_filter=_FolderDrops(window,client)

def controls(d,layout):
    listen(d,lambda:d.c)
    row=horizontal(spacing=8)
    d.link_button=button('关联 Pen 文件夹',lambda:choose(d))
    d.link_button.setToolTip('选择 Penumbra 的 MOD 根目录或单个已解压的 MOD。只读取源文件，选项和预设单独保存在幻化柜。')
    row.addWidget(d.link_button)
    d.pen_hint=label('可直接拖入目录','Muted')
    d.pen_hint.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Preferred)
    d.pen_hint.setToolTip('把文件夹拖到这里或主窗口。关联目录只读，原来的「导入文件夹」仍然复制资源。')
    row.addWidget(d.pen_hint,1)
    from qt_r5_categories import browse
    d.pen_types=button('Pen 分类',lambda:browse(d))
    d.pen_types.setToolTip('按功能查找已关联的 MOD，查看仅分类的资源和异常原因。')
    row.addWidget(d.pen_types)
    d.pen_refresh=button('刷新关联',lambda:refresh(d),ghost=True)
    d.pen_refresh.setToolTip('装入、更新、移动或删除 MOD 后，重新扫描已关联的目录。')
    row.addWidget(d.pen_refresh)
    row.addWidget(button('管理',lambda:manage(d),ghost=True))
    layout.addLayout(row)

def counts(d,rows):
    linked=[v for v in rows if v.get('pen')]
    count=len(linked)
    lost=sum(bool(v['pen'].get('error'))for v in linked)
    try:has_root=bool(count) or bool(pen.roots())
    except (ValueError,OSError):has_root=bool(count)
    d.pen_hint.setText(('只读 · '+str(count)+' 个'+(' · '+str(lost)+' 异常' if lost else '')) if has_root else '拖入目录')
    d.pen_refresh.setEnabled(has_root)

def choose(d):
    source=W.QFileDialog.getExistingDirectory(d,'选择 Penumbra 的 MOD 根目录或单个 MOD 文件夹','')
    if source:attach(d.c,[source])

def refresh(d):
    try:folders=[item['root']for item in pen.roots()]
    except (ValueError,OSError) as e:return warn(d,e)
    if folders:attach(d.c,folders,refresh=True)
    else:d.say('请先关联一个 Penumbra MOD 文件夹。')

def _used(d):
    client=d.c
    items=[client.state.get('body_mod'),client.state.get('emote'),d.before[1],client.good.get('body_mod')]
    for table in [client.state['equipment'],client.hidden_equipment,d.before[0],d.before[2],client.good.get('equipment',{})]:
        items.extend(v.get('mod') for v in table.values())
    from r5_layers import active
    return {v['id'] for item in items if item and item.get('id') for v in active(item)}

def describe(report):
    if report.get('cancelled'):return '已取消，本次扫描没有写入关联。'
    if report.get('error'):return '关联未完成。'+report['error']
    c=report['counts']
    total=report['added']+report['unchanged']+report['updated']
    if not total and report['broken'] and not report['offline']:
        msg='未关联。'+report['issues'][0].split('  ·  ',1)[-1]
    elif not total and report['skipped'] and not report['offline']:
        msg='未找到可用的服装、体型或人物 PAP 动作。'
    else:
        topics=report.get('topics',{})
        msg=f"服装 {topics.get('gear',0) if topics else c['gear']}　体型 {topics.get('body',0) if topics else c['body']}　基础衣物 {topics.get('base',0)}　动作 {c['motion']}。"
        addons=report.get('addons',topics.get('material',0)+topics.get('scale',0))
        if addons:msg+=f'体型扩展 {addons}。'
        if report.get('needs_style'):msg+=f"其中 {report['needs_style']} 个动作需选款式。"
    if report['skipped']:msg+=f"另有 {report['skipped']} 个仅分类。"
    if report['broken'] and (total or report['skipped'] or report['offline']):msg+=f"有 {report['broken']} 个异常，见「Pen 分类」。"
    if report['offline']:msg+='旧关联不可用，请点「管理」。'
    if report['hidden']:msg+='已隐藏 '+str(report['hidden'])+' 个。'
    return msg

def details(report):
    msg=describe(report)
    if report.get('counts'):
        lines=[msg,f"新增 {report['added']}，更新 {report['updated']}，已关联 {report['unchanged']}。",
               '本次识别资源约 %.1f MiB，未复制这些文件。'%(report['size']/1048576)]
        if report['offline']:lines.append('需检查的旧关联共 '+str(report['offline'])+' 个。请检查目录或使用「重新定位」。')
        if report['issues']:lines+=['','部分目录未能关联，其他可用条目已保留。',*report['issues']]
        return '\n'.join(lines)
    return msg

def attach(c,folders,*,refresh=False,former=None):
    from qt_r5_gear import Wardrobe,entry
    if c.closing:return
    if not c.ready:
        c.message.set('角色正在加载，请稍后再拖入 Pen 目录。')
        return
    d=next((v for v in c.dialogs if isinstance(v,Wardrobe)),None)
    if d is None:d=entry(c,'gear')
    if d is None:return
    if c.job is not None or c.effect_deferred is not None or getattr(c,'pen_running',False):
        d.say('正在更新预览或关联列表，请稍后再试。')
        return
    c.emote_playback.pause()
    latest=['正在扫描 Pen 目录…']
    cancelled=Event()
    box=W.QProgressDialog(latest[0],'取消',0,0,d)
    box.setAutoClose(False);box.setAutoReset(False)
    box.setMinimumWidth(405);box.setMinimumDuration(0)
    box.setWindowTitle('只读关联 · Penumbra')
    box.setWindowModality(C.Qt.WindowModal)
    if c.window.testAttribute(C.Qt.WA_DontShowOnScreen):box.setAttribute(C.Qt.WA_DontShowOnScreen)
    box.canceled.connect(cancelled.set)
    tick=C.QTimer(box)
    tick.timeout.connect(lambda:box.setLabelText(latest[0]))
    view=c.emote_playback.dialog
    def work():
        try:
            report=pen.scan(folders,refresh=refresh,former=former,cancel=cancelled,progress=lambda s:latest.__setitem__(0,s))
        except pen.Cancelled:return {'cancelled':True},None
        except Exception as exc:return {'error':str(exc)[:560]},None
        catalog=None
        if report['touched'] and (view is not None or getattr(c.engine,'emotes',None) is not None):
            try:
                player=c.engine.emote_player()
                for uid in report['touched']:getattr(player,'personal',{}).pop(uid,None)
                if view is not None:catalog=c.engine.emote_catalog()
            except Exception as exc:
                report['issues'].append('请重新打开动作库。'+str(exc)[:160])
                report['broken']+=1
        return report,catalog
    def done(payload):
        c.pen_running=False
        report,catalog=payload
        c.pen_report=details(report)
        msg=describe(report)
        c.message.set(msg)
        if d not in c.dialogs:return
        tick.stop();box.close();box.deleteLater()
        if view is not None and c.emote_playback.dialog is view and catalog is not None:view.load(catalog)
        if not report.get('cancelled') and not report.get('error'):
            first=report['first']
            uid=first.get(d.kind)
            if not refresh and uid is None:
                kind=next((k for k in ('gear','body','addon') if k in first),None)
                if kind is not None:d.select_category(kind);uid=first[kind]
            if refresh and d.row:uid=d.row['id']
            d.reload(uid)
            if report['touched']:
                c.update_outfit()
                if _used(d).intersection(report['touched']):c.queue_render()
            if first and set(first)=={'motion'}:msg+=' 请到「动作库 → 本地导入」查看。'
        d.say(msg)
        d.feedback.setToolTip(c.pen_report[:1400])
    if c.submit(work,done):
        c.pen_running=True
        c.loading_kind='正在关联 Pen 目录…';c.sync_loading()
        tick.start(125);box.show()
    else:box.deleteLater()

def manage(d):
    try:registered=pen.roots()
    except (ValueError,OSError) as exc:return warn(d,exc)
    dialog=W.QDialog(d);dialog.setWindowTitle('管理 Pen 关联');dialog.resize(625,450)
    layout=vertical(dialog,16,9)
    layout.addWidget(label('已关联的目录','Title'))
    layout.addWidget(note('这里的关联只读取源文件。更新 MOD 后请刷新，移动整套目录后请重新定位。取消关联不会改动源文件。'))
    listing=W.QListWidget();listing.setMinimumHeight(70)
    for row in registered:
        text=f"{row.get('total',row['n'])} 个包 · 已关联 {row['n']}"+(' · '+str(row['issues'])+' 个异常' if row['issues'] else '')+'　'+row['root']
        item=W.QListWidgetItem(text)
        item.setData(C.Qt.UserRole,row['root']);item.setToolTip(row['root'])
        listing.addItem(item)
    if registered:listing.setCurrentRow(0)
    layout.addWidget(listing,1)
    line=horizontal(spacing=6)
    def command(code):dialog.done(code)
    line.addWidget(button('添加目录',lambda:command(1),primary=True))
    for code,title in [(2,'刷新此目录'),(3,'重新定位'),(4,'取消关联')]:
        b=button(title,lambda k=code:command(k),ghost=code==4)
        b.setEnabled(bool(registered));line.addWidget(b)
    layout.addLayout(line)
    size=pen.database().stat().st_size if pen.database().is_file() else 0
    layout.addWidget(label(f'本地索引 {size/1048576:.2f} MiB　·　最近一次扫描','Muted'))
    report=W.QPlainTextEdit();report.setReadOnly(True)
    report.setPlainText(getattr(d.c,'pen_report','可将 Penumbra 实际存放 MOD 的目录拖入主窗口或衣柜。独立的 PMP、TTMP2 文件请使用「导入文件」。'))
    layout.addWidget(report,1)
    close=horizontal();close.addStretch();close.addWidget(button('关闭',dialog.reject));layout.addLayout(close)
    which=dialog.exec()
    if not which:return
    if which==1:return choose(d)
    if not listing.currentItem():return
    root=listing.currentItem().data(C.Qt.UserRole)
    if which==2:return attach(d.c,[root],refresh=True)
    if which==3:
        source=W.QFileDialog.getExistingDirectory(d,'选择移动后的同一个 Pen 目录','')
        if source:attach(d.c,[source],former=root)
    if which==4:
        if W.QMessageBox.question(d,'取消目录关联','从幻化柜隐藏此目录关联的资源？使用这些条目的搭配在重新关联前无法还原。源目录和游戏文件不会被删除。\n'+root,W.QMessageBox.Yes|W.QMessageBox.No,W.QMessageBox.No)!=W.QMessageBox.Yes:return
        try:n=pen.disconnect(root,_used(d))
        except (ValueError,OSError) as exc:return warn(d,exc)
        d.reload()
        d.say('已取消 '+str(n)+' 个关联，源文件已保留。')
        if d.c.emote_playback.dialog is not None:d.c.emote_playback.load_catalog(d.c.emote_playback.dialog)
