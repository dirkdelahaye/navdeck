using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Media.Imaging;
using Windows.Graphics.Imaging;
using Windows.Storage.Streams;

namespace NavDeck.App;

/// <summary><c>NavDeck.exe --snapshot file.png [--page x | --flyout]</c>: renders the window
/// (or the flyout) to a PNG from its own XAML tree, for docs and reviews. Works while the
/// screen is locked, unlike a screen capture.</summary>
internal static class SnapshotWriter
{
    public static async Task WriteAsync(UIElement root, string path)
    {
        try
        {
            var rtb = new RenderTargetBitmap();
            await rtb.RenderAsync(root);
            var pixels = await rtb.GetPixelsAsync();
            using var mem = new InMemoryRandomAccessStream();
            var enc = await BitmapEncoder.CreateAsync(BitmapEncoder.PngEncoderId, mem);
            var dpi = 96 * (root.XamlRoot?.RasterizationScale ?? 1);
            // Mica/Acrylic are transparent here: put the theme's window colour behind it
            var px = System.Runtime.InteropServices.WindowsRuntime.WindowsRuntimeBufferExtensions.ToArray(pixels);
            var dark = (root as FrameworkElement)?.ActualTheme == ElementTheme.Dark;
            byte bg = dark ? (byte)0x20 : (byte)0xF3;
            for (var i = 0; i < px.Length; i += 4)
            {
                var a = px[i + 3];
                for (var c = 0; c < 3; c++) px[i + c] = (byte)(px[i + c] + bg * (255 - a) / 255);
                px[i + 3] = 255;
            }
            enc.SetPixelData(BitmapPixelFormat.Bgra8, BitmapAlphaMode.Premultiplied,
                (uint)rtb.PixelWidth, (uint)rtb.PixelHeight, dpi, dpi, px);
            await enc.FlushAsync();
            mem.Seek(0);
            await using var file = File.Create(path);
            await mem.AsStreamForRead().CopyToAsync(file);
            Log.Info($"snapshot {rtb.PixelWidth}x{rtb.PixelHeight} -> {path}");
        }
        catch (Exception e)
        {
            Log.Error("snapshot " + e);
        }
    }
}
