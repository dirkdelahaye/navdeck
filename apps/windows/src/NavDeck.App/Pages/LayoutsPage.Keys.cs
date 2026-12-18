using System.Text.Json.Nodes;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Input;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;
using NavDeck.Core;

namespace NavDeck.App.Pages;

/// <summary>
/// J12: the simple key editor. Click a "+" on the deck picture, pick a thing from Home
/// Assistant (search, by area), and NavDeck places a key of the type that suits it
/// (key_types.py: a dimmer for a light with brightness, a thermostat for climate, ...) in its
/// standard look. The panel then offers the other types that fit as small cards with a preview,
/// and the label. "Change" next to the thing's name picks another one for the key: the list
/// shows what fits that key first (key_types.fits_key), and the key keeps its place, its type
/// when that still fits and whatever was set by hand (key_types.rebind). Nothing else: colours, icons, hold actions and the like are hand edits in the
/// text tab, one click away. Every change is saved at once; Undo/Redo walk this session's
/// changes.
/// </summary>
public sealed partial class LayoutsPage
{
    private const int MaxListed = 200;      // the list shows this many matches; typing narrows
    private readonly Stack<JsonObject> _undo = new();
    private readonly Stack<JsonObject> _redo = new();
    private readonly Dictionary<string, BitmapImage> _iconCache = [];
    private readonly DispatcherTimer _searchDelay = new() { Interval = TimeSpan.FromMilliseconds(150) };
    private JsonArray? _entities;           // ha/deck_entities, for the open picker
    private int _moreEntities;
    private bool _showAll;
    private string? _replacing;             // "Change": another thing for this key
    private string _entitiesQuery = "";     // ha/deck_entities' query behind _entities
    private string _fitsQuery = "";         // "type=..." or "domain=..." while changing a key
    private TextBox? _search;
    private ListView? _entityList;

    private void InitKeys()
    {
        _searchDelay.Tick += (_, _) => { _searchDelay.Stop(); FillEntityList(); };
        UpdateUndoButtons();
    }

    private void RelabelKeys()
    {
        UndoButton.Content = Strings.Tr("app_se_undo");
        RedoButton.Content = Strings.Tr("app_se_redo");
        RowsLabel.Text = Strings.Tr("ed_rows").TrimEnd(':');
        ColsLabel.Text = Strings.Tr("ed_cols").TrimEnd(':');
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(RowsBox, RowsLabel.Text);
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(ColsBox, ColsLabel.Text);
    }

    // -- the grid's size ------------------------------------------------------------------------

    /// <summary>The Rows/Columns boxes show the layout as it is now (after open, edit, undo).</summary>
    private void SyncGridBoxes()
    {
        var (rows, cols) = GridResize.Of(_raw);
        var was = _loading;
        _loading = true;
        RowsBox.Value = rows;
        ColsBox.Value = cols;
        _loading = was;
    }

    /// <summary>A new size: growing adds empty cells; shrinking names the keys that no longer
    /// fit and removes them only after a yes. One Undo step either way; saved at once.</summary>
    private async void Grid_Changed(NumberBox sender, NumberBoxValueChangedEventArgs args)
    {
        if (_loading || _id.Length == 0) return;
        int rows = GridResize.Clamp(RowsBox.Value), cols = GridResize.Clamp(ColsBox.Value);
        if ((rows, cols) == GridResize.Of(_raw)) { SyncGridBoxes(); return; }
        var outside = GridResize.Outside(_raw, rows, cols);
        if (outside.Count > 0)
        {
            var keys = DeckSpec.Keys(_check?["loose_spec"]).ToDictionary(k => k.Id, k => k.Label);
            string Name(string id) => keys.TryGetValue(id, out var l) && l.Length > 0 ? l : id;
            var q = outside.Count == 1
                ? Strings.Tr("app_se_grid_drop_one", ("label", Name(outside[0])), ("rows", rows), ("cols", cols))
                : Strings.Tr("app_se_grid_drop", ("n", outside.Count), ("rows", rows), ("cols", cols),
                    ("labels", string.Join(", ", outside.Select(Name))));
            if (!await Confirm(q, Strings.Tr("app_se_grid_drop_go"))) { SyncGridBoxes(); return; }
            if (_selected is not null && outside.Contains(_selected)) _selected = null;
        }
        _newCell = null;
        _replacing = null;
        _editCursor = (Math.Min(_editCursor.Row, rows - 1), Math.Min(_editCursor.Col, cols - 1));
        _demoCursor = (Math.Min(_demoCursor.Row, rows - 1), Math.Min(_demoCursor.Col, cols - 1));
        if (await EditAsync(GridResize.Ops(_raw, rows, cols)) is null) SyncGridBoxes();
        await ShowPanelAsync();
    }

