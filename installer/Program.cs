using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Reflection;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

[assembly: AssemblyTitle("幻化柜 · Blender 与 PMX 增强版安装工具")]
[assembly: AssemblyCompany("天河沙夜@伊修加德")]
[assembly: AssemblyDescription("独立维护的幻化柜增强版，安装到新目录")]
[assembly: AssemblyVersion("5.10.0.0")]

namespace GlamourSetup {
    public sealed class Window : Form {
        readonly RadioButton online = new RadioButton(), offline = new RadioButton();
        readonly TextBox archive = new TextBox(), parent = new TextBox();
        readonly Button pick = new Button(), browse = new Button(), go = new Button(), close = new Button();
        readonly ProgressBar bar = new ProgressBar();
        readonly Label status = new Label(), dest = new Label();
        readonly Color blue = Color.FromArgb(9,98,88);
        CancellationTokenSource job;
        string installed;
        void Add(Control control,string text,int x,int y,int width,int height) {
            control.SetBounds(x,y,width,height);
            control.Text = text;
            control.TabIndex = Controls.Count;
            Controls.Add(control);
        }
        void Heading(string text,int y) {
            Label title = new Label();
            Add(title,text,24,y,530,25);
            title.Font = new Font(Font,FontStyle.Bold);
        }
        public Window() {
            Text = "幻化柜增强版   " + Stamp.Revision;
            StartPosition = FormStartPosition.CenterScreen;
            AutoScaleDimensions = new SizeF(96,96);
            AutoScaleMode = AutoScaleMode.Dpi;
            Font = new Font("Microsoft YaHei UI",9.3F);
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            BackColor = Color.White;
            ForeColor = Color.FromArgb(29,43,58);
            ClientSize = new Size(560,462);
            var title = new Label();
            Add(title,"安装幻化柜增强版    " + Stamp.Revision,22,17,518,34);
            title.Font = new Font(Font.FontFamily,16,FontStyle.Bold);
            title.ForeColor = blue;
            Add(new Label(),"Blender 与 PMX 导出   /   本地动作与衣柜   /   天河沙夜@伊修加德",24,55,520,26);
            Heading("1    选择原版来源",92);
            Add(online,"从原作者的 Gitee 下载 v0.2.9-beta.4（约 90 MB）",26,118,510,25);
            Add(offline,"使用已下载的官方原版 ZIP",26,147,510,25);
            Add(archive,"",45,178,401,28);
            archive.ReadOnly = true;
            Add(pick,"选文件…",454,175,82,30);
            Heading("2    选择安装位置",220);
            Add(parent,Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory),25,248,421,28);
            Add(browse,"选目录…",454,245,82,30);
            Add(dest,"将在此处新建「" + Stamp.Name + "」文件夹。",25,280,512,26);
            Add(bar,"",25,314,511,9);
            Add(status,"不会覆盖旧版或迁移个人数据。更新已有增强版时请使用 Update 包。",25,335,512,50);
            status.AutoEllipsis = true;
            Add(close,"关闭",308,397,96,37);
            Add(go,"安装到新目录",416,397,120,37);
            go.FlatStyle = FlatStyle.Flat;
            go.BackColor = blue;
            go.ForeColor = Color.White;
            go.FlatAppearance.BorderSize = 0;
            AcceptButton = go;
            offline.CheckedChanged += (s,e) => Toggle(false);
            online.Checked = true;
            Toggle(false);
            pick.Click += (s,e) => {
                using (var d = new OpenFileDialog { Filter="官方 ZIP|*.zip",Title="选择 " + Stamp.Prefix + ".zip" }) {
                    if (d.ShowDialog(this) == DialogResult.OK) archive.Text=d.FileName;
                }
            };
            browse.Click += (s,e) => {
                using (var d = new FolderBrowserDialog { Description="选择上级目录。程序会新建独立的增强版文件夹。",SelectedPath=parent.Text }) {
                    if (d.ShowDialog(this) == DialogResult.OK) parent.Text=d.SelectedPath;
                }
            };
            close.Click += (s,e) => Close();
            FormClosing += (s,e) => {
                if (job != null) { e.Cancel = true; job.Cancel(); status.Text="正在取消…"; }
            };
            go.Click += Start;
        }
        void Toggle(bool busy) {
            bool change = !busy && installed == null;
            parent.Enabled = browse.Enabled = online.Enabled = offline.Enabled = change;
            pick.Enabled = archive.Enabled = change && offline.Checked;
            go.Enabled = !busy;
            close.Text = busy ? "取消" : "关闭";
        }
        async void Start(object sender,EventArgs args) {
            if (job != null) return;
            if (installed != null) {
                try { Process.Start(new ProcessStartInfo(installed) { UseShellExecute=true }); }
                catch (Exception) { MessageBox.Show(this,installed,"安装目录"); }
                return;
            }
            string path = parent.Text.Trim(), source = offline.Checked ? archive.Text : "";
            if (offline.Checked && !File.Exists(source)) { status.Text="请先选择已下载的官方原版 ZIP。";return; }
            job = new CancellationTokenSource();
            var token = job.Token;
            Toggle(true);
            bar.Value=0;
            try {
                Action<int,string> update = (n,t) => Invoke((Action)(() => { bar.Value = n; status.Text = t; }));
                installed = await Task.Run(() => Install.Run(path,source,update,token));
                bar.Value=100;
                status.ForeColor = blue;
                status.Text="安装成功。打开文件夹后，双击「幻化柜.exe」并选择自己的游戏资源。";
                go.Text="打开文件夹";
            } catch (Exception err) {
                bar.Value=0;
                if (job.IsCancellationRequested || err is OperationCanceledException)
                    status.Text="已取消安装。";
                else {
                    string msg = err is WebException ? "下载未完成，请检查网络，或选用已下载的官方原版 ZIP。" : err.Message;
                    status.Text=msg;
                    MessageBox.Show(this,msg,"未完成安装",MessageBoxButtons.OK,MessageBoxIcon.Information);
                }
            } finally {
                job.Dispose(); job=null; Toggle(false);
            }
        }
        [STAThread]
        static void Main() {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new Window());
        }
    }
}
