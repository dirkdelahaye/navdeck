namespace NavDeck.Core;

/// <summary>
/// Where things are on the deck screen, in deck pixels (before zoom): a port of
/// <c>deckrender.Geometry</c> (itself a port of the deck app's <c>DeckView</c>). The app draws
/// the deck with deckrender.py through the host; it needs this only to turn a click on the
/// picture into a key, the light, the speaker or the sun. <c>deck_geometry.json</c>, written
/// from Python by apps/windows/tools/deck_geometry.py, keeps the two in step.
/// </summary>
public sealed record DeckGeometry(int Width, int Height, int Rows, int Cols)
{
    public const double Key = 72, Gap = 18, Margin = 8, LightStrip = 40;
    public const double LightH = 20, BannerHeight = 30;
    public const double StripIcon = 22, StripIconStep = 46, StripIconBottom = 19;
    public const int MinBright = 10, DefaultVolume = 60;
    public const int StripKinds = 2; // 0 speaker (volume), 1 sun (brightness)

    public static readonly (int W, int H) DefaultScreen = (480, 272);

    public static double KeyX(int col) => Margin + col * (Key + Gap);

    public static double KeyY(int row) => Margin + row * (Key + Gap);

    public double GridW => Margin + Cols * (Key + Gap) - Gap;

    public double GridH => 2 * Margin + Rows * (Key + Gap) - Gap;

    // the strip right of the grid is LightStrip design units wide, scaled like the keys
    public double Scale => Math.Min(Width / (GridW + LightStrip), Height / GridH);

    public (double L, double T, double R, double B) KeyBox(int row, int col)
    {
        var s = Scale;
        double x = KeyX(col), y = KeyY(row);
        return (x * s, y * s, (x + Key) * s, (y + Key) * s);
    }

    /// <summary>The grid cell under (x, y), or null (gaps count as no cell).</summary>
    public (int Row, int Col)? CellAt(double x, double y)
    {
        var s = Scale;
        double dx = x / s, dy = y / s;
        for (var r = 0; r < Rows; r++)
        for (var c = 0; c < Cols; c++)
            if (KeyX(c) <= dx && dx <= KeyX(c) + Key && KeyY(r) <= dy && dy <= KeyY(r) + Key)
                return (r, c);
        return null;
    }

    public double LightCx => (GridW * Scale + Width) / 2;

    public double LightTop => KeyY(0) * Scale;

    public bool InLight(double x, double y) => x >= GridW * Scale && y <= LightTop + (LightH + 12) * Scale;

    // speaker and sun, stacked in the bottom-right corner (sun's level text on the last row's bottom edge)
    public double StripIconCy(int i) =>
        (GridH - Margin) * Scale - (StripIconBottom + (StripKinds - 1 - i) * StripIconStep) * Scale;

    /// <summary>0 = speaker, 1 = sun, -1 = neither.</summary>
    public int StripIconAt(double x, double y)
    {
        if (x < GridW * Scale) return -1;
        for (var i = 0; i < StripKinds; i++)
            if (Math.Abs(y - StripIconCy(i)) <= StripIconStep * Scale / 2) return i;
        return -1;
    }

    /// <summary>The speaker's/sun's fly-out panel: over the grid's last column.</summary>
    public (double L, double T, double R, double B) StripFader()
    {
        var s = Scale;
        return (KeyX(Cols - 1) * s, LightTop, (KeyX(Cols - 1) + Key) * s, (GridH - Margin) * s);
    }

    /// <summary>A dimmer key's fly-out panel: over the key's own column.</summary>
    public (double L, double T, double R, double B) DimmerFader(int col)
    {
        var s = Scale;
        return (KeyX(col) * s, LightTop, (KeyX(col) + Key) * s, (GridH - Margin) * s);
    }

    public bool InBanner(double y) => y <= BannerHeight * Scale;

    /// <summary>A press this long is a hold (Gesture.HOLD_MS on the deck).</summary>
    public const int HoldMs = 500;

    /// <summary>The bar under a held key shows after this (Gesture.FEEDBACK_MS).</summary>
    public const int HoldFeedbackMs = 120;

    /// <summary>
    /// The confirm overlay's cells for a key at (keyRow, keyCol): the middle row, centred: the
    /// key's icon, cancel, ok (-1 = not shown); ok never on the asking key. A port of
    /// <c>deckrender.confirm_cells</c> / the deck's <c>Gesture.confirmCells</c>.
    /// </summary>
    public static (int Row, int Icon, int Cancel, int Ok) ConfirmCells(int rows, int cols, int keyRow, int keyCol)
    {
        var row = rows / 2;
        int icon = -1, cancel = -1, ok;
        if (cols >= 3)
        {
            var c0 = (cols - 3) / 2;
            (icon, cancel, ok) = (c0, c0 + 1, c0 + 2);
        }
        else if (cols == 2)
        {
            (cancel, ok) = (0, 1);
        }
        else
        {
            ok = 0;
        }
        if (row == keyRow && ok == keyCol && cancel >= 0) (ok, cancel) = (cancel, ok);
        return (row, icon, cancel, ok);
    }
}
