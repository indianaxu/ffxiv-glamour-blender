"""Nonmodal searchable emote trial, sharing the existing single GPU worker."""
from ui.qt_language import authored_name, bind_text, tr, tr_notice, tr_format, translated_widget
from ui.qt_theme import W,C,G,label,button,vertical,horizontal,ComboBox,AppearanceSlider,LoadingSpinner
from ui.qt_portrait_controls import PortraitControls, bind_face_camera_shortcut
from animation.emote_clock import EmoteClock
import json
import r5_store as store
from r5_widgets import import_assets,check
from qt_r5_motion import configure,remove_selected
from r5_audio import Player


class EmotePlayback:
    def __init__(self,controller):
        self.audio=Player();self.c=controller;self.clock=EmoteClock();self.dialog=None;self.current=None;self.metadata=None;self.pending_play=False
        self.repeat_requested=False
        self.timer=C.QTimer(controller.window);self.timer.setTimerType(C.Qt.PreciseTimer);self.timer.setInterval(17);self.timer.timeout.connect(controller.tick_effects)

    @property
    def playing(self):return self.clock.playing and bool(self.c.state.get('emote'))

    @property
    def portrait_locked(self):
        active = self.c.state.get('emote') or {}
        return self.playing or (self.pending_play and active.get('phase') == 'end')

    @property
    def action_prepared(self):
        active = self.c.state.get('emote')
        return bool(active and self.metadata and active['id'] == self.metadata['id']
                    and active.get('phase', 'play') == self.metadata.get('phase', 'play'))

    def pause(self):
        was_locked = self.portrait_locked
        self.pending_play = False
        self.clock.pause();self.timer.stop()
        if was_locked != self.portrait_locked:
            self.c.sync_portrait_controls()
        self.sync()

        refine=getattr(self.c,'request_temporal_refinement',None)
        if refine is not None:refine()

    def stop(self):
        self.pause();self.c.state.pop('emote',None);self.c.state.pop('motion_options',None);self.current=None;self.metadata=None
        self.c.update_outfit();self.c.queue_render();self.sync()

    def choose(self,identifier,*,accessory_skill=False):
        if self.c.job is not None and not (accessory_skill and getattr(self.c,'preview_draw_pending',False)):return
        self.pause();self.clock.time=0.;self.clock.duration=0.;self.clock.loop_start=None;self.current=identifier;self.metadata=None
        self.clock.repeat=self.repeat_requested and not accessory_skill
        if accessory_skill:
            self.pending_play=True
            self.timer.start()
        self.c.state.pop('motion_options',None);self.c.state['emote']={'id':identifier,'time':0.};self.c.update_outfit();self.c.queue_render();self.sync()

    def finish(self):
        if self.c.job is not None or not self.metadata or not self.metadata.get('end_available')or self.metadata.get('phase')=='end':return
        self.pause();self.clock.time=0.;self.clock.duration=0.;self.clock.loop_start=None;self.clock.repeat=False
        self.pending_play=True;self.metadata=None
        self.timer.start()
        self.c.state.pop('portrait', None)
        self.c.state['emote']={'id':self.current,'time':0.,'phase':'end'}
        self.c.update_outfit();self.c.queue_render();self.sync()

    def start_pending(self):
        """Called only when the preview can submit a playback frame."""
        if not self.action_prepared:return False
        rewind = self.clock.time >= self.clock.duration
        if rewind:
            self.clock.seek(0.)
            self.c.state['emote'] = {**self.c.state['emote'], 'time': 0.}
        cleared_portrait = self.c.state.pop('portrait', None) is not None
        if rewind or cleared_portrait:
            # Commit an exact starting frame before advancing the clock.
            if cleared_portrait:self.c.sync_portrait_controls()
            self.c.queue_render()
            return False
        self.pending_play = False
        self.clock.play()
        self.c.sync_portrait_controls()
        self.sync()
        return self.playing

    def toggle(self):
        if self.playing or self.pending_play:
            self.pause()
        elif self.action_prepared:
            self.pending_play = True
            self.timer.start()
            self.sync()

    def choose_expression(self, identifier=None):
        if identifier is None:
            self.c.state.pop('expression', None)
        else:
            self.c.state['expression'] = identifier
        self.c.queue_render()

    def seek(self,value):
        if not self.metadata:return
        self.clock.seek(max(0.,min(float(value),self.clock.duration)))
        self.c.state['emote']={**self.c.state['emote'],'time':self.clock.sample()};self.c.queue_render();self.audio.sync(self.current,self.clock,True);self.sync()

    def presented(self,result):
        record=result.get('emote');active=self.c.state.get('emote')
        if record is None or active is None or record['id']!=active['id']:return
        if record.get('phase','play')!=active.get('phase','play'):return
        self.current=record['id'];self.metadata=record;self.clock.duration=record['duration']
        self.clock.loop_start=record.get('loop_start')
        finished = (self.playing and self.clock.loop_start is None and not self.clock.repeat
                    and self.clock.sample() >= self.clock.duration - 1e-6
                    and record['time'] >= record['duration'] - 1e-6)
        if not self.playing or self.clock.suspended:self.clock.seek(record['time'])
        if not self.c.dirty:
            self.c.state['emote']={**active,'time':record['time']}
            self.c.good['emote']=dict(self.c.state['emote'])
        if finished:
            if record.get('phase')=='end' or record.get('ornament_skill') or (
                    self.c.state.get('ornament') and result.get('ornament_visible') is False):
                self.stop();return
            self.pause()
        self.sync()

    def sync(self):
        self.audio.sync(self.current,self.clock)
        if self.dialog is not None:self.dialog.sync()
        fashion = getattr(self.c, 'fashion_dialog', None)
        if fashion is not None:fashion.sync_playback()

    def reconcile(self):
        """A rejected selection must restore controls for the retained frame."""
        active=self.c.state.get('emote');record=(self.c.engine.last or{}).get('emote')
        if active and record and active['id']==record['id']and active.get('phase','play')==record.get('phase','play')and(self.metadata is None or self.metadata['id']!=active['id']or self.metadata.get('phase','play')!=active.get('phase','play')):
            self.pause()
            self.presented(self.c.engine.last);return True
        if not active and (self.current is not None or self.metadata is not None or self.pending_play):
            self.pause();self.metadata=None;self.current=None;self.sync();return True
        return False

    def load_catalog(self,dialog):
        if self.dialog is not dialog or self.c.closing:return
        if self.c.job is not None or self.c.effect_deferred is not None:
            dialog.catalog_timer.start(100);return
        if not self.c.submit(self.c.engine.emote_catalog,lambda rows:dialog.load(rows)if self.dialog is dialog else None):
            dialog.catalog_timer.start(100)

    def open(self):
        if self.dialog is not None:self.dialog.show();self.dialog.raise_();return self.dialog
        self.dialog=EmoteDialog(self);self.dialog.finished.connect(lambda _:setattr(self,'dialog',None))
        self.c.show_dialog(self.dialog,near_cursor=True)
        dialog=self.dialog
        self.load_catalog(dialog)
        return dialog


