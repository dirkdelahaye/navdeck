using Microsoft.UI;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;
using NavDeck.Core;

namespace NavDeck.App;

/// <summary>
/// A deck's screen in a dark bezel, drawn by deckrender.py through the host
/// (<c>GET /v1/render?deck=…</c>): the same code that draws the editor grid and the demo,
/// fed by the view the bridge is pushing to the deck. Refreshes every 2 s while it is on
/// screen, and only swaps the picture when it changed. A deck that isn't connected gets a
/// calm, static frame instead (<see cref="SetIdle"/>): the last picture dimmed, or an empty
/// screen, with one line of text; no polling until it links again.
/// </summary>
public sealed class DeckMirror : UserControl
{
    private readonly Image _image = new() { Stretch = Stretch.Uniform };
    private readonly Border _bezel;
    private readonly TextBlock _error = new()
    {
        TextWrapping = TextWrapping.Wrap, Foreground = new SolidColorBrush(Colors.LightGray),
        Margin = new Thickness(12), VerticalAlignment = VerticalAlignment.Center, FontSize = 12,
    };
    private readonly DispatcherTimer _timer = new() { Interval = TimeSpan.FromSeconds(2) };
    private readonly TextBlock _idle = new()
    {
        TextWrapping = TextWrapping.Wrap, TextAlignment = TextAlignment.Center, FontSize = 14,
        Foreground = new SolidColorBrush(Windows.UI.Color.FromArgb(255, 170, 174, 182)),
        HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center,
        Margin = new Thickness(16), Visibility = Visibility.Collapsed,
    };
    private byte[]? _last;
    private bool _busy;
    private string? _idleText;

    public DeckMirror()
    {
        var grid = new Grid();
        grid.Children.Add(_image);
        grid.Children.Add(_error);
        grid.Children.Add(_idle);
        _bezel = new Border
        {
            Background = new SolidColorBrush(Windows.UI.Color.FromArgb(255, 11, 11, 12)),
            BorderBrush = new SolidColorBrush(Windows.UI.Color.FromArgb(255, 42, 43, 47)),
            BorderThickness = new Thickness(1),
            CornerRadius = new CornerRadius(16),
            Padding = new Thickness(10),
            Child = new Border { CornerRadius = new CornerRadius(3), Child = grid, Background = new SolidColorBrush(Colors.Black) },
        };
        Content = _bezel;
        _timer.Tick += async (_, _) => await RefreshAsync();
        Loaded += async (_, _) =>
        {
            if (_idleText is not null) return;
            _timer.Start();
            await RefreshAsync();
        };
        Unloaded += (_, _) => _timer.Stop();
        AutomationProperties();
    }

    /// <summary>A fixed width; the height follows the deck's 480×272 screen plus the bezel,
    /// so layouts (the tray flyout) know the size before the first picture arrives.</summary>
    public void SetWidth(double w)
    {
        Width = w;
        Height = Math.Round((w - 22) * DeckGeometry.DefaultScreen.H / DeckGeometry.DefaultScreen.W + 22);
    }

    /// <summary>The deck's friendly name ("" = the first deck).</summary>
    public string Deck { get; set; } = "";

    /// <summary>True while it shows the live picture (not <see cref="SetIdle"/>).</summary>
    public bool IsLive => _idleText is null;

    /// <summary><paramref name="text"/> = the deck isn't connected: stop refreshing, dim the
    /// last picture and say so. <c>null</c> = live again: refresh now and every 2 s.</summary>
    public void SetIdle(string? text)
    {
        if (text == _idleText) return;
        var wasLive = _idleText is null;
        _idleText = text;
        _idle.Text = text ?? "";
        _idle.Visibility = text is null ? Visibility.Collapsed : Visibility.Visible;
        _image.Opacity = text is null ? 1 : 0.25;
        if (text is not null)
        {
            _timer.Stop();
            _error.Visibility = Visibility.Collapsed;
        }
        else if (!wasLive || !_timer.IsEnabled)
        {
            if (IsLoaded) { _timer.Start(); _ = RefreshAsync(); }
        }
    }

    /// <summary>Called after each successful refresh (the Overview's "updated" caption).</summary>
    public event Action? Refreshed;

    private void AutomationProperties() =>
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(this, Strings.Tr("app_mirror"));

    public async Task RefreshAsync()
    {
        var api = App.Current.State.Api;
        if (_busy || api is null || _idleText is not null) return;
        _busy = true;
        try
        {
            var scale = XamlRoot?.RasterizationScale ?? 1.0;
            var w = ActualWidth > 0 ? ActualWidth - 22 : 480;
            var zoom = Math.Clamp(Math.Round(w * scale / DeckGeometry.DefaultScreen.W * 4) / 4, 0.75, 3);
            var png = await api.GetBytesAsync(string.Create(System.Globalization.CultureInfo.InvariantCulture,
                $"render?deck={Uri.EscapeDataString(Deck)}&zoom={zoom:0.##}"));
            if (_idleText is not null) return; // went idle while this was on its way
            _error.Visibility = Visibility.Collapsed;
            if (_last is not null && png.AsSpan().SequenceEqual(_last))
            {
                Refreshed?.Invoke();
                return;
            }
            _last = png;
            var bmp = new BitmapImage();
            using var ms = new MemoryStream(png);
            await bmp.SetSourceAsync(ms.AsRandomAccessStream());
            _image.Source = bmp;
            Refreshed?.Invoke();
        }
        catch (HostApiException e)
        {
            _error.Text = Strings.Tr("app_no_mirror", ("error", e.Message));
            _error.Visibility = Visibility.Visible;
        }
        catch (HttpRequestException) { }
        catch (TaskCanceledException) { }
        finally
        {
            _busy = false;
        }
    }
}
