# 幻化柜 · Blender 与 PMX 增强版

在 Windows 上为《最终幻想 XIV》国服角色试穿、播放动作，再把当前造型或一段动画导出到 Blender。游戏原版与本地 MOD 分开保存，同一件装备、同一个动作的多个替换版本也能分别选择。

**增强版作者　天河沙夜@伊修加德**　·　原作者　泠雨@沃仙曦染（Kilislan）

[下载 r5.12](https://github.com/indianaxu/ffxiv-glamour-blender/releases/tag/r5.12)　·　[动作与衣柜指南](docs/动作与衣柜使用指南.txt)　·　[Blender 导出](docs/Blender%20导出说明.txt)　·　[反馈问题](https://github.com/indianaxu/ffxiv-glamour-blender/issues/new/choose)

**r5.12 更新**　Blender 导出统一使用高清贴图，头发、眉睫、虹膜和手部也使用 2048 × 2048 图幅。默认的「幻化柜光照 + PBR · 八方向」最接近试穿预览。优化发丝和服装贴花采样，保留上一版的刘海缺口修复。请重新导出到新文件，已有的 `.blend` 保持原样。

## 选一个下载包

| 你的情况 | 下载 | 打开后怎么做 |
| --- | --- | --- |
| 第一次使用，或不确定旧版版本号 | [Setup 新安装](https://github.com/indianaxu/ffxiv-glamour-blender/releases/download/r5.12/Glamour-Blender-r5.12-Setup.zip) | 解压，双击「安装幻化柜.exe」，选一个可写目录。安装器会创建新文件夹。 |
| 已有同底版的增强版 r5 至 r5.11 | [Update 更新包](https://github.com/indianaxu/ffxiv-glamour-blender/releases/download/r5.12/Glamour-Blender-r5.12-Update.zip) | 退出并备份。将「更新文件」**里面的内容**合并到「幻化柜.exe」所在目录。 |
| 已有官方 v0.2.9-beta.4，或希望手动安装 | [Update 手动安装](https://github.com/indianaxu/ffxiv-glamour-blender/releases/download/r5.12/Glamour-Blender-r5.12-Update.zip) | 准备一份完整解压的原版副本，再按上面的更新方法合并。 |

**安装要求**　Windows 10 / 11 64 位、支持 Direct3D 11 的显卡及驱动，建议预留 400 MB 以上空间。请放在游戏目录以外。使用 Blender 导出时需另行安装 Blender。

**底版来源**　Setup 通过 HTTPS 从[原项目 Gitee](https://gitee.com/kilislan-wei/ffxiv_offline_glamour/releases#release-v0.2.9-beta.4)下载约 90 MB 的官方便携版。已有 `幻化柜-v0.2.9-beta.4-20261223-215605.zip` 时，直接选择本地 ZIP 即可离线安装。安装器会校验底版和最终文件。安装器未经数字签名，也可使用 Update 包手动安装。

<details>
<summary>查看安装器界面与文件校验方法</summary>

![安装器可选择联网下载或使用已有的官方原版 ZIP](docs/setup.png)

从 [SHA256SUMS.txt](https://github.com/indianaxu/ffxiv-glamour-blender/releases/download/r5.12/SHA256SUMS.txt) 查找对应的文件名。在下载目录打开 PowerShell，执行下面的命令，将输出与清单逐项比较。

```powershell
Get-FileHash -Algorithm SHA256 -Path .\Glamour-Blender-r5.12-*.zip
```

如果下载内容或校验值不符，请重新从发行页获取。GitHub 自动生成的 `Source code` 供开发者阅读，直接安装请用上表的 ZIP。

</details>

## 第一次打开

1. 双击新目录里的 **幻化柜.exe**。按提示选择自己的国服游戏目录或受支持的资源来源，无需启动游戏。
2. 在「角色管理」新建外观，或导入自己的 DAT。先试穿一件原版装备，确认预览正常。
3. 打开「MOD 衣柜」导入文件。已经用 Penumbra 管理 MOD 的用户可以直接拖入实际存放 MOD 的文件夹，省去重复复制。
4. 到「动作库」选择一个动作。需要在 Blender 里继续编辑时，点「导出 Blender」，先用「当前帧 · 定格」检查结果。

## 怎么搭配

| 想做的事 | 操作 |
| --- | --- |
| 保留原版和多套替换服装 | 原版装备仍在原列表。「MOD 衣柜」支持单件、整套试穿和还原。 |
| 换体型或皮肤 | 在「体型选择」应用主体，再到「体型扩展」叠加材质或比例。相同路径由最后叠加的扩展优先提供。 |
| 同时保留游戏动作和替换动作 | 在「身体动作」选原版，在「动作库 → 本地导入」选自己的作品。支持已适配的 PAP、VMD、POSE 及动作包。 |
| 播放配套镜头 | 在「动作设置」选择 XCP 或 VMD 镜头、表情和音频。口型依赖配套轨道和适用的脸型。 |
| 导出到 Blender 或 PMX | 可导出当前造型。Blender 另可选择动作片段、手脚 IK、表情和镜头等选项。 |

**复制导入和关联的区别**　「导入文件」会在本地保存副本。「关联 Pen 文件夹」只建立索引，原文件要保留。更新 MOD 后点「刷新关联」，目录搬家后用「管理 → 重新定位」。关联不会同步游戏里的合集优先级。

**兼容性**　支持部分 PMP、TTMP、TTMP2 的文件映射和选项。能导入的包也可能需要匹配的模型、材质或前置包。游戏里的物理效果、联动道具和事件不保证复现。出现问题先点「查看原因」，再看[常见问题](docs/FAQ.md)。

## 更新与备份

- 在「关于」核对 **r5.12**。本版基于官方 **v0.2.9-beta.4**，由增强版作者独立维护。未来更新请看[本仓库发行页](https://github.com/indianaxu/ffxiv-glamour-blender/releases)。
- 备份整个程序目录最省事。需要迁移时，保留「用户数据」、自备的 `resources` 以及各个 Pen 源目录。Setup 不自动迁移旧资料。
- [版本说明](CHANGELOG.md) · [开发与构建](docs/BUILD.md) · [安装说明](packaging/安装说明.txt) · [手动更新说明](packaging/更新说明.txt)

## 源码和署名

这里收录增强版新增或改动的 Python 源码、安装器源码、打包工具及说明。未改动的组件使用原作者的发行版。感谢 [Kilislan / 幻化柜](https://gitee.com/kilislan-wei/ffxiv_offline_glamour) 的基础工作。

保留原项目的 [MIT 许可](LICENSE) 和[第三方署名](NOTICE.md)。本仓库和下载包不附带游戏档案、个人角色、第三方 MOD 或音乐。请只使用、分享自己有权使用和分享的内容。
