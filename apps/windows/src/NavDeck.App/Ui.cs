using Microsoft.UI.Text;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;

namespace NavDeck.App;

/// <summary>Small builders the code-built pages share (setup wizard, Add a deck).</summary>
internal static class Ui
{
    public static Style St(string key) => (Style)Application.Current.Resources[key];
    public static Brush Res(string key) => (Brush)Application.Current.Resources[key];

    public static TextBlock Text(string text, string? style = null, bool secondary = false, bool bold = false)
    {
        var t = new TextBlock { Text = text, TextWrapping = TextWrapping.Wrap };
        if (style is not null) t.Style = St(style);
        if (secondary) t.Foreground = Res("TextFillColorSecondaryBrush");
        if (bold) t.FontWeight = FontWeights.SemiBold;
        return t;
    }

    public static FontIcon Icon(string glyph, double size = 16, string? brush = null)
    {
        var i = new FontIcon { Glyph = glyph, FontSize = size };
        if (brush is not null) i.Foreground = Res(brush);
        return i;
    }

    public static StackPanel Row(double spacing, params UIElement[] children)
    {
        var sp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = spacing };
        foreach (var c in children) sp.Children.Add(c);
        return sp;
    }

    public static Border Card(UIElement child) => new() { Style = St("TdCard"), Child = child };

    /// <summary>Opens a web page in the user's browser.</summary>
    public static void OpenUrl(string url)
    {
        try { System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(url) { UseShellExecute = true }); }
        catch (Exception e) when (e is System.ComponentModel.Win32Exception or InvalidOperationException) { Log.Error("open " + url, e); }
    }

    public static HyperlinkButton Link(string text, string url)
    {
        var b = new HyperlinkButton { Content = text, Padding = new Thickness(0) };
        b.Click += (_, _) => OpenUrl(url);
        return b;
    }

    /// <summary>A status line: a glyph in the severity's colour, then the text.</summary>
    public static Grid Status(string severity, string text)
    {
        var (glyph, brush) = severity switch
        {
            "ok" => ("", "TdOk"),
            "warn" => ("", "TdWarn"),
            _ => ("", "TdBad"),
        };
        var t = Text(text, bold: true);
        t.VerticalAlignment = VerticalAlignment.Center;
        var icon = Icon(glyph, 16, brush);
        icon.VerticalAlignment = VerticalAlignment.Top;
        icon.Margin = new Thickness(0, 2, 0, 0);
        // a grid, not a horizontal StackPanel: the text wraps in the space that's left
        var g = new Grid { ColumnSpacing = 8 };
        g.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        g.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        g.Children.Add(icon);
        Grid.SetColumn(t, 1);
        g.Children.Add(t);
        return g;
    }
}
