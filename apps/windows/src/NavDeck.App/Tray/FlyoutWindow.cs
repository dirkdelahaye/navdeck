using System.ComponentModel;
using Microsoft.UI;
using Microsoft.UI.Windowing;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using NavDeck.Core;

namespace NavDeck.App.Tray;

/// <summary>
/// The left-click flyout (Tray board): status with pill, the problem InfoBar, four rows (deck,
/// Home Assistant, power, layout), two quick tiles (layouts, notifications)
/// and a footer (open, settings, quit). A borderless Acrylic window above the tray that
/// hides when it loses focus. M3 adds the mini deck.
/// </summary>
public sealed class FlyoutWindow : Window
{
    private const int WidthDip = 360;
    private readonly AppState _state;
    private readonly TrayService _tray;
    private readonly StackPanel _root = new() { Spacing = 12, Padding = new Thickness(16, 16, 16, 12) };
    private readonly Grid _rows = new() { ColumnSpacing = 8, RowSpacing = 4 };
    private readonly Grid _tiles = new() { ColumnSpacing = 8, RowSpacing = 8 };
    private readonly Grid _footer = new() { ColumnSpacing = 4, Padding = new Thickness(12, 4, 8, 4) };
    private readonly Border _content = new();
    private long _shownAt;
    private readonly DeckMirror _mini = new() { HorizontalAlignment = HorizontalAlignment.Center };

    public FlyoutWindow(AppState state, TrayService tray)
    {
        _state = state;
        _tray = tray;
        Title = "NavDeck tray";
        SystemBackdrop = new DesktopAcrylicBackdrop();
        _mini.SetWidth(310);
        ExtendsContentIntoTitleBar = true;
        var p = OverlappedPresenter.CreateForDialog();
        p.IsResizable = false;
        p.IsMaximizable = p.IsMinimizable = false;
        p.IsAlwaysOnTop = true;
        p.SetBorderAndTitleBar(true, false);
        AppWindow.SetPresenter(p);
        AppWindow.IsShownInSwitchers = false;
        var outer = new Grid();
        outer.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        outer.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        outer.Children.Add(_root);
        var foot = new Border
        {
            Child = _footer,
            BorderThickness = new Thickness(0, 1, 0, 0),
            BorderBrush = (Brush)Application.Current.Resources["CardStrokeColorDefaultBrush"],
            Background = (Brush)Application.Current.Resources["LayerOnAcrylicFillColorDefaultBrush"],
        };
        Grid.SetRow(foot, 1);
        outer.Children.Add(foot);
        _content.Child = outer;
        Content = _content;
        Activated += (_, e) =>
        {
            // a click elsewhere closes it (not the deactivation that can come with showing it)
            if (e.WindowActivationState == WindowActivationState.Deactivated &&
                Environment.TickCount64 - _shownAt > 400) Hide();
        };
        // the content grows after the window is placed (the mini deck's picture arrives, a
        // problem bar opens): follow it, or the tiles and the footer get cut off at the bottom
        _root.SizeChanged += (_, _) => FitHeight();
        _state.PropertyChanged += OnState;
        Strings.LanguageChanged += () => DispatcherQueue.TryEnqueue(Render);
        Render();
    }

    public bool IsOpen => AppWindow.IsVisible;

    public void Hide() => AppWindow.Hide();

    public void ShowNearCursor()
    {
        Render();
        _ = _mini.RefreshAsync();
        NativeIcon.GetCursorPos(out var cur);
        var area = DisplayArea.GetFromPoint(new Windows.Graphics.PointInt32(cur.X, cur.Y), DisplayAreaFallback.Nearest);
        var scale = (_content.XamlRoot?.RasterizationScale) ?? GetScale(area);
        var w = (int)(WidthDip * scale);
        _content.Measure(new Windows.Foundation.Size(WidthDip, double.PositiveInfinity));
        var h = (int)Math.Ceiling((_content.DesiredSize.Height + 2) * scale);
        if (h < 200) h = (int)(520 * scale);
        var wa = area.WorkArea;
        var x = Math.Clamp(cur.X - w / 2, wa.X + 12, wa.X + wa.Width - w - 12);
        var y = wa.Y + wa.Height - h - 12;
        AppWindow.MoveAndResize(new Windows.Graphics.RectInt32(x, y, w, h));
        _shownAt = Environment.TickCount64;
        AppWindow.Show();
        Activate();
        DispatcherQueue.TryEnqueue(FitHeight);
    }

    /// <summary>Resize to the content's height, keeping the bottom edge where it is (above the
    /// taskbar).</summary>
    private void FitHeight()
    {
        if (!IsOpen || _content.XamlRoot is null) return;
        var scale = _content.XamlRoot.RasterizationScale;
        _content.Measure(new Windows.Foundation.Size(WidthDip, double.PositiveInfinity));
        // The window's size includes its border; the content only gets the client area. Size
        // for the client, or the footer ("Open NavDeck") ends up just below the visible edge.
        var size = AppWindow.Size;
        var frame = Math.Max(0, size.Height - AppWindow.ClientSize.Height);
        var h = (int)Math.Ceiling((_content.DesiredSize.Height + 2) * scale) + frame;
        var pos = AppWindow.Position;
        if (h < 100 || Math.Abs(h - size.Height) < 2) return;
        var bottom = pos.Y + size.Height;
        AppWindow.MoveAndResize(new Windows.Graphics.RectInt32(pos.X, bottom - h, size.Width, h));
    }

