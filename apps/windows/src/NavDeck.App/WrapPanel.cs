using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Windows.Foundation;

namespace NavDeck.App;

/// <summary>
/// Children left to right, on to the next line when the width runs out (WinUI has no
/// WrapPanel of its own). Used for rows of action buttons that must all stay visible.
/// </summary>
public sealed partial class WrapPanel : Panel
{
    public double HorizontalSpacing { get; set; } = 8;

    public double VerticalSpacing { get; set; } = 8;

    protected override Size MeasureOverride(Size available)
    {
        var child = new Size(available.Width, double.PositiveInfinity);
        foreach (var c in Children) c.Measure(child);
        var (w, h) = Layout(available.Width, arrange: false);
        return new Size(double.IsInfinity(available.Width) ? w : Math.Min(w, available.Width), h);
    }

    protected override Size ArrangeOverride(Size final)
    {
        Layout(final.Width, arrange: true);
        return final;
    }

    private (double W, double H) Layout(double width, bool arrange)
    {
        double x = 0, y = 0, line = 0, widest = 0;
        foreach (var c in Children)
        {
            if (c.Visibility == Visibility.Collapsed) continue;
            var d = c.DesiredSize;
            if (x > 0 && x + d.Width > width)
            {
                y += line + VerticalSpacing;
                x = line = 0;
            }
            if (arrange) c.Arrange(new Rect(x, y, Math.Min(d.Width, width), d.Height));
            x += d.Width + HorizontalSpacing;
            line = Math.Max(line, d.Height);
            widest = Math.Max(widest, x - HorizontalSpacing);
        }
        return (widest, line > 0 ? y + line : 0);
    }
}
