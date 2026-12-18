using System.Diagnostics;
using System.Text.Json.Nodes;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using NavDeck.Core;

namespace NavDeck.App.Pages;

/// <summary>
/// J29: the layout file as text next to the key editor. A plain editor with two buttons:
/// Validate (the host's <c>POST layouts/text</c>: layout_ai.check_text, line-precise problems)
/// and Use (saves a valid text and shows it on the deck picture; Undo steps back). "Show in Explorer"
/// selects the file there, so any editor (or an AI tool) can change it; the page reloads it when
/// it changes on disk. <see cref="LayoutTextSync"/> decides when the box shows the stored form.
/// J11's "New layout from Home Assistant" is <see cref="StarterDialog"/>.
/// </summary>
public sealed partial class LayoutsPage
{
    private readonly LayoutTextSync _sync = new();
    private readonly DispatcherTimer _diskDelay = new() { Interval = TimeSpan.FromMilliseconds(400) };
    private string? _shownText;             // what this page last put in LayoutText (TextChanged
                                            // comes later, asynchronously: compare, don't flag)
    private string _path = "";              // the open layout's file
    private string? _diskText;              // the file as this page last read or wrote it
    private FileSystemWatcher? _watcher;
    private bool TextTab => EditorTabs.SelectedIndex == 1;

    private void InitText()
    {
        _diskDelay.Tick += async (_, _) => { _diskDelay.Stop(); await DiskChangedAsync(); };
    }

    private void RelabelText()
    {
        NewFromHa.Content = Strings.Tr("app_st_new");
        TextHead.Text = Strings.Tr("app_ed_text_head");
        TextHint.Text = Strings.Tr("app_ed_text_hint");
        ValidateText.Content = Strings.Tr("app_ed_validate");
        UseText.Content = Strings.Tr("app_ed_use");
        ShowInExplorer.Content = Strings.Tr("app_ed_explorer");
        var idx = EditorTabs.SelectedIndex;
        EditorTabs.Items.Clear();
        EditorTabs.Items.Add(Strings.Tr("app_ed_tab_visual"));
        EditorTabs.Items.Add(Strings.Tr("app_ed_tab_text"));
        EditorTabs.Items.Add(Strings.Tr("app_ed_tab_cameras"));
        EditorTabs.SelectedIndex = idx < 0 ? 0 : idx;
    }

    // -- the text tab -----------------------------------------------------------------------

