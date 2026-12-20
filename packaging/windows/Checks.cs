// Build-time checks. No application calls, desktop writes or Docker mutations.
using System;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Security.Cryptography;
using System.Windows.Forms;
using System.Drawing;
using System.Drawing.Imaging;
using System.Reflection;
using System.Collections;
using System.Diagnostics;
using System.Text;

namespace BioGPT {
    static class Checks {
        static int total=0;
        static void Check(bool ok,string reason) {
            if(!ok) throw new Exception(reason);
            total++;
        }
        static void Reject(Action call,string why) {
            try { call(); }
            catch(IOException) { total++; return; }
            catch(ArgumentException) { total++; return; }
            catch(InvalidDataException) { total++; return; }
            throw new Exception(why);
        }
        static void Archives() {
            foreach(var bad in new[]{"../traversal","/rooted.txt","file.txt:evil","C:/data","x\\y","files/input.csv","instance/codex/auth.json",".env","app.PY"}) {
                using(var memory=new MemoryStream()) {
                    using(var writer=new ZipArchive(memory,ZipArchiveMode.Create,true)) {
                        foreach(var name in new[]{"BioGPT.exe","app.py","LICENSE",".env.example","docker-compose.yml",
                            "docker-compose.mapcore.yml","scripts/deployment_bootstrap.py","front_archive/dist/index.html",bad})
                            writer.CreateEntry(name);
                    }
                    memory.Position=0;
                    using(var archive=new ZipArchive(memory,ZipArchiveMode.Read))
                        Reject(()=>Package.Unpack(archive,null,false),"Unsafe or duplicate entry: "+bad);
                }
            }
        }
        static void Targets(string root) {
            string existing=Path.Combine(root,"existing");
            Directory.CreateDirectory(existing);
            string result=Path.Combine(existing,"report.md");
            File.WriteAllText(result,"preserve");
            Reject(()=>Installation.CheckTarget(existing),"Existing directory accepted");
            Reject(()=>Installation.CheckTarget(Path.GetPathRoot(root)),"Drive accepted");
            Reject(()=>Installation.CheckTarget(Path.Combine(root,"bad,$")),"Ambiguous path accepted");
            Check(File.ReadAllText(result)=="preserve","Existing file changed");
            Check(Shell.Quote("--exec")=="--exec","WSL flags must stay unquoted");
            Check(Shell.Quote("B 数据")=="\"B 数据\"","Missing path quotes");
            Check(Shell.Quote("path with space\\")=="\"path with space\\\\\"","Bad trailing slash");
            Reject(()=>new Engine("name --exec",root),"Bad distro accepted");
            Check(Engine.InstallProxy("")=="","Unexpected proxy default");
            Reject(()=>Engine.InstallProxy("http://user:secret@localhost:7890"),"Credentials allowed");
            Reject(()=>Engine.InstallProxy("http://example.org/path?token=x"),"Proxy path allowed");
            Reject(()=>Engine.ProxyAddress("http://127.0.0.1:7890",false,"default via 8.8.8.8 dev eth0 "),"Loopback passed to public address");
            Check(Engine.ProxyAddress("http://127.0.0.1:7890",false,"default via 172.28.0.1 dev eth0 ")=="http://172.28.0.1:7890","WSL proxy");
            Check(Engine.ProxyAddress("http://localhost:7890",true,"")=="http://host.docker.internal:7890","Docker Desktop proxy");
            var source=Shell.StartInfo(Shell.Powershell,root,new[]{"--help"});
            Check(source.CreateNoWindow && !source.UseShellExecute,"Shell unexpectedly enabled");
            Check(source.EnvironmentVariables["PSModulePath"].EndsWith(@"\WindowsPowerShell\v1.0\Modules"),"Module lookup");
            string output=Shell.Run(Shell.Powershell,root,new[]{"-NoProfile","-NonInteractive","-Command","(Get-Command Get-FileHash).Name"},15);
            Check(output=="Get-FileHash","Cannot load Windows PowerShell hash helper");
            var sample=new Installation{Project="biogpt-1234567890abcdef",EngineName="Ubuntu-24.04",
                Root=Path.Combine(root,"App"),Api=53000,Login=53001,Web=53002};
            var info=Path.Combine(root,Installation.Record);
            Installation.WriteNew(info,new System.Web.Script.Serialization.JavaScriptSerializer().Serialize(sample));
            Reject(()=>Installation.Read(root),"Missing installation treated as healthy");
            Reject(()=>Installation.WriteNew(info,"replace"),"Installation record overwritten");
        }
        static void Render(string root,bool zh,bool existing) {
            Texts.Chinese=zh;
            using(var form=new MainWindow()) {
                var choice=typeof(MainWindow).GetNestedType("Choice",BindingFlags.NonPublic);
                var sample=Activator.CreateInstance(choice,true);
                choice.GetField("Name").SetValue(sample,existing?"BioGPT · D:\\BioGPT":"Docker · Ubuntu-24.04");
                choice.GetField("Key").SetValue(sample,"Ubuntu-24.04");
                if(existing) choice.GetField("Existing").SetValue(sample,new Installation{Web=3000});
                var options=form.Controls.OfType<ComboBox>().Single();
                // Access native handles before setting the selection; no visible
                // form, desktop focus or discovery is needed for the smoke check.
                Check(options.Handle!=IntPtr.Zero,"Combo handle");
                options.Items.Add(sample);
                options.SelectedIndex=0;
                options.Enabled=true;
                Check(options.SelectedItem==sample && options.Text==sample.ToString(),"Engine selection missing");
                var action=(Button)form.AcceptButton;
                action.Enabled=true;
                form.Controls.OfType<TextBox>().Single().Text=@"D:\BioGPT Desktop";
                var bar=form.Controls.OfType<ProgressBar>().Single();
                bar.Visible=false;
                form.CreateControl();
                Check(action.Text==(existing?Texts.T("创建快捷方式","Create shortcut"):Texts.T("安装并打开","Install and open")),"Wrong installation action");
                Check(action.Bottom<=form.ClientSize.Height && options.Right<=form.ClientSize.Width,"Controls outside window");
                using(var bmp=new Bitmap(form.ClientSize.Width,form.ClientSize.Height))
                using(var graphics=Graphics.FromImage(bmp)) {
                    graphics.Clear(form.BackColor);
                    foreach(Control c in form.Controls) {
                        if(c==bar) continue;
                        using(var child=new Bitmap(c.Width,c.Height)) {
                            c.DrawToBitmap(child,new Rectangle(Point.Empty,c.Size));
                            graphics.DrawImageUnscaled(child,c.Left,c.Top);
                        }
                    }
                    using(var preview=new Bitmap(bmp,684,485))
                        preview.Save(Path.Combine(root,(zh?"zh":"en")+(existing?"-link":"-new")+".png"),ImageFormat.Png);
                }
            }
        }
        [STAThread]
        public static int Main(string[] args) {
            try {
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                Archives();
                Targets(args[0]);
                Render(args[0],true,false);
                Render(args[0],false,true);
                Console.WriteLine("Windows packaging checks: "+total+" passed.");
                return 0;
            } catch(Exception ex) { Console.Error.WriteLine(ex); return 1; }
        }
    }
}