    // -- undo / redo / save -----------------------------------------------------------------

    private void ClearHistory()
    {
        _undo.Clear();
        _redo.Clear();
        UpdateUndoButtons();
        SaveState.Text = "";
    }

    /// <summary>Before a change: the layout as it is now goes on the undo stack.</summary>
    private void Remember()
    {
        _undo.Push((JsonObject)_raw.DeepClone());
        _redo.Clear();
        UpdateUndoButtons();
    }

    private void UpdateUndoButtons()
    {
        UndoButton.IsEnabled = _undo.Count > 0;
        RedoButton.IsEnabled = _redo.Count > 0;
    }

    private async void Undo_Click(object sender, RoutedEventArgs e) => await StepAsync(_undo, _redo);

    private async void Redo_Click(object sender, RoutedEventArgs e) => await StepAsync(_redo, _undo);

    private async Task StepAsync(Stack<JsonObject> from, Stack<JsonObject> to)
    {
        if (from.Count == 0 || _id.Length == 0) return;
        to.Push((JsonObject)_raw.DeepClone());
        _raw = from.Pop();
        UpdateUndoButtons();
        _dirty = true;
        _sync.VisualChanged();
        Say(null);
        await SaveNowAsync();
        await RefreshAsync();
        await ShowPanelAsync();
        if (CameraTab) await ShowCamerasAsync();
    }

    /// <summary>Write the layout as it is now (canonical TOML: hand edits elsewhere in the
    /// file survive). A layout the host refuses stays unsaved and says why.</summary>
    private async Task SaveNowAsync()
    {
        var res = await Call(a => a.PostAsync("layouts/save", new { id = _id, raw = _raw }));
        if (res is null)
        {
            SaveState.Text = "";
            return;
        }
        _dirty = false;
        if (res["path"]?.GetValue<string>() == _path) _diskText = ReadDisk(); // our own write: no reload
        SaveState.Text = $"✓ {Strings.Tr("app_se_saved")} {DateTime.Now:HH:mm:ss}";
    }

    // -- the panel ----------------------------------------------------------------------------

    /// <summary>A click (or Enter) on a cell: its key, or the picker for a new one.</summary>
    private async Task ShowCellAsync((int Row, int Col) cell)
    {
        var at = DeckSpec.At(_check?["loose_spec"], null, cell.Row, cell.Col)?.Id;
        _selected = at;
        _newCell = at is null ? cell : null;
        _replacing = null;
        if (_check?["loose_spec"] is { } spec) DrawOverlay(spec);
        await ShowPanelAsync();
    }

    /// <summary>What the panel shows now: a new key's picker, the selected key, or the hint.</summary>
    private async Task ShowPanelAsync()
    {
        if (_selected is not null && !HasItem(_selected)) _selected = null;
        if (_newCell is not null || _replacing is not null) { await ShowPickerAsync(); return; }
        if (_selected is not null) { await ShowKeyAsync(_selected); return; }
        KeyPanel.Children.Clear();
        KeyPanel.Children.Add(new TextBlock { Text = Strings.Tr("app_se_start"), TextWrapping = TextWrapping.Wrap, Foreground = Res("TextFillColorSecondaryBrush") });
    }

    private bool HasItem(string id) =>
        new[] { "tiles", "buttons", "pickers" }.Any(g => _raw[g] is JsonObject o && o.ContainsKey(id));

    private static TextBlock Head(string text) =>
        new() { Text = text, Style = (Style)Application.Current.Resources["SubtitleTextBlockStyle"], TextWrapping = TextWrapping.Wrap };

    // -- step 1: pick a thing from Home Assistant -----------------------------------------------

