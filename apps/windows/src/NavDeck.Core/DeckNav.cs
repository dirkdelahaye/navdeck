namespace NavDeck.Core;

/// <summary>The navigation pane's "Decks" entries (board 1): one per named deck, online or
/// not, in the bridge's order; none with a single deck (the Overview already is that deck).</summary>
public static class DeckNav
{
    public static IReadOnlyList<DeckView> Entries(IReadOnlyList<DeckView> decks)
    {
        var named = decks.Where(d => d.Name.Length > 0).ToList();
        return named.Count > 1 ? named : [];
    }
}
