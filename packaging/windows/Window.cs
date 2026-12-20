using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace BioGPT {
    internal sealed class DownloadOptions : Form {
        public DownloadOptions() {
            SuspendLayout();
            AutoScaleDimensions=new SizeF(96,96);
            AutoScaleMode=AutoScaleMode.Dpi;
            Font=new Font(Texts.Chinese?"Microsoft YaHei UI":"Segoe UI",10f);
            StartPosition=FormStartPosition.CenterParent;
            FormBorderStyle=FormBorderStyle.FixedDialog;
            MaximizeBox=false; MinimizeBox=false;
            ClientSize=new Size(465,220);
            Text=Texts.T("可选下载代理","Optional download proxy");
            BackColor=Color.White;
            var help=new Label{
                Text=Texts.T("仅用于本次 Docker 构建，不保存。留空使用默认网络。请输入容器能访问的地址。回环地址会换成 Windows 主机网关，请确认允许 WSL 访问。",
                             "Only for this Docker build. Leave blank for default networking. Loopback is translated to the Windows host gateway. Your proxy must accept connections from Docker."),
                Left=20,Top=18,Width=424,Height=83
            };
            var input=new TextBox{Left=21,Top=106,Width=422,Text=Engine.BuildProxy??"",MaxLength=320};
            var hint=new Label{Text="http://127.0.0.1:7890",Left=19,Top=138,Width=375,Height=24,ForeColor=Color.DimGray};
            var cancel=new Button{Text=Texts.T("取消","Cancel"),Left=241,Top=170,Width=96,Height=32,DialogResult=DialogResult.Cancel};
            var ok=new Button{Text=Texts.T("确定","OK"),Left=347,Top=170,Width=96,Height=32};
            ok.Click+=(s,e)=>{
                try {
                    Engine.BuildProxy=Engine.InstallProxy(input.Text);
                    DialogResult=DialogResult.OK;
                } catch(ArgumentException ex) {
                    MessageBox.Show(this,ex.Message,"BioGPT",MessageBoxButtons.OK,MessageBoxIcon.Warning);
                }
            };
            AcceptButton=ok; CancelButton=cancel;
            Controls.AddRange(new Control[]{help,input,hint,cancel,ok});
            ResumeLayout(false);
        }
    }
    internal sealed class MainWindow : Form {
        static string T(string zh,string en) { return Texts.T(zh,en); }
        readonly Color navy=Color.FromArgb(18,38,68), blue=Color.FromArgb(29,93,208), grey=Color.FromArgb(76,95,122);
        readonly Label title, status;
        readonly Button action;
        readonly LinkLabel network;
        readonly ProgressBar progress;
        Installation installed;
        bool busy;
        readonly Timer tick=new Timer { Interval=1000 };
        readonly Stopwatch elapsed=new Stopwatch();
        string lastStep="";
#if SETUP
        class Choice {
            public string Name,Key;
            public Installation Existing;
            public bool Sleeping=false;
            public override string ToString(){return Name;}
        }
        readonly ComboBox options;
        readonly Button browse;
        readonly TextBox location;
        readonly Label detail;
        readonly LinkLabel license;
        readonly List<Choice> choices=new List<Choice>();
#else
        readonly bool auto=true;
#endif
        TControl Place<TControl>(TControl control,int left,int top,int width,int height) where TControl:Control {
            control.SetBounds(left,top,width,height);
            Controls.Add(control);
            return control;
        }
        Label Caption(string text,int left,int top,int w,int h,float size,FontStyle weight,Color c) {
            return Place(new Label{Text=text,Font=new Font(Font.FontFamily,size,weight),ForeColor=c,TextAlign=ContentAlignment.MiddleLeft},left,top,w,h);
        }
        public MainWindow() {
            SuspendLayout();
            AutoScaleDimensions=new SizeF(96,96);
            AutoScaleMode=AutoScaleMode.Dpi;
            Font=new Font(Texts.Chinese?"Microsoft YaHei UI":"Segoe UI",10f);
            StartPosition=FormStartPosition.CenterScreen;
            Icon=Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            FormBorderStyle=FormBorderStyle.FixedSingle; MaximizeBox=false;
            BackColor=Color.White; ForeColor=navy;
            Text="BioGPT";
            Place(new PictureBox{Image=Icon.ToBitmap(),SizeMode=PictureBoxSizeMode.Zoom},28,26,42,42);
            title=Caption("BioGPT",82,20,444,49,19,FontStyle.Bold,navy);
#if SETUP
            Text=T("安装 BioGPT","BioGPT Setup");
            title.Text=T("安装 BioGPT","Install BioGPT");
            ClientSize=new Size(570,404);
            Caption(T("运行环境","Run with"),30,89,480,22,10,FontStyle.Bold,navy);
            options=Place(new ComboBox{DropDownStyle=ComboBoxStyle.DropDownList,Enabled=false},32,117,506,31);
            detail=Caption("",30,147,510,43,9,FontStyle.Regular,grey);
            Caption(T("安装位置","Installation folder"),30,199,490,22,10,FontStyle.Bold,navy);
            location=Place(new TextBox(),32,227,407,29);
            browse=Place(new Button{Text=T("浏览…","Browse…"),FlatStyle=FlatStyle.System},447,225,91,31);
            browse.Click+=(s,e)=>{
                using(var picker=new FolderBrowserDialog{Description=T("选择安装位置（会新建 BioGPT Desktop 子目录）","Choose a parent folder for BioGPT Desktop")}) {
                    if(picker.ShowDialog(this)==DialogResult.OK) location.Text=Path.Combine(picker.SelectedPath,"BioGPT Desktop");
                }
            };
            license=Place(new LinkLabel{Text=T("非商业研究许可","Research license"),LinkColor=blue,LinkBehavior=LinkBehavior.HoverUnderline,TextAlign=ContentAlignment.MiddleLeft},30,342,244,38);
            license.LinkClicked+=(s,e)=>{
                using(var doc=new Form{StartPosition=FormStartPosition.CenterParent,Text="BioGPT · License",ClientSize=new Size(620,510),Icon=Icon}) {
                    doc.Controls.Add(new TextBox{ReadOnly=true,Text=Package.License.Replace("\r\n","\n").Replace("\n",Environment.NewLine),Dock=DockStyle.Fill,Multiline=true,ScrollBars=ScrollBars.Vertical,BackColor=Color.White});
                    doc.ShowDialog(this);
                }
            };
            options.SelectedIndexChanged+=(s,e)=>Changed();
#else
            ClientSize=new Size(492,215);
            title.Text=T("启动 BioGPT","Starting BioGPT");
#endif
            int w=ClientSize.Width,h=ClientSize.Height;
            network=Place(new LinkLabel{Text=T("下载代理","Proxy"),LinkColor=blue,LinkBehavior=LinkBehavior.HoverUnderline,
                TextAlign=ContentAlignment.MiddleLeft,Visible=false},w-306,h-64,99,38);
            network.LinkClicked+=(s,e)=>EditNetwork();
            status=Caption("",30,h-145,w-60,56,9.3f,FontStyle.Regular,grey);
            progress=Place(new ProgressBar{Style=ProgressBarStyle.Marquee,MarqueeAnimationSpeed=24},32,h-82,w-64,5);
            action=Place(new Button{Text=T("准备中…","Preparing…"),FlatStyle=FlatStyle.Flat,Enabled=false,BackColor=blue,ForeColor=Color.White,
                Font=new Font(Font,FontStyle.Bold)},w-201,h-63,169,39);
            action.FlatAppearance.BorderSize=0;
            action.Click+=async(s,e)=>await Execute();
            FormClosing+=(s,e)=>{ if(busy && e.CloseReason==CloseReason.UserClosing) {
                e.Cancel=true;
                WindowState=FormWindowState.Minimized;
            }};
            tick.Tick+=(s,e)=>{
                var span=elapsed.Elapsed;
                action.Text=T("处理中","Working")+" · "+((int)span.TotalMinutes).ToString("00")+":"+span.Seconds.ToString("00");
            };
            FormClosed+=(s,e)=>tick.Dispose();
            AcceptButton=action;
            ResumeLayout(false);
            Shown+=async(s,e)=>{
#if SETUP
                await Detect();
#else
                if(auto) await Execute();
#endif
            };
        }
        void EditNetwork() {
            using(var dialog=new DownloadOptions()) {
                if(dialog.ShowDialog(this)==DialogResult.OK)
                    network.Text=String.IsNullOrEmpty(Engine.BuildProxy)?T("下载代理","Proxy"):T("代理已设置","Proxy set");
            }
        }
        void Report(string message) {
            if(InvokeRequired) { BeginInvoke(new Action<string>(Report),message); return; }
            lastStep=message;
            status.Text=message;
        }
        void Working(bool value) {
            busy=value;
            network.Enabled=!value;
            progress.Visible=value;
            if(value) { elapsed.Restart(); tick.Start(); }
            else { tick.Stop(); elapsed.Stop(); }
            status.ForeColor=grey;
            action.Enabled=!value;
#if SETUP
            options.Enabled=browse.Enabled=location.Enabled=!value && installed==null;
            if(!value && installed==null) Changed();
#endif
        }
        void Failure(Exception ex) {
            Working(false);
            status.ForeColor=Color.Firebrick;
            network.Visible=installed!=null && !installed.Linked && !File.Exists(Path.Combine(installed.Home,"BioGPT.ready"));
            status.Text=lastStep+Environment.NewLine+ex.Message;
            action.Text=T("重试","Retry");
            MessageBox.Show(this,status.Text,"BioGPT",MessageBoxButtons.OK,MessageBoxIcon.Warning);
        }
#if SETUP
        static string DefaultFolder() {
            string local=Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            try {
                if(Directory.Exists(@"D:\") && new DriveInfo("D").DriveType==DriveType.Fixed &&
                    new DriveInfo("D").AvailableFreeSpace>15L*1024*1024*1024)
                    return @"D:\BioGPT Desktop";
            } catch(IOException) {}
            return Path.Combine(local,"BioGPT Desktop");
        }
        static List<Choice> Discover() {
            var result=new List<Choice>();
            var names=Engine.Distros(true).ToList();
            if(File.Exists(Shell.DockerExe)) names.Add(Engine.Desktop);
            foreach(string name in names) {
                try {
                    if(new Engine(name,Environment.SystemDirectory).Online()) {
                        foreach(var item in Installation.Find(name))
                            result.Add(new Choice{Name=T("使用现有安装 · ","Use existing · ")+item.Root,Key=name,Existing=item});
                        if(result.All(x=>x.Key!=name))
                            result.Add(new Choice{Name=name==Engine.Desktop?"Docker Desktop":"Docker · "+name,Key=name});
                    } else if(name==Engine.Desktop) result.Add(new Choice{Name="Docker Desktop",Key=name});
                } catch(IOException) {}
            }
            // Do not launch someone's other WSL distributions while scanning.
            // Offer them explicitly; only the selected one is probed on confirmation.
            var sleeping=Engine.Distros(false).Except(names,StringComparer.OrdinalIgnoreCase);
            result.Add(new Choice{Name=T("新建独立环境 · WSL2 + Docker","Set up a private environment · WSL2 + Docker"),Key=Engine.Private});
            foreach(string name in sleeping)
                result.Add(new Choice{Name=T("检查已有环境 · ","Check existing · ")+name,Key=name,Sleeping=true});
            return result.OrderBy(x=>x.Existing==null?1:0).ToList();
        }
        async Task Detect() {
            Working(true);
            Report(T("正在检查本机已有的 BioGPT 和 Docker…","Looking for BioGPT and Docker on this computer…"));
            try {
                choices.Clear();
                choices.AddRange(await Task.Run(()=>Discover()));
                options.Items.Clear();
                options.Items.AddRange(choices.ToArray());
                location.Text=DefaultFolder();
                options.SelectedIndex=0;
                Working(false);
            } catch(Exception ex) { Failure(ex); }
        }
        void Changed() {
            var choice=options.SelectedItem as Choice;
            if(choice==null) return;
            bool link=choice.Existing!=null;
            bool create=choice.Key==Engine.Private;
            network.Visible=!link && !choice.Sleeping;
            detail.Text=link?T("仅添加启动器和快捷方式。原程序、数据库及项目保持原位。","Add a shortcut and launcher. Your current app and projects stay in place."):
                create?T("需要联网、虚拟化和至少 15 GB 可用空间。首次可能要重启电脑。","Needs internet, virtualization and 15 GB free. Windows may require a restart."):
                choice.Sleeping?T("此 WSL 环境尚未启动。仅检查已安装的 Docker，不在其中安装系统组件。","Checks the existing Docker in this stopped WSL environment. No system packages are installed."):
                choice.Key==Engine.Desktop?T("使用 Linux 容器。此模式不支持 Windows 原始目录直连。","Uses Linux containers. Native folder mounting requires Docker inside WSL."):
                T("使用已安装的 Docker，支持 Windows 数据目录只读直连。","Uses existing Docker. Windows data folders can be connected read-only.");
            status.Text=link?T("桌面图标将打开 ","The shortcut will open ")+choice.Existing.Url:
                T("安装后自动打开网页，并在桌面创建 BioGPT 快捷方式。","Opens in your browser and adds a BioGPT desktop shortcut.");
            status.ForeColor=grey;
            action.Text=link?T("创建快捷方式","Create shortcut"):choice.Sleeping?T("检查环境","Check installation"):T("安装并打开","Install and open");
        }
#endif
        async Task Execute() {
            if(busy) return;
            Working(true);
            try {
#if SETUP
                if(installed==null) {
                    var choice=options.SelectedItem as Choice;
                    if(choice==null) {await Detect();return;}
                    string home=Installation.Normalize(location.Text);
                    string record=Path.Combine(home,Installation.Record);
                    if(File.Exists(record)) {
                        installed=Installation.Read(home);
                        if(MessageBox.Show(this,T("此处已有安装。直接打开并保留原有设置？","Already installed here. Open it without replacing any files?"),
                            "BioGPT",MessageBoxButtons.OKCancel,MessageBoxIcon.Question)!=DialogResult.OK) {
                            installed=null;
                            Working(false);
                            return;
                        }
                    } else {
                        Installation.CheckTarget(home);
                        if(choice.Key==Engine.Private) {
                            if(new DriveInfo(home.Substring(0,1)).AvailableFreeSpace<15L*1024*1024*1024)
                                throw new IOException(T("请选择至少有 15 GB 可用空间的安装盘。","Select a drive with at least 15 GB free."));
                            if(!await Task.Run(()=>Engine.WslAvailable())) {
                                if(MessageBox.Show(this,T("需要启用 Windows 的 WSL2 功能。现在请求管理员批准？不会自动重启电脑。","Enable WSL2 now? Windows will request administrator approval. Your computer will not restart automatically."),
                                    "BioGPT",MessageBoxButtons.YesNo,MessageBoxIcon.Question)==DialogResult.Yes) {
                                    Report(T("正在启用 WSL…","Enabling WSL…"));
                                    await Task.Run(()=>Engine.EnableWsl());
                                    MessageBox.Show(this,T("请保存工作并重启 Windows，然后再次运行本安装包。","Save your work, restart Windows, then run this installer again."),"BioGPT");
                                }
                                Working(false); return;
                            }
                            if(MessageBox.Show(this,T("将在安装盘新建专用的 Ubuntu 24.04，联网安装 Docker 和 Compose。不会更改已有 Linux 发行版中的软件。继续吗？","Install a separate Ubuntu 24.04 with Docker and Compose on this drive? No packages are installed in existing distributions."),
                                "BioGPT",MessageBoxButtons.OKCancel,MessageBoxIcon.Question)!=DialogResult.OK) {Working(false);return;}
                        }
                        if(choice.Existing==null && choice.Key!=Engine.Private) {
                            var appEngine=new Engine(choice.Key,Environment.SystemDirectory);
                            await Task.Run(()=>appEngine.Connect(Report));
                            var others=await Task.Run(()=>Installation.Find(choice.Key));
                            // Docker Desktop can come online after the first discovery.
                            // Do not create a second stack before checking again.
                            if(others.Count>0 || choice.Sleeping) {
                                await Detect();
                                if(others.Count==0) {
                                    for(int i=0;i<choices.Count;i++)
                                        if(choices[i].Key==choice.Key) options.SelectedIndex=i;
                                    return;
                                }
                                MessageBox.Show(this,T("发现已有安装。请确认是否为它创建快捷方式。","Found an existing installation. Confirm it to create a shortcut."),"BioGPT");
                                return;
                            }
                        }
                        Report(T("正在校验并安装 BioGPT…","Verifying and installing BioGPT…"));
                        installed=await Task.Run(()=>Installation.Install(home,choice.Key,choice.Existing,false));
                    }
                }
                installed.Shortcut(null);
#else
                installed=Installation.Read(Program.Folder);
#endif
                await Task.Run(()=>Program.RunOne(installed,Report,true));
                Working(false);
                Close();
            } catch(Exception ex) { Failure(ex); }
        }
    }
}
