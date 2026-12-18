using System.Text.Json.Nodes;

namespace NavDeck.Core;

/// <summary>One key of a look-only layout spec (layouts.spec / layout_editor.loose_spec).</summary>
public sealed record SpecKey(string Id, string Kind, int Row, int Col, bool Dimmer, IReadOnlyList<string> Options,
    string Label = "", bool Thermostat = false)
{
    /// <summary>Has a hold action.</summary>
    public bool Hold { get; init; }
    /// <summary>Asks on the deck before the tap / the hold.</summary>
    public bool Confirm { get; init; }
    public bool HoldConfirm { get; init; }
    /// <summary>A dimmer whose fader opens on hold (its tap toggles the light).</summary>
    public bool FlyoutOnHold { get; init; }

    /// <summary>Taps here wait for the lift (the deck's Gesture: anything but a plain key).</summary>
    public bool WaitsForHold => Hold || FlyoutOnHold;
}


/// <summary>
/// The keys a spec puts on the screen, with deckrender.visible_keys' rule: an open picker's row
/// is replaced by its options, from the left. Used to turn a click on the demo deck (a cell from
/// <see cref="DeckGeometry.CellAt"/>) into a key.
/// </summary>
public static class DeckSpec
{
    public static List<SpecKey> Keys(JsonNode? spec)
    {
        var all = new List<SpecKey>();
        foreach (var it in spec?["items"]?.AsArray() ?? [])
        {
            if (it is null) continue;
            var kind = it["kind"]?.GetValue<string>() ?? "button";
            var opts = it["options"]?.AsArray().Select(o => o?.GetValue<string>() ?? "").Where(o => o.Length > 0).ToList() ?? [];
            var dimmer = it["dimmer"]?.GetValue<bool>() ?? false;
            var hold = kind == "button" && (it["hold"]?.GetValue<bool>() ?? false);
            all.Add(new SpecKey(it["id"]?.GetValue<string>() ?? "", kind,
                it["row"]?.GetValue<int>() ?? -1, it["col"]?.GetValue<int>() ?? -1,
                dimmer, opts, it["label"]?.GetValue<string>() ?? "",
                it["thermostat"]?.GetValue<bool>() ?? false)
            {
                Hold = hold,
                HoldConfirm = hold && (it["hold_confirm"]?.GetValue<bool>() ?? false),
                Confirm = kind == "button" && (it["confirm"]?.GetValue<bool>() ?? false),
                FlyoutOnHold = dimmer && it["flyout"]?.GetValue<string>() == "hold",
            });
        }
        return all;
    }

    public static List<SpecKey> Visible(List<SpecKey> keys, string? openPicker)
    {
        var grid = keys.Where(k => k.Row >= 0).ToList();
        var p = keys.FirstOrDefault(k => k.Id == openPicker && k.Kind == "picker");
        if (p is null) return grid;
        var byId = keys.ToDictionary(k => k.Id);
        var opts = p.Options.Select((o, i) => byId.TryGetValue(o, out var k) ? k with { Row = p.Row, Col = i } : null)
            .OfType<SpecKey>();
        return grid.Where(k => k.Row != p.Row).Concat(opts).ToList();
    }

    public static SpecKey? At(JsonNode? spec, string? openPicker, int row, int col) =>
        Visible(Keys(spec), openPicker).FirstOrDefault(k => k.Row == row && k.Col == col);

    /// <summary>The ids of a "climate" view list (<c>[[id, label], ...]</c>).</summary>
    public static List<string> ChoiceIds(JsonNode? climate, string key) =>
        Choices(climate, key).Select(c => c.Id).ToList();

    /// <summary>The (id, label) pairs of a "climate" view list: a thermostat pop-over's
    /// modes, fans or presets (Thermostat.choices).</summary>
    public static List<(string Id, string Label)> Choices(JsonNode? climate, string key) =>
        climate?[key] is JsonArray arr
            ? arr.Select(e => e is JsonArray a && a.Count > 1 && a[0] is JsonValue v && v.TryGetValue<string>(out var id)
                    ? (id, a[1]?.ToString() ?? id) : ((string, string)?)null)
                .Where(x => x is not null).Select(x => x!.Value).ToList()
            : [];

    /// <summary>A -/+ press from <paramref name="from"/>: snapped to the step, inside
    /// min..max (Thermostat.Model.bump); null at the end of the range.</summary>
    public static double? Bump(double from, int dir, double step, double min, double max)
    {
        if (step <= 0) step = 0.5;
        var v = Math.Round(Math.Round((from + dir * step) / step, MidpointRounding.AwayFromZero) * step, 2);
        v = Math.Clamp(v, min, max);
        return Math.Abs(v - from) < 1e-6 ? null : v;
    }
}

/// <summary>
/// Keyboard operation of the editor grid and the demo deck (Foundations board: arrows select,
/// Enter edits, Alt+arrows move, Delete removes; Space presses in the demo).
/// </summary>
public static class GridCursor
{
    /// <summary>The cursor moved by (dr, dc), kept inside the grid (no wrap-around).</summary>
    public static (int Row, int Col) Move((int Row, int Col) at, int dr, int dc, int rows, int cols) =>
        (Math.Clamp(at.Row + dr, 0, Math.Max(0, rows - 1)), Math.Clamp(at.Col + dc, 0, Math.Max(0, cols - 1)));

    /// <summary>What a screen reader says for the focused cell: "Row 2, column 1: Light, button".</summary>
    public static string Describe((int Row, int Col) at, SpecKey? key, Func<string, string> kindName, string empty) =>
        $"Row {at.Row + 1}, column {at.Col + 1}: " +
        (key is null ? empty : $"{(key.Label.Length > 0 ? key.Label : key.Id)}, {kindName(key.Dimmer ? "dimmer" : key.Kind)}");
}
