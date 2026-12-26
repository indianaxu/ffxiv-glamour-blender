using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;

namespace GlamourSetup {
    // No registry, in-place replacement, execution of downloaded files or game-directory access.
    public static class Install {
        static Stream Resource(string name) {
            var stream = typeof(Install).Assembly.GetManifestResourceStream(name);
            if (stream == null) throw new InvalidDataException("安装包缺少 " + name);
            return stream;
        }
        static string Hash(Stream input) {
            using (var sha = SHA256.Create())
                return BitConverter.ToString(sha.ComputeHash(input)).Replace("-", "").ToLowerInvariant();
        }
        static Dictionary<string,string> Inventory() {
            var result = new Dictionary<string,string>(StringComparer.OrdinalIgnoreCase);
            using (var reader = new StreamReader(Resource("files"), Encoding.UTF8)) {
                string line;
                while ((line = reader.ReadLine()) != null) {
                    if (line.Length < 67 || line.Substring(64,2) != "  ") throw new InvalidDataException("校验单损坏。");
                    var path = line.Substring(66);
                    foreach (string part in path.Split('/')) {
                        if (part.Length == 0 || part == "." || part == ".." || part.EndsWith(".") ||
                            part.EndsWith(" ") || part.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0)
                            throw new InvalidDataException("无效的安装路径。");
                    }
                    result.Add(path, line.Substring(0,64));
                }
            }
            if (result.Count != Stamp.Count) throw new InvalidDataException("校验单不完整。");
            return result;
        }
        static void Download(Stream file, Action<int,string> progress, CancellationToken cancel) {
            var url = new Uri(Stamp.Upstream);
            ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
            for (int redirects = 0; redirects <= 6; ++redirects) {
                if (url.Scheme != Uri.UriSchemeHttps || !(url.Host == "gitee.com" ||
                        url.Host.EndsWith(".gitee.com", StringComparison.OrdinalIgnoreCase)))
                    throw new InvalidDataException("官方下载地址发生变化，请使用本地原版 ZIP。");
                cancel.ThrowIfCancellationRequested();
                var request = (HttpWebRequest)WebRequest.Create(url);
                request.UserAgent = "ffxiv-glamour-blender/" + Stamp.Revision;
                request.Timeout = 30000;
                request.ReadWriteTimeout = 45000;
                request.AllowAutoRedirect = false;
                using (cancel.Register(request.Abort))
                using (var res = (HttpWebResponse)request.GetResponse()) {
                    int status = (int)res.StatusCode;
                    if ((status == 301 || status == 302 || status == 303 || status == 307 || status == 308)
                            && res.Headers["Location"] != null) {
                        url = new Uri(url, res.Headers["Location"]);
                        continue;
                    }
                    if (status != 200 || (res.ContentLength >= 0 && res.ContentLength != Stamp.Size))
                        throw new InvalidDataException("下载内容与原版不符。请改用官方原版 ZIP。");
                    using (var src = res.GetResponseStream()) {
                        var bytes = new byte[131072];
                        long total = 0; int n, last = -1;
                        while ((n = src.Read(bytes,0,bytes.Length)) > 0) {
                            cancel.ThrowIfCancellationRequested();
                            total += n;
                            if (total > Stamp.Size) throw new InvalidDataException("原版压缩包大小不符。");
                            file.Write(bytes,0,n);
                            int now = (int)(total*52/Stamp.Size);
                            if (now != last) {
                                last = now;
                                progress(now,String.Format("从 Gitee 下载原版    {0:0.0} / {1:0.0} MB", total/1e6, Stamp.Size/1e6));
                            }
                        }
                    }
                    return;
                }
            }
            throw new InvalidDataException("下载重定向次数过多。请改用本地原版 ZIP。");
        }
        static string SafePath(string folder, string relative) {
            string p = Path.GetFullPath(Path.Combine(folder,relative.Replace('/','\\')));
            if (!p.StartsWith(folder + "\\", StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("文件路径超出安装目录。");
            return p;
        }
        static void ReadEntries(Dictionary<string,ZipArchiveEntry> items, ZipArchive zip, string prefix,
                                Dictionary<string,string> allowed, bool replace) {
            var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (var entry in zip.Entries) {
                if (!entry.FullName.StartsWith(prefix,StringComparison.Ordinal)) {
                    if (replace) continue; // Notes distributed next to the patch are not installed.
                    throw new InvalidDataException("原版压缩包目录不正确。");
                }
                string path = entry.FullName.Substring(prefix.Length);
                if (!names.Add(path) || !allowed.ContainsKey(path))
                    throw new InvalidDataException("安装包包含未知或重复文件。");
                items[path] = entry;
            }
        }
        static void Extract(Stream original, string work, Dictionary<string,string> files,
                            Action<int,string> progress, CancellationToken cancel) {
            using (var patch = Resource("overlay")) {
                if (Hash(patch) != Stamp.Overlay) throw new InvalidDataException("增强版内容损坏，请重新下载。");
                patch.Position = 0;
                using (var baseZip = new ZipArchive(original,ZipArchiveMode.Read,true,Encoding.UTF8))
                using (var patchZip = new ZipArchive(patch,ZipArchiveMode.Read,true,Encoding.UTF8)) {
                    var all = new Dictionary<string,ZipArchiveEntry>(StringComparer.OrdinalIgnoreCase);
                    ReadEntries(all,baseZip,Stamp.Prefix + "/",files,false);
                    ReadEntries(all,patchZip,"更新文件/",files,true);
                    if (all.Count != files.Count) throw new InvalidDataException("安装文件不全。");
                    int index = 0;
                    foreach (var item in files) {
                        cancel.ThrowIfCancellationRequested();
                        string target = SafePath(work,item.Key);
                        Directory.CreateDirectory(Path.GetDirectoryName(target));
                        using (var source = all[item.Key].Open())
                        using (var dest = new FileStream(target, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                            source.CopyTo(dest);
                        using (var check = File.OpenRead(target))
                            if (Hash(check) != item.Value) throw new InvalidDataException("文件校验未通过。\n" + item.Key);
                        if (++index % 12 == 0)
                            progress(55 + index*44/files.Count, "正在安装并校验文件    " + index + " / " + files.Count);
                    }
                }
            }
        }
        public static string Run(string parent, string localZip, Action<int,string> progress, CancellationToken cancel) {
            if (String.IsNullOrWhiteSpace(parent) || !Directory.Exists(parent))
                throw new DirectoryNotFoundException("请选择已有、可写的安装位置。");
            string location = new DirectoryInfo(parent).FullName;
            string target = Path.Combine(location,Stamp.Name);
            if (Directory.Exists(target) || File.Exists(target))
                throw new IOException("目标已存在。请换一个位置，或用更新包升级。原文件将保持不变。");
            var files = Inventory();
            string scratch = Path.Combine(location,".glamour-" + Guid.NewGuid().ToString("N").Substring(0,16));
            foreach (string file in files.Keys)
                if (SafePath(scratch,file).Length > 245 || SafePath(target,file).Length > 245)
                    throw new PathTooLongException("安装路径太长，请选更短的上级目录。");
            if (Directory.Exists(scratch) || File.Exists(scratch)) throw new IOException("临时目录冲突。请重试。");
            cancel.ThrowIfCancellationRequested();
            Directory.CreateDirectory(scratch);
            string download = Path.Combine(scratch,"base.download");
            bool committed = false;
            try {
                if (String.IsNullOrEmpty(localZip)) {
                    progress(0,"连接原项目的 Gitee 发行页…");
                    using (var f = new FileStream(download,FileMode.CreateNew,FileAccess.Write,FileShare.None))
                        Download(f,progress,cancel);
                    localZip = download;
                }
                cancel.ThrowIfCancellationRequested();
                progress(53,"核对原版 ZIP 的 SHA-256…");
                using (var file = new FileStream(localZip,FileMode.Open,FileAccess.Read,FileShare.Read)) {
                    if (file.Length != Stamp.Size || Hash(file) != Stamp.Base)
                        throw new InvalidDataException("请选择官方 " + Stamp.Prefix + ".zip 原文件，压缩包请勿重新打包。");
                    file.Position = 0;
                    Extract(file,scratch,files,progress,cancel);
                }
                if (File.Exists(download)) File.Delete(download);
                cancel.ThrowIfCancellationRequested();
                Directory.Move(scratch,target);
                committed = true;
                return target;
            } finally {
                if (!committed && Directory.Exists(scratch)) {
                    try {
                        if ((File.GetAttributes(scratch) & FileAttributes.ReparsePoint) == 0)
                            Directory.Delete(scratch,true);
                    } catch (IOException) {} catch (UnauthorizedAccessException) {}
                }
            }
        }
    }
}
