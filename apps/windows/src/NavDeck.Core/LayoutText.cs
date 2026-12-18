namespace NavDeck.Core;

/// <summary>
/// Keeps the layout editor's text tab and its visual editor in step (J29). The text tab is a
/// plain editor: Validate checks it, Use applies it (both <c>POST layouts/text</c>). This only
/// decides when the box may be rewritten with the stored (canonical) form: not while it holds
/// the user's own edits, which stay until they're used, the visual editor changes the layout,
/// or another layout opens.
/// </summary>
public sealed class LayoutTextSync
{
    /// <summary>The box holds the user's edits, not used yet.</summary>
    public bool UserText { get; private set; }

    /// <summary>The user typed or pasted in the box.</summary>
    public void Edited() => UserText = true;

    /// <summary>Use: the layout now comes from the text; the stored form may show again.</summary>
    public void Used() => UserText = false;

    /// <summary>The visual editor changed the layout, or a layout was (re)opened: it wins.</summary>
    public void VisualChanged() => UserText = false;

    /// <summary>The text to put in the box after a refresh: the stored form, unless the user's
    /// own edits are there. Null = leave the box alone.</summary>
    public string? TextToShow(string? canonical) => UserText || canonical is null ? null : canonical;
}

/// <summary>Small text helpers for the text tab.</summary>
public static class LayoutTextLines
{
    /// <summary>Character index where 1-based <paramref name="line"/> starts (TextBox.Select).
    /// A TextBox holds "\r" line ends; "\r\n" and "\n" count as one break too.</summary>
    public static int LineStart(string text, int line)
    {
        if (line <= 1) return 0;
        var n = 1;
        for (var i = 0; i < text.Length; i++)
        {
            var c = text[i];
            if (c == '\r' && i + 1 < text.Length && text[i + 1] == '\n') i++;
            if (c is '\r' or '\n')
            {
                n++;
                if (n == line) return i + 1;
            }
        }
        return text.Length;
    }

    /// <summary>Length of the line starting at <paramref name="start"/>, without its break.</summary>
    public static int LineLength(string text, int start)
    {
        var end = start;
        while (end < text.Length && text[end] is not ('\r' or '\n')) end++;
        return end - start;
    }

    /// <summary>"\r" (TextBox) or "\r\n" line ends as "\n": what the host checks and stores.</summary>
    public static string Normalize(string text) => text.Replace("\r\n", "\n").Replace('\r', '\n');

    /// <summary>The 1-based line of a key's table header (<c>[buttons.kitchen]</c>), or null.
    /// J12's "Edit this key in the text" puts the caret there.</summary>
    public static int? KeyLine(string text, string group, string id)
    {
        var lines = Normalize(text).Split('\n');
        for (var i = 0; i < lines.Length; i++)
        {
            var t = lines[i].Trim();
            var hash = t.IndexOf('#');
            if (hash > 0) t = t[..hash].TrimEnd();
            if (t == $"[{group}.{id}]" || t == $"[{group}.\"{id}\"]") return i + 1;
        }
        return null;
    }
}
