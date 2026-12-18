using System.Runtime.InteropServices;
using NavDeck.Core;

namespace NavDeck.App.Tray;

/// <summary>Turns <see cref="TrayLamp"/> pixels into an HICON at the tray's size for the
/// current DPI (16 px at 100 %, 24 at 150 %, 32 at 200 %).</summary>
internal static partial class NativeIcon
{
    public static int TraySize()
    {
        var dpi = GetDpiForSystem();
        var n = GetSystemMetricsForDpi(49 /* SM_CXSMICON */, dpi);
        return n > 0 ? n : 16;
    }

    public static System.Drawing.Icon Lamp(string state)
    {
        var size = TraySize();
        var px = TrayLamp.Render(size, state);
        var bmi = new BITMAPINFOHEADER
        {
            biSize = (uint)Marshal.SizeOf<BITMAPINFOHEADER>(),
            biWidth = size,
            biHeight = -size, // top-down
            biPlanes = 1,
            biBitCount = 32,
        };
        var color = CreateDIBSection(IntPtr.Zero, ref bmi, 0, out var bits, IntPtr.Zero, 0);
        Marshal.Copy(px, 0, bits, px.Length);
        var mask = CreateBitmap(size, size, 1, 1, IntPtr.Zero);
        var info = new ICONINFO { fIcon = 1, hbmColor = color, hbmMask = mask };
        var h = CreateIconIndirect(ref info);
        DeleteObject(color);
        DeleteObject(mask);
        // Icon.FromHandle does not own the handle: clone it so the HICON can go now
        using var tmp = System.Drawing.Icon.FromHandle(h);
        var icon = (System.Drawing.Icon)tmp.Clone();
        DestroyIcon(h);
        return icon;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct BITMAPINFOHEADER
    {
        public uint biSize;
        public int biWidth, biHeight;
        public ushort biPlanes, biBitCount;
        public uint biCompression, biSizeImage;
        public int biXPelsPerMeter, biYPelsPerMeter;
        public uint biClrUsed, biClrImportant;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct ICONINFO
    {
        public int fIcon;
        public int xHotspot, yHotspot;
        public IntPtr hbmMask, hbmColor;
    }

    [LibraryImport("user32.dll")] private static partial uint GetDpiForSystem();
    [LibraryImport("user32.dll")] private static partial int GetSystemMetricsForDpi(int index, uint dpi);
    [LibraryImport("gdi32.dll")] private static partial IntPtr CreateDIBSection(IntPtr hdc, ref BITMAPINFOHEADER bmi, uint usage, out IntPtr bits, IntPtr section, uint offset);
    [LibraryImport("gdi32.dll")] private static partial IntPtr CreateBitmap(int w, int h, uint planes, uint bpp, IntPtr bits);
    [LibraryImport("gdi32.dll")] [return: MarshalAs(UnmanagedType.Bool)] private static partial bool DeleteObject(IntPtr h);
    [LibraryImport("user32.dll")] private static partial IntPtr CreateIconIndirect(ref ICONINFO info);
    [LibraryImport("user32.dll")] [return: MarshalAs(UnmanagedType.Bool)] private static partial bool DestroyIcon(IntPtr h);

    [LibraryImport("user32.dll")] [return: MarshalAs(UnmanagedType.Bool)] public static partial bool GetCursorPos(out POINT p);

    [StructLayout(LayoutKind.Sequential)]
    public struct POINT { public int X, Y; }
}