class EmoteDialog(W.QDialog):
    def __init__(self,playback):
        super().__init__(playback.c.window);self.p=playback;self.c=playback.c;self.rows=[];self.visible_items={}
        self.by_id={};self.catalog_loaded=False
        bind_text(self, '动作库 · 幻化柜', 'setWindowTitle');self.setWindowModality(C.Qt.NonModal);self.resize(534,min(737,self.screen().availableGeometry().height()-55))
        outer=vertical(self,14,8)
        outer.setSizeConstraint(W.QLayout.SetMinimumSize)
        self.search=W.QLineEdit()
        bind_text(self.search, '搜索动作名称或编号', 'setPlaceholderText')
        self.search.setClearButtonEnabled(True)
        bind_text(self.search, 'Ctrl+F 聚焦搜索。回车预览第一项。', 'setToolTip')
        files=horizontal(spacing=6);files.addWidget(self.search,1)
        self.search.setToolTip('Ctrl+F 聚焦搜索。可输入名称、作者或编号。')
        for text,dir in [('导入文件',False),('导入文件夹',True)]:
            b=button(text,lambda f=dir:self.add(f),primary=not dir)
            b.setToolTip('添加 VMD、XCP 镜头、POSE、PAP、PMP、TTMP 或 ZIP。游戏原版动作会保留。')
            files.addWidget(b)
        outer.addLayout(files)
        self.filter=W.QTabBar()
        self.filter.setExpanding(True)
        self.filter.setDrawBase(False)
        self.filter.setStyleSheet('QTabBar::tab { padding:7px 6px; }')
        self.filter._wardrobe_tabs={}
        for key,name in (('recent','最近使用'),('body','身体动作'),
                         ('face','面部表情'),('favorites','收藏'),('local','本地导入')):
            index=self.filter.addTab(tr(name))
            self.filter._wardrobe_tabs[index]=name
            self.filter.setTabData(index,key)
        self.filter.setCurrentIndex(4 if (self.c.state.get('emote')or{}).get('id',0)>=store.MOTION_MIN else 1)
        outer.addWidget(self.filter)
        browse=horizontal()
        self.count=label('','Muted');browse.addWidget(self.count);browse.addStretch()
        self.favorite=button('☆ 收藏',self.toggle_favorite,ghost=True);browse.addWidget(self.favorite)
        self.source=ComboBox()
        for name in ('全部导入','VMD','静态 POSE','动作 MOD / PAP','XCP 镜头','需选款式','骑乘相关'):self.source.addItem(name)
        self.source.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.source.setMinimumContentsLength(7)
        self.source.currentIndexChanged.connect(self.populate);browse.addWidget(self.source)
        self.config=button('动作设置',lambda:configure(self))
        self.config.setToolTip('可开关脚部 IK、切换原地播放、换音乐、表情和镜头，编辑资料或移除导入的动作。')
        browse.addWidget(self.config)
        self.remove_button=button('删除动作',lambda:remove_selected(self),ghost=True)
        self.remove_button.setToolTip('删除所选导入动作（Delete）。无需成功预览，游戏原版动作不会改变。')
        browse.addWidget(self.remove_button);outer.addLayout(browse)

        self.list=W.QListWidget();self.list.setIconSize(C.QSize(32,32));self.list.setUniformItemSizes(True)
        self.list.setVerticalScrollMode(W.QAbstractItemView.ScrollPerPixel)
        self.list.setStyleSheet(
            'QListWidget::item { padding:4px 8px; border-radius:6px; }'
            'QListWidget::item:hover { background:#222a37; }'
            'QListWidget::item:selected { background:#2e4c48; color:#b8eee2; }')
        self.empty=label('正在读取动作目录…','Muted')
        self.empty.setAlignment(C.Qt.AlignCenter)
        self.results=W.QStackedWidget()
        self.results.addWidget(self.list);self.results.addWidget(self.empty)
        self.results.setCurrentWidget(self.empty)
        self.results.setMinimumSize(362,126)
        outer.addWidget(self.results,1)

        panel=W.QFrame();panel.setObjectName('Panel');outer.addWidget(panel)
        player=vertical(panel,11,7)
        current=horizontal()
        self.current_action=label('请选择动作','Section')
        self.current_action.setTextFormat(C.Qt.PlainText)
        self.current_action.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Preferred)
        current.addWidget(self.current_action,1)
        self.clear_expression=button('清除表情',lambda:self.p.choose_expression(),ghost=True)
        current.addWidget(self.clear_expression)
        player.addLayout(current)
        self.preparation_row=W.QWidget()
        preparation=horizontal(self.preparation_row,spacing=8)
        self.preparation_spinner=LoadingSpinner(16);preparation.addWidget(self.preparation_spinner)
        self.status=label('','Muted');self.status.setWordWrap(True);preparation.addWidget(self.status,1)
        player.addWidget(self.preparation_row)

        timeline=horizontal()
        self.position=AppearanceSlider(C.Qt.Horizontal);self.position.setRange(0,10000)
        bind_text(self.position, '动作进度', 'setAccessibleName')
        timeline.addWidget(self.position,1)
        self.time=W.QDoubleSpinBox();self.time.setDecimals(3);self.time.setKeyboardTracking(False);self.time.setSingleStep(1/30);self.time.setRange(0,0)
        bind_text(self.time, '当前播放时间（秒）', 'setAccessibleName')
        self.time.wheelEvent=lambda e:e.ignore()
        timeline.addWidget(self.time)
        self.end=label('/ 0.00 秒','Muted');timeline.addWidget(self.end)
        player.addLayout(timeline)
        steps=horizontal(spacing=6)
        self.frame=W.QSpinBox();self.frame.setKeyboardTracking(False);self.frame.setRange(0,0);self.frame.setSuffix(' 帧')
        self.frame.setToolTip('直接输入 VMD 的帧号，按回车定位。VMD 第 0 帧对应 Blender 第 1 帧。')
        self.frame.valueChanged.connect(self.goto_frame);self.frame.wheelEvent=lambda e:e.ignore()
        steps.addWidget(button('‹ 帧',lambda:self.step(-1)));steps.addWidget(self.frame);steps.addWidget(button('帧 ›',lambda:self.step(1)))
        steps.addWidget(label('30 帧 / 秒','Muted'));steps.addStretch()
        self.stationary=check('原地播放','保留上下起伏，去掉水平移动。只改变当前试播。',False)
        self.stationary.toggled.connect(self.stay);steps.addWidget(self.stationary);player.addLayout(steps)

        transport=horizontal();self.play=button('▶ 播放',self.p.toggle,primary=True);transport.addWidget(self.play,1)
        self.restore=button('恢复站姿',self.p.stop);transport.addWidget(self.restore)
        self.finish=button('结束动作',self.p.finish);bind_text(self.finish, '播放动作自带的结束段，完成后恢复站姿', 'setToolTip');transport.addWidget(self.finish)
        self.speed=ComboBox()
        for v in(.25,.5,1.,1.5,2.):self.speed.addItem(f'{v:g}×',v)
        bind_text(self.speed, '播放速度', 'setAccessibleName')
        self.speed.setCurrentIndex(self.speed.findData(self.p.clock.speed));self.speed.activated.connect(lambda i:self.p.clock.set_speed(self.speed.itemData(i)))
        transport.addWidget(self.speed);player.addLayout(transport)
        options=horizontal()
        self.repeat=translated_widget(W.QCheckBox, '循环播放');options.addWidget(self.repeat)
        self.show_effects=translated_widget(W.QCheckBox, '显示特效')
        bind_text(self.show_effects, '与主预览的显示特效同步，控制动作、装备和武器特效。', 'setToolTip')
        self.show_effects.toggled.connect(self.c.effects_toggled)
        options.addWidget(self.show_effects);options.addStretch()
        self.portrait_toggle = button('头眼设置',ghost=True)
        self.portrait_toggle.setCheckable(True)
        options.addWidget(self.portrait_toggle)
        player.addLayout(options)
        self.portrait_controls = PortraitControls(self.c)
        bind_face_camera_shortcut(self, self.c)
        self.portrait_controls.hide()
        self.portrait_toggle.toggled.connect(self.sync_portrait)
        player.addWidget(self.portrait_controls)
        for control in self.findChildren(W.QPushButton):
            control.setAutoDefault(False)
        self.search.textChanged.connect(self.populate);self.filter.currentChanged.connect(self.populate)
        self.icon_timer=C.QTimer(self);self.icon_timer.setSingleShot(True);self.icon_timer.timeout.connect(self.load_icons)
        self.catalog_timer=C.QTimer(self);self.catalog_timer.setSingleShot(True);self.catalog_timer.timeout.connect(lambda:self.p.load_catalog(self))
        self.finished.connect(lambda _:self.preparation_spinner.set_running(False))
        self.list.itemClicked.connect(self.choose)
        self.list.setContextMenuPolicy(C.Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self.motion_menu)
        delete=G.QShortcut(G.QKeySequence(C.Qt.Key_Delete),self.list)
        delete.setContext(C.Qt.WidgetShortcut)
        delete.activated.connect(lambda:remove_selected(self))
        self.list.currentItemChanged.connect(lambda *_:self.sync_favorite())
        self.list.verticalScrollBar().valueChanged.connect(lambda _:self.icon_timer.start(0))
        self.search.returnPressed.connect(self.preview_first_result)
        find=G.QShortcut(G.QKeySequence('Ctrl+F'),self)
        find.activated.connect(self.focus_search)
        for key in (C.Qt.Key_Return,C.Qt.Key_Enter):
            confirm=G.QShortcut(G.QKeySequence(key),self.list)
            confirm.setContext(C.Qt.WidgetShortcut)
            confirm.activated.connect(self.preview_current_result)
        self.position.valueChanged.connect(lambda v:self.p.seek(v/10000*self.p.clock.duration))
        self.time.valueChanged.connect(self.p.seek);self.repeat.toggled.connect(self.set_repeat)
        self.favorites=set(self.setting('emote_favorites_v1'));self.recent=self.setting('emote_recent_v1')
        self.sync_favorite()
        self.sync()
        self.sync_portrait()

    def sync_portrait(self):
        character_view = self.c.state.get('preview_mode') != 'weapon'
        self.portrait_toggle.setVisible(character_view)
        self.portrait_controls.setVisible(character_view and self.portrait_toggle.isChecked())
        self.portrait_controls.sync_from_controller()

    def add(self,is_dir):
        def done(uid):
            self.preferred=uid;self.filter.setCurrentIndex(4);self.source.setCurrentIndex(0);self.search.clear();self.p.load_catalog(self)
        import_assets(self,self.c,'motion',is_dir,done)

    def goto_frame(self,v):
        if not self.p.metadata:return
        self.p.pause();self.p.seek(v/30)

    def step(self,n):
        if not self.p.metadata:return
        self.p.pause();self.p.seek((round(self.c.state['emote']['time']*30)+n)/30)

    def stay(self,value):
        if not self.c.state.get('emote'):return
        self.c.state.setdefault('motion_options',{})['stationary']=value;self.c.queue_render()

    def setting(self,key):
        try:
            value=json.loads(self.c.library.setting(key,'[]'))if self.c.library else[]
            return [v for v in value if type(v)is int and 0<v<2**31][:512]if isinstance(value,list)else[]
        except(ValueError,TypeError):return []

    def save(self,key,values):
        if self.c.library:self.c.library.set_setting(key,json.dumps(list(values)))

    def set_repeat(self,value):
        self.p.repeat_requested=value
        at=self.p.clock.sample();self.p.clock.repeat=value;self.p.clock.seek(at)

    def load(self,rows):
        self.rows=rows;self.by_id={row['id']:row for row in rows};self.catalog_loaded=True;self.populate()
        focus=getattr(self,'pen_focus',None);self.pen_focus=None
        uid=getattr(self,'preferred',None);self.preferred=None
        if focus is not None:uid=focus
        if uid in self.visible_items:
            item=self.visible_items[uid];self.list.setCurrentItem(item);self.list.scrollToItem(item)
            if focus is None:
                if self.by_id[uid].get('needs_style'):
                    self.c.message.set('已导入。点选这条动作，在「包内选项」中启用人物动作。')
                else:self.choose(item)

    def focus_search(self):
        self.search.setFocus()
        self.search.selectAll()

    def preview_first_result(self):
        item=self.list.item(0)
        if item is not None:
            self.list.setCurrentItem(item)
            self.choose(item)

    def preview_current_result(self):
        item=self.list.currentItem()
        if item is not None:self.choose(item)

    def item_text(self,row):
        star='★ ' if row['id'] in self.favorites else ''
        if row.get('origin'):
            tag='需选款式' if row.get('needs_style') else row['origin']
            if row.get('riding'):tag+=' · 骑乘'
            return star+'〔'+tag+'〕  '+row['name']
        category=tr('表情' if row['facial'] else '动作')
        name=authored_name('emote',row['id'],row['name'])
        return f"{star}{name}  ·  {category} #{row['id']}"

    def populate(self,*_):
        words=self.search.text().casefold().split()
        mode=self.filter.tabData(self.filter.currentIndex())
        self.source.setVisible(mode=='local')
        current=self.list.currentItem()
        selected=current.data(C.Qt.UserRole)['id'] if current is not None else None
        self.list.clear();self.visible_items={};rows=self.rows
        if mode=='recent':
            rows=[self.by_id[i] for i in self.recent if i in self.by_id]
        for row in rows:
            shown=authored_name('emote',row['id'],row['name'])
            origin=row.get('origin')
            if mode=='body' and origin:continue
            if mode=='local':
                src=self.source.currentIndex()
                if not origin or src==1 and origin!='VMD' or src==2 and origin!='POSE' or src==3 and origin not in ('PMP','PAP','TTMP','TTMP2'):continue
                if src==4 and origin!='XCP':continue
                if src==5 and not row.get('needs_style'):continue
                if src==6 and not row.get('riding'):continue
            haystack=f"{row['name']} {shown} {row['id']} #{row['id']} {row.get('notice','') if origin else ''}".casefold()
            if not all(word in haystack for word in words):continue
            if mode=='favorites' and row['id'] not in self.favorites:continue
            if mode in ('body','face') and row['facial']!=(mode=='face'):continue
            item=W.QListWidgetItem(self.item_text(row))
            item.setData(C.Qt.UserRole,row);item.setToolTip(tr_notice(row['notice']));item.setSizeHint(C.QSize(0,42));self.list.addItem(item)
            self.visible_items[row['id']]=item
        active=self.c.state.get('emote') or {}
        for identifier in (selected,active.get('id'),self.c.state.get('expression')):
            if identifier in self.visible_items:
                self.list.setCurrentItem(self.visible_items[identifier])
                break
        self.count.setText((tr_format('{} 项', f'{self.list.count()}') if self.catalog_loaded else ''))
        if self.list.count():
            self.results.setCurrentWidget(self.list)
        else:
            self.results.setCurrentWidget(self.empty)
            if not self.catalog_loaded:
                message='正在读取动作目录…'
            elif words:
                message='没有匹配的动作'
            elif mode=='local' and self.source.currentIndex()==5:
                message='没有需要选择款式的动作'
            elif mode=='local' and self.source.currentIndex()==6:
                message='没有骑乘相关动作'
            else:
                message={'favorites':'还没有收藏的动作',
                         'local':'从上方导入 VMD、XCP、POSE、PAP 或 MOD 包','recent':'还没有使用过的动作'}.get(mode,'没有可用的动作')
            bind_text(self.empty,message)
        self.sync_favorite()
        self.icon_timer.start(0)
        self.sync()

    def load_icons(self):
        area=self.list.viewport().rect()
        first=self.list.indexAt(area.topLeft()+C.QPoint(2,1)).row()
        for i in range(max(first,0),self.list.count()):
            item=self.list.item(i)
            rect=self.list.visualItemRect(item)
            if rect.top()>area.bottom():break
            if rect.intersects(area) and item.data(C.Qt.UserRole)['icon']:item.setIcon(self.c.icon(item.data(C.Qt.UserRole)['icon']))

    def refresh_icons(self,changed):
        for item in self.visible_items.values():
            icon=item.data(C.Qt.UserRole)['icon']
            if icon in changed and icon in self.c.icons:item.setIcon(self.c.icons[icon])

    def motion_menu(self,pos):
        item=self.list.itemAt(pos)
        if item is None or not item.data(C.Qt.UserRole).get('origin') or getattr(self.p,'removing',None):return
        self.list.setCurrentItem(item)
        menu=W.QMenu(self)
        try:
            settings=menu.addAction('动作设置')
            remove=menu.addAction(self.remove_button.text()+'…\tDelete')
            selected=menu.exec(self.list.viewport().mapToGlobal(pos))
            if self.list.currentItem() is not item:return
            if selected==remove:remove_selected(self)
            elif selected==settings:configure(self)
        finally:menu.deleteLater()

    def choose(self,item):
        row=item.data(C.Qt.UserRole)
        if row.get('needs_style'):
            self.list.setCurrentItem(item)
            return configure(self,preview=True)
        self.recent=[row['id']]+[i for i in self.recent if i!=row['id']][:29];self.save('emote_recent_v1',self.recent)
        if row['facial']:self.p.choose_expression(row['id'])
        else:self.p.choose(row['id'])

    def toggle_favorite(self):
        item=self.list.currentItem()
        if item is None:return
        identifier=item.data(C.Qt.UserRole)['id']
        if identifier in self.favorites:self.favorites.remove(identifier)
        else:self.favorites.add(identifier)
        self.save('emote_favorites_v1',sorted(self.favorites))
        if self.filter.tabData(self.filter.currentIndex())=='favorites':
            self.populate()
        else:
            item.setText(self.item_text(item.data(C.Qt.UserRole)))
            self.sync_favorite()

    def sync_favorite(self):
        item=self.list.currentItem()
        starred=item is not None and item.data(C.Qt.UserRole)['id'] in self.favorites
        self.favorite.setEnabled(item is not None)
        entry=item.data(C.Qt.UserRole) if item else {}
        local=bool(entry.get('origin') and entry['id']>=store.MOTION_MIN)
        enabled=local and not getattr(self.p,'removing',None)
        self.config.setEnabled(enabled)
        self.remove_button.setVisible(local or self.filter.tabData(self.filter.currentIndex())=='local')
        self.remove_button.setEnabled(enabled)
        bind_text(self.remove_button,'取消关联' if entry.get('linked_motion') else '删除动作')
        bind_text(self.favorite, '★ 已收藏' if starred else '☆ 收藏')
        bind_text(self.favorite, '取消收藏选中项' if starred else '收藏选中项', 'setToolTip')

    def sync(self):
        active=self.c.state.get('emote')
        expression=self.c.state.get('expression')
        ready=self.p.action_prepared
        preparing=bool(active and (not ready or self.c.job is not None
                       and getattr(self.c,'loading_kind','')=='正在准备动作…'))
        self.preparation_spinner.set_running(preparing)
        if active:
            name=(self.p.metadata or {}).get('name') if ready else None
            name=name or self.by_id.get(active['id'],{}).get('name',f"{tr('动作')} #{active['id']}")
            name=authored_name('fashion-action' if ready and self.p.metadata.get('ornament_skill') else 'emote',active['id'],name)
        else:
            name=tr('请选择动作')
        if expression is not None:
            expression_name=authored_name('emote',expression,self.by_id.get(expression,{}).get('name',f'#{expression}'))
            if not expression_name.casefold().startswith(('表情：','表情:','expression:')):
                expression_name=tr('表情：')+expression_name
            name=(name+'  ·  ' if active else '')+expression_name
        self.current_action.setText(name)
        self.clear_expression.setEnabled(expression is not None)
        self.restore.setEnabled(bool(active))
        self.show_effects.blockSignals(True)
        self.show_effects.setChecked(self.c.state.get('effects_visible',True))
        self.show_effects.blockSignals(False)
        text='正在准备动作、道具和特效…' if preparing else ''
        hints=[]
        if ready:
            automatic=self.p.metadata.get('automatic_faces') or {}
            if automatic.get('manual_override'):
                hints.append('手动表情已应用，动作自带的口型和眨眼继续播放。')
            elif automatic.get('notice'):
                hints.append(automatic['notice'])
            elif automatic.get('enabled'):
                hints.append('配套表情随动作播放和定位。')
            if self.p.metadata.get('pending_rules'):
                from animation.emote_timeline import LABELS
                rules=dict.fromkeys(tr(LABELS.get(key,'其他动作控制')) for key in self.p.metadata['pending_rules'])
                hints.append(tr('待适配：')+', '.join(rules))
            omitted=self.p.metadata.get('omitted_visuals',())
            if self.p.metadata.get('standalone_preview') and {'C012','C173'}.intersection(omitted):
                hints.append('部分动作特效依赖场景条件或目标。')
            elif omitted and not self.p.metadata.get('standalone_preview'):
                hints.append('动作物品和特效暂不显示。')
            for key,title in (('weapon_control_notices','武器动画'),('prop_notices','附属模型'),
                              ('asset_preparation_notices','动作准备')):
                if self.p.metadata.get(key):
                    hints.append(tr(title)+': '+'; '.join(tr_notice(part) for part in dict.fromkeys(self.p.metadata[key])))
            if not text and (omitted or self.p.metadata.get('pending_rules')):
                text='部分内容未显示，悬停查看详情'
        if ready:
            rig=self.p.metadata.get('rig_notice')
            if rig:hints.append(rig)
            notice=self.p.metadata.get('leg_notice') or self.p.metadata.get('camera_notice') or self.p.audio.error or rig
            if not notice and self.p.metadata.get('origin'):
                notice=(self.p.metadata.get('automatic_faces') or {}).get('notice')
            if notice:text=notice;hints.append(notice)
        hints=[tr_notice(hint) for hint in dict.fromkeys(hints)]
        self.status.setText(tr_notice(text))
        self.status.setToolTip('\n'.join(hints))
        self.current_action.setToolTip('\n'.join((name,*hints)) if active or expression is not None else '')
        self.preparation_row.setVisible(bool(text))
        ending=bool(ready and self.p.metadata.get('phase')=='end')
        self.finish.setVisible(bool(ready and self.p.metadata.get('end_available')));self.finish.setEnabled(ready and not ending)
        accessory_skill=bool(ready and self.p.metadata.get('ornament_skill'))
        self.repeat.setEnabled(not ending and not accessory_skill and not preparing)
        self.repeat.blockSignals(True);self.repeat.setChecked(self.p.repeat_requested and not (ending or accessory_skill));self.repeat.blockSignals(False)
        self.play.setEnabled(ready and not preparing);self.position.setEnabled(ready and not preparing);self.time.setEnabled(ready and not preparing)
        bind_text(self.play, 'Ⅱ 暂停'if self.p.playing else'取消播放'if self.p.pending_play else'▶ 播放')
        data=self.p.metadata if ready else {}
        duration=data.get('duration',0.);value=data.get('time',0.)
        self.frame.setEnabled(ready and not preparing);self.stationary.setEnabled(ready)
        self.stationary.blockSignals(True);self.stationary.setChecked(self.c.state.get('motion_options',{}).get('stationary',data.get('stationary',False)));self.stationary.blockSignals(False)
        self.frame.blockSignals(True);self.frame.setRange(0,round(duration*30));self.frame.setValue(round(value*30));self.frame.blockSignals(False)
        self.end.setText(tr_format('/ {} 秒', f'{duration:.2f}'))
        self.position.blockSignals(True);self.position.setValue(round(value/duration*10000) if duration else 0);self.position.blockSignals(False)
        self.time.blockSignals(True);self.time.setRange(0,duration);self.time.setValue(value);self.time.blockSignals(False)