    private static double GetScale(DisplayArea area) => 1.0;

    private void OnState(object? s, PropertyChangedEventArgs e)
    {
        if (IsOpen && e.PropertyName is nameof(AppState.Snapshot) or nameof(AppState.Headline) or nameof(AppState.Settings))
            Render();
    }

    private static Brush Res(string k) => (Brush)Application.Current.Resources[k];

    private void Render()
    {
        var (state, title, detail) = _state.Headline;
        var snap = _state.Snapshot;
        _root.Children.Clear();

        // header: lamp, name, pill, open
        var head = new Grid { ColumnSpacing = 10 };
        foreach (var w in new[] { GridLength.Auto, GridLength.Auto, GridLength.Auto, new GridLength(1, GridUnitType.Star), GridLength.Auto })
            head.ColumnDefinitions.Add(new ColumnDefinition { Width = w });
        var lamp = new Image { Width = 20, Height = 20, Source = LampImage(state) };
        var name = new TextBlock { Text = "NavDeck", FontWeight = Microsoft.UI.Text.FontWeights.SemiBold, VerticalAlignment = VerticalAlignment.Center };
        Grid.SetColumn(name, 1);
        var (bg, fg, key) = state switch
        {
            "green" => ("TdOkBg", "TdOk", "app_ok"),
            "amber" when _state.Snapshot.Booting => ("TdWarnBg", "TdWarn", "app_booting"),
            "amber" => ("TdWarnBg", "TdWarn", "app_attention"),
            _ => ("TdBadBg", "TdBad", "app_not_connected"),
        };
        var pillBox = new Border
        {
            CornerRadius = new CornerRadius(10), Padding = new Thickness(8, 1, 8, 1),
            VerticalAlignment = VerticalAlignment.Center, Background = Res(bg),
            Child = new TextBlock { Text = Strings.Tr(key), Foreground = Res(fg), FontSize = 12, FontWeight = Microsoft.UI.Text.FontWeights.SemiBold },
        };
        Grid.SetColumn(pillBox, 2);
        var open = IconButton("", Strings.Tr("app_open"), () => { Hide(); App.Current.ShowWindow(); });
        Grid.SetColumn(open, 4);
        head.Children.Add(lamp);
        head.Children.Add(name);
        head.Children.Add(pillBox);
        head.Children.Add(open);
        _root.Children.Add(head);

        // a problem: what happens + what to do
        if (state != "green")
        {
            _root.Children.Add(new InfoBar
            {
                IsClosable = false,
                IsOpen = true,
                Severity = state == "amber" ? InfoBarSeverity.Warning : InfoBarSeverity.Error,
                Title = title,
                Message = detail,
                ActionButton = snap.TokenProblem
                    ? new Button { Content = Strings.Tr("app_replace_token"), Command = new Command(() => { Hide(); App.Current.ShowWindow("settings"); }) }
                    : null,
            });
        }

        // the deck this is about: the connected one (one cable, several decks), else the first
        var d = snap.Decks.FirstOrDefault(x => x.Link) ?? snap.Decks.FirstOrDefault(x => !x.Disabled)
            ?? snap.Decks.FirstOrDefault();

        // the mini deck (same picture as the Overview's mirror)
        if (d is { Link: true })
        {
            _mini.Deck = d.Name;
            _root.Children.Add(_mini);
        }

        // rows
        _rows.Children.Clear();
        _rows.RowDefinitions.Clear();
        _rows.ColumnDefinitions.Clear();
        _rows.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(110) });
        _rows.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        var haText = (d?.Ha ?? snap.Raw?["ha"]?.ToString()) switch
        {
            "ok" => Strings.Tr("app_ha_ok"),
            "down" => Strings.Tr("app_ha_down"),
            "auth" => Strings.Tr("app_ha_auth"),
            null => "—",
            _ => Strings.Tr("app_ha_off"),
        };
        var rows = new List<(string, string)>
        {
            (Strings.Tr("app_row_deck"), d is null ? "—" : $"{d.DisplayName} · {(d.Link ? Strings.Tr("app_ok") : Strings.Tr(d.Booting ? "app_booting" : d.Health == DeckHealth.Asleep ? "app_asleep" : "app_not_connected"))}"),
            (Strings.Tr("app_row_ha"), haText),
            (Strings.Tr("app_row_power"), d?.BatteryLevel is { } lv ? Strings.Tr(d.OnBattery == true ? "pw_battery" : "pw_usb", ("level", $"{lv} %")) : "—"),
            (Strings.Tr("app_row_layout"), d?.Layout ?? "—"),
        };
        for (var i = 0; i < rows.Count; i++)
        {
            _rows.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            var k = new TextBlock { Text = rows[i].Item1, Foreground = Res("TextFillColorSecondaryBrush"), FontSize = 13 };
            var v = new TextBlock { Text = rows[i].Item2, FontSize = 13, TextTrimming = TextTrimming.CharacterEllipsis };
            Grid.SetRow(k, i);
            Grid.SetRow(v, i);
            Grid.SetColumn(v, 1);
            _rows.Children.Add(k);
            _rows.Children.Add(v);
        }
        _root.Children.Add(_rows);

        // quick tiles
        _tiles.Children.Clear();
        _tiles.ColumnDefinitions.Clear();
        _tiles.RowDefinitions.Clear();
        _tiles.ColumnDefinitions.Add(new ColumnDefinition());
        _tiles.ColumnDefinitions.Add(new ColumnDefinition());
        _tiles.RowDefinitions.Add(new RowDefinition());
        var notify = _state.Settings?["notify"]?.GetValue<string>() ?? "problems";
        // J28: no "Wake screen" (standby turns USB off, so it can't reach a sleeping deck);
        // No "Reconnect" either (the user's call: it reconnects by itself; the main window
        // still has it for the rare case). Two tiles, one row.
        AddTile(0, 0, "", Strings.Tr("app_nav_layouts"), d?.Layout ?? "", false, () => { Hide(); App.Current.ShowWindow("layouts"); });
        AddTile(0, 1, "", Strings.Tr("app_notify_tile"),
            Strings.Tr(notify switch { "off" => "app_notify_off", "all" => "app_notify_all", _ => "app_notify_problems" }),
            notify != "off", () => _ = _state.PutSettingsAsync(new { notify = notify == "off" ? "problems" : "off" }));
        _root.Children.Add(_tiles);

        // footer
        _footer.Children.Clear();
        _footer.ColumnDefinitions.Clear();
        _footer.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        _footer.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        _footer.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        var link = new HyperlinkButton { Content = Strings.Tr("app_open"), Padding = new Thickness(4, 4, 4, 4) };
        link.Click += (_, _) => { Hide(); App.Current.ShowWindow(); };
        _footer.Children.Add(link);
        var settingsBtn = IconButton("", Strings.Tr("app_nav_settings"), () => { Hide(); App.Current.ShowWindow("settings"); });
        Grid.SetColumn(settingsBtn, 1);
        _footer.Children.Add(settingsBtn);
        var quitBtn = IconButton("", Strings.Tr("app_quit"), () => App.Current.Quit());
        Grid.SetColumn(quitBtn, 2);
        _footer.Children.Add(quitBtn);
    }

    private void AddTile(int row, int col, string glyph, string text, string sub, bool on, Action run)
    {
        var sp = new StackPanel { Spacing = 2, HorizontalAlignment = HorizontalAlignment.Left };
        sp.Children.Add(new FontIcon { Glyph = glyph, FontSize = 16, HorizontalAlignment = HorizontalAlignment.Left });
        var t = new TextBlock { FontSize = 12, LineHeight = 16, TextWrapping = TextWrapping.NoWrap, TextTrimming = TextTrimming.CharacterEllipsis };
        t.Inlines.Add(new Microsoft.UI.Xaml.Documents.Run { Text = text });
        t.Inlines.Add(new Microsoft.UI.Xaml.Documents.LineBreak());
        var subRun = new Microsoft.UI.Xaml.Documents.Run { Text = sub };
        if (!on) subRun.Foreground = Res("TextFillColorSecondaryBrush");
        t.Inlines.Add(subRun);
        sp.Children.Add(t);
        var b = new Button
        {
            Content = sp,
            Height = 64,
            HorizontalAlignment = HorizontalAlignment.Stretch,
            HorizontalContentAlignment = HorizontalAlignment.Left,
            Padding = new Thickness(12, 5, 12, 5),
            Command = new Command(run),
        };
        if (on) b.Style = (Style)Application.Current.Resources["AccentButtonStyle"];
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(b, $"{text}: {sub}");
        Grid.SetRow(b, row);
        Grid.SetColumn(b, col);
        _tiles.Children.Add(b);
    }

    private static Button IconButton(string glyph, string label, Action run)
    {
        var b = new Button
        {
            Content = new FontIcon { Glyph = glyph, FontSize = 16 },
            Width = 32,
            Height = 32,
            Padding = new Thickness(0),
            Background = new SolidColorBrush(Colors.Transparent),
            BorderThickness = new Thickness(0),
            Command = new Command(run),
        };
        ToolTipService.SetToolTip(b, label);
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(b, label);
        return b;
    }

    private static ImageSource LampImage(string state)
    {
        const int size = 40;
        var px = TrayLamp.Render(size, state, premultiplied: true);
        var bmp = new Microsoft.UI.Xaml.Media.Imaging.WriteableBitmap(size, size);
        using (var s = System.Runtime.InteropServices.WindowsRuntime.WindowsRuntimeBufferExtensions.AsStream(bmp.PixelBuffer))
            s.Write(px, 0, px.Length);
        bmp.Invalidate();
        return bmp;
    }
}
