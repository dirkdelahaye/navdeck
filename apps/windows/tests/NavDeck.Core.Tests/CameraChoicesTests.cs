using System.Text.Json.Nodes;
using NavDeck.Core;

namespace NavDeck.Core.Tests;

public class CameraChoicesTests
{
    public CameraChoicesTests() => Strings.SetLanguage("en");

    private static JsonObject Cam() => new()
    {
        ["entity_id"] = "camera.garage",
        ["suggested"] = new JsonArray("binary_sensor.garage_person", "binary_sensor.garage_motion"),
        ["triggers"] = new JsonArray("binary_sensor.garage_person", "binary_sensor.garage_motion", "binary_sensor.hall_motion"),
    };

    private static readonly Dictionary<string, string> Names = new()
    {
        ["binary_sensor.garage_person"] = "Garage Person",
        ["binary_sensor.garage_motion"] = "Garage Motion",
        ["binary_sensor.hall_motion"] = "Hall Motion",
    };

    [Fact]
    public void TriggersSuggestedFirstThenTheRestThenKeyOnly()
    {
        var t = CameraChoices.Triggers(Cam(), ["binary_sensor.garage_person"], Names);
        Assert.Equal(["Garage Person (suggested)", "Garage Motion (suggested)", "Hall Motion", "Never: only a key on the deck opens it"],
                     t.Select(c => c.Label));
        Assert.Empty(t[^1].Value);
        Assert.Equal(0, CameraChoices.IndexOf(t, ["binary_sensor.garage_person"]));
        Assert.Equal(3, CameraChoices.IndexOf(t, []));
    }

    [Fact]
    public void HandMadeTriggersShowAsThemselves()
    {
        string[] two = ["binary_sensor.garage_person", "binary_sensor.driveway"];
        var t = CameraChoices.Triggers(Cam(), two, Names);
        Assert.Equal("Garage Person, binary_sensor.driveway", t[0].Label);
        Assert.Equal(0, CameraChoices.IndexOf(t, two));
        // HA unreachable: the current trigger and "key only" still show
        var bare = CameraChoices.Triggers(null, ["binary_sensor.x"], new Dictionary<string, string>());
        Assert.Equal(["binary_sensor.x", "Never: only a key on the deck opens it"], bare.Select(c => c.Label));
    }

    [Fact]
    public void DefaultTriggerIsTheFirstSuggestion()
    {
        Assert.Equal(["binary_sensor.garage_person"], CameraChoices.DefaultTrigger(Cam()));
        Assert.Empty(CameraChoices.DefaultTrigger(new JsonObject { ["suggested"] = new JsonArray() }));
    }

    [Fact]
    public void WindowSizesKeepAHandMadeValue()
    {
        double[] offered = [1.0, 0.9, 0.75, 0.6];
        Assert.Equal(["Full screen", "Large", "Medium", "Small"], CameraChoices.Windows(offered, 0.9).Select(c => c.Label));
        var w = CameraChoices.Windows(offered, 0.98);
        Assert.Equal(["Full screen", "98 % of the screen", "Large", "Medium", "Small"], w.Select(c => c.Label));
    }

    [Fact]
    public void DurationsIncludeTheCurrentOne()
    {
        var d = CameraChoices.Durations([10, 15, 20, 30, 60], 45);
        Assert.Equal([10, 15, 20, 30, 45, 60], d.Select(c => c.Value));
        Assert.Equal("45 seconds", d[4].Label);
        Assert.Equal(5, CameraChoices.Durations([10, 15, 20, 30, 60], 15).Count);
    }

    [Fact]
    public void ProgressInMegabytes()
    {
        Assert.Equal((17, 34, 50.0), CameraChoices.Progress(16_816_949, 33_633_898));
        Assert.Equal((0, 0, 0.0), CameraChoices.Progress(5, 0));
        Assert.Equal(100.0, CameraChoices.Progress(99_999_999, 33_633_898).Percent);
    }
}
