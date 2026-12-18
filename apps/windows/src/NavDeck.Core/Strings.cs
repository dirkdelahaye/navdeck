using System.Text.RegularExpressions;

namespace NavDeck.Core;

/// <summary>
/// EN/NL text, generated from bridge/i18n.py (Strings.g.cs). Same rules as i18n.tr: a key
/// missing in the current language falls back to English, then to the key itself.
/// </summary>
public static partial class Strings
{
    public static readonly string[] Languages = ["en", "nl"];
    private static string _language = SystemLanguage();

    public static event Action? LanguageChanged;

    public static string Language => _language;

    public static string Normalize(string? lang)
    {
        if (string.IsNullOrWhiteSpace(lang)) return DefaultLanguage;
        var code = lang.Trim().ToLowerInvariant().Replace('_', '-').Split('-')[0];
        return Catalog.ContainsKey(code) ? code : DefaultLanguage;
    }

    /// <summary>J14: the Windows display language as one of ours: Dutch when Windows shows
    /// Dutch, English otherwise.</summary>
    public static string SystemLanguage(System.Globalization.CultureInfo? ui = null) =>
        (ui ?? System.Globalization.CultureInfo.CurrentUICulture).TwoLetterISOLanguageName == "nl" ? "nl" : "en";

    /// <summary>A language setting as used: empty = follow Windows (<see cref="SystemLanguage"/>),
    /// else <see cref="Normalize"/>. Mirrors i18n.effective.</summary>
    public static string Effective(string? setting, System.Globalization.CultureInfo? ui = null) =>
        string.IsNullOrWhiteSpace(setting) ? SystemLanguage(ui) : Normalize(setting);

    public static void SetLanguage(string? lang)
    {
        var n = Normalize(lang);
        if (n == _language) return;
        _language = n;
        LanguageChanged?.Invoke();
    }

    public static IReadOnlyCollection<string> Keys(string lang) => Catalog[Normalize(lang)].Keys;

    public static string Tr(string key, params (string Name, object? Value)[] fmt) =>
        TrIn(_language, key, fmt);

    public static string TrIn(string lang, string key, params (string Name, object? Value)[] fmt)
    {
        var table = Catalog[Normalize(lang)];
        var s = table.TryGetValue(key, out var t) && t.Length > 0 ? t
            : Catalog["en"].TryGetValue(key, out var e) ? e : key;
        return fmt.Length == 0 ? s : Format(s, fmt);
    }

    private static readonly Regex Placeholder = new(@"\{([A-Za-z_][A-Za-z0-9_]*)\}");

    /// <summary>Python str.format for plain <c>{name}</c> placeholders.</summary>
    public static string Format(string s, params (string Name, object? Value)[] fmt) =>
        Placeholder.Replace(s, m =>
        {
            foreach (var (n, v) in fmt)
                if (n == m.Groups[1].Value)
                    return Convert.ToString(v, System.Globalization.CultureInfo.InvariantCulture) ?? "";
            return m.Value;
        });
}
