using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;

[assembly: AssemblyTitle("BioGPT")]
[assembly: AssemblyProduct("BioGPT")]
[assembly: AssemblyCompany("syr-team-co")]
[assembly: AssemblyVersion("0.1.2.0")]

namespace BioGPT {
    static class Texts {
        internal static bool Chinese=CultureInfo.CurrentUICulture.TwoLetterISOLanguageName=="zh";
        internal static string T(string zh,string en) { return Chinese?zh:en; }
    }
    static class Program {
        internal static readonly string Folder=Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
        internal static void RunOne(Installation app,Action<string> status,bool browser) {
            using(var mutex=new Mutex(false,@"Local\BioGPT-Launch-"+app.Project)) {
                bool acquired;
                try { acquired=mutex.WaitOne(0); } catch(AbandonedMutexException) { acquired=true; }
                if(!acquired) throw new IOException(Texts.T("这个实例正在启动，请稍候。","This instance is already starting."));
                try { app.Launch(status,browser); } finally { mutex.ReleaseMutex(); }
            }
        }
        [STAThread]
        static int Main(string[] args) {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            if(args.Length!=0) {
                try { return Command(args); }
                catch(Exception ex) {
                    Console.Error.WriteLine(ex.GetType().Name+": "+ex.Message);
                    return 1;
                }
            }
            try {
                Application.Run(new MainWindow());
                return 0;
            } catch(Exception ex) {
                MessageBox.Show(ex.Message,"BioGPT",MessageBoxButtons.OK,MessageBoxIcon.Error);
                return 1;
            }
        }
        // Non-interactive verification never writes to the user's desktop,
        // changes the default engine, opens a browser or installs prerequisites.
        static int Command(string[] args) {
            Console.SetOut(new StreamWriter(Console.OpenStandardOutput(),new UTF8Encoding(false)){AutoFlush=true});
            Console.SetError(new StreamWriter(Console.OpenStandardError(),new UTF8Encoding(false)){AutoFlush=true});
            if(args.Length==1 && args[0]=="--diagnose") {
                foreach(string name in Engine.Distros(false)) {
                    Console.WriteLine("WSL: "+name);
                    if(Array.IndexOf(Engine.Distros(true),name)>=0)
                        foreach(var item in Installation.Find(name)) Console.WriteLine("BioGPT: "+item.Project+" "+item.Url+(item.CheckRunning()?" ready":" not ready"));
                }
                return 0;
            }
#if SETUP
            if(args.Length==1 && args[0]=="--verify") {
                Package.Extract(null);
                Console.WriteLine("OK "+Packed.Hash);
                return 0;
            }
            Engine.BuildProxy=Environment.GetEnvironmentVariable("BIOGPT_INSTALL_PROXY");
            if(args.Length==3 && (args[0]=="--smoke" || args[0]=="--smoke-link")) {
                string test=Installation.Normalize(args[1]);
                if(!Regex.IsMatch(Path.GetFileName(test),@"^BioGPT-QA-[a-f0-9]{12}$") || !Directory.Exists(test))
                    throw new ArgumentException("A disposable BioGPT-QA-<random> directory is required.");
                Installation linked=null;
                if(args[0]=="--smoke-link") {
                    var matches=Installation.Find(args[2]);
                    if(matches.Count==0) throw new IOException("No matching installation.");
                    linked=matches[0];
                }
                var app=Installation.Install(Path.Combine(test,"BioGPT"),args[2],linked,true);
                app.Shortcut(test);
                if(linked==null) RunOne(app,Console.WriteLine,false);
                return 0;
            }
#else
            Engine.BuildProxy=Environment.GetEnvironmentVariable("BIOGPT_INSTALL_PROXY");
            if(args.Length==1 && args[0]=="--no-browser") {
                RunOne(Installation.Read(Folder),Console.WriteLine,false);
                return 0;
            }
#endif
            throw new ArgumentException("Unsupported option.");
        }
    }
}
