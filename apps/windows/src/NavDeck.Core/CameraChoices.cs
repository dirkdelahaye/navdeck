using System.Globalization;
using System.Text.Json.Nodes;

namespace NavDeck.Core;

/// <summary>One choice in a camera page list: what it stores and what the user reads.</summary>
public sealed record CameraChoice<T>(T Value, string Label, bool Suggested = false);

/// <summary>
/// J13: the camera page's few choices (Layouts › Cameras). The host owns the rules
/// (camera_setup.py: what is stored, which sensors it suggests); this only turns its answers
/// into the lists the page shows, so a value set by hand in the text shows as itself rather
/// than being changed behind the user's back.
/// </summary>
public static class CameraChoices
{
    /// <summary>The window sizes the host offers (fractions of the screen) as names, plus the
    /// current one when it is something else ("98 % of the screen").</summary>
    public static IReadOnlyList<CameraChoice<double>> Windows(IEnumerable<double> offered, double current)
    {
        var list = offered.Select(v => new CameraChoice<double>(v, WindowName(v))).ToList();
        if (!list.Any(c => Same(c.Value, current)))
        {
            list.Add(new CameraChoice<double>(current, WindowName(current)));
            list.Sort((a, b) => b.Value.CompareTo(a.Value));
        }
        return list;
    }

    public static string WindowName(double v) => v switch
    {
        _ when Same(v, 1.0) => Strings.Tr("app_cam_win_full"),
        _ when Same(v, 0.9) => Strings.Tr("app_cam_win_large"),
        _ when Same(v, 0.75) => Strings.Tr("app_cam_win_medium"),
        _ when Same(v, 0.6) => Strings.Tr("app_cam_win_small"),
        _ => Strings.Tr("app_cam_win_other", ("pct", Math.Round(v * 100).ToString(CultureInfo.InvariantCulture))),
    };

    /// <summary>Clip lengths in seconds: the offered ones and the current one, shortest first.</summary>
    public static IReadOnlyList<CameraChoice<double>> Durations(IEnumerable<double> offered, double current) =>
        offered.Append(current).Distinct().Order()
            .Select(s => new CameraChoice<double>(s, Strings.Tr("app_cam_seconds", ("n", s.ToString("0.#", CultureInfo.InvariantCulture)))))
            .ToList();

    /// <summary>
    /// What makes the camera pop up: the current trigger first when HA doesn't list it, then
    /// HA's sensors in the host's order (its suggestions marked), then "never: key only" with
    /// an empty value. Several triggers set in the text are one choice of their own.
    /// </summary>
    public static IReadOnlyList<CameraChoice<string[]>> Triggers(JsonNode? haCamera, IReadOnlyList<string> current,
                                                                 IReadOnlyDictionary<string, string> names)
    {
        var suggested = haCamera?["suggested"]?.AsArray().Select(n => n!.GetValue<string>()).ToHashSet() ?? [];
        var all = haCamera?["triggers"]?.AsArray().Select(n => n!.GetValue<string>()).ToList() ?? [];
        var list = new List<CameraChoice<string[]>>();
        if (current.Count > 1 || (current.Count == 1 && !all.Contains(current[0])))
            list.Add(new CameraChoice<string[]>([.. current], string.Join(", ", current.Select(Name))));
        foreach (var id in all)
        {
            var name = Name(id);
            list.Add(new CameraChoice<string[]>([id], suggested.Contains(id) ? Strings.Tr("app_cam_suggested", ("name", name)) : name, suggested.Contains(id)));
        }
        list.Add(new CameraChoice<string[]>([], Strings.Tr("app_cam_trigger_none")));
        return list;

        string Name(string id) => names.TryGetValue(id, out var n) && n.Length > 0 ? n : id;
    }

    /// <summary>The index of the choice that holds exactly these triggers (0 when none does).</summary>
    public static int IndexOf(IReadOnlyList<CameraChoice<string[]>> choices, IReadOnlyList<string> current)
    {
        var i = choices.ToList().FindIndex(c => c.Value.SequenceEqual(current));
        return Math.Max(0, i);
    }

    /// <summary>The trigger a new camera starts with: the host's first suggestion, else none.</summary>
    public static string[] DefaultTrigger(JsonNode? haCamera) =>
        haCamera?["suggested"]?.AsArray().FirstOrDefault()?.GetValue<string>() is { } s ? [s] : [];

    /// <summary>Download progress as whole MB for "Downloading… 12 of 34 MB", and a 0..100 bar.</summary>
    public static (long Done, long Total, double Percent) Progress(long done, long total)
    {
        if (total <= 0) return (0, 0, 0);
        done = Math.Clamp(done, 0, total);
        return ((long)Math.Round(done / 1e6), (long)Math.Round(total / 1e6), 100.0 * done / total);
    }

    private static bool Same(double a, double b) => Math.Abs(a - b) < 0.001;
}
