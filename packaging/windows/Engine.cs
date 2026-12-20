using System;
using System.Diagnostics;
using System.Text;
using System.IO;
using System.Linq;
using System.Text.RegularExpressions;
using System.Threading;
using System.Collections.Generic;
using System.Threading.Tasks;
using Microsoft.Win32;

namespace BioGPT {
    internal static class Shell {
        internal static string SystemExe(string name) { return Path.Combine(Environment.SystemDirectory,name); }
        internal static readonly string Wsl=SystemExe("wsl.exe");
        internal static readonly string Powershell=SystemExe(@"WindowsPowerShell\v1.0\powershell.exe");
        static string FindDesktop() {
            string shared=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles),@"Docker\Docker");
            string perUser=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),@"Programs\DockerDesktop");
            foreach(var path in new[]{perUser,shared})
                if(File.Exists(Path.Combine(path,@"resources\bin\docker.exe")) && File.Exists(Path.Combine(path,"Docker Desktop.exe"))) return path;
            return shared;
        }
        internal static readonly string DockerRoot=FindDesktop();
        internal static readonly string DockerExe=Path.Combine(DockerRoot,@"resources\bin\docker.exe");
        // CommandLineToArgvW-compatible quoting. No cmd, no shell interpolation of paths.
        internal static string Quote(string s) {
            if (s.IndexOfAny(new[]{'\0','\r','\n'})>=0) throw new ArgumentException("Invalid argument.");
            // wsl.exe parses leading switches before normal argv unquoting.
            // Quoting --distribution or --exec makes it a Linux command.
            if(s.Length>0 && s.IndexOfAny(new[]{' ', '\t', '"'})<0) return s;
            return "\""+Regex.Replace(s,@"(\\*)(""|$)",m=>m.Groups[1].Value+m.Groups[1].Value+(m.Groups[2].Value=="" ? "" : "\\\""))+"\"";
        }
        internal static ProcessStartInfo StartInfo(string exe,string dir,string[] args) {
            var info=new ProcessStartInfo(exe,String.Join(" ",args.Select(Quote))) {
                WorkingDirectory=dir,CreateNoWindow=true,UseShellExecute=false,WindowStyle=ProcessWindowStyle.Hidden
            };
            // Never inherit a different project's settings, context or database.
            foreach(string key in info.EnvironmentVariables.Keys.Cast<string>().ToArray())
                if(Regex.IsMatch(key,@"^(?:COMPOSE_|BIOGPT_|MAPCORE_|BIOLAB_|DOCKER_(?:HOST|CONTEXT|CONFIG|TLS|API)|PYTHON|WSLENV|HTTP_PROXY$|HTTPS_PROXY$|ALL_PROXY$|NO_PROXY$)",RegexOptions.IgnoreCase))
                    info.EnvironmentVariables.Remove(key);
            // Do not inherit PowerShell 7's module path into Windows PowerShell 5.
            // Get-FileHash, ConvertFrom-Json and Start-Process are inbox modules.
            if(exe==Powershell) {
                var shellDir=Path.GetDirectoryName(Powershell);
                info.EnvironmentVariables["PSModulePath"]=Path.Combine(shellDir,"Modules");
                info.EnvironmentVariables["PATH"]=Environment.SystemDirectory+";"+shellDir+";"+Path.Combine(Environment.SystemDirectory,"wbem");
            }
            info.EnvironmentVariables["NO_COLOR"]="1";
            info.EnvironmentVariables["BUILDKIT_PROGRESS"]="plain";
            info.EnvironmentVariables["COMPOSE_PROGRESS"]="plain";
            return info;
        }
        internal static string Run(string exe,string dir,string[] args,int seconds,bool optional=false,Encoding encoding=null,Action<string> progress=null) {
            var info=StartInfo(exe,dir,args);
            info.RedirectStandardOutput=true;
            info.RedirectStandardError=true;
            info.RedirectStandardInput=true;
            info.StandardOutputEncoding=encoding??Encoding.UTF8;
            info.StandardErrorEncoding=Encoding.UTF8;
            using(var p=new Process{ StartInfo=info }) {
                try { p.Start(); }
                catch(System.ComponentModel.Win32Exception) { if(optional) return ""; throw; }
                p.StandardInput.Close();
                var output=p.StandardOutput.ReadToEndAsync();
                var err=progress==null?p.StandardError.ReadToEndAsync():BuildLog(p.StandardError,progress);
                if(!p.WaitForExit(seconds*1000)) {
                    // Only the client we started, never a daemon, task or service.
                    try { p.Kill(); } catch(InvalidOperationException) {}
                    if(optional) return "";
                    throw new TimeoutException(Texts.T("等待超时。检查 Docker 和网络，然后重试。","Timed out. Check Docker and your network, then retry."));
                }
                if(!Task.WaitAll(new Task[]{output,err},5000)) {
                    if(optional) return "";
                    throw new IOException("Process output did not close.");
                }
                if(p.ExitCode!=0 && !(exe==Wsl && args.SequenceEqual(new[]{"--help"}) && output.Result.Length>0)) {
                    if(optional) return "";
                    // Avoid echoing docker build output (can contain secrets).
                    string hint=Hint(err.Result+"\n"+output.Result);
                    throw new IOException(Path.GetFileName(exe)+" ("+p.ExitCode+"). "+hint);
                }
                return output.Result.Trim().Replace("\0","");
            }
        }
        // Build output can contain tokens and proxy credentials. Forward only
        // recognized steps and counters, and retain a small tail for diagnosis.
        static async Task<string> BuildLog(StreamReader stream,Action<string> report) {
            var tail=new StringBuilder();
            string line,last="";
            DateTime next=DateTime.MinValue;
            while((line=await stream.ReadLineAsync().ConfigureAwait(false))!=null) {
                tail.AppendLine(line);
                if(tail.Length>32000) tail.Remove(0,tail.Length-16000);
                string step="";
                Match apt=Regex.Match(line,@"\bGet:(\d+)\s");
                Match downloaded=Regex.Match(line,@"BIOGPT_DOWNLOAD (codex\.tgz|claude|torch|torchvision) (\d{1,3}%)");
                if(line.Contains("BIOGPT_SOURCE_RETRY")) step=Texts.T("下载源未能完成，正在尝试官方源…","Download failed. Trying the official index…");
                else if(downloaded.Success) step=Texts.T("正在下载并校验 ","Downloading and verifying ")+downloaded.Groups[1].Value.Replace("codex.tgz","Codex")+" · "+downloaded.Groups[2].Value;
                else if(apt.Success) step=Texts.T("正在下载系统组件 · ","Downloading system packages · ")+apt.Groups[1].Value;
                else if(line.Contains("Setting up libreoffice-writer")) step=Texts.T("正在完成文档组件…","Finishing document support…");
                else if(line.Contains("Unpacking ")) step=Texts.T("正在解压系统组件…","Unpacking system packages…");
                else if(line.Contains("Collecting ") || line.Contains(".whl")) step=Texts.T("正在准备 Python 依赖…","Downloading Python dependencies…");
                else if(line.Contains("Installing collected packages")) step=Texts.T("正在安装 Python 依赖…","Installing Python dependencies…");
                else if(line.Contains("downloads.claude.ai")) step=Texts.T("正在安装 Claude Code…","Installing Claude Code…");
                else if(line.Contains("exporting layers") && line.Contains("backend")) step=Texts.T("正在保存本地镜像…","Saving local image…");
                if(step!="" && step!=last && DateTime.UtcNow>=next) {
                    report(step); last=step; next=DateTime.UtcNow.AddSeconds(1);
                }
            }
            return tail.ToString();
        }
        static string Hint(string error) {
            if(Regex.IsMatch(error,"0x80370102|HCS_E_HYPERV_NOT_INSTALLED|WSL_E_WSL_OPTIONAL_COMPONENT_REQUIRED|0x8007019e",RegexOptions.IgnoreCase))
                return Texts.T("请检查硬件虚拟化、WSL 和虚拟机平台。若刚启用，请重启 Windows。","Check virtualization, WSL and Virtual Machine Platform. Restart Windows if just enabled.");
            if(Regex.IsMatch(error,"BIOGPT_SOURCE_RETRY apt|Unable to locate package|Could not connect to|Failed to fetch",RegexOptions.IgnoreCase))
                return Texts.T("系统软件源连接失败。请检查 Docker 网络，重试时会复用缓存。","System repository unavailable. Check the Docker network. Retry will reuse the cache.");
            if(Regex.IsMatch(error,"no space|not enough space",RegexOptions.IgnoreCase))
                return Texts.T("请检查安装盘与 Docker 数据盘的可用空间。","Check free space on the installation drive and the Docker drive.");
            if(Regex.IsMatch(error,"port is already allocated|address already in use|ports are not available",RegexOptions.IgnoreCase))
                return Texts.T("端口被占用，请关闭占用程序后重试。","A port is in use. Free the port and retry.");
            if(Regex.IsMatch(error,"buildx.*(not a docker|not found|missing|unknown)|unknown command.*buildx",RegexOptions.IgnoreCase))
                return Texts.T("Docker 缺少 Buildx 组件。请更新 Docker 或改用独立环境。","Docker Buildx is missing. Update Docker or use the private environment.");
            if(Regex.IsMatch(error,"Checksum mismatch|Update Windows wheel checksums",RegexOptions.IgnoreCase))
                return Texts.T("下载校验未通过，已停止安装。请检查软件源和网络后重试。","The download failed verification. Check the source and network, then retry.");
            if(Regex.IsMatch(error,"SSL|x509|network|timeout|resolve|registry|connection|proxy|retry|fetch|429|failed to download",RegexOptions.IgnoreCase))
                return Texts.T("请检查 Docker 的网络、镜像源与代理，再重试。","Check the network, Docker registry and proxy, then retry.");
            if(Regex.IsMatch(error,"Permission denied|access is denied",RegexOptions.IgnoreCase))
                return Texts.T("请检查目录与 Docker 的访问权限。","Check access to Docker and the installation folder.");
            if(Regex.IsMatch(error,"unsupported mapcore|migration is required|inconsistent mapcore",RegexOptions.IgnoreCase))
                return Texts.T("已有数据库或配置不兼容，未重置。","Database or configuration mismatch; nothing was reset.");
            return Texts.T("请检查 Docker、WSL 和当前步骤后重试。已保留所有数据。","Check Docker, WSL and the current step, then retry. Your data is preserved.");
        }
    }
    internal sealed class Engine {
        public const string Desktop="desktop-linux", Private="new-ubuntu";
        internal readonly string DirectoryPath;
        readonly string name;
        readonly bool root;
        public Engine(string selected,string dir,bool useRoot=false) {
            if(!Regex.IsMatch(selected,@"\A[a-zA-Z0-9_.-]{1,80}\z") || selected=="docker-desktop" || selected=="docker-desktop-data")
                throw new ArgumentException("Invalid WSL distribution.");
            name=selected;
            DirectoryPath=dir;
            root=useRoot;
        }
        internal bool Windows { get { return name==Desktop; } }
        internal static string[] Distros(bool running) {
            if(!File.Exists(Shell.Wsl)) return new string[0];
            string raw=Shell.Run(Shell.Wsl,Environment.SystemDirectory,
                running?new[]{"--list","--quiet","--running"}:new[]{"--list","--quiet"},12,true,Encoding.Unicode);
            return raw.Split('\n').Select(s=>s.Trim().TrimStart('\uFEFF'))
                .Where(s=>Regex.IsMatch(s,@"\A[A-Za-z0-9_.-]{1,80}\z")&&!s.StartsWith("docker-desktop")&&!s.StartsWith("biogpt-")).ToArray();
        }
        string[] Wsl(params string[] command) {
            var args=new List<string>{"--distribution",name,"--cd",DirectoryPath};
            if(root) args.AddRange(new[]{"--user","root"});
            args.Add("--exec"); args.AddRange(command);
            return args.ToArray();
        }
        string[] DockerArgs(string[] args) {
            return Windows?new[]{"--context","desktop-linux"}.Concat(args).ToArray():
                Wsl(new[]{"/usr/bin/docker","--host","unix:///var/run/docker.sock"}.Concat(args).ToArray());
        }
        public string Docker(int seconds,params string[] args) {
            return Shell.Run(Windows?Shell.DockerExe:Shell.Wsl, DirectoryPath, DockerArgs(args), seconds);
        }
        internal static string InstallProxy(string raw) {
            Uri uri;
            if(String.IsNullOrWhiteSpace(raw)) return "";
            if(!Uri.TryCreate(raw.Trim(),UriKind.Absolute,out uri) || (uri.Scheme!="http" && uri.Scheme!="https") ||
                !String.IsNullOrEmpty(uri.UserInfo) || !String.IsNullOrEmpty(uri.Query) || !String.IsNullOrEmpty(uri.Fragment) ||
                uri.AbsolutePath!="/" || uri.Port<=0 || uri.HostNameType==UriHostNameType.Basic)
                throw new ArgumentException(Texts.T("请输入不含密码的 HTTP 代理地址，例如 http://127.0.0.1:7890。","Use an HTTP proxy without credentials, e.g. http://127.0.0.1:7890."));
            return uri.GetLeftPart(UriPartial.Authority);
        }
        internal static string BuildProxy;
        internal static string ProxyAddress(string input,bool desktop,string route) {
            var address=new Uri(InstallProxy(input));
            if(!address.IsLoopback) return address.GetLeftPart(UriPartial.Authority);
            var gateway=Regex.Match(route,@"(?m)^default via (\d+\.\d+\.\d+\.\d+) ");
            if(!desktop && !gateway.Success)
                throw new IOException(Texts.T("请填写容器可访问的 Windows 主机地址。","Enter a proxy address reachable from Docker."));
            string host=desktop?"host.docker.internal":gateway.Groups[1].Value;
            // Only translate a local endpoint to a private NAT gateway, never
            // forward requests meant for localhost to a public default route.
            if(!desktop && !Regex.IsMatch(host,@"^(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.)"))
                throw new IOException(Texts.T("未发现 WSL 私有网关，请指定可访问的代理地址。","No WSL private gateway found. Specify a reachable proxy address."));
            return new UriBuilder(address){Host=host}.Uri.GetLeftPart(UriPartial.Authority);
        }
        public void Build(string[] args,Action<string> status) {
            string proxy=InstallProxy(BuildProxy);
            if(proxy!="") {
                string route="";
                if(!Windows && new Uri(proxy).IsLoopback)
                    route=Shell.Run(Shell.Wsl,DirectoryPath,Wsl("/usr/sbin/ip","-4","route","show","default"),15,true);
                proxy=ProxyAddress(proxy,Windows,route);
                status(Texts.T("正在通过指定的临时下载代理构建…","Building with the temporary download proxy…"));
                var opts=args.ToList();
                opts.InsertRange(opts.IndexOf("build")+1,new[]{"--build-arg","HTTP_PROXY="+proxy,"--build-arg","HTTPS_PROXY="+proxy});
                args=opts.ToArray();
            }
            Shell.Run(Windows?Shell.DockerExe:Shell.Wsl,DirectoryPath,DockerArgs(args),5400,progress:status);
        }
        string Probe() {
            return Shell.Run(Windows?Shell.DockerExe:Shell.Wsl, DirectoryPath,
                DockerArgs(new[]{"info","--format","{{.OSType}}|{{.Architecture}}|{{.OperatingSystem}}"}),10,true);
        }
        public bool Online() {
            string identity=Probe();
            return Regex.IsMatch(identity,@"^linux\|(x86_64|amd64)\|") &&
                (Windows || identity.IndexOf("Docker Desktop",StringComparison.OrdinalIgnoreCase)<0);
        }
        public static bool WslAvailable() {
            if(!File.Exists(Shell.Wsl)) return false;
            return Shell.Run(Shell.Wsl,Environment.SystemDirectory,new[]{"--version"},10,true,Encoding.Unicode).Length>0;
        }
        public static void EnableWsl() {
            if(!File.Exists(Shell.Wsl)) throw new IOException(Texts.T("请更新 Windows 后启用 WSL2。","Update Windows and enable WSL2."));
            var pi=new ProcessStartInfo(Shell.Wsl,"--install --no-distribution") {
                UseShellExecute=true,Verb="runas",WorkingDirectory=Environment.SystemDirectory
            };
            using(var p=Process.Start(pi)) {
                p.WaitForExit();
                if(p.ExitCode!=0 && p.ExitCode!=3010) throw new IOException(Texts.T("WSL 安装未完成。请检查虚拟化和 Windows 更新。","WSL setup did not finish. Check virtualization and Windows Update."));
            }
        }
        static string DistroLocation(string distro) {
            using(var key=Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Lxss")) {
                if(key!=null) foreach(string id in key.GetSubKeyNames())
                using(var item=key.OpenSubKey(id)) {
                    if(item!=null && string.Equals((string)item.GetValue("DistributionName"),distro,StringComparison.OrdinalIgnoreCase)) {
                        string path=(string)item.GetValue("BasePath")??"";
                        if(path.StartsWith(@"\\?\")) path=path.Substring(4);
                        return path.TrimEnd('\\');
                    }
                }
            }
            return null;
        }
        public void PreparePrivate(string project,string home,Action<string> status) {
            if(!root || name!=project || !Regex.IsMatch(project,@"\Abiogpt-[0-9a-f]{16}\z"))
                throw new InvalidOperationException("Invalid private WSL name.");
            var location=Path.Combine(home,"Linux");
            if(DistroLocation(name)==null) {
                if(Directory.Exists(location))
                    throw new IOException(Texts.T("保留的 Linux 磁盘未注册，请先恢复原 WSL 环境。","Existing Linux disk is not registered. Restore the original WSL environment."));
                string help=Shell.Run(Shell.Wsl,DirectoryPath,new[]{"--help"},12,true,Encoding.Unicode);
                if(!help.Contains("--location") || !help.Contains("--name") || !help.Contains("--no-launch"))
                    throw new IOException(Texts.T("请先更新 WSL，或选择现有 Docker。","Update WSL or select an existing Docker environment."));
                status(Texts.T("正在下载独立的 Ubuntu 24.04…","Downloading a separate Ubuntu 24.04…"));
                Shell.Run(Shell.Wsl,DirectoryPath,new[]{"--install","Ubuntu-24.04","--name",name,
                    "--version","2","--location",location,"--no-launch"},2700,encoding:Encoding.Unicode);
            }
            if(!String.Equals(location,DistroLocation(name),StringComparison.OrdinalIgnoreCase))
                throw new IOException("Private WSL storage does not match. No packages were installed.");
            if(!Online()) {
                status(Texts.T("正在专用 Ubuntu 中准备 Docker…","Preparing Docker in BioGPT's Ubuntu…"));
                Shell.Run(Shell.Wsl,DirectoryPath,Wsl("/bin/bash","./desktop-runtime.sh",name),1800);
            }
        }
        public void Connect(Action<string> status) {
            if(!Online()) {
                if(Windows && File.Exists(Shell.DockerExe)) {
                    status(Texts.T("正在等待 Docker Desktop 启动…","Starting Docker Desktop…"));
                    string exe=Path.Combine(Shell.DockerRoot,"Docker Desktop.exe");
                    if(File.Exists(exe)) Process.Start(new ProcessStartInfo(exe){UseShellExecute=true});
                } else if(!Windows && !root) {
                    // Existing native WSL install: only start the already installed unit.
                    // Do not apt install, edit the daemon, or change the default distro.
                    status(Texts.T("正在唤醒 WSL 中的 Docker 服务…","Starting the existing Docker service in WSL…"));
                    Shell.Run(Shell.Wsl,DirectoryPath,new[]{"-d",name,"-u","root","--exec","/usr/sbin/service","docker","start"},60,true);
                }
                DateTime deadline=DateTime.UtcNow.AddSeconds(Windows?180:35);
                while(!Online()) {
                    if(DateTime.UtcNow>deadline)
                        throw new IOException(Texts.T("未连接到所选 Linux Docker。请启动服务或完成 Docker Desktop 的首次设置后重试。","Linux Docker unavailable. Start the selected engine or finish setting up Docker Desktop, then retry."));
                    Thread.Sleep(1800);
                }
            }
            if(!Docker(15,"compose","up","--help").Contains("--wait-timeout"))
                throw new IOException(Texts.T("请更新 Docker Compose。","Update Docker Compose to a version supporting --wait-timeout."));
        }
        internal string LocalPath(string path) {
            return Windows ? path : "/mnt/"+Char.ToLowerInvariant(path[0])+path.Substring(2).Replace('\\','/');
        }
        public void Helpers(bool prepare, bool folders, int port) {
            var args=new List<string>{"-NoProfile","-STA","-NonInteractive","-ExecutionPolicy","Bypass","-File"};
            if(folders && !Windows) {
                var script=Path.Combine(DirectoryPath,@"scripts\windows-folders.ps1");
                Shell.Run(Shell.Powershell,DirectoryPath,args.Concat(new[]{script,"-Workspace",DirectoryPath,
                    "-Distribution",name,"-Mode",prepare?"Prepare":"Start"}).ToArray(),120);
            }
            if(!prepare) {
                var script=Path.Combine(DirectoryPath,@"scripts\start-file-watch.ps1");
                Shell.Run(Shell.Powershell,DirectoryPath,args.Concat(new[]{script,"-Workspace",DirectoryPath,
                    "-Api","http://localhost:"+port}).ToArray(),30);
            }
        }
        public void KeepAwake(string project,string id) {
            if(Windows || !Regex.IsMatch(id,"^[a-f0-9]{12,64}$")) return;
            var args=Wsl("/usr/bin/flock","-n","/tmp/"+project+".biogpt.lock",
                "/usr/bin/docker","--host","unix:///var/run/docker.sock","wait",id);
            // Create this one long-lived helper via the Windows shell. A
            // CreateNoWindow child can keep the launching PowerShell pipeline
            // alive even after BioGPT.exe drops its own handles. Use only the
            // system WSL executable and explicit exec arguments, never cmd.
            var start=new ProcessStartInfo(Shell.Wsl,String.Join(" ",args.Select(Shell.Quote))) {
                UseShellExecute=true,WindowStyle=ProcessWindowStyle.Hidden,WorkingDirectory=DirectoryPath
            };
            using(Process.Start(start)) {}
        }
    }
}