    private async Task ShowPickerAsync()
    {
        KeyPanel.Children.Clear();
        KeyPanel.Children.Add(Head(Strings.Tr(_replacing is not null ? "app_se_change_head" : "app_se_new")));
        _search = new TextBox { PlaceholderText = Strings.Tr("app_se_search") };
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(_search, Strings.Tr("app_se_search"));
        _search.TextChanged += (_, _) => { _searchDelay.Stop(); _searchDelay.Start(); };
        _search.KeyDown += async (_, e) =>
        {
            // Enter takes the first match, as in a search box
            if (e.Key != Windows.System.VirtualKey.Enter) return;
            e.Handled = true;
            if (_entityList?.Items.OfType<FrameworkElement>().FirstOrDefault(x => x.Tag is string) is { Tag: string eid }) await PickAsync(eid);
        };
        KeyPanel.Children.Add(_search);
        var showAll = new CheckBox { IsChecked = _showAll, Content = Strings.Tr("app_se_show_all", ("n", _moreEntities)) };
        showAll.Click += async (_, _) =>
        {
            _showAll = showAll.IsChecked == true;
            await LoadEntitiesAsync(force: true);
            FillEntityList();
        };
        KeyPanel.Children.Add(showAll);
        _entityList = new ListView { Height = 380, SelectionMode = ListViewSelectionMode.None, IsItemClickEnabled = true };
        _entityList.ItemClick += async (_, e) => { if (e.ClickedItem is FrameworkElement { Tag: string eid }) await PickAsync(eid); };
        KeyPanel.Children.Add(_entityList);
        if (_replacing is not null || _newCell is not null)
        {
            var back = new Button { Content = Strings.Tr(_replacing is not null ? "app_se_back" : "app_cancel") };
            back.Click += async (_, _) =>
            {
                _newCell = null;
                _replacing = null;
                if (_check?["loose_spec"] is { } spec) DrawOverlay(spec);
                await ShowPanelAsync();
            };
            KeyPanel.Children.Add(back);
        }
        await LoadEntitiesAsync(force: false);
        showAll.Content = Strings.Tr("app_se_show_all", ("n", _moreEntities));
        FillEntityList();
        _search.Focus(FocusState.Programmatic);
    }

    private async Task LoadEntitiesAsync(bool force)
    {
        var fits = _replacing is not null ? _fitsQuery : "";
        var query = string.Join("&", new[] { _showAll ? "all=1" : "", fits }.Where(q => q.Length > 0));
        if (_entities is not null && !force && query == _entitiesQuery) return;
        if (Api is null) return;
        try
        {
            var res = await Api.GetAsync("ha/deck_entities" + (query.Length > 0 ? "?" + query : ""));
            _entitiesQuery = query;
            _entities = res?["entities"]?.AsArray();
            _moreEntities = res?["more"]?.GetValue<int>() ?? 0;
        }
        catch (Exception e) when (e is HostApiException or HttpRequestException)
        {
            _entities = null;
            _entityList?.Items.Clear();
            _entityList?.Items.Add(new TextBlock { Text = Strings.Tr("app_se_no_ha", ("error", e.Message)), TextWrapping = TextWrapping.Wrap, Foreground = Res("TdBad") });
        }
    }

    /// <summary>The list, by area, filtered by every word typed (name, id or area). While
    /// changing a key: what fits it first, then the rest under a heading of its own
    /// (EntityList.Parts).</summary>
    private void FillEntityList()
    {
        if (_entityList is null || _entities is null) return;
        _entityList.Items.Clear();
        var parts = EntityList.Parts(_entities, _search?.Text ?? "", MaxListed);
        foreach (var part in parts)
        {
            if (part.Fits is { } fits)
                _entityList.Items.Add(new TextBlock
                {
                    Text = Strings.Tr(fits ? "app_se_fits" : "app_se_fits_not"), Margin = new Thickness(0, 12, 0, 0),
                    TextWrapping = TextWrapping.Wrap, IsHitTestVisible = false, FontSize = 16,
                    Style = (Style)Application.Current.Resources["SubtitleTextBlockStyle"],
                });
            foreach (var area in part.Areas)
            {
                _entityList.Items.Add(new TextBlock
                {
                    Text = area.Area.Length > 0 ? area.Area : Strings.Tr("app_se_no_area"), Margin = new Thickness(0, 8, 0, 2),
                    Style = (Style)Application.Current.Resources["BodyStrongTextBlockStyle"], IsHitTestVisible = false,
                });
                foreach (var e in area.Items)
                    _entityList.Items.Add(EntityRow(e.Id, e.Name, e.Area, e.Icon, e.More));
            }
        }
        if (parts.Count == 0) _entityList.Items.Add(new TextBlock { Text = Strings.Tr("app_se_none"), Foreground = Res("TextFillColorSecondaryBrush") });
    }


