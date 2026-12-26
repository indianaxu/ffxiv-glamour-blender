"""PySide6 wardrobe UI over the existing native D3D11 rendering controller."""
from __future__ import annotations

import argparse
import base64
import ctypes
from ctypes import wintypes
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import math
import os
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote
import sys
import time

from ui.qt_runtime import enable
enable()
from PySide6 import QtCore as C,QtGui as G,QtWidgets as W

from app import DemoEngine,GAME,DEFAULT_PRESET,ROOT,SLOTS,equipment_rows,parse_state
from ui.controller import ClientController,color_text
from effects.effect_clock import EffectClock
from app_paths import paths,migrate,no_links
from resources.benchmark_equipment import is_local_item
from ui.qt_theme import STYLE,ACCENT,MUTED,UNDYED_SWATCH_COLOR,label,button,vertical,horizontal,polish,EquipmentDelegate,IconEquipmentDelegate,equipment_hover_html,ComboBox,SearchComboBox,PresetComboBox,HairstyleComboBox,DraggableColorButton,slot_icon,swatch_icon,visibility_icon,dye_swap_icon,AppearanceSlider,LoadingSpinner,FaceFeatureCheckBox,ClickAwayFocus,DropdownButton
from ui.qt_language import add_choice,authored_name,bind_text,english,tr,tr_format,tr_menu,tr_notice,translated_widget,set_language
from ui.qt_theme import CATALOGUE_BLOCKED_ROLE
from ui.qt_theme import FacePaintComboBox
from ui.qt_toolbar import toolbar
from render.studio_lighting import DEFAULT_PREVIEW_FPS, preview_poll_interval

ARMOR=['Head','Body','Gloves','Legs','Feet','Facewear'];ACCESSORIES=['Ears','Neck','Wrists','FingerR','FingerL']
WEAPONS=['MainHand','OffHand'];BROWSE_GROUPS=(('防具',ARMOR),('饰品',ACCESSORIES),('武器',WEAPONS))
UI_SLOTS={**SLOTS,'Facewear':'面饰','MainHand':'主武器','OffHand':'副武器'}
CATALOG_FOLDER_CLICK_LIMIT_MS=180
OUTFIT_HISTORY_LIMIT = 64
OUTFIT_FIELDS = ('equipment', 'weapons', 'facewear', 'body_mod')
OUTFIT_HIDDEN_FIELDS = ('hidden_equipment', 'hidden_weapons', 'hidden_facewear')
BENCHMARK_PRESET_NOTE = '当前预设是 8.0 版本的预设文件。'
BENCHMARK_RESOURCE_WARNING = '当前预设是 8.0 版本的预设文件。缺少对应的跑分资源，预览可能渲染异常。'


def missing_benchmark_appearance(engine):
    assets = getattr(engine, 'benchmark_appearance', None)
    return getattr(assets, 'customize_palette', None) is None


WM_WINDOWPOSCHANGING = 0x0046
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOCOPYBITS = 0x0100


class WindowPosition(ctypes.Structure):
    _fields_ = [('hwnd', wintypes.HWND), ('insert_after', wintypes.HWND),
                ('x', ctypes.c_int), ('y', ctypes.c_int),
                ('width', ctypes.c_int), ('height', ctypes.c_int),
                ('flags', wintypes.UINT)]


def discard_preserved_window_pixels(event_type, message):
    """Keep Win32 from copying old Qt/D3D pixels across a geometry change."""
    if event_type != b'windows_generic_MSG':
        return
    msg = wintypes.MSG.from_address(int(message))
    if msg.message != WM_WINDOWPOSCHANGING or not msg.lParam:
        return
    position = WindowPosition.from_address(msg.lParam)
    if (position.flags & (SWP_NOSIZE | SWP_NOMOVE)) != (SWP_NOSIZE | SWP_NOMOVE):
        position.flags |= SWP_NOCOPYBITS


class Value:
    def __init__(self,value=None,callback=None):self.value=value;self.callback=callback
    def get(self):return self.value
    def set(self,value):
        self.value=value
        if self.callback:self.callback(value)


class TimerHost:
    """GUI-thread timers for the shared controller; no Tk event loop."""
    def __init__(self,window):self.window=window;self.timers={};self.serial=0
    def after(self,delay,callback):
        self.serial+=1;key=self.serial;timer=C.QTimer(self.window);timer.setSingleShot(True);self.timers[key]=timer
        def fire():
            self.timers.pop(key,None);timer.deleteLater();callback()
        timer.timeout.connect(fire);timer.start(delay);return key
    def after_cancel(self,key):
        timer=self.timers.pop(key,None)
        if timer:timer.stop();timer.deleteLater()
    def destroy(self):
        for key in list(self.timers):self.after_cancel(key)
        self.window.allow_close=True;self.window.close()


class FutureDelivery(C.QObject):
    """Deliver worker completion on the UI thread without polling gaps."""
    finished=C.Signal(object)
    def __init__(self,callback,parent):
        super().__init__(parent);self.callback=callback
        self.finished.connect(self.deliver,C.Qt.QueuedConnection)
    @C.Slot(object)
    def deliver(self,future):self.callback(future)


class CatalogList(W.QListWidget):
    """Apply a shorter local timing window to native folder double-clicks."""
    def __init__(self):
        super().__init__()
        self.folder_click_index=C.QPersistentModelIndex()
        self.folder_click_deadline=0.

    def arm_folder_click(self,item):
        delay=min(W.QApplication.doubleClickInterval(),CATALOG_FOLDER_CLICK_LIMIT_MS)
        self.folder_click_index=C.QPersistentModelIndex(self.indexFromItem(item))
        self.folder_click_deadline=time.monotonic()+delay/1000
        return self.folder_click_deadline,delay

    def mouseDoubleClickEvent(self,event):
        index=self.indexAt(event.position().toPoint())
        if (event.button()==C.Qt.LeftButton and index.isValid() and index==self.folder_click_index
            and time.monotonic()>=self.folder_click_deadline):
            # Qt still recognizes this pair at the system interval. Within
            # the catalogue the second press starts a separate single click.
            self.mousePressEvent(event)
            return
        super().mouseDoubleClickEvent(event)


class NativeView(W.QWidget):
    def __init__(self,parent=None):
        super().__init__(parent);self.controller=None;self.native_active=False
        self.setAttribute(C.Qt.WA_NativeWindow);self.setAttribute(C.Qt.WA_OpaquePaintEvent)
        self.setMinimumSize(280,300);self.setMouseTracking(True);self.setCursor(C.Qt.OpenHandCursor)
        self.setSizePolicy(W.QSizePolicy.Expanding,W.QSizePolicy.Expanding)
    def paintEngine(self):return None if self.native_active else super().paintEngine()
    def paintEvent(self,event):
        if not self.native_active:
            painter=G.QPainter(self);painter.fillRect(self.rect(),G.QColor('#0b0d13'))
            painter.setPen(G.QColor('#95a1b5'));painter.drawText(self.rect(),C.Qt.AlignCenter,'正在恢复角色预览…')
            return
        # Re-present the retained GPU result after exposure, without another
        # character build, particle update, image conversion or disk read.
        if self.controller:self.controller.request_present()
    def activate_native(self):
        if self.native_active:return
        self.native_active=True;self.setAttribute(C.Qt.WA_PaintOnScreen);self.setAttribute(C.Qt.WA_NoSystemBackground)
        self.update()
    def watch_window(self):
        self.window().installEventFilter(self)
        handle=self.window().windowHandle()
        if handle:handle.installEventFilter(self)
    def eventFilter(self,watched,event):
        if event.type()in(C.QEvent.WindowDeactivate,C.QEvent.Hide):self.finish_drag()
        if event.type()in(C.QEvent.Show,C.QEvent.Expose,C.QEvent.WindowActivate,C.QEvent.WindowStateChange):
            if self.controller:self.controller.request_present()
        return super().eventFilter(watched,event)
    def event(self,event):
        if event.type()in(C.QEvent.UngrabMouse,C.QEvent.Hide):self.finish_drag()
        return super().event(event)
    def nativeEvent(self,event_type,message):
        if getattr(self,'native_active',False):
            discard_preserved_window_pixels(event_type,message)
        return super().nativeEvent(event_type,message)
    def finish_drag(self):
        controller=getattr(self,'controller',None)
        if controller and getattr(controller,'drag',None) is not None:
            controller.end_drag()
        if W.QWidget.mouseGrabber() is self:self.releaseMouse()
        self.setCursor(C.Qt.OpenHandCursor)
    def showEvent(self,event):
        super().showEvent(event)
        if self.controller:self.controller.request_present()
    def resizeEvent(self,event):
        super().resizeEvent(event)
        if self.controller:
            resize=getattr(self.controller,'queue_viewport_resize',self.controller.queue_render)
            resize()
    def physical_size(self):
        if self.testAttribute(C.Qt.WA_WState_Created):
            from render.native_surface import window_client_size
            width,height=window_client_size(int(self.winId()))
            if width and height:return width,height
        scale=self.devicePixelRatioF()
        return round(self.width()*scale),round(self.height()*scale)
    def winfo_width(self):return self.physical_size()[0]
    def winfo_height(self):return self.physical_size()[1]
    def point(self,event):return SimpleNamespace(x=event.position().x(),y=event.position().y())
    def mousePressEvent(self,event):
        if event.button()in(C.Qt.LeftButton,C.Qt.RightButton) and not self.select_view():
            return
        if self.controller and event.button()in(C.Qt.LeftButton,C.Qt.RightButton):
            self.controller.begin_drag(self.point(event),3 if event.button()==C.Qt.RightButton else 1)
            self.setCursor(C.Qt.ClosedHandCursor);self.grabMouse()
    def mouseMoveEvent(self,event):
        if self.controller and getattr(self.controller,'drag',None) is not None:
            self.controller.move_camera(self.point(event))
    def mouseReleaseEvent(self,event):
        if event.button()in(C.Qt.LeftButton,C.Qt.RightButton):self.finish_drag()
    def wheelEvent(self,event):
        if self.select_view() and self.controller:self.controller.zoom(.1 if event.angleDelta().y()>0 else -.1)
        event.accept()

    def select_view(self):
        select=getattr(self,'select_for_input',None)
        return select is None or select()


def hairstyle_choices_with_names(choices):
    try:
        profile=json.loads((ROOT/'artifacts/cn-data/hairstyle-names.json').read_bytes())
        expected=json.loads((ROOT/'docs/cn-barber-hair-menu.json').read_bytes())['client_version']
        names=profile['hairstyles']if profile['version']==1 and profile['region']=='CN'and profile['client_version']==expected else{}
    except(OSError,ValueError,KeyError):names={}
    rows=[]
    for choice in choices:
        key=f"{choice.get('icon_id',0)}:{choice.get('unlock_link',0)}:{choice['value']}";record=names.get(key)
        if record:name=authored_name('hairstyle',record['item_id'],record['name'])
        else:name=tr('当前预设'if not choice.get('icon_id')else'基础发型'if not choice.get('unlock_link')else'未命名发型')
        rows.append({**choice,'label':tr_menu(f"发型 {choice['value']}")+' · '+name})
    return rows


class WornCountButton(W.QPushButton):
    def event(self, event):
        # Let Space activate this focused button before the window's camera shortcut.
        if event.type() == C.QEvent.ShortcutOverride and event.key() == C.Qt.Key_Space:
            event.accept()
            return True
        return super().event(event)


