using System;
using System.IO;
using System.Linq;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Collections.Generic;
using System.Text.RegularExpressions;

namespace BioGPT {
    static class Package {
        public static string License {
            get {
                using(var reader=new StreamReader(Assembly.GetExecutingAssembly().GetManifestResourceStream("BioGPT.License")))
                    return reader.ReadToEnd();
            }
        }
        public static void Extract(string target,bool shortcutOnly=false) {
            using (var stream=Assembly.GetExecutingAssembly().GetManifestResourceStream("BioGPT.zip"))
            using (var sha=SHA256.Create()) {
                if (BitConverter.ToString(sha.ComputeHash(stream)).Replace("-","").ToLowerInvariant()!=Packed.Hash)
                    throw new InvalidDataException(Texts.T("安装包校验失败，请重新下载。","Damaged installer. Download a fresh copy."));
                stream.Position=0;
                using(var zip=new ZipArchive(stream,ZipArchiveMode.Read)) Unpack(zip, target, shortcutOnly);
            }
        }
        internal static void Unpack(ZipArchive zip, string target, bool shortcutOnly) {
            var names=new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            long total=0;
            foreach (var item in zip.Entries) {
                string s=item.FullName;
                if(!Regex.IsMatch(s,@"\A[\w.@-]+(/[\w.@-]+)*\z") ||
                    Regex.IsMatch(s,@"^(files|instance)(/|$)|(^|/)(\.{1,2}|\.env|\.git|node_modules)(/|$)",RegexOptions.IgnoreCase) ||
                    !names.Add(s) || item.Length > 128L*1024*1024 || (total+=item.Length)>256L*1024*1024)
                    throw new InvalidDataException("Invalid distribution entry.");
            }
            foreach(var needed in new[]{"BioGPT.exe","app.py","LICENSE",".env.example","docker-compose.yml",
                    "docker-compose.mapcore.yml","scripts/deployment_bootstrap.py","front_archive/dist/index.html"})
                if(!names.Contains(needed)) throw new InvalidDataException("Missing: "+needed);
            foreach(var item in zip.Entries) {
                if(target==null) {
                    using(var input=item.Open()) input.CopyTo(Stream.Null);
                    continue;
                }
                if(shortcutOnly && !new[]{"BioGPT.exe","LICENSE","THIRD_PARTY_NOTICES.md"}.Contains(item.FullName)) continue;
                string file=Path.Combine(target,item.FullName.Replace('/','\\'));
                Directory.CreateDirectory(Path.GetDirectoryName(file));
                using(var input=item.Open())
                using(var output=new FileStream(file,FileMode.CreateNew,FileAccess.Write,FileShare.None))
                    input.CopyTo(output);
            }
        }
    }
}
