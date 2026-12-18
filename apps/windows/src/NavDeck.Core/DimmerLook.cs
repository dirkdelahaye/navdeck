using System.Text.Json.Nodes;

namespace NavDeck.Core;

/// <summary>
/// The colour half of a dimmer's light, for the demo's fly-out (docs/layouts.md "Dimmers"):
/// from its <c>level</c> view (bridge/dimmer.py level_view: kmin/kmax/kelvin/color/rgb) and its
/// spec item (<c>colors</c>, the preset column; absent = <see cref="DefaultColors"/>, [] = none).
/// </summary>
public sealed record DimmerLook(int? KelvinMin, int? KelvinMax, int? Kelvin, string? Rgb,
                                IReadOnlyList<string> Presets)
{
    /// <summary>bridge/dimmer.py DEFAULT_COLORS (a bridge test keeps them in sync).</summary>
    public static readonly IReadOnlyList<string> DefaultColors =
        ["#ff3b30", "#ff9500", "#ffd60a", "#34c759", "#0a84ff", "#bf5af2"];

    public const int KelvinStep = 50;

    /// <summary>A colour-temperature fader makes sense.</summary>
    public bool HasCt => KelvinMin is int lo && KelvinMax is int hi && lo > 0 && hi > lo;

    public static DimmerLook Of(JsonNode? level, JsonNode? specItem)
    {
        static int? Int(JsonNode? n) => n is JsonValue v && v.TryGetValue<int>(out var i) ? i : null;
        var color = level?["color"] is JsonValue c && c.TryGetValue<bool>(out var b) && b;
        IReadOnlyList<string> presets = [];
        if (color)
        {
            presets = specItem?["colors"] is JsonArray arr
                ? arr.Select(x => x is JsonValue v && v.TryGetValue<string>(out var s) ? s : null)
                     .OfType<string>().ToList()
                : DefaultColors;
        }
        var rgb = level?["rgb"] is JsonValue r && r.TryGetValue<string>(out var rs) ? rs : null;
        return new DimmerLook(Int(level?["kmin"]), Int(level?["kmax"]), Int(level?["kelvin"]), rgb, presets);
    }

    /// <summary>A slider value as the kelvin the deck would send (snapped, within range).</summary>
    public int Snap(double kelvin)
    {
        var lo = KelvinMin ?? 2000;
        var hi = KelvinMax ?? 6500;
        var k = (int)Math.Round(kelvin / KelvinStep, MidpointRounding.AwayFromZero) * KelvinStep;
        return Math.Clamp(k, lo, hi);
    }
}