class OutfitCard(W.QFrame):
    selected=C.Signal(str)
    def __init__(self,slot,controller):
        super().__init__();self.slot=slot;self.controller=controller;self.setObjectName('OutfitCard');self.setFixedHeight(104)
        self.setCursor(C.Qt.PointingHandCursor);outer=horizontal(self,8,9)
        self.icon=label();self.icon.setFixedSize(42,42);self.icon.setAlignment(C.Qt.AlignCenter);outer.addWidget(self.icon)
        content=vertical(spacing=2);outer.addLayout(content,1)
        top=horizontal();self.part=label(UI_SLOTS[slot],'Muted');self.part.setStyleSheet('font-size:10px');top.addWidget(self.part);top.addStretch()
        self.visibility=button('',lambda:self.controller.toggle_slot_visibility(self.slot),ghost=True)
        self.visibility.setFixedSize(26,24);self.visibility.setIconSize(C.QSize(20,20));self.visibility.setStyleSheet('padding:2px');top.addWidget(self.visibility)
        self.clear=button('×',lambda:self.remove());self.clear.setProperty('clear',True);self.clear.setFixedSize(16,16);top.addWidget(self.clear);content.addLayout(top)
        self.name=label('未装备');self.name.setStyleSheet('font-size:12px;font-weight:500');content.addWidget(self.name)
        dyes=W.QGridLayout();dyes.setContentsMargins(0,0,0,0);dyes.setHorizontalSpacing(5);dyes.setVerticalSpacing(2);dyes.setColumnStretch(0,1);dyes.setColumnStretch(2,1);self.dyes=[];self.dye_names=[]
        for channel in(1,2):
            if channel==2:
                self.swap_dyes=button('',lambda:self.controller.swap_slot_dyes(self.slot),ghost=True)
                self.swap_dyes.setIcon(dye_swap_icon());self.swap_dyes.setIconSize(C.QSize(18,18))
                self.swap_dyes.setStyleSheet('padding:0;')
                self.swap_dyes.setFixedSize(22,20);bind_text(self.swap_dyes, '交换两个染色区的颜色', 'setToolTip');bind_text(self.swap_dyes, '交换染色区', 'setAccessibleName')
                self.swap_dyes_slot=W.QWidget();self.swap_dyes_slot.setFixedSize(22,20)
                horizontal(self.swap_dyes_slot,0,0).addWidget(self.swap_dyes)
                dyes.addWidget(self.swap_dyes_slot,0,1);self.swap_dyes.hide()
            b=button(tr_format('● {}区', f'{channel}'),lambda ch=channel:self.controller.open_dyes(self.slot,ch));b.setProperty('dye',True)
            b.setContextMenuPolicy(C.Qt.CustomContextMenu)
            b.customContextMenuRequested.connect(lambda _position,ch=channel:self.controller.reset_slot_dye(self.slot,ch))
            b.setMinimumWidth(62);b.setFixedHeight(20);dyes.addWidget(b,0,(channel-1)*2);self.dyes.append(b)
            name=label('不可染色','Muted');name.setStyleSheet('font-size:10px;color:#95a1b5;');name.setFixedHeight(14)
            name.setMinimumWidth(0);name.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Fixed);dyes.addWidget(name,1,(channel-1)*2);self.dye_names.append(name)
        content.addLayout(dyes)
        self.icon.setPixmap(slot_icon(slot));self.clear.hide()
        for b in self.dyes:b.setEnabled(False)
    def remove(self):
        if self.slot in WEAPONS:self.controller.choose_weapon(None,self.slot);return
        self.controller.remove_equipment(self.slot)
    def mousePressEvent(self,event):
        if event.button()==C.Qt.LeftButton:self.selected.emit(self.slot)
        super().mousePressEvent(event)
    def display(self,choice,item,selected,hidden=False):
        from resources.benchmark_equipment import is_local_item
        key=(choice['item_id'],choice['first'],choice['second'],item.get('icon_id'),item.get('name'),item.get('dye_count'),selected,self.width(),tuple(item.get('tags',[])),hidden,english())
        if getattr(self,'display_key',None)==key:return
        self.display_key=key
        self.visibility.setVisible(bool(choice['item_id'] or choice.get('mod')));self.visibility.setIcon(visibility_icon(hidden))
        bind_text(self.visibility, '显示装备'if hidden else'隐藏装备', 'setAccessibleName')
        bind_text(self.visibility, '恢复这件装备及其染色'if hidden else'暂时取消试穿，保留装备与染色以便恢复', 'setToolTip')
        self.part.setText(tr(UI_SLOTS[self.slot])+(tr(' · 已隐藏') if hidden else ''))
        self.setProperty('selected',selected);polish(self)
        text=item.get('name',tr('未装备'));tooltip=text+'\n'+tr('标签：')+(' / '.join(map(tr,item.get('tags',[])))or tr('暂无标签'))if item else text
        tooltip=equipment_hover_html(self.controller.icon(item.get('icon_id')),tooltip)if item else tooltip
        self.setToolTip(tooltip);self.name.setToolTip(tooltip);self.icon.setToolTip(tooltip)
        show_icon=not is_local_item(choice['item_id']) or bool(item.get('icon_id'))
        self.icon.setVisible(show_icon)
        self.name.setText(G.QFontMetrics(self.name.font()).elidedText(text,C.Qt.ElideRight,max(70,self.width()-(82 if show_icon else 32))))
        self.name.setStyleSheet('color:'+('#edf1f7'if item else'#748296')+';font-size:12px;font-weight:500')
        self.icon.setPixmap(self.controller.icon(item.get('icon_id')).pixmap(40,40)if item and choice['item_id'] else slot_icon(self.slot))
        self.clear.setVisible(bool(item));count=item.get('dye_count',0)
        self.swap_dyes.setVisible(count>=2);self.swap_dyes.setEnabled(count>=2 and not hidden)
        for ch,b in enumerate(self.dyes,1):
            stain=choice['first'if ch==1 else'second'];dye=self.controller.dye_by_id.get(stain)
            name=dye['name']if dye and stain else tr('原色')
            color='#%06x'%(dye['color']&0xffffff)if dye and stain else UNDYED_SWATCH_COLOR
            b.setEnabled(count>=ch and not hidden)
            bind_text(b,tr_format('{}区', f'{ch}'));b.setIcon(self.controller.color_swatch_icon(color,unavailable=count<ch,metallic=bool(dye and stain and dye.get('metallic',False))));b.setIconSize(C.QSize(16,16))
            b.setStyleSheet('QPushButton:disabled { background:#38252b; color:#e3aaa3; border:1px dashed #a46367; font-weight:600; }'if count<ch else'')
            b.setToolTip(tr(f'{ch}区')+' · '+(name if count>=ch else tr('不可染色')))
            text=name if count>=ch else tr('不可染色');caption=self.dye_names[ch-1]
            caption.setText(G.QFontMetrics(caption.font()).elidedText(text,C.Qt.ElideRight,max(40,(self.width()-105)//2)))
            caption.setToolTip(text);caption.setAccessibleName(tr(f'{ch}区')+' · '+text)


class WardrobeWindow(W.QMainWindow):
    def __init__(self):
        super().__init__();self.controller=None;self.allow_close=False;bind_text(self,'幻化柜','setWindowTitle')
        from qt_r5_pen import listen
        listen(self,lambda:self.controller)
        available=W.QApplication.primaryScreen().availableGeometry()
        self.resize(min(1480,available.width()-36),min(940,available.height()-55));self.setMinimumSize(1020,680)
        self.setAttribute(C.Qt.WA_ShowWithoutActivating)

    def changeEvent(self,event):
        super().changeEvent(event)
        if event.type()==C.QEvent.Type.LanguageChange and self.controller is not None:
            self.controller.language_changed()
    def nativeEvent(self,event_type,message):
        viewport=getattr(getattr(self,'controller',None),'viewport',None)
        if getattr(viewport,'native_active',False):
            discard_preserved_window_pixels(event_type,message)
        return super().nativeEvent(event_type,message)
    def resizeEvent(self,event):
        super().resizeEvent(event)
        if self.controller and hasattr(self.controller,'browser'):self.controller.adjust_density()
    def closeEvent(self,event):
        if self.allow_close:event.accept()
        elif self.controller:event.ignore();self.controller.close()
        else:event.accept()


class QtClient(ClientController):
    def __init__(self,window,game=GAME,preset=DEFAULT_PRESET,*,preset_directory=None,session_path=None,settings_handler=None,studio=None,studio_store=None):
        from render.studio_lighting import startup_options
        self.studio=startup_options(studio)
        self.window=window;window.controller=self;self.root=TimerHost(window)
        self.settings_handler=settings_handler;self.game=Path(game).resolve()
        self.studio_store = studio_store
        self.benchmark_path = studio_store.benchmark_appearance() if studio_store is not None else ''
        self.preview_scene_dialog = None
        from resources.network_cancellation import LoadCancellation
        from storage.transfer_progress import TransferProgress,bind
        self.load_cancel=LoadCancellation();self.icon_load_cancel=LoadCancellation()
        self.icon_progress=TransferProgress(cancel=self.icon_load_cancel)
        self.closed=False;self.closing=False;self.job=None;self._job_draw=False;self.dirty=False;self.timer=None;self.generation=0
        from ui.qt_components import QtComponentHost
        from animation.external_pose import CAPABILITY, VERSION
        from ui.component_pose import ComponentPose
        from ui.component_presets import ComponentPresets
        from ui.component_preview_refresh import ComponentPreviewRefresh
        from storage.preview_assets import (REFRESH_ASSETS_CAPABILITY, REFRESH_ASSETS_VERSION,
                                             CHARACTER_COLORS_CAPABILITY, CHARACTER_COLORS_VERSION,
                                             CHARACTER_DETAILS_CAPABILITY, CHARACTER_DETAILS_VERSION,
                                             FACE_PAINT_COLOR_CAPABILITY, FACE_PAINT_COLOR_VERSION,
                                             FACE_PAINT_LAYERS_CAPABILITY, FACE_PAINT_LAYERS_VERSION,
                                             FACE_PAINT_MIRROR_CAPABILITY, FACE_PAINT_MIRROR_VERSION,
                                             PRESETS_CAPABILITY, PRESETS_VERSION,
                                             supports_character_preview)
        from animation.pose_file import RETIRED_POSE_COMPONENT
        from ui.qt_pose_library import PoseLibrarySession
        self.component_host = QtComponentHost(paths().root, window, retired=(RETIRED_POSE_COMPONENT,))
        self.component_pose = ComponentPose(self)
        self.component_host.runtime.register_host(CAPABILITY, VERSION, self.component_pose.request)
        self.component_preview_refresh = ComponentPreviewRefresh(self)
        self.component_host.runtime.register_host(REFRESH_ASSETS_CAPABILITY, REFRESH_ASSETS_VERSION,
                                                  self.component_preview_refresh.request)
        self.component_host.runtime.register_host(CHARACTER_COLORS_CAPABILITY, CHARACTER_COLORS_VERSION,
                                                  supports_character_preview)
        self.component_host.runtime.register_host(CHARACTER_DETAILS_CAPABILITY, CHARACTER_DETAILS_VERSION,
                                                  supports_character_preview)
        self.component_host.runtime.register_host(FACE_PAINT_COLOR_CAPABILITY, FACE_PAINT_COLOR_VERSION,
                                                  supports_character_preview)
        self.component_host.runtime.register_host(FACE_PAINT_LAYERS_CAPABILITY, FACE_PAINT_LAYERS_VERSION,
                                                  supports_character_preview)
        self.component_host.runtime.register_host(FACE_PAINT_MIRROR_CAPABILITY, FACE_PAINT_MIRROR_VERSION,
                                                  supports_character_preview)
        self.component_presets = ComponentPresets()
        self.component_host.runtime.register_host(PRESETS_CAPABILITY, PRESETS_VERSION, self.component_presets.request)
        self.pose_library = None
        self.pose_library_session = PoseLibrarySession(self)
        self._preview_factory = None
        self._component_switch = False
        self._close_after_component = False
        self.effect_clock=EffectClock();self.effect_future=None;self.effect_deferred=None;self.effect_poll=None
        self.effect_last_frame=30.
        self.effect_started_at=0.;self.effect_deadline=None;self.effect_delivery=FutureDelivery(self.effect_completed,window)
        self.preview_cadence_trace = None
        self.job_delivery=FutureDelivery(self.job_completed,window)
        self.present_future=None;self.present_timer=None;self.present_requested=False
        self.preview_frame_ready=False
        self.present_delivery=FutureDelivery(self.present_completed,window)
        self.occlusion_timer=C.QTimer(window);self.occlusion_timer.setInterval(250)
        self.occlusion_timer.timeout.connect(self.request_present)
        self.effect_timer=C.QTimer(window);self.effect_timer.setTimerType(C.Qt.PreciseTimer);self.effect_timer.timeout.connect(self.tick_effects)
        self.effect_wakeup_timer=C.QTimer(window);self.effect_wakeup_timer.setSingleShot(True)
        self.effect_wakeup_timer.setTimerType(C.Qt.PreciseTimer);self.effect_wakeup_timer.timeout.connect(self.tick_effects)
        self.dlaa_timer=C.QTimer(window);self.dlaa_timer.setSingleShot(True);self.dlaa_timer.setTimerType(C.Qt.PreciseTimer)
        self.dlaa_timer.timeout.connect(self.refine_preview)
        self.viewport_resize_timer=C.QTimer(window)
        self.viewport_resize_timer.setSingleShot(True)
        self.viewport_resize_timer.setInterval(100)
        self.viewport_resize_timer.timeout.connect(self.finish_viewport_resize)
        self.session_timer=None;self.accept_baseline=None;self.boot=None;self.ready=False
        self.catalog_serial=0;self.catalog_job=None;self.catalog_queued=None;self.catalog_timer=None;self.catalog_loading=False
        self.catalog_pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='WardrobeSearch')
        self.state=parse_state({});self.good=deepcopy(self.state);self.items={};self.icons=OrderedDict();self.hidden_equipment={};self.hidden_facewear={}
        self.weapon_items={};self.hidden_weapons={};self.mode_cameras={}
        self.monster_selection = {}
        self.pet_selection = {}
        self.outfit_undo = []
        self.outfit_redo = []
        self.outfit_revision = 0
        self.outfit_rollback = None
        self.applied_template_id = None
        self.rows=[];self.folder=None;self.outer=None;self.offset=0;self.more=False
        self.page_index=0;self.page_count=1;self.catalog_total=0
        self.editor=None;self.editor_record=None;self.draft=None;self.drag=None;self.search_timer=None;self.group=ARMOR
        self.session_path=Path(session_path)if session_path else paths().user/'native-session.json'
        self.message=Value('正在准备角色与装备…');self.slot=Value(SLOTS['Head']);self.query=Value('');self.show_head=Value(True)
        self.preset_name=Value('');self.folder_name=Value('全部同模目录');self.appearance_note=Value('');self.selected_note=Value('')
        self.dye_by_id={};self.raw_status='';self.dialogs=[];self.fashion_dialog=None;self.mount_dialog=None;self.build_ui()
        self.message.callback=self.display_status;self.display_status(self.message.get())
        self.engine=None;self.icon_pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='WardrobeIcons',initializer=bind,initargs=(self.icon_progress,));self.pending_icons={};self.icon_timer=None;self.swatch_layers=None;self.swatch_failed=False;self.swatch_icons=OrderedDict()
        from ui.qt_emotes import EmotePlayback
        self.emote_playback=EmotePlayback(self)
        self.update_preview_rate()
        self.library=None
        self.library_future=self.icon_pool.submit(self.open_equipment_library, game, 'en' if english() else 'chs')
        self.loading_kind='正在加载角色…';self.sync_loading()
        if os.environ.get('FF14_PREVIEW_TRACE') == '1':
            from ui.preview_cadence import PreviewCadenceTrace
            try:
                self.preview_cadence_trace = PreviewCadenceTrace(self)
            except OSError:
                pass
        # Let Qt paint the complete shell before starting asset preparation.
        self.root.after(50,lambda:self.start_engine(game,preset,preset_directory))

    def start_engine(self,game,preset,preset_directory):
        if self.closing:return
        self.root.after(0,self.component_host.catalog.request)
        try:
            session=None
            if self.session_path.is_file():
                try:
                    if self.session_path.stat().st_size<=128*1024:session=json.loads(self.session_path.read_bytes())
                except(ValueError,OSError):pass
            hwnd=int(self.viewport.winId());self.viewport.watch_window()
            runtime = self.component_host.runtime
            try:
                self._preview_factory = runtime.preview_factory()
            except RuntimeError as error:
                runtime.preview_failed(error)
            self.engine=DemoEngine(Path(game),Path(preset),preset_directory=preset_directory,native_hwnd=hwnd,
                startup_session=session,defer_native_present=True,studio=self.studio,load_cancel=self.load_cancel,
                preview_factory=self._preview_factory,benchmark_path=self.benchmark_path)
        except Exception as error:
            self.message.set('角色未能加载：'+str(error));self.loading_spinner.set_running(False);self.footer_spinner.set_running(False);self.loading_panel.hide();return
        self.poll_startup()

    def build_ui(self):
        central=W.QWidget();self.window.setCentralWidget(central);outer=vertical(central,0,0)
        header=W.QFrame();header.setObjectName('Header');header.setFixedHeight(86);h=horizontal(header,22,14)
        brand=vertical(spacing=0);brand.addWidget(label('GLAMOUR DRESSER','Eyebrow'));brand.addWidget(label('幻化柜','Brand'));h.addLayout(brand)
        h.addSpacing(15);self.tagline=label('试遍幻化，保存每一种可能。','Muted');h.addWidget(self.tagline);h.addStretch()
        self.character_manager=CharacterManagerDialog(self);self.preset_combo=self.character_manager.preset_combo
        self.character_name_label=label('','Muted')
        self.character_name_label.setTextFormat(C.Qt.PlainText)
        self.character_name_label.setSizePolicy(W.QSizePolicy.Maximum,W.QSizePolicy.Preferred)
        h.addWidget(self.character_name_label)
        self.character_manager_button=button('角色管理',self.open_character_manager);h.addWidget(self.character_manager_button)
        h.addWidget(button('投影模版',self.saved_dialog,ghost=True));h.addWidget(button('保存模版',self.save_outfit,primary=True))
        h.addWidget(button('设置',self.open_settings,ghost=True));outer.addWidget(header)
        body=W.QWidget();body_layout=horizontal(body,18,16);outer.addWidget(body,1)
        from ui.qt_main_panels import MainPanels
        self.main_panels=MainPanels(body,self.session_path.with_suffix('.layout.ini'))
        body_layout.addWidget(self.main_panels)
        self.browser=W.QFrame();self.browser.setObjectName('Panel');left=vertical(self.browser,16,12)
        group_widget,groups=toolbar();groups.addWidget(label('挑选装备','Title'));self.browse_groups=[]
        for text,parts in BROWSE_GROUPS:
            b=button(text,lambda p=parts:self.switch_group(p));b.setMinimumWidth(47);b.setStyleSheet('padding:7px 3px');b.setCheckable(True);b.setChecked(parts==ARMOR);groups.addWidget(b);self.browse_groups.append(b)
        groups.trailing = self.browse_groups[0]
        left.addWidget(group_widget)
        from qt_r5_gear import entry
        from r5_widgets import about
        custom=horizontal(spacing=5)
        for title,call,hint in [('MOD 衣柜',lambda:entry(self,'gear'),'导入服装，整套或单件试穿，保存款式'),('体型选择',lambda:entry(self,'body'),'导入或切换体型、皮肤和鳞片，查看匹配提示'),('关于',lambda:about(self),'作者和使用指南')]:
            b=button(title,call,ghost=title=='关于');b.setToolTip(hint);custom.addWidget(b)
        left.addLayout(custom)
        part_widget,self.part_bar=toolbar(spacing=5,fill=True);self.slot_buttons={};left.addWidget(part_widget);self.rebuild_part_tabs()
        self.weapon_category=ComboBox();self.weapon_category.addItem(tr('全部武器类型'),0);self.weapon_category._wardrobe_items={0:'全部武器类型'}
        self.weapon_category.currentTextChanged.connect(self.weapon_category.setToolTip)
        self.weapon_category.activated.connect(lambda _:(self.refresh_tag_picker(),self.load_catalog()));self.weapon_category.hide();left.addWidget(self.weapon_category)
        self.search=W.QLineEdit();self.search.setClearButtonEnabled(True);bind_text(self.search,'名称、编号、标签 · 支持多词组合','setPlaceholderText')
        bind_text(self.search, '空格分隔多个条件（同时满足）。#标签、标签:礼服 只搜索标签。', 'setToolTip')
        self.search.textChanged.connect(self.search_changed);left.addWidget(self.search)
        self.search.returnPressed.connect(self.load_catalog)
        self.query.callback=lambda text:self.search.setText(text)if self.search.text()!=text else None
        self.level_timer=C.QTimer(self.window);self.level_timer.setSingleShot(True);self.level_timer.setInterval(250);self.level_timer.timeout.connect(self.filters_changed)
        levels=horizontal(spacing=6);levels.addWidget(label('装备等级','Muted'))
        self.min_level=W.QSpinBox();self.max_level=W.QSpinBox()
        for control,text in((self.min_level,'最低穿戴等级'),(self.max_level,'最高穿戴等级')):
            control.setRange(0,999);bind_text(control,'不限','setSpecialValueText');control.setButtonSymbols(W.QAbstractSpinBox.NoButtons)
            control.setAlignment(C.Qt.AlignCenter);control.setFixedSize(48,28);control.setStyleSheet('padding:4px 6px');control.setToolTip((text + tr('；0表示不限。按穿戴所需等级筛选，不是装备品级。')))
            control.setKeyboardTracking(False);control.valueChanged.connect(lambda _,c=control:self.level_changed(c))
        levels.addWidget(self.min_level);levels.addWidget(label('—','Muted'));levels.addWidget(self.max_level);levels.addStretch()
        self.reset_filters_button=button('重置',self.reset_filters,ghost=True);bind_text(self.reset_filters_button, '清除搜索、等级、标签与仅收藏筛选', 'setToolTip')
        self.reset_filters_button.setStyleSheet('padding:7px 4px');levels.addWidget(self.reset_filters_button);left.addLayout(levels)
        filters=horizontal(spacing=6);self.tag_picker=SearchComboBox();self.tag_picker.setMinimumWidth(90);self.tag_picker.addItem('',None)
        bind_text(self.tag_picker, '输入文字搜索已有标签，选择后加入筛选；下拉列表支持滚轮浏览', 'setToolTip')
        self.tag_picker.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon);self.tag_picker.setMinimumContentsLength(5)
        self.tag_picker.activated.connect(self.pick_tag);filters.addWidget(self.tag_picker,1)
        self.search_focus_filter=ClickAwayFocus(self.browser,(self.search,self.tag_picker))
        self.favorite_filter=button('★ 收藏',self.open_favorites);bind_text(self.favorite_filter, '查看当前部位的所有收藏装备', 'setToolTip')
        filters.addWidget(self.favorite_filter);left.addLayout(filters)
        self.active_tags = []
        self.tag_summary = button('', ghost=True)
        self.tag_filter_menu = W.QMenu(self.tag_summary)
        self.tag_filter_menu.aboutToShow.connect(self.populate_tag_filter_menu)
        self.tag_summary.setMenu(self.tag_filter_menu)
        self.tag_summary.hide()
        left.addWidget(self.tag_summary)
        nav=horizontal(spacing=4);self.back_button=button('‹',self.back_folder,ghost=True);self.back_button.setFixedWidth(29);nav.addWidget(self.back_button)
        self.breadcrumb=label('全部装备','Muted');nav.addWidget(self.breadcrumb,1)
        self.view_toggle=button('图标',self.toggle_catalog_view);self.view_toggle.setCheckable(True);self.view_toggle.setStyleSheet('padding:5px 8px');nav.addWidget(self.view_toggle)
        nav.addWidget(button('刷新',self.load_catalog,ghost=True));left.addLayout(nav)
        self.catalog=CatalogList();self.catalog.setMouseTracking(True);self.catalog.setItemDelegate(EquipmentDelegate(self.catalog,use_item_selection=True))
        catalog_policy = self.catalog.sizePolicy()
        catalog_policy.setVerticalPolicy(W.QSizePolicy.Ignored)
        self.catalog.setSizePolicy(catalog_policy)
        self.catalog.setSelectionMode(W.QAbstractItemView.SingleSelection)
        self.catalog.setContextMenuPolicy(C.Qt.CustomContextMenu);self.catalog.customContextMenuRequested.connect(self.catalog_context)
        self.catalog.setVerticalScrollMode(W.QAbstractItemView.ScrollPerPixel);self.catalog.setHorizontalScrollBarPolicy(C.Qt.ScrollBarAlwaysOff)
        self.catalog.itemClicked.connect(self.click_catalog_item)
        self.catalog.itemDoubleClicked.connect(self.open_catalog_item)
        enter=G.QShortcut(G.QKeySequence('Return'),self.catalog);enter.activated.connect(lambda:self.activate_item(self.catalog.currentItem())if self.catalog.currentItem()else None)
        left.addWidget(self.catalog,1)
        pages=horizontal(spacing=5);self.previous_page=button('‹ 上一页',lambda:self.go_page(self.page_index-1),ghost=True)
        pages.addWidget(self.previous_page);pages.addStretch();self.page_number=W.QSpinBox();self.page_number.setRange(1,1)
        bind_text(self.page_number, '第 ', 'setPrefix');bind_text(self.page_number, ' 页', 'setSuffix');self.page_number.setMaximumWidth(90)
        bind_text(self.page_number, '输入页码后按回车跳转', 'setToolTip');self.page_number.editingFinished.connect(lambda:self.go_page(self.page_number.value()-1))
        pages.addWidget(self.page_number);self.page_total=label('/ 1','Muted');self.page_total.setMinimumWidth(35);pages.addWidget(self.page_total);pages.addStretch()
        self.next_page=button('下一页 ›',lambda:self.go_page(self.page_index+1),ghost=True);pages.addWidget(self.next_page);left.addLayout(pages)
        for b in(self.previous_page,self.next_page):b.setStyleSheet('padding:7px 2px;font-size:11px')
        self.sync_pagination();self.back_button.hide()
        catalog_status=horizontal();self.catalog_spinner=LoadingSpinner(16);catalog_status.addWidget(self.catalog_spinner)
        self.count_note=label('正在读取装备目录…','Muted');self.count_note.setStyleSheet('font-size:10px');catalog_status.addWidget(self.count_note,1)
        left.addLayout(catalog_status)
        from ui.qt_monsters import MonsterBrowser
        from ui.qt_pets import PetBrowser
        self.monsters = MonsterBrowser(self)
        self.pets = PetBrowser(self)
        self.browser_stack = W.QStackedWidget()
        self.browser_stack.addWidget(self.browser)
        self.browser_stack.addWidget(self.monsters)
        self.browser_stack.addWidget(self.pets)
        self.main_panels.addWidget(self.browser_stack)
        self.icon_mode=False;self.set_catalog_view(True,persist=False)
        scene=W.QFrame();scene.setObjectName('Panel');middle=vertical(scene,1,0)
        preview_header,title=toolbar(margin=12)
        self.preview_picker=ComboBox();self.preview_picker.setMinimumWidth(108)
        self.preview_picker.setSizeAdjustPolicy(W.QComboBox.AdjustToContents)
        add_choice(self.preview_picker,'角色试穿','character');add_choice(self.preview_picker,'武器预览','weapon')
        add_choice(self.preview_picker, '魔物预览', 'monster')
        add_choice(self.preview_picker, '宠物预览', 'pet')
        self.preview_picker.activated.connect(lambda i:self.set_preview_mode(self.preview_picker.itemData(i)));title.addWidget(self.preview_picker)
        viewport_number=label('','Muted');title.addWidget(viewport_number)
        self.loading_panel=W.QWidget();loading=horizontal(self.loading_panel,0,6)
        self.loading_spinner=LoadingSpinner(36 if(Path(self.game)/'network-source.json').is_file()else 20);loading.addWidget(self.loading_spinner)
        self.loading_label=label('正在加载角色…','Muted');self.loading_label.setMinimumWidth(0);self.loading_label.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Preferred);loading.addWidget(self.loading_label,1)
        policy=self.loading_panel.sizePolicy();policy.setRetainSizeWhenHidden(True);self.loading_panel.setSizePolicy(policy)
        title.addWidget(self.loading_panel);title.expanding_control=self.loading_panel
        from animation.pose_preview import POSES
        self.pose_picker=ComboBox();self.pose_picker.setMinimumWidth(112);bind_text(self.pose_picker, '使用当前种族的游戏原始站姿，定格在循环起点。重启恢复默认站姿。', 'setToolTip')
        self.pose_picker.setSizeAdjustPolicy(W.QComboBox.AdjustToContents)
        for key,name in POSES:add_choice(self.pose_picker,name,key)
        add_choice(self.pose_picker,'Pose 文件','pose-library')
        self.pose_picker.activated.connect(lambda index:self.select_pose(self.pose_picker.itemData(index)));self.pose_picker.setEnabled(False)
        title.addWidget(self.pose_picker)
        def preview_action_group(open_button, clear_action, clear_text):
            group = W.QWidget()
            row = horizontal(group, 0, 2)
            clear = button('×', clear_action, ghost=True)
            clear.setFixedWidth(26)
            clear.setStyleSheet('padding:7px 3px;')
            bind_text(clear, clear_text, 'setToolTip')
            bind_text(clear, clear_text, 'setAccessibleName')
            row.addWidget(open_button)
            row.addWidget(clear)
            clear.hide()
            title.addWidget(group)
            return group, clear

        self.emote_button=button('动作库',lambda:self.emote_playback.open());self.emote_button.setMaximumWidth(156)
        bind_text(self.emote_button, '播放游戏动作、PAP、VMD 或静态 POSE。可另配音乐、表情和镜头。', 'setToolTip')
        self.emote_controls, self.emote_clear_button = preview_action_group(
            self.emote_button, self.clear_preview_emote, '恢复站姿')
        self.fashion_button=button('时尚配饰',self.open_fashion_accessories)
        self.fashion_button.setEnabled(False)
        self.fashion_controls, self.fashion_clear_button = preview_action_group(
            self.fashion_button, lambda: self.select_fashion_accessory(None), '卸下时尚配饰')
        self.mount_button = button('坐骑', self.open_mounts)
        self.mount_button.setEnabled(False)
        self.mount_controls, self.mount_clear_button = preview_action_group(
            self.mount_button, lambda: self.select_mount(None), '卸下坐骑')
        self.weapon_state_picker=ComboBox();self.weapon_state_picker.setMinimumWidth(112)
        self.weapon_state_picker.setSizeAdjustPolicy(W.QComboBox.AdjustToContents)
        add_choice(self.weapon_state_picker,'收起武器',False);add_choice(self.weapon_state_picker,'拔出武器',True)
        bind_text(self.weapon_state_picker, '切换武器自身的收起或拔出状态，不播放切换过程。', 'setToolTip')
        self.weapon_state_picker.activated.connect(lambda index:self.select_weapon_state(self.weapon_state_picker.itemData(index)))
        self.weapon_state_picker.hide();title.addWidget(self.weapon_state_picker)
        self.hide_character_check=W.QCheckBox();bind_text(self.hide_character_check,'隐藏角色模型');self.hide_character_check.setEnabled(False)
        bind_text(self.hide_character_check, '仅隐藏角色本体；装备、武器和特效仍由右侧各自的显示开关控制。', 'setToolTip')
        self.hide_character_check.toggled.connect(self.character_visibility_toggled);title.addWidget(self.hide_character_check)
        title.addWidget(self.monsters.play)
        title.addWidget(self.monsters.effects)
        title.addWidget(self.pets.play)
        title.addWidget(self.pets.perch)
        title.addWidget(self.pets.effects)
        middle.addWidget(preview_header)
        self.viewport=NativeView();self.viewport.controller=self
        from ui.qt_split_preview import SplitPreview
        self.split_preview=SplitPreview(self,self.viewport)
        def show_viewport_number():
            deck=self.split_preview
            viewport_number.setText(tr_format('视口 {}', f'{deck.panes.index(deck.active) + 1}'))
            viewport_number.setVisible(deck.split and deck.seamless)
        self.split_preview.settings_changed.connect(show_viewport_number)
        show_viewport_number()
        middle.addWidget(self.split_preview.container,1)
        scene.setMinimumWidth(self.split_preview.active.frame.minimumSizeHint().width() + 2)
        tools,camera_tools=toolbar(margin=6,spacing=5)
        directions=W.QWidget();camera=horizontal(directions,0,6);self.camera_buttons=[]
        for text,yaw in(('正面',0),('侧面',-90),('背面',180)):
            b=button(text,lambda y=yaw:self.camera_yaw(y));b.setCheckable(True)
            if text=='侧面':bind_text(b, '从角色自身左侧观察', 'setToolTip')
            camera.addWidget(b);self.camera_buttons.append((yaw,b))
        self.rotate_45_button=button('旋转 45°',lambda:self.camera_yaw((self.state['yaw']+45)%360))
        bind_text(self.rotate_45_button, '在当前视角基础上水平旋转45°，保留俯仰、平移和缩放。', 'setToolTip');camera.addWidget(self.rotate_45_button)
        from ui.qt_scene_lighting import DoubleSpinBox
        self.camera_roll_group=W.QWidget();roll=horizontal(self.camera_roll_group,0,6)
        roll.addWidget(label('倾斜','Muted'))
        self.camera_roll_input=DoubleSpinBox()
        self.camera_roll_input.setRange(-180,180);self.camera_roll_input.setDecimals(0)
        self.camera_roll_input.setSingleStep(5);self.camera_roll_input.setSuffix('°')
        self.camera_roll_input.setFixedWidth(70)
        bind_text(self.camera_roll_input, '左右倾斜视角。输入角度或获取焦点后滚轮调节，0°恢复水平。', 'setToolTip')
        bind_text(self.camera_roll_input, '视角左右倾斜', 'setAccessibleName')
        self.camera_roll_input.valueChanged.connect(self.camera_roll)
        roll.addWidget(self.camera_roll_input);roll.addStretch()
        self.zoom_group=W.QWidget();zoom=horizontal(self.zoom_group,0,4);zoom.addWidget(button('−',lambda:self.zoom(-.15),ghost=True))
        self.zoom_label=label('100%','Muted');self.zoom_label.setFixedWidth(42);self.zoom_label.setAlignment(C.Qt.AlignCenter);zoom.addWidget(self.zoom_label)
        zoom.addWidget(button('+',lambda:self.zoom(.15),ghost=True))
        for group in (directions,self.camera_roll_group,self.zoom_group):camera_tools.addWidget(group)
        camera_tools.addWidget(button('还原',self.reset_camera,ghost=True));middle.addWidget(tools)
        export_tools=W.QWidget();export_row=horizontal(export_tools,0,5)
        self.frame_export_button=button('',self.open_frame_export)
        self.frame_export_button.setIcon(self.frame_export_button.style().standardIcon(W.QStyle.SP_DialogSaveButton))
        self.frame_export_button.setIconSize(C.QSize(16,16));self.frame_export_button.setFixedSize(30,28)
        bind_text(self.frame_export_button, '保存当前帧', 'setToolTip');bind_text(self.frame_export_button, '保存当前帧', 'setAccessibleName')
        self.frame_export_button.setEnabled(False)
        export_row.addWidget(self.frame_export_button)
        self.fullscreen_button=button('全屏');export_row.addWidget(self.fullscreen_button)
        self.scene_settings_button=button('⚙',self.open_preview_scene_settings,ghost=True)
        self.scene_settings_button.setFont(G.QFont('Segoe UI Symbol',13))
        bind_text(self.scene_settings_button, '预览场景设置', 'setToolTip');bind_text(self.scene_settings_button, '打开预览场景设置', 'setAccessibleName')
        export_row.addWidget(self.scene_settings_button);camera_tools.addWidget(export_tools);camera_tools.trailing=self.zoom_group
        for control in tools.findChildren(W.QPushButton):control.setStyleSheet('padding:5px 7px');control.setMinimumWidth(0)
        self.camera_roll_input.setStyleSheet('padding:3px 7px')
        self.rotate_45_button.ensurePolished()
        self.camera_roll_input.setFixedHeight(self.rotate_45_button.sizeHint().height())
        hint=label('拖动旋转 · 右键平移 · 滚轮缩放','Muted')
        hint.setAlignment(C.Qt.AlignCenter)
        hint.setStyleSheet('font-size:10px;padding:0 0 6px 0')
        middle.addWidget(hint)
        self.main_panels.addWidget(scene)
        self.dressing=W.QFrame();self.dressing.setObjectName('Panel');right=vertical(self.dressing,14,8)
        worn_header,title=toolbar(spacing=5);title.addWidget(label('当前模版','Title'))
        self.worn_count=translated_widget(WornCountButton,'0 件')
        self.worn_count.setObjectName('WornCount')
        self.worn_count.setFocusPolicy(C.Qt.TabFocus)
        self.worn_count.setCursor(C.Qt.PointingHandCursor)
        self.worn_count.clicked.connect(self.open_worn_equipment)
        bind_text(self.worn_count,'查看当前试穿装备','setToolTip')
        title.addWidget(self.worn_count)
        title.trailing = self.worn_count
        self.undo_outfit_button = button('↶', lambda: self.step_outfit_history())
        self.redo_outfit_button = button('↷', lambda: self.step_outfit_history(redo=True))
        for control, name, shortcut in (
            (self.undo_outfit_button, '撤回试穿或染色', 'Ctrl+Z'),
            (self.redo_outfit_button, '恢复试穿或染色', 'Ctrl+Y / Ctrl+Shift+Z'),
        ):
            control.setFont(G.QFont('Segoe UI Symbol', 13))
            control.setFixedSize(27, 27)
            control.setStyleSheet('padding:0')
            control.setAccessibleName(name)
            control.setToolTip(f'{name}（{shortcut}）')
            control.setEnabled(False)
            title.addWidget(control)
        self.install_outfit_shortcuts(self.window)
        from ui.qt_portrait_controls import bind_face_camera_shortcut
        bind_face_camera_shortcut(self.window, self)
        title.addWidget(button('清空',self.clear_outfit,ghost=True));right.addWidget(worn_header)
        self.appearance_label=label('软件预设库','Muted');self.appearance_label.setWordWrap(True);right.addWidget(self.appearance_label)
        self.appearance_resource_warning = label(BENCHMARK_RESOURCE_WARNING, 'Warning')
        self.appearance_resource_warning.setWordWrap(True)
        self.appearance_resource_warning.hide()
        right.addWidget(self.appearance_resource_warning)
        outfit_groups,tabs=toolbar(fill=True);self.outfit_tabs=[]
        for text,parts in BROWSE_GROUPS:
            b=button(text,lambda p=parts:self.switch_group(p));b.setCheckable(True);b.setChecked(parts==ARMOR);tabs.addWidget(b);self.outfit_tabs.append(b)
        right.addWidget(outfit_groups);self.outfit_cards={}
        card_scroll=W.QScrollArea();card_scroll.setWidgetResizable(True);card_scroll.setHorizontalScrollBarPolicy(C.Qt.ScrollBarAlwaysOff)
        card_content=W.QWidget();cards=vertical(card_content,0,8);card_scroll.setWidget(card_content);right.addWidget(card_scroll,1);self.outfit_scroll=card_scroll
        for slot in SLOTS:
            card=OutfitCard(slot,self);card.selected.connect(self.select_slot);cards.addWidget(card);self.outfit_cards[slot]=card;card.setVisible(slot in ARMOR)
            card.setContextMenuPolicy(C.Qt.CustomContextMenu)
            card.customContextMenuRequested.connect(lambda point,s=slot:self.outfit_context(s,point))
        self.weapon_cards={}
        for slot in WEAPONS:
            card=OutfitCard(slot,self);card.selected.connect(self.select_slot);cards.addWidget(card);card.hide();self.weapon_cards[slot]=card
            card.setContextMenuPolicy(C.Qt.CustomContextMenu)
            card.customContextMenuRequested.connect(lambda point,s=slot:self.weapon_context(s,point))
        from ui.qt_facewear import FacewearCard
        from character.facewear import catalogue as facewear_catalogue
        self.facewear_cards={}
        for slot in sorted({row['slot']for row in facewear_catalogue()[0]['styles']}):
            card=FacewearCard(self,slot);cards.addWidget(card);self.facewear_cards[slot]=card
        cards.addStretch()
        self.weapon_parts_check=W.QCheckBox();bind_text(self.weapon_parts_check,'显示武器关联部件');self.weapon_parts_check.setChecked(True);self.weapon_parts_check.toggled.connect(self.weapon_parts_toggled);self.weapon_parts_check.hide();right.addWidget(self.weapon_parts_check)
        self.head_check=W.QCheckBox();bind_text(self.head_check,'调整头部装备');self.head_check.hide();self.head_check.setEnabled(False);self.head_check.toggled.connect(self.head_toggled);right.addWidget(self.head_check)
        self.head_options=DropdownButton()
        self.head_options.setObjectName('HeadgearOptions')
        bind_text(self.head_options,'头部装备设置')
        self.head_options.setCursor(C.Qt.PointingHandCursor)
        self.head_options.setToolButtonStyle(C.Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.head_options.setPopupMode(W.QToolButton.ToolButtonPopupMode.InstantPopup)
        head_menu=W.QMenu(self.head_options)
        head_menu.setObjectName('HeadgearMenu')
        head_menu.aboutToShow.connect(self.populate_head_options)
        self.head_options.setMenu(head_menu)
        self.head_options.hide()
        right.addWidget(self.head_options,0,C.Qt.AlignLeft)
        self.effects_check=W.QCheckBox();bind_text(self.effects_check,'显示特效');self.effects_check.setChecked(True)
        bind_text(self.effects_check, '显示装备、武器和已接入的动作特效。动作特效跟随动作时间。', 'setToolTip')
        self.effects_check.toggled.connect(self.effects_toggled)
        effects_row=horizontal()
        effects_row.addWidget(self.effects_check)
        effects_row.addStretch()
        self.clear_outfit_dyes_button=button('清除所有染色',self.clear_outfit_dyes,ghost=True)
        self.clear_outfit_dyes_button.setEnabled(False)
        effects_row.addWidget(self.clear_outfit_dyes_button)
        right.addLayout(effects_row)
        self.effects_play=button('▶ 播放特效',self.toggle_effect_playback,ghost=True);self.effects_play.setCheckable(True)
        self.effects_play.setEnabled(False);bind_text(self.effects_play, '播放 / 暂停装备特效。暂停保留当前帧；重新启动默认暂停。', 'setToolTip')
        right.addWidget(self.effects_play)
        self.pmx_export_button=button('导出 PMX',self.export_pmx)
        self.pmx_export_button.setToolTip('保留原版或 MMD 骨架，按需生成 IK、表情与物理刚体。')
        self.blend_export_button=button('导出 Blender',self.export_blend,primary=True)
        self.blend_export_button.setToolTip('保存为 .blend，可内嵌贴图、表情、灯光、原动作和 IK 控制器。')
        exports=horizontal(None,0,6)
        for b in (self.pmx_export_button,self.blend_export_button):
            b.setEnabled(False);exports.addWidget(b)
        right.addLayout(exports)
        self.main_panels.addWidget(self.dressing)
        self.main_panels.setStretchFactor(1,1)
        self.main_panels.apply_widths()
        footer=W.QFrame();footer.setObjectName('Footer');f=horizontal(footer,12,8)
        self.status_dot=label('●');self.status_dot.setStyleSheet('color:#89d5c4;font-size:9px');f.addWidget(self.status_dot)
        policy=self.status_dot.sizePolicy();policy.setRetainSizeWhenHidden(True);self.status_dot.setSizePolicy(policy)
        self.footer_spinner=LoadingSpinner(16);f.addWidget(self.footer_spinner)
        self.status_label=label('正在准备角色…','Muted');self.status_label.setSizePolicy(W.QSizePolicy.Expanding,W.QSizePolicy.Preferred);f.addWidget(self.status_label,1)
        self.detail_button=button('查看原因',self.show_details,ghost=True);self.detail_button.hide();f.addWidget(self.detail_button)
        f.addWidget(button('操作说明',self.open_guide,ghost=True))
        self.signature_label=label('泠雨@沃仙曦染   ·   天河沙夜@伊修加德','Muted');self.signature_label.setTextInteractionFlags(C.Qt.TextSelectableByMouse)
        f.addWidget(self.signature_label);outer.addWidget(footer)
        from ui.qt_preview_fullscreen import PreviewFullscreen
        self.preview_fullscreen=PreviewFullscreen(self.window,self.fullscreen_button,
            (header,self.browser_stack,self.dressing,footer),body_layout,self.refresh_fullscreen_preview)
        self.compact=None;self.adjust_density()

    def refresh_fullscreen_preview(self):
        if not self.preview_fullscreen.active:
            self.dressing.setVisible(self.state.get('preview_mode') not in ('monster', 'pet'))
        self.queue_render()

    def adjust_density(self):
        compact=self.window.width()<1300
        self.browser.layout().setSpacing(10 if compact and english() else 12)
        if compact==getattr(self,'compact',None):return
        self.compact=compact
        if self.main_panels.preferred is None and not self.preview_fullscreen.active:
            self.main_panels.apply_widths()
        self.tagline.setVisible(not compact);self.character_name_label.setMaximumWidth(135 if compact else 210)
        self.refresh_character_name()

    def refresh_character_name(self):
        text = tr('正在加载角色…')
        if self.boot:
            active = self.boot['preset_id']
            text = next((preset['name'] for preset in self.boot['presets'] if preset['id'] == active), tr('未选择角色'))
        title = self.character_name_label
        title.setText(title.fontMetrics().elidedText(text, C.Qt.ElideRight, title.maximumWidth()))
        title.setToolTip(text)

    def display_status(self,text):
        hold=getattr(getattr(self,'engine',None),'export_hold',None)
        if hold and text.startswith('D3D11 直接显示'):
            text='上次试穿未完成，仍显示之前的模型。'+hold[1]
        self.raw_status=text;error=any(word in text for word in('未完成','未能','无法加载','未能保存'))
        fit_notice='暂不支持当前体型，已跳过' in text
        self.detail_button.setVisible(error or fit_notice)
        self.status_dot.setStyleSheet('color:'+('#e0b381'if error or fit_notice else ACCENT)+';font-size:9px')
        if text.startswith('D3D11 直接显示'):text='预览已更新'+(' · '+text.split(' · ',3)[3]if len(text.split(' · ',3))>3 else'')
        if error:text='试穿未完成，已保留上次模型。导出前需确认。' if hold else '本次操作未完成，已保留已有模型。'
        self.status_label.setText(G.QFontMetrics(self.status_label.font()).elidedText(tr_notice(text),C.Qt.ElideRight,max(300,self.window.width()-320)))
        self.status_label.setToolTip(tr_notice(self.raw_status))

    def show_details(self):W.QMessageBox.information(self.window,tr('操作说明'),tr_notice(self.raw_status))

    def apply_studio(self,value):
        from render.studio_lighting import options
        self.studio=options(value)
        self.update_preview_rate()
        if hasattr(self,'split_preview'):self.split_preview.studio_changed()
        if self.preview_scene_dialog is not None:
            self.preview_scene_dialog.sync_studio(self.studio)
        if getattr(self,'studio_apply_scheduled',False):return
        self.flush_studio()

    def flush_studio(self):
        self.studio_apply_scheduled=False
        if self.closing:return
        if not self.ready or self.job is not None or self.effect_future is not None:
            self.studio_apply_scheduled=True;self.root.after(50,self.flush_studio);return
        selected=dict(self.studio);state=deepcopy(self.state)
        def draw():
            previous=self.engine.studio
            try:self.engine.studio=selected;return self.engine.render(state)
            except Exception:
                self.engine.studio=previous;raise
        self.submit(draw,self.accept_result)

    def open_guide(self):
        from ui.qt_guide import GuideDialog
        dialog=GuideDialog(self.window)
        self.show_dialog(dialog);return dialog

    def request_dlaa_support(self):
        if not self.ready or self.closing or self.engine is None:
            return None
        future = getattr(self, '_dlaa_support_future', None)
        if future is None:
            future = self.engine.pool.submit(self.engine.renderer.check_dlaa_support)
            self._dlaa_support_future = future
        return future

    @property
    def preview_draw_pending(self):
        return self.job is not None and self._job_draw

    def submit(self,fn,callback,*arguments):
        if self.engine is None or not self.engine.ready.done():
            self.message.set('正在加载角色，请稍候…');return False
        if self.effect_future is not None:
            # Finish the single in-flight presentation before model/save work.
            # Do not reject a click just because a playback frame is drawing.
            if self.effect_deferred is not None:return False
            self.effect_deferred=(fn,callback,arguments,deepcopy(self.state),self.generation)
            self.loading_kind='正在准备预览…';self.sync_loading();return True
        accepted=super().submit(fn,callback,*arguments)
        if accepted:
            self._job_draw=getattr(fn,'__name__','')=='draw'
            if getattr(fn,'__name__','')=='refresh_component_preview':
                self.loading_kind='正在刷新组件预览…'
            elif self._job_draw:
                same_outfit=all(self.state[key]==self.good[key]for key in('equipment','head_visible','effects_visible'))and all(self.state.get(k)==self.good.get(k)for k in('pose','visor','viera_ears_hidden','facewear','weapons','ornament','ornament_pose','preview_mode','weapon_focus','weapon_secondary_visible','weapon_drawn','body_mod','emote','motion_options'))
                action=self.state.get('emote') or {}
                previous_action=self.good.get('emote') or {}
                same_action=(action.get('id'),action.get('phase'))==(previous_action.get('id'),previous_action.get('phase'))
                if self.state.get('preview_mode') == 'monster':
                    same_outfit = same_outfit and self.state.get('monster') == self.good.get('monster')
                if self.state.get('preview_mode') == 'pet':
                    same_outfit = same_outfit and all(self.state.get(field) == self.good.get(field)
                                                      for field in ('pet', 'pet_perched'))
                self.loading_kind=('正在准备动作…' if action and (not same_action or not same_outfit) else
                                   '正在调整视角…'if same_outfit else'正在绘制模版…')
            else:
                operation=arguments[0]if arguments and isinstance(arguments[0],str)else''
                self.loading_kind={'preset':'正在加载角色…','import':'正在导入预设…','create':'正在新建预设…','appearance_preview':'正在更新模型…',
                    'appearance_save':'正在保存预设…'}.get(operation,'正在准备预览…')
            self.sync_loading()
        return accepted

    def sync_loading(self):
        startup=self.engine is None or not self.engine.ready.done();busy=not self.closing and(startup or self.job is not None or self.effect_deferred is not None)
        text='正在加载角色…'if startup else self.loading_kind
        prominent=busy and text not in('正在调整视角…','正在保存预设…','正在刷新组件预览…')and not getattr(self,'live_edit_job',False)
        meter=getattr(self.engine,'transfer_progress',None)if self.engine else None
        transfer=meter.snapshot()if busy and meter else None
        from storage.transfer_progress import presentation
        fraction,text=presentation(transfer,text)
        progress=getattr(self.engine,'blend_progress',None) if busy else None
        if progress:text,fraction=progress
        for b in (self.blend_export_button,self.pmx_export_button):
            b.setEnabled(self.ready and not busy and not self.closing and self.state.get('preview_mode','character') in ('character','weapon') and not self.state.get('mount'))
        for spinner in(self.loading_spinner,self.footer_spinner):spinner.set_progress(fraction)
        self.loading_label.setText(tr_notice(text));self.loading_panel.setVisible(prominent)
        self.loading_spinner.set_running(prominent);self.footer_spinner.set_running(busy);self.status_dot.setVisible(not busy)
        if busy:self.status_label.setText(tr_notice(text))
        if self.editor:self.editor.spinner.set_running(busy)
        if self.editor:self.editor.spinner.set_progress(fraction)
        self.character_manager.update_state()
        self.sync_quick_preview_actions()
        self.emote_playback.sync()
        if self.fashion_dialog is not None:self.fashion_dialog.sync()

    def open_equipment_library(self, game, language):
        from catalog.equipment_library import EquipmentLibrary
        from catalog.source_catalogue import catalogue_path,with_benchmark_equipment
        base = catalogue_path(game, ROOT)
        catalogue=ROOT/'artifacts/cn-data/catalog.sqlite'
        bundled = base == catalogue
        benchmark=None
        if self.benchmark_path:
            from resources.benchmark_appearance import load_benchmark_equipment
            try:benchmark=load_benchmark_equipment(self.benchmark_path)
            except (OSError,ValueError,NotImplementedError):pass
        catalog=with_benchmark_equipment(base,ROOT,benchmark)
        return EquipmentLibrary(self.session_path.parent/'equipment-library.sqlite', catalog,
                                game=game if bundled and benchmark is None else None, read_saved_model_hints=bundled,
                                tag_catalogue=None if bundled and benchmark is None else catalogue,
                                language=language,base_catalog=base)

    def refresh_weapon_categories(self):
        from ui.qt_weapons import categories
        selected=self.weapon_category.currentData()
        with C.QSignalBlocker(self.weapon_category):
            self.weapon_category.clear();self.weapon_category._wardrobe_items={}
            add_choice(self.weapon_category,'全部武器类型',0)
            for identifier,name in categories(self.library.catalog,library=self.library):
                self.weapon_category.addItem(name,identifier)
            self.weapon_category.setCurrentIndex(max(0,self.weapon_category.findData(selected)))
        self.weapon_category.setToolTip(self.weapon_category.currentText())

    def language_changed(self):
        if hasattr(self,'browser'):
            self.adjust_density()
        library=getattr(self,'library',None)
        if library is None or self.closing:return
        library.language='en' if english() else 'chs'
        self.refresh_weapon_categories()
        if not self.ready:return
        self.items.clear();self.weapon_items.clear()
        self.refresh_dye_names()
        self.refresh_tag_picker()
        self.update_outfit()
        if self.state.get('preview_mode') == 'monster':
            self.monsters.load()
        if self.state.get('preview_mode') == 'pet':
            self.pets.load()
        self.display_status(self.raw_status)
        if self.emote_playback.dialog is not None:self.emote_playback.dialog.populate()
        if self.fashion_dialog is not None:self.fashion_dialog.populate()
        if self.mount_dialog is not None:self.mount_dialog.sync()
        self.load_catalog(restore={'page':self.page_index,'scroll':self.catalog.verticalScrollBar().value()})

    def poll_startup(self):
        if self.closing:return self.close()
        if self.engine is None:return
        if self.engine.ready.done() and getattr(self.engine, 'preview_startup_error', None) is not None:
            self.component_host.runtime.preview_failed(self.engine.preview_startup_error)
            self.engine.preview_startup_error = None
            self._preview_factory = None
        if self.library is None:
            if not self.library_future.done():self.root.after(30,self.poll_startup);return
            try:
                self.library=self.library_future.result();self.refresh_tag_picker()
                self.library.language='en' if english() else 'chs'
                self.refresh_weapon_categories()
                self.set_catalog_view(self.library.setting('icon_mode','1')=='1',persist=False)
            except Exception as error:self.message.set('装备标签库未能加载：'+str(error));self.loading_spinner.set_running(False);self.footer_spinner.set_running(False);return
        if not self.ready and self.engine.ready.done() and self.engine.status=='ready':
            self.studio=deepcopy(self.engine.studio)
            self.update_preview_rate()
            self.refresh_tag_picker()
        super().poll_startup()
        if self.ready:self.request_present()
        if not self.closed:self.sync_loading()

    def job_completed(self,future):
        if self.job is not None and self.job[0] is future:self.poll_job()

    def poll_job(self):
        super().poll_job()
        if self.closed:return
        if self.job is None and not self.dirty and self.emote_playback.reconcile():self.update_outfit()
        if self.present_requested:self.request_present()
        self.sync_loading()
        self.request_temporal_refinement()
        if self.editor and self.job is None:
            self.live_edit_job=False
            self.editor.set_busy(False)
            if '未完成'in self.raw_status:
                bind_text(self.editor.status, '操作未完成，已保留原模型和预设。');self.editor.status.setToolTip(self.raw_status)

    def close(self):
        if self.closed:return
        if self._component_switch:
            self._close_after_component = True
            return
        trace = getattr(self, 'preview_cadence_trace', None)
        if trace is not None:
            self.preview_cadence_trace = None
            trace.close()
        self.load_cancel.set()
        self.icon_load_cancel.set()
        if self.engine:self.engine.cancel_loading()
        self.level_timer.stop()
        self.occlusion_timer.stop()
        self.effect_timer.stop();self.effect_clock.pause(self.effect_last_frame)
        self.emote_playback.timer.stop();self.emote_playback.clock.pause();self.emote_playback.audio.close()
        self.monsters.stop()
        self.pets.stop()
        self.effect_deferred=None
        if self.present_timer is not None:self.root.after_cancel(self.present_timer);self.present_timer=None
        self.present_requested=False
        if not self.split_preview.shutdown():
            self.closing=True;self.ready=False;self.root.after(30,self.close);return
        if self.present_future is not None and not self.present_future.done():
            self.closing=True;self.ready=False;self.root.after(30,self.close);return
        if self.effect_future is not None and not self.effect_future.done():
            self.closing=True;self.ready=False;self.root.after(30,self.close);return
        for spinner in(self.loading_spinner,self.footer_spinner):spinner.set_running(False)
        if self.editor:self.editor.spinner.set_running(False)
        self.catalog_spinner.set_running(False)
        if self.catalog_timer is not None:self.root.after_cancel(self.catalog_timer);self.catalog_timer=None
        self.catalog_queued=None;self.catalog_pool.shutdown(wait=False,cancel_futures=True)
        if self.icon_timer is not None:self.root.after_cancel(self.icon_timer);self.icon_timer=None
        self.icon_pool.shutdown(wait=False,cancel_futures=True)
        # The icon pool also owns the equipment-library startup job. Let its
        # cancelled reads/SQLite context unwind before replacing this client.
        if not self.library_future.done()or any(not f.done()for f in self.pending_icons.values()):
            self.closing=True;self.ready=False;self.message.set('正在取消旧资源加载，请稍候…')
            self.root.after(30,self.close);return
        if self.engine is None:
            self.pose_library_session.close()
            self.component_host.shutdown()
            self.closing=True;self.closed=True;self.root.destroy();return
        super().close()
        if self.closed:
            self.pose_library_session.close()
            self.component_host.shutdown()

    def show_dialog(self,dialog,*,near_cursor=False,cursor=None):
        if self.window.testAttribute(C.Qt.WA_DontShowOnScreen):dialog.setAttribute(C.Qt.WA_DontShowOnScreen)
        self.dialogs.append(dialog)
        def finished(_result):
            if dialog in self.dialogs:self.dialogs.remove(dialog)
            if self.editor is dialog:self.editor=None
            self.character_manager.update_state()
            self.request_temporal_refinement()
            dialog.deleteLater()
        dialog.finished.connect(finished)
        if near_cursor:
            self.prepare_cursor_dialog(dialog,cursor)
        dialog.show()
        return dialog

    def confirm_previous_model(self,action):
        hold=self.engine.export_hold
        if not hold:return False
        box=W.QMessageBox(self.window)
        box.setWindowTitle('确认要导出的模型')
        box.setWindowModality(C.Qt.WindowModal)
        box.setIcon(W.QMessageBox.Warning)
        box.setTextFormat(C.Qt.PlainText)
        box.setText('上次预览失败，刚才的改动没有生效。')
        import r5_store as store
        def name(v):
            try:return store.get(v['id'])['name'][:60]
            except (OSError,ValueError,KeyError):return '本地编号 '+str(v.get('id',''))
        import r5_layers
        body,extras=r5_layers.split(self.good.get('body_mod'))
        worn=[v['mod'] for v in self.good['equipment'].values() if v.get('mod')]
        gear=', '.join(dict.fromkeys(name(v) for v in worn))
        info='身体　'+(name(body) if body else '原版')+'\n服装 MOD　'+(gear or '未使用')
        if extras:info+='\n体型扩展　'+'、'.join(name(v) for v in extras)
        box.setInformativeText('可取消后重新试穿，或继续导出当前显示的模型。\n\n'+info)
        previous=box.addButton('导出上次模型',W.QMessageBox.AcceptRole)
        cancel=box.addButton('取消',W.QMessageBox.RejectRole)
        box.setDefaultButton(cancel);box.setEscapeButton(cancel)
        def finished(_):
            if box.clickedButton() is previous and self.engine.confirm_retained_export(hold):
                self.message.set('已确认使用上次成功预览的模型。')
                action()
        box.finished.connect(finished)
        self.show_dialog(box)
        return True

    def export_blend(self):
        if not self.ready or self.closing:return
        if self.job is not None or self.dirty or self.effect_deferred is not None:
            self.message.set('预览正在更新，完成后即可导出 Blender 模型');return
        if self.confirm_previous_model(self.export_blend):return
        from qt_blend_export import export_dialog
        return self.show_dialog(export_dialog(self))

    def export_pmx(self):
        if not self.ready or self.closing:return
        if self.job is not None or self.dirty or self.effect_deferred is not None:
            self.message.set('预览正在更新，请完成后再导出 PMX');return
        if self.confirm_previous_model(self.export_pmx):return
        self.emote_playback.pause()
        from qt_pmx_export import export_dialog
        return self.show_dialog(export_dialog(self))

    def open_frame_export(self):
        if not self.ready or self.closing:return
        if self.job is not None or self.dirty or self.effect_deferred is not None:
            self.message.set('请等待当前预览完成，再保存当前帧。');return
        if self.good.get('preview_mode','character')!='character':return
        from ui.qt_frame_export import FrameExportDialog
        dialog=FrameExportDialog(self);self.show_dialog(dialog)
        C.QTimer.singleShot(0,dialog.generate)
        return dialog

    def open_fashion_accessories(self):
        if not self.ready or self.closing:
            return
        if self.fashion_dialog is not None:
            self.fashion_dialog.raise_()
            return self.fashion_dialog
        from ui.qt_fashion_accessories import FashionAccessoryDialog
        self.fashion_dialog = dialog = FashionAccessoryDialog(self)
        dialog.finished.connect(lambda _: setattr(self, 'fashion_dialog', None))
        return self.show_dialog(dialog, near_cursor=True)

    def open_mounts(self):
        if not self.ready or self.closing or self.state.get('preview_mode', 'character') != 'character':
            return
        if self.mount_dialog is not None:
            self.mount_dialog.raise_()
            return self.mount_dialog
        from ui.qt_mounts import MountDialog
        self.mount_dialog = dialog = MountDialog(self)
        dialog.finished.connect(lambda _: setattr(self, 'mount_dialog', None))
        return self.show_dialog(dialog, near_cursor=True)

    def can_change_preview_action(self):
        return (self.ready and not self.closing
                and self.state.get('preview_mode', 'character') == 'character'
                and (self.job is None or self.preview_draw_pending))

    def clear_preview_emote(self):
        if self.can_change_preview_action() and self.state.get('emote') and not self.state.get('mount'):
            self.emote_playback.stop()

    def select_fashion_accessory(self, identifier):
        if not self.can_change_preview_action() or self.state.get('mount'):
            return
        if identifier == self.state.get('ornament'):
            return
        self.emote_playback.pause()
        self.state.pop('emote', None)
        self.state.pop('ornament_pose', None)
        if identifier is None:
            self.state.pop('ornament', None)
        else:
            self.state['ornament'] = identifier
            self.state.pop('pose', None)
            self.component_pose.clear_active()
        self.update_outfit()
        self.queue_render()

    def select_mount(self, identifier):
        if not self.can_change_preview_action() or identifier == self.state.get('mount', {}).get('id'):
            return
        dialog = self.mount_dialog
        if dialog is not None:
            dialog.pause()
            dialog.resume = None
        self.emote_playback.pause()
        self.state.pop('emote', None)
        self.state.pop('mount', None)
        if identifier is not None:
            self.state['mount'] = {'id': identifier, 'motion': 'idle', 'time': 0.}
        self.update_outfit()
        self.queue_render()

    def sync_quick_preview_actions(self):
        character = self.state.get('preview_mode', 'character') == 'character'
        mounted = bool(self.state.get('mount'))
        allowed = self.can_change_preview_action()
        for group, clear, visible, selected in (
                (self.emote_controls, self.emote_clear_button, character and not mounted, self.state.get('emote')),
                (self.fashion_controls, self.fashion_clear_button, character and not mounted, self.state.get('ornament')),
                (self.mount_controls, self.mount_clear_button, character, mounted)):
            group.setVisible(visible)
            clear.setVisible(visible and bool(selected))
            clear.setEnabled(allowed)

    def prepare_cursor_dialog(self,dialog,cursor=None):
        dialog.ensurePolished()
        if dialog.layout():dialog.layout().activate()
        dialog.winId()
        self.place_equipment_dialog(dialog,cursor)

    def place_equipment_dialog(self,dialog,cursor=None):
        if cursor is None:cursor=G.QCursor.pos()
        screen=W.QApplication.screenAt(cursor)or self.window.screen()
        available=screen.availableGeometry();size=dialog.frameGeometry().size();margin=10
        x=max(available.left(),min(cursor.x()+margin,available.right()-size.width()+1))
        y=max(available.top(),min(cursor.y()+margin,available.bottom()-size.height()+1))
        dialog.move(C.QPoint(x,y))

    def open_settings(self,*,page=None):
        if self.settings_handler:
            if page is None:self.settings_handler()
            else:self.settings_handler(page=page)
            return
        from storage.settings import SettingsStore
        from ui.qt_settings import SettingsDialog
        store=SettingsStore()
        dialog=SettingsDialog(store,self.game,parent=self.window,storage_context=self.storage_identity,memory_release=self.release_memory,studio=self.studio,
                              dlaa_support=getattr(getattr(self.engine,'renderer',None),'dlaa_support',None),
                              component_catalog=self.component_host.catalog)
        dialog.select_page(page)
        self.connect_scene_settings(dialog,store)
        dialog.accepted.connect(lambda:self.apply_studio(dialog.saved_studio)
                                if dialog.saved_game==self.game and dialog.saved_benchmark==self.benchmark_path
                                else self.message.set('资源来源已保存，下次启动软件时生效'))
        self.show_dialog(dialog)

    def open_preview_scene_settings(self):
        if self.closing:
            return
        if self.preview_scene_dialog is not None:
            self.preview_scene_dialog.raise_()
            self.preview_scene_dialog.activateWindow()
            return self.preview_scene_dialog
        from storage.settings import SettingsStore
        from ui.qt_preview_scene import PreviewSceneDialog
        dialog = PreviewSceneDialog(self, self.studio_store or SettingsStore())
        self.preview_scene_dialog = dialog
        dialog.finished.connect(lambda _: setattr(self, 'preview_scene_dialog', None))
        return self.show_dialog(dialog, near_cursor=True)

    def connect_scene_settings(self,dialog,store):
        previous=deepcopy(self.studio)
        dialog.studio_dlaa.request_support = getattr(self,'request_dlaa_support',None)
        host = getattr(self, 'component_host', None)
        if host is not None:
            dialog.components.runtime = host.runtime
            dialog.components.change_handler = self.change_preview_component
            dialog.components.refresh()
        previewed = False
        def preview(value):
            nonlocal previewed
            previewed = True
            self.apply_studio(value)
        dialog.sceneUpdated.connect(preview)
        dialog.lightingRequested.connect(lambda value:self.open_lighting(store,value,previous))
        def finished(result):
            if previewed and result!=W.QDialog.Accepted and not dialog.lighting_handoff:self.apply_studio(previous)
        dialog.finished.connect(finished)

    def change_preview_component(self, identifier, enabled, complete):
        from storage.component_api import ComponentError

        if self.closing:
            complete('客户端正在关闭')
            return
        if getattr(self, '_component_switch', False):
            complete('正在更新组件预览，请稍候')
            return
        stage = self.component_host.runtime.stage_change(identifier, enabled)
        try:
            change = stage.__enter__()
        except (OSError, ValueError, RuntimeError) as error:
            complete(str(error))
            return
        if not change.affects_preview:
            try:
                stage.__exit__(None, None, None)
            except (OSError, ValueError, RuntimeError) as error:
                complete(str(error))
            else:
                complete(None)
            return
        if self.split_preview.split:
            error=ComponentError('Unavailable','请返回单屏后再切换预览资源组件。')
            stage.__exit__(type(error),error,error.__traceback__)
            complete(str(error))
            return
        if not self.ready or self.job is not None or self.effect_deferred is not None:
            error = ComponentError('Unavailable', '请等待当前预览完成，再切换组件')
            stage.__exit__(type(error), error, error.__traceback__)
            complete(str(error))
            return

        previous = self._preview_factory
        self._component_switch = True

        def switch(factory):
            try:
                return self.engine.switch_preview_assets(factory), None
            except (Exception, SystemExit) as error:
                try:
                    self.engine.write_error(error)
                except OSError:
                    pass
                return None, error

        def done(error):
            self._component_switch = False
            complete(error)
            if self._close_after_component:
                self.root.after(0, self.close)

        def finish(value):
            result, error = value
            if error is not None:
                stage.__exit__(type(error), error, error.__traceback__)
                done(str(error))
                return
            try:
                stage.__exit__(None, None, None)
            except (OSError, ValueError, RuntimeError) as failure:
                message = str(failure)
                if getattr(failure, 'code', None) != 'CleanupFailed':
                    def restore(value):
                        restored, restore_error = value
                        if restored is not None:
                            self.accept_result(restored)
                        done(message if restore_error is None else f'{message}；恢复预览失败：{restore_error}')
                    if not self.submit(switch, restore, previous):
                        done(f'{message}；未能安排预览恢复')
                    return
            else:
                message = None
            self._preview_factory = change.candidate
            if result is not None:
                self.accept_result(result)
            done(message)

        if not self.submit(switch, finish, change.candidate):
            error = ComponentError('Unavailable', '当前无法准备组件预览')
            stage.__exit__(type(error), error, error.__traceback__)
            done(str(error))

    def open_lighting(self,store,value,previous=None):
        existing=getattr(self,'lighting_dialog',None)
        if existing is not None:existing.raise_();existing.activateWindow();return existing
        from ui.qt_scene_lighting import LightingDialog
        previous=deepcopy(self.studio)if previous is None else previous
        dialog=LightingDialog(store,self.game,value,parent=self.window,place_light=self.current_light_position,camera_rotation=self.current_light_rotation);self.lighting_dialog=dialog
        dialog.previewRequested.connect(self.apply_studio)
        def finished(result):
            self.lighting_dialog=None
            if result!=W.QDialog.Accepted:self.apply_studio(previous)
        dialog.finished.connect(finished);self.apply_studio(value)
        return self.show_dialog(dialog)

    def current_light_position(self):
        if not self.ready or self.engine is None:return None
        return getattr(self.engine.renderer,'light_camera_position',None)

    def current_light_rotation(self):
        if not self.ready or self.engine is None:return None
        return getattr(self.engine.renderer,'light_camera_rotation',None)

    def release_memory(self):
        from concurrent.futures import Future
        result=Future()
        if not self.ready or self.engine is None or self.closing:
            result.set_exception(RuntimeError('请等待角色加载完成'));return result
        def work():
            try:return self.engine.release_memory(),None
            except Exception as error:return None,error
        def done(record):
            value,error=record
            if error is not None:
                self.message.set('释放内存未完成：'+str(error));result.set_exception(error)
            else:
                self.message.set('闲置内存缓存已清理，当前预览保留。');result.set_result(value)
        if not self.submit(work,done):result.set_exception(RuntimeError('请等待当前操作完成后重试'))
        return result

    def storage_identity(self):
        cache=getattr(self.engine,'characters',None)if self.engine is not None else None
        return deepcopy(cache.identity)if cache is not None else None

    def refresh_dye_names(self):
        if self.library is not None:
            for dye in self.boot['dyes']:
                native=dye.setdefault('native_name',dye['name'])
                dye['name']=self.library.display_name(dye['stain_id'],native,kind='dyes')
        self.dye_by_id={d['stain_id']:d for d in self.boot['dyes']}

    def refresh_boot(self):
        self.boot=self.engine.bootstrap();self.refresh_dye_names()
        selected=self.preset_combo.currentData()
        if self.character_manager.last_active!=self.boot['preset_id']:selected=self.boot['preset_id']
        self.preset_ids=[p['id']for p in self.boot['presets']];self.preset_combo.blockSignals(True);self.preset_combo.clear()
        for p in self.boot['presets']:
            text=p['name']+' · '+p['file_name']if p['name']!=p['file_name']else p['name']
            self.preset_combo.addItem(text,p['id']);self.preset_combo.setItemData(self.preset_combo.count()-1,text,C.Qt.ToolTipRole)
        selected=selected if selected in self.preset_ids else self.boot['preset_id']
        if selected in self.preset_ids:self.preset_combo.setCurrentIndex(self.preset_ids.index(selected))
        self.preset_combo.lineEdit().setCursorPosition(0)
        self.preset_combo.blockSignals(False)
        self.refresh_appearance_status(self.boot['appearance'])
        self.refresh_character_name()
        self.character_manager.last_active=self.boot['preset_id'];self.character_manager.update_state()
        if self.split_preview.split:
            self.split_preview.sync_presets();self.split_preview.refresh()
        self.component_presets.update(self.boot)

    def refresh_appearance_status(self,appearance):
        self.boot['appearance']=appearance
        mismatch=not appearance['model_matches_file']
        bind_text(self.appearance_label,'模型修改尚未保存到预设' if mismatch else '外观与已保存预设一致')
        self.appearance_label.setStyleSheet('color:'+('#dfbe88'if mismatch else MUTED)+';font-size:11px')
        parameters = appearance.get('rendered_parameters') or {}
        self.appearance_resource_warning.setVisible(
            parameters.get('appearance_format') == 9 and missing_benchmark_appearance(self.engine))

    def select_pose(self,pose_id):
        if not self.ready or self.closing:return
        if pose_id == 'pose-library':
            self.sync_pose_picker()
            self.open_pose_library()
            return
        from animation.pose_preview import validate_pose
        validate_pose(pose_id)
        if pose_id.startswith('weapon_')and not self.state.get('weapons',{}).get('MainHand',{}).get('item_id'):
            self.message.set('请先试穿主武器，再选择拔出武器姿势。');self.update_outfit();return
        self.emote_playback.pause();self.state.pop('emote',None);self.emote_playback.metadata=None
        self.state.pop('ornament_pose',None)
        if pose_id=='default':self.state.pop('pose',None)
        else:self.state['pose']=pose_id
        self.component_pose.clear_active()
        self.queue_render()

    def sync_pose_picker(self):
        pose = self.state.get('pose', 'default')
        engine = self.engine
        result = engine.last if engine is not None else None
        if pose == 'default' and result and result.get('external_pose'):
            pose = 'pose-library'
        self.pose_picker.setCurrentIndex(self.pose_picker.findData(pose))

    def open_pose_library(self):
        from ui.qt_pose_library import PosePanel

        if self.pose_library is None:
            self.pose_library = PosePanel(self.pose_library_session, self.window, layout=paths(),
                                          viewport=self.viewport)
            self.pose_library.place_beside_preview()
        self.pose_library.open_library()

    def select_weapon_state(self,drawn):
        if not self.ready or self.closing:return
        if drawn:self.state['weapon_drawn']=True
        else:self.state.pop('weapon_drawn',None)
        self.queue_render()

    def set_portrait_control(self, key, value):
        if (not self.ready or self.closing or self.state.get('preview_mode', 'character') != 'character'
                or self.emote_playback.portrait_locked):
            return
        from animation.portrait_pose import selection
        current = self.state.get('portrait', {})
        options = selection({**current, key: value}) if key else {}
        if options == current:
            return
        if options:
            self.state['portrait'] = options
        else:
            self.state.pop('portrait', None)
        self.sync_portrait_controls()
        self.queue_render()

    def face_current_camera(self, checked=None):
        following = self.state.get('portrait', {}).get('facing') is True
        if checked is None:
            checked = not following
        if checked:
            self.set_portrait_control('facing', True)
        elif following:
            self.set_portrait_control('facing', (self.state['yaw'], self.state['pitch']))

    def sync_portrait_controls(self):
        if self.preview_scene_dialog is not None:
            self.preview_scene_dialog.sync_portrait()
        playback = getattr(self, 'emote_playback', None)
        if playback is not None and playback.dialog is not None:
            playback.dialog.sync_portrait()

    def install_outfit_shortcuts(self, window):
        for key, redo in (('Ctrl+Z', False), ('Ctrl+Y', True), ('Ctrl+Shift+Z', True)):
            shortcut = G.QShortcut(G.QKeySequence(key), window)
            shortcut.setContext(C.Qt.WindowShortcut)
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(lambda redo=redo: self.step_outfit_history(redo=redo))

    def outfit_snapshot(self):
        from ui.qt_weapons import dye_settings as weapon_dyes
        return deepcopy({
            'worn': {key: self.state[key] for key in OUTFIT_FIELDS if key in self.state},
            'hidden': {key: getattr(self, key) for key in OUTFIT_HIDDEN_FIELDS},
            'dyes': self.dye_settings(),
            'weapon_dyes': weapon_dyes(self),
            'template': getattr(self, 'applied_template_id', None),
        })

    def restore_outfit_snapshot(self, snapshot):
        from ui.qt_weapons import dye_settings as weapon_dyes, save_dye_settings as save_weapon_dyes
        self.replace_worn(snapshot['worn'], self.state)
        for key, value in snapshot['hidden'].items():
            setattr(self, key, deepcopy(value))
        if snapshot['dyes'] != self.dye_settings():
            self.save_dye_settings(snapshot['dyes'])
        if snapshot['weapon_dyes'] != weapon_dyes(self):
            save_weapon_dyes(self, snapshot['weapon_dyes'])

    @staticmethod
    def replace_worn(worn, target):
        for key in OUTFIT_FIELDS:
            if key in worn:
                target[key] = deepcopy(worn[key])
            else:
                target.pop(key, None)

    def outfit_history_advanced(self, before):
        # Keep the last displayed outfit until the pending render succeeds.
        if self.outfit_rollback is None:
            self.outfit_rollback = (before, self.outfit_undo.copy(), self.outfit_redo.copy())
        self.outfit_revision += 1

    def finish_outfit_change(self, before):
        after = self.outfit_snapshot()
        if any(before[key] != after[key] for key in ('worn', 'hidden', 'dyes', 'weapon_dyes')):
            self.outfit_history_advanced(before)
            self.outfit_undo.append((before, after))
            del self.outfit_undo[:-OUTFIT_HISTORY_LIMIT]
            self.outfit_redo.clear()
        self.update_outfit()
        self.queue_render()

    def step_outfit_history(self, *, redo=False):
        if not self.ready or self.closing:
            return
        source, target = (self.outfit_redo, self.outfit_undo) if redo else (self.outfit_undo, self.outfit_redo)
        if not source:
            return
        current = self.outfit_snapshot()
        self.outfit_history_advanced(current)
        change = source.pop()
        target.append(change)
        previous, restored = change if redo else change[::-1]
        self.restore_outfit_snapshot(restored)
        if previous['template'] != restored['template'] and current['template'] == previous['template']:
            self.applied_template_id = restored['template']
        self.update_outfit()
        self.queue_render()

    def preview_checkpoint(self):
        if self.outfit_rollback is not None:
            return (self.outfit_revision, self.outfit_snapshot(),
                    self.outfit_undo.copy(), self.outfit_redo.copy())

    def preview_confirmed(self, checkpoint):
        if not self.dirty:
            for dialog in self.dialogs:
                if hasattr(dialog,'preview_finished'):dialog.preview_finished()
        if getattr(self,'pending_mod_styles',None):
            from qt_r5_gear import accept_styles
            accept_styles(self)
        if checkpoint is not None:
            revision, *snapshot = checkpoint
            self.outfit_rollback = None if revision == self.outfit_revision else tuple(snapshot)

    def preview_rendered(self,size,generation):
        # Startup's fixed-size preparation frame is retained on the GPU but
        # must never be presented as a temporary low-resolution character.
        current=(max(64,self.viewport.winfo_width()),max(64,self.viewport.winfo_height()))
        if generation!=self.generation or tuple(size)!=current:return
        self.preview_frame_ready=True
        self.request_present()

    def preview_rolled_back(self):
        self.pending_mod_styles={}
        hold=getattr(self.engine,'export_hold',None)
        if hold:
            from qt_r5_gear import Wardrobe
            for dialog in self.dialogs:
                if isinstance(dialog,Wardrobe):
                    dialog.after_preview=None
                    dialog.say('试穿失败，已保留上次模型。'+hold[1])
        if self.monster_playing():
            self.monsters.stop()
        if getattr(self, 'pets', None) is not None and self.state.get('preview_mode') == 'pet':
            self.pets.stop()
        if self.emote_playback.pending_play:
            self.emote_playback.pause()
        if self.emote_playback.portrait_locked:
            self.state.pop('portrait', None)
        if self.outfit_rollback is not None:
            snapshot, self.outfit_undo, self.outfit_redo = self.outfit_rollback
            self.restore_outfit_snapshot(snapshot)
            self.applied_template_id = snapshot['template']
            self.outfit_rollback = None

    def merge_preview_state(self, result):
        merged = super().merge_preview_state(result)
        if self.outfit_rollback is not None:
            self.replace_worn(self.state, merged)
        return merged

    def apply_outfit(self, record):
        if not self.ready or self.closing:
            self.message.set('请等待角色预览准备完成。')
            return False
        from ui.qt_weapons import save_dye_settings as save_weapon_dyes
        from app import filter_source_outfit
        try:
            worn = parse_state(record['state'])
            notices = filter_source_outfit(worn, self.engine.catalog_path)
        except (KeyError, ValueError) as error:
            self.message.set('模版未能应用：'+str(error))
            return False
        before = self.outfit_snapshot()
        self.replace_worn(worn, self.state)
        for key in OUTFIT_HIDDEN_FIELDS:
            getattr(self, key).clear()
        self.applied_template_id = record['id']
        self.save_dye_settings({slot: {key: choice[key] for key in ('first', 'second')}
                                for slot, choice in worn['equipment'].items()})
        save_weapon_dyes(self, {slot: {key: worn.get('weapons', {}).get(slot, {}).get(key, 0)
                                      for key in ('first', 'second')} for slot in WEAPONS})
        self.finish_outfit_change(before)
        if notices:W.QMessageBox.information(self.window,tr('操作说明'),'\n'.join(notices))
        return True

    def remove_equipment(self, slot):
        if not self.ready or self.closing:
            return
        before = self.outfit_snapshot()
        self.hidden_equipment.pop(slot, None)
        self.state['equipment'][slot] = {'item_id': None, 'first': 0, 'second': 0}
        self.finish_outfit_change(before)

    def toggle_slot_visibility(self,slot):
        if not self.ready or self.closing or self.job is not None:return
        if slot in WEAPONS:
            from weapons.weapons import selection
            before = self.outfit_snapshot()
            chosen=selection(self.state.get('weapons'))or {s:{'item_id':None,'first':0,'second':0}for s in WEAPONS}
            if slot in self.hidden_weapons:chosen[slot]=self.hidden_weapons.pop(slot)
            elif chosen[slot]['item_id']:self.hidden_weapons[slot]=deepcopy(chosen[slot]);chosen[slot]={'item_id':None,'first':0,'second':0}
            else:return
            if any(choice['item_id'] for choice in chosen.values()):self.state['weapons']=chosen
            else:self.state.pop('weapons',None)
            self.finish_outfit_change(before);return
        before = self.outfit_snapshot()
        if slot in self.hidden_equipment:
            self.state['equipment'][slot]=self.hidden_equipment.pop(slot)
        else:
            choice=self.state['equipment'][slot]
            if choice['item_id'] is None and not choice.get('mod'):return
            self.hidden_equipment[slot]=deepcopy(choice)
            self.state['equipment'][slot]={'item_id':None,'first':0,'second':0}
        self.finish_outfit_change(before)

    def clear_outfit(self):
        if not self.ready or self.closing:return
        before = self.outfit_snapshot()
        self.hidden_weapons.clear();self.state.pop('weapons',None)
        self.hidden_equipment.clear();self.hidden_facewear.clear();self.state.pop('facewear',None)
        for slot in SLOTS:self.state['equipment'][slot]={'item_id':None,'first':0,'second':0}
        self.finish_outfit_change(before)

    def open_facewear(self):
        if self.ready and not self.closing:self.select_slot('Facewear')

    def slot_key(self):return next(s for s,n in UI_SLOTS.items()if n==self.slot.get())

    def set_preview_mode(self,mode):
        if not self.ready or self.closing:return
        current=self.state.get('preview_mode','character')
        if mode==current:return
        camera_mode = 'pet_perched' if current == 'pet' and self.state.get('pet_perched') else current
        if mode != 'character':
            self.emote_playback.pause()
            self.state.pop('emote', None)
        if current == 'monster':
            self.monster_selection = {key:self.state.pop(key) for key in ('monster', 'monster_time', 'monster_effects') if key in self.state}
            self.monsters.stop()
        if current == 'pet':
            self.pets.stop()
            self.pet_selection = {key:self.state.pop(key) for key in ('pet', 'pet_perched', 'pet_effects', 'pet_time') if key in self.state}
        if mode == 'monster':
            self.pause_effects()
            self.state.update(self.monster_selection)
            self.monsters.load()
        if mode == 'pet':
            self.pause_effects()
            self.state.update(self.pet_selection)
        target = 'pet_perched' if mode == 'pet' and self.state.get('pet_perched') else mode
        self.switch_mode_camera(camera_mode, target)
        if mode=='character':self.state.pop('preview_mode',None)
        else:self.state['preview_mode']=mode
        self.update_outfit();self.queue_render()

    def switch_mode_camera(self, current, target):
        default = dict(yaw=0., pitch=0., pan=0., pan_x=0., zoom=1., roll=0.)
        self.mode_cameras[current] = {k:self.state.get(k, value) for k, value in default.items()}
        fallback = self.mode_cameras.get('character', default) if target == 'pet_perched' else default
        self.state.update(self.mode_cameras.get(target, fallback))

    def weapon_parts_toggled(self,checked):
        if not self.ready:return
        if checked:self.state.pop('weapon_secondary_visible',None)
        else:self.state['weapon_secondary_visible']=False
        self.queue_render()

    def choose_weapon(self,identifier,slot):
        if not self.ready or self.closing:return
        from weapons.weapons import selection
        from ui.qt_weapons import metadata,dye_settings
        chosen=selection(self.state.get('weapons'))or {s:{'item_id':None,'first':0,'second':0}for s in WEAPONS}
        row=metadata(identifier,self.library.catalog,library=self.library)if identifier else{}
        if identifier and row['slot']!=slot:raise ValueError('武器部位不匹配')
        before = self.outfit_snapshot()
        self.hidden_weapons.pop(slot,None)
        if row:
            self.weapon_items[identifier]=row;settings=dye_settings(self)[slot];chosen[slot]={'item_id':identifier,'first':settings['first']if row['dye_count']>=1 else 0,'second':settings['second']if row['dye_count']>=2 else 0}
            if slot=='MainHand'and json.loads(row['slot_rules']).get('OffHand',0)<0:chosen['OffHand']={'item_id':None,'first':0,'second':0};self.hidden_weapons.pop('OffHand',None)
        else:chosen[slot]={'item_id':None,'first':0,'second':0}
        if any(c['item_id']for c in chosen.values()):self.state['weapons']=chosen
        else:self.state.pop('weapons',None)
        self.state['weapon_focus']=slot
        self.finish_outfit_change(before)

    def choose_facewear(self,identifier,slot=None):
        if not self.ready or self.closing:return
        from character.facewear import catalogue,selection
        if identifier:slot=catalogue()[2][identifier]['slot']
        if slot not in(0,1):return
        before = self.outfit_snapshot()
        chosen=selection(self.state.get('facewear'));chosen[slot]=identifier;self.hidden_facewear.pop(slot,None)
        if any(chosen):self.state['facewear']=chosen
        else:self.state.pop('facewear',None)
        self.finish_outfit_change(before)

    def toggle_facewear(self,slot):
        if not self.ready or self.closing:return
        from character.facewear import selection
        before = self.outfit_snapshot()
        chosen=selection(self.state.get('facewear'))
        if chosen[slot]:self.hidden_facewear[slot]=chosen[slot];chosen[slot]=0
        elif slot in self.hidden_facewear:chosen[slot]=self.hidden_facewear.pop(slot)
        else:return
        if any(chosen):self.state['facewear']=chosen
        else:self.state.pop('facewear',None)
        self.finish_outfit_change(before)

    def worn_item(self,slot,choice,item):
        if not choice or not choice.get('mod'):return item
        from qt_r5_gear import display_item
        item=display_item(choice,item)
        preview=getattr(self.engine,'last',None) or {}
        confirmed=preview.get('state',{}).get('equipment',{}).get(slot,{})
        if (item.get('dye_count',0)>1 and slot in preview.get('mod_single_dye',())
            and confirmed.get('item_id')==choice.get('item_id') and confirmed.get('mod')==choice['mod']):
            item=dict(item,dye_count=1,tags=[*item.get('tags',()),'当前 MOD 材质仅支持第 1 区染色'])
        return item

    def update_outfit(self):
        if hasattr(self, 'monsters'):
            mode = self.state.get('preview_mode')
            library = self.monsters if mode == 'monster' else self.pets if mode == 'pet' else self.browser
            self.browser_stack.setCurrentWidget(library)
            if not self.preview_fullscreen.active:
                self.dressing.setVisible(library is self.browser)
            self.monsters.sync()
            if mode == 'pet':
                self.pets.load()
            self.pets.sync()
        self.undo_outfit_button.setEnabled(bool(self.outfit_undo) and self.ready and not self.closing)
        self.redo_outfit_button.setEnabled(bool(self.outfit_redo) and self.ready and not self.closing)
        self.clear_outfit_dyes_button.setEnabled(self.ready and not self.closing
                                               and any(self.outfit_dye_rows()))
        if not self.boot:return
        body = self.catalogue_benchmark_body()
        if body != getattr(self, '_catalogue_benchmark_body', None):
            self._catalogue_benchmark_body = body
            for index in range(self.catalog.count()):
                self.mark_catalogue_item(self.catalog.item(index))
            for dialog in self.dialogs:
                if isinstance(dialog, RelatedEquipmentDialog):
                    dialog.refresh_try_on()
        if self.library is not None:self.dye_settings()
        for slot,choice in self.state['equipment'].items():
            if choice['item_id'] or choice.get('mod'):self.hidden_equipment.pop(slot,None)
            hidden=slot in self.hidden_equipment
            choice=self.hidden_equipment.get(slot,choice)
            if choice['item_id']and choice['item_id']not in self.items:
                result=equipment_rows(slot,str(choice['item_id']),library=self.library);self.items.update({r['item_id']:r for r in result['items']})
            self.outfit_cards[slot].display(choice,self.worn_item(slot,choice,self.items.get(choice['item_id'],{})),slot==self.slot_key(),hidden)
        for card in self.facewear_cards.values():card.refresh()
        from ui.qt_weapons import metadata as weapon_metadata
        for slot,card in self.weapon_cards.items():
            chosen=self.state.get('weapons',{}).get(slot,{'item_id':None,'first':0,'second':0});hidden=slot in self.hidden_weapons;chosen=self.hidden_weapons.get(slot,chosen);identifier=chosen['item_id']
            if identifier and identifier not in self.weapon_items:self.weapon_items[identifier]=weapon_metadata(identifier,self.library.catalog,library=self.library)
            card.display(chosen,self.weapon_items.get(identifier,{}),slot==self.slot_key(),hidden)
        for dialog in self.dialogs:
            if hasattr(dialog,'sync_dyes'):
                dialog.sync_dyes()
            if hasattr(dialog,'sync_body'):
                dialog.sync_body()
        count=sum(bool(identifier) for _, identifier, _ in self.outfit_slots())
        self.worn_count.setText('1 item' if english() and count == 1 else tr_format('{} 件', count))
        self.preview_picker.setCurrentIndex(self.preview_picker.findData(self.state.get('preview_mode','character')))
        self.preview_picker.setEnabled(self.ready);self.weapon_parts_check.setVisible(self.group==WEAPONS and bool(self.state.get('weapons')))
        self.weapon_parts_check.blockSignals(True);self.weapon_parts_check.setChecked(self.state.get('weapon_secondary_visible',True));self.weapon_parts_check.blockSignals(False)
        view_mode = self.state.get('preview_mode', 'character')
        weapon_view = view_mode == 'weapon'
        character_view = view_mode == 'character'
        mounted = character_view and bool(self.state.get('mount'))
        self.frame_export_button.setVisible(character_view)
        self.frame_export_button.setEnabled(self.ready and not self.closing)
        self.sync_portrait_controls()
        self.hide_character_check.setVisible(character_view)
        self.pose_picker.setVisible(character_view and not mounted);self.weapon_state_picker.setVisible(weapon_view)
        self.emote_button.setEnabled(self.ready and not self.closing)
        self.fashion_button.setEnabled(self.ready and not self.closing)
        self.mount_button.setEnabled(self.ready and not self.closing)
        self.sync_quick_preview_actions()
        if self.mount_dialog is not None:self.mount_dialog.sync()
        if self.fashion_dialog is not None:self.fashion_dialog.sync()
        record=self.emote_playback.metadata if self.state.get('emote')else None
        if record:
            name=authored_name('fashion-action' if record.get('ornament_skill') else 'emote',record['id'],record['name'])
            self.emote_button.setText(tr('动作：')+G.QFontMetrics(self.emote_button.font()).elidedText(name,C.Qt.ElideRight,90))
        else:bind_text(self.emote_button,'动作库')
        self.weapon_state_picker.setEnabled(self.ready and not self.closing)
        self.weapon_state_picker.setCurrentIndex(self.weapon_state_picker.findData(self.state.get('weapon_drawn',False)))
        if self.state.get('pose','default').startswith('weapon_')and not self.state.get('weapons',{}).get('MainHand',{}).get('item_id'):self.state.pop('pose',None)
        self.pose_picker.setEnabled(self.ready and not self.closing and not weapon_view)
        self.sync_pose_picker()
        self.head_check.blockSignals(True);self.head_check.setChecked(self.state.get('visor',False));self.head_check.blockSignals(False)
        last=getattr(self.engine,'last',None)or{}
        visor=last.get('visor',{})
        supported=not weapon_view and bool(visor.get('supported')and visor.get('displayed')and visor.get('item_id')==self.state['equipment']['Head']['item_id'])
        rendered=last.get('state',{}).get('equipment',{})
        ear_toggle=not weapon_view and self.state['head_visible'] and last.get('viera_ear_toggle',False) and all(
            rendered.get(slot,{}).get('item_id')==self.state['equipment'][slot]['item_id'] for slot in ('Head','Body'))
        self.head_options.setVisible(ear_toggle)
        self.head_options.setEnabled(self.ready and not self.closing and ear_toggle)
        self.head_check.setVisible(supported and not ear_toggle)
        self.head_check.setEnabled(self.ready and not self.closing and supported)
        bind_text(self.head_check, '切换当前头饰的游戏原生调整状态，不播放过渡动画。'if supported else'当前头部装备不支持调整，或未显示。', 'setToolTip')
        self.effects_check.blockSignals(True);self.effects_check.setChecked(self.state['effects_visible']);self.effects_check.blockSignals(False)
        self.hide_character_check.blockSignals(True);self.hide_character_check.setChecked(not self.state.get('character_visible',True));self.hide_character_check.blockSignals(False)
        self.hide_character_check.setEnabled(self.ready and not self.closing)
        if not self.state['effects_visible']:self.pause_effects()
        self.effects_play.setEnabled(self.ready and self.state['effects_visible'])
        self.zoom_label.setText(f"{self.state['zoom']*100:.0f}%")
        self.camera_roll_input.blockSignals(True);self.camera_roll_input.setValue(self.state.get('roll',0));self.camera_roll_input.blockSignals(False)
        for yaw,b in self.camera_buttons:b.setChecked(abs((self.state['yaw']-yaw+180)%360-180)<.01)
        for s,b in self.slot_buttons.items():b.setChecked(s==self.slot_key())
        face=self.slot_key()=='Facewear'
        weapon=self.slot_key()in WEAPONS
        current=self.state.get('facewear',[0,0])[0]if face else self.state.get('weapons',{}).get(self.slot_key(),{}).get('item_id')if weapon else self.state['equipment'][self.slot_key()]['item_id']
        if face:
            from character.facewear import catalogue
            model=catalogue()[2].get(current,{}).get('style_id')
        else:model=(self.weapon_items if weapon else self.items).get(current,{}).get('model_set')
        for i in range(self.catalog.count()):
            item=self.catalog.item(i);row=item.data(C.Qt.UserRole)
            item.setData(C.Qt.UserRole+1,bool(row.get('facewear'))==face and bool(row.get('weapon'))==weapon and(row['model_set']==model if row.get('is_group')else row['item_id']==current))
        if not self.catalog.selectedItems():
            for i in range(self.catalog.count()):
                item=self.catalog.item(i)
                if item.data(C.Qt.UserRole+1):self.catalog.setCurrentItem(item);break
        for card in self.facewear_cards.values():card.setProperty('selected',face);polish(card)

    def rebuild_part_tabs(self):
        while self.part_bar.count():
            item=self.part_bar.takeAt(0)
            if item.widget():item.widget().hide();item.widget().deleteLater()
        self.slot_buttons={}
        for slot in self.group:
            b=button(UI_SLOTS[slot],lambda s=slot:self.select_slot(s));b.setProperty('slotTab',True);b.setCheckable(True)
            b.setStyleSheet('padding:7px 3px;');b.setMinimumWidth(0)
            b.setChecked(UI_SLOTS[slot]==self.slot.get());self.part_bar.addWidget(b);self.slot_buttons[slot]=b

    def switch_group(self,group):
        self.group=group
        for buttons in(self.browse_groups,self.outfit_tabs):
            for b,(_,parts)in zip(buttons,BROWSE_GROUPS):b.setChecked(parts==group)
        for slot,card in self.outfit_cards.items():card.setVisible(slot in group)
        for card in self.facewear_cards.values():card.setVisible(group==ARMOR)
        for card in self.weapon_cards.values():card.setVisible(group==WEAPONS)
        self.weapon_category.setVisible(group==WEAPONS)
        self.rebuild_part_tabs()
        if self.slot_key()not in group:self.select_slot(group[0])

    def select_slot(self,slot):
        if not self.boot:return
        group=ARMOR if slot in ARMOR else WEAPONS if slot in WEAPONS else ACCESSORIES
        self.slot.set(UI_SLOTS[slot]);self.folder=None;self.outer=None;self.cancel_search()
        if group!=self.group:self.switch_group(group)
        face=slot=='Facewear';weapon=slot in WEAPONS
        for control in(self.min_level,self.max_level):control.setEnabled(not face)
        self.tag_picker.setEnabled(not face);self.tag_summary.setEnabled(not face)
        self.favorite_filter.setEnabled(not face and not weapon)
        self.refresh_tag_picker()
        bind_text(self.search, '搜索面饰名称、颜色或编号；同款颜色归在一个目录。'if face else'空格分隔多个条件（同时满足）。#标签、标签:礼服 只搜索标签。', 'setToolTip')
        self.update_outfit()
        card=self.facewear_cards.get(0)if face else self.weapon_cards[slot]if weapon else self.outfit_cards[slot]
        if card is not None:self.outfit_scroll.ensureWidgetVisible(card)
        if weapon:self.state['weapon_focus']=slot
        self.load_catalog(locate_item=self.state.get('facewear',[0,0])[0]if face else self.state.get('weapons',{}).get(slot,{}).get('item_id')if weapon else self.state['equipment'][slot]['item_id'])
        if weapon and self.state.get('preview_mode')=='weapon':self.queue_render()

    def search_changed(self,text):self.query.value=text;self.schedule_search()

    def color_swatch_icon(self,color,*,unavailable=False,metallic=False):
        if unavailable:return swatch_icon(color,unavailable=True)
        if self.swatch_layers is None and not self.swatch_failed and self.engine and self.engine.item_icons and not self.closing and -1 not in self.pending_icons:
            self.pending_icons[-1]=self.icon_pool.submit(self.engine.item_icons.color_swatch_layers_png)
            if self.icon_timer is None:self.icon_timer=self.root.after(30,self.poll_icons)
        key=(color,bool(metallic),self.swatch_layers is not None)
        if key not in self.swatch_icons:self.swatch_icons[key]=swatch_icon(color,layers=self.swatch_layers,metallic=metallic)
        self.swatch_icons.move_to_end(key)
        while len(self.swatch_icons)>256:self.swatch_icons.popitem(last=False)
        return self.swatch_icons[key]

    def icon(self,identifier):
        if not identifier:return G.QIcon()
        if identifier not in self.icons:
            if self.engine and self.engine.item_icons and identifier not in self.pending_icons and not self.closing:
                self.pending_icons[identifier]=self.icon_pool.submit(self.engine.item_icons.png,identifier)
                if self.icon_timer is None:self.icon_timer=self.root.after(30,self.poll_icons)
            return G.QIcon()
        self.icons.move_to_end(identifier)
        while len(self.icons)>384:self.icons.popitem(last=False)
        return self.icons[identifier]

    def poll_icons(self):
        self.icon_timer=None
        if self.closing:return
        changed=set()
        for identifier,future in list(self.pending_icons.items()):
            if not future.done():continue
            self.pending_icons.pop(identifier)
            if identifier==-1:
                try:
                    image=G.QImage.fromData(future.result())
                    if image.size()!=C.QSize(80,40):raise ValueError('Invalid native swatch layers')
                    self.swatch_layers=image;self.swatch_icons.clear()
                except Exception:self.swatch_failed=True
                changed.add(-1);continue
            try:
                image=G.QPixmap();image.loadFromData(future.result());self.icons[identifier]=G.QIcon(image)
            except Exception:self.icons[identifier]=G.QIcon()
            changed.add(identifier)
        if changed:
            if self.state.get('preview_mode') == 'pet':
                self.pets.load_icons()
            menu = getattr(self, 'active_equipment_menu', None)
            if menu is not None:
                for identifier in changed & menu.icon_actions.keys():
                    for action in menu.icon_actions[identifier]:
                        action.setIcon(self.icons[identifier])
            if self.editor:self.editor.refresh_icons(changed)
            for i in range(self.catalog.count()):
                item=self.catalog.item(i);identifier=item.data(C.Qt.UserRole).get('icon_id')
                if identifier in changed:item.setIcon(self.icons[identifier])
            for card in [*self.outfit_cards.values(),*self.weapon_cards.values()]:
                key=getattr(card,'display_key',None)
                if key and (-1 in changed or key[3]in changed or any(self.library.dye_icon(stain)in changed for stain in key[1:3]if stain)):
                    card.display_key=None
            for dialog in self.dialogs:
                if getattr(dialog,'icon_id',None)in changed:dialog.icon_label.setPixmap(self.icons[dialog.icon_id].pixmap(60,60))
                if dialog is not self.editor and hasattr(dialog,'refresh_icons'):dialog.refresh_icons(changed)
            self.update_outfit()
        if self.pending_icons:self.icon_timer=self.root.after(30,self.poll_icons)

    def populate_catalog(self,rows,append=False):
        if not append:self.catalog.clear()
        for row in rows:
            item=W.QListWidgetItem(row['name']);item.setData(C.Qt.UserRole,row);item.setIcon(self.icon(row.get('icon_id')))
            self.mark_catalogue_item(item)
            self.catalog.addItem(item)

    def catalogue_benchmark_body(self):
        return (getattr(self.engine, 'last', None) or {}).get('benchmark_body')

    def benchmark_try_on_notice(self, row):
        if not is_local_item(row.get('item_id')) or row.get('weapon'):
            return ''
        body = self.catalogue_benchmark_body()
        assets = getattr(getattr(self.engine, 'benchmark_appearance', None), 'equipment', None)
        entry = assets.items.get(row['item_id']) if assets is not None else None
        if body is None or entry is None or entry['slot'] not in (*ARMOR, 'Ears'):
            return ''
        from character.equipment import benchmark_body_names, benchmark_preview_parts
        targets = benchmark_preview_parts(entry)
        if body in targets:
            return ''
        names = (', ' if english() else '、').join(map(tr, benchmark_body_names(targets)))
        return (tr_format('当前体型不可试穿。可试穿体型：{}', names) if names
                else tr('当前体型不可试穿'))

    def mark_catalogue_item(self, item):
        row = item.data(C.Qt.UserRole)
        notice = self.benchmark_try_on_notice(row)
        item.setData(CATALOGUE_BLOCKED_ROLE, bool(notice))
        item.setToolTip(self.equipment_tooltip(row, notice))

    def equipment_tooltip(self,row,notice=''):
        if row.get('facewear'):
            hint=tr_format(' · {} 色 · 单击试穿首款，双击进入颜色目录',row['group_count']) if row.get('is_group') and row.get('group_count',1)>1 else tr('\n面饰 · 点击试穿')
            return row['name']+hint
        folder=row.get('is_group')and row.get('group_count',1)>1
        tooltip=row['name']+(tr_format(' · 同模 {} 款',row['group_count']) if folder else '')
        actions=tr('右键查看详情、编辑标签' if row.get('weapon') else '右键查看详情、编辑标签和收藏')
        favorite=tr('含收藏款式' if folder else '已收藏')+'\n' if row.get('favorite') else ''
        tags=tr('代表款标签：' if folder else '标签：')+(' / '.join(map(tr,row.get('tags',[]))) or tr('暂无标签'))
        folder_hint = tr('双击进入目录' if notice else '单击试穿目录第一件，双击进入目录') if folder else ''
        return '\n'.join(part for part in (tooltip, notice, folder_hint, favorite+tags, actions) if part)

    def set_catalog_view(self,icons,persist=True):
        self.icon_mode=bool(icons);self.view_toggle.setChecked(self.icon_mode)
        bind_text(self.view_toggle,'图标' if self.icon_mode else '列表');bind_text(self.view_toggle, '切换图标 / 列表显示', 'setToolTip')
        if self.icon_mode:
            self.catalog.setViewMode(W.QListView.IconMode);self.catalog.setResizeMode(W.QListView.Adjust)
            self.catalog.setMovement(W.QListView.Static);self.catalog.setWrapping(True)
            self.catalog.setGridSize(C.QSize(72,78));self.catalog.setItemDelegate(IconEquipmentDelegate(self.catalog,use_item_selection=True))
        else:
            self.catalog.setViewMode(W.QListView.ListMode);self.catalog.setWrapping(False);self.catalog.setGridSize(C.QSize())
            self.catalog.setItemDelegate(EquipmentDelegate(self.catalog,use_item_selection=True))
        self.catalog.doItemsLayout()
        if persist and self.library:self.library.set_setting('icon_mode','1'if self.icon_mode else'0')

    def toggle_catalog_view(self):self.set_catalog_view(not self.icon_mode)

    def refresh_tag_picker(self):
        if not self.library:return
        self.tag_picker.blockSignals(True);self.tag_picker.clear();self.tag_picker.addItem('',None)
        slot=self.slot_key()
        category=self.weapon_category.currentData() if slot in WEAPONS else 0
        for row in self.library.tags(slot,weapon_category=category):
            self.tag_picker.addItem(tr(row['tag'])+f" ({row['count']})",row['tag'])
        self.tag_picker.blockSignals(False)

    def pick_tag(self,index):
        tag=self.tag_picker.itemData(index);self.tag_picker.setCurrentIndex(0);self.tag_picker.clearEditText()
        # The native completer can finish writing its text after activation.
        C.QTimer.singleShot(0,lambda:(self.tag_picker.setCurrentIndex(0),self.tag_picker.clearEditText())if not self.closing else None)
        if tag and tag not in self.active_tags:self.active_tags.append(tag);self.filters_changed()

    def clear_tag_filters(self):self.active_tags=[];self.filters_changed()

    def remove_tag_filter(self, tag):
        if tag in self.active_tags:
            self.active_tags.remove(tag)
            self.filters_changed()

    def populate_tag_filter_menu(self):
        menu = self.tag_filter_menu
        menu.clear()
        for tag in self.active_tags:
            action = menu.addAction(((tr('移除「') + tag.replace('&', '&&')) + '」'))
            action.triggered.connect(lambda checked=False, value=tag: self.remove_tag_filter(value))
        if len(self.active_tags) > 1:
            menu.addSeparator()
            menu.addAction(tr('清除全部标签'), self.clear_tag_filters)

    def level_bounds(self):return self.min_level.value()or None,self.max_level.value()or None

    def filter_signature(self):return False,tuple(self.active_tags),self.level_bounds()

    def level_changed(self,control):
        low,high=self.level_bounds()
        if low is not None and high is not None and low>high:
            other=self.max_level if control is self.min_level else self.min_level
            other.blockSignals(True);other.setValue(control.value());other.blockSignals(False)
        self.level_timer.start()

    def reset_filters(self):
        self.weapon_category.setCurrentIndex(0)
        self.refresh_tag_picker()
        self.level_timer.stop();self.cancel_search();self.search.blockSignals(True);self.query.set('');self.search.clear();self.search.blockSignals(False)
        for control in(self.min_level,self.max_level):control.blockSignals(True);control.setValue(0);control.blockSignals(False)
        self.favorite_filter.setChecked(False);self.active_tags=[];self.tag_picker.setCurrentIndex(0);self.tag_picker.clearEditText();self.filters_changed()

    def filters_changed(self):
        self.level_timer.stop()
        self.tag_summary.setVisible(bool(self.active_tags));text=' + '.join(map(tr,self.active_tags))
        self.tag_summary.setText(G.QFontMetrics(self.tag_summary.font()).elidedText(tr('标签：')+text,C.Qt.ElideRight,235))
        self.tag_summary.setToolTip(((tr('同时满足：') + text) + tr('\n点击管理已选标签')));self.load_catalog()

    def refresh_library(self):
        if self.slot_key()=='Facewear':return
        if self.slot_key()in WEAPONS:
            self.refresh_tag_picker()
            self.library.annotations(self.rows)
            if self.outer:self.library.annotations(self.outer['rows'])
            for i,row in enumerate(self.rows):
                item=self.catalog.item(i)
                if item:item.setData(C.Qt.UserRole,row);item.setToolTip(self.equipment_tooltip(row))
            return
        self.refresh_tag_picker();self.library.refresh_annotations(self.rows,self.slot_key())
        for i,row in enumerate(self.rows):
            if i>=self.catalog.count():break
            item=self.catalog.item(i);item.setData(C.Qt.UserRole,row);item.setToolTip(self.equipment_tooltip(row))
        self.catalog.viewport().update()
        if self.outer:self.library.refresh_annotations(self.outer['rows'],self.slot_key())
        for choice in self.state['equipment'].values():
            if choice['item_id']:self.items[choice['item_id']]=self.library.item(choice['item_id'])
        self.update_outfit()

    def toggle_favorite(self,identifier):
        if not self.library:return
        try:
            row=self.library.item(identifier);self.library.set_favorite(identifier,not row['favorite']);self.refresh_library()
            self.message.set('已取消装备收藏'if row['favorite']else'装备已收藏')
            for dialog in self.dialogs:
                if isinstance(dialog,FavoriteEquipmentDialog):dialog.populate()
        except Exception as error:self.message.set('收藏未能保存：'+str(error))

    def open_favorites(self):
        if not self.library:return
        slot=self.slot_key()
        if slot not in SLOTS:return
        for dialog in self.dialogs:
            if isinstance(dialog,FavoriteEquipmentDialog)and dialog.slot==slot:
                dialog.populate();dialog.show();dialog.raise_();dialog.activateWindow();return dialog
        return self.show_dialog(FavoriteEquipmentDialog(self,slot),near_cursor=True)

    def catalog_context(self,position):
        item=self.catalog.itemAt(position)
        if not item:return
        if item.data(C.Qt.UserRole).get('facewear')or item.data(C.Qt.UserRole).get('weapon'):
            row=item.data(C.Qt.UserRole);menu=W.QMenu(self.catalog)
            if row.get('weapon') and self.library:
                menu.addAction(tr('查看详情 / 编辑标签'),lambda:self.open_equipment_details(row))
            if row.get('weapon'):
                self.add_item_wiki_action(menu, row['name'])
            menu.addAction(tr('复制名称'),lambda:W.QApplication.clipboard().setText(row['name']))
            menu.addAction((tr('打开款式目录') if row.get('is_group') else tr('试穿')),lambda:self.activate_item(item))
            try:menu.exec(self.catalog.viewport().mapToGlobal(position))
            finally:menu.deleteLater()
            return
        if not self.library:return
        self.exec_equipment_menu(item, self.catalog.viewport().mapToGlobal(position))

    def add_item_wiki_action(self, menu, name):
        menu.addAction(tr('在 FF14 Wiki 查看'), lambda: self.open_item_wiki(name))

    def open_item_wiki(self, name):
        title = quote(name, safe='')
        url = C.QUrl.fromEncoded(('https://ff14.huijiwiki.com/wiki/%E7%89%A9%E5%93%81:' + title).encode('ascii'))
        if not G.QDesktopServices.openUrl(url):
            self.message.set('未能打开 FF14 Wiki，请检查默认浏览器设置。')

    def weapon_context(self, slot, position):
        choice = self.state.get('weapons', {}).get(slot, {})
        if not choice.get('item_id'):
            choice = self.hidden_weapons.get(slot)
        if not choice or not choice.get('item_id'):
            return
        from ui.qt_weapons import metadata
        item = self.weapon_items.get(choice['item_id']) or metadata(choice['item_id'],self.library.catalog,library=self.library)
        card = self.weapon_cards[slot]
        menu = W.QMenu(card)
        self.add_item_wiki_action(menu, item['name'])
        try:
            menu.exec(card.mapToGlobal(position))
        finally:
            menu.deleteLater()

    def equipment_context_menu(self,item):
        row=item.data(C.Qt.UserRole);menu=W.QMenu(self.catalog)
        menu.icon_actions = {}
        menu.addAction(tr('查看详情 / 编辑标签'),lambda:self.open_equipment_details(row))
        exact=self.library.item(row['item_id']);folder=row.get('is_group')and row.get('group_count',1)>1
        self.add_item_wiki_action(menu, exact['name'])
        menu.addAction(tr('复制装备名称'),lambda:W.QApplication.clipboard().setText(exact['name']))
        text=('取消收藏'if exact['favorite']else'收藏装备')+('（目录代表款式）'if folder else'')
        menu.addAction(text,lambda:self.toggle_favorite(row['item_id']))
        if folder:menu.addAction(tr('打开同模目录'),lambda:self.activate_item(item))
        else:
            related=menu.addMenu(tr('同套装备'));menu.related_menus=[related]
            groups=self.library.related_equipment(row['item_id'])
            if groups:
                related.addAction(tr('查看同套装备…'),lambda:self.open_related_equipment(row['item_id']))
                related.addSeparator()
                for group in groups:
                    target=related.addMenu(group['name'])if len(groups)>1 else related
                    target.setToolTipsVisible(True)
                    if target is not related:menu.related_menus.append(target)
                    if group.get('inferred'):
                        hint=target.addAction(tr('名称关联候选，请确认款式'));hint.setEnabled(False)
                    for member in group['items']:
                        if member['item_id']==row['item_id']:continue
                        identifier = member.get('icon_id')
                        action=target.addAction(self.icon(identifier),SLOTS[member['slot']]+' · '+member['name'])
                        action.setIconVisibleInMenu(True)
                        if identifier:
                            menu.icon_actions.setdefault(identifier, []).append(action)
                        notice = self.benchmark_try_on_notice(member)
                        if notice:
                            action.setEnabled(False)
                            action.setToolTip(notice)
                        action.triggered.connect(lambda _=False,m=member:self.try_equipment_rows([m]))
            else:
                action=related.addAction(tr('未找到同套装备'));action.setEnabled(False)
        # Keep submenu QAction wrappers alive alongside their QMenus in PySide.
        menu.related_actions=[child.menuAction()for child in getattr(menu,'related_menus',[])]
        return menu

    def exec_equipment_menu(self, item, position):
        menu = self.equipment_context_menu(item)
        self.active_equipment_menu = menu
        try:
            menu.exec(position)
        finally:
            self.active_equipment_menu = None
            menu.deleteLater()

    def outfit_context(self,slot,position):
        identifier=self.state['equipment'][slot]['item_id']
        if not identifier or not self.library:return
        item=W.QListWidgetItem();item.setData(C.Qt.UserRole,self.library.item(identifier))
        self.exec_equipment_menu(item, self.outfit_cards[slot].mapToGlobal(position))

    def open_related_equipment(self,identifier):
        groups=self.library.related_equipment(identifier)
        if not groups:self.message.set('未找到这件装备的同套关联');return
        return self.show_dialog(RelatedEquipmentDialog(self,identifier,groups),near_cursor=True)

    def outfit_slots(self):
        facewear = self.state.get('facewear', (0, 0))
        rows = [('Facewear', facewear[slot], None) for slot in self.facewear_cards]
        for slot in ARMOR + ACCESSORIES + WEAPONS:
            if slot == 'Facewear':
                continue
            choices = self.state.get('weapons' if slot in WEAPONS else 'equipment', {})
            choice = choices.get(slot, {})
            rows.append((slot, choice.get('item_id'), choice))
        return rows

    def open_worn_equipment(self):
        from character.facewear import catalogue as facewear_catalogue
        from ui.qt_facewear import name as facewear_name

        rows = []
        for slot, identifier, choice in self.outfit_slots():
            part = tr(UI_SLOTS[slot])
            if not identifier and not (choice and choice.get('mod')):
                rows.append((part, '', '', ''))
                continue
            if slot == 'Facewear':
                item = facewear_catalogue()[2].get(identifier, {})
                name = facewear_name(item, translated=english()) if item else ''
            else:
                items = self.weapon_items if slot in WEAPONS else self.items
                item = self.worn_item(slot,choice,items.get(identifier, {}))
                name = item.get('name', '')
            dyes = []
            for channel, field in enumerate(('first', 'second'), 1):
                if choice is None or (item and channel > item.get('dye_count', 0)):
                    dyes.append(tr('不可染色'))
                    continue
                stain = choice[field]
                dyes.append(self.dye_by_id.get(stain, {}).get('name', f'#{stain}') if stain else tr('原色'))
            rows.append((part, name or f'#{identifier}', *dyes))
        state = {field: deepcopy(self.state[field]) for field in OUTFIT_FIELDS if field in self.state}
        return self.show_dialog(WornEquipmentDialog(self.window, rows, state), near_cursor=True)

    def dye_settings(self):
        if getattr(self,'saved_dye_settings',None)is None:
            settings={slot:{key:choice[key]for key in('first','second')}for slot,choice in self.state['equipment'].items()}
            raw=self.library.setting('try_on_dyes_v1')if self.library else None
            try:
                saved=json.loads(raw)if raw and len(raw)<=4096 else None
                if isinstance(saved,dict)and set(saved)==set(SLOTS)and all(
                    isinstance(v,dict)and set(v)=={'first','second'}and all(type(n)is int and 0<=n<=254 for n in v.values())for v in saved.values()):settings=saved
            except(ValueError,TypeError):pass
            self.saved_dye_settings=settings
        return self.saved_dye_settings

    def save_dye_settings(self,settings):
        self.saved_dye_settings=deepcopy(settings)
        if self.library:
            try:self.library.set_setting('try_on_dyes_v1',json.dumps(settings,separators=(',',':')))
            except Exception as error:self.message.set('染色已应用，但染色配置未能保存：'+str(error))

    def outfit_dye_rows(self):
        for choices in (self.state['equipment'], self.state.get('weapons', {}),
                        self.hidden_equipment, self.hidden_weapons):
            yield from ((slot, choice) for slot, choice in choices.items()
                        if choice['item_id'] and (choice['first'] or choice['second']))

    def clear_outfit_dyes(self):
        if not self.ready or self.closing:return
        rows=list(self.outfit_dye_rows())
        if not rows:return
        from ui.qt_weapons import save_dye_settings as save_weapon_dyes
        before=self.outfit_snapshot()
        for _, choice in rows:
            choice.update(first=0, second=0)
        armor_dyes={slot:{'first':0,'second':0} for slot,_ in rows if slot not in WEAPONS}
        weapon_dyes={slot:{'first':0,'second':0} for slot,_ in rows if slot in WEAPONS}
        if armor_dyes:self.save_dye_settings({**before['dyes'],**armor_dyes})
        if weapon_dyes:save_weapon_dyes(self,{**before['weapon_dyes'],**weapon_dyes})
        self.finish_outfit_change(before)

    def equipment_choice(self,slot,row):
        previous=self.dye_settings()[slot];count=row.get('dye_count',0)
        return {'item_id':row['item_id'],'first':previous['first']if count>=1 else 0,
            'second':previous['second']if count>=2 else 0}

    def try_equipment_rows(self,rows):
        if not self.ready or self.closing:return
        compatible = []
        for row in rows:
            notice = self.benchmark_try_on_notice(row)
            if notice:
                self.message.set(f"「{row['name']}」{notice}")
            else:
                compatible.append(row)
        if not compatible:
            return
        rows = compatible
        slots=[row['slot']for row in rows]
        if len(set(slots))!=len(slots):self.message.set('此候选有同部位的多件装备，请逐件选择试穿');return
        before = self.outfit_snapshot()
        for row in rows:
            slot=row['slot']
            if slot not in SLOTS:continue
            self.items[row['item_id']]=row
            if self.state['equipment'][slot]['item_id']!=row['item_id'] or self.state['equipment'][slot].get('mod'):
                self.state['equipment'][slot]=self.equipment_choice(slot,row)
            self.hidden_equipment.pop(slot,None)
        self.finish_outfit_change(before)

    def open_equipment_details(self,row):
        if not self.library:return
        dialog=EquipmentDetailsDialog(self,row);self.show_dialog(dialog,near_cursor=True);return dialog

    def sync_pagination(self):
        self.page_number.blockSignals(True);self.page_number.setRange(1,self.page_count);self.page_number.setValue(self.page_index+1);self.page_number.blockSignals(False)
        self.page_total.setText('/ '+str(self.page_count));available=not self.catalog_loading
        self.previous_page.setEnabled(available and self.page_index>0)
        self.next_page.setEnabled(available and self.page_index+1<self.page_count)
        self.page_number.setEnabled(available and self.page_count>1)

    def go_page(self,page):
        if self.catalog_loading or page==self.page_index or not 0<=page<self.page_count:return
        self.load_catalog(page=page)

    def load_catalog(self,append=False,*,page=None,restore=None,locate_item=None):
        self.cancel_search()
        self.level_timer.stop()
        if not self.boot or self.closing:return
        new_query=page is None and not append
        page=(restore.get('page',0)if restore else 0)if new_query else self.page_index+1 if append else page
        if not new_query and(self.catalog_loading or not 0<=page<self.page_count):return
        self.catalog_serial+=1;self.catalog_loading=True;self.catalog.setEnabled(False);self.catalog_spinner.set_running(True)
        self.sync_pagination()
        bind_text(self.count_note, '正在检索装备…')
        request={'serial':self.catalog_serial,'slot':self.slot_key(),'query':self.query.get(),'offset':page*60,'page':page,'new_query':new_query,
            'grouped':self.folder is None,'model_set':self.folder,'library':self.library,'favorites_only':False,
            'tags':tuple(self.active_tags),'min_level':self.level_bounds()[0],'max_level':self.level_bounds()[1],
            'favorite_snapshot':None if new_query else getattr(self,'favorite_snapshot',None),'restore':restore,
            'locate_item':locate_item,'locate_model':self.items.get(locate_item,{}).get('model_set')}
        request['weapon_category']=self.weapon_category.currentData()if self.slot_key()in WEAPONS else 0
        request['english']=english()
        if self.catalog_job is not None:self.catalog_queued=request
        else:self.start_catalog_request(request)

    def fetch_catalog(self,request):
        if request['slot']in WEAPONS:
            from ui.qt_weapons import catalogue_rows
            return catalogue_rows(request),None
        if request['slot']=='Facewear':
            from ui.qt_facewear import catalogue_rows
            return catalogue_rows(request),None
        snapshot=request['favorite_snapshot']
        if request['new_query']and request['library']:snapshot=request['library'].favorite_ids()
        def rows(offset,limit=60):
            return equipment_rows(request['slot'],request['query'],offset,limit,grouped=request['grouped'],model_set=request['model_set'],
                library=request['library'],favorites_only=request['favorites_only'],tags=request['tags'],favorite_snapshot=snapshot,
                min_level=request['min_level'],max_level=request['max_level'])
        target=request.get('locate_item');model=request.get('locate_model')
        if target and request['grouped']and model is None:
            match=equipment_rows(request['slot'],str(target),library=request['library'])
            model=next((row['model_set']for row in match['items']if row['item_id']==target),None)
        # Only local catalogue metadata is inspected; no model/icon resources
        # are loaded for the pages passed while locating the worn equipment.
        if target:
            offset=0
            while True:
                batch=rows(offset,100)
                index=next((i for i,row in enumerate(batch['items'])if
                    (row['model_set']==model if request['grouped']else row['item_id']==target)),None)
                if index is not None:
                    position=offset+index;result=rows((position//60)*60)
                    result['located_index']=position%60
                    return result,snapshot
                if not batch['more']or not batch['items']:break
                offset+=len(batch['items'])
        result=rows(request['offset'])
        return result,snapshot

    def start_catalog_request(self,request):
        self.catalog_job=(self.catalog_pool.submit(self.fetch_catalog,request),request)
        self.catalog_timer=self.root.after(20,self.poll_catalog)

    def poll_catalog(self):
        self.catalog_timer=None
        if self.closing:return
        future,request=self.catalog_job
        if not future.done():self.catalog_timer=self.root.after(20,self.poll_catalog);return
        self.catalog_job=None
        try:
            result,snapshot=future.result()
            if request['serial']==self.catalog_serial:self.apply_catalog_result(result,snapshot,request)
        except Exception as error:
            if request['serial']==self.catalog_serial:
                self.catalog_loading=False;self.catalog_spinner.set_running(False);self.catalog.setEnabled(True)
                self.catalog.clear();self.rows=[];self.offset=0;self.more=False;self.page_index=0;self.page_count=1;self.catalog_total=0;self.sync_pagination()
                bind_text(self.count_note, '检索未完成，请点击刷新重试');self.message.set('装备检索未能完成：'+str(error))
        if self.catalog_queued is not None:
            latest=self.catalog_queued;self.catalog_queued=None;self.start_catalog_request(latest)

    def apply_catalog_result(self,result,snapshot,request):
        self.catalog_request=dict(request)
        self.favorite_snapshot=snapshot;self.catalog_total=result['total'];self.page_count=max(1,(self.catalog_total+59)//60)
        if request['page']>=self.page_count:
            self.catalog_loading=False;self.load_catalog(page=self.page_count-1,restore=request['restore']);return
        self.page_index=result['offset']//60;self.rows=list(result['items']);self.offset=result['offset']+len(self.rows);self.more=result['more']
        if request['slot']in WEAPONS:self.weapon_items.update({r['item_id']:r for r in self.rows})
        elif request['slot']!='Facewear':self.items.update({r['item_id']:r for r in self.rows})
        self.populate_catalog(self.rows);self.back_button.setVisible(self.folder is not None)
        face=request['slot']=='Facewear'
        weapon=request['slot']in WEAPONS
        if self.folder is None:bind_text(self.breadcrumb,'面饰' if face else '武器' if weapon else '全部装备')
        else:self.breadcrumb.setText(self.outer['name'])
        self.breadcrumb.setToolTip(self.breadcrumb.text())
        bind_text(self.search,'名称、颜色、编号 · 多词组合' if face else '名称、编号、标签 · 多词组合' if self.folder is None else '搜索此目录的款式或标签','setPlaceholderText')
        self.count_note.setText((f"{result['total']:,} " + ((tr('个款式目录') if self.folder is None else tr('个颜色变体')) if face else (tr('项 · 右键查看详情') if self.folder is None else tr('款装备')))))
        if weapon:
            self.count_note.setText((f"{result['total']:,} " + (tr('个款式目录') if self.folder is None else tr('款武器'))))
        self.catalog.verticalScrollBar().setValue(0)
        self.catalog_loading=False;self.catalog_spinner.set_running(False);self.catalog.setEnabled(True)
        self.sync_pagination()
        self.update_outfit()
        restore=request['restore']
        if restore:
            self.catalog.doItemsLayout();self.catalog.verticalScrollBar().setValue(restore['scroll'])
        elif 'located_index'in result:self.focus_catalog_item(result['located_index'])

    def focus_catalog_item(self,index):
        item=self.catalog.item(index)
        if item is None:return
        self.catalog.doItemsLayout();self.catalog.setCurrentItem(item)
        self.catalog.scrollToItem(item,W.QAbstractItemView.PositionAtCenter)

    def click_catalog_item(self,item):
        if not self.ready:return
        self.catalog_click_token=getattr(self,'catalog_click_token',0)+1
        row=dict(item.data(C.Qt.UserRole))
        if item.data(CATALOGUE_BLOCKED_ROLE):
            return self.try_catalog_row(row)
        if not(row.get('is_group')and row.get('group_count',1)>1):return self.try_catalog_row(row)
        token=self.catalog_click_token;serial=self.catalog_serial
        deadline,delay=self.catalog.arm_folder_click(item)
        def preview():
            if self.closing or token!=self.catalog_click_token or serial!=self.catalog_serial:return
            remaining=deadline-time.monotonic()
            if remaining>0:
                C.QTimer.singleShot(int(remaining*1000)+1,preview)
                return
            if self.job is not None:
                C.QTimer.singleShot(30,preview);return
            request={**self.catalog_request,'grouped':False,'model_set':row['model_set'],'offset':0,
                'locate_item':None,'locate_model':None,'new_query':False,'favorite_snapshot':self.favorite_snapshot}
            def done(result):
                if self.closing or token!=self.catalog_click_token or serial!=self.catalog_serial:return
                rows=result[0]['items']
                if not rows:return
                first=rows[0]
                if first.get('weapon'):self.weapon_items[first['item_id']]=first
                elif not first.get('facewear'):self.items[first['item_id']]=first
                self.try_catalog_row(first)
            self.submit(self.fetch_catalog,done,request)
        C.QTimer.singleShot(delay,preview)

    def open_catalog_item(self,item):
        self.catalog_click_token=getattr(self,'catalog_click_token',0)+1
        row=item.data(C.Qt.UserRole)
        if row.get('is_group')and row.get('group_count',1)>1:self.activate_item(item)

    def activate_item(self,item):
        if not self.ready:return
        self.catalog_click_token=getattr(self,'catalog_click_token',0)+1
        row=item.data(C.Qt.UserRole)
        if row.get('is_group')and row.get('group_count',1)>1:
            self.outer={'query':self.query.get(),'rows':list(self.rows),'offset':self.offset,'more':self.more,'scroll':self.catalog.verticalScrollBar().value(),
                'name':row['name'],'count':self.count_note.text(),'page':self.page_index,'pages':self.page_count,'total':self.catalog_total,
                'filters':self.filter_signature(),'favorite_snapshot':self.favorite_snapshot,'request':dict(self.catalog_request)}
            self.folder=row['model_set'];self.load_catalog();return
        self.try_catalog_row(row)

    def try_catalog_row(self,row):
        if not self.ready or self.closing:return
        notice = self.benchmark_try_on_notice(row)
        if notice:
            self.message.set(f"「{row['name']}」{notice}")
            return
        if row.get('facewear'):self.choose_facewear(row['item_id']);return
        if row.get('weapon'):self.choose_weapon(row['item_id'],self.slot_key());return
        before = self.outfit_snapshot()
        slot=self.slot_key()
        self.state['equipment'][slot]=self.equipment_choice(slot,row)
        self.hidden_equipment.pop(slot,None)
        self.finish_outfit_change(before)

    def back_folder(self):
        if self.folder is None or not self.outer:return
        record=self.outer;self.folder=None;self.outer=None;self.query.set(record['query']);self.cancel_search()
        rebuild=record.get('filters')!=self.filter_signature()
        if rebuild:
            self.load_catalog(restore=record);return
        else:
            self.catalog_request=record['request']
            self.catalog_serial+=1;self.catalog_queued=None;self.catalog_loading=False;self.catalog_spinner.set_running(False);self.catalog.setEnabled(True)
            self.rows=record['rows'];self.offset=record['offset'];self.more=record['more'];self.favorite_snapshot=record['favorite_snapshot'];self.populate_catalog(self.rows)
            self.page_index=record['page'];self.page_count=record['pages'];self.catalog_total=record['total'];self.sync_pagination()
        self.catalog.doItemsLayout();self.catalog.verticalScrollBar().setValue(record['scroll'])
        bind_text(self.breadcrumb,'面饰' if self.slot_key()=='Facewear' else '武器' if self.slot_key() in WEAPONS else '全部装备');self.back_button.hide()
        if not rebuild:self.count_note.setText(record['count'])
        bind_text(self.search, '名称、颜色、编号 · 多词组合'if self.slot_key()=='Facewear'else'名称、编号、标签 · 多词组合', 'setPlaceholderText');self.update_outfit()

    def head_toggled(self,checked):
        if not self.ready or self.closing or not self.head_check.isEnabled():return
        if checked:self.state['visor']=True
        else:self.state.pop('visor',None)
        self.queue_render()

    def populate_head_options(self):
        menu=self.head_options.menu()
        menu.clear()
        if self.head_check.isEnabled():
            visor=menu.addAction(tr('调整头部装备'))
            visor.setCheckable(True)
            visor.setChecked(self.state.get('visor',False))
            visor.triggered.connect(self.head_toggled)
        ears=menu.addAction(tr('显示维埃拉耳朵'))
        ears.setCheckable(True)
        ears.setChecked(not self.state.get('viera_ears_hidden',False))
        ears.triggered.connect(self.viera_ears_toggled)

    def viera_ears_toggled(self,shown):
        if not self.ready or self.closing or not self.head_options.isEnabled():return
        if shown:self.state.pop('viera_ears_hidden',None)
        else:self.state['viera_ears_hidden']=True
        self.queue_render()

    def character_visibility_toggled(self,checked):
        if not self.ready or self.closing:return
        if checked:self.state['character_visible']=False
        else:self.state.pop('character_visible',None)
        self.queue_render()

    def effects_toggled(self,checked):
        if not checked:self.pause_effects()
        self.state['effects_visible']=checked
        self.effects_check.blockSignals(True);self.effects_check.setChecked(checked);self.effects_check.blockSignals(False)
        self.effects_play.setEnabled(self.ready and checked);self.emote_playback.sync();self.queue_render()

    def request_present(self):
        if self.closing or not self.ready or not self.viewport.isVisible()or self.window.isMinimized():return
        if not getattr(self,'preview_frame_ready',False):return
        self.request_temporal_refinement()
        self.present_requested=True
        if (self.present_timer is None and self.present_future is None and self.job is None
                and self.effect_future is None and not self.dirty and not self.viewport_resize_pending()):
            self.present_timer=self.root.after(0,self.pump_present)

    def pump_present(self):
        self.present_timer=None
        if self.closing or not self.ready or not self.present_requested:return
        if not self.preview_frame_ready:return
        if not self.viewport.isVisible()or self.window.isMinimized():return
        if (self.present_future is not None or self.job is not None or self.effect_future is not None
                or self.dirty or self.viewport_resize_pending()):return
        self.present_requested=False;self.viewport.activate_native()
        def present():
            surface=self.engine.renderer.native_surface
            surface.present_enabled=True
            shown=surface.recover()
            return shown,surface.last_present_status==0x087a0001
        self.present_future=self.engine.pool.submit(present)
        self.present_future.add_done_callback(self.present_delivery.finished.emit)

    def present_completed(self,future):
        if future is not self.present_future:return
        self.present_future=None
        try:
            shown,occluded=future.result()
            if occluded and not self.closing:self.occlusion_timer.start()
            else:self.occlusion_timer.stop()
        except Exception as error:
            self.occlusion_timer.stop();self.message.set('预览画面未能恢复：'+str(error))
        if self.present_requested:self.request_present()

    def pause_effects(self):
        self.effect_timer.stop();self.effect_clock.pause(self.effect_last_frame)
        self.effects_play.setChecked(False);bind_text(self.effects_play,'▶ 播放特效')
        self.request_temporal_refinement()

    def toggle_effect_playback(self):
        if not self.effects_play.isChecked():self.pause_effects();return
        if not self.ready or not self.state['effects_visible']:self.pause_effects();return
        self.effect_clock.play();bind_text(self.effects_play,'Ⅱ 暂停特效');self.effect_timer.start()

    def viewport_resize_pending(self):
        timer=getattr(self,'viewport_resize_timer',None)
        return timer is not None and timer.isActive()

    def queue_viewport_resize(self):
        if not self.ready or self.closing or self.window.isMinimized():return
        if self.viewport.native_active and (self.studio.get('dlaa') or self.studio.get('taa')):
            # Many WM_SIZE messages can arrive before the last GPU resize
            # completes. Recreate the size-specific NGX state after they settle.
            self.viewport_resize_timer.start()
        else:
            self.queue_render()

    def finish_viewport_resize(self):
        if not self.ready or self.closing or self.window.isMinimized():return
        self.queue_render()
        self.pump_render()

    def queue_render(self):
        if hasattr(self,'split_preview'):self.split_preview.sync_camera()
        super().queue_render(delay=self.next_preview_delay())

    def pump_render(self):
        if self.viewport_resize_pending():
            if self.timer is not None:
                self.root.after_cancel(self.timer)
                self.timer=None
            return
        if self.effect_future is not None:return
        if self.ready and not self.closing and self.job is None and self.dirty:
            delay=self.next_preview_delay()
            if delay:
                if self.timer is not None:self.root.after_cancel(self.timer)
                self.timer=self.root.after(delay,self.pump_render)
                return
            self.effect_started_at=time.perf_counter()
            self.advance_preview_deadline(self.effect_started_at)
        super().pump_render()

    def begin_drag(self,event,button):
        if not self.ready:return
        beginning=self.drag is None
        super().begin_drag(event,button)
        if beginning:
            # Keep playback intent, freezing at the frame already displayed.
            self.effect_clock.suspend(True)
            self.effect_clock.frame=self.effect_last_frame
            animation=self.emote_playback
            animation.clock.suspend(True)
            active=self.state.get('emote')
            if active and animation.metadata is not None:
                animation.clock.seek(active['time'])

    def end_drag(self,event=None):
        dragging=self.drag is not None
        super().end_drag(event)
        if dragging:
            self.effect_clock.suspend(False)
            self.emote_playback.clock.suspend(self.window.isMinimized()or not self.window.isVisible())

    def render_effect_frame(self):
        return self.effect_clock.sample()if self.effect_clock.playing and self.state['effects_visible']else None

    def effect_frame_presented(self,result):
        if 'effect_frame'not in result:return
        if hasattr(self, 'monsters'):
            self.monsters.sync()
        mode = (result.get('state') or {}).get('preview_mode')
        if mode in ('monster', 'pet'):
            if mode == 'pet' and not self.pets.clock.playing:
                self.pets.sync()
            self.request_temporal_refinement()
            return
        self.effect_last_frame=result['effect_frame']
        if not self.effect_clock.playing:self.effect_clock.pause(self.effect_last_frame)
        elif self.effect_clock.suspended:self.effect_clock.frame=self.effect_last_frame
        self.emote_playback.presented(result)
        self.request_temporal_refinement()

    def request_temporal_refinement(self):
        if (not self.closing and self.temporal_refining()
                and not self.effect_clock.playing and not self.emote_playback.playing
                and not self.mount_playing() and not self.creature_idle()):
            self.dlaa_timer.start()

    def mount_playing(self):
        dialog = getattr(self, 'mount_dialog', None)
        return bool(dialog and dialog.playing)

    def monster_playing(self):
        browser = getattr(self, 'monsters', None)
        return bool(browser and browser.play.isChecked() and self.state.get('preview_mode') == 'monster')

    def creature_idle(self):
        if self.monster_playing():
            return 'monster', self.monsters
        pets = getattr(self, 'pets', None)
        if pets and pets.clock.playing and self.state.get('preview_mode') == 'pet' and not self.state.get('pet_perched'):
            return 'pet', pets
        return None

    def update_preview_rate(self):
        fps=self.studio.get('preview_fps',DEFAULT_PREVIEW_FPS)
        interval=preview_poll_interval(self.studio)
        refinement_interval=interval if fps else 0
        if self.effect_timer.interval()!=interval or self.dlaa_timer.interval()!=refinement_interval:
            self.effect_deadline=None
        for timer in (self.effect_timer,self.emote_playback.timer):
            if timer.interval()!=interval:timer.setInterval(interval)
        if self.dlaa_timer.interval()!=refinement_interval:self.dlaa_timer.setInterval(refinement_interval)
        if self.mount_playing():self.mount_dialog.timer.setInterval(interval)
        creature = self.creature_idle()
        if creature:creature[1].timer.setInterval(interval)
        if self.effect_wakeup_timer.isActive():
            self.effect_wakeup_timer.start(self.next_preview_delay())

    def next_preview_delay(self):
        fps=self.studio.get('preview_fps',DEFAULT_PREVIEW_FPS)
        if not fps:return 0
        deadline=getattr(self,'effect_deadline',None)
        if deadline is None:
            deadline=getattr(self,'effect_started_at',0.)+1/fps
        return max(0,math.ceil((deadline-time.perf_counter())*1000))

    def advance_preview_deadline(self,now):
        fps=self.studio.get('preview_fps',DEFAULT_PREVIEW_FPS)
        if not fps:
            self.effect_deadline=None
            return
        period=1/fps
        deadline=getattr(self,'effect_deadline',None)
        # Carry sub-millisecond timer error across frames. After a long frame
        # start a new period, so delayed work cannot queue a catch-up burst.
        if deadline is None or now-deadline>=period/2:
            deadline=now
        self.effect_deadline=deadline+period

    def refine_preview(self):
        if not self.effect_clock.playing and not self.emote_playback.playing:self.tick_effects()

    def temporal_refining(self):
        renderer=getattr(getattr(self,'engine',None),'renderer',None)
        effect=getattr(renderer,'dlaa',None)
        return bool(effect is not None and (self.studio.get('dlaa') or self.studio.get('taa')) and effect.history.samples<8)

    def tick_effects(self):
        refresh=getattr(self,'component_preview_refresh',None)
        if getattr(self,'_component_switch',False) or (refresh is not None and refresh.waiting_for_gpu()):return
        deck=getattr(self,'split_preview',None)
        if deck is not None and (deck.pending is not None or deck.pending_close or deck.changing_count):return
        animation=self.emote_playback
        mount = self.mount_dialog if self.mount_playing() else None
        creature = self.creature_idle()
        hidden=self.window.isMinimized()or not self.window.isVisible()
        dragging=self.drag is not None
        from ui.qt_frame_export import FrameExportDialog
        capturing=any(isinstance(dialog,FrameExportDialog)for dialog in self.dialogs)
        if creature and creature[0] == 'pet':
            creature[1].clock.suspend(hidden or dragging or capturing)
        if mount and (hidden or dragging or capturing):
            mount.last_tick = time.monotonic()
        animation.clock.suspend(hidden or dragging or capturing);animation.audio.sync(animation.current,animation.clock)
        if capturing:
            self.effect_clock.suspend(True)
            self.frame_export_suspended=True
            return
        if getattr(self,'frame_export_suspended',False):
            self.frame_export_suspended=False
            self.effect_clock.suspend(hidden or dragging)
        if(self.closing or not self.ready or hidden or dragging or self.job is not None or self.effect_future is not None or self.dirty or getattr(self,'studio_apply_scheduled',False) or self.viewport_resize_pending()):return
        if not (mount or creature or animation.playing or animation.pending_play or self.temporal_refining()
                or self.effect_clock.playing and self.state['effects_visible']):return
        from ui.qt_emotes import EmoteDialog
        from ui.qt_fashion_accessories import FashionAccessoryDialog
        from ui.qt_mounts import MountDialog
        from ui.qt_preview_scene import PreviewSceneDialog
        from ui.qt_scene_lighting import LightingDialog
        if any(not isinstance(d,(EmoteDialog,FashionAccessoryDialog,LightingDialog,PreviewSceneDialog,MountDialog)) and not getattr(d,'live_preview',False) for d in self.dialogs):return
        delay=self.next_preview_delay()
        if delay:
            self.effect_wakeup_timer.start(delay)
            return
        starting = animation.pending_play
        if starting and not animation.start_pending():return
        moving=animation.playing
        if not mount and not creature and not moving and not self.temporal_refining() and(not self.engine.last or not self.engine.last.get('equipment_effects')):return
        frame=self.effect_clock.sample()if self.effect_clock.playing and self.state['effects_visible']else self.effect_last_frame
        state=deepcopy(self.state)
        if moving:state['emote']['time']=animation.clock.time if starting else animation.clock.sample()
        if creature:
            mode, browser = creature
            state[mode + '_time'] = browser.frame_time()
        if mount:
            if not state.get('mount') or state.get('preview_mode', 'character') != 'character':
                mount.pause()
                return
            state['mount'] = mount.frame_choice(state['mount'])
            if state['mount'] is None:
                return
        self.effect_wakeup_timer.stop()
        self.effect_started_at=time.perf_counter()
        self.advance_preview_deadline(self.effect_started_at)
        trace = getattr(self, 'preview_cadence_trace', None)
        if trace is None:
            self.effect_future=self.engine.pool.submit(self.engine.render,state,effect_frame=frame)
        else:
            continuous = bool(mount or creature or moving or (self.effect_clock.playing and
                              self.state['effects_visible'] and (self.engine.last or {}).get('equipment_effects')))
            timing = trace.submit(self.effect_started_at, continuous)
            self.effect_future = self.engine.pool.submit(trace.render, timing, self.engine.render, state, effect_frame=frame)
            self.effect_future.preview_timing = timing
        self._mount_render = (mount, self.generation) if mount else None
        self._creature_render = (*creature, state[creature[0]], self.generation) if creature else None
        self.effect_future.add_done_callback(self.effect_delivery.finished.emit)

    def effect_completed(self,future):
        if future is not self.effect_future:return
        trace = getattr(self, 'preview_cadence_trace', None)
        if trace is None:
            self.poll_effects()
        else:
            arrival = time.perf_counter()
            try:
                self.poll_effects()
            finally:
                trace.delivered(future.preview_timing, arrival, time.perf_counter())

    def poll_effects(self):
        self.effect_poll=None
        if self.effect_future is None:return
        if not self.effect_future.done():self.effect_poll=self.root.after(10,self.poll_effects);return
        future=self.effect_future;self.effect_future=None
        mount_render, self._mount_render = getattr(self, '_mount_render', None), None
        creature, self._creature_render = getattr(self, '_creature_render', None), None
        current_creature = False
        if creature:
            mode, browser, identifier, generation = creature
            current_creature = (mode == self.state.get('preview_mode')
                                and identifier == self.state.get(mode) and generation == self.generation)
        try:
            result=future.result()
            if mount_render and mount_render == (self.mount_dialog, self.generation):
                self.state['mount'] = result['state']['mount'].copy()
                self.good['mount'] = result['state']['mount'].copy()
                self.mount_dialog.presented(result)
            if current_creature:
                field = mode + '_time'
                self.state[field] = self.good[field] = result['state'].get(field, 0.)
                browser.presented(result)
            self.effect_frame_presented(result)
        except Exception as error:
            if mount_render:mount_render[0].pause()
            if not creature or current_creature:
                if creature:browser.stop()
                self.pause_effects();self.emote_playback.pause();self.message.set('预览播放未能完成，已暂停。'+str(error))
        if self.closing:return
        if self.effect_deferred is not None:
            fn,callback,arguments,baseline,generation=self.effect_deferred;self.effect_deferred=None
            if self.submit(fn,callback,*arguments)and self.job is not None:
                self.job=(self.job[0],self.job[1],generation,baseline)
        elif self.dirty:self.pump_render()
        elif self.mount_playing() or self.creature_idle() or self.emote_playback.playing or (self.effect_clock.playing and self.effects_play.isChecked()):
            # Maintain the selected cap without waiting for another periodic
            # tick when a slow frame has already exceeded its budget.
            self.effect_wakeup_timer.start(self.next_preview_delay())
        if self.present_requested:self.request_present()

    def select_preset(self,index):
        if index>=0 and self.boot:self.submit(self.engine.run,self.accept_result,'preset',{'id':self.preset_ids[index]})

    def open_character_manager(self):
        dialog=self.character_manager;dialog.update_state()
        if dialog not in self.dialogs:self.dialogs.append(dialog)
        if self.window.testAttribute(C.Qt.WA_DontShowOnScreen):dialog.setAttribute(C.Qt.WA_DontShowOnScreen)
        if not dialog.isVisible():self.prepare_cursor_dialog(dialog)
        dialog.show();dialog.raise_()

    def delete_selected_preset(self):
        if not self.boot or self.job is not None:return
        record=next((p for p in self.boot['presets']if p['id']==self.preset_combo.currentData()),None)
        if record is None:return
        if len(self.boot['presets'])<2:return self.message.set('请至少保留一份角色预设')
        if self.split_preview.preset_used_in_other_pane(record['id']):
            return self.message.set('另一格正在使用这份预设，请先在那一格切换角色。')
        if self.editor:return self.message.set('请先关闭外观编辑窗口，再删除预设')
        message='删除“'+record['name']+'”（'+record['file_name']+'）？\n只删除软件内的预设副本，原始导入文件不受影响。此操作不可撤销。'
        if record['id']==self.boot['preset_id']:message+='\n当前角色会先切换到另一份预设；切换失败时不会删除。'
        if record['id']==self.boot['preset_id']and self.boot.get('appearance',{}).get('is_preview'):message+='\n当前尚未保存的外观修改会随切换丢弃。'
        if W.QMessageBox.question(self.character_manager,tr('删除角色预设'),message,W.QMessageBox.Yes|W.QMessageBox.No,W.QMessageBox.No)!=W.QMessageBox.Yes:return
        def done(result):
            if result['switched']:self.accept_result(result)
            else:self.refresh_boot();self.schedule_session_save()
            self.message.set('预设已删除，原始导入文件未改动'if result['deleted']else'已切换角色，但预设未删除：'+result['delete_error'])
        self.submit(self.engine.run,done,'delete_preset',{'id':record['id'],'sha256':record['sha256']})

    def preset_import_directory(self):
        if any((self.game/name).is_file()for name in('network-source.json','resource-pack.json')):return ''
        directory=self.game/'game/My Games/FINAL FANTASY XIV - A Realm Reborn'
        return str(directory if directory.is_dir()else self.game)

    def import_preset(self):
        if self.engine is None or not self.engine.ready.done():return self.message.set('正在加载角色，请稍候…')
        if self.job:return self.message.set('请等待当前模型准备完成')
        parent=self.character_manager if self.character_manager.isVisible()else self.window
        name,_=W.QFileDialog.getOpenFileName(parent,tr('导入角色外观预设'),self.preset_import_directory(),tr('角色预设 (*.dat)'))
        if not name:return
        try:raw=Path(name).read_bytes()
        except OSError as error:return self.message.set(str(error))
        def done(result):
            self.refresh_boot()
            if result['model_loaded']:self.accept_result(result)
            else:self.message.set('预设文件已导入，模型暂时无法加载：'+result['preview_error']);self.open_editor(result['preset']['id'])
        self.submit(self.engine.run,done,'import',{'name':Path(name).name,'data':base64.b64encode(raw).decode()})

    def create_preset(self):
        if self.engine is None or not self.engine.ready.done():return self.message.set('正在加载角色，请稍候…')
        if self.job:return self.message.set('请等待当前模型准备完成')
        from storage.builtin_presets import CREATION_PROFILES
        from cn_character import CLANS
        parent=self.character_manager if self.character_manager.isVisible()else self.window
        dialog=W.QDialog(parent);bind_text(dialog,'新建角色预设','setWindowTitle');dialog.setMinimumWidth(420);dialog.setWindowModality(C.Qt.WindowModal)
        outer=vertical(dialog,22,14);outer.addWidget(label('新建角色预设','Title'))
        outer.addWidget(label('种族和性别创建后固定，其他外观可在创建后编辑。','Muted'))
        form=W.QFormLayout();profile=ComboBox();tribe=ComboBox();name=W.QLineEdit();bind_text(name, '留空使用默认名称', 'setPlaceholderText')
        reversed_profiles=tuple(reversed(CREATION_PROFILES))
        race_order=dict.fromkeys(p['race'] for p in reversed_profiles)
        by_id={p['id']:p for p in CREATION_PROFILES}
        for race in race_order:
            for p in reversed_profiles:
                if p['race']==race:
                    native=p['label']
                    title=tr(native[:-2])+' · '+tr(native[-2:]) if english() else native
                    profile.addItem(title,p['id'])
        def update_clans(index=None):
            tribe.clear()
            for value in by_id[profile.currentData()]['tribes']:tribe.addItem(tr(CLANS[value]),value)
        profile.currentIndexChanged.connect(update_clans);update_clans()
        form.addRow(label('角色类型'),profile);form.addRow(label('部族'),tribe);form.addRow(label('预设名称'),name);outer.addLayout(form)
        benchmark=translated_widget(W.QCheckBox,'使用 8.0 跑分捏脸格式')
        if getattr(self.engine,'benchmark_appearance',None) is not None:
            benchmark.setChecked(True);outer.addWidget(benchmark)
        actions=horizontal(spacing=8);actions.addStretch();actions.addWidget(button('取消',dialog.reject,ghost=True))
        def create():
            payload={'profile':profile.currentData(),'tribe':tribe.currentData(),'name':name.text().strip(),
                     'benchmark':benchmark.isChecked()}
            dialog.accept()
            def done(result):
                self.refresh_boot()
                if result['model_loaded']:self.accept_result(result)
                else:self.message.set('预设已新建，模型暂时无法加载：'+result['preview_error']);self.open_editor(result['preset']['id'])
                if result['model_loaded'] and payload['benchmark']:self.open_editor(result['preset']['id'])
            self.submit(self.engine.run,done,'create',payload)
        actions.addWidget(button('创建并预览',create,primary=True));outer.addLayout(actions);return self.show_dialog(dialog)

    def palette(self,title,choices,selected,callback,*,dye_slot=None,dye_channel='first',columns=12):
        dye_sort = dye_slot is not None
        parent=self.editor if self.editor and self.editor.isVisible()else self.window
        dialog=W.QDialog(parent);dialog.setWindowTitle(title);dialog.resize(550,610);dialog.setMinimumSize(460,460);dialog.setWindowModality(C.Qt.NonModal)
        if columns<12:
            # Match the authored narrow palettes instead of retaining the
            # twelve-column dye window's empty right-hand area.
            width=columns*28+(columns-1)*3+18+44+dialog.style().pixelMetric(W.QStyle.PM_ScrollBarExtent)+4
            dialog.setMinimumSize(width,460);dialog.resize(width,610)
        if parent is self.editor:parent.finished.connect(dialog.close)
        if dye_sort:self.install_outfit_shortcuts(dialog)
        outer=vertical(dialog,22,14);outer.addWidget(label(title,'Title'))
        if dye_sort:
            channels = horizontal()
            channel_buttons = W.QButtonGroup(dialog)
            for index, text in enumerate(('染色区 1', '染色区 2')):
                control = button(text)
                control.setCheckable(True)
                channel_buttons.addButton(control, index)
                channels.addWidget(control)
            swap_dyes = button('交换染色区', lambda: self.swap_slot_dyes(dye_slot))
            swap_dyes.setIcon(dye_swap_icon())
            swap_dyes.setIconSize(C.QSize(18, 18))
            bind_text(swap_dyes, '交换两个染色区的颜色', 'setToolTip')
            channels.addWidget(swap_dyes)
            clear_dyes = button('恢复原色', lambda: self.reset_slot_dye(dye_slot))
            bind_text(clear_dyes, '清除这件装备的所有染色', 'setToolTip')
            channels.addWidget(clear_dyes)
            channels.addStretch()
            outer.addLayout(channels)
            dialog.dye_slot = dye_slot
            dialog.dye_channel = dye_channel
        name=label('选择颜色，立即预览','Muted');outer.addWidget(name)
        choices=list(choices);defaults=list(choices)
        if dye_sort:
            layout=paths();order_path=no_links(layout.user/'dye-order.json',layout.root)
            try:
                with order_path.open('rb')as file:record=json.loads(file.read(4097))
                order=record['order']
                if type(record['version'])is not int or record['version']!=1 or not isinstance(order,list)or len(order)>255 or any(type(v)is not int or not 0<=v<=254 for v in order)or len(set(order))!=len(order):raise ValueError('Invalid dye order')
                rank={v:i for i,v in enumerate(order)}
                choices.sort(key=lambda c:(c['value']!=0,rank.get(c['value'],len(rank)+defaults.index(c))))
            except(OSError,ValueError,KeyError,TypeError,RecursionError):pass
            bar=horizontal();dialog.sort_button=button('自定义排序');dialog.sort_button.setCheckable(True);bar.addWidget(dialog.sort_button)
            dialog.reset_order_button=button('恢复默认顺序');bar.addWidget(dialog.reset_order_button);bar.addStretch();outer.addLayout(bar)

        search=W.QLineEdit();bind_text(search, '搜索名称', 'setPlaceholderText');search.setClearButtonEnabled(True);outer.addWidget(search)
        scroll=W.QScrollArea();scroll.setWidgetResizable(True);scroll.setHorizontalScrollBarPolicy(C.Qt.ScrollBarAlwaysOff)
        content=W.QWidget();grid=W.QGridLayout(content);grid.setContentsMargins(9,9,9,9);grid.setSpacing(3);grid.setAlignment(C.Qt.AlignTop|C.Qt.AlignLeft);scroll.setWidget(content);outer.addWidget(scroll,1)
        from ui.qt_color_grid import AdaptiveColorGrid, color_caption
        responsive=AdaptiveColorGrid(scroll.viewport(),grid,dialog)
        dialog.color_grid=responsive
        def caption(choice):
            return choice['label'] if dye_sort else color_caption(choice['label'], choice.get('color'))

        def show_selected():
            choice = next((choice for choice in choices if choice['value'] == selected), None)
            if choice is not None:
                name.setText(caption(choice))
        dialog.icon_buttons={};dialog.color_buttons=[]
        def refresh_icons(changed):
            if -1 in changed:
                for control,color,metallic in dialog.color_buttons:control.setIcon(self.color_swatch_icon(color,metallic=metallic))
            for identifier in changed:
                for control in dialog.icon_buttons.get(identifier,[]):control.setIcon(self.icon(identifier))
        dialog.refresh_icons=refresh_icons
        def save_order(rows):
            order_path.parent.mkdir(parents=True,exist_ok=True);no_links(order_path,layout.root)
            file=C.QSaveFile(str(order_path));file.setDirectWriteFallback(False)
            if not file.open(C.QIODevice.WriteOnly):raise OSError(file.errorString())
            raw=(json.dumps({'version':1,'order':[c['value']for c in rows]},ensure_ascii=False)+'\n').encode('utf8')
            if file.write(raw)!=len(raw):
                error=file.errorString();file.cancelWriting();raise OSError(error)
            if not file.commit():raise OSError(file.errorString())

        def move_color(source,target):
            if not dye_sort or not dialog.sort_button.isChecked()or source==target or not source or not target:return
            moved=next((c for c in choices if c['value']==source),None)
            if moved is None or not any(c['value']==target for c in choices):return
            rows=[c for c in choices if c['value']!=source];at=next(i for i,c in enumerate(rows)if c['value']==target)
            # Move before an earlier target, or after a later target.
            if next(i for i,c in enumerate(choices)if c['value']==source)<next(i for i,c in enumerate(choices)if c['value']==target):at+=1
            rows.insert(at,moved)
            try:save_order(rows)
            except(OSError,ValueError)as error:name.setText((tr('排序未保存：') + str(error)));return
            choices[:]=rows
            # Keep the active QDrag source alive: move existing widgets only.
            widgets={}
            while grid.count():
                item=grid.takeAt(0);widget=item.widget()
                if widget is not None:widgets[widget.value]=widget
            responsive.set_buttons([widgets[c['value']]for c in choices])
            bind_text(name, '顺序已保存；可继续拖动，原色固定在首位。')

        def render(text=''):

            dialog.icon_buttons={};dialog.color_buttons=[]
            while grid.count():
                item=grid.takeAt(0)
                if item.widget():item.widget().hide();item.widget().deleteLater()
            rows=[choice for choice in choices if text in choice['label']]
            for i,choice in enumerate(rows):
                color=choice.get('color','#333b48');b=DraggableColorButton(choice['value'],str(id(dialog)),move_color)if dye_sort else button('')
                if dye_sort:
                    b.sorting=dialog.sort_button.isChecked();b.setCursor(C.Qt.OpenHandCursor if b.sorting and b.value else C.Qt.PointingHandCursor)
                border='2px solid #d2fff5'if choice['value']==selected else'1px solid #58626c'
                description = caption(choice)
                b.setFixedSize(28,28);b.setToolTip(description);b.setAccessibleName(description)
                metallic=bool(choice.get('metallic',False));b.setIcon(self.color_swatch_icon(color,metallic=metallic));b.setIconSize(C.QSize(28,28));dialog.color_buttons.append((b,color,metallic))
                b.setStyleSheet(f'QPushButton {{ background:transparent;border:{border};border-radius:0;padding:0; }} QPushButton:hover {{ border:2px solid white; }}')
                def pick(c=choice):
                    nonlocal selected
                    if dye_sort:
                        if not dialog.sort_button.isChecked():
                            callback(dialog.dye_channel, c['value'])
                        return
                    callback(c['value'])
                    selected=c['value'];position=scroll.verticalScrollBar().value();render(search.text())
                    scroll.verticalScrollBar().setValue(position);name.setText(caption(c))
                b.clicked.connect(lambda _=False,p=pick:p())
                b.enterEvent=lambda e, description=description: name.setText(description)
                if not dye_sort:
                    b.leaveEvent=lambda e: show_selected()
                grid.addWidget(b,i//columns,i%columns)
            responsive.set_buttons([row[0]for row in dialog.color_buttons])
        if dye_sort:
            keys = ('first', 'second')

            def set_selected(value):
                nonlocal selected
                if selected==value:return
                selected=value;position=scroll.verticalScrollBar().value();render(search.text());scroll.verticalScrollBar().setValue(position)

            def sync_dyes():
                current, count = self.dye_target(dye_slot)
                for index in range(2):
                    channel_buttons.button(index).setEnabled(index < count)
                swap_dyes.setEnabled(count >= 2)
                clear_dyes.setEnabled(any(current[key] for key in keys[:count]))
                content.setEnabled(bool(count))
                if not count:
                    return
                if dialog.dye_channel == 'second' and count == 1:
                    dialog.dye_channel = 'first'
                channel_buttons.button(keys.index(dialog.dye_channel)).setChecked(True)
                value = current[dialog.dye_channel]
                if value != selected:
                    set_selected(value)
                    if not dialog.sort_button.isChecked():
                        show_selected()

            def choose_channel(index):
                dialog.dye_channel = keys[index]
                sync_dyes()
                if not dialog.sort_button.isChecked():
                    show_selected()

            dialog.sync_dyes = sync_dyes
            dialog.choose_dye_channel = choose_channel
            channel_buttons.idClicked.connect(choose_channel)
            def sorting(active):
                search.clear();search.setEnabled(not active);bind_text(dialog.sort_button, '完成排序'if active else'自定义排序')
                bind_text(name, '拖动色块调整顺序，自动保存；原色固定在首位。'if active else'选择颜色，立即预览');render()
            def reset_order():
                try:save_order(defaults)
                except(OSError,ValueError)as error:name.setText((tr('排序未保存：') + str(error)));return
                choices[:]=defaults
                if dialog.sort_button.isChecked():dialog.sort_button.setChecked(False)
                else:render()
                bind_text(name, '已恢复默认顺序。')
            dialog.sort_button.toggled.connect(sorting);dialog.reset_order_button.clicked.connect(reset_order)
        search.textChanged.connect(render);render()
        if dye_sort:
            dialog.sync_dyes()
        show_selected()
        actions=horizontal();actions.addStretch();actions.addWidget(button('关闭',dialog.close,ghost=True));outer.addLayout(actions)
        return self.show_dialog(dialog,near_cursor=True)

    def dye_icon(self,stain):
        identifier=self.library.dye_icon(stain)if self.library and stain else None
        return self.icon(identifier)if identifier else G.QIcon()

    def reset_slot_dye(self,slot,channel=None):
        keys=('first','second')
        self.set_slot_dyes(slot,dict.fromkeys(keys if channel is None else (keys[channel-1],),0))

    def set_slot_dyes(self,slot,values):
        if not self.ready or self.closing:return
        if slot in WEAPONS:
            from ui.qt_weapons import set_dyes
            return set_dyes(self,slot,values)
        choice,count=self.dye_target(slot)
        values={key:values[key] for key in ('first','second')[:count] if key in values}
        if not values:return
        before=self.outfit_snapshot()
        settings=deepcopy(self.dye_settings())
        settings[slot].update(values)
        self.save_dye_settings(settings)
        choice.update(values)
        self.finish_outfit_change(before)

    def swap_slot_dyes(self,slot):
        choice,count=self.dye_target(slot)
        if count>=2:self.set_slot_dyes(slot,{'first':choice['second'],'second':choice['first']})

    def dye_target(self, slot):
        if slot in WEAPONS:
            choice = self.state.get('weapons', {}).get(slot, {})
            items, hidden = self.weapon_items, self.hidden_weapons
        else:
            choice = self.state['equipment'][slot]
            items, hidden = self.items, self.hidden_equipment
        item=self.worn_item(slot,choice,items.get(choice.get('item_id'),{}))
        return choice, 0 if slot in hidden else item.get('dye_count', 0)

    def open_dyes(self, slot, channel):
        choice, count = self.dye_target(slot)
        if not self.ready or self.closing or count < channel:
            return
        for dialog in self.dialogs:
            if getattr(dialog, 'dye_slot', None) == slot:
                dialog.choose_dye_channel(channel - 1)
                dialog.raise_()
                dialog.activateWindow()
                return dialog
        colors = [{'value': 0, 'label': tr('原色'), 'color': UNDYED_SWATCH_COLOR}]
        colors.extend({'value': dye['stain_id'], 'label': dye['name'], 'color': '#%06x' % (dye['color'] & 0xffffff),
                       'metallic': bool(dye.get('metallic'))} for dye in self.boot['dyes'] if dye['stain_id'])

        key = 'first' if channel == 1 else 'second'
        return self.palette(tr(UI_SLOTS[slot]),colors,choice[key],
                            lambda key,value:self.set_slot_dyes(slot,{key:value}),
                            dye_slot=slot,dye_channel=key)

    def open_editor(self,key=None):
        if not self.boot or self.job:return
        if self.editor and self.editor.isVisible():self.character_manager.close();self.editor.raise_();return
        key=key or self.boot['preset_id']
        cursor=G.QCursor.pos()
        def done(record):
            self.editor_record=record;self.draft=deepcopy(record['appearance']['rendered_parameters']if record['appearance']['is_preview']else record['parameters'])
            self.editor_menu_tribe=None
            self.editor=AppearanceDialog(self);self.show_dialog(self.editor,near_cursor=True,cursor=cursor);self.character_manager.close()
        self.submit(self.engine.describe_appearance,done,key)

    def editor_change(self,option,value):
        field=option['field'];self.draft[field]=(self.draft[field]&~option['mask'])|value
        if field=='face'and self.editor:
            from cn_barber_hair import hair_compatible
            hair=next(o for o in self.editor_record['fields']if o['field']=='hair')
            current=next((choice for choice in hair['choices']if choice['value']==self.draft['hair']),None)
            if current is not None and not hair_compatible(current,self.draft):
                self.draft['hair']=next(choice['value']for choice in hair['choices']if hair_compatible(choice,self.draft))
            self.editor.build_fields()
        if field=='tribe':
            self.editor_menu_tribe=value
        self.editor.update_status()
        if field=='tribe':self.editor.preview_timer.start(120)
        else:self.queue_appearance_preview()

    def queue_appearance_preview(self):
        if (self.editor and self.editor.realtime.isChecked()
                and not self.editor.preview_timer.isActive()):
            self.editor.preview_timer.start(33)

    def flush_appearance_preview(self):
        if not self.editor or not self.editor.isVisible():return
        if self.job is not None:self.editor.preview_timer.start(33);return
        tribe=getattr(self,'editor_menu_tribe',None)
        if tribe is not None:
            self.editor_menu_tribe=None
            def done(record):
                if self.editor and self.draft['tribe']==tribe:
                    self.editor_record['fields']=record['fields'];self.editor.build_fields()
                self.queue_appearance_preview()
            self.submit(self.engine.describe_appearance,done,self.editor_record['id'],tribe);return
        if not self.editor.realtime.isChecked():return
        if self.engine.active_preset==self.editor_record['id']and self.draft==self.engine.rendered_parameters:return
        self.submit_editor(True,live=True)

    def restore_editor(self):
        if not self.editor or self.job is not None:return
        self.editor.preview_timer.stop()
        def done(record):
            if not self.editor:return
            self.editor_record=record;self.draft=deepcopy(record['parameters']);self.editor_menu_tribe=None
            self.editor.build_fields();self.editor.update_status();self.submit_editor(True)
        if self.submit(self.engine.describe_appearance,done,self.editor_record['id']):self.editor.set_busy(True)

    def submit_editor(self,preview,*,live=False):
        if self.job:return
        record=self.editor_record;draft=deepcopy(self.draft)
        payload={'id':record['id'],'sha256':record['sha256'],'changes':{k:v for k,v in draft.items()if v!=record['parameters'][k]}}
        def done(result):
            if preview:
                if result.get('character_cache',{}).get('material_scene_reused') and self.boot['preset_id']==record['id']:
                    self.refresh_appearance_status(result['appearance'])
                    self.component_presets.update(self.boot)
                    self.accept_result(result,refresh=False,refresh_outfit=result['state']!=self.good)
                else:
                    self.accept_result(result)
                if self.editor:
                    self.editor.set_busy(False);self.editor.update_status()
                    if self.draft!=draft and self.editor.realtime.isChecked():
                        self.editor.preview_timer.start(0)
            else:
                self.refresh_boot()
                record['parameters']=deepcopy(result['preset']['parameters']);record['sha256']=result['preset']['sha256']
                self.editor.update_status();self.schedule_session_save()
                self.message.set('已保存预设，模型保持原样'if result.get('cache_ready',True)else'预设已保存，缓存准备未完成：'+str(result.get('cache_error','')))
        bind_text(self.editor.status, '正在更新角色…'if preview else'正在保存预设…')
        self.editor.set_busy(True,live=live)
        self.live_edit_job=live
        self.submit(self.engine.run,done,'appearance_preview'if preview else'appearance_save',payload)

    def upgrade_benchmark_in_editor(self):
        if not self.editor or self.job is not None:return
        editor=self.editor;record=self.editor_record
        payload={'id':record['id'],'sha256':record['sha256'],
                 'changes':{k:v for k,v in self.draft.items()if v!=record['parameters'][k]}}
        editor.preview_timer.stop()
        def done(result):
            self.accept_result(result)
            if self.editor is editor:
                self.editor_record=result['editor'];self.draft=deepcopy(self.editor_record['parameters'])
                self.editor_menu_tribe=None
                editor.build_fields();editor.update_status()
        if self.submit(self.engine.run,done,'benchmark_upgrade',payload):editor.set_busy(True)

    def store_outfit(self,name,identifier=None,*,category_id=None):
        name=name.strip()[:32]
        if not name:raise ValueError('请为模版起个名字')
        if identifier is None:
            rows=self.engine.save({'name':name,'state':self.good,'category_id':category_id});identifier=rows[0]['id']
        else:
            self.engine.replace_saved_outfit(identifier,name,self.good)
        self.applied_template_id=identifier

    def save_outfit(self):
        if not self.ready:return
        if self.job or self.dirty or self.effect_deferred is not None:
            self.message.set('预览正在更新，请完成后再保存模版');return
        try:
            identifier=getattr(self,'applied_template_id',None)
            record=next((row for row in self.engine.saved()if row['id']==identifier),None)if identifier else None
            if record:
                dialog=W.QMessageBox(self.window);bind_text(dialog, '保存模版', 'setWindowTitle')
                dialog.setText(((tr('将当前装备、染色和面部配饰更新到“') + record['name']) + '”？'))
                update=dialog.addButton('更新此模版',W.QMessageBox.AcceptRole)
                save_as=dialog.addButton('另存为新模版',W.QMessageBox.ActionRole)
                dialog.addButton('取消',W.QMessageBox.RejectRole);dialog.setDefaultButton(update);dialog.exec()
                if dialog.clickedButton()is update:
                    self.store_outfit(record['name'],record['id']);self.message.set('模版已更新');return
                if dialog.clickedButton()is not save_as:return
            from ui.qt_saved_outfits import SaveTemplateDialog
            dialog = SaveTemplateDialog(self.window, self.engine.saved_categories(),
                                        name=record['name'] if record else '', save_as=bool(record))
            if dialog.exec() == W.QDialog.Accepted:
                self.store_outfit(dialog.name.text(), category_id=dialog.category.currentData())
                self.message.set('新模版已保存')
        except Exception as error:self.message.set('模版未能保存：'+str(error))

    def saved_dialog(self):
        if not self.boot:return
        from ui.qt_saved_outfits import SavedOutfitsDialog
        self.show_dialog(SavedOutfitsDialog(self))


class CharacterManagerDialog(W.QDialog):
    def __init__(self,controller):
        super().__init__(controller.window);self.c=controller;self.last_active=None
        bind_text(self,'角色管理','setWindowTitle');self.resize(560,390);self.setMinimumWidth(480)
        outer=vertical(self,22,14);heading=horizontal();heading.addWidget(label('角色管理','Title'));heading.addStretch()
        self.count=label('','Badge');heading.addWidget(self.count);outer.addLayout(heading)
        self.current=label('正在加载角色…','Muted');self.current.setWordWrap(True);outer.addWidget(self.current)
        self.preset_combo=PresetComboBox();self.preset_combo.setMinimumWidth(300)
        bind_text(self.preset_combo, '输入名称或文件名搜索预设，选择后点击“使用此角色”切换', 'setToolTip')
        self.preset_combo.activated.connect(self.update_state);outer.addWidget(self.preset_combo)
        self.info=label('','Muted');self.info.setWordWrap(True);self.info.setMinimumHeight(60);outer.addWidget(self.info)
        use=horizontal();self.use_button=button('使用此角色',lambda:controller.select_preset(self.preset_combo.currentIndex()),primary=True)
        self.edit_button=button('编辑外观',lambda:controller.open_editor(self.preset_combo.currentData()))
        use.addWidget(self.use_button,1);use.addWidget(self.edit_button,1);outer.addLayout(use)
        actions=horizontal();self.new_button=button('新建预设',controller.create_preset);self.import_button=button('导入预设',controller.import_preset)
        self.delete_button=button('删除预设',controller.delete_selected_preset)
        self.delete_button.setStyleSheet('QPushButton {color:#edaaa6;} QPushButton:disabled {color:#586577;}')
        for b in(self.new_button,self.import_button,self.delete_button):actions.addWidget(b,1)
        outer.addLayout(actions)
        self.status=label('','Warning');self.status.setWordWrap(True);outer.addWidget(self.status);outer.addStretch()
        footer=horizontal();footer.addStretch();footer.addWidget(button('关闭',self.reject,ghost=True));outer.addLayout(footer)
        def finished(_):
            if self in controller.dialogs:controller.dialogs.remove(self)
        self.finished.connect(finished)

    def update_state(self,*_):
        c=self.c;boot=c.boot or{};records=boot.get('presets',[]);key=self.preset_combo.currentData()
        selected=next((p for p in records if p['id']==key),None)
        active=next((p for p in records if p['id']==boot.get('preset_id')),None)
        self.count.setText((str(len(records)) + tr(' 份预设')));self.current.setText(((tr('当前使用：') + active['name']) if active else tr('正在加载角色…')))
        if selected:
            p=selected['parameters'];sex='女性'if p['gender']else'男性'
            self.info.setText((((selected['file_name']+'\n'+selected['clan']+' · '+sex + tr(' · 发型 ')) + str(p['hair'])) + (tr(' · 正在使用') if selected is active else '')))
        else:bind_text(self.info, '选择要使用、编辑或删除的角色预设。')
        engine=getattr(c,'engine',None);available=bool(engine is not None and engine.ready.done()and boot)
        busy=c.job is not None or c.editor is not None
        self.preset_combo.setEnabled(available and not busy)
        for b in(self.new_button,self.import_button):b.setEnabled(available and not busy)
        for b in(self.use_button,self.edit_button):b.setEnabled(available and not busy and selected is not None)
        self.delete_button.setEnabled(available and not busy and selected is not None and len(records)>1)
        bind_text(self.delete_button, '至少保留一份角色预设'if len(records)<2 else'删除软件内的预设副本，原始导入文件不受影响', 'setToolTip')
        bind_text(self.status, '请先关闭外观编辑窗口，再切换或删除角色。'if c.editor else'正在处理，请稍候…'if c.job is not None else
            '当前角色的外观修改尚未保存；请在“编辑外观”中保存。'if boot.get('appearance',{}).get('is_preview')else'')


class FavoriteEquipmentDialog(W.QDialog):
    def __init__(self,controller,slot):
        super().__init__(controller.window)
        self.c=controller;self.slot=slot
        self.page_index=0;self.page_count=1;self.page_size=60
        self.c.install_outfit_shortcuts(self)
        self.setWindowTitle((SLOTS[slot] + tr('收藏')));self.resize(470,620)
        outer=vertical(self,16,10)
        self.note=label('','Muted');outer.addWidget(self.note)
        self.list=W.QListWidget();self.list.setMouseTracking(True)
        self.list.setItemDelegate(EquipmentDelegate(self.list,use_item_selection=True))
        self.list.setSelectionMode(W.QAbstractItemView.SingleSelection)
        self.list.setVerticalScrollMode(W.QAbstractItemView.ScrollPerPixel)
        outer.addWidget(self.list,1)
        self.list.itemClicked.connect(self.try_item)
        self.list.setContextMenuPolicy(C.Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self.context_menu)
        pages=horizontal(spacing=5)
        self.previous_page=button('‹ 上一页',lambda:self.go_page(self.page_index-1),ghost=True)
        pages.addWidget(self.previous_page);pages.addStretch()
        self.page_number=W.QSpinBox();self.page_number.setRange(1,1)
        bind_text(self.page_number, '第 ', 'setPrefix');bind_text(self.page_number, ' 页', 'setSuffix');self.page_number.setMaximumWidth(90)
        bind_text(self.page_number, '输入页码后按回车跳转', 'setToolTip')
        self.page_number.editingFinished.connect(lambda:self.go_page(self.page_number.value()-1))
        pages.addWidget(self.page_number)
        self.page_total=label('/ 1','Muted');pages.addWidget(self.page_total);pages.addStretch()
        self.next_page=button('下一页 ›',lambda:self.go_page(self.page_index+1),ghost=True)
        pages.addWidget(self.next_page);outer.addLayout(pages)
        outer.addWidget(button('关闭',self.accept,ghost=True))
        self.populate()

    def populate(self):
        self.list.clear()
        rows=self.c.library.favorite_rows(self.slot)
        self.page_count=max(1,(len(rows)+self.page_size-1)//self.page_size)
        self.page_index=min(self.page_index,self.page_count-1)
        self.page_number.blockSignals(True)
        self.page_number.setRange(1,self.page_count);self.page_number.setValue(self.page_index+1)
        self.page_number.blockSignals(False)
        self.page_total.setText('/ '+str(self.page_count))
        self.previous_page.setEnabled(self.page_index>0)
        self.next_page.setEnabled(self.page_index+1<self.page_count)
        self.page_number.setEnabled(self.page_count>1)
        self.note.setText((tr_format('{} · {} 件收藏 · 单击试穿', f'{SLOTS[self.slot]}', f'{len(rows)}') if rows else tr_format('{}暂无收藏装备', f'{SLOTS[self.slot]}')))
        start=self.page_index*self.page_size
        for row in rows[start:start+self.page_size]:
            item=W.QListWidgetItem(row['name'])
            item.setData(C.Qt.UserRole,row);item.setIcon(self.c.icon(row.get('icon_id')))
            item.setToolTip(self.c.equipment_tooltip(row));self.list.addItem(item)
        self.list.verticalScrollBar().setValue(0)

    def go_page(self,page):
        if page==self.page_index or not 0<=page<self.page_count:return
        self.page_index=page
        self.populate()

    def try_item(self,item):
        row={**item.data(C.Qt.UserRole),'slot':self.slot}
        self.c.try_equipment_rows([row])

    def context_menu(self,position):
        item=self.list.itemAt(position)
        if item is None:return
        row=item.data(C.Qt.UserRole);menu=W.QMenu(self.list)
        menu.addAction(tr('取消收藏'),lambda:self.c.toggle_favorite(row['item_id']))
        menu.addAction(tr('查看详情 / 编辑标签'),lambda:self.c.open_equipment_details(row))
        self.c.add_item_wiki_action(menu,row['name'])
        try:menu.exec(self.list.viewport().mapToGlobal(position))
        finally:menu.deleteLater()

    def refresh_icons(self,changed):
        for index in range(self.list.count()):
            item=self.list.item(index);identifier=item.data(C.Qt.UserRole).get('icon_id')
            if identifier in changed:item.setIcon(self.c.icon(identifier))


class RelatedEquipmentDialog(W.QDialog):
    def __init__(self,controller,identifier,groups):
        super().__init__(controller.window);self.c=controller;self.groups=groups;self.identifier=identifier
        bind_text(self,'同套装备','setWindowTitle');self.resize(470,640);self.setMinimumSize(390,410)
        outer=vertical(self,16,10);outer.addWidget(label('同套装备','Title'))
        self.picker=ComboBox()
        for group in groups:self.picker.addItem(group['name'])
        outer.addWidget(self.picker);self.note=label('','Muted');self.note.setWordWrap(True);outer.addWidget(self.note)
        self.list=W.QListWidget();self.list.setMouseTracking(True);self.list.setItemDelegate(EquipmentDelegate(self.list,use_item_selection=True))
        self.list.setSelectionMode(W.QAbstractItemView.SingleSelection)
        self.list.setVerticalScrollMode(W.QAbstractItemView.ScrollPerPixel);outer.addWidget(self.list,1)
        actions=horizontal();self.try_one=button('试穿所选',self.apply_one,primary=True);actions.addWidget(self.try_one)
        self.try_all=button('试穿这一套',self.apply_all);actions.addWidget(self.try_all);actions.addStretch()
        actions.addWidget(button('关闭',self.accept,ghost=True));outer.addLayout(actions)
        self.picker.currentIndexChanged.connect(self.populate)
        self.list.currentItemChanged.connect(self.update_try_on_buttons)
        self.populate(0)

    def populate(self,index):
        group=self.groups[index];self.list.clear()
        bind_text(self.note, '按名称、模型、职业和等级找到的候选，请确认款式。'if group.get('inferred')else'游戏原生套装关联。先选中装备，再点击“试穿所选”替换对应部位。')
        rows=sorted(group['items'],key=lambda r:(list(SLOTS).index(r['slot']),r['item_id']))
        for row in rows:
            item=W.QListWidgetItem(row['name']);item.setData(C.Qt.UserRole,row);item.setIcon(self.c.icon(row.get('icon_id')))
            self.c.mark_catalogue_item(item)
            self.list.addItem(item)
            if row['item_id']==self.identifier:self.list.setCurrentItem(item)
        self.update_try_on_buttons()

    def refresh_try_on(self):
        for index in range(self.list.count()):
            self.c.mark_catalogue_item(self.list.item(index))
        self.update_try_on_buttons()

    def tryable_rows(self):
        return [item.data(C.Qt.UserRole) for item in (self.list.item(i) for i in range(self.list.count()))
                if not item.data(CATALOGUE_BLOCKED_ROLE)]

    def update_try_on_buttons(self, *_):
        current = self.list.currentItem()
        self.try_one.setEnabled(current is not None and not current.data(CATALOGUE_BLOCKED_ROLE))
        rows = self.tryable_rows()
        self.try_all.setEnabled(bool(rows) and len({row['slot'] for row in rows}) == len(rows))
        if not rows:
            hint = '当前体型不可试穿'
        elif not self.try_all.isEnabled():
            hint = '有多个同部位候选，请单件试穿。'
        elif len(rows) < self.list.count():
            hint = '试穿这一套时，仅替换当前体型可试穿的部位。'
        else:
            hint = '只替换本套包含的部位，保留其他装备和当前角色。'
        bind_text(self.try_all, hint, 'setToolTip')

    def refresh_icons(self,changed):
        for i in range(self.list.count()):
            item=self.list.item(i);identifier=item.data(C.Qt.UserRole).get('icon_id')
            if identifier in changed:item.setIcon(self.c.icon(identifier))

    def apply_one(self):
        item=self.list.currentItem()
        if item and self.try_one.isEnabled():
            self.c.try_equipment_rows([item.data(C.Qt.UserRole)])

    def apply_all(self):
        if self.try_all.isEnabled():
            self.c.try_equipment_rows(self.tryable_rows())


class EquipmentDetailsDialog(W.QDialog):
    def __init__(self,controller,row):
        super().__init__(controller.window);self.c=controller;self.item_id=row['item_id'];bind_text(self,'装备详情与标签','setWindowTitle');self.resize(560,650)
        outer=vertical(self,22,14);heading=horizontal();self.icon_label=label();self.icon_label.setFixedSize(64,64);heading.addWidget(self.icon_label)
        names=vertical(spacing=4);self.name=label('','Title');self.name.setWordWrap(True);names.addWidget(self.name);self.info=label('','Muted');self.info.setWordWrap(True);names.addWidget(self.info)
        heading.addLayout(names,1);outer.addLayout(heading)
        self.member_picker=ComboBox();outer.addWidget(self.member_picker)
        self.member_picker.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon);self.member_picker.setMinimumContentsLength(12)
        self.favorite_button=button('☆ 收藏装备',self.toggle_favorite);self.favorite_button.setCheckable(True)
        bind_text(self.favorite_button, '独立保存收藏状态，不会保存或丢弃正在编辑的标签', 'setToolTip');outer.addWidget(self.favorite_button)
        outer.addWidget(label('装备标签','Section'))
        hint=label('每件装备可添加多个标签，用逗号分隔。自动标签也可以修改或删除。','Muted');hint.setWordWrap(True);outer.addWidget(hint)
        self.tag_edit=W.QPlainTextEdit();bind_text(self.tag_edit, '例如：礼服，优雅，我的常用模版', 'setPlaceholderText');self.tag_edit.setMaximumHeight(110);outer.addWidget(self.tag_edit)
        outer.addWidget(label('当前标签（点标签进行检索）','Muted'))
        tag_scroll=W.QScrollArea();tag_scroll.setWidgetResizable(True);tag_scroll.setHorizontalScrollBarPolicy(C.Qt.ScrollBarAlwaysOff);tag_scroll.setMinimumHeight(85);tag_scroll.setMaximumHeight(140)
        self.tag_buttons=W.QWidget();self.tag_layout=W.QGridLayout(self.tag_buttons);self.tag_layout.setContentsMargins(0,0,0,0);self.tag_layout.setSpacing(6)
        tag_scroll.setWidget(self.tag_buttons);outer.addWidget(tag_scroll)
        self.origin_note=label('','Muted');self.origin_note.setWordWrap(True);outer.addWidget(self.origin_note)
        self.error=label('','Warning');self.error.setWordWrap(True);outer.addWidget(self.error);outer.addStretch()
        actions=horizontal();actions.addWidget(button('关闭',self.reject,ghost=True));actions.addStretch();actions.addWidget(button('保存标签',self.save,primary=True));outer.addLayout(actions)
        exact=controller.library.item(self.item_id);members=controller.library.members(exact['slot'],exact['model_set'])
        self.favorite_button.setVisible(not exact.get('weapon'))
        for member in members:self.member_picker.addItem(member['name']+' · #'+str(member['item_id']),member['item_id'])
        self.member_picker.setCurrentIndex(next(i for i,m in enumerate(members)if m['item_id']==self.item_id));self.member_picker.setVisible(len(members)>1)
        bind_text(self.member_picker, '同模目录内选择具体装备，每件的标签和收藏独立保存', 'setToolTip')
        self.member_picker.activated.connect(lambda index:self.load_item(self.member_picker.itemData(index)));self.load_item(self.item_id)

    def load_item(self,identifier):
        self.item_id=identifier;row=self.c.library.item(identifier);self.icon_id=row['icon_id'];self.name.setText(row['name']);self.icon_label.setPixmap(self.c.icon(row['icon_id']).pixmap(60,60))
        self.info.setText(tr_format('#{}  ·  {}  ·  Lv.{}  ·  {} 个染色区\n模型 {}  ·  {}', f'{identifier}', f"{UI_SLOTS.get(row['slot'], row['slot'])}", f"{row['level']}", f"{row['dye_count']}", f"{row['model_set']}", f"{row['category_name']}"))
        self.update_favorite_button(row['favorite']);self.tag_edit.setPlainText('，'.join(row['tags']));self.error.clear()
        while self.tag_layout.count():
            item=self.tag_layout.takeAt(0)
            if item.widget():item.widget().hide();item.widget().deleteLater()
        for i,tag in enumerate(row['tag_details']):
            def search(value=tag['tag']):
                if value not in self.c.active_tags:self.c.active_tags.append(value)
                self.c.select_slot(row['slot']);self.c.filters_changed();self.accept()
            b=button(tag['tag'],search,ghost=True);b.setText(G.QFontMetrics(b.font()).elidedText(tag['tag'],C.Qt.ElideRight,92));b.setMinimumWidth(0)
            source={'model':'模型结构或覆盖规则','name':'同模名称建议','dye':'染色能力','user':'用户标签',
                    'source':'装备获取来源','effect':'原生 IMC 特效绑定'}[tag['source']]
            b.setToolTip(tag['tag']+' · '+source);self.tag_layout.addWidget(b,i//4,i%4)
        automatic=[t['tag']for t in row['tag_details']if t['origin']=='auto']
        self.origin_note.setText(((tr('自动建议：') + ('、'.join(automatic) if automatic else tr('无'))) + tr('\n有无特效指装备的独立特效绑定。材质自身的发光属于材质表现。')))

    def save(self):
        from catalog.equipment_library import parse_tags
        try:
            self.c.library.save(self.item_id,parse_tags(self.tag_edit.toPlainText()))
            self.c.refresh_library();self.load_item(self.item_id);self.c.message.set('装备标签已保存，收藏状态不变')
        except Exception as error:self.error.setText(str(error))

    def update_favorite_button(self,favorite):
        self.favorite_button.setChecked(favorite);bind_text(self.favorite_button, '★ 已收藏（点击取消）'if favorite else'☆ 收藏装备')

    def toggle_favorite(self):
        self.c.toggle_favorite(self.item_id)
        self.update_favorite_button(self.c.library.item(self.item_id)['favorite'])


class WornEquipmentDialog(W.QDialog):
    def __init__(self, parent, rows, state):
        super().__init__(parent)
        self.outfit = state
        bind_text(self, '当前试穿装备', 'setWindowTitle')
        self.setWindowModality(C.Qt.WindowModal)
        layout = vertical(self, 12, 8)
        self.table = None
        if rows:
            self.table = table = W.QTableWidget(len(rows), 4)
            table.setHorizontalHeaderLabels([tr(text) for text in ('部位', '装备', '染色区 1', '染色区 2')])
            table.verticalHeader().hide()
            table.verticalHeader().setDefaultSectionSize(28)
            table.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
            table.setSelectionBehavior(W.QAbstractItemView.SelectRows)
            table.setSelectionMode(W.QAbstractItemView.ExtendedSelection)
            copy_selection = G.QShortcut(G.QKeySequence.StandardKey.Copy, table)
            copy_selection.setContext(C.Qt.WidgetWithChildrenShortcut)
            copy_selection.activated.connect(self.copy_table)
            table.setShowGrid(False)
            table.setAlternatingRowColors(True)
            table.setStyleSheet('QTableWidget { background:#191e27; alternate-background-color:#202733; border:1px solid #323d4d; }'
                                ' QHeaderView::section { background:#222936; color:#cbd6e3; border:0; padding:5px 8px; }'
                                ' QTableWidget::item { padding:2px 7px; }')
            for index, row in enumerate(rows):
                for column, text in enumerate(row):
                    cell = W.QTableWidgetItem(text)
                    cell.setToolTip(text)
                    table.setItem(index, column, cell)
            layout.addWidget(table)
        else:
            layout.addWidget(label('当前没有试穿装备','Muted'))
        self.notice = label('', 'Warning')
        self.notice.setWordWrap(True)
        self.notice.hide()
        layout.addWidget(self.notice)
        controls = horizontal()
        if self.table is not None:
            equipped_only = translated_widget(W.QCheckBox, '只显示已试穿')
            equipped_only.toggled.connect(self.filter_equipped_rows)
            controls.addWidget(equipped_only)
        controls.addStretch()
        self.copy_table_button = button('复制表格', lambda: self.copy_table(clear_selection=True))
        self.copy_table_button.setEnabled(bool(rows))
        controls.addWidget(self.copy_table_button)
        copy_code = button('复制 Glamourer 导入码', self.copy_glamourer)
        copy_code.setEnabled(any(row[1] for row in rows))
        controls.addWidget(copy_code)
        controls.addWidget(button('关闭', self.accept, ghost=True))
        layout.addLayout(controls)
        if self.table is not None:
            self.ensurePolished()
            table.ensurePolished()
            table.resizeColumnsToContents()
            self.table_width = table.horizontalHeader().length() + 2 * table.frameWidth()
            table.horizontalHeader().setSectionResizeMode(1, W.QHeaderView.Stretch)
            self.fit_table()
            self.installEventFilter(self)
            for widget in self.findChildren(W.QWidget):
                widget.installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() == C.QEvent.MouseButtonPress and watched is not self.copy_table_button:
            viewport = self.table.viewport()
            point = viewport.mapFromGlobal(event.globalPosition().toPoint())
            if not viewport.rect().contains(point) or not self.table.indexAt(point).isValid():
                self.table.selectionModel().clear()
        return super().eventFilter(watched, event)

    def fit_table(self):
        available = self.screen().availableGeometry()
        layout = self.layout()
        width = min(available.width() - 24, max(480, self.table_width + 48, layout.minimumSize().width()))
        table = self.table
        table_height = (table.verticalHeader().length() + table.horizontalHeader().sizeHint().height()
                        + 2 * table.frameWidth())
        height = table_height + layout.sizeHint().height() - table.sizeHint().height()
        if not self.notice.isHidden():
            height += max(0, self.notice.heightForWidth(width - 24) - self.notice.sizeHint().height())
        self.resize(width, min(available.height() - 48, height))
        if self.isVisible():
            frame = self.frameGeometry()
            x = max(available.left(), min(frame.left(), available.right() - frame.width() + 1))
            y = max(available.top(), min(frame.top(), available.bottom() - frame.height() + 1))
            self.move(x, y)

    def filter_equipped_rows(self, equipped_only):
        table = self.table
        for row in range(table.rowCount()):
            table.setRowHidden(row, equipped_only and not table.item(row, 1).text())
        self.copy_table_button.setEnabled(table.verticalHeader().hiddenSectionCount() < table.rowCount())
        self.fit_table()

    def copy_table(self, *, clear_selection=False):
        import csv
        from io import StringIO

        table = self.table
        visible = [row for row in range(table.rowCount()) if not table.isRowHidden(row)]
        if not visible:
            return
        selection = {index.row() for index in table.selectionModel().selectedRows()}
        rows = [row for row in visible if row in selection] or visible
        columns = range(table.columnCount())
        output = StringIO(newline='')
        writer = csv.writer(output, dialect='excel-tab')
        writer.writerow(table.horizontalHeaderItem(column).text() for column in columns)
        for row in rows:
            writer.writerow(table.item(row, column).text() for column in columns)
        W.QApplication.clipboard().setText(output.getvalue())
        if clear_selection:
            table.selectionModel().clear()
        self.show_copy_notice(tr_format('已复制 {} 行。', len(rows)))

    def copy_glamourer(self):
        from storage.glamourer_code import encode

        try:
            code, notices = encode(self.outfit)
        except ValueError as error:
            text = tr('Glamourer 导入码未生成：') + tr_notice(str(error))
        else:
            W.QApplication.clipboard().setText(code)
            text = ' '.join(map(tr, ('已复制。可在 Glamourer 中从剪贴板导入。', *notices)))
        self.show_copy_notice(text)

    def show_copy_notice(self, text):
        self.notice.setText(text)
        self.notice.show()
        self.fit_table()


class AppearanceDialog(W.QDialog):
    BENCHMARK_COLOR_PAIRS = {
        'highlight_color': ('hair_color', '启用挑染'),
        'left_eye_color': ('right_eye_color', '虹膜异色'),
    }

    def __init__(self,controller):
        super().__init__(controller.window);self.c=controller;bind_text(self,'编辑角色外观','setWindowTitle');self.resize(650,680)
        self.setMinimumSize(590,600);outer=vertical(self,22,14)
        outer.addWidget(label('角色外观','Title'));outer.addWidget(label((controller.editor_record['file_name'] + tr(' · 软件预设库')),'Muted'))
        self.benchmark_switch=None;self.benchmark_color_modes={}
        self.color_draft=None;self.benchmark_color_pairs={}
        if controller.editor_record.get('format_version')==9 or getattr(controller.engine,'benchmark_appearance',None) is not None:
            self.benchmark_switch=translated_widget(W.QCheckBox,'使用 8.0 捏脸')
            self.benchmark_switch.clicked.connect(lambda checked:controller.upgrade_benchmark_in_editor()if checked else None)
            outer.addWidget(self.benchmark_switch)
            self.benchmark_note = label('', 'Muted')
            self.benchmark_note.setWordWrap(True)
            outer.addWidget(self.benchmark_note)
        self.tabs=W.QTabWidget();outer.addWidget(self.tabs,1);self.build_fields()
        self.preview_timer=C.QTimer(self);self.preview_timer.setSingleShot(True);self.preview_timer.timeout.connect(controller.flush_appearance_preview)
        self.realtime=translated_widget(W.QCheckBox, '实时预览（修改不会自动保存）');self.realtime.setChecked(True);outer.addWidget(self.realtime)
        self.realtime.toggled.connect(lambda active:controller.queue_appearance_preview()if active else self.preview_timer.stop())
        progress=horizontal();self.spinner=LoadingSpinner(18);progress.addWidget(self.spinner)
        self.status=label('','Warning');progress.addWidget(self.status,1);outer.addLayout(progress)
        actions=horizontal();actions.addWidget(button('关闭',self.reject,ghost=True))
        self.restore_button=button('复原未保存修改',controller.restore_editor,ghost=True);actions.addWidget(self.restore_button);actions.addStretch()
        self.save_button=button('保存预设',lambda:controller.submit_editor(False));actions.addWidget(self.save_button)
        self.update_button=button('更新模型',lambda:controller.submit_editor(True),primary=True);actions.addWidget(self.update_button);outer.addLayout(actions)
        self.set_busy(False);self.update_status()

    def reject(self):
        if self.c.job is None:super().reject()

    def set_busy(self,busy,*,live=False):
        self.tabs.setEnabled(not busy or live);self.save_button.setEnabled(not busy);self.update_button.setEnabled(not busy);self.restore_button.setEnabled(not busy)
        if self.benchmark_switch:
            want=self.c.editor_record['format_version']==9
            if not busy:self.benchmark_switch.setChecked(want)
            self.benchmark_switch.setEnabled(not busy and not want)
            missing = want and missing_benchmark_appearance(self.c.engine)
            if want:
                text = BENCHMARK_RESOURCE_WARNING if missing else BENCHMARK_PRESET_NOTE
            else:
                text = '开启后会升级软件内的预设文件，升级后无法导入当前正式服。'
            bind_text(self.benchmark_note, text)
            self.benchmark_note.setStyleSheet('color:#dfbe88' if missing else '')

    def build_fields(self):
        for dialog in self.c.dialogs[:]:
            if dialog.parent()is self:dialog.close()
        active=self.tabs.currentIndex()
        while self.tabs.count():
            page=self.tabs.widget(0);self.tabs.removeTab(0);page.deleteLater()
        self.forms={};self.choice_controls={};self.feature_controls={};self.field_controls={};self.toggle_controls={};self.strength_controls={};self.feature_swatches={};c=self.c
        for name in('发型与体型','五官细节','特征与彩绘'):
            scroll=W.QScrollArea();scroll.setWidgetResizable(True);content=W.QWidget();form=W.QFormLayout(content)
            form.setContentsMargins(8,20,16,20);form.setHorizontalSpacing(24);form.setVerticalSpacing(18);form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
            scroll.setWidget(content);self.tabs.addTab(scroll,tr(name));self.forms[name]=form
        rows={}
        benchmark=c.editor_record.get('format_version')==9
        face=next((option for option in c.editor_record['fields'] if option['field']=='face'),{})
        face_groups=face.get('feature_groups',())
        limbal_rings=next((group['mask'] for group in face_groups if group['label']=='瞳孔轮廓'),0)
        if self.color_draft is not c.draft:
            self.color_draft = c.draft
            self.benchmark_color_pairs = {
                field: (c.draft[field] != c.draft[base], c.draft[field])
                for field, (base, _) in self.BENCHMARK_COLOR_PAIRS.items()
            } if benchmark else {}
        for option in c.editor_record['fields']:
            field=option['field'];choices=list(option['choices']);value=c.draft[field]&option['mask']
            if field == 'lip_line' and c.draft['face'] not in option['faces']:
                continue
            if option['kind']=='rgb':
                background=f'#{value:06X}'
                control=button(background)
                control.setIcon(c.color_swatch_icon(background));control.setIconSize(C.QSize(16,16))
                control.clicked.connect(lambda _=False,o=option:self.choose_rgb(o))
                self.field_controls[field]=control;rows[field]=(option['label'],control)
                continue
            if 'follow_value' in option:
                control, color_button = self.feature_color_control(option, value)
                self.field_controls[field]=color_button;rows[field]=(option['label'],control)
                continue
            if field=='hair':
                from cn_barber_hair import hair_compatible
                choices=[choice for choice in choices if hair_compatible(choice,c.draft)]
            if not any(choice['value']==value for choice in choices):choices.append({'value':value,'label':str(value)+tr('（当前预设）')})
            if field=='hair':choices=hairstyle_choices_with_names(sorted(choices,key=lambda choice:choice['value']))
            if option['kind']=='color':
                from ui.qt_color_grid import color_caption
                selected=next(choice for choice in choices if choice['value']==value);color=selected.get('color','#333b48')
                strength=not benchmark and (field=='face_paint_color'or field=='lip_color_or_fur_pattern'and c.draft['race']!=7)
                control=button(color_caption(tr('颜色 ') + str(value&127 if strength else value),selected.get('color')));control.setIcon(c.color_swatch_icon(color));control.setIconSize(C.QSize(16,16));control.setStyleSheet('QPushButton { text-align:left; }')
                def palette(o=option,b=control,has_strength=strength):
                    def pick(v):
                        v=v|(c.draft[o['field']]&128)if has_strength else v
                        c.editor_change(o,v);chosen=next(x for x in o['choices']if x['value']==v)
                        b.setText(color_caption(tr('颜色 ') + str(v&127 if has_strength else v),chosen.get('color')));b.setIcon(c.color_swatch_icon(chosen.get('color','#fff')))
                    colors=[x for x in o['choices']if x['value']<128]if has_strength else o['choices']
                    selected=c.draft[o['field']]&(127 if has_strength else 255)
                    if o.get('deduplicate_swatches'):
                        swatches = {}
                        for choice in colors:
                            color = choice['color']
                            if color not in swatches or choice['value'] == selected:
                                swatches[color] = choice
                        colors = list(swatches.values())
                    c.palette(tr(o['label']),colors,selected,pick,columns=o.get('palette_columns',12))
                control.clicked.connect(lambda _=False,p=palette:p())
            elif option['kind']=='slider':
                container=W.QWidget();row=horizontal(container,0);control=AppearanceSlider(C.Qt.Horizontal)
                limits=[x['value'] for x in option['choices']]
                control.setRange(min(limits),max(limits));control.setValue(value)
                number=label(str(control.value()),'Muted');number.setFixedWidth(28);row.addWidget(control,1);row.addWidget(number)
                control.valueChanged.connect(lambda v,o=option,n=number:(n.setText(str(v)),c.editor_change(o,v)))
                self.field_controls[field]=container;rows[field]=(option['label'],container);continue
            else:
                paint_field = field in ('face_paint', 'face_paint_2', 'face_paint_3')
                if field == 'hair':
                    control = HairstyleComboBox()
                elif paint_field:
                    control = FacePaintComboBox()
                else:
                    control = ComboBox()
                control.setProperty('appearance_field',field)
                if field=='hair':control.setToolTip(tr_format('共 {} 款；包含理发店解锁发型，无需游戏内已解锁。按当前种族、性别和脸型筛选。', f'{len(choices)}'))
                thumbnail_rows = field!='hair' and not paint_field and any(choice.get('icon_id') for choice in choices)
                if thumbnail_rows:
                    control.setIconSize(C.QSize(44,44));control.setMinimumHeight(50);control.setMaxVisibleItems(7)
                    control.setStyleSheet('QComboBox { combobox-popup:0; }')
                    view=W.QListView(control);view.setIconSize(C.QSize(44,44));view.setUniformItemSizes(True);view.setMaximumHeight(380)
                    view.setVerticalScrollBarPolicy(C.Qt.ScrollBarAsNeeded);view.setVerticalScrollMode(W.QAbstractItemView.ScrollPerPixel)
                    control.setView(view)
                for choice in choices:
                    control.addItem(c.icon(choice.get('icon_id')),tr_menu(choice['label']),choice['value'])
                    if thumbnail_rows:
                        control.setItemData(control.count()-1,C.QSize(0,50),C.Qt.SizeHintRole)
                self.choice_controls[field]=(control,choices)
                control.setCurrentIndex(next(i for i,x in enumerate(choices)if x['value']==value))
                control.activated.connect(lambda index,o=option,w=control:c.editor_change(o,w.itemData(index)))
            self.field_controls[field]=control;rows[field]=(option['label'],control)
        for field, (enabled, _) in self.benchmark_color_pairs.items():
            _, title = self.BENCHMARK_COLOR_PAIRS[field]
            control = translated_widget(W.QCheckBox, title)
            control.setChecked(enabled)
            control.toggled.connect(lambda checked, key=field: self.toggle_benchmark_color(key, checked))
            self.field_controls[field].setEnabled(enabled)
            rows[field, 'toggle'] = ('', control)
        ring_labels={32:'右眼',64:'左眼'}
        toggles=[('highlight_flags',128,'启用挑染'),('eyes',128,'使用小虹膜'),('face_paint',128,'镜像彩绘')]+[
            ('facial_features',1<<i,ring_labels[1<<i] if limbal_rings&(1<<i) else f'面部特征 {i+1}')for i in range(7)]
        if benchmark:toggles.extend((field,128,'镜像彩绘') for field in ('face_paint_2','face_paint_3'))
        for field,bit,text in toggles:
            if field=='highlight_flags' and benchmark:continue
            if field=='eyes' and benchmark:
                control=ComboBox()
                control.addItem(tr('最大'),0);control.addItem(tr('最小'),bit)
                control.setCurrentIndex(int(bool(c.draft[field]&bit)))
                control.activated.connect(lambda index,w=control,b=bit:c.editor_change({'field':'eyes','mask':b},w.itemData(index)))
                rows[field,bit]=('眼瞳',control)
                continue
            if field=='facial_features':
                control=FaceFeatureCheckBox(tr_menu(text));self.feature_controls[bit]=control
            else:
                control=W.QCheckBox(tr_menu(text))
            control.setChecked(bool(c.draft[field]&bit))
            def toggle(checked,f=field,b=bit):
                c.draft[f]=(c.draft[f]|b)if checked else(c.draft[f]&~b);self.update_status();c.queue_appearance_preview()
            control.toggled.connect(toggle)
            self.toggle_controls[field,bit]=control;rows[field,bit]=('',control)
        for field,key,title,allow_none in(('lip_color_or_fur_pattern','lip_strength','唇色浓淡',True),('face_paint_color','paint_strength','面妆浓淡',False)):
            if benchmark or field not in rows or field=='lip_color_or_fur_pattern'and c.draft['race']==7:continue
            control=ComboBox()
            if allow_none:control.addItem(tr('无'),'none')
            control.addItem(tr('淡'),'light');control.addItem(tr('浓'),'dark')
            current='none'if allow_none and not c.draft['mouth']&128 else'light'if c.draft[field]&128 else'dark'
            control.setCurrentIndex(control.findData(current))
            control.activated.connect(lambda index,w=control,f=field:self.set_color_strength(f,w.itemData(index)))
            self.strength_controls[field]=control;rows[key]=(title,control)
            if allow_none:self.field_controls[field].setEnabled(bool(c.draft['mouth']&128))
        # Place each color and switch beside the appearance it changes. These
        # are the original controls/callbacks; resource and DAT values are intact.
        feature_keys=[('facial_features',1<<i) for i in range(7)]
        feature_groups=[(group['label'],[key for key in feature_keys if key[1]&group['mask']]
                         +(['facial_feature_color'] if group['color'] else [])) for group in face_groups]
        if not feature_groups:
            feature_groups=[('脸部特征',feature_keys+['facial_feature_color'])]
        layout=[('发型与体型',[
            ('身份与肤色',['tribe','skin_color']),
            ('发型与颜色',['hair','hair_color',('highlight_flags',128),('highlight_color','toggle'),'highlight_color']),
            ('体型与特征',['height','bust','ear_muscle_tail_size','tail_or_ear_type'])]),
            ('五官细节',[
                ('脸部轮廓',['face','jaw']),
                ('眉眼',['eyebrows','eyebrow_color','eyes',('eyes',128),'pupil_size','eye_brightness',
                         'right_eye_color',('left_eye_color','toggle'),'left_eye_color','eyelash_color']),
                ('鼻与嘴',['nose','mouth','lip_line','lip_strength']+([]if c.draft['race']==7 else['lip_color_or_fur_pattern'])
                         +['lip_color_strength','lip_gloss'])]),
            ('特征与彩绘',[
                *feature_groups,
                ('毛纹',['lip_color_or_fur_pattern']if c.draft['race']==7 else[]),
                ('面部彩绘',['face_paint',('face_paint',128),'paint_strength','face_paint_color'])])]
        if benchmark:
            from probe_appearance_presets import BENCHMARK_PAINT
            design=layout[-1][1]
            design.pop()
            for title,(pattern,color,strength) in zip(('彩绘第 1 层','彩绘第 2 层','彩绘第 3 层'),BENCHMARK_PAINT):
                design.append((title,[pattern,(pattern,128),color,strength]))
        for tab,sections in layout:
            form=self.forms[tab]
            for title,keys in sections:
                present=[key for key in keys if key in rows]
                if not present:continue
                heading=label(title,'Section');heading.setContentsMargins(0,8,0,2);form.addRow(heading)
                if any(isinstance(key,tuple) and key[0]=='facial_features' for key in present):
                    grid=W.QWidget();cells=W.QGridLayout(grid);cells.setContentsMargins(0,0,0,0);cells.setHorizontalSpacing(16)
                    for index,key in enumerate(key for key in present if isinstance(key,tuple)):
                        cells.addWidget(rows.pop(key)[1],index//2,index%2)
                    form.addRow(grid)
                for key in present:
                    if key in rows:
                        text,control=rows.pop(key)
                        form.addRow(tr(text),control)
        # Retain future source-menu fields even before a dedicated section is
        # assigned to them; no native option is silently dropped by the layout.
        for text,control in rows.values():self.forms['特征与彩绘'].addRow(tr(text),control)
        self.refresh_icons()
        if active>=0:self.tabs.setCurrentIndex(active)

    def feature_color_control(self, option, value):
        c=self.c
        field, follow_value=option['field'],option['follow_value']
        choices={choice['value']:choice for choice in option['choices']}
        container=W.QWidget();row=horizontal(container,0)
        color_button=button('')
        color_button.setIconSize(C.QSize(16,16))
        follow=translated_widget(W.QCheckBox,'与发色相同')
        follow.setChecked(value==follow_value)
        last_color=value if value!=follow_value else 0
        row.addWidget(color_button,1);row.addWidget(follow)

        def update():
            selected=c.draft[field]
            color=(f"#{c.draft['hair_color']:06X}" if selected==follow_value
                   else choices.get(selected,{}).get('color','#FFFFFF'))
            color_button.setText(color.upper())
            color_button.setIcon(c.color_swatch_icon(color))

        def pick(selected):
            nonlocal last_color
            last_color=selected
            with C.QSignalBlocker(follow):
                follow.setChecked(False)
            c.editor_change(option,selected)
            update()

        follow.toggled.connect(lambda checked:(c.editor_change(option,follow_value if checked else last_color),update()))
        color_button.clicked.connect(lambda:c.palette(tr(option['label']),choices.values(),last_color,pick,
                                                       columns=option['palette_columns']))
        self.feature_swatches[field]=update
        update()
        return container,color_button

    def refresh_benchmark_swatch(self, field):
        control = self.field_controls[field]
        value = f'#{self.c.draft[field]:06X}'
        control.setText(value)
        control.setIcon(self.c.color_swatch_icon(value))

    def toggle_benchmark_color(self, field, enabled):
        c = self.c
        base, _ = self.BENCHMARK_COLOR_PAIRS[field]
        _, previous = self.benchmark_color_pairs[field]
        if not enabled:
            previous = c.draft[field]
            for dialog in c.dialogs[:]:
                if dialog.parent() is self and dialog.property('benchmark_color_field') == field:
                    dialog.close()
        self.benchmark_color_pairs[field] = (enabled, previous)
        self.field_controls[field].setEnabled(enabled)
        c.editor_change({'field': field, 'mask': 0xffffff}, previous if enabled else c.draft[base])
        self.refresh_benchmark_swatch(field)

    def choose_rgb(self,option):
        from ui.qt_benchmark_colors import BenchmarkColorDialog
        c=self.c
        field=option['field']
        existing=next((dialog for dialog in c.dialogs if dialog.parent() is self and dialog.property('benchmark_color_field')==field),None)
        if existing is not None:existing.raise_();existing.activateWindow();return
        picker=BenchmarkColorDialog(self,option,c.draft[field],c.color_swatch_icon,
                                    self.benchmark_color_modes.get(field,0),
                                    original=c.editor_record['parameters'][field])
        picker.setProperty('benchmark_color_field',field)
        picker.modes.currentChanged.connect(lambda mode:self.benchmark_color_modes.__setitem__(field,mode))
        def selected(rgb):
            for linked, (enabled, _) in self.benchmark_color_pairs.items():
                if not enabled and self.BENCHMARK_COLOR_PAIRS[linked][0] == field:
                    c.draft[linked] = rgb
                    self.refresh_benchmark_swatch(linked)
            c.editor_change(option,rgb)
            self.refresh_benchmark_swatch(field)
            if field=='hair_color':
                self.refresh_icons()
        picker.selected.connect(selected)
        return c.show_dialog(picker,near_cursor=True)

    def set_color_strength(self,field,mode):
        c=self.c
        if field=='lip_color_or_fur_pattern':
            if c.draft['race']==7:return
            c.draft['mouth']=(c.draft['mouth']&127)if mode=='none'else(c.draft['mouth']|128)
            self.field_controls[field].setEnabled(mode!='none')
        if mode!='none':c.draft[field]=(c.draft[field]&127)|(128 if mode=='light'else 0)
        self.update_status();c.queue_appearance_preview()

    def refresh_icons(self,changed=None):
        if changed is None or -1 in changed:
            for option in self.c.editor_record['fields']:
                if option['kind']=='color':
                    control=self.field_controls.get(option['field'])
                    if control is None:continue
                    refresh=self.feature_swatches.get(option['field'])
                    if refresh is not None:
                        refresh()
                        continue
                    selected=next((c for c in option['choices']if c['value']==self.c.draft[option['field']]),{})
                    control.setIcon(self.c.color_swatch_icon(selected.get('color','#333b48')))
        for control,choices in self.choice_controls.values():
            for index,choice in enumerate(choices):
                identifier=choice.get('icon_id')
                if identifier and(changed is None or identifier in changed):control.setItemIcon(index,self.c.icon(identifier))
        face=next((o for o in self.c.editor_record['fields']if o['field']=='face'),{})
        choice=next((o for o in face.get('choices',())if o['value']==self.c.draft['face']),{})
        pending=getattr(self.c,'pending_icons',())
        for index in range(7):
            icons=choice.get('feature_icons',());identifier=icons[index]if index<len(icons)else 0
            if changed is None or identifier in changed:
                icon=self.c.icon(identifier) if identifier else None
                self.feature_controls[1<<index].set_thumbnail(icon,loading=identifier in pending)

    def update_status(self):
        c=self.c;saved=c.draft==c.editor_record['parameters'];updated=c.draft==c.engine.rendered_parameters and c.engine.active_preset==c.editor_record['id']
        self.status.setText((((tr('已保存到预设') if saved else tr('修改尚未保存')) + ' · ') + (tr('模型已更新') if updated else tr('模型尚未更新'))))


class DesktopSession(C.QObject):
    """Apply game-directory changes after the old GPU worker releases HWND."""
    def __init__(self,application,store,game,preset=None,*,update_controller=None):
        super().__init__(application);self.application=application;self.store=store;self.next_game=None;self.settings_dialog=None
        self.preset=preset or (ROOT/'defaults/test.dat' if (ROOT/'defaults/test.dat').is_file() else paths().presets/'test.dat');self.controller=None
        self.timer=C.QTimer(self);self.timer.setInterval(40);self.timer.timeout.connect(self.poll);self.timer.start()
        self.update_folder=None
        from ui.qt_updates import UpdateController
        self.updates=update_controller or UpdateController(self)
        if update_controller is not None:self.updates.attach(self)
        self.start(game)

    def start(self,game):
        self.window=WardrobeWindow();self.controller=QtClient(self.window,game,self.preset,settings_handler=self.open_settings,studio=self.store.studio(),studio_store=self.store);self.window.show()

    def install_update(self,folder):
        self.update_folder=folder;self.window.setEnabled(False)
        if self.settings_dialog:self.settings_dialog.reject()
        self.controller.close()

    def open_settings(self,*,page=None):
        if self.settings_dialog:
            self.settings_dialog.select_page(page);self.settings_dialog.raise_();self.settings_dialog.activateWindow();return
        from ui.qt_settings import SettingsDialog
        existing=getattr(self.controller,'lighting_dialog',None)
        if existing is not None:existing.raise_();existing.activateWindow();return
        host=getattr(self.controller,'component_host',None)
        dialog=SettingsDialog(self.store,self.controller.game,parent=self.window,storage_context=self.controller.storage_identity,update_controller=self.updates,memory_release=self.controller.release_memory,studio=self.controller.studio,
                              dlaa_support=getattr(getattr(self.controller.engine,'renderer',None),'dlaa_support',None),
                              component_catalog=host.catalog if host is not None else None)
        dialog.select_page(page)
        self.controller.connect_scene_settings(dialog,self.store)
        self.settings_dialog=dialog
        def finish(result):
            self.settings_dialog=None
            if result==W.QDialog.Accepted:
                if dialog.saved_game==self.controller.game and dialog.saved_benchmark==self.controller.benchmark_path:
                    self.controller.apply_studio(dialog.saved_studio)
                else:self.next_game=dialog.saved_game;self.controller.close()
            dialog.deleteLater()
        dialog.finished.connect(finish);dialog.show()

    def poll(self):
        if not self.controller.closed:return
        self.window.deleteLater()
        if self.update_folder:
            from storage.updates import launch_helper
            try:launch_helper(self.update_folder)
            except Exception as error:
                W.QMessageBox.warning(None,tr('更新未开始'),str(error));self.update_folder=None;self.start(self.controller.game);return
            self.timer.stop();self.application.quit();return
        if self.next_game:
            game=self.next_game;self.next_game=None;self.start(game)
        else:self.timer.stop();self.application.quit()


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--game',type=Path);parser.add_argument('--preset',type=Path)
    args=parser.parse_args();migrate();os.chdir(ROOT);application=W.QApplication.instance()or W.QApplication(sys.argv[:1]);application.setStyle('Fusion');application.setStyleSheet(STYLE)
    application.setFont(G.QFont('Microsoft YaHei UI',10));application.setQuitOnLastWindowClosed(False)
    from storage.settings import SettingsStore,validate_game
    store=SettingsStore();set_language(store.ui_language())
    from ui.qt_updates import StartupUpdates
    startup=StartupUpdates(application)
    try:
        if not startup.run():return 0
        game,error=store.read()
        if args.game:
            try:game=store.save(validate_game(args.game));error=''
            except Exception as issue:game=None;error=str(issue)
        automatic_host=store.network_setup_host()if not args.game else None
        if game is None or automatic_host:
            from ui.qt_first_run import open_source_setup
            game=open_source_setup(store,args.game,error=error,automatic_host=automatic_host)
            if game is None:return 0
        session=DesktopSession(application,store,game,args.preset,update_controller=startup.updates)
        return application.exec()
    finally:startup.updates.shutdown()


def startup_check():
    application=W.QApplication.instance()or W.QApplication(sys.argv[:1]);application.setStyle('Fusion');application.setStyleSheet(STYLE)
    window=WardrobeWindow();window.setAttribute(C.Qt.WA_DontShowOnScreen);window.winId();window.close();application.processEvents()


if __name__=='__main__':raise SystemExit(main())
