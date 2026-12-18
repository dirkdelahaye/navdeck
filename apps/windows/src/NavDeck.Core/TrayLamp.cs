namespace NavDeck.Core;

/// <summary>
/// The tray icon: the deck's lamp on a dark housing ring, drawn per DPI as BGRA pixels
/// (Foundations board: a vector lamp at 16/20/24/32 px, with a shape cue — ✓ green, ▲ amber,
/// ● red — from 20 px up, so the state never depends on colour alone). Anti-aliased with
/// signed distance fields; no GDI+, testable.
/// </summary>
public static class TrayLamp
{
    public static readonly IReadOnlyDictionary<string, uint> Colors = new Dictionary<string, uint>
    {
        ["red"] = 0xFFFF4D4D, ["amber"] = 0xFFFFB020, ["green"] = 0xFF3DDC84,
    };

    private const uint Housing = 0xFF28292E;

    /// <summary>size×size pixels, BGRA, rows top-down; straight alpha (what a 32-bit icon
    /// wants) unless <paramref name="premultiplied"/>.</summary>
    public static byte[] Render(int size, string state, bool premultiplied = false)
    {
        var lamp = Colors.TryGetValue(state, out var c) ? c : Colors["red"];
        var px = new byte[size * size * 4];
        double s = size;
        double cx = s / 2, cy = s / 2;
        double rOuter = s / 2 - 0.5;
        double rLamp = rOuter * 0.74;
        bool cue = size >= 20;
        for (var y = 0; y < size; y++)
        for (var x = 0; x < size; x++)
        {
            double fx = x + 0.5, fy = y + 0.5;
            double d = Math.Sqrt((fx - cx) * (fx - cx) + (fy - cy) * (fy - cy));
            var col = Blend(0, Housing, Cover(d - rOuter));
            col = Blend(col, lamp, Cover(d - rLamp));
            // highlight
            double hx = cx - rLamp * 0.32, hy = cy - rLamp * 0.32;
            double dh = Math.Sqrt((fx - hx) * (fx - hx) + (fy - hy) * (fy - hy));
            col = Blend(col, 0x73FFFFFF, Cover(dh - rLamp * 0.3) * (cue ? 0 : 1));
            if (cue)
            {
                double cueD = state switch
                {
                    "green" => Check(fx, fy, cx, cy, rLamp),
                    "amber" => Triangle(fx, fy, cx, cy, rLamp),
                    _ => double.MaxValue,
                };
                col = Blend(col, 0xFF15161A, Cover(cueD));
            }
            var i = (y * size + x) * 4;
            byte a = (byte)(col >> 24);
            px[i + 0] = premultiplied ? Pre((byte)col, a) : (byte)col;
            px[i + 1] = premultiplied ? Pre((byte)(col >> 8), a) : (byte)(col >> 8);
            px[i + 2] = premultiplied ? Pre((byte)(col >> 16), a) : (byte)(col >> 16);
            px[i + 3] = a;
        }
        return px;
    }

    private static byte Pre(byte c, byte a) => (byte)((c * a + 127) / 255);

    /// <summary>Coverage of a pixel by a shape with signed distance d (negative = inside).</summary>
    private static double Cover(double d) => Math.Clamp(0.5 - d, 0, 1);

    private static uint Blend(uint under, uint over, double cover)
    {
        double oa = (over >> 24) / 255.0 * cover;
        if (oa <= 0) return under;
        double ua = (under >> 24) / 255.0;
        double a = oa + ua * (1 - oa);
        if (a <= 0) return 0;
        byte Ch(int sh) => (byte)Math.Round((((over >> sh) & 255) * oa + ((under >> sh) & 255) * ua * (1 - oa)) / a);
        return ((uint)Math.Round(a * 255) << 24) | ((uint)Ch(16) << 16) | ((uint)Ch(8) << 8) | Ch(0);
    }

    private static double Segment(double px, double py, double ax, double ay, double bx, double by)
    {
        double vx = bx - ax, vy = by - ay, wx = px - ax, wy = py - ay;
        double t = Math.Clamp((wx * vx + wy * vy) / (vx * vx + vy * vy), 0, 1);
        double dx = wx - vx * t, dy = wy - vy * t;
        return Math.Sqrt(dx * dx + dy * dy);
    }

    private static double Check(double x, double y, double cx, double cy, double r)
    {
        double w = r * 0.17;
        double d1 = Segment(x, y, cx - r * 0.45, cy + r * 0.02, cx - r * 0.12, cy + r * 0.36);
        double d2 = Segment(x, y, cx - r * 0.12, cy + r * 0.36, cx + r * 0.48, cy - r * 0.32);
        return Math.Min(d1, d2) - w;
    }

    private static double Triangle(double x, double y, double cx, double cy, double r)
    {
        // an exclamation mark: the ▲ cue reads at tray size better as "!" inside the lamp
        double w = r * 0.15;
        double bar = Segment(x, y, cx, cy - r * 0.5, cx, cy + r * 0.12) - w;
        double dot = Math.Sqrt((x - cx) * (x - cx) + (y - cy - r * 0.48) * (y - cy - r * 0.48)) - w * 1.15;
        return Math.Min(bar, dot);
    }
}