    private void EditorTabs_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (_loading) return;
        // the text replaces the key panel: the deck picture stays next to it
        TextPanel.Visibility = TextTab ? Visibility.Visible : Visibility.Collapsed;
        KeyCard.Visibility = EditorTabs.SelectedIndex == 0 ? Visibility.Visible : Visibility.Collapsed;
        GridSize.Visibility = KeyCard.Visibility;
        CameraCard.Visibility = CameraTab ? Visibility.Visible : Visibility.Collapsed;
        ShowCanonicalText();
        if (CameraTab) _ = ShowCamerasAsync();
    }

    /// <summary>After a refresh: the stored form, unless the user's own edits are in the box.</summary>
    private void ShowCanonicalText()
    {
        var canonical = _check?["text"]?.GetValue<string>();
        if (_sync.TextToShow(canonical) is { } t && LayoutTextLines.Normalize(LayoutText.Text) != t)
        {
            SetText(t);
            TextProblems.Items.Clear();
            TextStatus.Text = "";
        }
    }

    private void SetText(string text)
    {
        _shownText = LayoutTextLines.Normalize(text);
        LayoutText.Text = text;
    }

    private void LayoutText_Changed(object sender, TextChangedEventArgs e)
    {
        if (_loading || LayoutTextLines.Normalize(LayoutText.Text) == _shownText) return;
        _sync.Edited();
    }

    private async void ValidateText_Click(object sender, RoutedEventArgs e) => await CheckTextAsync(use: false);

    private async void UseText_Click(object sender, RoutedEventArgs e) => await CheckTextAsync(use: true);

    /// <summary>Validate (and with <paramref name="use"/>, apply) the text. False: not valid.</summary>
    private async Task<bool> CheckTextAsync(bool use)
    {
        if (_id.Length == 0) return false;
        var text = LayoutTextLines.Normalize(LayoutText.Text);
        var res = await Call(a => a.PostAsync("layouts/text", new { id = _id, text, deck = Deck }));
        if (res is null) return false;
        var ok = res["ok"]?.GetValue<bool>() == true;
        ShowProblems(res, (ok, use) switch
        {
            (true, true) => "app_ed_text_used", (true, false) => "app_ed_text_ok",
            (false, true) => "app_ed_text_bad", _ => "app_ed_text_invalid",
        });
        if (!ok || !use) return ok;
        Remember();
        _raw = res["raw"]!.AsObject();
        _dirty = true;
        _sync.Used();
        _shownText = text; // the box now holds the layout in use, not pending edits
        await SaveNowAsync();
        await RefreshAsync();
        await ShowPanelAsync();
        return true;
    }

    private void ShowProblems(JsonNode res, string statusKey)
    {
        TextProblems.Items.Clear();
        var ok = res["ok"]?.GetValue<bool>() == true;
        TextStatus.Text = Strings.Tr(statusKey);
        TextStatus.Foreground = Res(ok ? "TdOk" : "TdBad");
        foreach (var p in res["problems"]?.AsArray() ?? [])
        {
            if (p is null) continue;
            var level = p["level"]?.GetValue<string>();
            var msg = p["message"]?.GetValue<string>() ?? "";
            var line = p["line"]?.GetValue<int?>();
            TextProblems.Items.Add(new TextBlock
            {
                Text = (level == "error" ? "●  " : "▲  ") + (line is int n ? Strings.Tr("app_ed_text_line", ("line", n), ("message", msg)) : msg),
                TextWrapping = TextWrapping.Wrap, Tag = line,
                Foreground = Res(level == "error" ? "TdBad" : "TdWarn"),
            });
        }
    }

    /// <summary>A click on a problem puts the caret on its line.</summary>
    private void TextProblems_ItemClick(object sender, ItemClickEventArgs e)
    {
        if (e.ClickedItem is not TextBlock { Tag: int line }) return;
        var text = LayoutText.Text;
        var start = LayoutTextLines.LineStart(text, line);
        LayoutText.Focus(FocusState.Programmatic);
        LayoutText.Select(start, LayoutTextLines.LineLength(text, start));
    }

    // -- the file on disk -------------------------------------------------------------------

    /// <summary>Explorer, with the layout file selected.</summary>
    private void ShowInExplorer_Click(object sender, RoutedEventArgs e)
    {
        if (_path.Length == 0) return;
        try
        {
            var args = File.Exists(_path) ? $"/select,\"{_path}\"" : $"\"{Path.GetDirectoryName(_path)}\"";
            Process.Start(new ProcessStartInfo("explorer.exe", args) { UseShellExecute = true });
        }
        catch (System.ComponentModel.Win32Exception ex) { Say(ex.Message); }
    }

    /// <summary>Called when a layout is opened: remember its file and watch it.</summary>
    private void WatchFile(string path)
    {
        _path = path;
        _diskText = ReadDisk();
        _watcher?.Dispose();
        _watcher = null;
        var dir = Path.GetDirectoryName(path);
        if (string.IsNullOrEmpty(dir) || !Directory.Exists(dir)) return;
        try
        {
            _watcher = new FileSystemWatcher(dir, Path.GetFileName(path))
            {
                NotifyFilter = NotifyFilters.LastWrite | NotifyFilters.FileName | NotifyFilters.Size,
                EnableRaisingEvents = true,
            };
        }
        catch (Exception ex) when (ex is ArgumentException or IOException) { return; }
        void Poke(object? s, FileSystemEventArgs a) => DispatcherQueue.TryEnqueue(() => { _diskDelay.Stop(); _diskDelay.Start(); });
        _watcher.Changed += Poke;
        _watcher.Created += Poke;
        _watcher.Renamed += (s, a) => Poke(s, a); // editors that save via a temp file and rename
    }

    private void StopWatching()
    {
        _watcher?.Dispose();
        _watcher = null;
    }

    private string? ReadDisk()
    {
        for (var i = 0; i < 5; i++)
        {
            try { return LayoutTextLines.Normalize(File.ReadAllText(_path)); }
            catch (FileNotFoundException) { return null; }
            catch (IOException) { Thread.Sleep(40); } // another writer has it open
        }
        return null;
    }

    /// <summary>The file changed on disk (another editor, an AI tool, git): reload it, or ask
    /// when this page has unsaved changes or edited text not used yet. Our own saves read back
    /// the same text: no reload.</summary>
    private async Task DiskChangedAsync()
    {
        var now = ReadDisk();
        if (now is null || now == _diskText) return;
        _diskText = now;
        if (!_dirty && !_sync.UserText) // nothing here to lose
        {
            await OpenAsync(_id);
            Say(null, Strings.Tr("app_ed_file_reloaded"));
            Message.Severity = InfoBarSeverity.Informational;
            return;
        }
        Message.Severity = InfoBarSeverity.Warning;
        Message.Message = Strings.Tr("app_ed_file_changed");
        var reload = new Button { Content = Strings.Tr("app_ed_reload") };
        reload.Click += async (_, _) => { Message.ActionButton = null; Message.IsOpen = false; await OpenAsync(_id); };
        Message.ActionButton = reload;
        Message.IsOpen = true;
    }

    // -- J11 --------------------------------------------------------------------------------

    private async void NewFromHa_Click(object sender, RoutedEventArgs e)
    {
        if (Api is null) return;
        var made = await StarterDialog.ShowAsync(XamlRoot, Api, Deck, Deck.Length > 0 ? _state.Snapshot.Label(Deck) : "");
        if (made is null) return;
        _id = made;
        _selected = null;
        await LoadListsAsync();
        Say(null, Strings.Tr("app_st_created", ("layout", made)));
    }
}
