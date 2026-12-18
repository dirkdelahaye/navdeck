using System.Text.Json.Nodes;

namespace NavDeck.Core;

/// <summary>One thing from Home Assistant in the key editor's list (ha/deck_entities).</summary>
public sealed record EntityItem(string Id, string Name, string Area, string Icon, bool More);

/// <summary>The things of one area, in the list's order.</summary>
public sealed record EntityArea(string Area, IReadOnlyList<EntityItem> Items);

/// <summary>A part of the list: all of it, or (when a key gets another thing) what fits that
/// key and the rest. <see cref="Fits"/> is null for the plain list.</summary>
public sealed record EntityPart(bool? Fits, IReadOnlyList<EntityArea> Areas);

/// <summary>
/// J12: the key editor's entity list. The host sends it by area; typing narrows it to the
/// things whose name, id and area hold every word typed. When the host marked what ``fits`` a
/// key (changing a key's thing), those come first and the rest after, each part by area.
/// </summary>
public static class EntityList
{
    public static IReadOnlyList<EntityPart> Parts(JsonArray? entities, string search, int max = 200)
    {
        if (entities is null) return [];
        var words = search.ToLowerInvariant().Split(' ', StringSplitOptions.RemoveEmptyEntries);
        var split = entities.Any(e => e?["fits"] is not null);
        var groups = split
            ? new[] { (Fits: (bool?)true, Rows: entities.Where(Fit)), (Fits: (bool?)false, Rows: entities.Where(e => !Fit(e))) }
            : new[] { (Fits: (bool?)null, Rows: entities.AsEnumerable()) };
        var parts = new List<EntityPart>();
        var n = 0;
        foreach (var (fits, rows) in groups)
        {
            var areas = new List<EntityArea>();
            List<EntityItem>? cur = null;
            string? area = null;
            foreach (var e in rows)
            {
                if (e?["entity_id"]?.GetValue<string>() is not { } id) continue;
                var name = e["name"]?.GetValue<string>() ?? id;
                var a = e["area"]?.GetValue<string>() ?? "";
                var hay = $"{name} {id} {a}".ToLowerInvariant();
                if (!words.All(hay.Contains)) continue;
                if (n >= max) break;
                n++;
                if (cur is null || a != area)
                {
                    area = a;
                    cur = [];
                    areas.Add(new EntityArea(a, cur));
                }
                cur.Add(new EntityItem(id, name, a, e["icon"]?.GetValue<string>() ?? "", e["more"]?.GetValue<bool>() == true));
            }
            if (areas.Count > 0) parts.Add(new EntityPart(fits, areas));
        }
        return parts;
    }

    private static bool Fit(JsonNode? e) => e?["fits"]?.GetValue<bool>() == true;
}