    /// <summary>A row: the icon on a little deck key, the name, and "area · entity id".</summary>
    private FrameworkElement EntityRow(string eid, string name, string area, string icon, bool more)
    {
        var img = new Image { Width = 20, Height = 20 };
        _ = SetIconAsync(img, icon);
        var key = new Border
        {
            Width = 30, Height = 30, CornerRadius = new CornerRadius(6), Child = img,
            Background = new SolidColorBrush(Windows.UI.Color.FromArgb(255, 0x1E, 0x1F, 0x22)),
        };
        var text = new StackPanel { VerticalAlignment = VerticalAlignment.Center };
        text.Children.Add(new TextBlock { Text = name, TextTrimming = TextTrimming.CharacterEllipsis });
        text.Children.Add(new TextBlock
        {
            Text = (area.Length > 0 ? area + " · " : "") + eid, Style = (Style)Application.Current.Resources["CaptionTextBlockStyle"],
            Foreground = Res("TextFillColorSecondaryBrush"), TextTrimming = TextTrimming.CharacterEllipsis,
        });
        var row = new Grid { ColumnSpacing = 10, Tag = eid, Padding = new Thickness(0, 2, 0, 2), Opacity = more ? 0.7 : 1 };
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        row.ColumnDefinitions.Add(new ColumnDefinition());
        Grid.SetColumn(text, 1);
        row.Children.Add(key);
        row.Children.Add(text);
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(row, area.Length > 0 ? $"{name}, {area}" : name);
        return row;
    }

    private async Task SetIconAsync(Image target, string icon)
    {
        if (icon.Length == 0 || Api is null) return;
        if (!_iconCache.TryGetValue(icon, out var bmp))
        {
            try
            {
                var png = await Api.GetBytesAsync($"icons/{Uri.EscapeDataString(icon)}.png");
                bmp = await Bitmap(png);
                _iconCache[icon] = bmp;
            }
            catch (Exception e) when (e is HostApiException or HttpRequestException) { return; }
        }
        target.Source = bmp;
    }

    private static async Task<BitmapImage> Bitmap(byte[] png)
    {
        var bmp = new BitmapImage();
        using var ms = new MemoryStream(png);
        await bmp.SetSourceAsync(ms.AsRandomAccessStream());
        return bmp;
    }

    /// <summary>A thing was picked: place a key of the suggested type (or give the key being
    /// changed this thing: same place, its type when that fits, hand-made settings kept), then
    /// show that key with its choices.</summary>
    private async Task PickAsync(string eid)
    {
        JsonNode? res;
        if (_replacing is { } old && HasItem(old))
            res = await EditAsync(new { op = "set_entity", id = old, entity = eid });
        else if (_newCell is { } c)
            res = await EditAsync(new { op = "place", entity = eid, row = c.Row, col = c.Col });
        else return;
        if (res is null) return;
        _selected = res["placed"]?.GetValue<string>();
        _newCell = null;
        _replacing = null;
        if (_check?["loose_spec"] is { } spec) DrawOverlay(spec);
        await ShowPanelAsync();
    }

    private (int Row, int Col)? FindItem(string id)
    {
        foreach (var g in new[] { "tiles", "buttons", "pickers" })
            if (_raw[g]?[id] is JsonObject t && t["row"] is JsonValue r && t["col"] is JsonValue c)
                return (r.GetValue<int>(), c.GetValue<int>());
        return null;
    }

    // -- step 2: what the key does, and its label ---------------------------------------------

