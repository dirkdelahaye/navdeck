using System.Text.Json;
using System.Text.Json.Nodes;
using NavDeck.Core;

namespace NavDeck.Core.Tests;

public class GridResizeTests
{
    private static JsonObject Raw() => JsonNode.Parse("""
        {
          "layout": {"title": "T", "rows": 3, "cols": 5},
          "tiles": {"temp": {"row": 0, "col": 0}, "far": {"row": 0, "col": 4}},
          "buttons": {"low": {"row": 2, "col": 1}, "opt": {"label": "off grid"}},
          "pickers": {"scenes": {"row": 2, "col": 4, "options": ["opt"]}}
        }
        """)!.AsObject();

    [Fact]
    public void ReadsTheSize()
    {
        Assert.Equal((3, 5), GridResize.Of(Raw()));
        Assert.Equal((1, 1), GridResize.Of(new JsonObject()));
    }

    [Fact]
    public void GrowingLosesNothing()
    {
        Assert.Empty(GridResize.Outside(Raw(), 4, 6));
        Assert.Empty(GridResize.Outside(Raw(), 3, 5));
    }

    [Fact]
    public void ShrinkingNamesTheKeysOutsideInReadingOrder()
    {
        Assert.Equal(["far", "scenes"], GridResize.Outside(Raw(), 3, 4));
        Assert.Equal(["low", "scenes"], GridResize.Outside(Raw(), 2, 5));
        Assert.Equal(["far", "low", "scenes"], GridResize.Outside(Raw(), 2, 4));
    }

    [Fact]
    public void OffGridKeysDontCount()
    {
        Assert.DoesNotContain("opt", GridResize.Outside(Raw(), 1, 1));
    }

    [Fact]
    public void OpsRemoveFirstThenResize()
    {
        var json = JsonSerializer.Serialize(GridResize.Ops(Raw(), 3, 4));
        Assert.Equal("""[{"op":"delete","id":"far"},{"op":"delete","id":"scenes"},{"op":"set_grid","rows":3,"cols":4}]""", json);
    }

    [Fact]
    public void ClampsToTheBridgeBounds()
    {
        Assert.Equal(1, GridResize.Clamp(0));
        Assert.Equal(12, GridResize.Clamp(40));
        Assert.Equal(4, GridResize.Clamp(4.4));
        Assert.Equal(1, GridResize.Clamp(double.NaN));
    }
}
