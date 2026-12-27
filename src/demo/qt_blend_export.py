"""Qt dialog for direct Blender scene export."""
from pathlib import Path
import re
from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
from ui.qt_theme import button,label,vertical,horizontal
from blend_export import find_blender,_executable,HD_RESOLUTION,DEFAULT_ANGLES

def export_dialog(client):
    weapon=client.state.get('preview_mode')=='weapon'
    client.emote_playback.pause()
    dialog=W.QDialog(client.window)
    dialog.setWindowTitle('导出 Blender · 模型与动作')
    dialog.setModal(True);dialog.setMinimumWidth(636)
    layout=vertical(dialog,18,9)
    title=label('保存当前武器' if weapon else '保存当前角色与装备','Title')
    layout.addWidget(title)
    desc=label('直接生成 .blend 文件，内嵌贴图，保留原生骨架、当前姿势和染色。','Muted')
    desc.setWordWrap(True);layout.addWidget(desc)
    form=W.QFormLayout();form.setVerticalSpacing(7);form.setHorizontalSpacing(20)
    form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
    layout.addLayout(form)
    director=None
    if not weapon:
        from qt_r5_export import ExportOptions
        director=dialog.director=ExportOptions(client,dialog,form)
    quality=label(f'高清  ·  全部材质 {HD_RESOLUTION} × {HD_RESOLUTION} px')
    quality.setObjectName('blendResolution')
    quality.setToolTip('每个材质、每个光照方向都使用完整高清图幅。实际细节取决于原始纹理。')
    mode=W.QComboBox();mode.setObjectName('blendLighting')
    for text,n in [('幻化柜光照  +  PBR   ·   八方向',8),('幻化柜光照  +  PBR   ·   四方向',4),('仅 PBR   ·   自行打光',0)]:
        mode.addItem(text,n)
    mode.setCurrentIndex(mode.findData(DEFAULT_ANGLES))
    form.addRow('材质模式',mode);form.addRow('贴图尺寸',quality)
    expressions=W.QCheckBox('保留可用的眨眼、眉毛和口型控制')
    expressions.setChecked(not weapon)
    if not weapon:form.addRow('表情',expressions)
    pick=horizontal(None,0,7)
    exe=W.QLineEdit();exe.setObjectName('blendProgram')
    exe.setPlaceholderText('选择 Blender 4.2 或更高版本的 blender.exe')
    exe.setText(getattr(client,'blend_program',None) or find_blender())
    exe.textChanged.connect(lambda text:exe.setToolTip(text));exe.setToolTip(exe.text())
    exe.setCursorPosition(0)
    def choose():
        path,_=W.QFileDialog.getOpenFileName(dialog,'选择 Blender 主程序',str(Path(exe.text()).parent),'Blender (blender.exe)')
        if path:exe.setText(path);exe.setCursorPosition(0)
    pick.addWidget(exe,1);pick.addWidget(button('浏览',choose))
    form.addRow('Blender 程序',pick)
    note=W.QFrame();note.setObjectName('BlendNote')
    note.setStyleSheet('QFrame#BlendNote {background:#19252c; border:1px solid #294149; border-radius:8px;}')
    tips=vertical(note,13,6)
    guide=label();guide.setWordWrap(True);guide.setMinimumWidth(434)
    foot=label('光照为当前外观的近似再现。粒子、动态反射和游戏物理不会完整保留。','Muted')
    foot.setWordWrap(True)
    tips.addWidget(guide);tips.addWidget(foot)
    layout.addWidget(note)
    err=label();err.setWordWrap(True);err.setStyleSheet('color:#f6aaa1')
    err.hide();layout.addWidget(err)
    def hint():
        n=mode.currentData()
        if n:
            text=('八方向最接近幻化柜预览，导出耗时和文件体积较大。' if n==8 else
                  '四方向保留相同贴图尺寸，斜角光照由相邻方向插值。')
            text+='\n骨架「自定义属性」里的「幻化柜光照」设为 1 查看预览效果，设为 0 自行打光。'
        else:
            text='使用高清表面材质和柔光棚，便于重新打光。此模式不包含多角度预览贴图。'
        guide.setText(text)
    mode.currentIndexChanged.connect(hint);hint()
    footer=horizontal();footer.addStretch()
    footer.addWidget(button('取消',dialog.reject))
    save=button('选择位置并导出',primary=True);save.setObjectName('blendSave');footer.addWidget(save)
    layout.addLayout(footer)
    def error(msg):
        err.setText(msg);err.show()
    def start():
        if client.job is not None or client.dirty or client.effect_deferred is not None:
            error('预览正在更新，请完成后再试。');return
        try:
            program=str(_executable(exe.text().strip().strip('"')))
            extra=director.values() if director else {}
        except (ValueError,OSError) as ex:error(str(ex));return
        name=client.preset_name.get() or '角色'
        name=re.sub(r'[<>:"/\\|?*\x00-\x1f]','_',name).rstrip('. ') or '角色'
        if weapon:name+='_武器'
        directory=getattr(client,'blend_last_dir',None) or C.QStandardPaths.writableLocation(C.QStandardPaths.DocumentsLocation)
        picker=W.QFileDialog(dialog,'保存 Blender 模型',directory,'Blender 场景 (*.blend)')
        picker.setAcceptMode(W.QFileDialog.AcceptSave);picker.setDefaultSuffix('blend')
        picker.selectFile(name+'.blend')
        if picker.exec()!=W.QDialog.Accepted:return
        destination=Path(picker.selectedFiles()[0])
        if destination.suffix.lower()!='.blend':
            error('请选择 .blend 文件名。');return
        settings=dict(blender=program,resolution=HD_RESOLUTION,angles=mode.currentData(),
                      expressions=expressions.isChecked(),overwrite=destination.exists(),**extra)
        def done(result):
            saved=result.get('saved')or [result['path']]
            client.message.set(f'已导出 {len(saved)} 个 Blender 文件 · '+result['path'])
            message=W.QMessageBox(client.window);message.setWindowTitle('Blender 导出完成')
            message.setIcon(W.QMessageBox.Information)
            message.setTextFormat(C.Qt.PlainText);message.setText('已保存到\n'+(result['path']if len(saved)==1 else str(Path(result['path']).parent)))
            message.setInformativeText(f'{result["meshes"]} 个网格 · {result["bones"]} 根骨骼 · {result["images"]} 张内嵌贴图\n'
                                       +f'{result["expressions"]} 个表情 · {result["bytes"]/1048576:.1f} MB\n'
                                       +f'{len(saved)} 份工程 · {len(extra.get("takes",[]))} 段动作'+(' · 带 IK 控制器' if result.get('ik') else ''))
            lines=['在「材质预览」或「渲染」模式查看。','选择骨架，在物体的自定义属性中调节显示和表情。']
            if result.get('mechanical_visor'):lines.append('「面甲开度」设为 1 是调整后的角度，设为 0 恢复默认角度。')
            if result.get('ik'):lines.append('按 G 拖动手环、脚框或肘膝菱形。骨架的自定义属性中可分别切换四肢 IK。')
            if result.get('actions'):lines.append('原动作位于非线性动画编辑器，修正说明见 Blender 文本「先读我」。')
            lines+=result['warnings']+saved
            message.setDetailedText('\n'.join(lines))
            show=message.addButton('打开文件夹',W.QMessageBox.ActionRole)
            opened=message.addButton('用 Blender 打开',W.QMessageBox.ActionRole)
            message.addButton('完成',W.QMessageBox.AcceptRole)
            show.clicked.connect(lambda:G.QDesktopServices.openUrl(C.QUrl.fromLocalFile(str(destination.parent))))
            opened.clicked.connect(lambda:C.QProcess.startDetached(program,[result['path']]))
            client.show_dialog(message)
        if client.submit(client.engine.export_blend,done,str(destination),settings):
            if director and client.library:client.library.set_setting('r5_ik','1' if extra['ik'] else '0')
            client.blend_last_dir=str(destination.parent);client.blend_program=program
            client.loading_kind='正在导出 Blender 模型…';client.sync_loading();dialog.accept()
    save.clicked.connect(start)
    return dialog
