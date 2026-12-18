using System.Text.Json.Nodes;
using NavDeck.Core;

namespace NavDeck.Core.Tests;

public class EntityListTests
{
    private static JsonArray List(bool marked) =>
    [
        Row("climate.office", "Office", "Office", marked ? true : null),
        Row("light.office", "Office Light", "Office", marked ? false : null),
        Row("climate.attic", "Attic", "Upstairs", marked ? true : null),
        Row("switch.fan", "Fan", "Upstairs", marked ? false : null),
        Row("sensor.outside", "Outside", "", marked ? false : null),
    ];

    private static JsonObject Row(string id, string name, string area, bool? fits)
    {
        var o = new JsonObject { ["entity_id"] = id, ["name"] = name, ["area"] = area, ["icon"] = "x", ["more"] = false };
        if (fits is { } f) o["fits"] = f;
        return o;
    }

    [Fact]
    public void PlainListIsOnePartByArea()
    {
        var parts = EntityList.Parts(List(false), "");
        var p = Assert.Single(parts);
        Assert.Null(p.Fits);
        Assert.Equal(["Office", "Upstairs", ""], p.Areas.Select(a => a.Area));
        Assert.Equal(2, p.Areas[0].Items.Count);
    }

    [Fact]
    public void ChangingAKeyShowsWhatFitsFirst()
    {
        var parts = EntityList.Parts(List(true), "");
        Assert.Equal([true, false], parts.Select(p => p.Fits));
        Assert.Equal(["climate.office", "climate.attic"], parts[0].Areas.SelectMany(a => a.Items).Select(i => i.Id));
        Assert.Equal(["Office", "Upstairs"], parts[0].Areas.Select(a => a.Area));
        Assert.Equal(["light.office", "switch.fan", "sensor.outside"], parts[1].Areas.SelectMany(a => a.Items).Select(i => i.Id));
    }

    [Fact]
    public void TypingNarrowsEveryPartAndDropsEmptyOnes()
    {
        var parts = EntityList.Parts(List(true), "upstairs FAN");
        var p = Assert.Single(parts);
        Assert.False(p.Fits);
        Assert.Equal("switch.fan", Assert.Single(Assert.Single(p.Areas).Items).Id);
        Assert.Empty(EntityList.Parts(List(true), "nothing"));
        Assert.Empty(EntityList.Parts(null, ""));
    }

    [Fact]
    public void ListsAtMostMax()
    {
        var parts = EntityList.Parts(List(true), "", max: 3);
        Assert.Equal(3, parts.SelectMany(p => p.Areas).SelectMany(a => a.Items).Count());
    }
}