    private async Task ShowKeyAsync(string id)
    {
        var info = await Call(a => a.PostAsync("layouts/key", new { id = _id, raw = _raw, item = id, lang = Strings.Language }));
        if (info is null) return;
        if (_selected != id) return; // the user moved on meanwhile
        KeyPanel.Children.Clear();
        var group = info["group"]?.GetValue<string>() ?? "buttons";
        var entity = info["entity"]?.GetValue<string>();
        var current = info["type"]?.GetValue<string>();
        var title = entity is null ? id : info["name"]?.GetValue<string>() ?? entity;
        KeyPanel.Children.Add(Head(title));
        if (entity is not null)
        {
            var area = info["area"]?.GetValue<string>() ?? "";
            // "Bureau · climate.bureau  Change": another thing for this key
            var line = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4 };
            line.Children.Add(new TextBlock
            {
                Text = (area.Length > 0 ? area + " · " : "") + entity, Foreground = Res("TextFillColorSecondaryBrush"),
                Style = (Style)Application.Current.Resources["CaptionTextBlockStyle"], VerticalAlignment = VerticalAlignment.Center,
            });
            var change = new HyperlinkButton { Content = Strings.Tr("app_se_change"), Padding = new Thickness(4, 0, 4, 0), FontSize = 12, VerticalAlignment = VerticalAlignment.Center };
            Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(change, $"{Strings.Tr("app_se_change")}: {title}");
            var domain = entity.Split('.')[0];
            change.Click += async (_, _) =>
            {
                _replacing = id;
                _fitsQuery = current is not null ? "type=" + Uri.EscapeDataString(current) : "domain=" + Uri.EscapeDataString(domain);
                await ShowPanelAsync();
            };
            line.Children.Add(change);
            KeyPanel.Children.Add(line);
            if (info["known"]?.GetValue<bool>() != true)
                KeyPanel.Children.Add(new TextBlock { Text = Strings.Tr("app_se_unknown"), Foreground = Res("TdWarn"), TextWrapping = TextWrapping.Wrap });
        }
        if (current is null)
            KeyPanel.Children.Add(new TextBlock { Text = Strings.Tr("app_se_custom"), TextWrapping = TextWrapping.Wrap });

        var types = info["types"]?.AsArray() ?? [];
        if (types.Count > 0)
        {
            KeyPanel.Children.Add(new TextBlock { Text = Strings.Tr("app_se_type"), Style = (Style)Application.Current.Resources["BodyStrongTextBlockStyle"] });
            var cards = new WrapPanel { HorizontalSpacing = 8, VerticalSpacing = 8 };
            foreach (var t in types)
                if (t is not null) cards.Children.Add(await TypeCard(id, t, t["id"]!.GetValue<string>() == current));
            KeyPanel.Children.Add(cards);
        }

        // the label: the one thing to type (Enter or leaving the box applies it)
        var label = new TextBox { Header = Strings.Tr("app_se_label"), Text = info["label"]?.GetValue<string>() ?? "", MaxWidth = 280, HorizontalAlignment = HorizontalAlignment.Left, MinWidth = 200 };
        var shown = label.Text;
        async Task ApplyLabel()
        {
            if (label.Text.Trim() == shown.Trim()) return;
            shown = label.Text;
            await EditAsync(new { op = "set_label", id, label = label.Text, lang = Strings.Language });
        }
        label.KeyDown += async (_, e) => { if (e.Key == Windows.System.VirtualKey.Enter) { e.Handled = true; await ApplyLabel(); } };
        label.LostFocus += async (_, _) => await ApplyLabel();
        KeyPanel.Children.Add(label);

