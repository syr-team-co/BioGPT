// Standalone WinExe: a hidden console must not own (or hide) the shell dialog.
// No parameters; the selected path is returned only over the launcher's pipe.
using System;
using System.Runtime.InteropServices;
using System.Text;

internal static class BioGPTFolderPicker
{
    [ComImport, Guid("DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7")]
    private class FileOpenDialog { }

    // Prefix of the Windows SDK IFileDialog vtable up through GetResult.
    [ComImport, Guid("42F85136-DB7E-439C-85F1-E4075D135FC8"),
     InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IFileDialog
    {
        [PreserveSig] int Show(IntPtr owner);
        void SetFileTypes(uint count, IntPtr types);
        void SetFileTypeIndex(uint index);
        void GetFileTypeIndex(out uint index);
        void Advise(IntPtr events, out uint cookie);
        void Unadvise(uint cookie);
        void SetOptions(uint options);
        void GetOptions(out uint options);
        void SetDefaultFolder(IShellItem item);
        void SetFolder(IShellItem item);
        void GetFolder(out IShellItem item);
        void GetCurrentSelection(out IShellItem item);
        void SetFileName([MarshalAs(UnmanagedType.LPWStr)] string name);
        void GetFileName(out IntPtr name);
        void SetTitle([MarshalAs(UnmanagedType.LPWStr)] string title);
        void SetOkButtonLabel([MarshalAs(UnmanagedType.LPWStr)] string text);
        void SetFileNameLabel([MarshalAs(UnmanagedType.LPWStr)] string text);
        void GetResult(out IShellItem item);
    }

    [ComImport, Guid("43826D1E-E718-42EE-BC55-A1E261C37BFE"),
     InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IShellItem
    {
        void BindToHandler(IntPtr context, ref Guid handler, ref Guid iid, out IntPtr result);
        void GetParent(out IShellItem item);
        void GetDisplayName(uint form, [MarshalAs(UnmanagedType.LPWStr)] out string name);
    }

    [STAThread]
    private static int Main()
    {
        try
        {
            IFileDialog dialog = (IFileDialog)new FileOpenDialog();
            const uint PickFolders = 0x20, FileSystem = 0x40, PathMustExist = 0x800;
            const uint NoChangeDir = 0x8, NoTestFile = 0x10000, NoLinks = 0x100000, NoRecent = 0x2000000;
            uint options;
            dialog.GetOptions(out options);
            dialog.SetOptions(options | PickFolders | FileSystem | PathMustExist | NoChangeDir | NoTestFile | NoLinks | NoRecent);
            dialog.SetTitle("BioGPT - Choose a data folder to share read-only");
            dialog.SetOkButtonLabel("Open read-only");
            int result = dialog.Show(IntPtr.Zero);
            if (result == unchecked((int)0x800704C7)) return 2; // Cancel
            Marshal.ThrowExceptionForHR(result);
            IShellItem selected;
            dialog.GetResult(out selected);
            string path;
            selected.GetDisplayName(0x80058000, out path);
            Console.WriteLine(Convert.ToBase64String(Encoding.UTF8.GetBytes(path)));
            return 0;
        }
        catch (Exception) { return 1; }
    }
}
