using System.Text.Json.Nodes;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Navigation;
using NavDeck.Core;
using Windows.ApplicationModel.DataTransfer;

namespace NavDeck.App.Pages;

/// <summary>Activity: the bridge, host and tray-app logs with a level filter, search, follow,
/// copy and "open file" (instead of Notepad on a 5 MB file).</summary>
public sealed partial class ActivityPage : Page
{
    private readonly AppState _state = App.Current.State;
    private readonly DispatcherTimer _timer = new() { Interval = TimeSpan.FromSeconds(2) };
    private readonly DispatcherTimer _searchDelay = new() { Interval = TimeSpan.FromMilliseconds(300) };
    private bool _building;
    private string _path = "";
    private string _shownKey = "";

    public ActivityPage()
    {
        InitializeComponent();
        _timer.Tick += async (_, _) => { if (Follow.IsChecked == true) await LoadAsync(); };
        _searchDelay.Tick += async (_, _) => { _searchDelay.Stop(); await LoadAsync(); };
    }

    protected override void OnNavigatedTo(NavigationEventArgs e)
    {
        Strings.LanguageChanged += OnLanguage;
        Relabel();
        _timer.Start();
        _ = LoadAsync();
    }

    protected override void OnNavigatedFrom(NavigationEventArgs e)
    {
        Strings.LanguageChanged -= OnLanguage;
        _timer.Stop();
    }

    private void OnLanguage() => DispatcherQueue.TryEnqueue(Relabel);

    private void Relabel()
    {
        _building = true;
        Heading.Text = Strings.Tr("app_nav_activity");
        var name = LogName.SelectedIndex;
        LogName.Items.Clear();
        foreach (var (tag, key) in new[] { ("bridge", "app_log_name_bridge"), ("host", "app_log_name_host"), ("app", "app_log_name_app") })
            LogName.Items.Add(new ComboBoxItem { Tag = tag, Content = Strings.Tr(key) });
        LogName.SelectedIndex = Math.Max(0, name);
        var lvl = Level.SelectedIndex;
        Level.Items.Clear();
        foreach (var (tag, key) in new[] { ("", "app_log_level_all"), ("INFO", "app_log_level_info"), ("WARNING", "app_log_level_warn") })
            Level.Items.Add(new ComboBoxItem { Tag = tag, Content = Strings.Tr(key) });
        Level.SelectedIndex = lvl < 0 ? 1 : lvl;
        Search.PlaceholderText = Strings.Tr("app_log_search");
        Follow.Content = Strings.Tr("app_log_follow");
        Copy.Content = Strings.Tr("app_log_copy");
        OpenFile.Content = Strings.Tr("app_open_file");
        TestCamera.Content = Strings.Tr("app_test_camera");
        _building = false;
    }

    private static string TagOf(ComboBox c) => (c.SelectedItem as ComboBoxItem)?.Tag as string ?? "";

    private async Task LoadAsync()
    {
        if (_state.Api is null) return;
        var q = Uri.EscapeDataString(Search.Text ?? "");
        try
        {
            var res = await _state.Api.GetAsync($"logs?name={TagOf(LogName)}&lines=500&level={TagOf(Level)}&q={q}");
            _path = res?["path"]?.GetValue<string>() ?? "";
            var entries = res?["entries"]?.AsArray().OfType<JsonNode>().ToList() ?? [];
            var key = $"{TagOf(LogName)}|{TagOf(Level)}|{q}|{entries.Count}|{entries.LastOrDefault()?.ToJsonString()}";
            if (key == _shownKey) return;
            _shownKey = key;
            Lines.Items.Clear();
            foreach (var e in entries) Lines.Items.Add(Line(e));
            if (Follow.IsChecked == true && Lines.Items.Count > 0) Lines.ScrollIntoView(Lines.Items[^1]);
        }
        catch (Exception ex) when (ex is HostApiException or HttpRequestException) { }
    }

    private static TextBlock Line(JsonNode e)
    {
        var level = e["level"]?.GetValue<string>() ?? "";
        var fields = e["fields"]?.AsObject().Select(kv => $"{kv.Key}={kv.Value}") ?? [];
        var text = string.Join(" ", new[] { e["ts"]?.GetValue<string>() ?? "", level.PadRight(7), e["msg"]?.GetValue<string>() ?? "" }
            .Concat(fields)).Trim();
        var t = new TextBlock
        {
            Text = text, FontFamily = new FontFamily("Cascadia Mono, Consolas"), FontSize = 12,
            TextWrapping = TextWrapping.NoWrap, IsTextSelectionEnabled = false,
        };
        if (level is "ERROR" or "CRITICAL") t.Foreground = (Brush)Application.Current.Resources["TdBad"];
        else if (level == "WARNING") t.Foreground = (Brush)Application.Current.Resources["TdWarn"];
        return t;
    }

    private async void Filter_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (_building) return;
        _shownKey = "";
        await LoadAsync();
    }

    private void Search_TextChanged(AutoSuggestBox sender, AutoSuggestBoxTextChangedEventArgs args)
    {
        _searchDelay.Stop();
        _searchDelay.Start();
    }

    private async void Follow_Click(object sender, RoutedEventArgs e) => await LoadAsync();

    private void Copy_Click(object sender, RoutedEventArgs e)
    {
        var items = Lines.SelectedItems.Count > 0 ? Lines.SelectedItems.Cast<object>() : Lines.Items;
        var text = string.Join(Environment.NewLine, items.OfType<TextBlock>().Select(t => t.Text));
        var dp = new DataPackage();
        dp.SetText(text);
        Clipboard.SetContent(dp);
    }

    /// <summary>Fills the "Test camera" menu from <c>GET cameras</c> each time it opens; a pick
    /// asks the bridge to show that camera now (<c>POST deck/camera</c>). The result shows up
    /// in this log ("camera trigger", "camera live on deck", "camera overlay ended").</summary>
    private async void CameraMenu_Opening(object? sender, object e)
    {
        CameraMenu.Items.Clear();
        if (_state.Api is null) return;
        List<JsonNode> cams = [];
        try
        {
            var res = await _state.Api.GetAsync("cameras");
            cams = res?["cameras"]?.AsArray().OfType<JsonNode>().ToList() ?? [];
        }
        catch (Exception ex) when (ex is HostApiException or HttpRequestException) { }
        if (cams.Count == 0)
        {
            CameraMenu.Items.Add(new MenuFlyoutItem { Text = Strings.Tr("app_test_camera_none"), IsEnabled = false });
            return;
        }
        foreach (var c in cams)
        {
            var id = c["id"]?.GetValue<string>() ?? "";
            var item = new MenuFlyoutItem { Text = c["label"]?.GetValue<string>() ?? id };
            item.Click += async (_, _) =>
            {
                await _state.TryAsync(a => a.PostAsync("deck/camera", new JsonObject { ["camera"] = id }));
                _shownKey = "";
                await LoadAsync();
            };
            CameraMenu.Items.Add(item);
        }
    }

    private void OpenFile_Click(object sender, RoutedEventArgs e)
    {
        if (string.IsNullOrEmpty(_path) || !File.Exists(_path)) return;
        try
        {
            System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(_path) { UseShellExecute = true });
        }
        catch (System.ComponentModel.Win32Exception)
        {
            System.Diagnostics.Process.Start("notepad.exe", $"\"{_path}\"");
        }
    }
}
