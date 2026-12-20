using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.IO;

// Generate an original multi-resolution shell icon at build time.
class IconBuilder {
    static void Main(string[] args) {
        int[] sizes = { 16, 24, 32, 48, 64, 128, 256 };
        using (var f = new BinaryWriter(File.Create(args[0]))) {
            f.Write((short)0); f.Write((short)1); f.Write((short)sizes.Length);
            int offset = 6 + sizes.Length * 16;
            foreach (int size in sizes) using (var bmp = new Bitmap(size,size))
            using (var g=Graphics.FromImage(bmp)) using(var ms=new MemoryStream()) {
                g.SmoothingMode=SmoothingMode.AntiAlias;
                g.ScaleTransform(size/64f,size/64f);
                var outline=new GraphicsPath();
                outline.AddArc(1,1,26,26,180,90); outline.AddArc(37,1,26,26,270,90);
                outline.AddArc(37,37,26,26,0,90); outline.AddArc(1,37,26,26,90,90); outline.CloseFigure();
                g.FillPath(new LinearGradientBrush(new Rectangle(0,0,64,64),Color.FromArgb(34,100,234),Color.FromArgb(15,37,88),65f),outline);
                var white=new Pen(Color.White,5.7f) {StartCap=LineCap.Round,EndCap=LineCap.Round};
                var mint=new Pen(Color.FromArgb(98,239,209),5.7f) {StartCap=LineCap.Round,EndCap=LineCap.Round};
                g.DrawBezier(white,18,13,18,34,46,30,46,51);
                g.DrawBezier(mint,46,13,46,34,18,30,18,51);
                g.DrawLine(white,20,16,36,16); g.DrawLine(mint,21,48,36,48);
                bmp.Save(ms,ImageFormat.Png);
                f.Write((byte)size); f.Write((byte)size); f.Write((short)0);
                f.Write((short)1); f.Write((short)32); f.Write((int)ms.Length); f.Write(offset);
                var pos=f.BaseStream.Position; f.Seek(offset,SeekOrigin.Begin); f.Write(ms.ToArray());
                f.Seek((int)pos,SeekOrigin.Begin); offset+=(int)ms.Length;
            }
        }
    }
}
