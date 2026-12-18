using System.Text.Json;
using System.Text.Json.Nodes;

namespace NavDeck.Core;

public static class SettingsDiff
{
    /// <summary>True when every key of <paramref name="partial"/> already has that value in
    /// <paramref name="current"/>: then nothing is written. settings.json is shared with the
    /// bridge, which re-pushes the deck's settings on every write, so a control re-raising its
    /// own value must not cause one.</summary>
    public static bool Unchanged(JsonObject? current, object partial)
    {
        if (current is null) return false;
        if (JsonSerializer.SerializeToNode(partial, partial.GetType()) is not JsonObject node || node.Count == 0)
            return false;
        return node.All(kv => current.ContainsKey(kv.Key) && JsonNode.DeepEquals(current[kv.Key], kv.Value));
    }
}
