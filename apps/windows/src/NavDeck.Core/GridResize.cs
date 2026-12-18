using System.Text.Json.Nodes;

namespace NavDeck.Core;

/// <summary>
/// The key grid's size in the layout editor (Lay-outs › Keys, Rows × Columns). The bounds are
/// the bridge's (<c>layouts.MAX_GRID</c>, checked again by the <c>set_grid</c> edit). Shrinking
/// must not drop keys silently: <see cref="Outside"/> names the keys that no longer fit, the
/// page asks, and <see cref="Ops"/> removes them before the grid changes.
/// </summary>
public static class GridResize
{
    public const int Min = 1, Max = 12;

    private static readonly string[] Groups = ["tiles", "buttons", "pickers"];

    /// <summary>The layout's rows and columns (layout.rows / layout.cols; 1 when missing).</summary>
    public static (int Rows, int Cols) Of(JsonObject? raw)
    {
        var lt = raw?["layout"] as JsonObject;
        return (Int(lt?["rows"]) ?? 1, Int(lt?["cols"]) ?? 1);
    }

    public static int Clamp(double v) => double.IsNaN(v) ? Min : Math.Clamp((int)Math.Round(v), Min, Max);

    /// <summary>The keys on the grid that fall outside rows × cols, top to bottom, left to right.
    /// Off-grid keys (a picker's options) don't count: they go with their picker.</summary>
    public static List<string> Outside(JsonObject? raw, int rows, int cols)
    {
        var out_ = new List<(int Row, int Col, string Id)>();
        foreach (var g in Groups)
        {
            if (raw?[g] is not JsonObject items) continue;
            foreach (var (id, t) in items)
            {
                if (Int(t?["row"]) is not int r || Int(t?["col"]) is not int c) continue;
                if (r >= rows || c >= cols) out_.Add((r, c, id));
            }
        }
        return out_.OrderBy(x => x.Row).ThenBy(x => x.Col).Select(x => x.Id).ToList();
    }

    /// <summary>The layouts/edit ops for a new size: remove the keys outside it, then resize.</summary>
    public static object[] Ops(JsonObject? raw, int rows, int cols) =>
        [.. Outside(raw, rows, cols).Select(id => (object)new { op = "delete", id }),
         new { op = "set_grid", rows, cols }];

    private static int? Int(JsonNode? n)
    {
        if (n is not JsonValue v) return null;
        if (v.TryGetValue<int>(out var i)) return i;
        if (v.TryGetValue<long>(out var l)) return (int)l;
        if (v.TryGetValue<double>(out var d) && d == Math.Floor(d)) return (int)d;
        return null;
    }
}
