# 开发与构建

此仓库是针对指定 Windows 发行版的源码补丁。修改后的文件以完整文件保存，便于检索、比较和本地改动。GitHub 下载的源码包不能直接启动幻化柜。

## 目录

| 位置 | 内容 |
| --- | --- |
| [src/demo](../src/demo) | 界面、动作、衣柜、体型扩展和导出，安装时对应「程序/demo」 |
| [src/tools](../src/tools) | 修改过的读取器和资源解析代码 |
| [src/docs/client-version.json](../src/docs/client-version.json) | 增强版的版本、作者和手动更新策略 |
| [packaging/overlay.json](../packaging/overlay.json) | 要覆盖或新增的文件路径白名单 |
| [packaging/upstream.json](../packaging/upstream.json) | 原版来源、归档摘要、沿用文件的摘要和构建元数据 |
| [installer](../installer) | Windows 安装器源码 |
| [tools/build.py](../tools/build.py) | 生成模块及程序清单、打包、安装目录校验 |

## 构建

使用 Python 3.10 或更新版本。用于 r5.12 的验证环境是 Windows x64 和 Python 3.14。打包脚本仅使用 Python 标准库。源码有特定的换行格式，请保留仓库内的 `.gitattributes`。

在仓库根目录运行以下命令可测试高清导出选项、发片匹配、预览缓存隔离和资源分类，并生成手动更新包。安装 NumPy 后还会运行像素中心对齐、镜像接缝、贴花与大纹理回退测试。无需游戏、MOD 或网络连接。

```powershell
python -B -m unittest discover -s checks -v
python -B tools/build.py --update-only
```

构建 Windows 安装包还需要 .NET Framework 4.8 及其 64 位 C# 编译器 `%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319\csc.exe`。在 Windows 上运行以下命令同时生成两份 ZIP 和对应校验值。

```powershell
python -B tools/build.py
```

输出目录为 `dist`。请以本次生成的 `SHA256SUMS.txt` 为准。不同编译器版本、生成时间或压缩库可能改变 ZIP 摘要。安装器内嵌本次生成的更新包，构建时不需要下载底版。仅运行 `--update-only` 时，校验单只列出更新包。

## 验证安装

1. 使用一份完整的原版 v0.2.9-beta.4 副本。确认 ZIP 文件名为 `幻化柜-v0.2.9-beta.4-20261223-215605.zip`，原件的 SHA-256 为 `ffca316d438d6d44008e78e08948f83b1f03350099b825f3f0cf6b2746356339`。
2. 将 Update 包中「更新文件」的内容合并到该副本中，或者使用本地构建的 Setup 来安装。不要用日常使用的目录测试。
3. 在仓库根目录执行以下示例，将路径换成实际目录。

```powershell
$client = 'D:\FF14Tools\幻化柜-Blender-r5.12'
python -B tools/build.py --verify-dir $client
& (Join-Path $client '幻化柜.exe') --startup-check
```

校验命令只读取清单内的文件，不清理用户资料。启动检查成功时，「缓存/logs/launcher.log」会新增 `STARTUP_CHECK_OK`。这一步检查客户端启动链，具体模型和材质需要另行验证。

## 新增文件

修改已有源码后重新打包，程序与模块摘要会一起更新。添加新的模块时，须将安装路径写入 `packaging/overlay.json`。如将原来未修改的文件改为覆盖文件，还要从 `packaging/upstream.json` 的模板文件表中移出旧摘要，并从底版字节数中扣除该文件长度。请勿把本机运行目录、用户配置、预设、MOD、游戏资源或带有个人路径的日志纳入源码。

## 安装器的行为

安装器只在选择联网时从原版发行页下载，或读取手动指定的原版 ZIP。核对归档大小和校验值后，按清单在新建的临时目录组装文件，逐一校验通过才更名为最终目录。安装器不启动游戏，不代替用户启动下载的程序，不修改注册表，也不会更新已有目录。
