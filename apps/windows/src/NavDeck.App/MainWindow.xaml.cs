using System.ComponentModel;
using Microsoft.UI.Windowing;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using NavDeck.App.Pages;
using NavDeck.Core;

namespace NavDeck.App;

public sealed partial class MainWindow : Window
{
    private readonly AppState _state;
    private string? _param;

    public MainWindow(AppState state)
    {
        _state = state;
        InitializeComponent();
        ExtendsContentIntoTitleBar = true;
        SetTitleBar(TitleBarArea);
        AppWindow.TitleBar.PreferredHeightOption = TitleBarHeightOption.Tall;
        AppWindow.SetIcon(System.IO.Path.Combine(AppContext.BaseDirectory, "Assets", "NavDeck.ico"));
        AppWindow.Resize(new Windows.Graphics.SizeInt32(1180, 800));
        if (AppWindow.Presenter is OverlappedPresenter p) { p.PreferredMinimumWidth = 720; p.PreferredMinimumHeight = 520; }
        BuildText.Text = NavDeck.Core.AppDirs.BuildStamp;
        ApplyText();
        Strings.LanguageChanged += () => DispatcherQueue.TryEnqueue(ApplyText);
        _state.PropertyChanged += OnState;
        UpdatePill();
        ContentFrame.NavigationFailed += (_, e) => { Log.Error($"navigation to {e.SourcePageType?.Name} failed: {e.Exception}"); e.Handled = true; };
        Nav.SelectedItem = NavOverview;
    }

    public void ShowAndFocus()
    {
        AppWindow.Show();
        if (AppWindow.Presenter is OverlappedPresenter { State: OverlappedPresenterState.Minimized } p) p.Restore();
        Activate();
    }

    /// <summary>overview | layouts | activity | settings</summary>
    public void Navigate(string tag)
    {
        if (!Nav.IsLoaded)
        {
            void Later(object s, RoutedEventArgs e) { Nav.Loaded -= Later; Navigate(tag); }
            Nav.Loaded += Later;
            return;
        }
        var parts = tag.Split(':', 2);
        tag = parts[0];
        _param = parts.Length > 1 ? parts[1] : null;
        if (tag == "settings")
        {
            if (Nav.SelectedItem == Nav.SettingsItem && _param is not null) ContentFrame.Navigate(typeof(SettingsPage), _param);
            Nav.SelectedItem = Nav.SettingsItem;
            return;
        }
        if (tag == "setup" && ReferenceEquals(Nav.SelectedItem, NavSetup))
        {   // already there: open the asked step (setup:device from Add a deck's "How?")
            ContentFrame.Navigate(typeof(SetupPage), _param);
            _param = null;
            return;
        }
        foreach (var o in Nav.MenuItems.Concat(Nav.FooterMenuItems))
            if (o is NavigationViewItem i && i.Tag as string == tag) Nav.SelectedItem = i;
    }

    private void ApplyText()
    {
        NavOverview.Content = Strings.Tr("app_nav_overview");
        NavLayouts.Content = Strings.Tr("app_nav_layouts");
        NavActivity.Content = Strings.Tr("app_nav_activity");
        NavSetup.Content = Strings.Tr("app_fr_open");
        if (Nav.SettingsItem is NavigationViewItem s) s.Content = Strings.Tr("app_nav_settings");
        UpdatePill();
        UpdateDeckNav();
    }

    private void OnState(object? sender, PropertyChangedEventArgs e)
    {
        if (e.PropertyName is nameof(AppState.Headline) or nameof(AppState.Snapshot))
        {
            UpdatePill();
            UpdateDeckNav();
        }
    }

    // -- "Decks" in the navigation pane (board 1): one entry per deck, dot + state ----------

    private readonly NavigationViewItemHeader _decksHeader = new();
    private readonly Dictionary<string, (NavigationViewItem Item, TextBlock Label, TextBlock State, FontIcon Dot)> _deckItems = new();

    private void UpdateDeckNav()
    {
        var decks = DeckNav.Entries(_state.Snapshot.Decks);
        var want = decks.Count > 0;
        foreach (var gone in _deckItems.Keys.Where(n => !want || decks.All(d => d.Name != n)).ToList())
        {
            Nav.MenuItems.Remove(_deckItems[gone].Item);
            _deckItems.Remove(gone);
        }
        if (!want)
        {
            Nav.MenuItems.Remove(_decksHeader);
            return;
        }
        _decksHeader.Content = Strings.Tr("app_nav_decks");
        if (!Nav.MenuItems.Contains(_decksHeader)) Nav.MenuItems.Add(_decksHeader);
        foreach (var d in decks)
        {
            if (!_deckItems.TryGetValue(d.Name, out var e))
            {
                var dot = new FontIcon { Glyph = "\uE91F", FontSize = 10 };
                var state = new TextBlock { FontSize = 12, Foreground = (Brush)Application.Current.Resources["TextFillColorSecondaryBrush"] };
                var row = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
                var label = new TextBlock();
                row.Children.Add(label);
                row.Children.Add(state);
                var item = new NavigationViewItem { Tag = "deck:" + d.Name, Icon = dot, Content = row };
                Nav.MenuItems.Add(item);
                e = (item, label, state, dot);
                _deckItems[d.Name] = e;
            }
            e.Label.Text = d.DisplayName; // the tag keeps the config id
            Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(e.Item, d.DisplayName);
            e.State.Text = Strings.Tr(d.Disabled ? "app_deck_disabled_short" : d.Link ? "app_ok"
                : d.Health == DeckHealth.Asleep ? "app_screen_dark" : "app_offline");
            e.Dot.Foreground = (Brush)Application.Current.Resources[
                d.Disabled ? "TextFillColorDisabledBrush" : d.Link ? "TdOk"
                : d.Health == DeckHealth.Asleep ? "TextFillColorSecondaryBrush" : "TdBad"];
            Microsoft.UI.Xaml.Automation.AutomationProperties.SetHelpText(e.Item, e.State.Text);
        }
    }

    private void UpdatePill()
    {
        var (state, _, _) = _state.Headline;
        var (bg, fg, key) = state switch
        {
            "green" => ("TdOkBg", "TdOk", "app_ok"),
            "amber" when _state.Snapshot.Booting => ("TdWarnBg", "TdWarn", "app_booting"),
            "amber" => ("TdWarnBg", "TdWarn", "app_attention"),
            _ => ("TdBadBg", "TdBad", "app_not_connected"),
        };
        StatusPill.Background = (Brush)Application.Current.Resources[bg];
        StatusPillText.Foreground = (Brush)Application.Current.Resources[fg];
        StatusPillText.Text = Strings.Tr(key);
    }

    private void Nav_SelectionChanged(NavigationView sender, NavigationViewSelectionChangedEventArgs args)
    {
        var tag = args.IsSettingsSelected ? "settings" : (args.SelectedItem as NavigationViewItem)?.Tag as string;
        if (tag?.StartsWith("deck:", StringComparison.Ordinal) == true)
        {
            ContentFrame.Navigate(typeof(OverviewPage), tag[5..]); // the Overview, just this deck
            return;
        }
        if (tag == "overview" && ContentFrame.Content is OverviewPage { Filter: not null }) _param ??= "";
        var type = tag switch
        {
            "layouts" => typeof(LayoutsPage),
            "activity" => typeof(ActivityPage),
            "settings" => typeof(SettingsPage),
            "setup" => typeof(SetupPage),
            _ => typeof(OverviewPage),
        };
        if (ContentFrame.CurrentSourcePageType != type || _param is not null) ContentFrame.Navigate(type, _param);
        _param = null;
    }
}