        // move (dragging on the deck picture does the same), remove
        var move = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4 };
        move.Children.Add(new TextBlock { Text = Strings.Tr("app_se_move"), VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 6, 0) });
        foreach (var (glyph, dr, dc, name) in new[] { ("←", 0, -1, "Left"), ("↑", -1, 0, "Up"), ("↓", 1, 0, "Down"), ("→", 0, 1, "Right") })
        {
            var b = new Button { Content = glyph, MinWidth = 36 };
            Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(b, $"{Strings.Tr("app_se_move")} {name}");
            b.Click += async (_, _) => await MoveSelectedAsync(dr, dc);
            move.Children.Add(b);
        }
        KeyPanel.Children.Add(move);
        var actions = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
        var remove = new Button { Content = Strings.Tr("app_se_remove") };
        remove.Click += async (_, _) => await RemoveSelectedAsync();
        actions.Children.Add(remove);
        KeyPanel.Children.Add(actions);

        // everything else lives in the text, one click away
        var more = new StackPanel { Spacing = 0 };
        more.Children.Add(new TextBlock { Text = Strings.Tr("app_se_advanced"), TextWrapping = TextWrapping.Wrap, Foreground = Res("TextFillColorSecondaryBrush") });
        var link = new HyperlinkButton { Content = Strings.Tr("app_se_edit_text"), Padding = new Thickness(0, 4, 0, 4) };
        link.Click += (_, _) => OpenTextAt(group, id);
        more.Children.Add(link);
        KeyPanel.Children.Add(more);
    }

    /// <summary>One key type as a card: its tiny preview (deckrender), name and one line.</summary>
    private async Task<Button> TypeCard(string id, JsonNode t, bool selected)
    {
        var typ = t["id"]!.GetValue<string>();
        var name = t["name"]?.GetValue<string>() ?? typ;
        var hint = t["hint"]?.GetValue<string>() ?? "";
        var sp = new StackPanel { Spacing = 4, Width = 128 };
        if (t["preview"]?.GetValue<string>() is { Length: > 0 } b64)
        {
            var img = new Image { Width = 56, Height = 56, HorizontalAlignment = HorizontalAlignment.Left };
            try { img.Source = await Bitmap(Convert.FromBase64String(b64)); } catch (FormatException) { }
            sp.Children.Add(img);
        }
        sp.Children.Add(new TextBlock { Text = (selected ? "✓ " : "") + name, FontWeight = Microsoft.UI.Text.FontWeights.SemiBold });
        sp.Children.Add(new TextBlock { Text = hint, TextWrapping = TextWrapping.Wrap, Style = (Style)Application.Current.Resources["CaptionTextBlockStyle"], Foreground = Res("TextFillColorSecondaryBrush") });
        var card = new Button
        {
            Content = sp, Padding = new Thickness(10), VerticalAlignment = VerticalAlignment.Stretch,
            HorizontalContentAlignment = HorizontalAlignment.Left, VerticalContentAlignment = VerticalAlignment.Top,
        };
        if (selected)
        {
            card.BorderBrush = Res("AccentFillColorDefaultBrush");
            card.BorderThickness = new Thickness(2);
        }
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(card, $"{name}: {hint}");
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetItemStatus(card, selected ? "✓" : "");
        card.Click += async (_, _) =>
        {
            if (selected) return;
            if (await EditAsync(new { op = "set_type", id, type = typ }) is not null) await ShowPanelAsync();
        };
        return card;
    }

    private async Task MoveSelectedAsync(int dr, int dc)
    {
        if (_selected is not { } id || FindItem(id) is not { } at) return;
        var geo = Geo(_check?["loose_spec"]);
        var to = GridCursor.Move(at, dr, dc, geo.Rows, geo.Cols);
        if (to == at) return;
        _editCursor = to;
        await EditAsync(new { op = "move", id, row = to.Row, col = to.Col });
    }

    /// <summary>Remove asks nothing: Undo brings it back.</summary>
    private async Task RemoveSelectedAsync()
    {
        if (_selected is not { } gone) return;
        var label = DeckSpec.Keys(_check?["loose_spec"]).FirstOrDefault(k => k.Id == gone)?.Label is { Length: > 0 } l ? l : gone;
        _selected = null;
        if (await EditAsync(new { op = "delete", id = gone }) is null) return;
        await ShowPanelAsync();
        Message.Severity = InfoBarSeverity.Informational;
        Message.Message = Strings.Tr("app_se_removed", ("label", label));
        var undo = new Button { Content = Strings.Tr("app_se_undo") };
        undo.Click += async (_, _) => { Message.ActionButton = null; Message.IsOpen = false; await StepAsync(_undo, _redo); };
        Message.ActionButton = undo;
        Message.IsOpen = true;
    }

    /// <summary>The text tab, with the caret on this key's table.</summary>
    private void OpenTextAt(string group, string id)
    {
        EditorTabs.SelectedIndex = 1; // EditorTabs_Changed shows the stored text
        var text = LayoutText.Text;
        if (LayoutTextLines.KeyLine(text, group, id) is not int line) return;
        var start = LayoutTextLines.LineStart(text, line);
        DispatcherQueue.TryEnqueue(() =>
        {
            LayoutText.Focus(FocusState.Programmatic);
            LayoutText.Select(start, LayoutTextLines.LineLength(text, start));
        });
    }
}
