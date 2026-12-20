using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;

namespace BioGPT {
    sealed class Installation {
        public int Schema=1;
        public string Project, EngineName, Root;
        public int Web, Api, Login;
        public bool Linked, Private=false, Folders, Sandbox=false;
        internal const string Record="BioGPT.install.json";
        internal static readonly UTF8Encoding Utf8=new UTF8Encoding(false);
        internal string Home;
        public static string Normalize(string path) {
            string value=Path.GetFullPath(path.Trim()).TrimEnd('\\');
            if(!Regex.IsMatch(value,@"^[A-Za-z]:\\") || value.Length>118 ||
                value.IndexOfAny(new[]{'$',',','%',';','\n','\r','"','*','?','|'})>=0 ||
                new DriveInfo(value.Substring(0,1)).DriveType!=DriveType.Fixed)
                throw new IOException(Texts.T("请选择本地固定盘上的短路径，不要选盘符或网络路径。","Choose a short local path, not a drive root or network folder."));
            for(var d=new DirectoryInfo(value); d!=null; d=d.Parent)
                if(d.Exists && (d.Attributes & FileAttributes.ReparsePoint)!=0)
                    throw new IOException(Texts.T("安装路径不能包含目录链接。","Installation path cannot contain a link or junction."));
            return value;
        }
        internal static bool Equal(string a,string b) {
            return String.Equals(a.TrimEnd('\\','/').Replace('/','\\'),b.TrimEnd('\\','/').Replace('/','\\'),StringComparison.OrdinalIgnoreCase);
        }
        public static Installation Read(string home) {
            var file=new FileInfo(Path.Combine(home,Record));
            if(!file.Exists || file.Length>16384 || (file.Attributes & FileAttributes.ReparsePoint)!=0)
                throw new IOException(Texts.T("找不到安装记录，请从原安装目录运行。","Missing installation record. Run the launcher from its original directory."));
            var r=new JavaScriptSerializer().Deserialize<Installation>(File.ReadAllText(file.FullName));
            r.Home=Normalize(home);
            r.Root=Normalize(r.Root);
            if(r.Schema!=1 || !Regex.IsMatch(r.Project,@"\A[a-z0-9][a-z0-9_-]{0,60}\z") ||
                !Regex.IsMatch(r.EngineName,@"\A[a-zA-Z0-9_.-]{1,80}\z") ||
                (!r.Linked && (!Equal(Path.Combine(r.Home,"App"),r.Root) || !Regex.IsMatch(r.Project,"^biogpt-[0-9a-f]{16}$"))) ||
                (r.Private && (r.EngineName!=r.Project || r.Linked)) ||
                new[]{r.Api,r.Web,r.Login}.Any(n=>n<1024 || n>65535) ||
                !File.Exists(Path.Combine(r.Root,"docker-compose.mapcore.yml")))
                throw new InvalidDataException(Texts.T("安装信息与目录不一致，已停止。","Installation or path mismatch. Stopped to protect your data."));
            return r;
        }
        internal static void WriteNew(string file,string content) {
            using(var output=new FileStream(file,FileMode.CreateNew,FileAccess.Write,FileShare.None))
            using(var writer=new StreamWriter(output,Utf8)) writer.Write(content);
        }
        public string Url { get { return "http://localhost:"+Web+"/workerspace"; } }
        public void Shortcut(string folder) {
            if(String.IsNullOrEmpty(folder)) folder=Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
            if(!Directory.Exists(folder)) throw new DirectoryNotFoundException(folder);
            string target=Path.Combine(Home,"BioGPT.exe");
            dynamic shell=Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell",true));
            try {
                for(int n=1;n<=100;n++) {
                    string file=Path.Combine(folder,n==1?"BioGPT.lnk":"BioGPT ("+n+").lnk");
                    dynamic link=shell.CreateShortcut(file);
                    try {
                        if(File.Exists(file)) {
                            if(Equal((string)link.TargetPath,target) && (string)link.Arguments=="") return;
                            continue;
                        }
                        link.TargetPath=target;
                        link.WorkingDirectory=Home;
                        link.IconLocation=target+",0";
                        link.Description="BioGPT | Research Workspace";
                        link.Save();
                        if(!File.Exists(file)) throw new IOException("Windows shortcut could not be saved.");
                        return;
                    } finally { Marshal.FinalReleaseComObject(link); }
                }
                throw new IOException("No available shortcut name.");
            } finally { Marshal.FinalReleaseComObject(shell); }
        }
        // Match an existing BioGPT stack by its frontend, not by backend-image
        // labels that may also be present on hundreds of unrelated Specialists.
        public static List<Installation> Find(string name) {
            var matches=new List<Installation>();
            var engine=new Engine(name,Environment.SystemDirectory);
            if(!engine.Online()) return matches;
            var ids=engine.Docker(20,"ps","-aq","--filter","label=com.docker.compose.service=frontend",
                "--filter","name=-frontend-1$").Split('\n');
            foreach(string id in ids.Select(s=>s.Trim()).Where(x=>Regex.IsMatch(x,"^[a-f0-9]{12,64}$"))) {
                string[] row=engine.Docker(10,"inspect","--format",
                    @"{{index .Config.Labels ""com.docker.compose.project""}}|{{index .Config.Labels ""com.docker.compose.project.working_dir""}}|{{index .Config.Labels ""com.docker.compose.project.config_files""}}",id).Split('|');
                if(row.Length!=3 || !row[2].Contains("docker-compose.mapcore.yml")) continue;
                string path=Regex.Replace(row[1],@"^/mnt/([a-z])/",m=>m.Groups[1].Value.ToUpperInvariant()+@":\").Replace('/','\\');
                if(!Regex.IsMatch(path,@"^[a-zA-Z]:\\") || !File.Exists(Path.Combine(path,@"scripts\deployment_bootstrap.py")) ||
                    !File.Exists(Path.Combine(path,@"instance\mapcore\deploy.env"))) continue;
                var parent=Directory.GetParent(path);
                if(parent!=null && File.Exists(Path.Combine(parent.FullName,Record))) {
                    // Never recommend a throwaway smoke instance to a desktop user.
                    var owner=Read(parent.FullName);
                    if(owner.Sandbox) continue;
                }
                var record=new Installation{Linked=true,Root=Normalize(path),EngineName=name,Project=row[0],Folders=row[2].Contains("docker-compose.windows-folders.yml")};
                record.Web=GetPort(engine,id,"80");
                record.Api=GetPort(engine,record.Project+"-backend-1","5000");
                record.Login=GetPort(engine,record.Project+"-backend-1","1456");
                matches.Add(record);
            }
            return matches;
        }
        static int GetPort(Engine engine,string container,string port) {
            string template="{{(index (index .HostConfig.PortBindings \""+port+"/tcp\") 0).HostPort}}";
            return Int32.Parse(engine.Docker(15,"inspect","--format",template,container));
        }
#if SETUP
        static int Port(int preferred,List<TcpListener> held) {
            var socket=new TcpListener(IPAddress.Loopback,preferred);
            socket.ExclusiveAddressUse=true;
            try { socket.Start(); } catch(SocketException) {
                socket.Stop();
                socket=new TcpListener(IPAddress.Loopback,0); socket.Start();
            }
            held.Add(socket);
            return ((IPEndPoint)socket.LocalEndpoint).Port;
        }
        internal static void CheckTarget(string target) {
            string home=Normalize(target);
            Normalize(Path.Combine(home,"App"));
            if(File.Exists(home) || (Directory.Exists(home) && Directory.EnumerateFileSystemEntries(home).Any()))
                throw new IOException(Texts.T("目录不为空。请选择新目录，已有安装请用关联功能。","Folder is not empty. Choose a new folder or connect to an existing installation."));
            if(new DriveInfo(home.Substring(0,1)).AvailableFreeSpace<512L*1024*1024)
                throw new IOException(Texts.T("安装盘可用空间不足。","Not enough space on the installation drive."));
            for(var parent=Directory.GetParent(home);parent!=null;parent=parent.Parent) {
                if(File.Exists(Path.Combine(parent.FullName,Record)) ||
                    File.Exists(Path.Combine(parent.FullName,"docker-compose.mapcore.yml")))
                    throw new IOException(Texts.T("请选择已有 BioGPT 目录以外的位置。","Choose a location outside existing BioGPT installations."));
            }
        }
        public static Installation Install(string target,string engine,Installation existing,bool sandbox) {
            CheckTarget(target);
            string home=Normalize(target);
            var app=existing??new Installation{Root=Path.Combine(home,"App"),Sandbox=sandbox};
            app.Home=home;
            if(!app.Linked) {
                app.Project="biogpt-"+Guid.NewGuid().ToString("N").Substring(0,16);
                app.Private=engine==Engine.Private;
                app.EngineName=app.Private?app.Project:engine;
                app.Folders=engine!=Engine.Desktop;
                var held=new List<TcpListener>();
                try {
                    app.Web=Port(sandbox?0:3000,held);
                    app.Api=Port(sandbox?0:5000,held);
                    app.Login=Port(sandbox?0:1455,held);
                } finally { foreach(var port in held) port.Stop(); }
            }
            new Engine(app.EngineName,app.Root,app.Private);
            Directory.CreateDirectory(home);
            string stage=Path.Combine(home,".new-"+Guid.NewGuid().ToString("N").Substring(0,8));
            Directory.CreateDirectory(stage);
            if(!app.Linked) {
                Package.Extract(stage);
                File.Move(Path.Combine(stage,"BioGPT.exe"),Path.Combine(home,"BioGPT.exe"));
                string config=File.ReadAllText(Path.Combine(stage,".env.example"));
                foreach(var pair in new Dictionary<string,int>{{"WEB",app.Web},{"API",app.Api},{"CODEX_LOGIN",app.Login}})
                    config=Regex.Replace(config,"(?m)^BIOGPT_"+pair.Key+@"_PORT=\d+", "BIOGPT_"+pair.Key+"_PORT="+pair.Value);
                config=Regex.Replace(config,"(?m)^CORS_ALLOWED_ORIGINS=.*","CORS_ALLOWED_ORIGINS=http://localhost:"+app.Web+",http://127.0.0.1:"+app.Web);
                config+="\nCOMPOSE_PROJECT_NAME="+app.Project+"\nBIOGPT_BACKEND_IMAGE="+app.Project+"-backend:local\nBIOGPT_FRONTEND_IMAGE="+app.Project+"-frontend:local\nBIOGPT_WORKER_BASE_IMAGE="+app.Project+"-worker:local\n";
                if(sandbox) config=config.Replace("_REAPER_ENABLED=1","_REAPER_ENABLED=0");
                WriteNew(Path.Combine(stage,".env"),config);
                // Local-only publishing, including the OAuth callback. Desktop copies only.
                var compose=Path.Combine(stage,"docker-compose.yml");
                var content=File.ReadAllText(compose);
                if(Regex.Matches(content,@"(?m)^      - ""\$\{BIOGPT_\w+_PORT:").Count!=3)
                    throw new InvalidDataException("Unexpected Compose port configuration.");
                File.WriteAllText(compose, content.Replace("- \"\u0024{BIOGPT_", "- \"127.0.0.1:\u0024{BIOGPT_"),Utf8);
                Directory.CreateDirectory(Path.Combine(stage,"files"));
                Directory.Move(stage,app.Root);
            } else {
                Package.Extract(stage,true);
                foreach(string file in new[]{"BioGPT.exe","LICENSE","THIRD_PARTY_NOTICES.md"})
                    File.Move(Path.Combine(stage,file),Path.Combine(home,file));
                Directory.Delete(stage,false);
            }
            WriteNew(Path.Combine(home,Record),new JavaScriptSerializer().Serialize(app));
            return Read(home);
        }
#endif

        static readonly string[] Services={"mapcore-db","redis","backend","biolab-runner","frontend"};
        sealed class Service {
            internal string Id,State,Health;
        }
        Dictionary<string,Service> Inventory(Engine engine) {
            // A project label alone also matches children of a saved backend image.
            string fmt=@"{{.ID}}|{{.Names}}|{{.State}}|{{.Label ""com.docker.compose.service""}}|{{.Label ""com.docker.compose.project.working_dir""}}|{{.Status}}";
            string listing=engine.Docker(25,"ps","-a","--no-trunc","--filter","label=com.docker.compose.project="+Project,
                "--filter","name=^/"+Project+"-","--format",fmt);
            var set=new Dictionary<string,Service>();
            foreach(string line in listing.Split('\n')) {
                if(String.IsNullOrWhiteSpace(line)) continue;
                string[] row=line.Trim().Split('|');
                if(row.Length!=6) throw new IOException("Unexpected Docker inventory.");
                if(!Services.Contains(row[3]) || row[1]!=Project+"-"+row[3]+"-1") continue;
                if(!Equal(row[4],engine.LocalPath(Root)) || !Regex.IsMatch(row[0],"^[0-9a-f]{64}$"))
                    throw new IOException(Texts.T("Docker 项目同名但目录不同，已停止。","A Docker project belongs to another directory. Stopped."));
                set.Add(row[3],new Service{Id=row[0],State=row[2],Health=row[5]});
            }
            return set;
        }
        static bool Ready(Dictionary<string,Service> all,params string[] keys) {
            return (keys.Length==0?Services:keys).All(s=>all.ContainsKey(s) && all[s].State=="running" && all[s].Health.Contains("(healthy)"));
        }
        bool Healthy() {
            try {
                var req=(HttpWebRequest)WebRequest.Create("http://127.0.0.1:"+Web+"/api/healthz");
                req.Proxy=null; req.AllowAutoRedirect=false; req.Timeout=3500; req.ReadWriteTimeout=3500;
                using(var resp=req.GetResponse())
                using(var reader=new StreamReader(resp.GetResponseStream())) {
                    var data=new JavaScriptSerializer().Deserialize<Health>(reader.ReadToEnd()).data;
                    return data.status=="ok" && data.biolab_task_runner.runner_healthy;
                }
            } catch(Exception){ return false; }
        }
        public sealed class Health {
            public Health data{get;set;}
            public string status{get;set;}
            public Health biolab_task_runner{get;set;}
            public bool runner_healthy{get;set;}
        }
        string[] ComposeArgs(params string[] args) {
            var prefix=new List<string>{"compose","-p",Project,"--env-file",".env","--env-file","instance/mapcore/deploy.env",
                "-f","docker-compose.yml","-f","docker-compose.mapcore.yml"};
            if(Folders) prefix.AddRange(new[]{"-f","docker-compose.windows-folders.yml"});
            return prefix.Concat(args).ToArray();
        }
        string Compose(Engine engine,int seconds,params string[] args) {
            return engine.Docker(seconds,ComposeArgs(args));
        }
        void Deploy(Engine engine,Action<string> status) {
            status(Texts.T("正在创建本机配置和独立数据库凭据…","Creating local settings and private database credentials…"));
            engine.Docker(15,"buildx","version");
            engine.Docker(1200,"run","--rm","--network","none","-v",engine.LocalPath(Root)+":/bootstrap","-w","/bootstrap",
                "python:3.11-slim","python","scripts/deployment_bootstrap.py","configure");
            status(Texts.T("正在准备服务镜像，首次下载可能较久…","Preparing images. First-time downloads may take a while…"));
            engine.Build(ComposeArgs("--progress","plain","build","backend","frontend"),status);
            status(Texts.T("正在准备独立的 Specialist 基础镜像…","Preparing the Specialist base image…"));
            engine.Docker(600,"build","-f","Dockerfile","--build-arg","BACKEND_IMAGE="+Project+"-backend:local","-t",Project+"-worker:local",".");
            status(Texts.T("正在启动 PostgreSQL 和 Redis…","Starting PostgreSQL and Redis…"));
            Compose(engine,900,"up","-d","--no-recreate","--wait","--wait-timeout","180","mapcore-db","redis");
            status(Texts.T("正在检查数据库结构…","Checking database schema…"));
            Compose(engine,200,"run","--rm","--no-deps","-T","backend","python","scripts/deployment_bootstrap.py","initialize");
            status(Texts.T("正在启动 Workspace、Studio 和任务服务…","Starting Workspace, Studio and the task runner…"));
            Compose(engine,300,"up","-d","--no-recreate","--no-build","--no-deps","--wait","--wait-timeout","180","backend","biolab-runner","frontend");
        }

        internal bool CheckRunning() {
            var engine=new Engine(EngineName,Root,Private);
            if(!engine.Online()) return false;
            var services=Inventory(engine);
            return Ready(services) && GetPort(engine,services["frontend"].Id,"80")==Web &&
                GetPort(engine,services["backend"].Id,"5000")==Api && Healthy();
        }

        public void Launch(Action<string> status,bool openBrowser) {
            string stamp=Path.Combine(Home,"BioGPT.ready");
            bool installed=Linked || File.Exists(stamp);
            var engine=new Engine(EngineName,Root,Private);
            if(Private) engine.PreparePrivate(Project,Home,status); // Only the distribution created by this installation.
            status(Texts.T("正在连接本机 Docker…","Connecting to local Docker…"));
            engine.Connect(status);
            var services=Inventory(engine);
            if(installed && services.Count!=Services.Length)
                throw new IOException(Texts.T("原来的服务不完整。为避免连接到空数据库，未创建新实例。","Original services missing. Refusing to create a second database."));
            if(services.Values.Any(s=>s.State=="paused" || s.State=="removing" || s.State=="dead"))
                throw new IOException(Texts.T("容器已暂停或不可用，未修改它的状态。","A container is paused or unavailable. Its state was not changed."));
            if(!Linked && !Sandbox && !installed && !Private && Find(EngineName).Any(x=>x.Project!=Project))
                throw new IOException(Texts.T("发现另一个 BioGPT 实例，请用安装向导关联原有服务。","Another instance exists. Connect to the original installation instead."));
            // Only inspect and open a healthy existing instance. We never run
            // compose up against a deployment already in use.
            if(!Ready(services)) {
                if(services.Count==Services.Length) {
                    status(Texts.T("正在唤醒已停止的服务…","Starting stopped services…"));
                    // PostgreSQL and Redis can auto-start at login even when
                    // the WSL mount propagation point has not yet been restored.
                    if(Folders && new[]{"backend","biolab-runner"}.Any(k=>services[k].State=="exited" || services[k].State=="created"))
                        engine.Helpers(true,true,Api);
                    foreach(string key in Services) {
                        // A previously stopped database can still be recovering when
                        // docker start returns. Respect the Compose health ordering.
                        if(key=="backend") {
                            DateTime wait=DateTime.UtcNow.AddSeconds(125);
                            while(!Ready(services,"mapcore-db","redis")) {
                                if(DateTime.UtcNow>=wait)
                                    throw new TimeoutException(Texts.T("数据库还未就绪。未重建服务，请稍后重试。","Database not ready. No services were recreated; retry shortly."));
                                Thread.Sleep(1200);
                                services=Inventory(engine);
                            }
                        }
                        var s=services[key];
                        if(s.State=="exited" || s.State=="created") engine.Docker(120,"start",s.Id);
                    }
                } else if(!installed) {
                    if(Folders) engine.Helpers(true,true,Api);
                    Deploy(engine,status);
                }
            }
            status(Texts.T("正在确认页面和任务服务均可用…","Checking the web app and task runner…"));
            DateTime until=DateTime.UtcNow.AddMinutes(3);
            while(!Ready(services) || !Healthy()) {
                if(DateTime.UtcNow>until) throw new TimeoutException(Texts.T(
                    "服务尚未就绪，已保留当前进度。请稍后重试。","Waiting for services timed out. Your progress was preserved. Retry shortly."));
                Thread.Sleep(2300);
                services=Inventory(engine);
            }
            if(GetPort(engine,services["frontend"].Id,"80")!=Web || GetPort(engine,services["backend"].Id,"5000")!=Api)
                throw new IOException("The original BioGPT ports changed. Reconnect using Setup.");
            if(!Sandbox) {
                engine.KeepAwake(Project,services["redis"].Id);
                string heartbeat=Path.Combine(Root,@"instance\windows-picker\ready");
                if(!Linked || !File.Exists(Path.Combine(Root,"instance/file-watch-token")) ||
                    (Folders && File.GetLastWriteTimeUtc(heartbeat)<DateTime.UtcNow.AddSeconds(-20)))
                    engine.Helpers(false,Folders,Api);
            }
            if(!Linked && !File.Exists(stamp)) WriteNew(stamp,Project);
            status(Texts.T("BioGPT 已就绪","BioGPT is ready")+" · "+Url);
            if(openBrowser) Process.Start(new ProcessStartInfo(Url){UseShellExecute=true});
        }
    }
}
